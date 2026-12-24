from datetime import timedelta
from statistics import median

from sqlalchemy import func, select

from app.db import Session
from app.models import Decision, Run, Ticket, now


def ratio(n: int, d: int):
    return round(n / d, 4) if d else None


def total(values):
    values = list(values)
    return round(sum(values), 9) if values and None not in values else None


def summary(days: int = 30) -> dict:
    since = now() - timedelta(days=days)
    with Session() as db:
        pairs = db.execute(
            select(Ticket.created_at, func.min(Decision.created_at))
            .join(Decision)
            .where(Ticket.created_at >= since, Decision.reply.is_not(None))
            .group_by(Ticket.id)
        )
        times = [(end - start).total_seconds() for start, end in pairs]
        reviews = list(
            db.scalars(
                select(Decision.kind).where(
                    Decision.run_id.is_not(None), Decision.created_at >= since
                )
            )
        )
        runs = list(db.scalars(select(Run).where(Run.started_at >= since, Run.status != "running")))
        durations = [r.duration_ms for r in runs if r.duration_ms is not None]
        return dict(
            days=days,
            replies=len(times),
            first_seconds=median(times) if times else None,
            reviews=len(reviews),
            shares={
                k: ratio(reviews.count(k), len(reviews)) for k in ("accepted", "edited", "rejected")
            },
            runs=len(runs),
            latencies=len(durations),
            median_ms=median(durations) if durations else None,
            cost_usd=total(0 if r.mode in {"demo", "local"} else r.usage.get("cost") for r in runs),
        )
