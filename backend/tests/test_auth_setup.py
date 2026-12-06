"""First-run setup (ADR-026, spec docs/specs/first-run-auth.md, criterion 1): GET /api/auth/status,
POST /api/auth/setup and the one-time code."""

import asyncio
import logging
import unicodedata
from collections.abc import Callable
from pathlib import Path

import aiosqlite
import httpx
import pytest
from fastapi import FastAPI

from app.adapters.sqlite.auth import SqliteAuthRepository
from app.api.dependencies import get_llm_provider
from app.core.auth import (
    SESSION_COOKIE,
    SETUP_CODE_LOG_PREFIX,
    AuthService,
    LoginRateLimiter,
    create_auth_service,
)
from app.core.config import Settings
from app.core.errors import InvalidSetupCodeError
from app.domain.auth import normalize_username
from app.main import create_app
from tests.conftest import (
    TEST_PASSWORD_HASH,
    TEST_USERNAME,
    FakeLLMProvider,
    make_settings,
    with_auth,
)

NEW_PASSWORD = "doce-chars!!"  # exactly the 12-character minimum
NO_ENV_USER = {"auth_username": "", "auth_password_hash": ""}
BROKEN_HASH = "=19=65536,t=3,p=4"


def error_code(response: httpx.Response) -> str:
    return str(response.json()["error"]["code"])


def app_with_logs(caplog: pytest.LogCaptureFixture, settings: Settings) -> FastAPI:
    """create_app() replaces the root handlers (configure_logging): put caplog's back."""
    application = create_app(settings)
    logging.getLogger().addHandler(caplog.handler)
    caplog.set_level(logging.INFO)
    return application


def code_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage().startswith(SETUP_CODE_LOG_PREFIX)]


def logged_code(caplog: pytest.LogCaptureFixture) -> str:
    records = code_records(caplog)
    assert len(records) == 1
    return records[0].getMessage().removeprefix(SETUP_CODE_LOG_PREFIX).strip()


async def setup_app(
    caplog: pytest.LogCaptureFixture, db: aiosqlite.Connection, **overrides: object
) -> tuple[FastAPI, str]:
    """A backend started without a user nor AUTH_* in .env, and the code it logged."""
    app = await with_auth(app_with_logs(caplog, make_settings(**NO_ENV_USER, **overrides)), db)
    return app, logged_code(caplog)


def body(code: str, username: str = "nuevo", password: str = NEW_PASSWORD) -> dict[str, str]:
    return {"code": code, "username": username, "password": password}


# --- GET /api/auth/status ----------------------------------------------------------------------


async def test_status_is_false_when_configured(anon_client: httpx.AsyncClient) -> None:
    response = await anon_client.get("/api/auth/status")

    assert response.status_code == 200
    assert response.json() == {"needs_setup": False}


async def test_status_is_true_without_user(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, _ = await setup_app(caplog, db)
    async with make_client(app) as c:
        response = await c.get("/api/auth/status")

    assert response.json() == {"needs_setup": True}


async def test_status_is_false_when_misconfigured(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = await with_auth(app_with_logs(caplog, make_settings(auth_password_hash=BROKEN_HASH)), db)
    async with make_client(app) as c:
        response = await c.get("/api/auth/status")

    assert response.json() == {"needs_setup": False}


# --- POST /api/auth/setup ----------------------------------------------------------------------


async def test_setup_creates_the_user_and_logs_in(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db)
    decomposed = "Jose\u0301"  # "José" with a combining accent
    async with make_client(app) as c:
        response = await c.post("/api/auth/setup", json=body(code, decomposed))

        assert response.status_code == 204
        cookie = response.headers["set-cookie"].lower()
        assert cookie.startswith(f"{SESSION_COOKIE}=")
        assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api" in cookie
        assert "max-age=259200" in cookie
        assert (await c.get("/api/auth/me")).json() == {"username": "José"}
        assert (await c.get("/api/auth/status")).json() == {"needs_setup": False}
        again = await c.post("/api/auth/setup", json=body(code))
        assert again.status_code == 409
        assert error_code(again) == "SETUP_ALREADY_DONE"
        assert "set-cookie" not in again.headers

    stored = await SqliteAuthRepository(db).get_credentials()
    assert stored is not None
    assert stored.username == unicodedata.normalize("NFC", decomposed) == "José"
    assert stored.password_hash.startswith("$argon2id$")
    assert stored.created_by_dev_login is False

    # The code was spent with the user: even without a user it would not work again.
    await db.execute("DELETE FROM auth_user")
    await db.commit()
    async with make_client(app) as c:
        reused = await c.post("/api/auth/setup", json=body(code))
    assert reused.status_code == 403
    assert error_code(reused) == "INVALID_SETUP_CODE"


async def test_new_user_can_log_in_with_the_new_password(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db)
    async with make_client(app) as c:
        assert (await c.post("/api/auth/setup", json=body(code))).status_code == 204
    async with make_client(app) as c:
        login = await c.post(
            "/api/auth/login", json={"username": "nuevo", "password": NEW_PASSWORD}
        )
    assert login.status_code == 204


async def test_wrong_code_is_generic_and_burns_after_five(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A roomy limiter so only the code's own counter is tested here.
    app, code = await setup_app(caplog, db, login_max_failures=50)
    async with make_client(app) as c:
        for _ in range(5):
            wrong = await c.post("/api/auth/setup", json=body("not-the-code"))
            assert wrong.status_code == 403
            assert wrong.json()["error"]["message"] == "Código incorrecto"
            assert "set-cookie" not in wrong.headers
        right = await c.post("/api/auth/setup", json=body(code))
        status = await c.get("/api/auth/status")

    assert right.status_code == 403
    assert error_code(right) == "INVALID_SETUP_CODE"
    assert "set-cookie" not in right.headers
    assert await SqliteAuthRepository(db).get_credentials() is None
    # Still no user: the setup is needed, only a restart brings a new code.
    assert status.json() == {"needs_setup": True}


async def test_code_counter_is_independent_of_the_limiter(
    db: aiosqlite.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A successful login resets the limiter; that must not give the code more attempts."""
    caplog.set_level(logging.INFO)
    limiter = LoginRateLimiter(max_failures=50, window_seconds=60)
    service = await create_auth_service(
        make_settings(**NO_ENV_USER), SqliteAuthRepository(db), limiter
    )
    code = logged_code(caplog)

    for _ in range(3):
        with pytest.raises(InvalidSetupCodeError):
            await service.setup("wrong", "nuevo", NEW_PASSWORD)
    limiter.reset()  # what a successful login does
    for _ in range(2):
        with pytest.raises(InvalidSetupCodeError):
            await service.setup("wrong", "nuevo", NEW_PASSWORD)

    with pytest.raises(InvalidSetupCodeError):
        await service.setup(code, "nuevo", NEW_PASSWORD)


async def test_existing_user_answers_409_without_comparing(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, code = await setup_app(caplog, db)
    # Created from outside after startup (e.g. dev-login), while the code is still active.
    await SqliteAuthRepository(db).create_credentials(TEST_USERNAME, TEST_PASSWORD_HASH)
    service: AuthService = app.state.auth_service
    compared: list[str] = []
    monkeypatch.setattr(service, "_check_setup_code", lambda c: compared.append(c) or True)

    async with make_client(app) as c:
        for candidate in (code, "wrong"):
            response = await c.post("/api/auth/setup", json=body(candidate))
            assert response.status_code == 409
            assert error_code(response) == "SETUP_ALREADY_DONE"
            assert "set-cookie" not in response.headers
            assert TEST_USERNAME not in response.text

    assert compared == []


async def test_misconfigured_has_no_code_and_answers_generic(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = await with_auth(app_with_logs(caplog, make_settings(auth_password_hash=BROKEN_HASH)), db)

    assert code_records(caplog) == []
    async with make_client(app) as c:
        response = await c.post("/api/auth/setup", json=body("anything"))
    assert response.status_code == 403
    assert error_code(response) == "INVALID_SETUP_CODE"
    assert await SqliteAuthRepository(db).get_credentials() is None


@pytest.mark.parametrize(
    "username",
    [
        " intruso",
        "intruso ",
        "intru\x00so",
        "intru\tso",
        "intru\u200bso",  # zero-width space
        "intru\u202eso",  # right-to-left override
        "intru\u2028so",  # line separator
        "intru\u00a0so",  # no-break space
        "",
        "intruso" * 15,
    ],
)
async def test_rejects_invalid_usernames_without_echo(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
    username: str,
) -> None:
    app, code = await setup_app(caplog, db)
    async with make_client(app) as c:
        response = await c.post("/api/auth/setup", json=body(code, username))

    assert response.status_code == 422
    assert error_code(response) == "VALIDATION_ERROR"
    assert "intru" not in response.text
    assert code not in response.text
    assert await SqliteAuthRepository(db).get_credentials() is None


@pytest.mark.parametrize(
    "overrides", [{"password": "x" * 11}, {"password": "x" * 1025}, {"code": "c" * 65}]
)
async def test_rejects_out_of_range_password_or_code(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
    overrides: dict[str, str],
) -> None:
    app, code = await setup_app(caplog, db)
    async with make_client(app) as c:
        response = await c.post("/api/auth/setup", json={**body(code), **overrides})

    assert response.status_code == 422
    assert overrides.get("password", overrides.get("code", "")) not in response.text


async def test_password_is_not_stripped(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db)
    padded = "  espacios incluidos  "
    async with make_client(app) as c:
        assert (
            await c.post("/api/auth/setup", json=body(code, password=padded))
        ).status_code == 204
        stripped = {"username": "nuevo", "password": padded.strip()}
        assert (await c.post("/api/auth/login", json=stripped)).status_code == 401
        exact = {"username": "nuevo", "password": padded}
        assert (await c.post("/api/auth/login", json=exact)).status_code == 204


async def test_concurrent_setups_create_a_single_user(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db)
    async with make_client(app) as c:
        responses = await asyncio.gather(
            c.post("/api/auth/setup", json=body(code, "primero")),
            c.post("/api/auth/setup", json=body(code, "segundo")),
        )

    by_status = {r.status_code: r for r in responses}
    assert sorted(by_status) == [204, 409]
    assert by_status[204].headers["set-cookie"].startswith(f"{SESSION_COOKIE}=")
    assert "set-cookie" not in by_status[409].headers
    assert error_code(by_status[409]) == "SETUP_ALREADY_DONE"
    stored = await SqliteAuthRepository(db).get_credentials()
    assert stored is not None and stored.username in {"primero", "segundo"}


async def test_global_limiter_blocks_the_setup_even_with_the_right_code(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db, login_max_failures=3, login_window_seconds=60)
    async with make_client(app) as c:
        for _ in range(3):
            assert (await c.post("/api/auth/setup", json=body("wrong"))).status_code == 403
        blocked = await c.post("/api/auth/setup", json=body(code))

    assert blocked.status_code == 429
    assert error_code(blocked) == "TOO_MANY_ATTEMPTS"
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60
    assert await SqliteAuthRepository(db).get_credentials() is None


async def test_limiter_with_default_settings_blocks_after_five(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, _ = await setup_app(caplog, db)
    async with make_client(app) as c:
        statuses = [
            (await c.post("/api/auth/setup", json=body("wrong"))).status_code for _ in range(6)
        ]

    assert statuses == [403] * 5 + [429]


# --- The code in the logs ------------------------------------------------------------------------


def lifespan_settings(tmp_path: Path, **overrides: object) -> Settings:
    return make_settings(
        database_url=f"sqlite:///{tmp_path / 'txatbot.db'}",
        upload_dir=str(tmp_path / "uploads"),
        session_secret="",
        **overrides,
    )


async def test_code_is_logged_once_at_startup_and_nowhere_else(
    tmp_path: Path,
    fake_llm: FakeLLMProvider,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = app_with_logs(caplog, lifespan_settings(tmp_path, **NO_ENV_USER))
    app.dependency_overrides[get_llm_provider] = lambda: fake_llm
    responses: list[httpx.Response] = []
    async with app.router.lifespan_context(app):
        code = logged_code(caplog)
        assert len(code) >= 22  # token_urlsafe(16): 128 bits
        [record] = code_records(caplog)
        assert record.levelno == logging.WARNING
        assert record.getMessage() == f"{SETUP_CODE_LOG_PREFIX} {code}"
        async with make_client(app) as c:
            responses.append(await c.get("/api/auth/status"))
            responses.append(await c.post("/api/auth/setup", json=body("wrong")))
            responses.append(await c.post("/api/auth/setup", json=body(code, "x\u200b")))
            responses.append(await c.post("/api/auth/setup", json=body(code)))
            responses.append(await c.post("/api/auth/setup", json=body(code)))
            responses.append(await c.get("/api/auth/me"))

    assert [r.status_code for r in responses] == [200, 403, 422, 204, 409, 200]
    for response in responses:
        assert code not in response.text
        assert code not in str(response.headers)
    assert sum(code in r.getMessage() for r in caplog.records) == 1


async def test_existing_install_imports_env_and_generates_no_code(
    tmp_path: Path,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = app_with_logs(caplog, lifespan_settings(tmp_path))
    async with app.router.lifespan_context(app):
        assert "can now be removed from .env" in caplog.text
        assert code_records(caplog) == []
        async with make_client(app) as c:
            assert (await c.get("/api/auth/status")).json() == {"needs_setup": False}
            response = await c.post("/api/auth/setup", json=body("anything"))
    assert response.status_code == 409


# --- Username rule (also used by reset-password --username) --------------------------------------


def test_normalize_username_returns_nfc() -> None:
    assert normalize_username("Jose\u0301") == "José"
    assert normalize_username("void") == "void"
    assert normalize_username("Void Gm") == "Void Gm"  # inner U+0020 is allowed


@pytest.mark.parametrize(
    "value",
    [
        "\ufeffvoid",
        "vo\u200did",
        "vo\u2029id",
        "vo\x7fid",
        " ",
        "vo\ue000id",  # private use (Co)
        "vo\u0378id",  # unassigned (Cn)
        "vo\ud800id",  # lone surrogate (Cs)
        "vo\u00a0id",  # no-break space (Zs)
        "vo\u3000id",  # ideographic space (Zs)
        "vo\u2009id",  # thin space (Zs)
    ],
)
def test_normalize_username_rejects_invisible_characters(value: str) -> None:
    with pytest.raises(ValueError) as exc:
        normalize_username(value)
    assert "void" not in str(exc.value) and "vo" not in str(exc.value)


# --- Order and limits (QA) ---------------------------------------------------------------------


async def test_invalid_input_spends_neither_limiter_nor_code(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Validation runs before reserving the attempt: 422s never count as failures."""
    app, code = await setup_app(caplog, db)
    async with make_client(app) as c:
        for _ in range(10):
            response = await c.post("/api/auth/setup", json=body("wrong", password="corta"))
            assert response.status_code == 422
        ok = await c.post("/api/auth/setup", json=body(code))

    assert ok.status_code == 204


async def test_accepts_inputs_at_the_upper_limits(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db)
    username = "u" * 100
    password = "p" * 1024
    async with make_client(app) as c:
        wrong_64 = await c.post("/api/auth/setup", json=body("c" * 64))
        ok = await c.post("/api/auth/setup", json=body(code, username, password))
        login = await c.post("/api/auth/login", json={"username": username, "password": password})

    assert wrong_64.status_code == 403  # 64 characters is a valid length, just the wrong code
    assert ok.status_code == 204
    assert login.status_code == 204


async def test_corrupt_user_row_answers_409_and_is_not_overwritten(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db)
    await SqliteAuthRepository(db).create_credentials(TEST_USERNAME, TEST_PASSWORD_HASH)
    await db.execute("UPDATE auth_user SET password_changed_at = 'x' WHERE id = 1")
    await db.commit()
    async with make_client(app) as c:
        response = await c.post("/api/auth/setup", json=body(code))

    assert response.status_code == 409
    assert "set-cookie" not in response.headers
    async with db.execute("SELECT username, password_hash FROM auth_user") as cursor:
        rows = list(await cursor.fetchall())
    assert [tuple(r) for r in rows] == [(TEST_USERNAME, TEST_PASSWORD_HASH)]


async def test_wrong_candidates_and_passwords_are_never_logged(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, code = await setup_app(caplog, db)
    candidate = "candidato-erroneo-xyz"
    async with make_client(app) as c:
        await c.post("/api/auth/setup", json=body(candidate))
        assert (await c.post("/api/auth/setup", json=body(code))).status_code == 204

    assert candidate not in caplog.text
    assert NEW_PASSWORD not in caplog.text


async def test_status_endpoint_does_not_log_the_misconfiguration(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GET /api/auth/status is public: calling it must not fill the logs."""
    await SqliteAuthRepository(db).create_credentials(TEST_USERNAME, TEST_PASSWORD_HASH)
    await db.execute("UPDATE auth_user SET password_hash = 'not-a-hash'")
    await db.commit()
    app = await with_auth(app_with_logs(caplog, make_settings(**NO_ENV_USER)), db)
    startup = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("not a valid argon2id hash" in r.getMessage() for r in startup)

    caplog.clear()
    async with make_client(app) as c:
        for _ in range(3):
            assert (await c.get("/api/auth/status")).json() == {"needs_setup": False}
        assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
        # Login and authenticated requests still log it.
        assert (await c.get("/api/auth/me")).status_code == 503
    assert any("not a valid argon2id hash" in r.getMessage() for r in caplog.records)
