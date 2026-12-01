import sqlite3
from uuid import uuid4

from .domain import Conflict, NotFound, TestCase, TestSuite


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
