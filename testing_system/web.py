import hmac
import secrets
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, abort, redirect, render_template, request, session, url_for

from .database import Database
from .domain import Conflict, NotFound, ProjectError
from .repositories import SqliteSuiteRepository
from .services import TestCatalog


def create_app(database_path: Path, project_root: Path, *, executor=None):
    project_root = Path(project_root).resolve()
    if not project_root.is_dir():
        raise ValueError("Указанная папка проекта не существует.")
    database = Database(Path(database_path))
    database.initialize()
    suites = SqliteSuiteRepository()
    catalog = TestCatalog(database, suites, project_root)

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(32),
        SESSION_COOKIE_SAMESITE="Strict",
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
        MAX_CONTENT_LENGTH=32768,
    )
    app.extensions["testing_system"] = SimpleNamespace(
        database=database, catalog=catalog,
    )

    @app.before_request
    def verify_csrf():
        if request.method == "POST":
            expected = session.get("csrf", "")
            if not expected or not hmac.compare_digest(
                expected.encode(), request.form.get("csrf", "").encode(),
            ):
                abort(400, "Обновите страницу и повторите действие.")

    @app.context_processor
    def shared_context():
        def csrf_token():
            if "csrf" not in session:
                session["csrf"] = secrets.token_hex(32)
            return session["csrf"]

        return {"csrf_token": csrf_token}

    @app.errorhandler(ProjectError)
    def domain_error(error):
        status = 400
        if isinstance(error, NotFound):
            status = 404
        if isinstance(error, Conflict):
            status = 409
        return render_template("error.html", message=str(error)), status

    @app.get("/")
    def index():
        return render_template("index.html", suites=catalog.list_suites())

    @app.post("/suites")
    def create_suite():
        suite_id = catalog.create_suite(request.form.get("name", ""))
        return redirect(url_for("suite_detail", suite_id=suite_id), code=303)

    @app.get("/suites/<suite_id>")
    def suite_detail(suite_id):
        return render_template("suite.html", suite=catalog.get_suite(suite_id))

    @app.post("/suites/<suite_id>/tests")
    def add_test(suite_id):
        catalog.add_test(
            suite_id, request.form.get("name", ""), request.form.get("node_id", ""),
            request.form.get("timeout", ""),
        )
        return redirect(url_for("suite_detail", suite_id=suite_id), code=303)

    @app.post("/suites/<suite_id>/tests/<case_id>/delete")
    def remove_test(suite_id, case_id):
        catalog.remove_test(suite_id, case_id)
        return redirect(url_for("suite_detail", suite_id=suite_id), code=303)

    return app
