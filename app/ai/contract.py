import re
from dataclasses import dataclass, field
from typing import Annotated, Literal, Protocol

from pydantic import Field, model_validator

from app.knowledge import Hit
from app.schemas import Category, Input, Priority, Short
from app.services.tickets import Problem

Text = Annotated[str, Field(min_length=1, max_length=600)]
IDs = Annotated[list[Short], Field(max_length=3)]


class Hypothesis(Input):
    text: Text
    source_ids: IDs = Field(min_length=1)


class Result(Input):
    category: Category
    priority: Priority
    priority_reason: Text
    summary: Text
    hypotheses: list[Hypothesis] = Field(max_length=3)
    action: Literal["draft", "clarify", "escalate"]
    questions: list[Text] = Field(max_length=4)
    draft: str = Field(max_length=3000)
    source_ids: IDs

    @model_validator(mode="after")
    def safe_action(self):
        if self.action == "draft" and not (self.source_ids and self.draft):
            raise ValueError("Нет основания для ответа")
        if self.action == "clarify" and (
            not self.questions
            or self.draft != " ".join(self.questions)
            or any(not q.endswith("?") or re.search(r"[.!;]\s", q) for q in self.questions)
        ):
            raise ValueError("Допустимы только вопросы")
        if self.action == "escalate" and self.draft:
            raise ValueError("Требуется ручной разбор")
        if re.search(
            r"https?://|www\.|\[\d+\]|(?:id|идентификатор|айди)\s+(?:сотрудник|пользовател|человек)"
            r"|(?:пришлите|укажите|передайте|сообщите|отправьте)[^.!?]{0,60}(?:парол|токен|ключ|секрет)",
            " ".join([self.draft, *self.questions]),
            re.I,
        ):
            raise ValueError("Небезопасный ответ")
        return self


@dataclass
class Trace:
    hits: list[Hit] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    invalid: bool = False
    blocked: int = 0
    violations: int = 0
    model_labels: tuple[Category, Priority] | None = None


class Provider(Protocol):
    model: str
    prompt: str

    def analyze(self, text: str, strategy: str, trace: Trace) -> Result: ...


def citations(result: Result) -> set[str]:
    return set(result.source_ids).union(*(h.source_ids for h in result.hypotheses))


def validate_sources(result: Result, trace: Trace, allowed: set[str]):
    if not citations(result) <= ({h.id for h in trace.hits} & allowed):
        trace.invalid = True
        trace.violations += 1
        trace.blocked += 1
        raise Problem(502, "Ссылка не прошла проверку. Требуется ручной разбор.", "citation")
