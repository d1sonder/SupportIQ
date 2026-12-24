"""Проверка двух меток на синтетических письмах без записи заявок."""

import json
from pathlib import Path

from app.ai.contract import Provider, Trace
from app.evaluation import OUT, predict
from app.knowledge import catalog, digest
from app.schemas import CATEGORIES, PRIORITIES


def dataset():
    cases = {}
    for name in ("check", "triage", "verify"):
        path = Path(f"evals/{name}.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines():
            case = json.loads(line)
            key = case["case_id"]
            category = case["expected_category"]
            priority = case["expected_priority"]
            if key in cases or category not in CATEGORIES or priority not in PRIORITIES:
                raise ValueError(f"Проверьте разметку примера {key}")
            cases[key] = (name, case["text"], category, priority)
    return cases


def scores(rows):
    return {
        "n": len(rows),
        "category": sum(row["category"] == row["expected_category"] for row in rows),
        "priority": sum(row["priority"] == row["expected_priority"] for row in rows),
        "both": sum(
            row["category"] == row["expected_category"]
            and row["priority"] == row["expected_priority"]
            for row in rows
        ),
        "critical_missed": sum(
            row["expected_priority"] == "critical" and row["priority"] != "critical" for row in rows
        ),
        "errors": sum(row["error"] is not None for row in rows),
    }


def audit(provider: Provider) -> Path:
    cases = dataset()
    kb = digest("".join(sorted(h.digest for h in catalog())))[:12]
    rows = []
    details = []
    for key, (group, text, category, priority) in cases.items():
        trace = Trace()
        result, error = predict(text, provider, "rag", trace)
        proposed = " / ".join(trace.model_labels) if trace.model_labels else "—"
        rows.append(
            dict(
                group=group,
                expected_category=category,
                expected_priority=priority,
                category=result.category if result else None,
                priority=result.priority if result else None,
                error=error,
            )
        )
        actual = f"{result.category} / {result.priority}" if result else f"сбой ({error})"
        details.append(f"| {key} | {category} / {priority} | {proposed} | {actual} |")
        print(f"{len(rows)}/{len(cases)} {key} · {actual}", flush=True)

    lines = [
        "# Проверка категорий и приоритетов",
        "",
        f"{provider.model} · {provider.prompt} · база {kb} · поиск включён.",
        "Показано число совпадений с разметкой. Сбой учитывается как ошибка обеих меток.",
        "",
        "| Набор | Всего | Категория | Приоритет | Обе | Пропущено критических | Сбоев |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name in ("check", "triage", "verify", "Вместе"):
        group = rows if name == "Вместе" else [row for row in rows if row["group"] == name]
        stats = scores(group)
        lines.append(
            f"| {name} | {stats['n']} | {stats['category']} | {stats['priority']} "
            f"| {stats['both']} | {stats['critical_missed']} | {stats['errors']} |"
        )
        print(lines[-1])

    lines.extend(["", "| Пример | Эталон | Qwen | После проверок |", "|---|---|---|---|", *details])
    OUT.mkdir(exist_ok=True, parents=True)
    file = OUT / "local-triage.md"
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return file
