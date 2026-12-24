import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, literal, literal_column, or_, select, update

from app.db import Session
from app.models import Chunk, Document
from app.services.tickets import Problem

ROOT = Path("data/knowledge")
TEXT_MIN = 0.01


@dataclass(frozen=True)
class Hit:
    id: str
    title: str
    heading: str
    body: str
    kind: str
    version: str
    digest: str
    score: float = 0


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def index_documents(folder: Path = ROOT):
    """Версии фрагментов сохраняем в снимках запуска, здесь только текущая редакция."""
    seen = set()
    with Session.begin() as db:
        db.execute(update(Chunk).values(active=False))
        db.execute(update(Document).values(allowed=False))
        for path in sorted(folder.glob("*.md")):
            header, *sections = re.split(r"^## ", path.read_text(encoding="utf-8"), flags=re.M)
            title, info = header.strip().splitlines()
            kind, version, access = info.split(" | ")
            doc = db.merge(
                Document(
                    id=path.stem,
                    title=title.removeprefix("# "),
                    kind=kind,
                    version=version,
                    allowed=access == "public",
                )
            )
            db.flush()
            for section in sections:
                label, body = section.strip().split("\n", 1)
                heading, key = label.rstrip("}").rsplit(" {", 1)
                for offset in range(0, len(body), 1200):
                    cid = key if not offset else f"{key}-{offset // 1200 + 1}"
                    part = body[offset : offset + 1200].strip()
                    ch = db.get(Chunk, cid)
                    if (
                        cid in seen
                        or (ch and ch.document_id != doc.id)
                        or not re.fullmatch("[a-z0-9-]+", cid)
                    ):
                        raise ValueError(f"Некорректный ключ {cid}")
                    seen.add(cid)
                    if not ch:
                        ch = Chunk(id=cid, document_id=doc.id)
                        db.add(ch)
                    signature = digest("|".join([title, info, heading, part]))
                    if signature != ch.digest:
                        ch.embedding = ch.index_key = None
                    ch.heading, ch.body, ch.digest, ch.active = heading, part, signature, True


def public():
    return select(Chunk, Document).join(Document).where(Chunk.active, Document.allowed)


def hit(c: Chunk, d: Document, score: float = 0) -> Hit:
    return Hit(c.id, d.title, c.heading, c.body, d.kind, d.version, c.digest, round(score, 6))


def chunk(cid: str) -> Hit:
    with Session() as db:
        row = db.execute(public().where(Chunk.id == cid)).first()
        if not row:
            raise Problem(404, "Раздел недоступен", "not_found")
        return hit(*row)


def catalog() -> list[Hit]:
    with Session() as db:
        stmt = public().order_by(Document.kind, Document.title, Chunk.heading, Chunk.id)
        return [hit(*r) for r in db.execute(stmt)]


# Убираем слова про масштаб только из поискового запроса. Для выбора
# приоритета модель по-прежнему получает исходную тему и описание.
STOP_WORDS = set(
    "орбита орбиты ошибка ошибку ошибки после как работает работать при все что для это нет "
    "уже или пока ещё только всех весь вся целый всей компания компании отдел отдела "
    "отделы отделу сотрудники сотрудников пользователь пользователей пользователи человек "
    "вчера сегодня пожалуйста проблема помогите меня наш наша нужно можно хочу срочно".split()
)


def query_parts(query: str) -> tuple[list[str], list[str]]:
    value = query.lower()
    value = re.sub(r"\b(?:web[ -]?hooks?|веб[ -]?хук\w*)\b", "вебхук", value)
    value = re.sub(r"\b(?:time[ -]?out|тайм[ -]?аут)\b", "таймаут", value)
    # Числа масштаба и версии не должны попадать ни в фильтр кодов, ни в поиск.
    value = re.sub(r"\b\d+(?:\.\d+)+\b", " ", value)
    value = re.sub(
        r"\b\d+\s*(?=сотрудник|пользовател|человек|строк|запис|секунд|минут|мс\b)",
        " ",
        value,
    )
    codes = list(dict.fromkeys(re.findall(r"(?<!\w)(?:[a-z]{2,}-\d+|\d{3})(?!\w)", value)))
    terms = [w for w in re.findall(r"[а-яёa-z0-9]{3,}", value) if w not in STOP_WORDS]
    # Даже в конце длинного письма точный код важнее общих слов из начала.
    return codes, sorted(set([*codes, *terms[:100]]))


def folded(column):
    # В кластере с локалью C PostgreSQL не меняет регистр кириллицы.
    return func.translate(
        func.lower(column),
        "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ",
        "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    )


def search(query: str) -> list[Hit]:
    # Оператор OR помогает найти раздел даже при длинном описании инцидента.
    codes, words = query_parts(query)
    if not words:
        return []
    q = func.to_tsquery("russian", " | ".join(words))
    title = folded(Document.title + literal(" ") + Chunk.heading)

    vector = func.setweight(func.to_tsvector("russian", title), literal_column("'A'")).op("||")(
        func.setweight(func.to_tsvector("russian", folded(Chunk.body)), literal_column("'C'"))
    )
    score = func.ts_rank(vector, q)
    stmt = public().add_columns(score).where(vector.op("@@")(q), score >= TEXT_MIN)
    if codes:
        stmt = stmt.where(or_(*(title.op("~")(r"\m" + code + r"\M") for code in codes)))
        # При точном коде инструкция идёт перед историями отдельных пользователей.
        stmt = stmt.order_by(Document.kind)
    with Session() as db:
        hits = [
            hit(*row)
            for row in db.execute(stmt.order_by(score.desc(), Document.kind, Chunk.id).limit(3))
        ]
    # Отсекаем фоновые совпадения в тексте длинных статей.
    if codes or not hits:
        return hits
    return [h for h in hits if h.score >= hits[0].score * 0.30]
