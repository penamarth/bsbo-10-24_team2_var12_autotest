from dataclasses import dataclass, field

from werkzeug.exceptions import Conflict

KINDS = {"single": "Один вариант", "multiple": "Несколько вариантов", "written": "Письменный ответ"}


@dataclass
class Quiz:
    id: int
    author_id: int
    title: str
    status: str
    locked: bool

    def ensure_editable(self):
        if self.locked:
            raise Conflict("Контрольная уже назначена. Её содержание зафиксировано.")


@dataclass
class Choice:
    text: str
    is_correct: bool
    id: int | None = None


@dataclass
class Question:
    text: str
    position: int
    kind: str
    max_points: int
    choices: list[Choice] = field(default_factory=list)
    id: int | None = None

    def validate(self):
        if not self.text.strip():
            raise ValueError("Введите условие вопроса.")
        if self.kind not in KINDS:
            raise ValueError("Выберите тип вопроса.")
        if self.max_points < 1 or self.position < 1:
            raise ValueError("Порядок и максимальный балл должны быть больше нуля.")
        if self.kind == "written":
            if self.choices:
                raise ValueError("У письменного вопроса не должно быть вариантов.")
            return
        if not self.choices or any(not c.text.strip() for c in self.choices):
            raise ValueError("Заполните варианты ответа.")
        correct = sum(c.is_correct for c in self.choices)
        if self.kind == "single" and correct != 1:
            raise ValueError("Ключ ответа должен содержать ровно один верный вариант.")
        if self.kind == "multiple" and not correct:
            raise ValueError("Отметьте в ключе хотя бы один верный вариант.")

    def for_student(self):
        return {
            "id": self.id, "text": self.text, "position": self.position,
            "kind": self.kind, "max_points": self.max_points,
            "choices": [{"id": c.id, "text": c.text} for c in self.choices],
        }

    def scoring_key(self):
        return {"kind": self.kind, "max_points": self.max_points,
                "correct_ids": {c.id for c in self.choices if c.is_correct}}
