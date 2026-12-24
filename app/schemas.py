from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Category = Literal["auth", "permissions", "integration", "bug", "configuration", "other"]
Priority = Literal["low", "normal", "high", "critical"]
Status = Literal["new", "in_progress", "resolved"]
Short = Annotated[str, Field(min_length=1, max_length=120)]
Body = Annotated[str, Field(min_length=1, max_length=6000)]
CATEGORIES = {
    "auth": "Авторизация",
    "permissions": "Права доступа",
    "integration": "Интеграции",
    "bug": "Ошибка",
    "configuration": "Настройки",
    "other": "Другое",
}
PRIORITIES = {"critical": "Критический", "high": "Высокий", "normal": "Обычный", "low": "Низкий"}
STATES = {"new": "Новая", "in_progress": "В работе", "resolved": "Завершена"}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Letter(Input):
    subject: Short = Field(min_length=3, examples=["Ошибка входа 401"])
    description: Body = Field(
        min_length=5, examples=["Вход недоступен всему отделу после обновления."]
    )


class Create(Letter):
    product_version: Short = "4.2"


class Version(Input):
    version: int = Field(ge=1, examples=[1])


class Change(Version):
    status: Status | None = Field(default=None, examples=["in_progress"])
    assignee: Short | None = None
    category: Category | None = None
    priority: Priority | None = None
    reason: Body | None = None


class Reply(Version):
    reply: Body = Field(examples=["Уточните время ошибки и часовой пояс."])


class Filters(Input):
    q: str = Field(default="", max_length=120)
    status: Status | None = None
    priority: Priority | None = None
    category: Category | None = None
    pending: bool | None = None
    sort: Literal["recent", "oldest", "number", "priority"] = "recent"
    page: int = Field(1, ge=1, le=100000)
    size: int = Field(10, ge=1, le=100)
