import hmac
import secrets
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, Response, abort, redirect, render_template, request, session, url_for

from .database import Database
from .domain import Conflict, NotFound, ProjectError
from .executor import PytestExecutor
from .repositories import SqliteRunRepository, SqliteScheduleRepository, SqliteSuiteRepository
from .services import CsvReportExporter, ReportService, RunService, Scheduler, TestCatalog, TestRunner


RUN_LABELS = {
    "QUEUED": "В очереди", "RUNNING": "Выполняется", "FINISHED": "Завершён", "ERROR": "Прерван",
}
RESULT_LABELS = {
    "PASSED": "Пройден", "FAILED": "Не пройден", "ERROR": "Ошибка",
    "SKIPPED": "Пропущен", "NOT_RUN": "Не запущен",
}


def create_app(database_path: Path, project_root: Path, *, executor=None, python: Path | None = None):
    project_root = Path(project_root).resolve()
    if not project_root.is_dir():
        raise ValueError("Указанная папка проекта не существует.")
    if executor is None:
        executor = PytestExecutor(project_root, python=python)
    database = Database(Path(database_path))
    database.initialize(project_root)
    suites = SqliteSuiteRepository()
    runs = SqliteRunRepository()
    catalog = TestCatalog(database, suites, project_root)
    run_service = RunService(database, suites, runs)
    scheduler = Scheduler(database, SqliteScheduleRepository(), suites, run_service)
    runner = TestRunner(database, runs, executor)
    reports = ReportService(run_service, CsvReportExporter())

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(32),
        SESSION_COOKIE_SAMESITE="Strict",
        TRUSTED_HOSTS=["127.0.0.1", "localhost"],
        MAX_CONTENT_LENGTH=32768,
    )
    app.extensions["testing_system"] = SimpleNamespace(
        database=database, catalog=catalog, runs=run_service, scheduler=scheduler,
        runner=runner, reports=reports, run_repository=runs,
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

        return {"csrf_token": csrf_token, "run_labels": RUN_LABELS, "result_labels": RESULT_LABELS}

    @app.template_filter("moment")
    def moment(timestamp):
        if timestamp is None:
            return "—"
        return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%d.%m.%Y %H:%M:%S")

    @app.template_filter("time_range")
    def time_range(started_at, finished_at):
        return " — ".join(moment(timestamp) for timestamp in (started_at, finished_at) if timestamp is not None)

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
        return render_template("index.html", suites=catalog.list_suites(), runs=run_service.history(limit=5))

    @app.post("/suites")
    def create_suite():
        suite_id = catalog.create_suite(request.form.get("name", ""))
        return redirect(url_for("suite_detail", suite_id=suite_id), code=303)

    @app.get("/suites/<suite_id>")
    def suite_detail(suite_id):
        return render_template(
            "suite.html", suite=catalog.get_suite(suite_id),
            schedule=scheduler.get_schedule(suite_id), runs=run_service.history(suite_id, limit=10),
        )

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

    @app.post("/suites/<suite_id>/schedule")
    def configure_schedule(suite_id):
        scheduler.configure(suite_id, request.form.get("interval", ""), "enabled" in request.form)
        return redirect(url_for("suite_detail", suite_id=suite_id), code=303)

    @app.post("/suites/<suite_id>/runs")
    def start_run(suite_id):
        run_id = run_service.enqueue(suite_id)
        return redirect(url_for("run_detail", run_id=run_id), code=303)

    @app.get("/runs")
    def history():
        page = request.args.get("page", default=1, type=int)
        if not 1 <= page <= 1_000_000:
            abort(404)
        page_size = 50
        runs = run_service.history(limit=page_size + 1, offset=(page - 1) * page_size)
        return render_template("history.html", runs=runs[:page_size], page=page, has_next=len(runs) > page_size)

    @app.get("/runs/<run_id>")
    def run_detail(run_id):
        run = run_service.get_run(run_id)
        report = reports.generate(run_id) if run.status.terminal else None
        return render_template("run.html", run=run, report=report)

    @app.get("/runs/<run_id>/progress")
    def run_progress(run_id):
        run = run_service.get_summary(run_id)
        response = app.json.response({"status": run.status, "completed": run.completed, "total": run.total})
        response.cache_control.no_store = True
        return response

    @app.get("/runs/<run_id>/report.csv")
    def download_report(run_id):
        return Response(
            reports.export_csv(run_id), content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="run-{run_id}.csv"'},
        )

    return app
