"""LabRepository on SQLite (docs/specs/lab-sessions.md)."""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast

import aiosqlite

from app.adapters.sqlite.scope import owned, owner_of
from app.domain.lab.session import MAX_LABS, Lab, LabFields
from app.domain.lab.targets import HostKind, InvalidTargetError, Target, parse_target
from app.domain.user import Scope

_CHATS = "(SELECT COUNT(*) FROM conversations c WHERE c.lab_id = labs.id)"
# One query: read apart, the targets of a save in between could go with the old name.
_HOSTS = (
    "(SELECT json_group_array(json_object('role', role, 'kind', kind, 'value', value))"
    " FROM (SELECT * FROM lab_hosts WHERE lab_id = labs.id ORDER BY id))"
)
_COLUMNS = f"labs.*, {_CHATS} AS conversations, {_HOSTS} AS hosts"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _hosts_to_json(fields: LabFields) -> str:
    targets = [{"role": "target", "kind": t.kind, "value": t.value} for t in fields.targets]
    return json.dumps([*targets, *({"role": "own", "kind": "ip", "value": v} for v in fields.own)])


def _target(kind: str, value: str) -> Target:
    try:
        return parse_target(value)
    except InvalidTargetError:  # stored with older rules: kept, and it asks to be confirmed
        return Target(cast(HostKind, kind), value, needs_confirmation=True)


def _lab(row: aiosqlite.Row) -> Lab:
    hosts = json.loads(row["hosts"])
    return Lab(
        id=row["id"],
        fields=LabFields(
            name=row["name"],
            notes=row["notes"],
            targets=tuple(_target(h["kind"], h["value"]) for h in hosts if h["role"] == "target"),
            own=tuple(h["value"] for h in hosts if h["role"] == "own"),
        ),
        conversations=row["conversations"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


class SqliteLabRepository:
    """LabRepository on the shared aiosqlite connection.

    The connection is shared, so a transaction of several statements could be committed halfway
    by another request. Each write is a single one, through the ``lab_saves`` view, whose triggers
    also write the hosts.
    """

    def __init__(self, db: aiosqlite.Connection, scope: Scope) -> None:
        self._db = db
        self._scope = scope

    def for_user(self, user_id: str) -> "SqliteLabRepository":
        return SqliteLabRepository(self._db, user_id)

    async def list_all(self) -> list[Lab]:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT {_COLUMNS} FROM labs WHERE {mine} ORDER BY updated_at DESC, id",  # noqa: S608
            owner,
        ) as cursor:
            return [_lab(row) for row in await cursor.fetchall()]

    async def get(self, lab_id: str) -> Lab | None:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT {_COLUMNS} FROM labs WHERE id = ? AND {mine}",  # noqa: S608 - fixed fragments
            (lab_id, *owner),
        ) as cursor:
            row = await cursor.fetchone()
        return _lab(row) if row else None

    async def create(self, fields: LabFields) -> Lab | None:
        now = _now()
        lab_id = uuid.uuid4().hex
        owner = owner_of(self._scope)
        values = (lab_id, owner, fields.name, fields.notes, now, now, _hosts_to_json(fields))
        await self._db.execute(
            "INSERT INTO lab_saves (id, user_id, name, notes, created_at, updated_at, hosts)"
            " SELECT ?, ?, ?, ?, ?, ?, ?"
            " WHERE (SELECT COUNT(*) FROM labs WHERE user_id = ?) < ?",
            (*values, owner, MAX_LABS),
        )
        await self._db.commit()
        return await self.get(lab_id)

    async def replace(self, lab_id: str, fields: LabFields) -> Lab | None:
        mine, owner = owned(self._scope)
        await self._db.execute(
            "UPDATE lab_saves SET name = ?, notes = ?, updated_at = ?, hosts = ?"  # noqa: S608
            f" WHERE id = ? AND {mine}",
            (fields.name, fields.notes, _now(), _hosts_to_json(fields), lab_id, *owner),
        )
        await self._db.commit()
        return await self.get(lab_id)

    async def conversation_ids(self, lab_id: str) -> list[str]:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT id FROM conversations WHERE lab_id = ? AND {mine}",  # noqa: S608
            (lab_id, *owner),
        ) as cursor:
            return [row[0] for row in await cursor.fetchall()]

    async def delete(
        self, lab_id: str, conversations: Sequence[str], storage_keys: Sequence[str]
    ) -> bool:
        mine, owner = owned(self._scope)
        seen = (json.dumps(list(conversations)), json.dumps(list(storage_keys)))
        cursor = await self._db.execute(
            f"DELETE FROM labs WHERE id = ? AND {mine} AND {_CHATS} = ?"  # noqa: S608
            " AND NOT EXISTS (SELECT 1 FROM conversations c WHERE c.lab_id = labs.id"
            " AND c.id NOT IN (SELECT value FROM json_each(?)))"
            " AND NOT EXISTS (SELECT 1 FROM attachments a"
            " JOIN conversations c ON c.id = a.conversation_id WHERE c.lab_id = labs.id"
            " AND a.storage_key NOT IN (SELECT value FROM json_each(?)))",
            (lab_id, *owner, len(conversations), *seen),
        )
        await self._db.commit()
        return cursor.rowcount > 0
