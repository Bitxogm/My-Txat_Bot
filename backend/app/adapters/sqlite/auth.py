"""AuthRepository on SQLite: the auth_user table (one row) and app_settings (ADR-026)."""

from datetime import UTC, datetime

import aiosqlite

from app.domain.auth import CorruptCredentialsError, StoredCredentials, is_valid_password_hash

# Never read by any endpoint: app_settings is only exposed key by key (memory_to_remote).
_SESSION_SECRET_KEY = "session_secret"  # noqa: S105 - the row key, not the secret


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _require_valid_hash(password_hash: str) -> None:
    # Whoever writes (import, setup, password change, CLI), a stored hash is always verifiable.
    if not is_valid_password_hash(password_hash):
        raise ValueError("password_hash is not a valid argon2id hash")


class SqliteAuthRepository:
    """The login user and the generated session secret."""

    def __init__(self, db: aiosqlite.Connection) -> None:
        self._db = db

    async def get_credentials(self) -> StoredCredentials | None:
        async with self._db.execute(
            "SELECT username, password_hash, created_by_dev_login, password_changed_at"
            " FROM auth_user WHERE id = 1"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        try:
            changed_at = datetime.fromisoformat(row["password_changed_at"])
        except (TypeError, ValueError) as exc:
            raise CorruptCredentialsError from exc
        return StoredCredentials(
            username=row["username"],
            password_hash=row["password_hash"],
            created_by_dev_login=bool(row["created_by_dev_login"]),
            password_changed_at=changed_at,
        )

    async def create_credentials(
        self, username: str, password_hash: str, *, created_by_dev_login: bool = False
    ) -> bool:
        _require_valid_hash(password_hash)
        cursor = await self._db.execute(
            "INSERT INTO auth_user"
            " (id, username, password_hash, created_by_dev_login, password_changed_at)"
            " VALUES (1, ?, ?, ?, ?) ON CONFLICT (id) DO NOTHING",
            (username, password_hash, int(created_by_dev_login), _now()),
        )
        await self._db.commit()
        return cursor.rowcount == 1

    async def update_credentials(
        self,
        password_hash: str,
        username: str | None = None,
        *,
        expected_hash: str | None = None,
        created_by_dev_login: bool | None = None,
    ) -> bool:
        _require_valid_hash(password_hash)
        sql = (
            "UPDATE auth_user SET password_hash = ?, username = COALESCE(?, username),"
            " created_by_dev_login = COALESCE(?, created_by_dev_login),"
            " password_changed_at = ? WHERE id = 1"
        )
        dev_login = None if created_by_dev_login is None else int(created_by_dev_login)
        params: tuple[str | int | None, ...] = (password_hash, username, dev_login, _now())
        if expected_hash is not None:
            # Compare-and-swap: a single statement, so nothing can change the row in between.
            sql += " AND password_hash = ?"
            params += (expected_hash,)
        cursor = await self._db.execute(sql, params)
        await self._db.commit()
        return cursor.rowcount == 1

    async def get_or_create_session_secret(self, candidate: str) -> str:
        await self._db.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
            (_SESSION_SECRET_KEY, candidate),
        )
        await self._db.commit()
        async with self._db.execute(
            "SELECT value FROM app_settings WHERE key = ?", (_SESSION_SECRET_KEY,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:  # pragma: no cover - the INSERT above guarantees the row
            raise RuntimeError("session secret missing after insert")
        secret: str = row["value"]
        return secret
