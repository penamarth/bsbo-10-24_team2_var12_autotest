import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS project_binding (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    root TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS suites (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    suite_id TEXT NOT NULL REFERENCES suites(id),
    name TEXT NOT NULL,
    node_id TEXT NOT NULL,
    timeout INTEGER NOT NULL CHECK(timeout > 0),
    UNIQUE (suite_id, node_id)
);
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    suite_id TEXT NOT NULL UNIQUE REFERENCES suites(id),
    interval INTEGER NOT NULL CHECK(interval > 0),
    next_run_at REAL NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1))
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    suite_id TEXT NOT NULL REFERENCES suites(id),
    suite_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('QUEUED', 'RUNNING', 'FINISHED', 'ERROR')),
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    lease_until REAL,
    schedule_id TEXT REFERENCES schedules(id),
    scheduled_for REAL,
    error_message TEXT,
    CHECK((schedule_id IS NULL) = (scheduled_for IS NULL)),
    UNIQUE (schedule_id, scheduled_for)
);
CREATE INDEX IF NOT EXISTS run_queue ON runs(status, created_at);
CREATE INDEX IF NOT EXISTS suite_history ON runs(suite_id, created_at);
CREATE TABLE IF NOT EXISTS run_tests (
    run_id TEXT NOT NULL REFERENCES runs(id),
    case_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    node_id TEXT NOT NULL,
    timeout INTEGER NOT NULL,
    PRIMARY KEY (run_id, case_id)
);
CREATE TABLE IF NOT EXISTS results (
    run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PASSED', 'FAILED', 'ERROR', 'SKIPPED')),
    duration_ms INTEGER NOT NULL CHECK(duration_ms >= 0),
    details TEXT NOT NULL,
    PRIMARY KEY (run_id, case_id),
    FOREIGN KEY (run_id, case_id) REFERENCES run_tests(run_id, case_id)
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self, project_root: Path):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
        with self.transaction(write=True) as connection:
            bound = connection.execute("SELECT root FROM project_binding WHERE id = 1").fetchone()
            if bound is None:
                connection.execute("INSERT INTO project_binding VALUES (1, ?)", (str(project_root),))
            elif Path(bound["root"]) != project_root:
                raise ValueError(
                    f"База данных «{self.path}» уже привязана к проекту «{bound['root']}». "
                    "Для другой папки укажите отдельную базу через --database."
                )

    @contextmanager
    def transaction(self, *, write=False):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
