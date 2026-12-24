import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import settings
from app.knowledge import index_documents
from app.main import app

QUEUE = "/api/v1/tickets"
LOGIN = "/api/v1/auth/login"


def test_restart_revokes_only_operator_sessions(monkeypatch):
    with TestClient(app) as browser:
        user = {"username": "reader", "password": "test-password"}
        assert browser.post("/api/v1/auth/register", json=user).status_code == 201
        reader_cookies = dict(browser.cookies)
        browser.cookies.clear()
        operator = {"username": "admin", "password": "admin"}
        assert browser.post(LOGIN, json=operator).status_code == 200
        operator_cookies = dict(browser.cookies)
        assert browser.get(QUEUE).status_code == 200

    monkeypatch.setattr(settings, "admin_password", SecretStr("changed-password"))
    with TestClient(app) as browser:
        browser.cookies.update(operator_cookies)
        assert browser.get(QUEUE).status_code == 401
        browser.cookies.clear()
        browser.cookies.update(reader_cookies)
        assert browser.get("/support", follow_redirects=False).status_code == 200
        assert browser.get(QUEUE).status_code == 403
        browser.cookies.clear()
        assert browser.post(LOGIN, json=operator).status_code == 401
        operator["password"] = "changed-password"
        assert browser.post(LOGIN, json=operator).status_code == 200
        assert browser.get(QUEUE).status_code == 200


@pytest.mark.parametrize("manual", [False, True], ids=["reject", "manual"])
@pytest.mark.parametrize("confirmed", [False, True], ids=["unassigned", "assigned"])
def test_discarded_suggestion_keeps_history_and_confirmed_labels(client, manual, confirmed):
    index_documents()
    letter = {"subject": "Проблема входа", "description": "Весь отдел получает ошибку 401"}
    ticket = client.post(QUEUE, json=letter).json()
    url = f"{QUEUE}/{ticket['id']}"
    if confirmed:
        edits = {"version": ticket["version"], "priority": "normal", "category": "other"}
        ticket = client.patch(url, json=edits).json()

    run = client.post(url + "/analyses", json={"version": ticket["version"]}).json()
    assert run["result"]["priority"] == "high"
    assert run["result"]["category"] == "auth"
    if manual:
        data = {"version": run["version"], "reply": "Проверим доступ вручную."}
        response = client.post(url + "/replies", json=data)
    else:
        data = {"version": run["version"], "action": "reject", "reason": "Не подходит"}
        response = client.post(f"{url}/analyses/{run['id']}/review", json=data)
    assert response.status_code == 200

    card = client.get(url).json()
    assert card["proposed_priority"] is None and card["proposed_category"] is None
    assert card["priority"] == ticket["priority"]
    assert card["category"] == ticket["category"]
    assert card["latest"]["result"] == run["result"]
    assert card["latest"]["review"] == ("superseded" if manual else "rejected")
    assert client.get(QUEUE + "?priority=high").json()["total"] == 0
    assert client.get(QUEUE + "?category=auth").json()["total"] == 0
