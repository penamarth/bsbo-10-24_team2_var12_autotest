from dataclasses import dataclass
from enum import StrEnum


class RunStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    FINISHED = "FINISHED"
    ERROR = "ERROR"

    @property
    def terminal(self) -> bool:
        return self in (self.FINISHED, self.ERROR)


class ResultStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"


class ProjectError(ValueError):
    pass


class NotFound(ProjectError):
    pass


class Conflict(ProjectError):
    pass


@dataclass(frozen=True)
class TestCase:
    id: str
    name: str
    node_id: str
    timeout: int


@dataclass(frozen=True)
class TestSuite:
    id: str
    name: str
    tests: tuple[TestCase, ...]


@dataclass(frozen=True)
class Schedule:
    id: str
    suite_id: str
    interval: int
    next_run_at: float
    enabled: bool

    def next_after(self, now: float) -> float:
        cycles = max(1, int((now - self.next_run_at) // self.interval) + 1)
        return self.next_run_at + cycles * self.interval


@dataclass(frozen=True)
class TestResult:
    status: ResultStatus
    duration_ms: int
    details: str


@dataclass(frozen=True)
class RunTest:
    case_id: str
    name: str
    node_id: str
    timeout: int
    result: TestResult | None


@dataclass(frozen=True)
class TestRun:
    id: str
    suite_id: str
    suite_name: str
    status: RunStatus
    created_at: float
    started_at: float | None
    finished_at: float | None
    schedule_id: str | None
    scheduled_for: float | None
    error_message: str | None
    total: int
    completed: int
    tests: tuple[RunTest, ...] = ()


@dataclass(frozen=True)
class Report:
    run: TestRun
    counts: dict[ResultStatus, int]
    not_run: int
