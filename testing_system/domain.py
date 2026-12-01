from dataclasses import dataclass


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
