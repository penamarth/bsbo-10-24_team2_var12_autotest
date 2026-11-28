import secrets
from pathlib import Path

from flask import session

from app import create_app as team_app
from db import get_db, init_db
from quizzes import seed_example


def create_app():
    # Своя база для показа до подключения командного модуля входа.
    database = Path(__file__).parent / "instance" / "quiz-demo.sqlite3"
    app = team_app({"DATABASE": str(database), "TEAM_MODULES": (),
                    "SESSION_COOKIE_NAME": "quiz_demo", "SECRET_KEY": secrets.token_hex(32)})
    with app.app_context():
        db = get_db()
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, name TEXT, role TEXT, group_id INTEGER);
            INSERT OR IGNORE INTO users (id, name, role) VALUES (1, 'Преподаватель', 'teacher');
        """)
        init_db()
        seed_example(1)

    @app.before_request
    def demo_teacher():
        session["user_id"] = 1

    return app
