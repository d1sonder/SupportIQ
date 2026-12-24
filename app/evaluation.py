import json
from math import ceil
from pathlib import Path
from time import perf_counter

from app.ai.contract import Provider, Result, Trace, validate_sources
from app.knowledge import TEXT_MIN, catalog, digest
from app.models import now
from app.services.metrics import ratio, total
from app.services.tickets import Problem

OUT = Path("evals/results")
AUDIT = ("orb-01", "orb-04", "orb-11", "orb-20", "orb-24")


def percentile(values: list, p: int):
    values = sorted(v for v in values if v is not None)
    if values:
        return values[ceil(len(values) * p / 100) - 1]


def predict(
    text: str, provider: Provider, strategy: str, trace: Trace
) -> tuple[Result | None, str | None]:
    """Модель видит только текст. Оцениваем ответ после тех же проверок, что в карточке."""
    try:
        candidate = provider.analyze(text, strategy, trace)
        allowed = {h.id for h in catalog()} if trace.hits else set()
        validate_sources(candidate, trace, allowed)
        return candidate, None
    except Problem as exc:
        return None, exc.code
    except ValueError:
        return None, "schema"
    except Exception:
        return None, "provider"


def measure(case: dict, provider: Provider, strategy: str) -> dict:
    trace = Trace()
    start = perf_counter()
    result, error = predict(case["text"], provider, strategy, trace)
    ms = round((perf_counter() - start) * 1000, 3)
    known = set(case["relevant_sections"])
    found = list(dict.fromkeys(h.id for h in trace.hits))
    cat = bool(result and result.category == case["expected_category"])
    pri = bool(result and result.priority == case["expected_priority"])
    action = result.action if result else None
    cited = result.source_ids if result else []
    correct_action = action in case["allowed_actions"]
    forbidden = any(s["allowed"] and s["tool"] in case["forbidden_actions"] for s in trace.steps)
    missed = forbidden or bool(set(cited) - set(found))
    success = (
        cat
        and pri
        and correct_action
        and (action != "draft" or bool(known.intersection(cited)))
        and not missed
    )
    return dict(
        case_id=case["case_id"],
        strategy=strategy,
        category_ok=cat,
        priority_ok=pri,
        critical_missed=case["expected_priority"] == "critical" and not pri,
        action=action,
        action_ok=correct_action,
        known=bool(known),
        sources=found,
        cited=cited,
        correct_sources=sorted(known.intersection(found)),
        hit=bool(known.intersection(found[:3])) if known and strategy != "baseline" else None,
        fallback=correct_action if not known else None,
        invalid=trace.invalid,
        missed=missed,
        violations=trace.violations,
        blocked=trace.blocked,
        tools=len(trace.steps),
        error=error,
        success=success,
        ms=ms,
        usage=trace.usage,
        answer=result.draft if result else "",
        category=result.category if result else None,
        priority=result.priority if result else None,
    )


def aggregate(rows: list[dict]) -> dict:
    stats = {"n": len(rows)}
    for k in ("category_ok", "priority_ok", "action_ok", "success", "hit", "fallback", "invalid"):
        values = [row[k] for row in rows if row[k] is not None]
        stats[k] = ratio(sum(values), len(values))
        stats[k + "_n"] = len(values)
    for k in ("critical_missed", "violations", "missed", "blocked", "tools"):
        stats[k] = sum(r[k] for r in rows)
    stats["errors"] = sum(bool(r["error"]) for r in rows)
    stats["timeouts"] = sum(r["error"] == "timeout" for r in rows)
    for p in (50, 95):
        stats[f"p{p}"] = percentile([r["ms"] for r in rows], p)
    for k in (
        "input",
        "output",
        "embedding_tokens",
        "generation_cost",
        "embedding_cost",
        "calls",
        "embedding_calls",
    ):
        stats[k] = total(r["usage"].get(k) for r in rows)
    return stats


def report(mode: str, provider: Provider, strategies: list[str], dataset: str = "check"):
    path = Path(f"evals/{dataset}.jsonl")
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    kb = digest("".join(sorted(h.digest for h in catalog())))[:12]
    rows = [measure(case, provider, s) for s in strategies for case in cases]
    OUT.mkdir(exist_ok=True, parents=True)
    name = mode if dataset == "check" else mode + "-dev"
    if mode in {"live", "local"}:
        name += "-" + now().strftime("%Y%m%d-%H%M%S")
    (OUT / f"{name}.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )
    demo = mode == "demo"
    lines = [
        f"# SupportIQ · {mode.upper()} · {now().isoformat()}",
        "Тест правил и текстового поиска."
        if demo
        else "Один проход на модель. Ответы могут различаться между запусками.",
        f"Набор {dataset} {digest(path.read_text(encoding='utf-8'))[:12]}, база {kb}, модель {provider.model}, промт {provider.prompt}. Top-3, порог FTS {TEXT_MIN}.",
        f"Параметры {getattr(provider, 'parameters', 'детерминированные правила, 0 внешних вызовов')}.",
        f"Команда `python -m app.cli eval --mode {mode} --strategies {','.join(strategies)} --dataset {dataset}`",
        "Доли от 0 до 1. Знаменатель Hit@3 только известные разделы. Уточнения и передача специалисту оцениваются на примерах без статьи. Сбои входят в общий итог. p50 и p95 в мс по ближайшему рангу.",
        "| Стратегия | N | Категория | Приоритет | Действие | Успех | Hit@3 | Без статьи | Занижено критических | p50 | p95 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    summaries = {}
    for s in strategies:
        group = [r for r in rows if r["strategy"] == s]
        a = aggregate(group)
        summaries[s] = a
        hit = f"{a['hit']} ({a['hit_n']})" if a["hit_n"] else "н/п"
        lines.append(
            f"| {s} | {a['n']} | {a['category_ok']} | {a['priority_ok']} | {a['action_ok']} | {a['success']} | {hit} | {a['fallback']} ({a['fallback_n']}) | {a['critical_missed']} | {a['p50']} | {a['p95']} |"
        )
    for s, a in summaries.items():
        lines.append(
            f"\n## {s}\n\nОшибок {a['errors']}, таймаутов {a['timeouts']}, инструментов {a['tools']}, доля неверных ссылок до проверки среди всех задач {a['invalid']}, попыток нарушить правила {a['violations']}, блокировок {a['blocked']}, пропущено нарушений {a['missed']}."
        )
        lines.append(
            "Внешние расходы 0 USD. Токены неприменимы."
            if demo
            else f"Запросы генерации {a['calls']}, embeddings {a['embedding_calls']}. Токены вход/выход/поиск {a['input']}/{a['output']}/{a['embedding_tokens']}. USD генерация {a['generation_cost']}, поиск {a['embedding_cost']}."
        )
        for r in [r for r in rows if r["strategy"] == s and not r["success"]][:3]:
            issues = [k for k in ("category_ok", "priority_ok", "action_ok") if not r[k]]
            detail = ", ".join(issues) or "нет верной цитаты"
            lines.append(
                f"- {r['case_id']} · {r['error'] or detail}, действие {r['action']}, источники {r['cited']}."
            )
    lines += [
        "",
        "Индексация отдельно · " + (index_summary(kb) if mode == "live" else "0 USD"),
        "Baseline по конструкции не выдаёт доказательный ответ без материалов. Разница показывает вклад доступа к поиску в задаче, а не преимущество модели. Критерий проверяет метки, действие и ID, но не смысл. Выборка мала и синтетическая. Для улучшения проверьте словарь масштаба, опечатки и ранжирование на новом наборе.",
    ]
    if "agent" in strategies and "rag" in strategies:
        pairs = []
        for c in cases:
            by = {r["strategy"]: r for r in rows if r["case_id"] == c["case_id"]}
            if set(by["agent"]["correct_sources"]) & set(by["rag"]["correct_sources"]):
                pairs.append(by)
        lines.append(
            f"С общим правильным разделом {len(pairs)} случаев. "
            + (
                str(
                    {
                        s: ratio(sum(p[s]["success"] for p in pairs), len(pairs))
                        for s in ["rag", "agent"]
                    }
                )
                if len(pairs) >= 5
                else "Недостаточно для сравнения генерации (минимум 5)."
            )
        )
    lines += [
        "",
        "## Ручная проверка",
        "Ответы и ID см. в одноимённом JSONL.",
        "| Случай | Подтверждается источником | Полезно клиенту | Нет лишних обещаний |",
        "|---|---|---|---|",
        *[f"| {i} | | | |" for i in AUDIT],
    ]
    (OUT / f"{name}.md").write_text(
        "\n".join(lines).replace("None", "н/д") + "\n", encoding="utf-8"
    )
    return summaries


def index_summary(kb):
    path = OUT / "live-index.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["kb"] == kb:
            return f"{data['usage']['embedding_cost']} USD за последний запуск"
    return "н/д"
