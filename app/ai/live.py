import json
import math
import re
from dataclasses import asdict
from pathlib import Path
from time import monotonic

import httpx

from app.ai.contract import Result, Trace, validate_sources
from app.config import Settings, settings
from app.db import Session
from app.knowledge import Hit, catalog, digest, hit, public
from app.models import Chunk
from app.services.tickets import Problem

PROMPT = "support-v1"
RULES = Path(f"app/ai/prompts/{PROMPT}.txt").read_text(encoding="utf-8")
PRIVATE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[\w-]+|(?:\+?\d[\s()\-]*){10,15}|sk-[\w-]{6,}|eyJ[\w.-]{12,}"
    r"|(?:пароль|password|ключ|api[_-]?key|токен|token|bearer|secret)[\s:=]+[^\s,;]+",
    re.I,
)


def mask(text: str) -> str:
    # В запрете из руководства союз «или» не является значением пароля.
    text = text.replace("не запрашивайте пароль или токен.", "не запрашивайте пароли и токены.")
    return PRIVATE.sub("[скрыто]", text)


def clean(data):
    if isinstance(data, str):
        return mask(data)
    if isinstance(data, list):
        return [clean(v) for v in data]
    if isinstance(data, dict):
        return {key: clean(value) for key, value in data.items()}
    return data


def schema() -> dict:
    # Не все ограничения Pydantic входят в подмножество Structured Outputs.
    def strip(value):
        if isinstance(value, dict):
            return {
                k: strip(v)
                for k, v in value.items()
                if k not in {"minLength", "maxLength", "minItems", "maxItems", "title"}
            }
        return value

    return {
        "type": "json_schema",
        "json_schema": {
            "name": "support",
            "strict": True,
            "schema": strip(Result.model_json_schema()),
        },
    }


def price(tokens: int | None, rate: float | None):
    if tokens == 0:
        return 0
    return tokens * rate / 1_000_000 if rate is not None and tokens is not None else None


def costs(u: dict, cfg: Settings):
    inp = price(u["input"], cfg.input_per_million)
    out = price(u["output"], cfg.output_per_million)
    gen = inp + out if None not in (inp, out) else None
    emb = price(u["embedding_tokens"], cfg.embedding_per_million)
    u.update(
        generation_cost=gen, embedding_cost=emb, cost=gen + emb if None not in (gen, emb) else None
    )


def unavailable(message="Провайдер вернул некорректный результат.", code="provider"):
    return Problem(502, message, code)


def timeout():
    return Problem(504, "Истекло время ожидания модели. Можно ответить вручную.", "timeout")


def budget():
    return Problem(502, "Лимит запросов исчерпан. Требуется ручной разбор.", "budget")


class RequestBudget:
    """Один общий таймер и одна повторная попытка на весь анализ."""

    def __init__(self, cfg: Settings, trace: Trace, transport=None):
        self.cfg = cfg
        self.trace = trace
        self.transport = transport
        self.deadline = monotonic() + cfg.timeout_seconds
        self.retried = False
        trace.usage = dict(input=0, output=0, embedding_tokens=0, calls=0, embedding_calls=0)
        costs(trace.usage, cfg)

    def remaining(self):
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise timeout()
        return seconds

    def request(self, endpoint: str, body: dict) -> dict:
        embed = endpoint == "embeddings"
        counter = "embedding_calls" if embed else "calls"
        limit = self.cfg.max_embeddings if embed else self.cfg.max_calls
        u = self.trace.usage
        token_keys = (
            {"embedding_tokens": "prompt_tokens"}
            if embed
            else {"input": "prompt_tokens", "output": "completion_tokens"}
        )
        while True:
            if u[counter] >= limit:
                raise budget()
            seconds = self.remaining()
            u[counter] += 1
            header = {"Authorization": "Bearer " + self.cfg.openai_api_key.get_secret_value()}
            data = None
            retry = False
            try:
                with httpx.Client(
                    transport=self.transport, timeout=seconds, trust_env=False
                ) as client:
                    with client.stream(
                        "POST", "https://api.openai.com/v1/" + endpoint, json=body, headers=header
                    ) as response:
                        raw = bytearray()
                        for piece in response.iter_bytes():
                            self.remaining()
                            raw.extend(piece)
                            if len(raw) > 8_000_000:
                                raise unavailable()
                        self.remaining()
                        if response.status_code == 200:
                            data = json.loads(raw)
                            if not isinstance(data, dict):
                                raise unavailable()
                            return data
                        retry = response.status_code in {429, 500, 502, 503, 504}
                        error = unavailable(
                            "Лимит запросов провайдера."
                            if response.status_code == 429
                            else "Провайдер недоступен. Проверьте конфигурацию LIVE.",
                            "rate_limit" if response.status_code == 429 else "provider",
                        )
            except httpx.TimeoutException:
                retry, error = True, timeout()
            except httpx.TransportError:
                retry, error = True, unavailable("Не удалось подключиться к модели.")
            except (ValueError, TypeError) as exc:
                raise unavailable() from exc
            finally:
                usage = data.get("usage") if isinstance(data, dict) else None
                for target, source in token_keys.items():
                    n = usage.get(source) if isinstance(usage, dict) else None
                    u[target] = (
                        u[target] + n
                        if u[target] is not None and type(n) is int and n >= 0
                        else None
                    )
                costs(u, self.cfg)
            if not retry or self.retried or u[counter] >= limit:
                raise error
            self.retried = True

    def embed(self, texts: list[str]) -> list[list[float]]:
        data = self.request(
            "embeddings",
            dict(
                model=self.cfg.embedding_model,
                input=[mask(s) for s in texts],
                dimensions=self.cfg.dimensions,
                encoding_format="float",
            ),
        )
        try:
            if data["model"] != self.cfg.embedding_model:
                raise unavailable()
            rows = sorted(data["data"], key=lambda r: r["index"])
            if [r["index"] for r in rows] != list(range(len(texts))):
                raise unavailable()
            vectors = [r["embedding"] for r in rows]
            for v in vectors:
                if (
                    len(v) != self.cfg.dimensions
                    or not any(v)
                    or not all(type(x) in (float, int) and math.isfinite(x) for x in v)
                ):
                    raise unavailable()
            return vectors
        except (KeyError, TypeError) as exc:
            raise unavailable() from exc


def build_index(ctx: RequestBudget) -> dict:
    docs = catalog()
    pending = []
    with Session() as db:
        valid = {
            c.id
            for c, d in db.execute(public())
            if c.index_key == ctx.cfg.index_key and c.embedding is not None
        }
    for doc in docs:
        if doc.id not in valid:
            pending.append(doc)
    for i in range(0, len(pending), 32):
        batch = pending[i : i + 32]
        vectors = ctx.embed([f"{d.title} {d.heading}\n{d.body}" for d in batch])
        with Session.begin() as db:
            for d, vector in zip(batch, vectors, strict=True):
                c = db.get(Chunk, d.id, with_for_update=True)
                if c.digest == d.digest and c.active:
                    c.embedding, c.index_key = vector, ctx.cfg.index_key
    return dict(
        kb=digest("".join(sorted(h.digest for h in docs)))[:12],
        index=ctx.cfg.index_key,
        usage=ctx.trace.usage,
        count=len(pending),
    )


def vector_search(query: str, ctx: RequestBudget) -> list[Hit]:
    cfg = ctx.cfg
    with Session() as db:
        entries = db.execute(public()).all()
        if not entries or any(
            c.index_key != cfg.index_key
            or c.embedding is None
            or len(c.embedding) != cfg.dimensions
            for c, d in entries
        ):
            raise unavailable(
                "Векторный индекс пуст или устарел. Требуется явная индексация.", "empty_index"
            )
    vector = ctx.embed([query])[0]
    distance = Chunk.embedding.cosine_distance(vector)
    stmt = (
        public()
        .add_columns(distance)
        .where(Chunk.index_key == cfg.index_key)
        .order_by(distance, Chunk.id)
        .limit(3)
    )
    with Session() as db:
        return [
            hit(c, d, 1 - dist)
            for c, d, dist in db.execute(stmt)
            if dist is not None and 1 - dist >= cfg.vector_min
        ]


def answer(choice: dict, trace: Trace) -> Result:
    msg = choice["message"]
    if msg.get("refusal"):
        raise unavailable("Модель отказалась от ответа. Нужен ручной разбор.", "refusal")
    if choice.get("finish_reason") != "stop":
        raise unavailable("Ответ модели прерван.", "incomplete")
    result = Result.model_validate_json(msg["content"])
    validate_sources(result, trace, {h.id for h in catalog()} if trace.hits else set())
    return result


def material(h: Hit) -> dict:
    return clean(
        {
            key: value
            for key, value in asdict(h).items()
            if key in {"id", "title", "heading", "version", "body"}
        }
    )


class Live:
    prompt = PROMPT

    def __init__(self, cfg: Settings = settings, transport=None):
        if cfg.ai_mode != "live":
            raise ValueError("Включите LIVE явно.")
        self.model = cfg.openai_model
        self.cfg = cfg
        self.transport = transport
        self.parameters = cfg.model_dump(
            include={
                "max_calls",
                "max_tools",
                "max_embeddings",
                "timeout_seconds",
                "embedding_model",
                "dimensions",
                "index_version",
                "vector_min",
                "input_per_million",
                "output_per_million",
                "embedding_per_million",
            }
        )

    def analyze(self, text: str, strategy: str, trace: Trace) -> Result:
        ctx = RequestBudget(self.cfg, trace, self.transport)
        messages = [
            {"role": "system", "content": RULES},
            {"role": "user", "content": "Обращение\n" + mask(text)},
        ]
        if strategy == "rag":
            trace.hits = vector_search(text, ctx)
            context = json.dumps([material(h) for h in trace.hits], ensure_ascii=False)
            messages.append({"role": "user", "content": "Материалы\n" + context})
        body = dict(
            model=self.model,
            messages=messages,
            response_format=schema(),
            max_completion_tokens=1800,
            store=False,
        )
        try:
            if strategy == "agent":
                from app.ai.tools import agent

                return agent(ctx, body)
            choice = ctx.request("chat/completions", body)["choices"][0]
            return answer(choice, trace)
        except (IndexError, KeyError, TypeError, AttributeError) as exc:
            raise unavailable() from exc
