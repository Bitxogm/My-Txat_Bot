"""Accounts and sessions through the API (ADR-032, docs/specs/user-accounts.md)."""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta

import aiosqlite
import httpx
import pytest
from fastapi import FastAPI

from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.users import MAX_SESSIONS, SqliteSessionRepository, SqliteUserRepository
from app.core.auth import (
    SESSION_COOKIE,
    SIGN_UPS_PER_HOUR,
    TAKEN_NAMES_PER_HOUR,
    AttemptLimiter,
    AuthService,
)
from app.core.middleware import is_home_host
from app.domain.user import (
    device_label,
    new_recovery_code,
    normalize_recovery_code,
    normalize_username,
    username_key,
)
from tests.conftest import (
    CHEAP_HASHER,
    TEST_PASSWORD,
    TEST_USERNAME,
    log_in,
    make_settings,
    with_auth,
)

PASSWORD = "una contraseña larga"
NEW_PASSWORD = "otra contraseña distinta"
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"

MakeClient = Callable[[FastAPI], httpx.AsyncClient]


async def sign_up(
    client: httpx.AsyncClient, username: str = "ana", password: str = PASSWORD, **extra: object
) -> httpx.Response:
    return await client.post(
        "/api/auth/sign-up", json={"username": username, "password": password, **extra}
    )


async def sign_in(
    client: httpx.AsyncClient, username: str = "ana", password: str = PASSWORD, **extra: object
) -> httpx.Response:
    return await client.post(
        "/api/auth/sign-in", json={"username": username, "password": password, **extra}
    )


def code_of(response: httpx.Response) -> str:
    return str(response.json()["error"]["code"])


@pytest.fixture
async def other(app: FastAPI, make_client: MakeClient) -> AsyncIterator[httpx.AsyncClient]:
    """Another browser."""
    async with make_client(app) as client:
        yield client


# --- sign up ---------------------------------------------------------------------------------


async def test_sign_up_signs_in_and_gives_a_recovery_code(anon_client: httpx.AsyncClient) -> None:
    response = await sign_up(anon_client)

    assert response.status_code == 201
    assert response.json()["username"] == "ana"
    assert len(normalize_recovery_code(response.json()["recovery_code"])) == 25
    assert (await anon_client.get("/api/auth/me")).json()["username"] == "ana"


async def test_status_says_whether_there_are_accounts(
    empty_db: aiosqlite.Connection, make_client: MakeClient, app: FastAPI
) -> None:
    async with make_client(app) as client:
        assert (await client.get("/api/auth/status")).json() == {"has_accounts": True}
        await empty_db.execute("DELETE FROM users")
        assert (await client.get("/api/auth/status")).json() == {"has_accounts": False}


@pytest.mark.parametrize("name", [TEST_USERNAME, TEST_USERNAME.upper(), "\uff56\uff4f\uff49\uff44"])
async def test_a_username_is_taken_whatever_its_case(
    anon_client: httpx.AsyncClient, name: str
) -> None:
    response = await sign_up(anon_client, name)

    assert response.status_code == 409
    assert code_of(response) == "USERNAME_TAKEN"
    assert "set-cookie" not in response.headers


async def test_two_simultaneous_sign_ups_with_a_name_create_one(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient, db: aiosqlite.Connection
) -> None:
    responses = await asyncio.gather(sign_up(anon_client), sign_up(other))

    assert sorted(r.status_code for r in responses) == [201, 409]
    async with db.execute("SELECT COUNT(*) FROM users WHERE username = 'ana'") as cursor:
        row = await cursor.fetchone()
    assert row is not None and row[0] == 1


@pytest.mark.parametrize(
    "name",
    ["ab", "x" * 33, "con espacio", " ana", "ana\n", "a\u202ena", "a/b", "<b>x", "void\u3164"],
)
async def test_invalid_usernames(anon_client: httpx.AsyncClient, name: str) -> None:
    response = await sign_up(anon_client, name)

    assert response.status_code == 422
    assert name not in response.json()["error"]["message"]


@pytest.mark.parametrize("password", ["x" * 11, "x" * 1025])
async def test_invalid_passwords(anon_client: httpx.AsyncClient, password: str) -> None:
    response = await sign_up(anon_client, password=password)

    assert response.status_code == 422
    assert password not in response.text


async def test_sign_ups_are_limited(anon_client: httpx.AsyncClient) -> None:
    for i in range(SIGN_UPS_PER_HOUR):
        assert (await sign_up(anon_client, f"user{i}")).status_code == 201

    response = await sign_up(anon_client, "uno-mas")

    assert response.status_code == 429
    assert code_of(response) == "TOO_MANY_SIGN_UPS"
    assert 0 < int(response.headers["Retry-After"]) <= 3600


async def test_nothing_secret_is_stored_or_logged(
    anon_client: httpx.AsyncClient, db: aiosqlite.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    created = await sign_up(anon_client)
    code = created.json()["recovery_code"]
    token = anon_client.cookies[SESSION_COOKIE]
    await sign_in(anon_client, password="equivocada equivocada")

    dump = "\n".join([line async for line in db.iterdump()])
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app"))
    for secret in (PASSWORD, code, normalize_recovery_code(code), token):
        assert secret not in dump
        assert secret not in ours
    assert "ana" not in ours
    async with db.execute("SELECT * FROM users WHERE username = 'ana'") as cursor:
        row = await cursor.fetchone()
    assert row is not None
    assert row["password_hash"].startswith("$argon2id$")
    assert row["recovery_hash"].startswith("$argon2id$")


# --- sign in and cookie ----------------------------------------------------------------------


async def test_the_cookie_is_hardened_and_ends_with_the_browser(
    anon_client: httpx.AsyncClient,
) -> None:
    response = await sign_in(anon_client, TEST_USERNAME, TEST_PASSWORD)

    assert response.status_code == 204
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api" in cookie
    assert "Max-Age" not in cookie and "expires" not in cookie.lower()
    assert "Secure" not in cookie


async def test_remember_keeps_the_cookie(anon_client: httpx.AsyncClient) -> None:
    response = await sign_in(anon_client, TEST_USERNAME, TEST_PASSWORD, remember=True)

    assert f"Max-Age={30 * 24 * 3600}" in response.headers["set-cookie"]


async def test_secure_flag_when_configured(
    app: FastAPI, db: aiosqlite.Connection, make_client: MakeClient
) -> None:
    app.state.settings = make_settings(cookie_secure=True)
    await with_auth(app, db)
    async with make_client(app) as client:
        response = await sign_in(client, TEST_USERNAME, TEST_PASSWORD)
    assert "Secure" in response.headers["set-cookie"]


async def test_the_username_ignores_the_case(anon_client: httpx.AsyncClient) -> None:
    assert (await sign_in(anon_client, TEST_USERNAME.upper(), TEST_PASSWORD)).status_code == 204
    assert (await anon_client.get("/api/auth/me")).json()["username"] == TEST_USERNAME


async def test_wrong_name_and_wrong_password_give_the_same_error(
    anon_client: httpx.AsyncClient,
) -> None:
    bodies = []
    for name, password in ((TEST_USERNAME, "equivocada"), ("nadie", TEST_PASSWORD)):
        response = await sign_in(anon_client, name, password)
        assert response.status_code == 401
        error = response.json()["error"]
        bodies.append((error["code"], error["message"]))
    assert bodies[0] == bodies[1] == ("INVALID_CREDENTIALS", "Usuario o contraseña incorrectos")


async def test_an_unknown_name_also_computes_a_hash(
    db: aiosqlite.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = AuthService(
        make_settings(), SqliteUserRepository(db), SqliteSessionRepository(db), CHEAP_HASHER
    )
    verified: list[str] = []
    original = type(CHEAP_HASHER).verify

    def spy(self: object, stored: str, secret: str) -> bool:
        verified.append(stored)
        return original(CHEAP_HASHER, stored, secret)

    monkeypatch.setattr(type(CHEAP_HASHER), "verify", spy)
    with pytest.raises(Exception, match="incorrectos"):
        await service.sign_in("nadie", "x", device="", remember=False)
    assert len(verified) == 1


@pytest.mark.parametrize("token", ["", "x", "a.b.c", "é"])
async def test_made_up_tokens_are_rejected(anon_client: httpx.AsyncClient, token: str) -> None:
    response = await anon_client.get(
        "/api/auth/me", headers={"Cookie": f"{SESSION_COOKIE}={token}".encode()}
    )
    assert response.status_code == 401


async def test_the_hash_of_the_database_is_not_a_token(
    client: httpx.AsyncClient, db: aiosqlite.Connection, other: httpx.AsyncClient
) -> None:
    async with db.execute("SELECT token_hash, id FROM sessions") as cursor:
        row = await cursor.fetchone()
    assert row is not None
    for stolen in row:
        other.cookies.set(SESSION_COOKIE, stolen, path="/api")
        assert (await other.get("/api/auth/me")).status_code == 401


async def test_sessions_expire_and_are_deleted(db: aiosqlite.Connection) -> None:
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    service = AuthService(
        make_settings(session_ttl_hours=2, session_remember_days=5),
        SqliteUserRepository(db),
        SqliteSessionRepository(db),
        CHEAP_HASHER,
        clock=lambda: now[0],
    )
    short = await service.sign_in(TEST_USERNAME, TEST_PASSWORD, device="", remember=False)
    long = await service.sign_in(TEST_USERNAME, TEST_PASSWORD, device="", remember=True)

    now[0] += timedelta(hours=2)
    with pytest.raises(Exception, match="caducada"):
        await service.authenticate(short.token)
    await service.authenticate(long.token)
    now[0] += timedelta(days=5)
    with pytest.raises(Exception, match="caducada"):
        await service.authenticate(long.token)

    await service.sign_in(TEST_USERNAME, TEST_PASSWORD, device="", remember=False)
    async with db.execute("SELECT COUNT(*) FROM sessions") as cursor:
        row = await cursor.fetchone()
    assert row is not None and row[0] == 1


async def test_sessions_survive_a_restart(
    client: httpx.AsyncClient, app: FastAPI, db: aiosqlite.Connection
) -> None:
    await with_auth(app, db)
    assert (await client.get("/api/auth/me")).status_code == 200


# --- attempt limits --------------------------------------------------------------------------


async def test_an_account_is_locked_after_five_failures_and_the_others_are_not(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    await sign_up(other)
    for _ in range(5):
        assert (await sign_in(anon_client, "ANA", "equivocada")).status_code == 401

    locked = await sign_in(anon_client)  # the right one doesn't get in either
    assert locked.status_code == 429
    assert code_of(locked) == "TOO_MANY_ATTEMPTS"
    assert 0 < int(locked.headers["Retry-After"]) <= 300
    await log_in(anon_client)


async def test_simultaneous_attempts_cannot_pass_the_limit(
    anon_client: httpx.AsyncClient,
) -> None:
    responses = await asyncio.gather(
        *(sign_in(anon_client, TEST_USERNAME, f"mal-{i}") for i in range(12))
    )
    assert sorted(r.status_code for r in responses) == [401] * 5 + [429] * 7


async def test_a_success_forgets_only_the_failures_of_its_account(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    await sign_up(other)
    for _ in range(4):
        await sign_in(anon_client, TEST_USERNAME, "equivocada")
        await sign_in(anon_client, "ana", "equivocada")
    await log_in(anon_client)
    for _ in range(4):
        assert (await sign_in(anon_client, TEST_USERNAME, "equivocada")).status_code == 401
    assert (await sign_in(anon_client, "ana", "equivocada")).status_code == 401
    assert (await sign_in(anon_client, "ana", "equivocada")).status_code == 429


def test_the_limiter_slides_and_has_a_total() -> None:
    now = [0.0]
    limiter = AttemptLimiter(2, 3, 10, clock=lambda: now[0])
    assert limiter.acquire("a") is None
    now[0] = 4
    assert limiter.acquire("a") is None
    assert limiter.acquire("a") == 6
    assert limiter.acquire("b") is None
    assert limiter.acquire("c") == 6  # the total
    now[0] = 10
    assert limiter.acquire("c") is None
    limiter.succeed("a")
    assert limiter.acquire("a") is None


# --- recovery --------------------------------------------------------------------------------


async def recover(
    client: httpx.AsyncClient, code: str, username: str = "ana", password: str = NEW_PASSWORD
) -> httpx.Response:
    return await client.post(
        "/api/auth/recover",
        json={"username": username, "recovery_code": code, "new_password": password},
    )


async def test_recovering_changes_the_password_and_the_code_and_closes_sessions(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    code = (await sign_up(other)).json()["recovery_code"]

    # As somebody would copy it by hand.
    response = await recover(anon_client, f" {code.lower().replace('-', ' ')} ", "Ana")

    assert response.status_code == 200
    new_code = response.json()["recovery_code"]
    assert response.json()["username"] == "ana" and new_code != code
    assert (await anon_client.get("/api/auth/me")).status_code == 200
    assert (await other.get("/api/auth/me")).status_code == 401
    assert (await sign_in(other)).status_code == 401
    assert (await sign_in(other, password=NEW_PASSWORD)).status_code == 204
    assert (await recover(other, code)).status_code == 403  # it works once
    assert (await recover(other, new_code)).status_code == 200


async def test_a_code_used_twice_at_once_works_once(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    code = (await sign_up(anon_client)).json()["recovery_code"]

    responses = await asyncio.gather(
        recover(anon_client, code), recover(other, code, password=PASSWORD + "2")
    )

    assert sorted(r.status_code for r in responses) == [200, 403]


async def test_a_wrong_recovery_says_nothing_and_is_limited(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    code = (await sign_up(other)).json()["recovery_code"]
    unknown = await recover(anon_client, code, "nadie")
    wrong = await recover(anon_client, new_recovery_code())
    assert unknown.status_code == wrong.status_code == 403
    assert unknown.json()["error"]["message"] == wrong.json()["error"]["message"]
    for _ in range(4):
        await recover(anon_client, new_recovery_code())
    assert (await recover(anon_client, code)).status_code == 429


async def test_trying_passwords_does_not_block_the_recovery(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    code = (await sign_up(other)).json()["recovery_code"]
    for _ in range(6):
        await sign_in(anon_client, password="equivocada")

    assert (await recover(anon_client, code)).status_code == 200


async def test_the_recovery_code_can_be_replaced_with_the_password(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    old = (await sign_up(anon_client)).json()["recovery_code"]

    wrong = await anon_client.post("/api/auth/recovery-code", json={"current_password": "x"})
    assert wrong.status_code == 403 and code_of(wrong) == "INVALID_CURRENT_PASSWORD"
    right = await anon_client.post("/api/auth/recovery-code", json={"current_password": PASSWORD})

    assert right.status_code == 200
    assert (await recover(other, old)).status_code == 403
    assert (await recover(other, right.json()["recovery_code"])).status_code == 200


# --- password change -------------------------------------------------------------------------


async def change(client: httpx.AsyncClient, current: str, new: str) -> httpx.Response:
    return await client.post(
        "/api/auth/password", json={"current_password": current, "new_password": new}
    )


async def test_changing_the_password_closes_the_other_sessions(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    await sign_up(anon_client, remember=True)
    await sign_in(other)
    old_token = anon_client.cookies[SESSION_COOKIE]

    response = await change(anon_client, PASSWORD, NEW_PASSWORD)

    assert response.status_code == 204
    assert "Max-Age" in response.headers["set-cookie"]  # still remembered
    assert (await anon_client.get("/api/auth/me")).status_code == 200
    assert anon_client.cookies[SESSION_COOKIE] != old_token
    assert (await other.get("/api/auth/me")).status_code == 401
    assert (await sign_in(other)).status_code == 401
    assert (await sign_in(other, password=NEW_PASSWORD)).status_code == 204


async def test_a_wrong_current_password_counts_as_a_failure(
    anon_client: httpx.AsyncClient,
) -> None:
    await sign_up(anon_client)
    for _ in range(5):
        response = await change(anon_client, "equivocada", NEW_PASSWORD)
        assert response.status_code == 403
    assert (await change(anon_client, PASSWORD, NEW_PASSWORD)).status_code == 429
    assert (await anon_client.get("/api/auth/me")).status_code == 200


async def test_two_simultaneous_changes_keep_one(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    await sign_up(anon_client)
    await sign_in(other)
    responses = await asyncio.gather(
        change(anon_client, PASSWORD, NEW_PASSWORD), change(other, PASSWORD, NEW_PASSWORD + "2")
    )
    codes = sorted(r.status_code for r in responses)
    assert codes[0] == 204 and codes[1] in (401, 403, 409)


async def test_a_password_checked_before_a_change_opens_no_session(
    db: aiosqlite.Connection,
) -> None:
    users, sessions = SqliteUserRepository(db), SqliteSessionRepository(db)
    checked = await users.by_username(TEST_USERNAME)
    assert checked is not None
    await users.set_password(
        checked.id, CHEAP_HASHER.hash(NEW_PASSWORD), expected_hash=checked.password_hash
    )
    now = datetime.now(UTC)
    assert not await sessions.create(
        checked, "h", "", now, now + timedelta(hours=1), remember=False
    )


# --- sessions --------------------------------------------------------------------------------


async def test_sign_out_closes_only_this_session(
    client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    await log_in(other)
    token = client.cookies[SESSION_COOKIE]

    response = await client.post("/api/auth/sign-out")

    assert response.status_code == 204
    assert response.headers["Clear-Site-Data"] == '"cache"'
    assert SESSION_COOKIE not in client.cookies
    client.cookies.set(SESSION_COOKIE, token, path="/api")  # a copy of the cookie
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await other.get("/api/auth/me")).status_code == 200


async def test_sessions_are_listed_and_closed(
    client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    await client.post(
        "/api/auth/sign-in",
        json={"username": TEST_USERNAME, "password": TEST_PASSWORD},
        headers={"User-Agent": FIREFOX},
    )
    await log_in(other)
    listed = (await other.get("/api/auth/sessions")).json()["sessions"]
    assert len(listed) == 2  # signing in again closed the first one of that browser
    assert [s["current"] for s in listed].count(True) == 1
    firefox = next(s for s in listed if s["device"] == "Firefox en Linux")

    assert (await other.delete(f"/api/auth/sessions/{firefox['id']}")).status_code == 204
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await other.delete(f"/api/auth/sessions/{firefox['id']}")).status_code == 404
    assert (await other.delete("/api/auth/sessions")).status_code == 204
    [left] = (await other.get("/api/auth/sessions")).json()["sessions"]
    assert left["current"] is True


async def test_api_responses_are_not_stored_by_the_browser(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/auth/me")).headers["cache-control"] == "no-store"


async def test_the_old_login_is_gone(anon_client: httpx.AsyncClient) -> None:
    for path in ("login", "logout", "setup"):
        assert (await anon_client.post(f"/api/auth/{path}", json={})).status_code == 404


# --- domain ----------------------------------------------------------------------------------


def test_usernames() -> None:
    assert normalize_username("Víctor.G-1_x") == "Víctor.G-1_x"
    assert normalize_username("Vi\u0301ctor") == "Víctor"
    assert username_key("VÍCTOR") == username_key("Vi\u0301ctor")


def test_recovery_codes() -> None:
    codes = {new_recovery_code() for _ in range(50)}
    assert len(codes) == 50
    assert normalize_recovery_code(" o1il-abc ") == "0111ABC"


@pytest.mark.parametrize(
    ("agent", "label"),
    [
        (FIREFOX, "Firefox en Linux"),
        ("Mozilla/5.0 (Windows NT 10.0) Chrome/140.0 Safari/537.36 Edg/140.0", "Edge en Windows"),
        ("Mozilla/5.0 (Linux; Android 16) Chrome/140.0 Mobile Safari/537.36", "Chrome en Android"),
        ("<script>", "Dispositivo desconocido"),
    ],
)
def test_device_labels(agent: str, label: str) -> None:
    assert device_label(agent) == label


# --- security review -------------------------------------------------------------------------


async def test_failures_without_a_session_do_not_reach_who_is_inside_nor_the_recovery(
    anon_client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    code = (await sign_up(other)).json()["recovery_code"]
    for i in range(50):  # the whole server
        await sign_in(anon_client, "ana" if i < 5 else f"name{i}", "equivocada")
    assert (await sign_in(anon_client)).status_code == 429

    assert (await change(other, PASSWORD, NEW_PASSWORD)).status_code == 204
    assert (await recover(anon_client, code)).status_code == 200


async def test_taken_names_have_their_own_limit(anon_client: httpx.AsyncClient) -> None:
    for _ in range(TAKEN_NAMES_PER_HOUR):
        assert (await sign_up(anon_client, TEST_USERNAME)).status_code == 409
    assert (await sign_up(anon_client, TEST_USERNAME)).status_code == 429
    assert (await sign_up(anon_client)).status_code == 201


async def test_the_least_used_sessions_are_closed(db: aiosqlite.Connection) -> None:
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    service = AuthService(
        make_settings(),
        SqliteUserRepository(db),
        SqliteSessionRepository(db),
        CHEAP_HASHER,
        clock=lambda: now[0],
    )
    tokens = []
    for _ in range(MAX_SESSIONS + 1):
        now[0] += timedelta(minutes=1)
        opened = await service.sign_in(TEST_USERNAME, TEST_PASSWORD, device="", remember=False)
        tokens.append(opened.token)
    with pytest.raises(Exception, match="caducada"):
        await service.authenticate(tokens[0])
    session = await service.authenticate(tokens[1])
    assert len(await service.list_sessions(session)) == MAX_SESSIONS


async def test_a_page_of_another_user_is_told_so(client: httpx.AsyncClient) -> None:
    me = (await client.get("/api/auth/me")).json()["id"]
    body = {"model": "m"}
    path = "/api/conversations"
    mine = await client.post(path, json=body, headers={"X-Txat-User": me})
    assert mine.status_code == 201
    stale = await client.post(path, json=body, headers={"X-Txat-User": "otro"})
    assert stale.status_code == 409 and code_of(stale) == "SESSION_USER_CHANGED"
    assert len((await client.get(path)).json()["conversations"]) <= 1


@pytest.mark.parametrize(
    ("host", "ok"),
    [
        ("192.168.1.10:5173", True),
        ("[::1]:8000", True),
        ("localhost:5173", True),
        ("kali", True),
        ("kali.local:5173", True),
        ("txat.example.org", True),  # ALLOWED_HOSTS
        ("evil.example", False),
        ("192.168.1.10.evil.example:5173", False),
        ("x.txat.example.org", False),
        ("evil.example.", False),
        ("[", False),
        ("", False),
    ],
)
def test_home_hosts(host: str, ok: bool) -> None:
    assert is_home_host(host, ["txat.example.org"]) is ok


async def test_a_page_with_its_own_domain_cannot_use_the_api(
    anon_client: httpx.AsyncClient,
) -> None:
    response = await anon_client.get("/api/auth/status", headers={"Host": "evil.example:5173"})
    assert response.status_code == 403 and code_of(response) == "HOST_NOT_ALLOWED"


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Origin": "http://testserver"}, 204),
        ({"Origin": "http://localhost:5173"}, 204),  # CORS_ORIGINS
        ({}, 204),
        ({"Origin": "http://testserver:8080"}, 403),
        ({"Origin": "http://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
    ],
)
async def test_only_its_own_page_can_change_things(
    client: httpx.AsyncClient, headers: dict[str, str], status: int
) -> None:
    assert (await client.post("/api/auth/sign-out", headers=headers)).status_code == status


async def test_the_files_of_a_user_have_a_quota(
    app: FastAPI, client: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    app.state.settings = app.state.settings.model_copy(update={"upload_user_quota_mb": 1})
    await sign_up(other)

    async def upload(who: httpx.AsyncClient) -> httpx.Response:
        chat = (await who.post("/api/conversations", json={"model": "m"})).json()["id"]
        files = {"file": ("a.txt", b"a" * 600_000, "text/plain")}
        return await who.post(f"/api/conversations/{chat}/attachments", files=files)

    assert (await upload(client)).status_code == 201
    full = await upload(client)
    assert full.status_code == 413 and code_of(full) == "UPLOAD_QUOTA_EXCEEDED"
    assert (await upload(other)).status_code == 201


async def test_a_rejected_write_leaves_no_transaction_open(db: aiosqlite.Connection) -> None:
    with pytest.raises(aiosqlite.IntegrityError):
        await SqliteConversationRepository(db, "eva").add_message("x", "user", "x", "done")
    assert not db.in_transaction
