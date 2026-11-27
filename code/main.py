"""Учебная система автоматического тестирования. Python 3.10+, без библиотек."""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class TestResult:
    test_name: str
    status: str
    details: str = ""


class TestCase(ABC):
    """Общий интерфейс стратегии проверки."""

    def __init__(self, name: str):
        if not name.strip():
            raise ValueError("Название теста не должно быть пустым")
        self.name = name

    @abstractmethod
    def execute(self) -> None:
        """Успех — обычное завершение; неуспех — AssertionError."""
        pass


class FunctionTest(TestCase):
    """Запускает функцию, которая проверяет условие через assert."""

    def __init__(self, name: str, check: Callable[[], None]):
        super().__init__(name)
        self.check = check

    def execute(self) -> None:
        self.check()


class ValueTest(TestCase):
    """Сравнивает результат функции с ожидаемым значением."""

    def __init__(self, name: str, calculate: Callable[[], object], expected: object):
        super().__init__(name)
        self.calculate = calculate
        self.expected = expected

    def execute(self) -> None:
        actual = self.calculate()
        if actual != self.expected:
            raise AssertionError(f"Ожидалось {self.expected}, получено {actual}")


class TestSuite:
    def __init__(self, name: str):
        if not name.strip():
            raise ValueError("Название набора не должно быть пустым")
        self.name = name
        self.tests: list[TestCase] = []

    def add_test(self, test: TestCase) -> None:
        if any(existing.name == test.name for existing in self.tests):
            raise ValueError("Тест с таким названием уже добавлен")
        self.tests.append(test)

    def validate(self) -> None:
        if not self.tests:
            raise ValueError("Нельзя запустить пустой набор")


class TestRunner:
    """Выполняет любой TestCase через общий метод execute — паттерн Strategy."""

    def __init__(self):
        self.results: list[TestResult] = []

    def run(self, suite: TestSuite) -> list[TestResult]:
        suite.validate()
        self.results = []
        for test in suite.tests:
            try:
                test.execute()
                result = TestResult(test.name, "PASSED")
            except AssertionError as error:
                result = TestResult(test.name, "FAILED", str(error))
            except Exception as error:
                message = f"{type(error).__name__}: {error}"
                result = TestResult(test.name, "ERROR", message)
            self.results.append(result)
        return self.get_results()

    def get_results(self) -> list[TestResult]:
        return self.results.copy()

    def summary(self) -> str:
        if not self.results:
            return "Результатов пока нет. Сначала запустите набор тестов."
        counts = {
            status: sum(result.status == status for result in self.results)
            for status in ("PASSED", "FAILED", "ERROR")
        }
        return (
            f"Всего: {len(self.results)}; PASSED: {counts['PASSED']}; "
            f"FAILED: {counts['FAILED']}; ERROR: {counts['ERROR']}"
        )


def check_addition() -> None:
    assert 2 + 3 == 5, "Сложение работает неверно"


def broken_function() -> None:
    raise RuntimeError("Пример технической ошибки")


def check_palindrome() -> None:
    phrase = "А роза упала на лапу Азора"
    letters = phrase.lower().replace(" ", "")
    assert letters == letters[::-1], "Фраза должна читаться одинаково в обе стороны"


def main() -> None:
    suite = TestSuite("Учебные примеры")
    suite.add_test(FunctionTest("Сложение", check_addition))
    suite.add_test(ValueTest("Сравнение результата", lambda: 2 + 3, 6))
    suite.add_test(FunctionTest("Обработка исключения", broken_function))
    suite.add_test(FunctionTest("Фраза-палиндром", check_palindrome))
    numbers = [4, 9, 2, 9, 7]
    suite.add_test(ValueTest("Второй максимум", lambda: sorted(set(numbers))[-2], 7))

    runner = TestRunner()
    runner.run(suite)
    print(f"Набор: {suite.name}")
    for result in runner.get_results():
        line = f"{result.test_name}: {result.status}"
        if result.details:
            line += f" — {result.details}"
        print(line)
    print(runner.summary())


if __name__ == "__main__":
    main()