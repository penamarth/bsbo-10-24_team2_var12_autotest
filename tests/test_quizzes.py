import sqlite3

import pytest

from db import get_db
from quizzes import answer_key, student_questions


def draft(client):
    response = client.post("/quizzes/", data={"title": "Основы UML"})
    assert response.status_code == 302
    return int(response.location.split("/")[-2])


def question(kind="single", **changes):
    data = dict(text="Что означает пустой ромб?", position="1", max_points="1",
                kind=kind, options="Агрегация\nКомпозиция", correct="1")
    return {**data, **changes}


def test_editor_to_ready_and_preview(app, teacher):
    qid = draft(teacher)
    assert teacher.get(f"/quizzes/{qid}/edit").status_code == 200
    assert teacher.get(f"/quizzes/{qid}/questions/new").status_code == 200
    items = [
        question("multiple", position="2", text="Выберите диаграммы UML.", correct="2, 1", max_points="2",
                 options="Диаграмма классов\nДиаграмма последовательности\nТаблица истинности"),
        question(),
        question("written", position="3", text="Приведите пример композиции.", max_points="3"),
    ]
    for item in items:
        assert teacher.post(f"/quizzes/{qid}/questions/new", data=item).status_code == 302
    assert teacher.post(f"/quizzes/{qid}/ready").status_code == 302
    html = teacher.get(f"/quizzes/{qid}/preview").get_data(as_text=True)
    assert "Максимум баллов: <strong>6</strong>" in html
    assert "Диаграмма последовательности" in html
    with app.app_context():
        assert get_db().execute("SELECT status FROM quizzes WHERE id=?", (qid,)).fetchone()[0] == "ready"
        rows = student_questions(qid)
        assert [r["kind"] for r in rows] == ["single", "multiple", "written"]
        assert all(set(c) == {"id", "text"} for r in rows for c in r["choices"])
        key = answer_key(qid)
        assert key[rows[0]["id"]]["correct_ids"] == {rows[0]["choices"][0]["id"]}
        assert key[rows[1]["id"]] == {"kind": "multiple", "max_points": 2,
                                      "correct_ids": {c["id"] for c in rows[1]["choices"][:2]}}
        assert rows[2]["choices"] == [] and key[rows[2]["id"]]["correct_ids"] == set()


@pytest.mark.parametrize("changes, feedback", [
    ({"correct": ""}, "ровно один"), ({"correct": "1,2"}, "ровно один"),
    ({"kind": "multiple", "correct": ""}, "хотя бы один"), ({"correct": "3"}, "отсутствующего"),
    ({"max_points": "0"}, "Максимальный балл"), ({"position": "-1"}, "Порядок"),
    ({"text": " "}, "условие"), ({"kind": "bad"}, "тип вопроса"),
])
def test_invalid_question_preserves_draft(app, teacher, changes, feedback):
    qid = draft(teacher)
    response = teacher.post(f"/quizzes/{qid}/questions/new", data=question(**changes))
    assert response.status_code == 422
    assert feedback in response.get_data(as_text=True)
    with app.app_context():
        assert not student_questions(qid)
        assert get_db().execute("SELECT status FROM quizzes WHERE id=?", (qid,)).fetchone()[0] == "draft"


def test_empty_quiz_cannot_be_ready(teacher):
    assert teacher.post("/quizzes/", data={"title": " "}).status_code == 422
    qid = draft(teacher)
    result = teacher.post(f"/quizzes/{qid}/ready")
    assert result.status_code == 422 and "хотя бы один вопрос" in result.get_data(as_text=True)


def test_edit_delete_and_order(app, teacher):
    qid = draft(teacher)
    new = f"/quizzes/{qid}/questions/new"
    assert teacher.post(new, data=question()).status_code == 302
    assert teacher.post(new, data=question(text="Другой")).status_code == 422
    with app.app_context():
        old = student_questions(qid)[0]
    url = f"/quizzes/{qid}/questions/{old['id']}"
    assert "Агрегация" in teacher.get(url).get_data(as_text=True)
    assert teacher.post(url, data=question(correct="99")).status_code == 422
    with app.app_context():
        assert student_questions(qid)[0] == old
    teacher.post(f"/quizzes/{qid}/ready")
    assert teacher.post(url, data=question("written", text="Новое условие", position="3")).status_code == 302
    with app.app_context():
        q = student_questions(qid)[0]
        assert q["id"] == old["id"] and q["text"] == "Новое условие" and q["choices"] == []
        assert get_db().execute("SELECT status FROM quizzes WHERE id=?", (qid,)).fetchone()[0] == "draft"
    assert teacher.post(url + "/delete").status_code == 302
    assert teacher.post(f"/quizzes/{qid}/ready").status_code == 422


def test_content_frozen_from_first_assignment(app, teacher):
    qid = draft(teacher)
    teacher.post(f"/quizzes/{qid}/questions/new", data=question())
    teacher.post(f"/quizzes/{qid}/ready")
    with app.app_context():
        db = get_db()
        old, key = student_questions(qid), answer_key(qid)
        with db:
            db.execute("INSERT INTO assignments (quiz_id, group_id, teacher_id, deadline, attempt_limit) "
                       "VALUES (?, 11, 1, '2030-01-01T00:00:00Z', 1)", (qid,))
    url = f"/quizzes/{qid}/questions/{old[0]['id']}"
    for path in [url, url + "/delete", f"/quizzes/{qid}/questions/new"]:
        assert teacher.post(path, data=question(text="Замена")).status_code == 409
    assert teacher.get(f"/quizzes/{qid}/preview").status_code == 200
    with app.app_context():
        assert (student_questions(qid), answer_key(qid)) == (old, key)
        with get_db() as db:
            db.execute("DELETE FROM assignments WHERE quiz_id=?", (qid,))
    assert teacher.post(url + "/delete").status_code == 409


def test_editor_authorization(app, client):
    assert client.get("/quizzes/").status_code == 401
    with client.session_transaction() as session:
        session["user_id"] = 1
    qid = draft(client)
    client.post(f"/quizzes/{qid}/questions/new", data=question())
    with app.app_context():
        item_id = student_questions(qid)[0]["id"]
    with client.session_transaction() as session:
        session["user_id"] = 2
    assert "Основы UML" not in client.get("/quizzes/").get_data(as_text=True)
    assert client.get(f"/quizzes/{qid}/edit").status_code == 404
    assert client.post(f"/quizzes/{qid}/ready").status_code == 404
    my_quiz = draft(client)
    target = f"/quizzes/{my_quiz}/questions/{item_id}"
    assert client.post(target, data=question()).status_code == 404
    assert client.post(target + "/delete").status_code == 404
    with client.session_transaction() as session:
        session["user_id"] = 3
    assert client.get("/quizzes/").status_code == 403
    assert client.post(f"/quizzes/{qid}/questions/new", data=question()).status_code == 403


def test_commands_do_not_duplicate_sample(app):
    runner = app.test_cli_runner()
    for _ in range(2):
        assert runner.invoke(args=["init-db"]).exit_code == 0
        assert runner.invoke(args=["seed-quiz", "--teacher-id", "1"]).exit_code == 0
    assert runner.invoke(args=["seed-quiz", "--teacher-id", "3"]).exit_code == 1
    with app.app_context():
        db = get_db()
        rows = db.execute("SELECT id, status FROM quizzes").fetchall()
        assert len(rows) == 1 and rows[0]["status"] == "ready"
        assert sum(q["max_points"] for q in student_questions(rows[0]["id"])) == 6
        assert db is get_db()
        with pytest.raises(sqlite3.IntegrityError), db:
            db.execute("INSERT INTO quizzes (author_id, title) VALUES (999, 'Ошибка')")


def test_mark_ready_rechecks_existing_key(app, teacher):
    qid = draft(teacher)
    teacher.post(f"/quizzes/{qid}/questions/new", data=question())
    with app.app_context(), get_db() as db:
        db.execute("UPDATE choices SET is_correct=0")
    response = teacher.post(f"/quizzes/{qid}/ready")
    assert response.status_code == 422 and "ровно один" in response.get_data(as_text=True)
    with app.app_context():
        assert get_db().execute("SELECT status FROM quizzes WHERE id=?", (qid,)).fetchone()[0] == "draft"
