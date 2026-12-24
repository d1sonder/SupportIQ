from sqlalchemy import String, case, cast, exists, func, or_, select
from sqlalchemy.orm import Session as DB

from app.config import OPERATOR
from app.db import Session
from app.models import Chunk, Decision, Document, Event, Run, Source, Ticket, now
from app.schemas import CATEGORIES, PRIORITIES, Change, Create, Filters


class Problem(Exception):
    def __init__(self, status: int, message: str, code: str = "conflict"):
        self.status = status
        self.message = message
        self.code = code
        super().__init__(message)


def fields(record) -> dict:
    return {col.name: getattr(record, col.name) for col in record.__table__.columns}


def require(db: DB, ticket_id: int, version: int | None = None) -> Ticket:
    t = db.get(Ticket, ticket_id, with_for_update=version is not None)
    if not t:
        raise Problem(404, "Заявка не найдена", "not_found")
    if version is not None and version != t.version:
        raise Problem(409, "Заявка уже изменилась. Обновите страницу.")
    return t


def log(db: DB, t: Ticket, message: str):
    t.version += 1
    t.updated_at = now()
    db.add(Event(ticket_id=t.id, message=message))


def create(data: Create, *, requester: str | None = None) -> dict:
    with Session.begin() as db:
        t = Ticket(**data.model_dump(), requester=requester)
        db.add(t)
        db.flush()
        db.add(Event(ticket_id=t.id, message="Заявка создана", actor=requester or OPERATOR))
        return fields(t)


def running(db: DB, t: Ticket) -> Run | None:
    return db.scalar(select(Run).where(Run.ticket_id == t.id, Run.status == "running"))


def pending(db: DB, t: Ticket) -> Run | None:
    return db.scalar(select(Run).where(Run.ticket_id == t.id, Run.review == "pending"))


def ensure_open(db: DB, t: Ticket):
    if t.status == "resolved" or running(db, t):
        raise Problem(409, "Заявка завершена или анализ ещё выполняется.")


def take(t: Ticket):
    t.assignee = t.assignee or OPERATOR
    t.status = "in_progress"


def answered(db: DB, t: Ticket) -> bool:
    return db.scalar(
        select(
            exists().where(
                Decision.ticket_id == t.id, Decision.cycle == t.cycle, Decision.reply.is_not(None)
            )
        )
    )


def change(ticket_id: int, data: Change) -> dict:
    with Session.begin() as db:
        t = require(db, ticket_id, data.version)
        messages = []
        if running(db, t):
            raise Problem(409, "Дождитесь окончания анализа.")
        if data.status:
            if data.status == "in_progress" and t.status in ("new", "resolved"):
                if t.status == "resolved":
                    if not data.reason:
                        raise Problem(422, "Укажите причину возврата.", "validation")
                    messages.append(f"Возврат в работу · {data.reason}")
                    t.cycle += 1
                else:
                    messages.append("Заявка взята в работу")
                take(t)
            elif (
                data.status == "resolved"
                and t.status == "in_progress"
                and answered(db, t)
                and not pending(db, t)
            ):
                t.status = "resolved"
                messages.append("Заявка завершена")
            else:
                raise Problem(
                    409,
                    "Недопустимый переход. Для завершения сохраните ответ и закончите проверку.",
                )
        if t.status == "resolved" and not data.status:
            raise Problem(409, "Сначала верните заявку в работу.")
        if "assignee" in data.model_fields_set:
            t.assignee = data.assignee
            messages.append(f"Исполнитель · {t.assignee or 'Не назначен'}")
        if data.category:
            t.category = data.category
            messages.append(CATEGORIES[t.category])
        if data.priority:
            t.priority = data.priority
            messages.append(f"Приоритет · {PRIORITIES[t.priority]}")
        if not messages:
            raise Problem(422, "Укажите изменения.", "validation")
        log(db, t, ", ".join(messages))
        return fields(t)


def manual(ticket_id: int, version: int, reply: str) -> dict:
    with Session.begin() as db:
        t = require(db, ticket_id, version)
        ensure_open(db, t)
        take(t)
        if previous := pending(db, t):
            previous.review = "superseded"
            t.proposed_category = t.proposed_priority = None
        db.add(Decision(ticket_id=t.id, cycle=t.cycle, kind="manual", reply=reply))
        log(db, t, "Сохранён ручной ответ")
        return fields(t)


needs_review = exists().where(Run.ticket_id == Ticket.id, Run.review == "pending")
priority = func.coalesce(Ticket.priority, Ticket.proposed_priority)
category = func.coalesce(Ticket.category, Ticket.proposed_category)


def queue(filters: Filters) -> dict:
    query = select(Ticket, needs_review.label("pending"))
    if filters.q:
        q = filters.q.lstrip("#")
        query = query.where(
            or_(
                *(
                    # В локали C lower() не всегда меняет регистр кириллицы.
                    func.translate(
                        func.lower(column),
                        "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ",
                        "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                    ).contains(q.lower(), autoescape=True)
                    for column in (Ticket.subject, Ticket.description, cast(Ticket.id, String))
                )
            )
        )
    for column, value in [
        (Ticket.status, filters.status),
        (priority, filters.priority),
        (category, filters.category),
        (needs_review, filters.pending),
    ]:
        if value is not None:
            query = query.where(column == value)
    order = {
        "recent": Ticket.updated_at.desc(),
        "oldest": Ticket.created_at,
        "number": Ticket.id.desc(),
        "priority": case({k: i for i, k in enumerate(PRIORITIES)}, value=priority, else_=5),
    }
    with Session() as db:
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        counts = db.execute(
            select(
                func.count(Ticket.id),
                func.count(Ticket.id).filter(needs_review),
                func.count(Ticket.id).filter(priority == "high"),
            )
        ).one()
        rows = db.execute(
            query.order_by(order[filters.sort], Ticket.id.desc())
            .offset((filters.page - 1) * filters.size)
            .limit(filters.size)
        )
        return {
            "items": [dict(fields(t), pending=p) for t, p in rows],
            "total": total,
            "counts": dict(zip(["all", "pending", "high"], counts, strict=True)),
        }


def card(ticket_id: int) -> dict:
    """Число запросов одинаково для новой заявки и для длинной истории."""
    with Session() as db:
        t = require(db, ticket_id)
        events = db.scalars(select(Event).where(Event.ticket_id == ticket_id).order_by(Event.id))
        decisions = [
            fields(d)
            for d in db.scalars(
                select(Decision).where(Decision.ticket_id == ticket_id).order_by(Decision.id.desc())
            )
        ]
        by_run = {d["run_id"]: d for d in decisions if d["run_id"]}
        sources = {}
        rows = db.scalars(
            select(Source)
            .join(Run)
            .join(Chunk, Source.chunk_id == Chunk.id)
            .join(Document)
            .where(Run.ticket_id == ticket_id, Document.allowed)
            .order_by(Source.rank)
        )
        for source in rows:
            snapshot = dict(source.snapshot, used=source.used, rank=source.rank)
            sources.setdefault(source.run_id, []).append(snapshot)
        runs = db.scalars(select(Run).where(Run.ticket_id == ticket_id).order_by(Run.id.desc()))
        attempts = [
            dict(fields(r), sources=sources.get(r.id, []), decision=by_run.get(r.id)) for r in runs
        ]
        return dict(
            fields(t),
            events=[fields(e) for e in events],
            decisions=decisions,
            analyses=attempts,
            latest=attempts[0] if attempts else None,
            answered=answered(db, t),
        )
