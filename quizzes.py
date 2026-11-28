import click
from flask.cli import with_appcontext
from flask import Blueprint, abort, g, redirect, render_template, request, session, url_for

from db import get_db
from quiz_models import KINDS, Choice, Question, Quiz

bp = Blueprint("quizzes", __name__, url_prefix="/quizzes")


def _questions(quiz_id):
    rows = get_db().execute("""
        SELECT q.id, q.text, q.position, q.kind, q.max_points,
               c.id AS choice_id, c.text AS choice_text, c.is_correct
        FROM questions q LEFT JOIN choices c ON c.question_id = q.id
        WHERE q.quiz_id = ? ORDER BY q.position, c.id
    """, (quiz_id,))
    questions = {}
    for row in rows:
        qid = row["id"]
        if qid not in questions:
            questions[qid] = Question(id=qid, text=row["text"], position=row["position"],
                                      kind=row["kind"], max_points=row["max_points"])
        if row["choice_id"] is not None:
            questions[qid].choices.append(Choice(id=row["choice_id"], text=row["choice_text"],
                                                  is_correct=bool(row["is_correct"])))
    return list(questions.values())


def student_questions(quiz_id):
    return [q.for_student() for q in _questions(quiz_id)]


def answer_key(quiz_id):
    return {q.id: q.scoring_key() for q in _questions(quiz_id)}


def _positive_int(value, label):
    try:
        number = int(str(value))
        if 1 <= number <= 2**63 - 1:
            return number
    except (ValueError, TypeError):
        pass
    raise ValueError(f"{label} — целое число больше нуля.")


def _validated(data):
    question = Question(
        text=data["text"].strip(), position=_positive_int(data["position"], "Порядок"),
        kind=data["kind"], max_points=_positive_int(data["max_points"], "Максимальный балл"),
        choices=[Choice(**item) for item in data["choices"]],
    )
    question.validate()
    return question


def _write_question(db, quiz_id, question_id, q):
    params = (q.text, q.position, q.kind, q.max_points)
    if question_id is None:
        question_id = db.execute(
            "INSERT INTO questions (text, position, kind, max_points, quiz_id) VALUES (?, ?, ?, ?, ?)",
            (*params, quiz_id),
        ).lastrowid
    else:
        changed = db.execute(
            "UPDATE questions SET text=?, position=?, kind=?, max_points=? WHERE id=? AND quiz_id=?",
            (*params, question_id, quiz_id),
        )
        if not changed.rowcount:
            abort(404)
        db.execute("DELETE FROM choices WHERE question_id=?", (question_id,))
    db.executemany(
        "INSERT INTO choices (question_id, text, is_correct) VALUES (?, ?, ?)",
        [(question_id, c.text.strip(), c.is_correct) for c in q.choices],
    )
    return question_id


def _begin_edit(db, quiz_id):
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT * FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
    if row is None:
        abort(404)
    Quiz(**row).ensure_editable()


def save_question(quiz_id, data):
    db = get_db()
    question_id = data.get("id")
    with db:
        _begin_edit(db, quiz_id)
        q = _validated(data)
        occupied = db.execute(
            "SELECT id FROM questions WHERE quiz_id=? AND position=?", (quiz_id, q.position)
        ).fetchone()
        if occupied and occupied["id"] != question_id:
            raise ValueError("Этот номер в порядке вопросов уже занят.")
        question_id = _write_question(db, quiz_id, question_id, q)
        db.execute("UPDATE quizzes SET status='draft' WHERE id=?", (quiz_id,))
    return question_id


def mark_ready(quiz_id):
    db = get_db()
    with db:
        _begin_edit(db, quiz_id)
        questions = _questions(quiz_id)
        if not questions:
            raise ValueError("Добавьте хотя бы один вопрос.")
        for q in questions:
            q.validate()
        db.execute("UPDATE quizzes SET status='ready' WHERE id=?", (quiz_id,))


@bp.before_request
def check_teacher():
    user_id = session.get("user_id")
    if user_id is None:
        abort(401, description="Войдите под учебной учётной записью преподавателя.")
    user = get_db().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
    if user is None or user["role"] != "teacher":
        abort(403)
    quiz_id = request.view_args.get("quiz_id")
    if quiz_id is not None:
        record = get_db().execute(
            "SELECT * FROM quizzes WHERE id=? AND author_id=?", (quiz_id, user_id)
        ).fetchone()
        if record is None:
            abort(404)
        g.quiz = Quiz(**record)


@bp.route("/", methods=["GET", "POST"])
def index():
    db = get_db()
    error = None
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        if title:
            with db:
                quiz_id = db.execute(
                    "INSERT INTO quizzes (author_id, title) VALUES (?, ?)", (session["user_id"], title)
                ).lastrowid
            return redirect(url_for(".edit", quiz_id=quiz_id))
        error = "Введите название контрольной."
    quizzes = db.execute(
        "SELECT * FROM quizzes WHERE author_id=? ORDER BY id DESC", (session["user_id"],)
    ).fetchall()
    return render_template("quizzes/index.html", quizzes=quizzes, error=error), 422 if error else 200


def _editor(error=None):
    return render_template("quizzes/editor.html", quiz=g.quiz, questions=_questions(g.quiz.id),
                           kinds=KINDS, error=error), 422 if error else 200


@bp.get("/<int:quiz_id>/edit")
def edit(quiz_id):
    return _editor()


def _form_choices(form):
    if form.get("kind") == "written":
        return []
    labels = form.get("options", "").strip().splitlines()
    correct = set()
    for item in filter(None, (s.strip() for s in form.get("correct", "").split(","))):
        pos = _positive_int(item, "Номер в ключе")
        if pos > len(labels):
            raise ValueError("В ключе указан номер отсутствующего варианта.")
        correct.add(pos)
    return [{"text": text, "is_correct": i in correct} for i, text in enumerate(labels, 1)]


@bp.route("/<int:quiz_id>/questions/new", defaults={"question_id": None}, methods=["GET", "POST"])
@bp.route("/<int:quiz_id>/questions/<int:question_id>", methods=["GET", "POST"])
def question_form(quiz_id, question_id):
    g.quiz.ensure_editable()
    questions = _questions(quiz_id)
    values = {"position": max((q.position for q in questions), default=0) + 1,
              "kind": "single", "max_points": 1}
    if question_id is not None:
        q = next((q for q in questions if q.id == question_id), None)
        if q is None:
            abort(404)
        values = dict(vars(q), options="\n".join(c.text for c in q.choices),
                      correct=", ".join(str(i) for i, c in enumerate(q.choices, 1) if c.is_correct))
    error = None
    if request.method == "POST":
        values = request.form
        try:
            save_question(quiz_id, {
                "id": question_id, "text": values.get("text", ""), "position": values.get("position"),
                "kind": values.get("kind"), "max_points": values.get("max_points"),
                "choices": _form_choices(values),
            })
        except ValueError as exc:
            error = str(exc)
        else:
            return redirect(url_for(".edit", quiz_id=quiz_id))
    return render_template("quizzes/question.html", quiz=g.quiz, values=values, error=error,
                           kinds=KINDS, question_id=question_id), 422 if error else 200


@bp.post("/<int:quiz_id>/questions/<int:question_id>/delete")
def delete_question(quiz_id, question_id):
    db = get_db()
    with db:
        _begin_edit(db, quiz_id)
        if not db.execute("DELETE FROM questions WHERE id=? AND quiz_id=?", (question_id, quiz_id)).rowcount:
            abort(404)
        db.execute("UPDATE quizzes SET status='draft' WHERE id=?", (quiz_id,))
    return redirect(url_for(".edit", quiz_id=quiz_id))


@bp.post("/<int:quiz_id>/ready")
def ready(quiz_id):
    try:
        mark_ready(quiz_id)
    except ValueError as exc:
        return _editor(str(exc))
    return redirect(url_for(".edit", quiz_id=quiz_id))


@bp.get("/<int:quiz_id>/preview")
def preview(quiz_id):
    return render_template("quizzes/preview.html", quiz=g.quiz, questions=student_questions(quiz_id),
                           kinds=KINDS)


def seed_example(teacher_id):
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM users WHERE id=? AND role='teacher'", (teacher_id,)).fetchone():
            raise ValueError("Укажите ID существующего преподавателя.")
        sample = db.execute(
            "SELECT id FROM quizzes WHERE title='Основы UML' AND author_id=? ORDER BY id LIMIT 1", (teacher_id,)
        ).fetchone()
        if sample:
            return sample["id"]
        quiz_id = db.execute(
            "INSERT INTO quizzes (title, author_id) VALUES ('Основы UML', ?)", (teacher_id,)
        ).lastrowid
        questions = [
            ("Что означает пустой ромб?", "single", 1, [("Агрегация", True), ("Композиция", False)]),
            ("Выберите диаграммы UML.", "multiple", 2, [
                ("Диаграмма классов", True), ("Диаграмма последовательности", True), ("Таблица истинности", False)
            ]),
            ("Приведите пример композиции и объясните жизненный цикл части.", "written", 3, []),
        ]
        for position, (text, kind, points, choices) in enumerate(questions, 1):
            q = _validated({"text": text, "kind": kind, "max_points": points, "position": position,
                            "choices": [{"text": label, "is_correct": key} for label, key in choices]})
            _write_question(db, quiz_id, None, q)
        db.execute("UPDATE quizzes SET status='ready' WHERE id=?", (quiz_id,))
    return quiz_id


@click.command("seed-quiz")
@click.option("--teacher-id", type=int, required=True)
@with_appcontext
def seed_quiz_command(teacher_id):
    if not get_db().execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
        raise click.ClickException("Для общей базы сначала подключите учебные аккаунты Полины. "
                                   "Для отдельного показа запустите flask --app demo run.")
    try:
        quiz_id = seed_example(teacher_id)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"«Основы UML», quiz_id={quiz_id}")
