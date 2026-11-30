import os
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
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
        with TemporaryDirectory(prefix="variant12-pytest-") as directory:
            junit = Path(directory) / "results.xml"
            output = Path(directory) / "output.txt"
            command = (
                sys.executable, "-m", "pytest", "-q", "--color=no",
                f"--junitxml={junit}", "--", f"./{test.node_id}",
            )
            try:
                with output.open("wb") as log, subprocess.Popen(
                    command, cwd=self.project_root, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=os.name == "posix",
                ) as process:
                    try:
                        code = process.wait(timeout=test.timeout)
                    except subprocess.TimeoutExpired:
                        try:
                            if os.name == "posix":
                                os.killpg(process.pid, signal.SIGKILL)
                            else:
                                process.kill()
                        except ProcessLookupError:
                            pass
                        process.wait()
                        return ResultStatus.ERROR, f"Превышен тайм-аут {test.timeout} с."
            except OSError as error:
                return ResultStatus.ERROR, f"Не удалось запустить pytest. {error}"

            try:
                if code in (0, 1):
                    return self.parse_junit(junit)
            except (OSError, ElementTree.ParseError):
                pass
            with output.open("rb") as log:
                log.seek(max(0, output.stat().st_size - 3000))
                detail = log.read().decode("utf-8", errors="replace").strip()
            return ResultStatus.ERROR, f"pytest завершился с кодом {code}.\n{detail}".rstrip()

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
