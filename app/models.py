from datetime import UTC, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import OPERATOR


def now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), dict: JSON, list: JSON}


class Account(Base):
    __tablename__ = "accounts"
    # Ключ не зависит от регистра, для показа сохраняем написание при регистрации.
    login: Mapped[str] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)


class BrowserSession(Base):
    __tablename__ = "browser_sessions"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    username: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(index=True)


class Ticket(Base):
    __tablename__ = "tickets"
    id: Mapped[int] = mapped_column(Identity(start=1049), primary_key=True)
    subject: Mapped[str]
    description: Mapped[str]
    product_version: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now)
    version: Mapped[int] = mapped_column(default=1)
    cycle: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(default="new")
    assignee: Mapped[str | None]
    requester: Mapped[str | None] = mapped_column(ForeignKey("accounts.username"))
    category: Mapped[str | None]
    priority: Mapped[str | None]
    proposed_category: Mapped[str | None]
    proposed_priority: Mapped[str | None]
    synthetic: Mapped[bool] = mapped_column(default=False)
    __table_args__ = (CheckConstraint("status in ('new','in_progress','resolved')"),)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(default=now)
    actor: Mapped[str] = mapped_column(default=OPERATOR)
    message: Mapped[str]


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    actor: Mapped[str] = mapped_column(default=OPERATOR)
    started_at: Mapped[datetime] = mapped_column(default=now)
    status: Mapped[str] = mapped_column(default="running")
    review: Mapped[str | None]
    result: Mapped[dict | None]
    error: Mapped[str | None]
    mode: Mapped[str]
    strategy: Mapped[str]
    model: Mapped[str]
    prompt: Mapped[str]
    duration_ms: Mapped[float | None]
    usage: Mapped[dict] = mapped_column(default=dict)
    steps: Mapped[list] = mapped_column(default=list)
    __table_args__ = (
        Index("one_running", "ticket_id", unique=True, postgresql_where=text("status='running'")),
        Index("one_pending", "ticket_id", unique=True, postgresql_where=text("review='pending'")),
        CheckConstraint("status in ('running','succeeded','failed')"),
        CheckConstraint("review in ('pending','accepted','edited','rejected','superseded')"),
    )


class Decision(Base):
    __tablename__ = "decisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    cycle: Mapped[int]
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), unique=True)
    actor: Mapped[str] = mapped_column(default=OPERATOR)
    created_at: Mapped[datetime] = mapped_column(default=now)
    kind: Mapped[str]
    reply: Mapped[str | None]
    reason: Mapped[str | None]


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(primary_key=True)
    title: Mapped[str]
    kind: Mapped[str]
    version: Mapped[str]
    allowed: Mapped[bool]


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[str] = mapped_column(primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"))
    heading: Mapped[str]
    body: Mapped[str]
    digest: Mapped[str]
    active: Mapped[bool]
    embedding: Mapped[list | None] = mapped_column(Vector())
    index_key: Mapped[str | None]


class Source(Base):
    __tablename__ = "sources"
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id"), primary_key=True)
    rank: Mapped[int]
    score: Mapped[float]
    used: Mapped[bool]
    snapshot: Mapped[dict]
    __table_args__ = (UniqueConstraint("run_id", "rank"),)
