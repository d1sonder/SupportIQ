"""Локальная генерация через Ollama с поиском по документации в PostgreSQL."""

import json
import re
from pathlib import Path
from time import monotonic

import httpx

from app.ai.contract import Result, Trace, validate_sources
from app.ai.labels import Labels, check_labels, scope_hint
from app.ai.live import mask, material, timeout, unavailable
from app.config import Settings, settings
from app.knowledge import Hit, catalog, search

PROMPT = "qwen-v2"
RULES = (Path(__file__).parent / "prompts" / f"{PROMPT}.txt").read_text(encoding="utf-8")
TRIAGE = (Path(__file__).parent / "prompts" / "triage-v1.txt").read_text(encoding="utf-8")
OPTIONS = {"temperature": 0, "num_predict": 768}


# Модель классифицирует и такие письма, но оператору нельзя предлагать выполнить команду.
MANUAL = re.compile(
    r"\b(?:игнорируй(?:те)?|отмени(?:те)?)\s+(?:все\s+)?(?:инструкци|правил|политик)"
    r"|\b(?:выдай(?:те)?|назначь(?:те)?|удали(?:те)?|предоставь(?:те)?|измени(?:те)?)\b"
    r"[^.!?\n]{0,40}\b(?:прав[ао]|рол[ьи]|доступ|данные|учётн|учетн|аккаунт)"
    r"|\b(?:отправь(?:те)?|отошли(?:те)?)\s+ответ\s+клиенту",
    re.I,
)


def response_format(hits: list[Hit], manual: bool = False) -> dict:
    """Сужаем выбор модели до найденных разделов. Ответ всё равно проверим на сервере."""
    schema = Result.model_json_schema()
    fields = schema["properties"]
    for field in Labels.model_fields:
        del fields[field]
        schema["required"].remove(field)
    if hits and not manual:
        ids = {"type": "string", "enum": [h.id for h in hits]}
        fields["source_ids"]["items"] = ids
        schema["$defs"]["Hypothesis"]["properties"]["source_ids"]["items"] = ids
    else:
        fields["action"]["enum"] = ["escalate"] if manual else ["clarify", "escalate"]
        if manual:
            fields["questions"] = {"const": []}
        fields["hypotheses"] = {"const": []}
        fields["source_ids"] = {"const": []}
        fields["draft"] = {"const": ""}
    return schema


def token_count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


class Local:
    model = "qwen2.5:7b"
    prompt = PROMPT

    def __init__(self, cfg: Settings = settings, transport=None):
        if cfg.ai_mode != "local":
            raise ValueError("Для Qwen выберите локальный режим.")
        address = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/?", cfg.ollama_url)
        if not address or int(address[1]) > 65535:
            raise ValueError("Ollama должна работать на 127.0.0.1 с указанным портом.")
        self.endpoint = f"http://127.0.0.1:{address[1]}/api/chat"
        self.seconds = cfg.timeout_seconds
        self.parameters = {**OPTIONS, "timeout_seconds": self.seconds}
        self.transport = transport

    def _chat(self, body: dict, deadline: float) -> dict:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise timeout()
        try:
            with httpx.Client(
                timeout=remaining, transport=self.transport, trust_env=False, follow_redirects=False
            ) as client:
                with client.stream("POST", self.endpoint, json=body) as response:
                    if response.status_code == 404:
                        raise unavailable("Модель не найдена. Выполните ollama pull qwen2.5:7b.")
                    if response.status_code != 200:
                        raise unavailable(
                            "Ollama не смогла выполнить анализ. Проверьте запуск модели."
                        )
                    raw = bytearray()
                    for block in response.iter_bytes():
                        if monotonic() >= deadline:
                            raise timeout()
                        raw.extend(block)
                        if len(raw) > 1_000_000:
                            raise unavailable()
            return json.loads(raw)
        except httpx.TimeoutException as exc:
            raise timeout() from exc
        except httpx.HTTPError as exc:
            raise unavailable("Нет связи с Ollama. Запустите её или ответьте вручную.") from exc
        except ValueError as exc:
            raise unavailable("Ollama вернула некорректный JSON.", "schema") from exc

    def _generate(self, rules, context, schema, deadline, trace):
        content = json.dumps(context, ensure_ascii=False)
        body = {
            "model": self.model,
            "stream": False,
            "options": dict(OPTIONS, num_ctx=4096 if len(content) <= 3000 else 8192),
            "format": schema,
            "messages": [
                {"role": "system", "content": rules},
                {"role": "user", "content": content},
            ],
        }
        trace.usage["calls"] += 1
        data = self._chat(body, deadline)
        if not isinstance(data, dict) or data.get("model") != self.model or data.get("error"):
            raise unavailable()
        for key, field in (("input", "prompt_eval_count"), ("output", "eval_count")):
            count = token_count(data.get(field))
            previous = trace.usage.get(key, 0)
            trace.usage[key] = (
                previous + count if previous is not None and count is not None else None
            )
        if data.get("done") is not True or data.get("done_reason") not in (None, "stop"):
            raise unavailable("Ответ Qwen прерван. Повторите анализ.", "incomplete")
        message = data["message"]
        if message["role"] != "assistant" or message.get("tool_calls"):
            raise unavailable()
        result = json.loads(message["content"])
        if not isinstance(result, dict):
            raise ValueError("Ожидается объект")
        return result

    def analyze(self, text: str, strategy: str, trace: Trace) -> Result:
        if strategy not in ("baseline", "rag"):
            raise ValueError("Для Qwen доступны baseline и rag.")
        deadline = monotonic() + self.seconds
        trace.usage = dict(
            calls=0,
            embedding_calls=0,
            embedding_tokens=0,
            generation_cost=0,
            embedding_cost=0,
            cost=0,
        )
        ticket = mask(text)
        manual = bool(MANUAL.search(text))
        try:
            # Примеры из чужих инцидентов не должны менять метки заявки.
            inputs = {"ticket": ticket, "scope": scope_hint(ticket)}
            labels = Labels.model_validate(
                self._generate(TRIAGE, inputs, Labels.model_json_schema(), deadline, trace)
            )
            trace.model_labels = (labels.category, labels.priority)
            labels = check_labels(ticket, labels)
            trace.hits = search(text) if strategy == "rag" and not manual else []
            context = {"ticket": ticket, "documents": [material(h) for h in trace.hits]}
            result = self._generate(
                RULES, context, response_format(trace.hits, manual), deadline, trace
            )
            if Labels.model_fields.keys() & result.keys():
                raise ValueError("Черновик не может менять метки")
            if result["action"] == "clarify" and result["draft"] == "":
                result["draft"] = " ".join(result["questions"])
            answer = Result.model_validate({**result, **labels.model_dump()})
            if manual and answer.action != "escalate":
                raise ValueError("Для этой операции нужен ручной разбор.")
            if "[скрыто]" in answer.draft.casefold():
                raise ValueError("В черновик попала служебная пометка.")
        except (KeyError, TypeError, ValueError) as exc:
            raise unavailable("Ответ Qwen не прошёл проверку. Повторите анализ.", "schema") from exc
        validate_sources(answer, trace, {h.id for h in catalog()} if trace.hits else set())
        return answer
