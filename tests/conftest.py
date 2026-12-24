import os

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

# Маршруты импортируют настройки при загрузке, поэтому сначала выбираем тестовую БД.
url = os.environ.get("TEST_DATABASE_URL", "")
if not url or make_url(url).database != "supportiq_test":
    raise RuntimeError("Нужна отдельная TEST_DATABASE_URL для supportiq_test")
os.environ.update(
    DATABASE_URL=url, AI_MODE="demo", AI_STRATEGY="rag", OPENAI_API_KEY="", ADMIN_PASSWORD="admin"
)


@pytest.fixture(scope="session", autouse=True)
def migrated():
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture(autouse=True)
def clean(migrated):
    from app.db import engine

    with engine.begin() as conn:
        if conn.scalar(text("select current_database()")) != "supportiq_test":
            raise RuntimeError("Остановка вне тестовой базы")
        conn.execute(
            text("TRUNCATE tickets, documents, accounts, browser_sessions RESTART IDENTITY CASCADE")
        )


@pytest.fixture
def guest():
    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def client(guest):
    auth = guest.post("/api/v1/auth/login", json={"username": "admin", "password": "admin"})
    assert auth.status_code == 200
    return guest
