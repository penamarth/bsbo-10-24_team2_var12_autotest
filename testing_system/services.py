import csv
import io
import logging
import re
from pathlib import Path, PurePosixPath
from threading import Event
from time import time

from .domain import Conflict, ProjectError, Report, ResultStatus, RunStatus
from .executor import RunInterrupted


logger = logging.getLogger(__name__)


def label(value, field):
    clean = value.strip()
    if not 1 <= len(clean) <= 120:
        raise ProjectError(f"{field} должно содержать от 1 до 120 символов.")
    return clean


def positive_integer(value, field, maximum):
    if not re.fullmatch(r"[0-9]{1,10}", str(value)):
        raise ProjectError(f"{field} должно быть целым числом от 1 до {maximum}.")
    number = int(value)
    if not 1 <= number <= maximum:
        raise ProjectError(f"{field} должно быть целым числом от 1 до {maximum}.")
    return number


class TestCatalog:
    def __init__(self, database, repository, project_root: Path):
        self.database = database
        self.repository = repository
        self.project_root = project_root

    def create_suite(self, name):
        with self.database.transaction(write=True) as connection:
            return self.repository.create(connection, label(name, "Название набора"))

    def add_test(self, suite_id, name, node_id, timeout):
        node_id = self.validate_node_id(node_id)
        name = label(name, "Название теста")
        timeout = positive_integer(timeout, "Ограничение времени", 600)
        with self.database.transaction(write=True) as connection:
            return self.repository.add(connection, suite_id, name, node_id, timeout)

    def remove_test(self, suite_id, case_id):
        with self.database.transaction(write=True) as connection:
            self.repository.remove(connection, suite_id, case_id)

    def validate_node_id(self, raw):
        node_id = raw.strip()
        filename, separator, selector = node_id.partition("::")
        relative_path = PurePosixPath(filename)
        if (not separator or not selector or len(node_id) > 500 or any(ord(c) < 32 for c in node_id)
                or relative_path.is_absolute() or relative_path.suffix != ".py"
                or ".." in relative_path.parts or "\\" in filename):
            raise ProjectError("Введите идентификатор pytest в формате tests/test_file.py::test_name.")
        file = (self.project_root / relative_path).resolve()
        if not file.is_relative_to(self.project_root) or not file.is_file():
            raise ProjectError("Файл теста не найден внутри выбранного проекта.")
        return f"{relative_path.as_posix()}::{selector}"

    def list_suites(self):
        with self.database.transaction() as connection:
            return self.repository.list(connection)

    def get_suite(self, suite_id):
        with self.database.transaction() as connection:
            return self.repository.find(connection, suite_id)

    def seed_demo(self):
        specs = (
            ("Успешная проверка", "demo/demo_cases.py::test_passes", 10),
            ("Падение проверки", "demo/demo_cases.py::test_fails", 10),
            ("Тайм-аут", "demo/demo_cases.py::test_times_out", 2),
        )
        return self._seed_demo_suite("Демонстрационный набор", specs)

    def seed_order_checks(self):
        specs = (
            ("Защита от дублей заказа", "demo/demo_cases.py::test_order_rejects_duplicate_id", 10),
            ("Заказ ниже порога скидки", "demo/demo_cases.py::test_order_below_discount_threshold", 10),
        )
        return self._seed_demo_suite("Проверки оформления заказа", specs)

    def _seed_demo_suite(self, suite_name, specs):
        validated = [(name, self.validate_node_id(node_id), timeout) for name, node_id, timeout in specs]
        with self.database.transaction(write=True) as connection:
            existing = connection.execute("SELECT id FROM suites WHERE name = ?", (suite_name,)).fetchone()
            if existing is not None:
                return existing["id"]
            suite_id = self.repository.create(connection, suite_name)
            for name, node_id, timeout in validated:
                self.repository.add(connection, suite_id, name, node_id, timeout)
            return suite_id


class RunService:
    def __init__(self, database, suites, runs):
        self.database = database
        self.suites = suites
        self.runs = runs

    def enqueue_in(self, connection, suite_id, now, schedule=None):
        suite = self.suites.find(connection, suite_id)
        if not suite.tests:
            raise Conflict("Добавьте хотя бы один тест перед запуском набора.")
        return self.runs.enqueue(connection, suite, now, schedule)

    def enqueue(self, suite_id):
        with self.database.transaction(write=True) as connection:
            return self.enqueue_in(connection, suite_id, time())

    def get_run(self, run_id):
        with self.database.transaction() as connection:
            return self.runs.find(connection, run_id)

    def get_summary(self, run_id):
        with self.database.transaction() as connection:
            return self.runs.find_summary(connection, run_id)

    def history(self, suite_id=None, *, limit=100, offset=0):
        with self.database.transaction() as connection:
            return self.runs.history(connection, suite_id, limit, offset)


class Scheduler:
    def __init__(self, database, repository, suites, run_service):
        self.database = database
        self.repository = repository
        self.suites = suites
        self.run_service = run_service

    def configure(self, suite_id, interval, enabled, now=None):
        interval = positive_integer(interval, "Интервал", 604800)
        now = time() if now is None else now
        with self.database.transaction(write=True) as connection:
            suite = self.suites.find(connection, suite_id)
            if enabled and not suite.tests:
                raise Conflict("Добавьте тесты, чтобы включить расписание.")
            self.repository.configure(connection, suite_id, interval, bool(enabled), now)

    def get_schedule(self, suite_id):
        with self.database.transaction() as connection:
            return self.repository.find_by_suite(connection, suite_id)

    def tick(self, now=None):
        now = time() if now is None else now
        with self.database.transaction(write=True) as connection:
            due = self.repository.find_due(connection, now)
            for schedule in due:
                self.run_service.enqueue_in(connection, schedule.suite_id, now, schedule)
                self.repository.advance(connection, schedule, now)
            return len(due)


class TestRunner:
    def __init__(self, database, repository, executor):
        self.database = database
        self.repository = repository
        self.executor = executor

    def run_next(self, stop_event: Event | None = None):
        with self.database.transaction(write=True) as connection:
            if stop_event is not None and stop_event.is_set():
                return False
            run = self.repository.claim_next(connection, time())
        if run is None:
            return False

        status = RunStatus.FINISHED
        error_message = None
        try:
            supports_stop = stop_event is not None and callable(
                getattr(type(self.executor), "execute_cancellable", None)
            )
            for test in run.tests:
                with self.database.transaction(write=True) as connection:
                    self.repository.renew(connection, run.id, time() + test.timeout + 30)
                if stop_event is not None and stop_event.is_set():
                    raise RunInterrupted
                if supports_stop:
                    result = self.executor.execute_cancellable(test, stop_event)
                else:
                    result = self.executor.execute(test)
                with self.database.transaction(write=True) as connection:
                    self.repository.save_result(connection, run.id, test.case_id, result)
        except RunInterrupted:
            status = RunStatus.ERROR
            error_message = "Тестирование прервано при остановке приложения. Сохранённые результаты доступны в истории."
        except Exception:
            logger.exception("Не удалось завершить тестирование %s", run.id)
            status = RunStatus.ERROR
            error_message = "Исполнитель прервал тестирование. Сохранённые результаты доступны в истории."
        with self.database.transaction(write=True) as connection:
            self.repository.finish(connection, run.id, time(), status, error_message)
        return True


class ReportService:
    def __init__(self, run_service, exporter):
        self.run_service = run_service
        self.exporter = exporter

    def generate(self, run_id):
        run = self.run_service.get_run(run_id)
        if not run.status.terminal:
            raise Conflict("Отчёт станет доступен после завершения тестирования.")
        counts = dict.fromkeys(ResultStatus, 0)
        for test in run.tests:
            if test.result is not None:
                counts[test.result.status] += 1
        return Report(run, counts, run.total - run.completed)

    def export_csv(self, run_id):
        return self.exporter.export(self.generate(run_id))


class CsvReportExporter:
    @staticmethod
    def safe_cell(value):
        if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    def export(self, report):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("run_id", "test_name", "node_id", "status", "duration_ms", "details"))
        for test in report.run.tests:
            result = test.result
            writer.writerow((
                report.run.id, self.safe_cell(test.name), self.safe_cell(test.node_id),
                result.status if result is not None else "NOT_RUN",
                result.duration_ms if result is not None else "",
                self.safe_cell(result.details) if result is not None else "",
            ))
        return output.getvalue().encode("utf-8-sig")
