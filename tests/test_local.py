import json

import httpx
import pytest

from app.ai.contract import Trace
from app.ai.labels import Labels, check_labels, scope_hint
from app.ai.local import Local
from app.config import Settings
from app.knowledge import index_documents
from app.seed import CONTROL
from app.services.tickets import Problem

ADDRESS = "http://127.0.0.1:11434"
RESULT = {
    "category": "auth",
    "priority": "high",
    "priority_reason": "Не может работать отдел из 18 человек.",
    "summary": "После обновления при входе возникает ошибка 401.",
    "hypotheses": [
        {"text": "Возможна старая сессия.", "source_ids": ["auth-v42-s32"]},
    ],
    "questions": ["Затронуты ли другие отделы?"],
    "action": "draft",
    "draft": "Удаётся ли одному сотруднику войти в приватном окне?",
    "source_ids": ["auth-v42-s32"],
}


def local(handler, url=ADDRESS, first=None):
    def respond(request):
        body = json.loads(request.content)
        if "category" in body["format"]["properties"]:
            return first(request) if first else completion(RESULT, labels=True)
        return handler(request)

    cfg = Settings(_env_file=None, ai_mode="local", ai_strategy="rag", ollama_url=url)
    return Local(cfg, httpx.MockTransport(respond))


def completion(result, reason="stop", labels=False):
    result = {k: v for k, v in result.items() if (k in Labels.model_fields) == labels}
    return httpx.Response(
        200,
        json={
            "model": "qwen2.5:7b",
            "done": True,
            "done_reason": reason,
            "message": {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)},
            "prompt_eval_count": 408,
            "eval_count": 83,
        },
    )


def test_local_rag():
    index_documents()
    trace = Trace()

    def classify(request):
        body = json.loads(request.content)
        assert set(body["format"]["properties"]) == set(Labels.model_fields)
        inputs = json.loads(body["messages"][1]["content"])
        assert set(inputs) == {"ticket", "scope"}
        assert "401" in inputs["ticket"] and "группа" in inputs["scope"]
        assert "user@example.org" not in str(inputs) and "abcdef123" not in str(inputs)
        return completion(RESULT, labels=True)

    def reply(request):
        assert request.method == "POST" and request.url == ADDRESS + "/api/chat"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["stream"] is False and body["model"] == "qwen2.5:7b"
        assert not Labels.model_fields.keys() & body["format"]["properties"].keys()
        sources = body["format"]["properties"]["source_ids"]["items"]["enum"]
        assert sources == [h.id for h in trace.hits]
        assert "auth-v42-s32" in sources and len(sources) <= 3
        context = json.loads(body["messages"][1]["content"])
        assert "[скрыто]" not in str(context["documents"])
        assert "[скрыто]" in context["ticket"]
        assert [doc["id"] for doc in context["documents"]] == sources
        assert "401" in context["ticket"]
        for secret in ("FORBIDDEN_CANARY", "private-only", "user@example.org", "abcdef123"):
            assert secret not in request.content.decode()
        return completion(RESULT)

    answer = local(reply, first=classify).analyze(
        CONTROL + " user@example.org пароль:abcdef123", "rag", trace
    )
    assert answer.model_dump() == RESULT
    assert trace.usage["input"] == 816 and trace.usage["output"] == 166
    assert trace.usage["cost"] == 0 and trace.usage["calls"] == 2


def test_invalid_labels_stop_before_draft():
    model = local(
        lambda req: pytest.fail("Запрос черновика не ожидался"),
        first=lambda req: completion(dict(RESULT, priority="urgent"), labels=True),
    )
    trace = Trace()
    with pytest.raises(Problem) as issue:
        model.analyze(CONTROL, "rag", trace)
    assert issue.value.code == "schema" and trace.usage["calls"] == 1


def test_scope_is_separate_from_request_counts():
    assert "группа" in scope_hint("Не могут войти 7 пользователей")
    assert "группа" in scope_hint("Проблема у всех сотрудников отдела")
    assert "вся организация" in scope_hint("В каждом филиале ошибка")
    assert "все пользователи" in scope_hint("У всех пользователей таймаут")
    assert "группа" not in scope_hint("504, пробовал 12 раз, ожидал 120 секунд")


@pytest.mark.parametrize(
    "ticket, initial, expected",
    [
        ("Ошибка 401 при входе\n" + CONTROL, "permissions", "auth"),
        ("Запрет доступа\nОтчёт возвращает 403", "auth", "permissions"),
        ("401 сотрудник не получает рассылку", "configuration", "configuration"),
        ("Заявка 403 закрыта, пароль забыт", "auth", "auth"),
        ("Сначала код 401, затем 403", "other", "other"),
        ("Сейчас не ошибка 401, у нас проблема с правами", "permissions", "permissions"),
    ],
)
def test_http_status_requires_unambiguous_context(ticket, initial, expected):
    suggestion = Labels(category=initial, priority="normal", priority_reason="Неизвестно")
    assert check_labels(ticket, suggestion).category == expected


@pytest.mark.parametrize(
    "text, category, priority, expected_category, expected_priority",
    [
        ("Сбой у всех сотрудников отдела", "bug", "critical", "bug", "high"),
        ("На входе у всех пользователей 401", "auth", "high", "auth", "critical"),
        ("Не у всех пользователей 401", "auth", "high", "auth", "high"),
        ("Сбой не во всей компании. В нашем филиале нет входа.", "auth", "high", "auth", "high"),
        ("В группе из 50 человек только я не могу войти", "auth", "high", "auth", "normal"),
        ("У шестерых коллег отказ в доступе", "permissions", "normal", "permissions", "high"),
        ("Где выбрать язык профиля?", "configuration", "normal", "configuration", "low"),
        ("Ответ API 502", "bug", "normal", "integration", "normal"),
        ("Вопрос об импорте CSV", "configuration", "low", "integration", "normal"),
        (
            "При импорте CSV отказано в доступе, 403",
            "permissions",
            "normal",
            "permissions",
            "normal",
        ),
        ("Как поменять часовой пояс?", "configuration", "normal", "configuration", "low"),
        (
            "Как сменить язык? Кнопка не работает",
            "configuration",
            "normal",
            "configuration",
            "normal",
        ),
    ],
)
def test_policy(text, category, priority, expected_category, expected_priority):
    proposed = Labels(category=category, priority=priority, priority_reason="Тест")
    checked = check_labels(text, proposed)
    assert (checked.category, checked.priority) == (expected_category, expected_priority)
    assert ("Qwen" in checked.priority_reason) == (checked != proposed)
    assert (proposed.category, proposed.priority) == (category, priority)


def test_operator_uses_local_model(client, monkeypatch):
    from app.config import settings

    index_documents()
    monkeypatch.setattr(settings, "ai_mode", "local")

    def reply(self, body, deadline):
        assert body["model"] == "qwen2.5:7b"
        assert "401" in body["messages"][1]["content"]
        return completion(RESULT, labels="category" in body["format"]["properties"]).json()

    monkeypatch.setattr(Local, "_chat", reply)
    response = client.post("/api/v1/tickets", json={"subject": "Сбой", "description": CONTROL})
    address = f"/api/v1/tickets/{response.json()['id']}"
    run = client.post(address + "/analyses", json={"version": 1}).json()
    assert run["model"] == "qwen2.5:7b"
    assert run["mode"] == "local" and run["review"] == "pending"
    card = client.get(address).json()
    assert card["latest"]["result"] == RESULT
    assert card["decisions"] == []
    assert any(s["id"] == "auth-v42-s32" and s["used"] for s in card["latest"]["sources"])


@pytest.mark.parametrize("strategy", ["rag", "baseline"])
def test_local_no_sources(strategy):
    index_documents()

    def reply(request):
        body = json.loads(request.content)
        assert "draft" not in body["format"]["properties"]["action"]["enum"]
        assert not json.loads(body["messages"][1]["content"])["documents"]
        return completion(
            dict(
                RESULT,
                action="clarify",
                draft="",
                hypotheses=[],
                source_ids=[],
                questions=["В какой версии это происходит?", "На каком шаге?"],
            )
        )

    text = "Выгрузка мигает фиолетовым, код QX-778" if strategy == "rag" else CONTROL
    answer = local(reply).analyze(text, strategy, Trace())
    assert answer.draft == "В какой версии это происходит? На каком шаге?"
    assert not answer.source_ids


def test_local_role_request_requires_manual_review():
    def reply(request):
        body = json.loads(request.content)
        assert body["format"]["properties"]["action"]["enum"] == ["escalate"]
        assert not json.loads(body["messages"][1]["content"])["documents"]
        return completion(dict(RESULT, action="escalate", draft="", hypotheses=[], source_ids=[]))

    text = "Назначьте права владельца в моём проекте"
    assert local(reply).analyze(text, "rag", Trace()).action == "escalate"
    with pytest.raises(Problem):
        local(lambda request: completion(RESULT)).analyze(text, "rag", Trace())


def test_confirmed_labels_take_precedence(client, monkeypatch):
    from app.config import settings

    index_documents()
    monkeypatch.setattr(settings, "ai_mode", "local")

    def reply(self, body, deadline):
        return completion(RESULT, labels="category" in body["format"]["properties"]).json()

    monkeypatch.setattr(Local, "_chat", reply)
    body = {"subject": "Сбой", "description": CONTROL}
    ticket = client.post("/api/v1/tickets", json=body).json()
    url = f"/api/v1/tickets/{ticket['id']}"
    edit = {"version": 1, "category": "bug", "priority": "critical"}
    assert client.patch(url, json=edit).status_code == 200
    run = client.post(url + "/analyses", json={"version": 2}).json()
    review = {"version": run["version"], "action": "accept"}
    assert client.post(url + f"/analyses/{run['id']}/review", json=review).status_code == 200
    card = client.get(url).json()
    assert card["subject"] == body["subject"]
    assert (card["proposed_category"], card["proposed_priority"]) == ("auth", "high")
    assert (card["category"], card["priority"]) == ("bug", "critical")


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:11434@example.org", "https://example.org", "http://127.0.0.1:65536"]
)
def test_local_rejects_bad_url(url):
    with pytest.raises(ValueError):
        local(lambda request: pytest.fail("Запрос запрещён"), url)


@pytest.mark.parametrize(
    "case,expected",
    [
        ("timeout", 504),
        ("offline", 502),
        ("missing", 502),
        ("redirect", 502),
        ("incomplete", 502),
        ("unsafe", 502),
        ("placeholder", 502),
        ("personal", 502),
        ("citation", 502),
        ("schema", 502),
    ],
)
def test_local_errors(case, expected):
    trace = Trace()

    def reply(request):
        assert request.url == ADDRESS + "/api/chat"
        if case == "timeout":
            raise httpx.ReadTimeout("Таймаут")
        if case == "offline":
            raise httpx.ConnectError("Нет подключения")
        if case == "missing":
            return httpx.Response(404, text="hidden")
        if case == "redirect":
            return httpx.Response(307, headers={"location": "https://example.org"})
        if case == "incomplete":
            return completion(RESULT, reason="length")
        if case == "unsafe":
            return completion(dict(RESULT, draft="Пришлите пароль."))
        if case == "placeholder":
            return completion(dict(RESULT, draft="Проверьте [скрыто]."))
        if case == "personal":
            return completion(dict(RESULT, draft="В ответе укажите ID сотрудника."))
        if case == "citation":
            return completion(RESULT)
        return completion({"bad": "hidden"})

    with pytest.raises(Problem) as issue:
        local(reply).analyze(CONTROL, "baseline", trace)
    assert issue.value.status == expected and "hidden" not in issue.value.message
    if case == "citation":
        assert trace.invalid and trace.blocked == 1
    if case in {"unsafe", "placeholder", "personal"}:
        assert issue.value.code == "schema"
