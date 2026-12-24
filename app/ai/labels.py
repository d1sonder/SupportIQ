"""Предварительные подсказки для Qwen и независимая проверка явных признаков в письме."""

import re

from app.ai.contract import Text
from app.knowledge import query_parts
from app.schemas import CATEGORIES, PRIORITIES, Category, Input, Priority

HINTS = {
    "company": "Есть упоминание, что пострадала вся организация или весь сервис. Проверь отрицания.",
    "group": "Упомянута группа, подразделение или пять и более человек. Это часть организации.",
    "everyone": "Упомянуты все пользователи. Это масштаб всей организации, если нет уточнения об отделе.",
    "unknown": "Проверь, указан ли масштаб. Если нет, не предполагай массовый сбой.",
}


class Labels(Input):
    category: Category
    priority_reason: Text
    priority: Priority


def scope(text: str) -> str:
    """Находим признаки охвата, включая ограничения одним подразделением."""
    s = " ".join(text.lower().replace("ё", "е").split())
    if re.search(
        r"\b(?:вс[еюя]|всей|всех|всем|кажд\w*) (?:компани|организаци|отделы|отделах|отделов|отделам|"
        r"филиал|подразделени|офис)|\bвесь сервис|\bвсего сервиса"
        r"|\bвс(?:е|ех|ем) (?:сотрудник|пользовател)\w* (?:компании|организации)",
        s,
    ):
        return "company"
    if re.search(
        r"\b(?:весь|всему|всего|целый|вся|всей) (?:отдел|филиал|офис|команд|групп)"
        r"|\bвс(?:е|ех|ем) (?:\d+ )?(?:сотрудник|пользовател|менеджер)\w* "
        r"(?:отдел|команд|филиал|групп|офис)"
        r"|\b(?:[5-9]|\d{2,}) (?:человек|сотрудник|пользовател|менеджер|оператор)",
        s,
    ):
        return "group"
    if re.search(r"\bвс(?:е|ех|ем) (?:пользовател|сотрудник)", s):
        return "everyone"
    return "unknown"


def scope_hint(text: str) -> str:
    return HINTS[scope(text)]


def check_labels(ticket: str, labels: Labels) -> Labels:
    """Сверяем предложение с правилами продукта. При неясном масштабе не меняем его."""
    text = " ".join(ticket.lower().replace("ё", "е").split())
    category, priority, reason = labels.category, labels.priority, labels.priority_reason
    codes, _ = query_parts(text)
    # Одного числа мало. Нужен контекст HTTP-ошибки, а не номер заявки или размер отдела.
    if (
        codes in (["401"], ["403"])
        and re.search(
            r"\b(?:http|код|ошибк[аиу]|ответ|возвращает|появляется)\s*[:–-]?\s*40[13]\b"
            r"|\b(?:401 unauthorized|403 forbidden)\b",
            text,
        )
        and not re.search(r"\b(?:не (?:код |ошибка )?40[13]|40[13] (?:нет|больше нет))\b", text)
    ):
        category = "auth" if codes[0] == "401" else "permissions"
    if category in {"configuration", "other", "bug"}:
        # При конфликте с отказом в доступе или авторизацией нужна проверка оператора.
        api = re.search(r"\bapi\b", text) and set(codes) & {"429", "500", "502", "503", "504"}
        csv = re.search(r"\bcsv\b", text) and re.search(r"импорт|разделител|сопоставлен", text)
        if (api or csv) and not re.search(r"\b(?:401|403)\b|прав[ао]\b|запрещ|отказано", text):
            category = "integration"

    level = scope(text)
    ambiguous = re.search(
        r"\b(?:не (?:у |во? |для )?вс\w*|только у|возможно|наверное|если|предполож\w*|"
        r"остальны\w* (?:работают|могут)|все (?:работает|в порядке))\b",
        text,
    )
    # Численность команды может отличаться от числа пострадавших.
    single = re.search(r"\b(?:только|лишь) (?:я|у меня|мне|один сотрудник)\b", text)
    collective = re.search(
        r"\b(?:у |нас |мы |все )?(?:пятер|шестер|семер|восьмер|девятер|десятер)(?:о|ых|ым)\b"
        r"|\b(?:пять|пяти|шесть|шести|семь|семи|восемь|восьми|девять|девяти|десять|десяти) "
        r"(?:сотрудник|человек|пользовател|оператор|коллег)",
        text,
    )
    if single and priority == "high" and level not in {"company", "everyone"}:
        priority = "normal"
        reason = "Автор явно ограничивает проблему одним человеком."
    elif collective and not single and not ambiguous and priority == "normal":
        priority = "high"
        reason = "В обращении указана группа от пяти человек."
    elif level == "group" and priority == "critical" and not ambiguous:
        priority = "high"
        reason = "Указана группа сотрудников. Сбой во всей организации не подтверждён."
    elif level == "everyone" and priority == "high" and not ambiguous:
        limited = re.search(r"\b(?:групп|команд|отдел[аеу]\b|филиал[аеу]\b|одном|одного)", text)
        if not limited:
            priority = "critical"
            reason = "В письме указан общий сбой без ограничения одним подразделением."
    elif priority == "low" and category != "configuration":
        priority = "normal"
        reason = "Низкий приоритет предусмотрен только для справочных вопросов о личных настройках."
    elif category == "configuration" and priority == "normal" and level == "unknown":
        preference = re.search(
            r"\b(?:как|где|хочу|можно ли)\b.{0,45}\b"
            r"(?:настроить|поменять|сменить|включить|отключить|изменить|выбрать|установить)\b",
            text,
        )
        personal = re.search(
            r"уведомлен|подписк|язык|часов\w* пояс|дайджест|настройк\w* профиля", text
        )
        fault = re.search(
            r"\bне\b|ошиб|сбой|переста|дубл|пропал|проблем|вместо|раньше|невозмож", text
        )
        if preference and personal and not fault:
            priority = "low"
            reason = "Вопрос о личной настройке без сообщения о неисправности."

    if (category, priority) != (labels.category, labels.priority):
        initial = f"«{CATEGORIES[labels.category]}», приоритет «{PRIORITIES[labels.priority]}»"
        reason = f"Метки уточнены по правилам поддержки. Предложение Qwen — {initial}. {reason}"
    return Labels(category=category, priority=priority, priority_reason=reason[:600])
