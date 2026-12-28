"""MemoryRepository and AppSettingsRepository on SQLite (ADR-025)."""

import uuid
from datetime import UTC, datetime
from typing import cast

import aiosqlite

from app.adapters.sqlite.scope import owned, owner_of
from app.domain.memory import IN_PROGRESS_MAX_AGE, Memory, MemoryCategory
from app.domain.user import Scope


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _now() -> str:
    return _iso(datetime.now(UTC))


def _memory(row: aiosqlite.Row) -> Memory:
    return Memory(
        id=row["id"],
        category=cast(MemoryCategory, row["category"]),
        text=row["text"],
        is_active=bool(row["is_active"]),
        archived_at=datetime.fromisoformat(row["archived_at"]) if row["archived_at"] else None,
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


class SqliteMemoryRepository:
    """MemoryRepository on the shared aiosqlite connection."""

    def __init__(self, db: aiosqlite.Connection, scope: Scope) -> None:
        self._db = db
        self._scope = scope

    def for_user(self, user_id: str) -> "SqliteMemoryRepository":
        return SqliteMemoryRepository(self._db, user_id)

    async def _archive_expired(self, now: datetime) -> None:
        # On read, not at startup: the server can run for weeks without restarting.
        mine, owner = owned(self._scope)
        await self._db.execute(
            "UPDATE memories SET archived_at = ? WHERE category = 'in_progress'"  # noqa: S608
            f" AND archived_at IS NULL AND updated_at < ? AND {mine}",
            (_iso(now), _iso(now - IN_PROGRESS_MAX_AGE), *owner),
        )
        await self._db.commit()

    async def list_all(self, now: datetime) -> list[Memory]:
        await self._archive_expired(now)
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT * FROM memories WHERE {mine} ORDER BY created_at, id",  # noqa: S608
            owner,
        ) as cursor:
            return [_memory(row) for row in await cursor.fetchall()]

    async def in_use(self, now: datetime) -> list[Memory]:
        await self._archive_expired(now)
        mine, owner = owned(self._scope)
        async with self._db.execute(
            "SELECT * FROM memories WHERE is_active = 1 AND archived_at IS NULL"  # noqa: S608
            f" AND {mine} ORDER BY created_at, id",
            owner,
        ) as cursor:
            return [_memory(row) for row in await cursor.fetchall()]

    async def get(self, memory_id: str) -> Memory | None:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT * FROM memories WHERE id = ? AND {mine}",  # noqa: S608 - fixed fragment
            (memory_id, *owner),
        ) as cur:
            row = await cur.fetchone()
        return _memory(row) if row else None

    async def create(self, category: MemoryCategory, text: str, is_active: bool) -> Memory:
        now = _now()
        memory_id = uuid.uuid4().hex
        await self._db.execute(
            "INSERT INTO memories (id, category, text, is_active, archived_at, created_at,"
            " updated_at, user_id) VALUES (?, ?, ?, ?, NULL, ?, ?, ?)",
            (memory_id, category, text, int(is_active), now, now, owner_of(self._scope)),
        )
        await self._db.commit()
        created = await self.get(memory_id)
        if created is None:  # pragma: no cover - just inserted
            raise RuntimeError("memory vanished after insert")
        return created

    async def replace(
        self, memory_id: str, category: MemoryCategory, text: str, is_active: bool
    ) -> Memory | None:
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            "UPDATE memories SET category = ?, text = ?, is_active = ?,"  # noqa: S608
            f" archived_at = NULL, updated_at = ? WHERE id = ? AND {mine}",
            (category, text, int(is_active), _now(), memory_id, *owner),
        )
        await self._db.commit()
        return await self.get(memory_id) if cursor.rowcount else None

    async def delete(self, memory_id: str) -> bool:
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            f"DELETE FROM memories WHERE id = ? AND {mine}",  # noqa: S608 - fixed fragment
            (memory_id, *owner),
        )
        await self._db.commit()
        return cursor.rowcount > 0


_MEMORY_TO_REMOTE = "memory_to_remote"
_RAG_PRIVATE_TO_REMOTE = "rag_private_to_remote"


class SqliteAppSettingsRepository:
    """The settings each user changes from the app (not deployment config), as key and value."""

    def __init__(self, db: aiosqlite.Connection, scope: Scope) -> None:
        self._db = db
        self._scope = scope

    def for_user(self, user_id: str) -> "SqliteAppSettingsRepository":
        return SqliteAppSettingsRepository(self._db, user_id)

    async def _is_on(self, key: str) -> bool:
        async with self._db.execute(
            "SELECT value FROM user_settings WHERE user_id = ? AND key = ?",
            (owner_of(self._scope), key),
        ) as cursor:
            row = await cursor.fetchone()
        return row is not None and row["value"] == "true"

    async def _set(self, key: str, enabled: bool) -> None:
        await self._db.execute(
            "INSERT INTO user_settings (user_id, key, value) VALUES (?, ?, ?)"
            " ON CONFLICT (user_id, key) DO UPDATE SET value = excluded.value",
            (owner_of(self._scope), key, "true" if enabled else "false"),
        )
        await self._db.commit()

    async def memory_to_remote(self) -> bool:
        return await self._is_on(_MEMORY_TO_REMOTE)

    async def set_memory_to_remote(self, enabled: bool) -> None:
        await self._set(_MEMORY_TO_REMOTE, enabled)

    async def rag_private_to_remote(self) -> bool:
        return await self._is_on(_RAG_PRIVATE_TO_REMOTE)

    async def set_rag_private_to_remote(self, enabled: bool) -> None:
        await self._set(_RAG_PRIVATE_TO_REMOTE, enabled)
