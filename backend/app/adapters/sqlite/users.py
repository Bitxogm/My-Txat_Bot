"""UserRepository and SessionRepository on SQLite (ADR-032).

What must happen together is one statement, or a trigger of it: the connection is shared by every
request, so a transaction of several steps could be committed halfway by another one.
"""

import uuid
from datetime import UTC, datetime, timedelta

import aiosqlite

from app.domain.user import Session, SessionInfo, User, username_key

# The last use is only shown to the user: not worth a write on every request.
_TOUCH_EVERY = timedelta(minutes=5)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _user(row: aiosqlite.Row) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        password_hash=row["password_hash"],
        recovery_hash=row["recovery_hash"],
        is_owner=bool(row["is_owner"]),
    )


class SqliteUserRepository:
    """The accounts."""

    def __init__(self, db: aiosqlite.Connection) -> None:
        self._db = db

    async def any(self) -> bool:
        async with self._db.execute("SELECT EXISTS (SELECT 1 FROM users)") as cursor:
            row = await cursor.fetchone()
        return bool(row and row[0])

    async def create(self, username: str, password_hash: str, recovery_hash: str) -> User | None:
        user_id = uuid.uuid4().hex
        now = _iso(datetime.now(UTC))
        # is_owner is worked out in the insert: two simultaneous sign-ups can't both be the first.
        cursor = await self._db.execute(
            "INSERT INTO users (id, username, username_key, password_hash, recovery_hash,"
            " is_owner, created_at, password_changed_at)"
            " SELECT ?, ?, ?, ?, ?, NOT EXISTS (SELECT 1 FROM users), ?, ?"
            " WHERE NOT EXISTS (SELECT 1 FROM users WHERE username_key = ?)",
            (
                user_id,
                username,
                username_key(username),
                password_hash,
                recovery_hash,
                now,
                now,
                username_key(username),
            ),
        )
        await self._db.commit()
        return await self.get(user_id) if cursor.rowcount == 1 else None

    async def by_username(self, username: str) -> User | None:
        async with self._db.execute(
            "SELECT * FROM users WHERE username_key = ?", (username_key(username),)
        ) as cursor:
            row = await cursor.fetchone()
        return _user(row) if row else None

    async def get(self, user_id: str) -> User | None:
        async with self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
        return _user(row) if row else None

    async def set_password(self, user_id: str, password_hash: str, *, expected_hash: str) -> bool:
        cursor = await self._db.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ?"
            " WHERE id = ? AND password_hash = ?",
            (password_hash, _iso(datetime.now(UTC)), user_id, expected_hash),
        )
        await self._db.commit()
        return cursor.rowcount == 1

    async def recover(
        self, user_id: str, password_hash: str, recovery_hash: str, *, expected_recovery: str
    ) -> bool:
        cursor = await self._db.execute(
            "UPDATE users SET password_hash = ?, recovery_hash = ?, password_changed_at = ?"
            " WHERE id = ? AND recovery_hash = ?",
            (password_hash, recovery_hash, _iso(datetime.now(UTC)), user_id, expected_recovery),
        )
        await self._db.commit()
        return cursor.rowcount == 1

    async def set_recovery(
        self, user_id: str, recovery_hash: str, *, expected_password: str
    ) -> bool:
        cursor = await self._db.execute(
            "UPDATE users SET recovery_hash = ? WHERE id = ? AND password_hash = ?",
            (recovery_hash, user_id, expected_password),
        )
        await self._db.commit()
        return cursor.rowcount == 1


# Open sessions of a user: a new one closes the least recently used.
MAX_SESSIONS = 20


class SqliteSessionRepository:
    """The open sessions."""

    def __init__(self, db: aiosqlite.Connection) -> None:
        self._db = db

    async def create(
        self,
        user: User,
        token_hash: str,
        device: str,
        now: datetime,
        expires_at: datetime,
        *,
        remember: bool,
    ) -> bool:
        cursor = await self._db.execute(
            "INSERT INTO sessions (id, token_hash, user_id, device, remember, created_at,"
            " last_used_at, expires_at) SELECT ?, ?, id, ?, ?, ?, ?, ? FROM users"
            " WHERE id = ? AND password_hash = ?",
            (
                uuid.uuid4().hex,
                token_hash,
                device,
                int(remember),
                _iso(now),
                _iso(now),
                _iso(expires_at),
                user.id,
                user.password_hash,
            ),
        )
        await self._db.execute(
            "DELETE FROM sessions WHERE user_id = ? AND id NOT IN (SELECT id FROM sessions"
            " WHERE user_id = ? ORDER BY last_used_at DESC, rowid DESC LIMIT ?)",
            (user.id, user.id, MAX_SESSIONS),
        )
        await self._db.commit()
        return cursor.rowcount == 1

    async def find(self, token_hash: str, now: datetime) -> Session | None:
        async with self._db.execute(
            "SELECT s.id, s.user_id, s.remember, s.last_used_at, u.username, u.is_owner"
            " FROM sessions s"
            " JOIN users u ON u.id = s.user_id WHERE s.token_hash = ? AND s.expires_at > ?",
            (token_hash, _iso(now)),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        if row["last_used_at"] < _iso(now - _TOUCH_EVERY):
            await self._db.execute(
                "UPDATE sessions SET last_used_at = ? WHERE id = ?", (_iso(now), row["id"])
            )
            await self._db.commit()
        return Session(
            id=row["id"],
            user_id=row["user_id"],
            username=row["username"],
            is_owner=bool(row["is_owner"]),
            remember=bool(row["remember"]),
        )

    async def list_for(self, user_id: str, now: datetime) -> list[SessionInfo]:
        async with self._db.execute(
            "SELECT * FROM sessions WHERE user_id = ? AND expires_at > ?"
            " ORDER BY last_used_at DESC, id",
            (user_id, _iso(now)),
        ) as cursor:
            return [
                SessionInfo(
                    id=row["id"],
                    device=row["device"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    last_used_at=datetime.fromisoformat(row["last_used_at"]),
                )
                for row in await cursor.fetchall()
            ]

    async def close(self, user_id: str, session_id: str) -> bool:
        cursor = await self._db.execute(
            "DELETE FROM sessions WHERE id = ? AND user_id = ?", (session_id, user_id)
        )
        await self._db.commit()
        return cursor.rowcount == 1

    async def close_others(self, user_id: str, keep: str) -> int:
        cursor = await self._db.execute(
            "DELETE FROM sessions WHERE user_id = ? AND id != ?", (user_id, keep)
        )
        await self._db.commit()
        return cursor.rowcount

    async def delete_expired(self, now: datetime) -> None:
        await self._db.execute("DELETE FROM sessions WHERE expires_at <= ?", (_iso(now),))
        await self._db.commit()
