"""OsintSourceRepository on SQLite; built-ins are seeded from code at startup."""

import uuid
from datetime import UTC, datetime
from typing import cast

import aiosqlite

from app.adapters.sqlite.scope import owned, owner_of
from app.domain.osint import OsintCategory, OsintSource, OsintSourceFields
from app.domain.user import AllUsers, Scope


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _source(row: aiosqlite.Row) -> OsintSource:
    return OsintSource(
        id=row["id"],
        fields=OsintSourceFields(
            name=row["name"],
            url=row["url"],
            category=cast(OsintCategory, row["category"]),
            description=row["description"],
            requires_api_key=bool(row["requires_api_key"]),
            requires_payment=bool(row["requires_payment"]),
        ),
        builtin=bool(row["builtin"]),
        is_active=bool(row["is_active"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _values(fields: OsintSourceFields) -> tuple[object, ...]:
    return (
        fields.name,
        fields.url,
        fields.category,
        fields.description,
        int(fields.requires_api_key),
        int(fields.requires_payment),
    )


class SqliteOsintSourceRepository:
    """OsintSourceRepository on the shared aiosqlite connection.

    Built-ins are protected here too (`AND builtin = 0`), not only in the API layer.
    """

    def __init__(self, db: aiosqlite.Connection, scope: Scope) -> None:
        self._db = db
        self._scope = scope

    def for_user(self, user_id: str) -> "SqliteOsintSourceRepository":
        return SqliteOsintSourceRepository(self._db, user_id)

    def _visible(self) -> tuple[str, tuple[str, ...]]:
        """The built-ins, on or off as this user left them, and the user's own sources."""
        # With ALL_USERS no state matches the empty id: the built-ins are as they come.
        user_id = "" if isinstance(self._scope, AllUsers) else self._scope
        mine, owner = owned(self._scope, "s.user_id")
        query = (
            "SELECT s.id, name, url, category, description, requires_api_key, requires_payment,"  # noqa: S608
            " builtin, position, created_at, updated_at,"
            " CASE builtin WHEN 1 THEN COALESCE(st.is_active, s.is_active) ELSE s.is_active END"
            " AS is_active FROM osint_sources s LEFT JOIN osint_source_states st"
            f" ON st.source_id = s.id AND st.user_id = ? WHERE builtin = 1 OR {mine}"
        )
        return f"SELECT * FROM ({query})", (user_id, *owner)  # noqa: S608

    async def list_all(
        self, category: OsintCategory | None = None, active_only: bool = False
    ) -> list[OsintSource]:
        visible, owner = self._visible()
        where = []
        params: list[object] = [*owner]
        if category is not None:
            where.append("category = ?")
            params.append(category)
        if active_only:
            where.append("is_active = 1")
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        async with self._db.execute(
            f"{visible}{clause} ORDER BY builtin DESC, position, created_at, id",
            params,
        ) as cursor:
            return [_source(row) for row in await cursor.fetchall()]

    async def get(self, source_id: str) -> OsintSource | None:
        visible, owner = self._visible()
        async with self._db.execute(f"{visible} WHERE id = ?", (*owner, source_id)) as cursor:
            row = await cursor.fetchone()
        return _source(row) if row else None

    async def create(self, fields: OsintSourceFields, is_active: bool = True) -> OsintSource:
        now = _now()
        source_id = uuid.uuid4().hex
        await self._db.execute(
            "INSERT INTO osint_sources (id, name, url, category, description, requires_api_key,"
            " requires_payment, builtin, is_active, created_at, updated_at, user_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
            (source_id, *_values(fields), int(is_active), now, now, owner_of(self._scope)),
        )
        await self._db.commit()
        created = await self.get(source_id)
        if created is None:  # pragma: no cover - just inserted
            raise RuntimeError("OSINT source vanished after insert")
        return created

    async def update(
        self, source_id: str, fields: OsintSourceFields, is_active: bool
    ) -> OsintSource | None:
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            "UPDATE osint_sources SET name = ?, url = ?, category = ?, description = ?,"  # noqa: S608
            " requires_api_key = ?, requires_payment = ?, is_active = ?, updated_at = ?"
            f" WHERE id = ? AND builtin = 0 AND {mine}",
            (*_values(fields), int(is_active), _now(), source_id, *owner),
        )
        await self._db.commit()
        return await self.get(source_id) if cursor.rowcount else None

    async def set_active(self, source_id: str, is_active: bool) -> OsintSource | None:
        return await self._change_state(source_id, "?", (int(is_active),))

    async def toggle(self, source_id: str) -> OsintSource | None:
        # Worked out in the statement: two concurrent toggles can't both read the same old value.
        return await self._change_state(source_id, "1 - is_active", ())

    async def _change_state(
        self, source_id: str, value: str, params: tuple[int, ...]
    ) -> OsintSource | None:
        """Only for this user: a built-in keeps its state apart for each one."""
        user_id = owner_of(self._scope)
        cursor = await self._db.execute(
            f"UPDATE osint_sources SET is_active = {value}, updated_at = ?"  # noqa: S608
            " WHERE id = ? AND builtin = 0 AND user_id = ?",
            (*params, _now(), source_id, user_id),
        )
        changed = cursor.rowcount
        if not changed:
            visible, owner = self._visible()
            cursor = await self._db.execute(
                "INSERT INTO osint_source_states (user_id, source_id, is_active)"  # noqa: S608
                f" SELECT ?, id, {value} FROM ({visible}) WHERE id = ? AND builtin = 1"
                " ON CONFLICT (user_id, source_id) DO UPDATE SET is_active = excluded.is_active",
                (user_id, *params, *owner, source_id),
            )
            changed = cursor.rowcount
        await self._db.commit()
        return await self.get(source_id) if changed else None

    async def count_custom(self) -> int:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT COUNT(*) FROM osint_sources WHERE builtin = 0 AND {mine}",  # noqa: S608
            owner,
        ) as cursor:
            row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def delete(self, source_id: str) -> bool:
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            f"DELETE FROM osint_sources WHERE id = ? AND builtin = 0 AND {mine}",  # noqa: S608
            (source_id, *owner),
        )
        await self._db.commit()
        return cursor.rowcount > 0

    async def seed_builtins(self, builtins: dict[str, OsintSourceFields]) -> None:
        # Upsert the content from code. What each user switched off is in osint_source_states.
        now = _now()
        for position, (source_id, fields) in enumerate(builtins.items()):
            await self._db.execute(
                "INSERT INTO osint_sources (id, name, url, category, description,"
                " requires_api_key, requires_payment, builtin, is_active, position,"
                " created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET name = excluded.name, url = excluded.url,"
                " category = excluded.category, description = excluded.description,"
                " requires_api_key = excluded.requires_api_key,"
                " requires_payment = excluded.requires_payment, builtin = 1,"
                " position = excluded.position, updated_at = excluded.updated_at",
                (source_id, *_values(fields), position, now, now),
            )
        # Built-ins removed from the code become editable custom sources, of the owner of the
        # installation (or of nobody until there is one).
        placeholders = ", ".join("?" for _ in builtins) or "''"
        await self._db.execute(
            f"UPDATE osint_sources SET builtin = 0, updated_at = ?,"  # noqa: S608 - placeholders only
            f" user_id = (SELECT id FROM users WHERE is_owner = 1)"
            f" WHERE builtin = 1 AND id NOT IN ({placeholders})",
            (now, *builtins),
        )
        await self._db.commit()
