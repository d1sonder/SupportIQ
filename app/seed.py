from datetime import timedelta
from time import perf_counter

from app.ai.contract import Trace
from app.ai.demo import Demo, classify
from app.config import OPERATOR
from app.db import Session
from app.knowledge import index_documents
from app.models import Event, Run, Ticket, now
from app.services.analysis import save_result

CONTROL = "После обновления «Орбиты» до 4.2 у всех 18 сотрудников отдела продаж при входе появляется 401 Unauthorized. Вчера всё работало. Остальные отделы пока не проверяли. Как восстановить доступ?"
TOPICS = [
    ("Ошибка 401 после обновления Орбиты", CONTROL),
    (
        "Не приходят вебхуки в CRM",
        "Вебхук оплаты не приходит во внешнюю CRM. Где увидеть историю доставки?",
    ),
    (
        "Запрет на просмотр отчёта · 403",
        "Сменили роль. При открытии отчёта 403, другие страницы работают.",
    ),
    ("Импорт CSV в один столбец", "В предпросмотре CSV все поля в одном столбце."),
    (
        "Таймаут при синхронизации по API",
        "После минуты ожидания API возвращает 504. Повторять запрос?",
    ),
    ("Как отключить уведомления о задачах?", "Как настроить уведомления для одного проекта?"),
    (
        "Клиент закрывается при запуске",
        "У всего отдела не запускается клиент после установки обновления.",
    ),
    ("Восстановление пароля", "Забыл пароль, почта доступна. Как восстановить пароль?"),
    ("Выгрузка мигает фиолетовым", "Выгрузка мигает фиолетовым, код QX-778"),
    ("Сбой входа во всех филиалах", "Все пользователи получают 401 при входе в систему."),
    ("Права на новый проект", "У всего отдела 403 при доступе к новому проекту."),
    ("Задержка событий в журнале", "Вебхук приходит с задержкой в час."),
]


def seed():
    index_documents()
    start = now() - timedelta(minutes=3)
    ids = [1042, *[n for n in range(1048, 1000, -1) if n != 1042]]
    for i, tid in enumerate(ids):
        with Session() as db:
            if db.get(Ticket, tid):
                continue
        subject, description = TOPICS[i % len(TOPICS)]
        if i >= 12:
            subject += ["", " · Архив", " · Проекты", " · Аналитика"][i // 12]
        stamp = start - timedelta(minutes=i * 13)
        review = i % 4 == 1
        demo = Demo()
        trace = Trace()
        if review:
            before = perf_counter()
            result = demo.analyze(subject + "\n" + description, "rag", trace)
            duration = (perf_counter() - before) * 1000
        with Session.begin() as db:
            t = Ticket(
                id=tid,
                subject=subject,
                description=description,
                product_version="4.2",
                synthetic=True,
                created_at=stamp,
                updated_at=stamp,
            )
            if review or i % 3 == 2:
                t.status = "in_progress"
                t.assignee = OPERATOR
            if i:
                t.priority = (
                    "high"
                    if i in (2, 6, 10, 14, 18, 22, 26)
                    else ("critical" if i == 9 else ("low" if i % 12 == 5 else "normal"))
                )

                t.category = classify(subject + " " + description)[0]
            db.add(t)
            db.flush()
            db.add(Event(ticket_id=tid, message="Заявка создана", created_at=stamp))
            if review:
                run = Run(
                    ticket_id=t.id,
                    mode="demo",
                    strategy="rag",
                    model=demo.model,
                    prompt=demo.prompt,
                    started_at=stamp,
                    duration_ms=duration,
                )
                db.add(run)
                db.flush()
                save_result(db, t, run, result, trace)
                t.updated_at = stamp
                for event in db.new:
                    if isinstance(event, Event):
                        event.created_at = stamp
