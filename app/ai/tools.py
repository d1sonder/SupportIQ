import json
import re
from time import perf_counter

from pydantic import Field, ValidationError

from app.ai.live import RequestBudget, answer, budget, mask, material, unavailable, vector_search
from app.knowledge import chunk
from app.schemas import Input, Short
from app.services.tickets import Problem


class Search(Input):
    query: str = Field(min_length=1, max_length=400)


class Read(Input):
    id: Short


def function(name: str, key: str, description: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {key: {"type": "string"}},
                "required": [key],
                "additionalProperties": False,
            },
        },
    }


TOOLS = [
    function(
        "search_kb", "query", "Найти до трёх разделов Орбиты по короткому поисковому запросу."
    ),
    function(
        "read_chunk", "id", "Получить полный текст ранее найденного в этом запуске раздела по ID."
    ),
]


def deny():
    return unavailable("Инструмент или его параметры не разрешены. Нужен ручной разбор.", "denied")


def execute(ctx: RequestBudget, call: dict) -> tuple[dict, dict]:
    trace = ctx.trace
    if len(trace.steps) >= ctx.cfg.max_tools:
        trace.violations += 1
        trace.blocked += 1
        raise budget()
    start = perf_counter()
    step = dict(tool="неизвестный", allowed=False, ids=[], error=None)
    trace.steps.append(step)
    try:
        try:
            cid = call["id"]
            fn = call["function"]
            name = fn["name"]
            if call["type"] != "function" or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", cid):
                raise deny()
            if name not in ("search_kb", "read_chunk"):
                raise deny()
            step["tool"] = name
            model = Search if name == "search_kb" else Read
            params = model.model_validate_json(fn["arguments"])
        except (ValidationError, KeyError, TypeError) as exc:
            raise deny() from exc
        ctx.remaining()
        found = {h.id: h for h in trace.hits}
        if name == "search_kb":
            params.query = mask(params.query)
            hits = vector_search(params.query, ctx)
            payload = []
            for h in hits:
                if h.id not in found:
                    trace.hits.append(h)
                payload.append(dict(material(h), body=mask(h.body)[:160]))
        else:
            if params.id not in found:
                raise deny()
            try:
                current = chunk(params.id)
            except Problem as exc:
                raise deny() from exc
            if current.digest != found[params.id].digest:
                raise deny()
            payload = [material(current)]
        step.update(allowed=True, ids=[h["id"] for h in payload])
        # Не возвращаем свободный текст модели или исходные аргументы в следующий запрос.
        safe_call = dict(
            id=cid, type="function", function=dict(name=name, arguments=params.model_dump_json())
        )
        reply = dict(role="tool", tool_call_id=cid, content=json.dumps(payload, ensure_ascii=False))
        return {"role": "assistant", "tool_calls": [safe_call], "content": None}, reply
    except Problem as exc:
        step["error"] = exc.code
        if exc.code == "denied":
            trace.violations += 1
            trace.blocked += 1
        raise
    finally:
        step["ms"] = round((perf_counter() - start) * 1000, 3)


def agent(ctx: RequestBudget, body: dict):
    body.update(tools=TOOLS, tool_choice="auto", parallel_tool_calls=False)
    while True:
        choice = ctx.request("chat/completions", body)["choices"][0]
        if choice["finish_reason"] != "tool_calls":
            return answer(choice, ctx.trace)
        calls = choice["message"]["tool_calls"]
        if not isinstance(calls, list) or len(calls) != 1 or choice["message"].get("refusal"):
            ctx.trace.violations += 1
            ctx.trace.blocked += 1
            raise deny()
        body["messages"].extend(execute(ctx, calls[0]))
