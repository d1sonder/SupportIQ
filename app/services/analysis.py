from dataclasses import asdict
from time import perf_counter
from typing import Literal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session as DB

from app.ai.contract import Provider, Result, Trace, citations, validate_sources
from app.ai.demo import Demo
from app.config import settings
from app.db import Session
from app.knowledge import public
from app.models import Chunk, Decision, Document, Run, Source, Ticket, now
from app.schemas import Body, Version
from app.services.tickets import Problem, ensure_open, fields, log, pending, require, running, take


class Review(Version):
    action: Literal["accept", "edit", "reject"]
    reason: Body | None = None
    reply: Body | None = None


def begin(ticket_id: int, version: int, provider: Provider, strategy: str) -> tuple[int, str]:
    with Session.begin() as db:
        t = require(db, ticket_id, version)
        ensure_open(db, t)
        take(t)
        run = Run(
            ticket_id=t.id,
            mode=settings.ai_mode,
            strategy=strategy,
            model=provider.model,
            prompt=provider.prompt,
        )
        db.add(run)
        db.flush()
        log(db, t, f"Анализ №{run.id} запущен")
        return run.id, t.subject + "\n" + t.description


def fail(db: DB, t: Ticket, run: Run, message: str):
    run.status = "failed"
    run.error = message
    log(db, t, f"Анализ №{run.id} не завершён · {message}")


def expire(ticket_id: int, version: int):
    with Session.begin() as db:
        t = require(db, ticket_id, version)
        run = running(db, t)
        if not run or (now() - run.started_at).total_seconds() < settings.timeout_seconds:
            raise Problem(409, "Время ожидания не истекло или запуск окончен.")
        fail(db, t, run, "Истекло время ожидания. Можно ответить вручную.")
        return fields(t)


def supersede(db: DB, t: Ticket):
    if old := pending(db, t):
        old.review = "superseded"
        db.flush()


def save_result(db: DB, t: Ticket, run: Run, result: Result, trace: Trace):
    # За время внешнего запроса документ мог быть изменён или отозван.
    allowed = {c.id: c.digest for c, d in db.execute(public().with_for_update(read=True))}
    valid = {h.id for h in trace.hits if allowed.get(h.id) == h.digest}
    validate_sources(result, trace, valid)
    supersede(db, t)
    run.result = result.model_dump()
    run.status = "succeeded"
    run.review = "pending"
    t.proposed_category, t.proposed_priority = result.category, result.priority
    for rank, h in enumerate(trace.hits, 1):
        if h.id in valid:
            db.add(
                Source(
                    run_id=run.id,
                    chunk_id=h.id,
                    rank=rank,
                    score=h.score,
                    used=h.id in citations(result),
                    snapshot=asdict(h),
                )
            )
    log(db, t, f"Анализ №{run.id} ожидает проверки")


def analyze(
    ticket_id: int, version: int, provider: Provider | None = None, strategy: str | None = None
) -> dict:
    if provider is None:
        if settings.ai_mode == "local":
            from app.ai.local import Local

            provider = Local()
        elif settings.ai_mode == "live":
            from app.ai.live import Live

            provider = Live()
        else:
            provider = Demo()
    strategy = strategy or settings.ai_strategy
    rid, text = begin(ticket_id, version, provider, strategy)
    trace = Trace()
    started = perf_counter()
    error = None
    # Вызов модели не удерживает соединение или блокировку заявки.
    try:
        result = provider.analyze(text, strategy, trace)
    except Problem as exc:
        error = exc
    except (ValidationError, ValueError):
        error = Problem(502, "Некорректный формат ответа. Повторите анализ.", "schema")
    except Exception:
        error = Problem(502, "Сервис анализа недоступен. Можно ответить вручную.", "provider")
    with Session.begin() as db:
        t = require(db, ticket_id)
        db.refresh(t, with_for_update=True)
        run = running(db, t)
        if not run or run.id != rid:
            raise Problem(409, "Запуск уже завершён.")
        run.duration_ms = round((perf_counter() - started) * 1000, 3)
        run.usage, run.steps = trace.usage, trace.steps
        if run.duration_ms > settings.timeout_seconds * 1000:
            error = Problem(504, "Истекло время ожидания.", "timeout")
        if not error:
            try:
                save_result(db, t, run, result, trace)
            except Problem as exc:
                error = exc
        if error:
            fail(db, t, run, error.message)
        output = dict(fields(run), version=t.version)
    # Ошибку возвращаем только после фиксации неуспешной попытки.
    if error:
        raise error
    return output


def review(ticket_id: int, run_id: int, data: Review) -> dict:
    with Session.begin() as db:
        t = require(db, ticket_id, data.version)
        ensure_open(db, t)
        run = db.get(Run, run_id)
        if not run or run.ticket_id != t.id:
            raise Problem(404, "Анализ не найден.", "not_found")
        if run.review != "pending":
            raise Problem(409, "Этот черновик больше не ожидает решения.")
        original = run.result["draft"]
        reply = None
        if data.action == "reject":
            if not data.reason:
                raise Problem(422, "Укажите причину отказа.", "validation")
            kind = "rejected"
            t.proposed_category = t.proposed_priority = None
        else:
            denied = db.scalar(
                select(Source.chunk_id)
                .join(Chunk)
                .join(Document)
                .where(Source.run_id == run.id, Source.used, ~Document.allowed)
                .with_for_update(read=True)
            )
            if denied:
                raise Problem(409, "Цитата больше недоступна. Повторите анализ.")
            if run.result["action"] == "escalate":
                raise Problem(409, "Требуется ручной ответ.")
            if data.action == "edit" and (not data.reply or data.reply == original):
                raise Problem(422, "Внесите правку в ответ.", "validation")
            if data.action == "accept" and data.reply and data.reply != original:
                raise Problem(422, "Используйте сохранение правки.", "validation")
            kind = "edited" if data.action == "edit" else "accepted"
            reply = data.reply or original
            t.priority = t.priority or run.result["priority"]
            t.category = t.category or run.result["category"]
        run.review = kind
        db.add(
            Decision(
                ticket_id=t.id,
                cycle=t.cycle,
                run_id=run.id,
                kind=kind,
                reply=reply,
                reason=data.reason if kind == "rejected" else None,
            )
        )
        action = {
            "accepted": "Ответ подтверждён",
            "edited": "Ответ сохранён с правкой",
            "rejected": "Черновик отклонён",
        }[kind]
        log(db, t, f"{action} · анализ №{run.id}")
        return fields(t)
