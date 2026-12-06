"""Credentials in the database (ADR-026): migration v8, .env import, session secret and reads
on every request."""

import hashlib
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import aiosqlite
import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.adapters.sqlite.auth import SqliteAuthRepository
from app.adapters.sqlite.database import MIGRATIONS, connect
from app.api.dependencies import get_llm_provider
from app.core.auth import SESSION_COOKIE, AuthStatus
from app.core.config import Settings
from app.main import create_app
from tests.conftest import (
    TEST_PASSWORD,
    TEST_PASSWORD_HASH,
    TEST_SESSION_SECRET,
    TEST_USERNAME,
    FakeLLMProvider,
    log_in,
    make_settings,
    with_auth,
)

GOOD = {"username": TEST_USERNAME, "password": TEST_PASSWORD}
NEW_PASSWORD = "another long password"
NEW_HASH = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(NEW_PASSWORD)
BROKEN_HASH = "=19=65536,t=3,p=4"


@pytest.fixture
def db_path(tmp_path: Path) -> str:
    return str(tmp_path / "txatbot.db")


@pytest.fixture
async def file_db(db_path: str) -> AsyncIterator[aiosqlite.Connection]:
    connection = await connect(db_path)
    yield connection
    await connection.close()


def app_with_logs(caplog: pytest.LogCaptureFixture, settings: Settings) -> FastAPI:
    """create_app() replaces the root handlers (configure_logging): put caplog's back."""
    application = create_app(settings)
    logging.getLogger().addHandler(caplog.handler)
    return application


async def other_process(db_path: str) -> aiosqlite.Connection:
    """A second connection to the same file, like `app.cli` run next to the backend."""
    return await connect(db_path)


# --- Migration and repository ----------------------------------------------------------------


async def test_migration_v8_creates_a_single_row_user_table(db: aiosqlite.Connection) -> None:
    async with db.execute("PRAGMA user_version") as cursor:
        row = await cursor.fetchone()
    assert row is not None and row[0] == len(MIGRATIONS) == 8

    await db.execute(
        "INSERT INTO auth_user (id, username, password_hash, password_changed_at)"
        " VALUES (1, 'a', 'h', 'now')"
    )
    with pytest.raises(aiosqlite.IntegrityError):
        await db.execute(
            "INSERT INTO auth_user (id, username, password_hash, password_changed_at)"
            " VALUES (2, 'b', 'h', 'now')"
        )


async def test_create_credentials_only_once(db: aiosqlite.Connection) -> None:
    repo = SqliteAuthRepository(db)
    assert await repo.get_credentials() is None

    assert await repo.create_credentials("void", TEST_PASSWORD_HASH) is True
    assert await repo.create_credentials("other", NEW_HASH, created_by_dev_login=True) is False

    stored = await repo.get_credentials()
    assert stored is not None
    assert (stored.username, stored.password_hash) == ("void", TEST_PASSWORD_HASH)
    assert stored.created_by_dev_login is False


async def test_update_credentials_never_creates_a_user(db: aiosqlite.Connection) -> None:
    repo = SqliteAuthRepository(db)
    assert await repo.update_credentials(NEW_HASH) is False
    assert await repo.get_credentials() is None

    await repo.create_credentials("void", TEST_PASSWORD_HASH)
    before = await repo.get_credentials()
    assert await repo.update_credentials(NEW_HASH) is True
    after = await repo.get_credentials()
    assert before is not None and after is not None
    assert (after.username, after.password_hash) == ("void", NEW_HASH)
    assert after.password_changed_at > before.password_changed_at

    assert await repo.update_credentials(NEW_HASH, username="nuevo") is True
    renamed = await repo.get_credentials()
    assert renamed is not None and renamed.username == "nuevo"


async def test_session_secret_is_never_overwritten(db: aiosqlite.Connection) -> None:
    repo = SqliteAuthRepository(db)

    assert await repo.get_or_create_session_secret("first" * 10) == "first" * 10
    assert await repo.get_or_create_session_secret("second" * 10) == "first" * 10


# --- Import from .env --------------------------------------------------------------------------


async def test_imports_valid_env_credentials(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = await with_auth(app_with_logs(caplog, make_settings()), db)

    stored = await SqliteAuthRepository(db).get_credentials()
    assert stored is not None
    assert (stored.username, stored.password_hash) == (TEST_USERNAME, TEST_PASSWORD_HASH)
    assert stored.created_by_dev_login is False
    assert "can now be removed from .env" in caplog.text
    assert "version before v8" in caplog.text
    assert await app.state.auth_service.status() is AuthStatus.CONFIGURED
    async with make_client(app) as c:
        await log_in(c)
        assert (await c.get("/api/auth/me")).json() == {"username": TEST_USERNAME}


async def test_import_marks_dev_login_users(db: aiosqlite.Connection) -> None:
    await with_auth(create_app(make_settings(dev_login=True)), db)

    stored = await SqliteAuthRepository(db).get_credentials()
    assert stored is not None and stored.created_by_dev_login is True


async def test_env_credentials_are_ignored_once_there_is_a_user(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await SqliteAuthRepository(db).create_credentials("dueño", NEW_HASH)

    app = await with_auth(app_with_logs(caplog, make_settings()), db)

    stored = await SqliteAuthRepository(db).get_credentials()
    assert stored is not None and (stored.username, stored.password_hash) == ("dueño", NEW_HASH)
    assert "AUTH_USERNAME/AUTH_PASSWORD_HASH are ignored" in caplog.text
    async with make_client(app) as c:
        assert (await c.post("/api/auth/login", json=GOOD)).status_code == 401
        ok = await c.post("/api/auth/login", json={"username": "dueño", "password": NEW_PASSWORD})
        assert ok.status_code == 204


async def test_broken_env_hash_is_not_imported_and_fails_closed(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = await with_auth(app_with_logs(caplog, make_settings(auth_password_hash=BROKEN_HASH)), db)

    assert await SqliteAuthRepository(db).get_credentials() is None
    assert "AUTH_PASSWORD_HASH is not a valid argon2id hash" in caplog.text
    # No first-run setup for a broken .env: it must be fixed by hand.
    assert await app.state.auth_service.status() is AuthStatus.MISCONFIGURED
    async with make_client(app) as c:
        login = await c.post("/api/auth/login", json=GOOD)
        models = await c.get("/api/models")
    assert login.status_code == models.status_code == 503
    assert login.json()["error"]["code"] == "AUTH_NOT_CONFIGURED"


async def test_without_user_or_env_credentials_setup_is_needed(db: aiosqlite.Connection) -> None:
    app = await with_auth(create_app(make_settings(auth_username="", auth_password_hash="")), db)

    assert await app.state.auth_service.status() is AuthStatus.NEEDS_SETUP


# --- Session secret ----------------------------------------------------------------------------


async def test_env_session_secret_is_used_and_not_stored(db: aiosqlite.Connection) -> None:
    await with_auth(create_app(make_settings()), db)

    async with db.execute("SELECT count(*) FROM app_settings WHERE key = 'session_secret'") as cur:
        row = await cur.fetchone()
    assert row is not None and row[0] == 0


async def test_short_env_session_secret_fails_closed_without_generating(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = await with_auth(app_with_logs(caplog, make_settings(session_secret="too-short")), db)

    assert "SESSION_SECRET has fewer than 32 characters" in caplog.text
    assert await app.state.auth_service.status() is AuthStatus.MISCONFIGURED
    async with make_client(app) as c:
        assert (await c.post("/api/auth/login", json=GOOD)).status_code == 503
        assert (await c.get("/api/models")).status_code == 503
    async with db.execute("SELECT count(*) FROM app_settings WHERE key = 'session_secret'") as cur:
        row = await cur.fetchone()
    assert row is not None and row[0] == 0


def lifespan_settings(tmp_path: Path, db_path: str, **overrides: object) -> Settings:
    return make_settings(
        database_url=f"sqlite:///{db_path}",
        upload_dir=str(tmp_path / "uploads"),
        session_secret="",
        **overrides,
    )


async def stored_secret(db_path: str) -> str:
    connection = await connect(db_path)
    try:
        async with connection.execute(
            "SELECT value FROM app_settings WHERE key = 'session_secret'"
        ) as cursor:
            row = await cursor.fetchone()
    finally:
        await connection.close()
    assert row is not None
    return str(row[0])


async def test_lifespan_generates_a_persistent_secret_and_imports(
    tmp_path: Path,
    db_path: str,
    fake_llm: FakeLLMProvider,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    app = create_app(lifespan_settings(tmp_path, db_path))
    app.dependency_overrides[get_llm_provider] = lambda: fake_llm
    async with app.router.lifespan_context(app):
        async with make_client(app) as c:
            await log_in(c)
            assert (await c.get("/api/auth/me")).status_code == 200
            # The memory settings are the only app_settings an endpoint returns.
            assert await stored_secret(db_path) not in (await c.get("/api/memories")).text
    first = await stored_secret(db_path)
    assert len(first) >= 64

    second_app = create_app(lifespan_settings(tmp_path, db_path))
    async with second_app.router.lifespan_context(second_app):
        async with make_client(second_app) as c:
            await log_in(c)
    assert await stored_secret(db_path) == first


# --- Reads on every request --------------------------------------------------------------------


async def test_hash_changed_from_outside_closes_sessions_without_restart(
    db_path: str,
    file_db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    app = await with_auth(create_app(make_settings()), file_db)
    async with make_client(app) as c:
        await log_in(c)
        token = c.cookies[SESSION_COOKIE]

        cli = await other_process(db_path)
        try:
            assert await SqliteAuthRepository(cli).update_credentials(NEW_HASH) is True
        finally:
            await cli.close()

        assert (await c.get("/api/auth/me")).status_code == 401
        c.cookies.clear()
        assert (await c.post("/api/auth/login", json=GOOD)).status_code == 401
        new = {"username": TEST_USERNAME, "password": NEW_PASSWORD}
        assert (await c.post("/api/auth/login", json=new)).status_code == 204
        assert (await c.get("/api/auth/me")).status_code == 200

    async with make_client(app) as c:
        c.cookies.set(SESSION_COOKIE, token)
        assert (await c.get("/api/auth/me")).status_code == 401


async def test_username_changed_in_the_database_invalidates_tokens(
    db_path: str,
    file_db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    app = await with_auth(create_app(make_settings()), file_db)
    async with make_client(app) as c:
        await log_in(c)

        cli = await other_process(db_path)
        try:
            await cli.execute("UPDATE auth_user SET username = 'otro' WHERE id = 1")
            await cli.commit()
        finally:
            await cli.close()

        assert (await c.get("/api/auth/me")).status_code == 401


# --- QA: extra cases for acceptance criterion 4 and session invalidation -----------------------


async def test_second_lifespan_start_keeps_the_database_user_and_warns(
    tmp_path: Path,
    db_path: str,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Real restart with the same .env: the import does not run again and the log says so."""
    first = app_with_logs(caplog, lifespan_settings(tmp_path, db_path))
    async with first.router.lifespan_context(first):
        assert "can now be removed from .env" in caplog.text
        async with make_client(first) as c:
            await log_in(c)

    # A password change made after the import (from the app or the CLI) must survive a restart.
    cli = await other_process(db_path)
    try:
        assert await SqliteAuthRepository(cli).update_credentials(NEW_HASH) is True
    finally:
        await cli.close()

    caplog.clear()
    second = app_with_logs(caplog, lifespan_settings(tmp_path, db_path))
    async with second.router.lifespan_context(second):
        assert "AUTH_USERNAME/AUTH_PASSWORD_HASH are ignored" in caplog.text
        assert "can now be removed from .env" not in caplog.text
        async with make_client(second) as c:
            assert (await c.post("/api/auth/login", json=GOOD)).status_code == 401
            new = {"username": TEST_USERNAME, "password": NEW_PASSWORD}
            assert (await c.post("/api/auth/login", json=new)).status_code == 204


async def test_broken_env_hash_is_ignored_when_the_database_has_a_user(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Once the user is in the database, a broken AUTH_PASSWORD_HASH must not take login down."""
    await SqliteAuthRepository(db).create_credentials(TEST_USERNAME, TEST_PASSWORD_HASH)

    app = await with_auth(app_with_logs(caplog, make_settings(auth_password_hash=BROKEN_HASH)), db)

    assert await app.state.auth_service.status() is AuthStatus.CONFIGURED
    assert "AUTH_USERNAME/AUTH_PASSWORD_HASH are ignored" in caplog.text
    assert "not a valid argon2id hash" not in caplog.text
    async with make_client(app) as c:
        await log_in(c)
        assert (await c.get("/api/auth/me")).status_code == 200


async def test_rehash_of_the_same_password_closes_sessions(
    db_path: str,
    file_db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    """New salt = new fingerprint: reset-password with the same password still logs out."""
    app = await with_auth(create_app(make_settings()), file_db)
    same_password_hash = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(
        TEST_PASSWORD
    )
    assert same_password_hash != TEST_PASSWORD_HASH
    async with make_client(app) as c:
        await log_in(c)

        cli = await other_process(db_path)
        try:
            assert await SqliteAuthRepository(cli).update_credentials(same_password_hash) is True
        finally:
            await cli.close()

        assert (await c.get("/api/auth/me")).status_code == 401
        c.cookies.clear()
        await log_in(c)
        assert (await c.get("/api/auth/me")).status_code == 200


async def test_username_change_via_repository_closes_sessions_and_needs_new_name(
    db_path: str,
    file_db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    """reset-password --username path: update_credentials(hash, username) from another conn."""
    app = await with_auth(create_app(make_settings()), file_db)
    async with make_client(app) as c:
        await log_in(c)

        cli = await other_process(db_path)
        try:
            assert await SqliteAuthRepository(cli).update_credentials(NEW_HASH, "nuevo") is True
        finally:
            await cli.close()

        assert (await c.get("/api/auth/me")).status_code == 401
        c.cookies.clear()
        old_name = {"username": TEST_USERNAME, "password": NEW_PASSWORD}
        assert (await c.post("/api/auth/login", json=old_name)).status_code == 401
        new_name = {"username": "nuevo", "password": NEW_PASSWORD}
        assert (await c.post("/api/auth/login", json=new_name)).status_code == 204
        assert (await c.get("/api/auth/me")).json() == {"username": "nuevo"}


async def test_user_removed_from_outside_answers_503(
    db_path: str,
    file_db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    app = await with_auth(create_app(make_settings()), file_db)
    async with make_client(app) as c:
        await log_in(c)

        cli = await other_process(db_path)
        try:
            await cli.execute("DELETE FROM auth_user")
            await cli.commit()
        finally:
            await cli.close()

        response = await c.get("/api/auth/me")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "AUTH_NOT_CONFIGURED"


async def test_env_session_secret_wins_over_a_stored_one(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    """A secret generated in an earlier start is not used while SESSION_SECRET is set."""
    stored = await SqliteAuthRepository(db).get_or_create_session_secret("g" * 64)
    app = await with_auth(create_app(make_settings()), db)
    async with make_client(app) as c:
        await log_in(c)
        token = c.cookies[SESSION_COOKIE]

    def loads(secret: str) -> object:
        return URLSafeTimedSerializer(
            secret, salt="txat-session", signer_kwargs={"digest_method": hashlib.sha256}
        ).loads(token)

    assert loads(TEST_SESSION_SECRET)
    with pytest.raises(BadSignature):
        loads(stored)


# --- Fails closed on bad stored or partial data ------------------------------------------------


async def test_repository_refuses_to_store_an_invalid_hash(db: aiosqlite.Connection) -> None:
    repo = SqliteAuthRepository(db)
    with pytest.raises(ValueError, match="argon2id"):
        await repo.create_credentials("void", "plain password")
    assert await repo.get_credentials() is None

    await repo.create_credentials("void", TEST_PASSWORD_HASH)
    with pytest.raises(ValueError, match="argon2id"):
        await repo.update_credentials(BROKEN_HASH)
    stored = await repo.get_credentials()
    assert stored is not None and stored.password_hash == TEST_PASSWORD_HASH


@pytest.mark.parametrize(
    ("column", "value", "log"),
    [
        ("password_hash", BROKEN_HASH, "stored password hash is not a valid argon2id hash"),
        ("password_changed_at", "not a date", "stored login user can't be read"),
    ],
)
async def test_corrupt_stored_user_fails_closed(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
    column: str,
    value: str,
    log: str,
) -> None:
    app = await with_auth(app_with_logs(caplog, make_settings()), db)
    async with make_client(app) as c:
        await log_in(c)
        await db.execute(f"UPDATE auth_user SET {column} = ? WHERE id = 1", (value,))  # noqa: S608
        await db.commit()

        me = await c.get("/api/auth/me")
        login = await c.post("/api/auth/login", json=GOOD)

    assert me.status_code == login.status_code == 503
    assert login.json()["error"]["code"] == "AUTH_NOT_CONFIGURED"
    assert await app.state.auth_service.status() is AuthStatus.MISCONFIGURED
    assert log in caplog.text


async def test_corrupt_stored_user_does_not_stop_startup_or_get_replaced(
    db: aiosqlite.Connection,
) -> None:
    await SqliteAuthRepository(db).create_credentials("dueño", NEW_HASH)
    await db.execute("UPDATE auth_user SET password_changed_at = 'x' WHERE id = 1")
    await db.commit()

    app = await with_auth(create_app(make_settings()), db)

    assert await app.state.auth_service.status() is AuthStatus.MISCONFIGURED
    async with db.execute("SELECT username FROM auth_user") as cursor:
        assert [row[0] for row in await cursor.fetchall()] == ["dueño"]


async def test_short_session_secret_in_the_database_fails_closed(
    db: aiosqlite.Connection,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await db.execute("INSERT INTO app_settings (key, value) VALUES ('session_secret', 'short')")
    await db.commit()

    app = await with_auth(app_with_logs(caplog, make_settings(session_secret="")), db)

    assert "session secret stored in the database is too short" in caplog.text
    assert await app.state.auth_service.status() is AuthStatus.MISCONFIGURED
    async with make_client(app) as c:
        assert (await c.post("/api/auth/login", json=GOOD)).status_code == 503


@pytest.mark.parametrize(
    ("overrides", "missing"),
    [
        ({"auth_username": ""}, "AUTH_USERNAME"),
        ({"auth_password_hash": ""}, "AUTH_PASSWORD_HASH"),
    ],
)
async def test_half_set_env_credentials_are_misconfigured(
    db: aiosqlite.Connection,
    caplog: pytest.LogCaptureFixture,
    overrides: dict[str, str],
    missing: str,
) -> None:
    app = await with_auth(app_with_logs(caplog, make_settings(**overrides)), db)

    assert await SqliteAuthRepository(db).get_credentials() is None
    assert await app.state.auth_service.status() is AuthStatus.MISCONFIGURED
    assert f"{missing} is missing" in caplog.text


async def test_update_credentials_with_expected_hash_is_a_compare_and_swap(
    db: aiosqlite.Connection,
) -> None:
    repo = SqliteAuthRepository(db)
    assert await repo.update_credentials(NEW_HASH, expected_hash=NEW_HASH) is False
    assert await repo.create_credentials(TEST_USERNAME, TEST_PASSWORD_HASH) is True

    assert await repo.update_credentials(NEW_HASH, expected_hash=NEW_HASH) is False
    stored = await repo.get_credentials()
    assert stored is not None and stored.password_hash == TEST_PASSWORD_HASH

    assert await repo.update_credentials(NEW_HASH, expected_hash=TEST_PASSWORD_HASH) is True
    stored = await repo.get_credentials()
    assert stored is not None and stored.password_hash == NEW_HASH
