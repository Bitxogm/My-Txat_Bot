"""Password change (ADR-026, spec docs/specs/first-run-auth.md, criterion 2): POST
/api/auth/password."""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import aiosqlite
import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI

from app.adapters.sqlite.auth import SqliteAuthRepository
from app.core.auth import SESSION_COOKIE
from tests.conftest import TEST_PASSWORD, TEST_USERNAME, log_in

NEW_PASSWORD = "otra contraseña larga"
WRONG_PASSWORD = "no-es-la-actual-xyz"


def error_code(response: httpx.Response) -> str:
    return str(response.json()["error"]["code"])


def change(current: str = TEST_PASSWORD, new: str = NEW_PASSWORD) -> dict[str, str]:
    return {"current_password": current, "new_password": new}


async def login_status(client: httpx.AsyncClient, password: str) -> int:
    response = await client.post(
        "/api/auth/login", json={"username": TEST_USERNAME, "password": password}
    )
    return response.status_code


async def test_change_renews_this_session_and_closes_the_others(
    app: FastAPI,
    client: httpx.AsyncClient,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    async with make_client(app) as other:
        await log_in(other)
        old_cookie = client.cookies[SESSION_COOKIE]

        response = await client.post("/api/auth/password", json=change())

        assert response.status_code == 204
        set_cookie = response.headers["set-cookie"].lower()
        assert set_cookie.startswith(f"{SESSION_COOKIE}=")
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie
        assert client.cookies[SESSION_COOKIE] != old_cookie
        assert (await client.get("/api/auth/me")).json() == {"username": TEST_USERNAME}
        stale = await other.get("/api/auth/me")
        assert stale.status_code == 401
        assert error_code(stale) == "UNAUTHORIZED"

    async with make_client(app) as fresh:
        assert await login_status(fresh, TEST_PASSWORD) == 401
        assert await login_status(fresh, NEW_PASSWORD) == 204


async def test_the_same_password_is_allowed_and_closes_the_other_sessions(
    app: FastAPI,
    client: httpx.AsyncClient,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    db: aiosqlite.Connection,
) -> None:
    before = await SqliteAuthRepository(db).get_credentials()
    async with make_client(app) as other:
        await log_in(other)

        response = await client.post("/api/auth/password", json=change(new=TEST_PASSWORD))

        assert response.status_code == 204
        assert (await client.get("/api/auth/me")).status_code == 200
        assert (await other.get("/api/auth/me")).status_code == 401
    after = await SqliteAuthRepository(db).get_credentials()
    assert before is not None and after is not None
    assert after.password_hash != before.password_hash  # new salt
    async with make_client(app) as fresh:
        assert await login_status(fresh, TEST_PASSWORD) == 204


async def test_wrong_current_password_is_generic_and_keeps_the_session(
    client: httpx.AsyncClient, db: aiosqlite.Connection
) -> None:
    before = await SqliteAuthRepository(db).get_credentials()

    response = await client.post("/api/auth/password", json=change(current=WRONG_PASSWORD))

    assert response.status_code == 403
    assert error_code(response) == "INVALID_CURRENT_PASSWORD"
    assert response.json()["error"]["message"] == "Contraseña actual incorrecta"
    assert "set-cookie" not in response.headers
    assert (await client.get("/api/auth/me")).status_code == 200
    assert await SqliteAuthRepository(db).get_credentials() == before


async def test_wrong_current_password_counts_in_the_login_limiter(
    app: FastAPI,
    client: httpx.AsyncClient,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    """Default settings: 5 failures in the window, shared with the login."""
    for _ in range(5):
        response = await client.post("/api/auth/password", json=change(current=WRONG_PASSWORD))
        assert response.status_code == 403

    blocked = await client.post("/api/auth/password", json=change())
    assert blocked.status_code == 429
    assert error_code(blocked) == "TOO_MANY_ATTEMPTS"
    assert "set-cookie" not in blocked.headers
    async with make_client(app) as other:
        assert await login_status(other, TEST_PASSWORD) == 429


async def test_successful_change_resets_the_limiter(client: httpx.AsyncClient) -> None:
    for _ in range(4):
        await client.post("/api/auth/password", json=change(current=WRONG_PASSWORD))
    assert (await client.post("/api/auth/password", json=change())).status_code == 204

    for _ in range(4):
        response = await client.post("/api/auth/password", json=change(current=WRONG_PASSWORD))
        assert response.status_code == 403


async def test_requires_a_session(anon_client: httpx.AsyncClient) -> None:
    response = await anon_client.post("/api/auth/password", json=change())

    assert response.status_code == 401
    assert error_code(response) == "UNAUTHORIZED"
    assert await login_status(anon_client, TEST_PASSWORD) == 204


@pytest.mark.parametrize(
    "body",
    [
        change(new="n" * 11),
        change(new="n" * 1025),
        change(current=""),
        change(current="c" * 1025),
    ],
)
async def test_rejects_out_of_range_input_without_echo(
    client: httpx.AsyncClient, body: dict[str, str]
) -> None:
    response = await client.post("/api/auth/password", json=body)

    assert response.status_code == 422
    assert error_code(response) == "VALIDATION_ERROR"
    for value in body.values():
        if value:
            assert value not in response.text
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_invalid_input_does_not_count_in_the_limiter(client: httpx.AsyncClient) -> None:
    for _ in range(6):
        response = await client.post("/api/auth/password", json=change(new="corta"))
        assert response.status_code == 422

    assert (await client.post("/api/auth/password", json=change())).status_code == 204


async def test_accepts_the_upper_limits_without_stripping(
    app: FastAPI,
    client: httpx.AsyncClient,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    new = " " + "n" * 1022 + " "
    assert (await client.post("/api/auth/password", json=change(new=new))).status_code == 204

    async with make_client(app) as fresh:
        assert await login_status(fresh, new.strip()) == 401
        assert await login_status(fresh, new) == 204


async def test_passwords_and_hashes_are_never_logged(
    client: httpx.AsyncClient, db: aiosqlite.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    # create_app() replaced the root handlers (configure_logging): put caplog's back.
    logging.getLogger().addHandler(caplog.handler)
    # INFO is the default LOG_LEVEL. At DEBUG, aiosqlite logs SQL parameters (hashes included).
    caplog.set_level(logging.INFO)
    old = await SqliteAuthRepository(db).get_credentials()

    await client.post("/api/auth/password", json=change(current=WRONG_PASSWORD))
    assert (await client.post("/api/auth/password", json=change())).status_code == 204

    new = await SqliteAuthRepository(db).get_credentials()
    assert old is not None and new is not None
    assert "Failed password change attempt" in caplog.text
    for secret in (
        WRONG_PASSWORD,
        TEST_PASSWORD,
        NEW_PASSWORD,
        old.password_hash,
        new.password_hash,
    ):
        assert secret not in caplog.text


def test_debug_logging_keeps_sql_parameters_out_of_the_logs() -> None:
    """aiosqlite would log each query with its parameters (password hashes) at DEBUG."""
    from app.core.logging import configure_logging

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        configure_logging("DEBUG")
        assert not logging.getLogger("aiosqlite").isEnabledFor(logging.DEBUG)
    finally:
        root.handlers, root.level = handlers, level


async def test_failed_logins_also_block_the_change_without_touching_the_password(
    app: FastAPI,
    client: httpx.AsyncClient,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
    db: aiosqlite.Connection,
) -> None:
    """The limiter is shared both ways: login failures (from any client) block the change."""
    before = await SqliteAuthRepository(db).get_credentials()
    async with make_client(app) as attacker:
        for _ in range(3):
            assert await login_status(attacker, WRONG_PASSWORD) == 401
    for _ in range(2):
        response = await client.post("/api/auth/password", json=change(current=WRONG_PASSWORD))
        assert response.status_code == 403

    blocked = await client.post("/api/auth/password", json=change())

    assert blocked.status_code == 429
    assert error_code(blocked) == "TOO_MANY_ATTEMPTS"
    assert await SqliteAuthRepository(db).get_credentials() == before
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_concurrent_changes_let_exactly_one_win(
    app: FastAPI,
    client: httpx.AsyncClient,
    make_client: Callable[[FastAPI], httpx.AsyncClient],
) -> None:
    """Both requests verify the same old hash; the compare-and-swap lets only one write."""
    first, second = "primera contraseña nueva", "segunda contraseña nueva"
    async with make_client(app) as other:
        await log_in(other)
        responses = await asyncio.gather(
            client.post("/api/auth/password", json=change(new=first)),
            other.post("/api/auth/password", json=change(new=second)),
        )

        assert sorted(r.status_code for r in responses) == [204, 409]
        winner_index = 0 if responses[0].status_code == 204 else 1
        loser = responses[1 - winner_index]
        assert error_code(loser) == "PASSWORD_CHANGED_CONCURRENTLY"
        assert "set-cookie" not in loser.headers
        winner_client = (client, other)[winner_index]
        assert (await winner_client.get("/api/auth/me")).status_code == 200

    winner_password = (first, second)[winner_index]
    loser_password = (first, second)[1 - winner_index]
    async with make_client(app) as fresh:
        assert await login_status(fresh, loser_password) == 401
        assert await login_status(fresh, TEST_PASSWORD) == 401
        assert await login_status(fresh, winner_password) == 204


async def test_change_from_outside_between_check_and_update_answers_409(
    app: FastAPI,
    client: httpx.AsyncClient,
    db: aiosqlite.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Like a CLI reset-password landing right before the UPDATE: it is not overwritten."""
    outside = SqliteAuthRepository(db)
    outside_hash = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("desde la cli!")
    repository = app.state.auth_service._repository
    original = repository.update_credentials

    async def update_after_outside_change(*args: Any, **kwargs: Any) -> bool:
        assert await outside.update_credentials(outside_hash) is True
        return bool(await original(*args, **kwargs))

    monkeypatch.setattr(repository, "update_credentials", update_after_outside_change)

    response = await client.post("/api/auth/password", json=change())

    assert response.status_code == 409
    assert error_code(response) == "PASSWORD_CHANGED_CONCURRENTLY"
    assert "set-cookie" not in response.headers
    stored = await outside.get_credentials()
    assert stored is not None
    assert stored.password_hash == outside_hash
