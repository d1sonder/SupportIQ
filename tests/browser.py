"""Сквозной тест только на отдельной supportiq_test. Запуск из корня проекта."""

import os
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from playwright.sync_api import sync_playwright
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
ROOT = "http://127.0.0.1:8129"


def prepare():
    url = os.environ["TEST_DATABASE_URL"]
    if make_url(url).database != "supportiq_test":
        raise RuntimeError("Нужна supportiq_test")
    os.environ.update(
        DATABASE_URL=url,
        AI_MODE="demo",
        AI_STRATEGY="rag",
        ADMIN_PASSWORD="admin",
        OPENAI_API_KEY="",
    )
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from app.db import engine
    from app.seed import seed

    command.upgrade(Config("alembic.ini"), "head")
    with engine.begin() as conn:
        if conn.scalar(text("select current_database()")) != "supportiq_test":
            raise RuntimeError("Остановка вне тестовой базы")
        conn.execute(
            text("TRUNCATE tickets, documents, accounts, browser_sessions RESTART IDENTITY CASCADE")
        )
    seed()


def check(page):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: errors.append(r.url) if not r.url.startswith(ROOT) else None)
    page.set_default_timeout(10000)
    page.goto(ROOT)
    shots = Path(os.environ.get("SUPPORTIQ_SCREENSHOTS", "docs/screens"))
    shots.mkdir(parents=True, exist_ok=True)

    def sizes(name):
        for width in [390, 1024, 1440]:
            page.set_viewport_size(dict(width=width, height=960))
            page.screenshot(path=str(shots / f"{name}-{width}.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                name,
                width,
            )

    def button(name):
        page.get_by_role("button", name=name, exact=True).click()

    def submit(name):
        with page.expect_navigation():
            button(name)

    def credentials(username, password):
        page.locator("#username").fill(username)
        page.locator("#password").fill(password)

    assert page.url == ROOT + "/login"
    sizes("login")
    page.get_by_role("link", name="Зарегистрироваться").click()
    sizes("register")
    credentials("Ирина", "test-user-42")
    submit("Зарегистрироваться")
    assert page.url == ROOT + "/support"
    sizes("contact")
    page.goto(ROOT + "/tickets/1042")
    assert page.url == ROOT + "/support"
    submit("Выйти")
    credentials("admin", "admin")
    submit("Войти")
    assert page.url == ROOT + "/"
    sizes("queue")
    page.get_by_text("На проверке 12", exact=False).first.click()
    assert "pending=true" in page.url
    page.get_by_text("Всего 48").click()
    page.get_by_text("Высокий приоритет 7").click()
    page.get_by_text("Сбросить", exact=True).click()
    button("Фильтры")
    page.get_by_role("combobox", name="Статус").select_option("in_progress")
    button("Применить")
    assert "status=in_progress" in page.url
    page.get_by_text("Сбросить", exact=True).click()
    page.get_by_text("Далее", exact=False).click()
    assert "page=2" in page.url
    page.get_by_label("Поиск").fill("1042")
    button("Найти")
    page.get_by_text("#1042", exact=True).click()
    submit("Запустить анализ")
    # Назначение исполнителя не должно утверждать предложенные метки.
    page.get_by_text("Изменить атрибуты").click()
    assert page.get_by_role("combobox", name="Категория").input_value() == ""
    assert page.get_by_role("combobox", name="Приоритет").input_value() == ""
    page.get_by_label("Исполнитель").fill("Артём")
    submit("Сохранить атрибуты")
    page.get_by_text("Изменения сохранены", exact=True).wait_for()
    ticket = page.request.get(ROOT + "/api/v1/tickets/1042").json()
    assert ticket["category"] is None and ticket["priority"] is None
    assert ticket["proposed_category"] == "auth" and ticket["proposed_priority"] == "high"
    page.get_by_text("Авторизация · Предварительно", exact=True).wait_for()
    page.get_by_text("Высокий · Предварительно", exact=True).wait_for()
    page.locator(".source summary").first.click()
    sizes("card")
    box = page.locator(".review textarea")
    updated = box.input_value() + " Затронуты ли другие отделы?"
    box.fill(updated)
    page.locator(".attempt a").first.click()
    assert box.input_value() == updated
    page.route("**/review", lambda route: route.abort(), times=1)
    button("Подтвердить с правкой")
    page.get_by_text("Не удалось получить ответ", exact=False).wait_for()
    assert box.input_value() == updated
    submit("Подтвердить с правкой")
    page.get_by_text("Ответ сохранён. Клиенту ничего не отправлено").wait_for()
    page.reload()
    page.get_by_text(updated, exact=True).wait_for()
    page.get_by_text("Исходный черновик").wait_for()
    submit("Завершить заявку")
    page.get_by_label("Причина возврата").fill("Повтор")
    submit("Вернуть в работу")
    page.get_by_text("К очереди").click()
    assert "q=1042" in page.url
    page.set_viewport_size(dict(width=390, height=844))
    button("Создать заявку")
    page.get_by_label("Тема").fill("Сбой выгрузки")
    page.get_by_label("Описание").fill("Выгрузка мигает фиолетовым, код QX-778")
    submit("Создать")
    submit("Взять в работу")
    submit("Запустить анализ")
    page.get_by_text("Недостаточно сведений", exact=False).wait_for()
    page.get_by_text("Отклонить предложение").click()
    page.get_by_label("Причина отказа").fill("Нет инструкции")
    submit("Отклонить")
    page.get_by_text("Ответить вручную").click()
    page.get_by_label("Ручной ответ").fill("Передано специалисту")
    submit("Сохранить ответ")
    submit("Повторить анализ")
    submit("Подтвердить ответ")
    page.get_by_text("Изменить атрибуты").click()
    page.get_by_role("combobox", name="Приоритет").select_option("high")
    submit("Сохранить атрибуты")
    button("Меню")
    page.get_by_role("link", name="База знаний").click()
    page.locator(".kb-item").last.click()
    assert page.locator(".kb-item").last.get_attribute("aria-current") == "page"
    assert page.locator("article h3").inner_text() == page.locator(".kb-item").last.inner_text()
    sizes("knowledge")
    page.set_viewport_size(dict(width=390, height=844))
    page.get_by_role("link", name="К разделам").click()
    page.get_by_label("Поиск").fill("403")
    button("Найти")
    page.locator("article").get_by_text("Роли и права доступа").wait_for()
    button("Меню")
    page.get_by_role("link", name="Метрики").click()
    page.get_by_text("Проверка сотрудником").wait_for()
    page.goto(ROOT + "/docs")
    page.locator(".opblock").first.wait_for()
    page.set_viewport_size(dict(width=1440, height=960))
    page.goto(ROOT)
    submit("Выйти")
    credentials("Ирина", "test-user-42")
    submit("Войти")
    page.locator("#subject").fill("Письмо из формы")
    page.locator("#description").fill("Вчера был доступ, теперь ошибка 403.")
    button("Отправить обращение")
    page.locator("#receipt").wait_for()
    sizes("receipt")
    ticket_id = page.locator("#ticket-id").inner_text()
    assert ticket_id.isdigit()
    button("Написать ещё")
    assert not page.locator("#subject").input_value()
    submit("Выйти")
    credentials("admin", "admin")
    submit("Войти")
    page.goto(ROOT + "/tickets/" + ticket_id)
    page.get_by_text("Письмо из формы", exact=True).wait_for()
    page.get_by_text("Ирина", exact=False).first.wait_for()
    assert not errors, errors


if __name__ == "__main__":
    prepare()
    server = uvicorn.Server(
        uvicorn.Config("app.main:app", host="127.0.0.1", port=8129, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started and httpx.get(ROOT + "/health/ready", trust_env=False).is_success
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                channel=os.getenv("BROWSER_CHANNEL", "chrome"), headless=True
            )
            check(browser.new_page())
            browser.close()
        print("Browser OK")
    finally:
        server.should_exit = True
        thread.join(5)
