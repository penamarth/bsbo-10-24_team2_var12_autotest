import sqlite3
from pathlib import Path

import click
from flask.cli import with_appcontext
from flask import current_app, g

SQL_DIR = Path(__file__).with_name("sql")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    for name in ("assignments", "quizzes", "attempts", "grading"):
        script = SQL_DIR / f"{name}.sql"
        if name != "quizzes" and name not in current_app.config["TEAM_MODULES"]:
            continue
        if script.is_file():
            db.executescript(script.read_text(encoding="utf-8"))

    # Модуль назначений появится при сборке команды. Блокировка сохраняется
    # и после удаления назначения, чтобы содержание выданного теста не менялось.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assignments'").fetchone():
        with db:
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS freeze_assigned_quiz
                AFTER INSERT ON assignments BEGIN
                    UPDATE quizzes SET locked = 1 WHERE id = NEW.quiz_id;
                END
            """)
            db.execute("""
                UPDATE quizzes SET locked = 1
                WHERE locked = 0 AND id IN (SELECT quiz_id FROM assignments)
            """)


@click.command("init-db")
@with_appcontext
def init_db_command():
    init_db()
    click.echo("Таблицы SQLite готовы.")
