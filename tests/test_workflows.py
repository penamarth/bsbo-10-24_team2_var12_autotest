import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import time

import pytest

from testing_system.domain import ResultStatus, RunStatus
from testing_system.executor import PytestExecutor
from testing_system.web import create_app


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def app(tmp_path):
    (tmp_path / "example_cases.py").write_text(
        "def test_first():\n    pass\ndef test_second():\n    pass\n", encoding="utf-8",
    )
    app = create_app(tmp_path / "test.sqlite3", tmp_path)
    app.testing = True
    return app


def csrf_from(client):
    response = client.get("/")
    return re.search(r'name="csrf" value="([^"]+)"', response.get_data(as_text=True)).group(1)


def test_create_and_validate_through_forms(app):
    client = app.test_client()
    token = csrf_from(client)
    assert client.post("/suites", data={"name": "Набор"}).status_code == 400
    response = client.post("/suites", data={"csrf": token, "name": "  Набор  "})
    assert response.status_code == 303
    suite_url = response.headers["Location"]
    assert client.post(suite_url + "/runs", data={"csrf": token}).status_code == 409
    assert client.post("/suites", data={"csrf": token, "name": "Набор"}).status_code == 409
    test = {"csrf": token, "name": "Проверка", "node_id": "example_cases.py::test_first", "timeout": "10"}
    assert client.post(suite_url + "/tests", data={**test, "node_id": "../example_cases.py::test_first"}).status_code == 400
    assert client.post(suite_url + "/tests", data={**test, "timeout": "0"}).status_code == 400
    assert client.post(suite_url + "/tests", data=test).status_code == 303
    assert client.post(suite_url + "/tests", data=test).status_code == 409
    assert "Проверка" in client.get(suite_url).get_data(as_text=True)


def test_remove_test_preserves_queued_run_and_disables_empty_schedule(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.create_suite("Набор")
    other_id = services.catalog.create_suite("Другой набор")
    node_id = "example_cases.py::test_first"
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
    saved, = services.runs.get_run(run_id).tests
    assert saved.case_id == case_id
    assert saved.result.status == ResultStatus.PASSED


def test_removing_one_test_keeps_schedule_for_remaining_test(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.create_suite("Набор")
    first = services.catalog.add_test(suite_id, "Первый", "example_cases.py::test_first", 10)
    second = services.catalog.add_test(suite_id, "Второй", "example_cases.py::test_second", 10)
    services.scheduler.configure(suite_id, 10, True, now=100)
    services.catalog.remove_test(suite_id, first)

    assert services.scheduler.tick(now=110) == 1
    queued, = services.runs.history(suite_id)
    remaining, = services.runs.get_run(queued.id).tests
    assert remaining.case_id == second


def test_concurrent_scheduler_and_persistence(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.create_suite("Набор")
    services.catalog.add_test(suite_id, "Первый", "example_cases.py::test_first", 10)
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


def test_claim_is_atomic_and_expires(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.create_suite("Набор")
    services.catalog.add_test(suite_id, "Первый", "example_cases.py::test_first", 10)
    run_id = services.runs.enqueue(suite_id)
    now = time()

    def claim(moment):
        with services.database.transaction(write=True) as connection:
            return services.run_repository.claim_next(connection, moment)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.map(claim, [now, now])
    assert sorted(run.id for run in (first, second) if run is not None) == [run_id]
    assert services.runs.get_run(run_id).status == RunStatus.RUNNING
    assert claim(now + 31) is None
    run = services.runs.get_run(run_id)
    assert run.status == RunStatus.ERROR
    assert run.completed == 0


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
