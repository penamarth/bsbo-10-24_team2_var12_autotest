import csv
import io
import os
import re
import subprocess
import sys
import venv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep, time

import pytest

from testing_system.__main__ import default_database, main
from testing_system.domain import Conflict, ResultStatus, RunStatus, TestResult as CaseResult
from testing_system.executor import PytestExecutor
from testing_system.runtime import Runtime
from testing_system.web import create_app


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def app(tmp_path):
    app = create_app(tmp_path / "test.sqlite3", ROOT)
    app.testing = True
    return app


def csrf_from(client):
    response = client.get("/")
    return re.search(r'name="csrf" value="([^"]+)"', response.get_data(as_text=True)).group(1)


def csv_rows(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))


def test_default_database_isolated_by_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path.resolve()
    local = default_database(root)
    external = default_database(root / "external")
    assert local == Path("instance/testing.sqlite3")
    assert external == default_database(root / "external")
    assert len({local, external, default_database(root / "other")}) == 3


def test_database_records_project_and_preserves_legacy_runs(tmp_path):
    project = tmp_path / "source"
    other = tmp_path / "other"
    for folder in (project, other):
        folder.mkdir()
        (folder / "test_same.py").write_text("def test_case():\n    pass\n", encoding="utf-8")

    database = tmp_path / "test.sqlite3"
    services = create_app(database, project).extensions["testing_system"]
    suite_id = services.catalog.create_suite("Исходный набор")
    services.catalog.add_test(suite_id, "Тест", "test_same.py::test_case", 10)
    run_id = services.runs.enqueue(suite_id)
    with services.database.transaction(write=True) as connection:
        connection.execute("DROP TABLE project_binding")

    reopened = create_app(database, project).extensions["testing_system"]
    assert reopened.runs.get_run(run_id).status == RunStatus.QUEUED
    with pytest.raises(ValueError, match="уже привязана"):
        create_app(database, other)
    assert reopened.runs.get_run(run_id).status == RunStatus.QUEUED


def test_progress_does_not_load_test_details(app, monkeypatch):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.seed_demo()
    run_id = services.runs.enqueue(suite_id)

    def unexpected_details(*args):
        pytest.fail("Запрос прогресса загрузил подробности тестов")

    monkeypatch.setattr(services.run_repository, "find", unexpected_details)
    client = app.test_client()
    response = client.get(f"/runs/{run_id}/progress")
    assert response.status_code == 200
    assert response.json == {"status": "QUEUED", "completed": 0, "total": 3}
    assert response.cache_control.no_store
    assert client.get("/runs/missing/progress").status_code == 404


def test_real_manual_pytest_run_and_report(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.seed_demo()
    client = app.test_client()
    response = client.post(f"/suites/{suite_id}/runs", data={"csrf": csrf_from(client)})
    assert response.status_code == 303
    run_url = response.headers["Location"]
    progress_url = run_url + "/progress"
    report_url = run_url + "/report.csv"

    assert client.get(progress_url).json == {"status": "QUEUED", "completed": 0, "total": 3}
    assert client.get(report_url).status_code == 409
    assert services.runner.run_next()
    assert client.get(progress_url).json == {"status": "FINISHED", "completed": 3, "total": 3}
    html = client.get(run_url).get_data(as_text=True)
    assert "Скачать CSV" in html
    assert "Падение проверки" in html
    response = client.get(report_url)
    assert response.status_code == 200
    assert response.headers["Content-Disposition"].startswith("attachment;")
    rows = csv_rows(response.data)
    assert [r["status"] for r in rows] == ["PASSED", "FAILED", "ERROR"]
    assert "тайм-аут" in rows[2]["details"]
    assert [r["test_name"] for r in rows] == ["Успешная проверка", "Падение проверки", "Тайм-аут"]


def test_create_and_validate_through_forms(app):
    client = app.test_client()
    token = csrf_from(client)
    assert client.post("/suites", data={"name": "Набор"}).status_code == 400
    response = client.post("/suites", data={"csrf": token, "name": "  Набор  "})
    assert response.status_code == 303
    suite_url = response.headers["Location"]
    assert client.post(suite_url + "/runs", data={"csrf": token}).status_code == 409
    assert client.post("/suites", data={"csrf": token, "name": "Набор"}).status_code == 409
    test = {"csrf": token, "name": "Проверка", "node_id": "demo/demo_cases.py::test_passes", "timeout": "10"}
    assert client.post(suite_url + "/tests", data={**test, "node_id": "../demo/demo_cases.py::test_passes"}).status_code == 400
    assert client.post(suite_url + "/tests", data={**test, "timeout": "0"}).status_code == 400
    assert client.post(suite_url + "/tests", data=test).status_code == 303
    assert client.post(suite_url + "/tests", data=test).status_code == 409
    assert "Проверка" in client.get(suite_url).get_data(as_text=True)


def test_remove_test_preserves_queued_run_and_disables_empty_schedule(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.create_suite("Набор")
    other_id = services.catalog.create_suite("Другой набор")
    node_id = "demo/demo_cases.py::test_passes"
    case_id = services.catalog.add_test(suite_id, "Проверка", node_id, 10)
    run_id = services.runs.enqueue(suite_id)
    services.scheduler.configure(suite_id, 10, True, now=100)
    client = app.test_client()
    form = {"csrf": csrf_from(client)}
    suite_url = f"/suites/{suite_id}"
    url = f"{suite_url}/tests/{case_id}/delete"

    assert url in client.get(suite_url).get_data(as_text=True)
    assert client.post(url).status_code == 400
    assert client.post(f"/suites/{other_id}/tests/{case_id}/delete", data=form).status_code == 404
    response = client.post(url, data=form)
    assert response.status_code == 303
    assert response.headers["Location"] == suite_url
    assert client.post(url, data=form).status_code == 404
    assert not services.catalog.get_suite(suite_id).tests
    assert not services.scheduler.get_schedule(suite_id).enabled
    assert services.scheduler.tick(now=110) == 0
    assert client.post(suite_url + "/runs", data=form).status_code == 409

    assert services.runner.run_next()
    saved, = services.reports.generate(run_id).run.tests
    assert saved.case_id == case_id
    assert saved.result.status == ResultStatus.PASSED


def test_order_demo_seeds_once_and_passes(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.seed_order_checks()
    assert services.catalog.seed_order_checks() == suite_id
    run_id = services.runs.enqueue(suite_id)

    assert services.runner.run_next()
    run = services.runs.get_run(run_id)
    assert run.status == RunStatus.FINISHED
    assert [test.name for test in run.tests] == [
        "Защита от дублей заказа", "Заказ ниже порога скидки",
    ]
    assert [test.result.status for test in run.tests] == [ResultStatus.PASSED, ResultStatus.PASSED]


def test_removing_one_test_keeps_schedule_for_remaining_test(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.seed_order_checks()
    first, second = services.catalog.get_suite(suite_id).tests
    services.scheduler.configure(suite_id, 10, True, now=100)
    services.catalog.remove_test(suite_id, first.id)

    assert services.scheduler.tick(now=110) == 1
    queued, = services.runs.history(suite_id)
    remaining, = services.runs.get_run(queued.id).tests
    assert remaining.case_id == second.id


def test_concurrent_scheduler_and_persistence(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.seed_demo()
    services.scheduler.configure(suite_id, 10, True, now=100)
    assert services.scheduler.tick(now=109) == 0
    with ThreadPoolExecutor(max_workers=4) as workers:
        ticks = list(workers.map(services.scheduler.tick, [135] * 4))
    assert sum(ticks) == 1
    queued, = services.runs.history(suite_id)
    assert queued.scheduled_for == 110
    assert queued.schedule_id
    assert services.scheduler.get_schedule(suite_id).next_run_at == 140
    services.scheduler.configure(suite_id, 10, False, now=139)
    restarted = create_app(services.database.path, ROOT).extensions["testing_system"]
    assert restarted.scheduler.tick(now=200) == 0
    assert restarted.runs.get_run(queued.id).status == RunStatus.QUEUED
    assert not restarted.scheduler.get_schedule(suite_id).enabled


def test_snapshot_partial_error_and_csv(tmp_path):
    class InterruptingExecutor:
        def execute(self, test):
            if test.name != '=проверка "имени", экспорт':
                raise RuntimeError("Прерывание тестового исполнителя")
            return CaseResult(ResultStatus.PASSED, 10, 'Строка: "привет",\nпродолжение')

    app = create_app(tmp_path / "test.sqlite3", ROOT, executor=InterruptingExecutor())
    services = app.extensions["testing_system"]
    suite_id = services.catalog.create_suite("Состав")
    services.catalog.add_test(suite_id, '=проверка "имени", экспорт', "demo/demo_cases.py::test_passes", 10)
    services.catalog.add_test(suite_id, "Другой тест", "demo/demo_cases.py::test_fails", 10)
    run_id = services.runs.enqueue(suite_id)
    services.catalog.add_test(suite_id, "Добавлен позже", "demo/demo_cases.py::test_times_out", 2)
    assert services.runner.run_next()
    report = services.reports.generate(run_id)
    assert report.run.status == RunStatus.ERROR
    assert report.run.total == 2
    assert report.run.completed == 1
    assert report.not_run == 1
    rows = csv_rows(services.reports.export_csv(run_id))
    assert rows[0]["test_name"] == '\'=проверка "имени", экспорт'
    assert rows[0]["details"] == 'Строка: "привет",\nпродолжение'
    assert rows[1]["status"] == "NOT_RUN"
    assert rows[1]["duration_ms"] == ""


def test_claim_is_atomic_and_expired_run_can_be_reported(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.seed_demo()
    run_id = services.runs.enqueue(suite_id)
    now = time()

    def claim(moment):
        with services.database.transaction(write=True) as connection:
            return services.run_repository.claim_next(connection, moment)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.map(claim, [now, now])
    assert sorted(run.id for run in (first, second) if run is not None) == [run_id]
    with pytest.raises(Conflict):
        services.reports.generate(run_id)
    assert claim(now + 31) is None
    report = services.reports.generate(run_id)
    assert report.run.status == RunStatus.ERROR
    assert report.not_run == 3


@pytest.mark.skipif(os.name != "nt", reason="Проверяет завершение дерева процессов Windows")
def test_windows_timeout_stops_children_and_continues_run(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-s")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    (tmp_path / "helper.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "from time import sleep\n"
        "Path('helper.pid').write_text(str(os.getpid()), encoding='ascii')\n"
        "sleep(30)\n",
        encoding="utf-8",
    )
    (tmp_path / "test_children.py").write_text(
        "import subprocess\n"
        "import sys\n"
        "from time import sleep\n"
        "def test_slow():\n"
        "    subprocess.Popen([sys.executable, 'helper.py'], stdout=sys.__stdout__, stderr=sys.__stderr__)\n"
        "    sleep(20)\n"
        "def test_next():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    services = create_app(tmp_path / "test.sqlite3", tmp_path).extensions["testing_system"]
    suite_id = services.catalog.create_suite("Тайм-аут")
    services.catalog.add_test(suite_id, "Тест с помощником", "test_children.py::test_slow", 5)
    services.catalog.add_test(suite_id, "Следующий тест", "test_children.py::test_next", 10)
    run_id = services.runs.enqueue(suite_id)
    assert services.runner.run_next(Event())

    pid = (tmp_path / "helper.pid").read_text(encoding="ascii")
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    processes = subprocess.check_output(
        [system32 / "tasklist.exe", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
        timeout=5,
    )
    if f'"{pid}"'.encode("ascii") in processes:
        subprocess.run(
            [system32 / "taskkill.exe", "/F", "/T", "/PID", pid],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        )
        pytest.fail("Дочерний процесс теста продолжил работать после тайм-аута")

    run = services.runs.get_run(run_id)
    assert run.status == RunStatus.FINISHED
    first, second = [test.result for test in run.tests]
    assert first.status == ResultStatus.ERROR
    assert "тайм-аут" in first.details
    assert second.status == ResultStatus.PASSED


def test_real_pytest_skip_and_fixture_failure(tmp_path):
    (tmp_path / "test_outcomes.py").write_text(
        'import pytest\n'
        '@pytest.fixture\ndef broken():\n    raise RuntimeError("неисправная фикстура")\n'
        'def test_bad_fixture(broken):\n    pass\n'
        'def test_skip():\n    pytest.skip("не применимо")\n',
        encoding="utf-8",
    )
    services = create_app(tmp_path / "test.sqlite3", tmp_path, executor=PytestExecutor(tmp_path)).extensions["testing_system"]
    suite_id = services.catalog.create_suite("Исходы")
    for node in ("test_skip", "test_bad_fixture"):
        services.catalog.add_test(suite_id, node, f"test_outcomes.py::{node}", 10)
    run_id = services.runs.enqueue(suite_id)
    assert services.runner.run_next()
    run = services.runs.get_run(run_id)
    assert [test.result.status for test in run.tests] == [ResultStatus.SKIPPED, ResultStatus.ERROR]


def test_nonzero_pytest_exit_with_green_junit_is_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    (tmp_path / "conftest.py").write_text(
        "def pytest_sessionfinish(session, exitstatus):\n"
        "    if exitstatus == 0:\n"
        "        print('diagnostic from session hook')\n"
        "        session.exitstatus = 1\n",
        encoding="utf-8",
    )
    (tmp_path / "test_green.py").write_text("def test_case():\n    pass\n", encoding="utf-8")
    services = create_app(tmp_path / "test.sqlite3", tmp_path).extensions["testing_system"]
    suite_id = services.catalog.create_suite("Код выхода pytest")
    services.catalog.add_test(suite_id, "Зелёный JUnit", "test_green.py::test_case", 10)
    run_id = services.runs.enqueue(suite_id)

    assert services.runner.run_next()
    run = services.runs.get_run(run_id)
    assert run.status == RunStatus.FINISHED
    result = run.tests[0].result
    assert result.status == ResultStatus.ERROR
    assert "кодом 1" in result.details
    assert "diagnostic from session hook" in result.details


@pytest.mark.skipif(os.name != "nt", reason="Проверяет завершение дерева процессов Windows")
def test_runtime_shutdown_stops_active_tree_and_preserves_results(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    (tmp_path / "helper.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "from time import sleep\n"
        "pid_file = Path('helper.pid.tmp')\n"
        "pid_file.write_text(str(os.getpid()), encoding='ascii')\n"
        "pid_file.rename('helper.pid')\n"
        "sleep(60)\n",
        encoding="utf-8",
    )
    (tmp_path / "test_shutdown.py").write_text(
        "import os, subprocess, sys\n"
        "from pathlib import Path\n"
        "from time import sleep\n"
        "def test_first():\n"
        "    pass\n"
        "def test_active():\n"
        "    Path('pytest.pid').write_text(str(os.getpid()), encoding='ascii')\n"
        "    subprocess.Popen([sys.executable, 'helper.py'])\n"
        "    sleep(60)\n"
        "def test_next():\n"
        "    Path('unexpected').touch()\n",
        encoding="utf-8",
    )
    services = create_app(tmp_path / "test.sqlite3", tmp_path).extensions["testing_system"]
    suite_id = services.catalog.create_suite("Остановка приложения")
    for node in ("test_first", "test_active", "test_next"):
        services.catalog.add_test(suite_id, node, f"test_shutdown.py::{node}", 60)
    run_id = services.runs.enqueue(suite_id)
    queued_id = services.runs.enqueue(suite_id)
    system32 = Path(os.environ["SystemRoot"]) / "System32"

    with Runtime(services.scheduler, services.runner) as runtime:
        threads = tuple(runtime.threads)
        helper_pid = tmp_path / "helper.pid"
        deadline = monotonic() + 10
        while not helper_pid.exists() and monotonic() < deadline:
            sleep(0.05)
        assert helper_pid.exists()
        assert services.runs.get_run(run_id).status == RunStatus.RUNNING

    assert not any(thread.is_alive() for thread in threads)
    assert services.runs.get_run(queued_id).status == RunStatus.QUEUED
    assert not (tmp_path / "unexpected").exists()
    run = services.runs.get_run(run_id)
    assert run.status == RunStatus.ERROR
    assert "остановке приложения" in run.error_message
    assert run.tests[0].result.status == ResultStatus.PASSED
    assert run.tests[1].result is None
    assert run.tests[2].result is None

    for filename in ("helper.pid", "pytest.pid"):
        pid = (tmp_path / filename).read_text(encoding="ascii")
        processes = subprocess.check_output(
            [system32 / "tasklist.exe", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            timeout=5,
        )
        if f'"{pid}"'.encode("ascii") in processes:
            subprocess.run(
                [system32 / "taskkill.exe", "/F", "/T", "/PID", pid],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
            )
            pytest.fail(f"Процесс из {filename} продолжил работать после остановки приложения")


def test_stop_during_pytest_launch_reaps_process(tmp_path, monkeypatch):
    stop_event = Event()
    launch = subprocess.Popen
    processes = []

    def launch_and_stop(*args, **kwargs):
        process = launch(*args, **kwargs)
        if args[0][1:3] == ("-m", "pytest"):
            processes.append(process)
            stop_event.set()
        return process

    (tmp_path / "test_launch.py").write_text(
        "from time import sleep\ndef test_case():\n    sleep(60)\n", encoding="utf-8"
    )
    services = create_app(tmp_path / "test.sqlite3", tmp_path).extensions["testing_system"]
    suite_id = services.catalog.create_suite("Остановка при запуске")
    services.catalog.add_test(suite_id, "Тест", "test_launch.py::test_case", 60)
    run_id = services.runs.enqueue(suite_id)
    monkeypatch.setattr(subprocess, "Popen", launch_and_stop)

    assert services.runner.run_next(stop_event)
    assert len(processes) == 1
    assert processes[0].poll() is not None
    assert services.runs.get_run(run_id).status == RunStatus.ERROR
    next_run = services.runs.enqueue(suite_id)
    assert not services.runner.run_next(stop_event)
    assert services.runs.get_run(next_run).status == RunStatus.QUEUED


def test_cli_runs_pytest_with_explicit_project_python(tmp_path, monkeypatch):
    from flask import Flask

    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    project = tmp_path / "external"
    project.mkdir()
    environment = project / ".venv"
    venv.EnvBuilder(symlinks=os.name != "nt").create(environment)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site_packages = Path(subprocess.check_output(
        [python, "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True
    ).strip())
    # Reuse the installed pytest without installing anything from the network.
    (site_packages / "pytest-for-regression.pth").write_text(
        str(Path(pytest.__file__).resolve().parents[1]) + "\n", encoding="utf-8"
    )
    (site_packages / "external_project_dependency.py").write_text("VALUE = 42\n", encoding="utf-8")
    (project / "test_external.py").write_text(
        "import external_project_dependency\n"
        "def test_case():\n"
        "    assert external_project_dependency.VALUE == 42\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", [
        "testing_system", "--project", "external", "--database", "cli.sqlite3",
        "--python", str(python.relative_to(tmp_path)),
    ])

    def exercise_app(app, **_):
        services = app.extensions["testing_system"]
        suite_id = services.catalog.create_suite("Внешний проект")
        services.catalog.add_test(suite_id, "Импорт зависимости", "test_external.py::test_case", 10)
        run_id = services.runs.enqueue(suite_id)
        deadline = monotonic() + 10
        run = services.runs.get_run(run_id)
        while not run.status.terminal and monotonic() < deadline:
            sleep(0.05)
            run = services.runs.get_run(run_id)
        assert run.status == RunStatus.FINISHED
        assert run.tests[0].result.status == ResultStatus.PASSED, run.tests[0].result.details

    monkeypatch.setattr(Flask, "run", exercise_app)
    main()


def test_execute_only_strategy_keeps_completed_result_when_stopping(tmp_path):
    stop_event = Event()

    class Executor:
        def execute(self, test):
            assert test.name == "Первый"
            stop_event.set()
            return CaseResult(ResultStatus.PASSED, 0, "")

    (tmp_path / "test_custom.py").touch()
    services = create_app(
        tmp_path / "test.sqlite3", tmp_path, executor=Executor()
    ).extensions["testing_system"]
    suite_id = services.catalog.create_suite("Подменный исполнитель")
    services.catalog.add_test(suite_id, "Первый", "test_custom.py::test_first", 10)
    services.catalog.add_test(suite_id, "Второй", "test_custom.py::test_second", 10)
    run_id = services.runs.enqueue(suite_id)

    assert services.runner.run_next(stop_event)
    run = services.runs.get_run(run_id)
    assert run.status == RunStatus.ERROR
    assert "остановке приложения" in run.error_message
    assert run.tests[0].result.status == ResultStatus.PASSED
    assert run.tests[1].result is None
