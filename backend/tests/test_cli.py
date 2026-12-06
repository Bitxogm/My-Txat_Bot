"""app.cli: reset-password, dev-login on the database and the deprecated helpers (ADR-026, spec
docs/specs/first-run-auth.md, criterion 3)."""

import asyncio
import logging
import unicodedata
from collections.abc import Iterator
from pathlib import Path

import aiosqlite
import pytest
from argon2 import PasswordHasher

from app import cli
from app.adapters.sqlite.auth import SqliteAuthRepository
from app.adapters.sqlite.database import connect, schema_version
from app.core.auth import AuthService, create_auth_service
from app.core.config import Settings
from app.core.errors import InvalidCredentialsError, UnauthorizedError
from app.domain.auth import StoredCredentials
from tests.conftest import (
    TEST_PASSWORD,
    TEST_PASSWORD_HASH,
    TEST_SESSION_SECRET,
    TEST_USERNAME,
    make_settings,
)

NEW_PASSWORD = "una contraseña nueva y larga"
# Variables that would leak from the developer's shell into Settings().
_ENV_VARIABLES = (
    "APP_ENV",
    "DATABASE_URL",
    "AUTH_USERNAME",
    "AUTH_PASSWORD_HASH",
    "DEV_LOGIN",
    "SESSION_SECRET",
    "PROVIDERS",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def answers(monkeypatch: pytest.MonkeyPatch, *values: str) -> list[str]:
    """Make getpass return `values` in order; returns the prompts it was called with."""
    queue: Iterator[str] = iter(values)
    prompts: list[str] = []

    def fake_getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(queue)

    monkeypatch.setattr(cli.getpass, "getpass", fake_getpass)
    return prompts


def no_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_prompt: str = "") -> str:
        raise AssertionError("getpass should not be called")

    monkeypatch.setattr(cli.getpass, "getpass", fail)


def db_settings(path: Path) -> Settings:
    return Settings(app_env="test", _env_file=None, database_url=f"sqlite:///{path}")  # type: ignore[call-arg]


async def _seed(path: Path, username: str, password_hash: str, dev_login: bool) -> None:
    db = await connect(str(path))
    try:
        await SqliteAuthRepository(db).create_credentials(
            username, password_hash, created_by_dev_login=dev_login
        )
    finally:
        await db.close()


def seed(
    path: Path,
    username: str = TEST_USERNAME,
    password_hash: str = TEST_PASSWORD_HASH,
    dev_login: bool = False,
) -> None:
    asyncio.run(_seed(path, username, password_hash, dev_login))


async def _stored(path: Path) -> StoredCredentials | None:
    db = await connect(str(path))
    try:
        return await SqliteAuthRepository(db).get_credentials()
    finally:
        await db.close()


def stored(path: Path) -> StoredCredentials | None:
    return asyncio.run(_stored(path))


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip().removeprefix("export ").strip()] = value.strip().strip("'\"")
    return values


# --- reset-password ----------------------------------------------------------------------------


async def test_reset_password_applies_to_a_running_service_and_closes_its_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "txatbot.db"
    backend_db = await connect(str(path))
    try:
        repository = SqliteAuthRepository(backend_db)
        await repository.create_credentials(TEST_USERNAME, TEST_PASSWORD_HASH)
        service = AuthService(make_settings(), repository, TEST_SESSION_SECRET)
        token = await service.login(TEST_USERNAME, TEST_PASSWORD)
        assert (await service.authenticate(token)).username == TEST_USERNAME
        answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

        # Its own event loop in another thread, like a separate process next to the backend.
        assert await asyncio.to_thread(cli.reset_password, None, db_settings(path)) == 0

        with pytest.raises(UnauthorizedError):
            await service.authenticate(token)
        with pytest.raises(InvalidCredentialsError):
            await service.login(TEST_USERNAME, TEST_PASSWORD)
        new_token = await service.login(TEST_USERNAME, NEW_PASSWORD)
        assert (await service.authenticate(new_token)).username == TEST_USERNAME
    finally:
        await backend_db.close()


def test_reset_password_stores_a_new_hash_and_never_shows_the_password(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "txatbot.db"
    seed(path)
    before = stored(path)
    prompts = answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    assert cli.reset_password(settings=db_settings(path)) == 0

    after = stored(path)
    assert before is not None and after is not None
    assert after.username == TEST_USERNAME
    assert after.created_by_dev_login is False
    assert after.password_changed_at > before.password_changed_at
    assert PasswordHasher().verify(after.password_hash, NEW_PASSWORD)
    assert len(prompts) == 2
    out, err = capsys.readouterr()
    assert "sesiones" in out
    for text in (out, err, caplog.text, *prompts):
        assert NEW_PASSWORD not in text


def test_reset_password_from_main_uses_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)
    monkeypatch.setattr(cli, "get_settings", lambda: db_settings(path))
    answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    assert cli.main(["reset-password"]) == 0

    after = stored(path)
    assert after is not None and PasswordHasher().verify(after.password_hash, NEW_PASSWORD)


def test_reset_password_changes_the_username_normalized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)
    answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)
    decomposed = unicodedata.normalize("NFD", "Víctor")

    assert cli.reset_password(decomposed, db_settings(path)) == 0

    after = stored(path)
    assert after is not None and after.username == unicodedata.normalize("NFC", "Víctor")


@pytest.mark.parametrize("username", ["  padded", "evil‮admin", "", "x" * 101])
def test_reset_password_rejects_invalid_usernames_without_echo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    username: str,
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)
    no_prompt(monkeypatch)

    assert cli.reset_password(username, db_settings(path)) == 1

    err = capsys.readouterr().err
    assert "no válido" in err
    if username.strip():
        assert username.strip() not in err
    after = stored(path)
    assert after is not None
    assert (after.username, after.password_hash) == (TEST_USERNAME, TEST_PASSWORD_HASH)


def test_reset_password_without_a_user_fails_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "txatbot.db"
    asyncio.run(_stored(path))  # an existing, migrated database without a user
    no_prompt(monkeypatch)

    assert cli.reset_password(settings=db_settings(path)) == 1

    assert "asistente" in capsys.readouterr().err
    assert stored(path) is None


def test_reset_password_does_not_create_a_missing_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "data" / "txatbot.db"
    no_prompt(monkeypatch)

    assert cli.reset_password(settings=db_settings(path)) == 1

    assert "No hay usuario" in capsys.readouterr().err
    assert not path.parent.exists()


@pytest.mark.parametrize(
    "typed",
    [
        (NEW_PASSWORD, NEW_PASSWORD + "x"),
        ("corta", "corta"),
        ("x" * 1025, "x" * 1025),
    ],
)
def test_reset_password_rejects_bad_input_and_keeps_the_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    typed: tuple[str, str],
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)
    answers(monkeypatch, *typed)

    assert cli.reset_password(settings=db_settings(path)) == 1

    after = stored(path)
    assert after is not None and after.password_hash == TEST_PASSWORD_HASH
    out, err = capsys.readouterr()
    assert out == ""
    assert typed[0] not in err


def test_reset_password_accepts_spaces_at_the_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)
    padded = "  " + NEW_PASSWORD + "  "
    answers(monkeypatch, padded, padded)

    assert cli.reset_password(settings=db_settings(path)) == 0

    after = stored(path)
    assert after is not None and PasswordHasher().verify(after.password_hash, padded)


def test_reset_password_cancelled_input_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)

    def eof(_prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr(cli.getpass, "getpass", eof)

    assert cli.reset_password(settings=db_settings(path)) == 1
    after = stored(path)
    assert after is not None and after.password_hash == TEST_PASSWORD_HASH


# --- dev-login ---------------------------------------------------------------------------------


def _fake_repo(tmp_path: Path, backend_env: str | None = None) -> Path:
    (tmp_path / "backend").mkdir()
    (tmp_path / "frontend").mkdir()
    if backend_env is not None:
        (tmp_path / "backend" / ".env").write_text(backend_env)
    return tmp_path


def dev_db(root: Path) -> Path:
    """Default DATABASE_URL (./data/txatbot.db) taken from backend/, as `uvicorn` run there."""
    return root / "backend" / "data" / "txatbot.db"


def card(root: Path) -> dict[str, str]:
    return read_env(root / "frontend" / ".env.local")


def test_dev_login_creates_a_marked_user_in_an_empty_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _fake_repo(tmp_path)

    assert cli.dev_login(root) == 0

    user = stored(dev_db(root))
    values = card(root)
    assert user is not None and user.created_by_dev_login is True
    assert user.username == values["DEV_LOGIN_USER"] == "void"
    assert PasswordHasher().verify(user.password_hash, values["DEV_LOGIN_PASSWORD"])
    assert (root / "frontend" / ".env.local").stat().st_mode & 0o777 == 0o600
    assert not (root / "backend" / ".env").exists()
    assert values["DEV_LOGIN_PASSWORD"] not in capsys.readouterr().out


def test_dev_login_uses_the_database_url_of_backend_env(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path, "DATABASE_URL=sqlite:///../data/shared.db\nOTHER=keep\n")
    original = (root / "backend" / ".env").read_text()

    assert cli.dev_login(root) == 0

    assert stored(root / "data" / "shared.db") is not None
    assert not dev_db(root).exists()
    assert (root / "backend" / ".env").read_text() == original


def test_dev_login_rotates_its_own_user_without_force(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path)
    cli.dev_login(root)
    first = card(root)["DEV_LOGIN_PASSWORD"]

    assert cli.dev_login(root) == 0

    second = card(root)["DEV_LOGIN_PASSWORD"]
    user = stored(dev_db(root))
    assert second != first
    assert user is not None and user.created_by_dev_login is True
    assert PasswordHasher().verify(user.password_hash, second)


def test_dev_login_does_not_replace_a_real_user_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _fake_repo(tmp_path)
    seed(dev_db(root), username="alice")

    assert cli.dev_login(root) == 1
    assert "Acer" in capsys.readouterr().err
    user = stored(dev_db(root))
    assert user is not None and (user.username, user.password_hash) == ("alice", TEST_PASSWORD_HASH)
    assert not (root / "frontend" / ".env.local").exists()

    assert cli.dev_login(root, force=True) == 0
    user = stored(dev_db(root))
    assert user is not None and user.username == "void" and user.created_by_dev_login is True
    assert PasswordHasher().verify(user.password_hash, card(root)["DEV_LOGIN_PASSWORD"])
    # Taken over: the next run no longer needs --force.
    assert cli.dev_login(root) == 0


def test_dev_login_does_not_preempt_env_credentials_waiting_for_import(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path, f"AUTH_USERNAME=alice\nAUTH_PASSWORD_HASH='{TEST_PASSWORD_HASH}'\n")

    assert cli.dev_login(root) == 1

    assert stored(dev_db(root)) is None


def test_dev_login_takes_the_user_imported_from_its_old_env_as_its_own(tmp_path: Path) -> None:
    # X570: backend/.env written by the old dev-login, already imported by the backend (PR 2).
    env = f"AUTH_USERNAME=void\nAUTH_PASSWORD_HASH='{TEST_PASSWORD_HASH}'\nDEV_LOGIN=1\n"
    root = _fake_repo(tmp_path, env)
    settings = Settings(_env_file=root / "backend" / ".env")  # type: ignore[call-arg]

    async def start_backend() -> None:
        db = await connect(str(dev_db(root)))
        try:
            await create_auth_service(settings, SqliteAuthRepository(db))
        finally:
            await db.close()

    asyncio.run(start_backend())
    imported = stored(dev_db(root))
    assert imported is not None and imported.created_by_dev_login is True

    assert cli.dev_login(root) == 0

    user = stored(dev_db(root))
    assert user is not None and user.password_hash != TEST_PASSWORD_HASH
    assert PasswordHasher().verify(user.password_hash, card(root)["DEV_LOGIN_PASSWORD"])
    assert (root / "backend" / ".env").read_text() == env


def test_dev_login_refuses_in_production(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _fake_repo(tmp_path, "APP_ENV=production\n")

    assert cli.dev_login(root) == 1
    assert cli.dev_login(root, force=True) == 1

    assert "reset-password" in capsys.readouterr().err
    assert not (root / "frontend" / ".env.local").exists()
    assert not dev_db(root).exists()


def test_dev_login_refuses_with_app_env_production_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fake_repo(tmp_path)
    monkeypatch.setenv("APP_ENV", "production")

    assert cli.dev_login(root) == 1
    assert not dev_db(root).exists()


def test_dev_login_without_frontend_fails_before_touching_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "backend").mkdir()

    assert cli.dev_login(tmp_path) == 1

    assert "frontend" in capsys.readouterr().err
    assert not dev_db(tmp_path).exists()


def test_dev_login_keeps_other_lines_of_the_card_file(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path)
    (root / "frontend" / ".env.local").write_text(
        "VITE_DEV_BACKEND_URL=http://127.0.0.1:8001\nexport DEV_LOGIN_USER = old\n"
    )

    cli.dev_login(root)

    text = (root / "frontend" / ".env.local").read_text()
    assert "VITE_DEV_BACKEND_URL=http://127.0.0.1:8001" in text
    assert text.count("DEV_LOGIN_USER") == 1


def test_dev_login_replaces_symlinks_instead_of_following_them(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path)
    target = tmp_path / "elsewhere.txt"
    target.write_text("untouched")
    (root / "frontend" / ".env.local").symlink_to(target)

    cli.dev_login(root)

    assert target.read_text() == "untouched"
    assert not (root / "frontend" / ".env.local").is_symlink()


# --- Deprecated helpers ------------------------------------------------------------------------


def test_hash_password_still_works_but_warns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers(monkeypatch, "a long enough password", "a long enough password")

    assert cli.main(["hash-password"]) == 0

    out, err = capsys.readouterr()
    line = out.strip()
    assert line.startswith("AUTH_PASSWORD_HASH='$argon2id$")
    assert PasswordHasher().verify(line.split("'")[1], "a long enough password")
    assert "obsoleto" in err and "reset-password" in err


def test_hash_password_rejects_short_passwords(monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, "short", "short")

    assert cli.main(["hash-password"]) == 1


def test_session_secret_is_long_enough_and_warns(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["session-secret"]) == 0

    out, err = capsys.readouterr()
    assert len(out.strip().split("=", 1)[1]) >= 32
    assert "obsoleto" in err


def test_reset_password_clears_the_dev_login_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _fake_repo(tmp_path)
    assert cli.dev_login(root) == 0
    answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    assert cli.reset_password(settings=db_settings(dev_db(root))) == 0

    user = stored(dev_db(root))
    assert user is not None and user.created_by_dev_login is False
    assert cli.dev_login(root) == 1
    after = stored(dev_db(root))
    assert after is not None and PasswordHasher().verify(after.password_hash, NEW_PASSWORD)


# --- QA gate: cases added for criterion 3 and the dev-login decision ---------------------------


async def test_reset_password_with_username_from_main_applies_to_a_running_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "txatbot.db"
    backend_db = await connect(str(path))
    try:
        repository = SqliteAuthRepository(backend_db)
        await repository.create_credentials(TEST_USERNAME, TEST_PASSWORD_HASH)
        service = AuthService(make_settings(), repository, TEST_SESSION_SECRET)
        token = await service.login(TEST_USERNAME, TEST_PASSWORD)
        monkeypatch.setattr(cli, "get_settings", lambda: db_settings(path))
        answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

        argv = ["reset-password", "--username", "rescatado"]
        assert await asyncio.to_thread(cli.main, argv) == 0

        with pytest.raises(UnauthorizedError):
            await service.authenticate(token)
        with pytest.raises(InvalidCredentialsError):
            await service.login(TEST_USERNAME, NEW_PASSWORD)
        new_token = await service.login("rescatado", NEW_PASSWORD)
        assert (await service.authenticate(new_token)).username == "rescatado"
    finally:
        await backend_db.close()


def test_reset_password_from_main_without_a_user_exits_with_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "txatbot.db"
    asyncio.run(_stored(path))
    monkeypatch.setattr(cli, "get_settings", lambda: db_settings(path))
    no_prompt(monkeypatch)

    assert cli.main(["reset-password", "--username", "nuevo"]) == 1

    assert "asistente" in capsys.readouterr().err
    assert stored(path) is None


def test_reset_password_repairs_an_unreadable_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)

    async def corrupt() -> None:
        db = await connect(str(path))
        try:
            await db.execute("UPDATE auth_user SET password_changed_at = 'no-date' WHERE id = 1")
            await db.commit()
        finally:
            await db.close()

    asyncio.run(corrupt())
    answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    assert cli.reset_password(settings=db_settings(path)) == 0

    after = stored(path)
    assert after is not None and PasswordHasher().verify(after.password_hash, NEW_PASSWORD)


@pytest.mark.parametrize(
    ("argv", "force"), [(["dev-login"], False), (["dev-login", "--force"], True)]
)
def test_main_forwards_force_to_dev_login(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], force: bool
) -> None:
    calls: list[bool] = []

    def fake_dev_login(root: Path = cli.REPO_ROOT, force: bool = False) -> int:
        calls.append(force)
        return 0

    monkeypatch.setattr(cli, "dev_login", fake_dev_login)

    assert cli.main(argv) == 0
    assert calls == [force]


def test_dev_login_rotation_tightens_an_existing_card_file_to_0600(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path)
    card_file = root / "frontend" / ".env.local"
    card_file.write_text("VITE_DEV_BACKEND_URL=http://127.0.0.1:8001\n")
    card_file.chmod(0o644)

    assert cli.dev_login(root) == 0

    assert card_file.stat().st_mode & 0o777 == 0o600
    assert "VITE_DEV_BACKEND_URL" in card_file.read_text()


# --- Review fixes ------------------------------------------------------------------------------


def test_dev_login_does_not_overwrite_a_reset_made_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _fake_repo(tmp_path)
    assert cli.dev_login(root) == 0
    rescued = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(NEW_PASSWORD)

    async def reset_meanwhile() -> None:
        db = await connect(str(dev_db(root)))
        try:
            await SqliteAuthRepository(db).update_credentials(rescued)
        finally:
            await db.close()

    class SlowHasher(PasswordHasher):
        # Runs between dev-login reading the user and writing it.
        def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
            asyncio.run(reset_meanwhile())
            return super().hash(password, salt=salt)

    monkeypatch.setattr(cli, "PasswordHasher", SlowHasher)

    assert cli.dev_login(root) == 1

    assert "mientras tanto" in capsys.readouterr().err
    user = stored(dev_db(root))
    assert user is not None and user.password_hash == rescued


def test_dev_login_force_takes_over_an_unreadable_row(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path)
    seed(dev_db(root))

    async def corrupt() -> None:
        db = await connect(str(dev_db(root)))
        try:
            await db.execute("UPDATE auth_user SET password_changed_at = 'no-date' WHERE id = 1")
            await db.commit()
        finally:
            await db.close()

    asyncio.run(corrupt())

    assert cli.dev_login(root) == 1
    assert cli.dev_login(root, force=True) == 0

    user = stored(dev_db(root))
    assert user is not None and user.created_by_dev_login is True
    assert PasswordHasher().verify(user.password_hash, card(root)["DEV_LOGIN_PASSWORD"])


def test_reset_password_success_message_names_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "txatbot.db"
    seed(path)
    answers(monkeypatch, NEW_PASSWORD, NEW_PASSWORD)

    assert cli.reset_password(settings=db_settings(path)) == 0

    assert str(path) in capsys.readouterr().out


def test_reset_password_leaves_an_empty_file_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "txatbot.db"
    path.touch()
    no_prompt(monkeypatch)

    assert cli.reset_password(settings=db_settings(path)) == 1

    assert "No hay usuario" in capsys.readouterr().err
    assert path.stat().st_size == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["txatbot.db"]


def test_reset_password_rejects_a_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "txatbot.db"
    path.mkdir()
    no_prompt(monkeypatch)

    assert cli.reset_password(settings=db_settings(path)) == 1

    assert "No hay usuario" in capsys.readouterr().err
    assert list(path.iterdir()) == []


def test_reset_password_does_not_migrate_a_database_without_auth_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "txatbot.db"

    async def old_database() -> None:
        db = await aiosqlite.connect(str(path))
        try:
            await db.execute("CREATE TABLE legacy (id INTEGER)")
            await db.execute("PRAGMA user_version = 7")
            await db.commit()
        finally:
            await db.close()

    asyncio.run(old_database())
    no_prompt(monkeypatch)

    assert cli.reset_password(settings=db_settings(path)) == 1

    assert "No hay usuario" in capsys.readouterr().err
    assert asyncio.run(schema_version(str(path))) == 7


def test_reset_password_reports_a_file_that_is_not_a_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "txatbot.db"
    path.write_bytes(b"not a sqlite database at all, just some bytes" * 4)
    original = path.read_bytes()
    no_prompt(monkeypatch)

    assert cli.reset_password(settings=db_settings(path)) == 1

    assert "No se puede leer" in capsys.readouterr().err
    assert path.read_bytes() == original


def test_dev_login_does_not_read_the_target_of_a_symlinked_card(tmp_path: Path) -> None:
    root = _fake_repo(tmp_path)
    target = tmp_path / "elsewhere.env"
    target.write_text("SECRET_FROM_ELSEWHERE=leak\n")
    (root / "frontend" / ".env.local").symlink_to(target)

    assert cli.dev_login(root) == 0

    text = (root / "frontend" / ".env.local").read_text()
    assert "SECRET_FROM_ELSEWHERE" not in text
    assert set(card(root)) == {"DEV_LOGIN_USER", "DEV_LOGIN_PASSWORD"}
    assert target.read_text() == "SECRET_FROM_ELSEWHERE=leak\n"
