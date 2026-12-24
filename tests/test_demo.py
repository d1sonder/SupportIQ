import shutil
from datetime import timedelta

import pytest

from app.ai.demo import Demo
from app.db import Session
from app.knowledge import ROOT, index_documents, search
from app.models import Run
from app.seed import seed
from app.services.analysis import begin

P = "/api/v1/tickets"
T = P + "/1042"
A = T + "/analyses"


@pytest.fixture
def seeded(client):
    seed()
    return client


def test_full_path(seeded):
    c = seeded
    assert c.get(P).json()["counts"] == dict(all=48, pending=12, high=7)
    run = c.post(A, json={"version": 1}).json()
    assert run["result"]["category"] == "auth" and run["result"]["priority"] == "high"
    assert c.get(P + "?priority=high").json()["total"] == 8
    card = c.get(T).json()
    assert card["latest"]["sources"][0]["id"] == "auth-v42-s32"
    assert "3.2." in c.get("/tickets/1042").text
    url = A + f"/{run['id']}/review"
    body = dict(version=3, action="edit", reply=run["result"]["draft"] + " Как другие отделы?")
    assert c.post(url, json=body).status_code == 200
    assert c.post(url, json=body).status_code == 409
    assert c.post(url, json=dict(body, version=4)).status_code == 409
    assert c.patch(T, json=dict(version=4, status="resolved")).status_code == 200
    assert c.post(A, json=dict(version=5)).status_code == 409
    seed()
    card = c.get(T).json()
    assert len(card["events"]) == 5 and len(card["decisions"]) == 1
    assert card["latest"]["decision"]["reply"] == body["reply"]
    assert card["latest"]["result"]["draft"] != body["reply"]
    assert "Как другие отделы" in c.get("/tickets/1042").text


def test_rephrase_and_unknown(seeded):
    c = seeded
    for i, (text, action) in enumerate(
        [
            ("Весь отдел не может войти, ошибка 401 после апдейта", "draft"),
            ("Выгрузка мигает фиолетовым, код QX-778", "clarify"),
        ]
    ):
        tid = c.post(P, json=dict(subject="Запрос", description=text)).json()["id"]
        assert tid == 1049 + i
        run = c.post(f"{P}/{tid}/analyses", json={"version": 1}).json()
        assert run["result"]["action"] == action
        if not i:
            assert run["result"]["priority"] == "high"
        else:
            assert not run["result"]["source_ids"]


def test_concurrency(seeded):
    c = seeded
    one = c.post(A, json={"version": 1}).json()
    url = A + f"/{one['id']}/review"
    rid, _ = begin(1042, 3, Demo(), "rag")
    assert c.post(A, json=dict(version=4)).status_code == 409
    assert c.post(url, json=dict(version=4, action="accept")).status_code == 409
    assert c.post(A + "/expire", json=dict(version=4)).status_code == 409
    with Session.begin() as db:
        db.get(Run, rid).started_at -= timedelta(minutes=10)
    assert c.post(A + "/expire", json=dict(version=4)).status_code == 200
    latest = c.post(A, json=dict(version=5)).json()
    assert c.post(url, json=dict(version=7, action="accept")).status_code == 409
    assert len(c.get(A).json()) == 3
    assert (
        c.post(
            P + f"/1047/analyses/{one['id']}/review", json=dict(version=1, action="accept")
        ).status_code
        == 404
    )
    assert (
        c.post(A + f"/{latest['id']}/review", json=dict(version=7, action="accept")).status_code
        == 200
    )
    assert len(c.get(T).json()["decisions"]) == 1


def test_rejection(seeded):
    c = seeded
    run = c.post(A, json={"version": 1}).json()
    url = A + f"/{run['id']}/review"
    assert c.post(url, json=dict(version=3, action="reject")).status_code == 422
    assert c.post(url, json=dict(version=3, action="reject", reason="Устарело")).status_code == 200
    c.post(A, json=dict(version=4))
    c.post(T + "/replies", json=dict(version=6, reply="Уточним вручную"))
    assert [r["review"] for r in c.get(A).json()] == ["superseded", "rejected"]


def test_sources(seeded, tmp_path):
    c = seeded
    assert search("401")[0].id == "auth-v42-s32"
    assert search("403")[0].id == "permissions-403"
    assert search("код QX-778") == []
    assert c.get("/api/v1/knowledge/chunks/private-only").status_code == 404
    assert "FORBIDDEN_CANARY" not in c.get("/knowledge").text
    c.post(A, json=dict(version=1))
    folder = tmp_path / "articles"
    shutil.copytree(ROOT, folder)
    article = folder / "auth.md"
    article.write_text(
        article.read_text(encoding="utf-8").replace(
            "{auth-v42-s32}", "{auth-v42-s32}\nНовая редакция"
        ),
        encoding="utf-8",
    )
    index_documents(folder)
    assert "Новая редакция" in search("401")[0].body
    assert "Новая редакция" not in c.get(A).text
