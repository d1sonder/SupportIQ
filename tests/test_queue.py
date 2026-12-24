from app.db import engine

P = "/api/v1/tickets"
DATA = {"subject": "Нужна помощь", "description": "Не удаётся войти в кабинет"}


def test_manual(client):
    c = client.post(P, json=DATA)
    assert c.status_code == 201
    url = P + "/" + str(c.json()["id"])
    assert client.patch(url, json={"version": 1, "status": "resolved"}).status_code == 409
    assert client.patch(url, json={"version": 1, "status": "in_progress"}).status_code == 200
    assert (
        client.post(url + "/replies", json={"version": 2, "reply": "Поможем сегодня"}).status_code
        == 200
    )
    assert client.patch(url, json={"version": 3, "status": "resolved"}).status_code == 200
    engine.dispose()
    card = client.get(url).json()
    assert card["status"] == "resolved" and len(card["events"]) == 4
    assert "Поможем сегодня" in client.get("/tickets/" + str(card["id"])).text
    reopen = {"version": 4, "status": "in_progress"}
    assert client.patch(url, json=reopen).status_code == 422
    assert client.patch(url, json=dict(reopen, reason="Сбой повторился")).status_code == 200
    assert client.patch(url, json={"version": 5, "status": "resolved"}).status_code == 409


def test_queue(client):
    assert client.post(P, json={}).status_code == 422
    assert client.get(P + "/111").status_code == 404
    assert client.get(P + "?status=missing").status_code == 422
    for _ in range(3):
        client.post(P, json=DATA)
    assert (
        client.patch(
            P + "/1049", json={"version": 1, "priority": "low", "category": "auth"}
        ).status_code
        == 200
    )
    assert client.get(P + "?priority=low&category=auth").json()["total"] == 1
    page = client.get(P + "?size=2&page=2&q=кабинет").json()
    assert len(page["items"]) == 1 and page["total"] == 3
    assert client.get(P + "?q=%231049").json()["total"] == 1
    assert client.get(P + "?q=ПОМОЩЬ").json()["total"] == 3
    for path in ["/", "/docs", "/openapi.json", "/health/live", "/health/ready"]:
        assert client.get(path).status_code == 200
    assert (
        client.post(P, json=DATA, headers={"Origin": "https://unrelated.example"}).status_code
        == 403
    )
