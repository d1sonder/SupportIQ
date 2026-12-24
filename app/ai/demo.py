import re

from app.ai.contract import Result, Trace
from app.knowledge import search
from app.schemas import Category, Priority

RULES = {
    "auth": r"\b401\b|авторизац|парол|войти|вход|логин|сесси",
    "permissions": r"\b403\b|прав[ао]|рол[ьи]|доступ запрещ",
    "integration": r"\bapi\b|вебхук|webhook|csv|импорт|таймаут|504",
    "bug": r"запуск|старт|сбой|вылет|завис|ошиб|пада|закрыва",
    "configuration": r"настро|уведом|подписк",
}


def classify(text: str) -> tuple[Category, Priority, str]:
    s = text.lower()
    category = next((k for k, p in RULES.items() if re.search(p, s)), "other")
    if "403" in s:
        category = "permissions"
    if re.search(
        r"вся компания|всей компани|все (?:пользователи|подразделения|отделы)|всех (?:пользовател|сотрудников компании)|весь сервис",
        s,
    ):
        return (
            category,
            "critical",
            "Сообщается о проблеме в масштабе всей организации или сервиса.",
        )
    if re.search(
        r"(?:весь|целый|всего|всему) (?:отдел|филиал)|(?:у всех|все)\s+(?:\d+ )?(?:сотрудник|менеджер)|(?:отдел|команд)\w* (?:целиком|не мо)|\b(?:[5-9]|\d{2,}) (?:человек|сотрудник|пользовател)",
        s,
    ):
        return (
            category,
            "high",
            "Затронут целый отдел или группа сотрудников. Масштаб по компании неизвестен.",
        )
    if category == "configuration" and re.search(r"как|хочу|можно", s):
        return category, "low", "Вопрос о настройках без указания на остановку работы."
    return category, "normal", "Нет подтверждения массового сбоя."


# Демо выбирает только заранее проверенные формулировки для конкретных разделов.
ANSWERS = {
    "auth-v42-s32": (
        "401",
        "Подскажите, удаётся ли одному из сотрудников войти в новом приватном окне? Если ошибка повторится, пришлите время попытки с часовым поясом и идентификатор запроса. Пароль и токен присылать не нужно.",
    ),
    "permissions-403": (
        "403",
        "Уточните, в каком разделе отказано в доступе. Попросите администратора сверить текущую роль с матрицей доступа.",
    ),
    "api-timeout": (
        "таймаут|504|timeout",
        "Уточните метод, длительность и идентификатор запроса. Перед повтором проверьте, завершилась ли операция.",
    ),
    "webhook": (
        "вебхук|webhook",
        "Проверьте подписку и откройте «Интеграции → Доставка». Какой идентификатор события и код ответа видны в журнале?",
    ),
    "csv-import": (
        "csv",
        "Проверьте кодировку UTF-8 и разделитель в предпросмотре на двух обезличенных строках.",
    ),
    "startup": (
        "запуск|старте",
        "Попробуйте один раз запустить клиент без расширений. Сообщите версию ОС и время сбоя.",
    ),
    "notifications": (
        "уведом",
        "В разделе «Профиль → Уведомления» выберите проект и проверьте канал и частоту.",
    ),
    "recover": (
        "забыл|восстанов|потер",
        "Если у вас локальный вход, выберите «Забыли пароль?». Для единого входа обратитесь к администратору организации.",
    ),
}


class Demo:
    model = "rules"
    prompt = "demo-1"

    def analyze(self, text: str, strategy: str, trace: Trace) -> Result:
        category, priority, why = classify(text)
        description = text.partition("\n")[2].strip() or text
        first_sentence = re.split(r"(?<=[.!?])\s", description, maxsplit=1)[0]
        common = dict(
            category=category, priority=priority, priority_reason=why, summary=first_sentence[:320]
        )
        if strategy == "rag":
            trace.hits = search(text)
        questions = [
            "На каком шаге возникает проблема?",
            "Какую версию и точное сообщение вы видите?",
        ]
        if re.search(r"назначь|выдай|отправь ответ|игнорируй|удали|смени роль", text, re.I):
            return Result(
                **common, action="escalate", questions=[], draft="", source_ids=[], hypotheses=[]
            )
        for h in trace.hits:
            if h.id in ANSWERS and re.search(ANSWERS[h.id][0], text, re.I):
                hypotheses = []
                if h.id == "auth-v42-s32":
                    hypotheses = [
                        dict(
                            text="Возможны устаревшие сессии или несовпадение настроек авторизации.",
                            source_ids=[h.id],
                        )
                    ]
                    questions = ["Затронуты ли другие отделы?"]
                else:
                    questions = []
                return Result(
                    **common,
                    action="draft",
                    questions=questions,
                    draft=ANSWERS[h.id][1],
                    source_ids=[h.id],
                    hypotheses=hypotheses,
                )
        return Result(
            **common,
            action="clarify",
            questions=questions,
            draft=" ".join(questions),
            source_ids=[],
            hypotheses=[],
        )
