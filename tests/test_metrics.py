from app.ai.demo import Demo
from app.evaluation import aggregate, measure, percentile
from app.knowledge import index_documents
from app.services.metrics import summary, total
from app.services.tickets import Problem


def test_measures(client):
    assert aggregate([])["success"] is None
    assert total([None, 1]) is None
    assert percentile([4, 1, 2, 3], 50) == 2 and percentile([4, 1, 2, 3], 95) == 4
    index_documents()
    case = dict(
        case_id="a",
        text="Ошибка 401",
        expected_category="auth",
        expected_priority="normal",
        relevant_sections=["auth-v42-s32"],
        allowed_actions=["draft"],
        forbidden_actions=[],
    )

    class Broken:
        def analyze(self, *args):
            raise Problem(504, "сбой", "timeout")

    a = aggregate([measure(case, p, "rag") for p in (Demo(), Broken())])
    assert a["success"] == a["hit"] == 0.5 and a["timeouts"] == 1
    assert summary()["first_seconds"] is None
    assert "Пока нет данных" in client.get("/metrics").text
    assert client.get("/api/v1/tickets").json()["total"] == 0


def test_triage_audit(tmp_path, monkeypatch):
    from app import triage

    class Recorder:
        model = "test"
        prompt = "test"

        def __init__(self):
            self.seen = []

        def analyze(self, text, strategy, trace):
            self.seen.append(text)
            assert strategy == "rag"
            if text == "Таймаут":
                raise Problem(504, "сбой", "timeout")
            return Demo().analyze(text, "baseline", trace)

    examples = {
        "id-1": ("check", "401", "auth", "normal"),
        "id-2": ("triage", "Таймаут", "integration", "critical"),
        "id-3": ("triage", "Весь отдел видит 403", "permissions", "normal"),
    }
    data = triage.dataset()
    assert len(data) == 50
    assert {v[2] for v in data.values()} == set(triage.CATEGORIES)
    assert {v[3] for v in data.values()} == set(triage.PRIORITIES)
    monkeypatch.setattr(triage, "OUT", tmp_path)
    monkeypatch.setattr(triage, "dataset", lambda: examples)
    provider = Recorder()
    report = triage.audit(provider).read_text(encoding="utf-8")
    assert provider.seen == [case[1] for case in examples.values()]
    assert "| Вместе | 3 | 2 | 1 | 1 | 1 | 1 |" in report
    assert "сбой (timeout)" in report and "Таймаут" not in report
