import sqlite3
from dataclasses import replace
from uuid import uuid4

from .domain import (
    Conflict, NotFound, ResultStatus, RunStatus, RunTest, Schedule,
    TestCase, TestResult, TestRun, TestSuite,
)


def new_id():
    return uuid4().hex


class SqliteSuiteRepository:
    def create(self, connection, name):
        suite_id = new_id()
        try:
            connection.execute("INSERT INTO suites VALUES (?, ?)", (suite_id, name))
        except sqlite3.IntegrityError as error:
            raise Conflict("Набор с таким названием уже существует.") from error
        return suite_id

    def add(self, connection, suite_id, name, node_id, timeout):
        self.require(connection, suite_id)
        case_id = new_id()
        try:
            connection.execute(
                "INSERT INTO cases VALUES (?, ?, ?, ?, ?)",
                (case_id, suite_id, name, node_id, timeout),
            )
        except sqlite3.IntegrityError as error:
            raise Conflict("Этот тест уже добавлен в набор.") from error
        return case_id

    def remove(self, connection, suite_id, case_id):
        self.require(connection, suite_id)
        deleted = connection.execute(
            "DELETE FROM cases WHERE suite_id = ? AND id = ?", (suite_id, case_id),
        )
        if deleted.rowcount == 0:
            raise NotFound("Тест не найден в этом наборе.")
        connection.execute(
            """UPDATE schedules SET enabled = 0 WHERE suite_id = ?
               AND NOT EXISTS (SELECT 1 FROM cases WHERE suite_id = ?)""",
            (suite_id, suite_id),
        )

    def require(self, connection, suite_id):
        row = connection.execute("SELECT * FROM suites WHERE id = ?", (suite_id,)).fetchone()
        if row is None:
            raise NotFound("Набор тестов не найден.")
        return row

    def find(self, connection, suite_id):
        suite = self.require(connection, suite_id)
        tests = connection.execute(
            "SELECT id, name, node_id, timeout FROM cases WHERE suite_id = ? ORDER BY rowid",
            (suite_id,),
        )
        return TestSuite(suite_id, suite["name"], tuple(TestCase(**row) for row in tests))

    def list(self, connection):
        return connection.execute(
            """SELECT suites.*, COUNT(cases.id) AS test_count
               FROM suites LEFT JOIN cases ON cases.suite_id = suites.id
               GROUP BY suites.id ORDER BY suites.rowid DESC"""
        ).fetchall()


class SqliteScheduleRepository:
    @staticmethod
    def from_row(row):
        if row is not None:
            return Schedule(row["id"], row["suite_id"], row["interval"], row["next_run_at"], bool(row["enabled"]))
        return None

    def find_by_suite(self, connection, suite_id):
        row = connection.execute("SELECT * FROM schedules WHERE suite_id = ?", (suite_id,)).fetchone()
        return self.from_row(row)

    def find_due(self, connection, now):
        rows = connection.execute(
            "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at <= ? ORDER BY next_run_at",
            (now,),
        )
        return [self.from_row(row) for row in rows]

    def configure(self, connection, suite_id, interval, enabled, now):
        connection.execute(
            """INSERT INTO schedules VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(suite_id) DO UPDATE SET interval=excluded.interval,
                 next_run_at=CASE WHEN schedules.enabled = 1 AND excluded.enabled = 1
                   AND schedules.interval = excluded.interval THEN schedules.next_run_at
                   ELSE excluded.next_run_at END, enabled=excluded.enabled""",
            (new_id(), suite_id, interval, now + interval, enabled),
        )

    def advance(self, connection, schedule, now):
        connection.execute(
            "UPDATE schedules SET next_run_at = ? WHERE id = ?",
            (schedule.next_after(now), schedule.id),
        )


class SqliteRunRepository:
    summaries = """
        SELECT id, suite_id, suite_name, status, created_at, started_at, finished_at,
               schedule_id, scheduled_for, error_message,
               (SELECT COUNT(*) FROM run_tests WHERE run_id = runs.id) AS total,
               (SELECT COUNT(*) FROM results WHERE run_id = runs.id) AS completed
        FROM runs
    """

    def enqueue(self, connection, suite, now, schedule=None):
        schedule_id = schedule.id if schedule else None
        scheduled_for = schedule.next_run_at if schedule else None
        if schedule:
            existing = connection.execute(
                "SELECT id FROM runs WHERE schedule_id = ? AND scheduled_for = ?",
                (schedule_id, scheduled_for),
            ).fetchone()
            if existing is not None:
                return existing["id"]
        run_id = new_id()
        connection.execute(
            """INSERT INTO runs (id, suite_id, suite_name, status, created_at, schedule_id, scheduled_for)
               VALUES (?, ?, ?, 'QUEUED', ?, ?, ?)""",
            (run_id, suite.id, suite.name, now, schedule_id, scheduled_for),
        )
        connection.executemany(
            "INSERT INTO run_tests VALUES (?, ?, ?, ?, ?, ?)",
            ((run_id, case.id, index, case.name, case.node_id, case.timeout)
             for index, case in enumerate(suite.tests)),
        )
        return run_id

    def claim_next(self, connection, now):
        connection.execute(
            """UPDATE runs SET status = 'ERROR', finished_at = ?, lease_until = NULL,
                      error_message = 'Исполнитель прервал работу.'
               WHERE status = 'RUNNING' AND lease_until <= ?""",
            (now, now),
        )
        row = connection.execute(
            "SELECT id FROM runs WHERE status = 'QUEUED' ORDER BY created_at, rowid LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            "UPDATE runs SET status = 'RUNNING', started_at = ?, lease_until = ? WHERE id = ?",
            (now, now + 30, row["id"]),
        )
        return self.find(connection, row["id"])

    def renew(self, connection, run_id, deadline):
        cursor = connection.execute(
            "UPDATE runs SET lease_until = ? WHERE id = ? AND status = 'RUNNING'",
            (deadline, run_id),
        )
        if cursor.rowcount != 1:
            raise Conflict("Тестирование уже завершено.")

    def save_result(self, connection, run_id, case_id, result):
        cursor = connection.execute(
            """INSERT INTO results (run_id, case_id, status, duration_ms, details)
               SELECT ?, ?, ?, ?, ?
               FROM runs WHERE id = ? AND status = 'RUNNING'
               ON CONFLICT(run_id, case_id) DO NOTHING""",
            (run_id, case_id, result.status, result.duration_ms, result.details, run_id),
        )
        if cursor.rowcount != 1:
            raise Conflict("Тестирование завершено или результат уже записан.")

    def finish(self, connection, run_id, now, status, error_message=None):
        connection.execute(
            """UPDATE runs SET status = ?, finished_at = ?, lease_until = NULL, error_message = ?
               WHERE id = ? AND status = 'RUNNING'""",
            (status, now, error_message, run_id),
        )

    @staticmethod
    def summary(row):
        fields = dict(row)
        fields["status"] = RunStatus(fields["status"])
        return TestRun(**fields)

    def find_summary(self, connection, run_id):
        row = connection.execute(self.summaries + " WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise NotFound("Тестирование не найдено.")
        return self.summary(row)

    def find(self, connection, run_id):
        run = self.find_summary(connection, run_id)
        tests = connection.execute(
            """SELECT t.case_id, t.name, t.node_id, t.timeout, r.status, r.duration_ms, r.details
               FROM run_tests AS t LEFT JOIN results AS r USING (run_id, case_id)
               WHERE t.run_id = ? ORDER BY t.position""",
            (run_id,),
        )
        return replace(run, tests=tuple(self.make_test(test) for test in tests))

    @staticmethod
    def make_test(row):
        result = None
        if row["status"] is not None:
            result = TestResult(ResultStatus(row["status"]), row["duration_ms"], row["details"])
        return RunTest(row["case_id"], row["name"], row["node_id"], row["timeout"], result)

    def history(self, connection, suite_id=None, limit=100, offset=0):
        order = " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        if suite_id is None:
            rows = connection.execute(self.summaries + order, (limit, offset))
        else:
            rows = connection.execute(
                self.summaries + " WHERE suite_id = ?" + order,
                (suite_id, limit, offset),
            )
        return [self.summary(row) for row in rows]
