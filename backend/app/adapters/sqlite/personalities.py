"""PersonalityRepository on SQLite; built-ins are seeded from code at startup."""

import uuid
from datetime import UTC, datetime

import aiosqlite

from app.adapters.sqlite.scope import owned, owner_of
from app.domain.personality import GenerationParams, Personality, PersonalityFields
from app.domain.user import Scope


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _personality(row: aiosqlite.Row) -> Personality:
    return Personality(
        id=row["id"],
        fields=PersonalityFields(
            name=row["name"],
            icon=row["icon"],
            description=row["description"],
            system_prompt=row["system_prompt"],
            params=GenerationParams(
                temperature=row["temperature"], top_p=row["top_p"], num_ctx=row["num_ctx"]
            ),
            default_model=row["default_model"],
        ),
        builtin=bool(row["builtin"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _values(fields: PersonalityFields) -> tuple[object, ...]:
    return (
        fields.name,
        fields.icon,
        fields.description,
        fields.system_prompt,
        fields.params.temperature,
        fields.params.top_p,
        fields.params.num_ctx,
        fields.default_model,
    )


class SqlitePersonalityRepository:
    """PersonalityRepository on the shared aiosqlite connection.

    Built-ins are protected here too (`AND builtin = 0`), not only in the API layer.
    """

    def __init__(self, db: aiosqlite.Connection, scope: Scope) -> None:
        self._db = db
        self._scope = scope

    def for_user(self, user_id: str) -> "SqlitePersonalityRepository":
        return SqlitePersonalityRepository(self._db, user_id)

    async def list_all(self) -> list[Personality]:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT * FROM personalities WHERE builtin = 1 OR {mine}"  # noqa: S608
            " ORDER BY builtin DESC, position, created_at, id",
            owner,
        ) as cursor:
            return [_personality(row) for row in await cursor.fetchall()]

    async def get(self, personality_id: str) -> Personality | None:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT * FROM personalities WHERE id = ? AND (builtin = 1 OR {mine})",  # noqa: S608
            (personality_id, *owner),
        ) as cursor:
            row = await cursor.fetchone()
        return _personality(row) if row else None

    async def create(self, fields: PersonalityFields) -> Personality:
        now = _now()
        personality_id = uuid.uuid4().hex
        await self._db.execute(
            "INSERT INTO personalities (id, name, icon, description, system_prompt,"
            " temperature, top_p, num_ctx, default_model, builtin, created_at, updated_at,"
            " user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (personality_id, *_values(fields), now, now, owner_of(self._scope)),
        )
        await self._db.commit()
        created = await self.get(personality_id)
        if created is None:  # pragma: no cover - just inserted
            raise RuntimeError("personality vanished after insert")
        return created

    async def update(self, personality_id: str, fields: PersonalityFields) -> Personality | None:
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            "UPDATE personalities SET name = ?, icon = ?, description = ?,"  # noqa: S608
            " system_prompt = ?, temperature = ?, top_p = ?, num_ctx = ?, default_model = ?,"
            f" updated_at = ? WHERE id = ? AND builtin = 0 AND {mine}",
            (*_values(fields), _now(), personality_id, *owner),
        )
        await self._db.commit()
        return await self.get(personality_id) if cursor.rowcount else None

    async def delete(self, personality_id: str) -> bool:
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            f"DELETE FROM personalities WHERE id = ? AND builtin = 0 AND {mine}",  # noqa: S608
            (personality_id, *owner),
        )
        await self._db.commit()
        return cursor.rowcount > 0

    async def seed_builtins(self, builtins: dict[str, PersonalityFields]) -> None:
        # Upsert: content from code wins (fixes reach the DB), created_at is kept. Conversations
        # keep their own snapshot (ADR-013), so refreshing a built-in never changes past ones.
        now = _now()
        for position, (personality_id, fields) in enumerate(builtins.items()):
            await self._db.execute(
                "INSERT INTO personalities (id, name, icon, description, system_prompt,"
                " temperature, top_p, num_ctx, default_model, builtin, position,"
                " created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET name = excluded.name, icon = excluded.icon,"
                " description = excluded.description, system_prompt = excluded.system_prompt,"
                " temperature = excluded.temperature, top_p = excluded.top_p,"
                " num_ctx = excluded.num_ctx, default_model = excluded.default_model,"
                " builtin = 1, position = excluded.position, updated_at = excluded.updated_at",
                (personality_id, *_values(fields), position, now, now),
            )
        # A built-in removed from the code becomes a normal, editable personality instead of a
        # read-only leftover (deleting it would also drop it from the user's list). It goes to the
        # owner of the installation, or to nobody until there is one.
        placeholders = ", ".join("?" for _ in builtins) or "''"
        await self._db.execute(
            f"UPDATE personalities SET builtin = 0, updated_at = ?,"  # noqa: S608 - placeholders only
            f" user_id = (SELECT id FROM users WHERE is_owner = 1)"
            f" WHERE builtin = 1 AND id NOT IN ({placeholders})",
            (now, *builtins),
        )
        await self._db.commit()
