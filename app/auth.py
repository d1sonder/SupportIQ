"""Пользователи отправляют письма. Доступ к очереди есть только у оператора."""

import hashlib
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db import Session
from app.models import Account, BrowserSession, now
from app.schemas import Create, Letter
from app.services.tickets import Problem, create

router = APIRouter(prefix="/api/v1")
COOKIE = "supportiq_session"
ADMIN = "admin"
LIFETIME = timedelta(hours=8)


class Credentials(BaseModel):
    # Не обрезаем пробелы в пароле и не принимаем роль из браузера.
    model_config = ConfigDict(extra="forbid")
    username: str = Field(pattern=r"^[a-zA-Zа-яА-ЯёЁ0-9._-]{3,32}$")
    password: SecretStr = Field(min_length=1, max_length=128)


class Registration(Credentials):
    password: SecretStr = Field(min_length=8, max_length=128)


def password_hash(password: str, salt: bytes) -> str:
    derived = hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=3, dklen=32, maxmem=64 * 1024**2
    )
    return f"scrypt-v1:{salt.hex()}:{derived.hex()}"


def session_key(request: Request) -> str:
    value = request.cookies.get(COOKIE, "")
    return hashlib.sha256(value.encode()).hexdigest()


def revoke_admin_sessions() -> None:
    """При перезапуске мог измениться пароль оператора в окружении."""
    with Session.begin() as db:
        db.execute(delete(BrowserSession).where(BrowserSession.username == ADMIN))


def current_user(request: Request) -> str | None:
    if COOKIE not in request.cookies:
        return None
    with Session() as db:
        return db.scalar(
            select(BrowserSession.username).where(
                BrowserSession.token_hash == session_key(request),
                BrowserSession.expires_at > now(),
            )
        )


def require_user(username: str | None = Depends(current_user)) -> str:
    if not username:
        raise Problem(401, "Войдите в аккаунт.", "unauthorized")
    return username


def require_admin(username: str = Depends(require_user)) -> str:
    if username != ADMIN:
        raise Problem(403, "Этот раздел доступен только оператору.", "forbidden")
    return username


def require_sender(username: str = Depends(require_user)) -> str:
    if username == ADMIN:
        raise Problem(403, "Создайте заявку из очереди.", "forbidden")
    return username


def landing(username: str) -> str:
    return "/" if username == ADMIN else "/support"


def start_session(request: Request, response: Response, username: str) -> dict:
    token = secrets.token_urlsafe(32)
    with Session.begin() as db:
        db.execute(
            delete(BrowserSession).where(
                or_(
                    BrowserSession.token_hash == session_key(request),
                    BrowserSession.expires_at <= now(),
                )
            )
        )
        db.add(
            BrowserSession(
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                username=username,
                expires_at=now() + LIFETIME,
            )
        )
    response.set_cookie(
        COOKIE, token, httponly=True, secure=request.url.scheme == "https", samesite="strict"
    )
    return {"redirect": landing(username)}


@router.post("/auth/register", status_code=201, summary="Зарегистрироваться и войти")
def register(data: Registration, request: Request, response: Response):
    login = data.username.casefold()
    conflict = Problem(409, "Этот логин занят. Выберите другой.", "login_taken")
    if login == ADMIN:
        raise conflict
    if not data.password.get_secret_value().strip():
        raise Problem(422, "Пароль не может состоять из пробелов.", "validation")
    hashed = password_hash(data.password.get_secret_value(), secrets.token_bytes(16))
    with Session.begin() as db:
        created = db.scalar(
            insert(Account)
            .values(login=login, username=data.username, password_hash=hashed)
            .on_conflict_do_nothing()
            .returning(Account.login)
        )
        if not created:
            raise conflict
    return start_session(request, response, data.username)


@router.post("/auth/login", summary="Войти")
def login(data: Credentials, request: Request, response: Response):
    key = data.username.casefold()
    password = data.password.get_secret_value()
    invalid = Problem(401, "Неверный логин или пароль.", "invalid_credentials")
    if key == ADMIN:
        expected = settings.admin_password.get_secret_value()
        if not expected or not secrets.compare_digest(password.encode(), expected.encode()):
            raise invalid
        return start_session(request, response, ADMIN)

    with Session() as db:
        account = db.get(Account, key)
    salt = (
        bytes.fromhex(account.password_hash.split(":")[1]) if account else secrets.token_bytes(16)
    )
    candidate = password_hash(password, salt)
    if not account or not secrets.compare_digest(candidate, account.password_hash):
        raise invalid
    return start_session(request, response, account.username)


@router.post("/auth/logout", summary="Завершить текущий сеанс")
def logout(request: Request, response: Response):
    with Session.begin() as db:
        db.execute(delete(BrowserSession).where(BrowserSession.token_hash == session_key(request)))
    response.delete_cookie(COOKIE, httponly=True, samesite="strict")
    return {"redirect": "/login"}


@router.post("/support", status_code=201, summary="Отправить обращение в поддержку")
def contact(data: Letter, username: str = Depends(require_sender)):
    ticket = create(Create(**data.model_dump()), requester=username)
    return {"id": ticket["id"]}
