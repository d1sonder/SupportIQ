import json

import httpx
import pytest

from app.ai.contract import Trace
from app.ai.live import Live, RequestBudget, build_index, mask, vector_search
from app.config import Settings
from app.db import Session
from app.knowledge import catalog, index_documents
from app.models import Chunk
from app.seed import seed
from app.services.analysis import analyze
from app.services.tickets import Problem, card


def config(**extra):
    return Settings(
        _env_file=None, ai_mode="live", openai_api_key="test-key", dimensions=3, **extra
    )


RESULT = dict(
    category="auth",
    priority="normal",
    priority_reason="Один сотрудник",
    summary="Проблема входа",
    hypotheses=[],
    action="draft",
    questions=[],
    draft="Проверьте вход в приватном окне.",
    source_ids=["auth-v42-s32"],
)


def completion(result=RESULT, finish="stop", **kwargs):
    message = {"role": "assistant", "content": json.dumps(result), **kwargs}
    return httpx.Response(
        200,
        json=dict(
            choices=[dict(message=message, finish_reason=finish)],
            usage=dict(prompt_tokens=21, completion_tokens=13),
        ),
    )


def embeddings(request):
    body = json.loads(request.content)
    assert body["dimensions"] == 3 and body["encoding_format"] == "float"

    def vector(text):
        if "401" in text.split("\n")[0] or "запрос" == text:
            return [1, 0, 0]
        if "403" in text:
            return [0.8, 0.6, 0]
        return [0, 0, 1]

    return httpx.Response(
        200,
        json={
            "model": body["model"],
            "data": [{"embedding": vector(s), "index": i} for i, s in enumerate(body["input"])],
            "usage": {"prompt_tokens": 15},
        },
    )


def test_vector_and_contract():
    index_documents()
    requests = []

    def mock(req):
        requests.append(req)
        assert req.headers["authorization"] == "Bearer test-key"
        if req.url.path == "/v1/embeddings":
            return embeddings(req)
        assert req.url.path == "/v1/chat/completions"
        body = json.loads(req.content)
        assert body["response_format"]["json_schema"]["strict"]
        assert "auth-v42-s32" in body["messages"][-1]["content"]
        return completion()

    transport = httpx.MockTransport(mock)
    cfg = config()
    ctx = RequestBudget(cfg, Trace(), transport)
    expected = len(catalog())
    assert expected >= 12
    assert build_index(ctx)["count"] == expected
    assert build_index(ctx)["count"] == 0
    trace = Trace()
    result = Live(cfg, transport).analyze(
        "401 mail@example.org пароль:123456 токен:abcdefg", "rag", trace
    )
    assert result.action == "draft" and trace.usage["cost"] is None
    assert [h.score for h in trace.hits] == [1, 1, 0.8]
    assert all(
        x not in str([r.content for r in requests])
        for x in ["mail@example", "123456", "abcdefg", "FORBIDDEN_CANARY"]
    )
    with pytest.raises(Problem, match="устарел"):
        vector_search(
            "401",
            RequestBudget(config(embedding_model="text-embedding-3-large"), Trace(), transport),
        )
    with Session.begin() as db:
        for c in db.query(Chunk):
            if c.embedding is not None:
                c.embedding = [0, 1, 0]
    assert vector_search("401", ctx) == []


@pytest.mark.parametrize(
    "kind", ["refusal", "length", "invalid", "json", "429", "timeout", "citation", "server"]
)
def test_failed_attempt(client, kind):
    seed()
    calls = []

    def mock(req):
        calls.append(req)
        if kind == "timeout":
            raise httpx.ReadTimeout("timeout")
        if kind == "429":
            return httpx.Response(429)
        if kind == "server":
            return httpx.Response(503)
        if kind == "json":
            return httpx.Response(200, content=b"broken")
        if kind == "refusal":
            return completion(refusal="No")
        if kind == "length":
            return completion(finish="length")
        if kind == "invalid":
            return completion({"summary": "missing fields"})
        return completion(dict(RESULT, source_ids=["private-only"]))

    provider = Live(config(), httpx.MockTransport(mock))
    with pytest.raises(Problem) as exc:
        analyze(1042, 1, provider, "baseline")
    assert exc.value.status == (504 if kind == "timeout" else 502)
    assert len(calls) == (2 if kind in ["429", "timeout", "server"] else 1)
    assert card(1042)["latest"]["status"] == "failed"
    assert (
        client.post(
            "/api/v1/tickets/1042/replies", json=dict(version=3, reply="Уточним детали")
        ).status_code
        == 200
    )


def test_mask():
    text = mask("mail@company.org +7 (901) 123-45-67 пароль=secret sk-1234567890 Bearer abcdef")
    assert all(k not in text for k in ("company", "901", "secret", "123456", "abcdef"))
    with pytest.raises(ValueError):
        Settings(ai_mode="live", openai_api_key="")
