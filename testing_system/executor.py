import os
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event
from time import monotonic
from typing import Protocol
from xml.etree import ElementTree

from .domain import ResultStatus, RunTest, TestResult


class TestExecutor(Protocol):
    def execute(self, test: RunTest) -> TestResult: ...


class RunInterrupted(Exception):
    pass


class PytestExecutor:
    def __init__(self, project_root: Path, *, python: Path | None = None):
        self.project_root = project_root
        # Keep a virtual environment's executable path even when it is a symlink.
        self.python = Path(sys.executable) if python is None else Path(python).absolute()
        if python is not None and not self.python.is_file():
            raise ValueError(f"Файл интерпретатора Python не найден: {self.python}")

    def execute(self, test: RunTest) -> TestResult:
        return self.execute_cancellable(test, None)

    def execute_cancellable(self, test: RunTest, stop_event: Event | None) -> TestResult:
        start = monotonic()
        status, details = self.run_pytest(test, stop_event)
        duration_ms = round((monotonic() - start) * 1000)
        return TestResult(status, duration_ms, details[-4000:])

    def run_pytest(self, test: RunTest, stop_event: Event | None = None):
        with TemporaryDirectory(prefix="variant12-pytest-", ignore_cleanup_errors=os.name == "nt") as directory:
            junit = Path(directory) / "results.xml"
            # On Windows the inherited log handle must not block removal of the JUnit directory.
            command = (
                self.python, "-m", "pytest", "-q", "--color=no",
                f"--junitxml={junit}", "--", f"./{test.node_id}",
            )
            try:
                with TemporaryFile() as log:
                    if stop_event is not None and stop_event.is_set():
                        raise RunInterrupted
                    with subprocess.Popen(
                        command, cwd=self.project_root, stdout=log,
                        stderr=subprocess.STDOUT, start_new_session=os.name == "posix",
                    ) as process:
                        try:
                            code = self.wait_for_pytest(process, test.timeout, stop_event)
                        except RunInterrupted:
                            self.terminate_tree(process)
                            raise
                        except subprocess.TimeoutExpired:
                            self.terminate_tree(process)
                            process.wait()
                            return ResultStatus.ERROR, f"Превышен тайм-аут {test.timeout} с."

                    try:
                        if code in (0, 1):
                            status, details = self.parse_junit(junit)
                            if code == 0 or status in (ResultStatus.FAILED, ResultStatus.ERROR):
                                return status, details
                    except (OSError, ElementTree.ParseError):
                        pass
                    size = log.seek(0, os.SEEK_END)
                    log.seek(max(0, size - 3000))
                    detail = log.read().decode("utf-8", errors="replace").strip()
                    return ResultStatus.ERROR, f"pytest завершился с кодом {code}.\n{detail}".rstrip()
            except OSError as error:
                return ResultStatus.ERROR, f"Не удалось запустить pytest. {error}"

    @staticmethod
    def wait_for_pytest(process, timeout, stop_event):
        if stop_event is None:
            return process.wait(timeout=timeout)

        deadline = monotonic() + timeout
        while not stop_event.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                return process.wait(timeout=0)
            try:
                return process.wait(timeout=min(remaining, 0.1))
            except subprocess.TimeoutExpired:
                continue
        raise RunInterrupted

    @staticmethod
    def terminate_tree(process):
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
                return
            if os.name == "nt":
                try:
                    taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                    subprocess.run(
                        [taskkill, "/F", "/T", "/PID", str(process.pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW, timeout=5,
                    )
                except (KeyError, OSError, subprocess.TimeoutExpired):
                    # Still terminate pytest if the system tool is unavailable.
                    pass
            if process.poll() is None:
                process.kill()
        except ProcessLookupError:
            pass

    @staticmethod
    def parse_junit(junit):
        cases = ElementTree.parse(junit).findall(".//testcase")
        if not cases or len({(case.get("classname"), case.get("name")) for case in cases}) != 1:
            return ResultStatus.ERROR, "Укажите идентификатор ровно одного теста pytest."
        for tag, status in (
            ("error", ResultStatus.ERROR),
            ("failure", ResultStatus.FAILED),
            ("skipped", ResultStatus.SKIPPED),
        ):
            for case in cases:
                outcome = case.find(tag)
                if outcome is not None:
                    details = outcome.text or outcome.get("message") or status.value
                    return status, details.strip()
        return ResultStatus.PASSED, ""
