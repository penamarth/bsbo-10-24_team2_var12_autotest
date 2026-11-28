import pytest

from app import create_app
from db import get_db, init_db


@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "quiz.sqlite3"), "SECRET_KEY": "test"})
    with app.app_context():
        db = get_db()
        init_db()
        # До объединения команды используем только те поля соседнего модуля,
        # которые нужны конструктору. После сборки загрузятся реальные таблицы.
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, name TEXT, role TEXT, group_id INTEGER);
            CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY, name TEXT, teacher_id INTEGER);
            CREATE TABLE IF NOT EXISTS assignments (
                id INTEGER PRIMARY KEY, quiz_id INTEGER REFERENCES quizzes(id), group_id INTEGER,
                teacher_id INTEGER, deadline TEXT, attempt_limit INTEGER
            );
        """)
        init_db()
        db.executescript("""
            INSERT INTO users (id, name, role) VALUES (1, 'Гоша', 'teacher'), (2, 'Полина', 'teacher');
            INSERT INTO groups (id, name, teacher_id) VALUES (11, 'БСБО-10-24', 1);
            INSERT INTO users (id, name, role, group_id) VALUES (3, 'Студент', 'student', 11);
        """)
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def teacher(client):
    with client.session_transaction() as session:
        session["user_id"] = 1
    return client
