API = "/api/v1"
LOGIN = API + "/auth/login"
REGISTER = API + "/auth/register"
LOGOUT = API + "/auth/logout"
SUPPORT = API + "/support"
QUEUE = API + "/tickets"
USER = {"username": "ирина.test", "password": "example-pass-42"}
ADMIN = {"username": "admin", "password": "admin"}
LETTER = {"subject": "Сбой импорта", "description": "Не могу загрузить CSV в Орбиту."}


def check_private_pages(browser, destination, ticket_id):
    for path in ["/", f"/tickets/{ticket_id}", "/knowledge", "/metrics", "/docs"]:
        response = browser.get(path, follow_redirects=False)
        assert response.is_redirect, path
        assert response.next_request.url.path == destination, path
    schema = browser.get("/openapi.json", follow_redirects=False)
    assert schema.is_redirect or schema.status_code in {401, 403}


def test_guest(guest):
    for path in ["/login", "/register", "/health/live", "/health/ready"]:
        assert guest.get(path, follow_redirects=False).status_code == 200
    check_private_pages(guest, "/login", 1042)
    assert guest.get("/support", follow_redirects=False).is_redirect
    assert guest.get(QUEUE).status_code == 401
    assert guest.post(SUPPORT, json=LETTER).status_code == 401
    assert guest.post(QUEUE, json=LETTER).status_code == 401


def test_registration_and_login(guest):
    assert guest.post(REGISTER, json=dict(USER, username="AdMiN")).status_code == 409
    for change in [{"role": "admin"}, {"username": "a/b"}, {"password": "short"}]:
        assert guest.post(REGISTER, json=USER | change).status_code == 422
    assert guest.post(REGISTER, json=USER).json()["redirect"] == "/support"
    assert guest.post(LOGOUT, json={}).json()["redirect"] == "/login"
    same_user = dict(USER, username=USER["username"].upper())
    assert guest.post(REGISTER, json=same_user).status_code == 409
    assert guest.post(LOGIN, json=dict(USER, password="wrong-password")).status_code == 401
    assert guest.post(LOGIN, json=dict(USER, role="admin")).status_code == 422
    assert guest.post(SUPPORT, json=LETTER).status_code == 401
    assert guest.post(LOGIN, json=same_user).json()["redirect"] == "/support"
    assert guest.get(QUEUE).status_code == 403


def test_sender_can_only_submit(guest):
    guest.post(REGISTER, json=USER)
    assert guest.get("/support", follow_redirects=False).status_code == 200
    assert guest.post(SUPPORT, json=dict(LETTER, requester="admin")).status_code == 422
    sent = guest.post(SUPPORT, json=LETTER)
    assert sent.status_code == 201
    ticket_id = sent.json()["id"]
    assert sent.json() == {"id": ticket_id}
    check_private_pages(guest, "/support", ticket_id)

    url = f"{QUEUE}/{ticket_id}"
    for path in [
        QUEUE,
        url,
        url + "/events",
        url + "/analyses",
        API + "/metrics/summary",
        API + "/knowledge/search?q=401",
        API + "/knowledge/chunks/auth-v42-s32",
    ]:
        assert guest.get(path).status_code == 403, path
    assert guest.post(QUEUE, json=LETTER).status_code == 403
    assert guest.patch(url, json=dict(version=1, priority="high")).status_code == 403
    assert guest.post(url + "/replies", json=dict(version=1, reply="Готово")).status_code == 403
    assert guest.post(url + "/analyses", json={"version": 1}).status_code == 403

    guest.post(LOGOUT, json={})
    guest.post(REGISTER, json=dict(USER, username="другой-пользователь"))
    assert guest.get(url).status_code == 403
    assert LETTER["subject"] not in guest.get("/support").text

    guest.post(LOGOUT, json={})
    assert guest.post(LOGIN, json=ADMIN).json()["redirect"] == "/"
    assert guest.get(QUEUE).json()["total"] == 1
    card = guest.get(url).json()
    assert card["requester"] == USER["username"]
    assert card["description"] == LETTER["description"]
    assert card["version"] == 1
    assert card["analyses"] == card["decisions"] == []


def test_logout_revokes_admin_session(guest):
    login = guest.post(LOGIN, json=ADMIN)
    assert "httponly" in login.headers["set-cookie"].lower()
    assert guest.get(QUEUE).status_code == 200
    old_cookies = dict(guest.cookies)
    guest.post(LOGOUT, json={})
    assert guest.get(QUEUE).status_code == 401
    # Сервер должен отклонить даже сохранённую до выхода копию cookie.
    guest.cookies.update(old_cookies)
    assert guest.get(QUEUE).status_code == 401


def test_expiry_and_storage(guest):
    from datetime import timedelta

    from sqlalchemy import select

    from app.db import Session
    from app.models import Account, BrowserSession, now

    result = guest.post(REGISTER, json=USER)
    assert "samesite=strict" in result.headers["set-cookie"].lower()
    with Session.begin() as db:
        account = db.scalar(select(Account))
        session = db.scalar(select(BrowserSession))
        assert USER["password"] not in account.password_hash
        assert session.token_hash not in guest.cookies.values()
        session.expires_at = now() - timedelta(seconds=1)
    assert guest.post(SUPPORT, json=LETTER).status_code == 401


def test_admin_password_and_origin(guest, monkeypatch):
    from pydantic import SecretStr

    from app.config import settings

    monkeypatch.setattr(settings, "admin_password", SecretStr("custom-test-password"))
    assert guest.post(LOGIN, json=ADMIN).status_code == 401
    changed = dict(ADMIN, password="custom-test-password")
    assert (
        guest.post(LOGIN, json=changed, headers={"Origin": "https://example.org"}).status_code
        == 403
    )
    assert guest.post(LOGIN, json=changed).status_code == 200
    assert guest.post(SUPPORT, json=LETTER).status_code == 403
    assert guest.get(QUEUE).status_code == 200
