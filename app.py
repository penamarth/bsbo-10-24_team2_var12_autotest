import importlib
import os
import secrets
from pathlib import Path

from flask import Flask, redirect, url_for

from db import close_db, init_db_command
from quizzes import bp as quizzes_bp, seed_quiz_command


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32),
        DATABASE=str(Path(app.instance_path) / "quiz.sqlite3"),
        TEAM_MODULES=("assignments", "attempts", "grading", "results"),
    )
    if test_config:
        app.config.update(test_config)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
    app.cli.add_command(seed_quiz_command)
    app.register_blueprint(quizzes_bp)
    for name in app.config["TEAM_MODULES"]:
        if Path(__file__).with_name(f"{name}.py").is_file():
            app.register_blueprint(importlib.import_module(name).bp)

    @app.get("/")
    def home():
        if "assignments.login" in app.view_functions:
            return redirect(url_for("assignments.login"))
        return redirect(url_for("quizzes.index"))

    return app
