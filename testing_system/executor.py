import os
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
from typing import Protocol
from xml.etree import ElementTree

from .domain import ResultStatus, RunTest, TestResult


class TestExecutor(Protocol):
    def execute(self, test: RunTest) -> TestResult: ...


class PytestExecutor:
    def __init__(self, project_root: Path):
        self.project_root = project_root

    def execute(self, test: RunTest) -> TestResult:
        start = monotonic()
        status, details = self.run_pytest(test)
        duration_ms = round((monotonic() - start) * 1000)
        return TestResult(status, duration_ms, details[-4000:])

    def run_pytest(self, test):
        with TemporaryDirectory(prefix="variant12-pytest-", ignore_cleanup_errors=os.name == "nt") as directory:
            junit = Path(directory) / "results.xml"
            # On Windows the inherited log handle must not block removal of the JUnit directory.
            command = (
                sys.executable, "-m", "pytest", "-q", "--color=no",
                f"--junitxml={junit}", "--", f"./{test.node_id}",
            )
            try:
                with TemporaryFile() as log:
                    with subprocess.Popen(
                        command, cwd=self.project_root, stdout=log,
                        stderr=subprocess.STDOUT, start_new_session=os.name == "posix",
                    ) as process:
                        try:
                            code = process.wait(timeout=test.timeout)
                        except subprocess.TimeoutExpired:
                            self.terminate_tree(process)
                            process.wait()
                            return ResultStatus.ERROR, f"Превышен тайм-аут {test.timeout} с."

                    try:
                        if code in (0, 1):
                            return self.parse_junit(junit)
                    except (OSError, ElementTree.ParseError):
                        pass
                    size = log.seek(0, os.SEEK_END)
                    log.seek(max(0, size - 3000))
                    detail = log.read().decode("utf-8", errors="replace").strip()
                    return ResultStatus.ERROR, f"pytest завершился с кодом {code}.\n{detail}".rstrip()
            except OSError as error:
                return ResultStatus.ERROR, f"Не удалось запустить pytest. {error}"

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
