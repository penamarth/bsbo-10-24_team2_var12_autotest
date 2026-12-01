import re
from pathlib import Path

import pytest

from testing_system.domain import RunStatus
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


def test_remove_test_preserves_queued_run(app):
    services = app.extensions["testing_system"]
    suite_id = services.catalog.create_suite("Набор")
    other_id = services.catalog.create_suite("Другой набор")
    node_id = "example_cases.py::test_first"
    case_id = services.catalog.add_test(suite_id, "Проверка", node_id, 10)
    run_id = services.runs.enqueue(suite_id)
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
    assert client.post(suite_url + "/runs", data=form).status_code == 409

    run = services.runs.get_run(run_id)
    assert run.status == RunStatus.QUEUED
    saved, = run.tests
    assert saved.case_id == case_id
    assert saved.result is None
