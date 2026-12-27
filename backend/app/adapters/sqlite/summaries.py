"""SummaryRepository on SQLite."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast, get_args

import aiosqlite

from app.domain.history_summary import NewSummary, StoredSummary
from app.domain.literals import LiteralFact, LiteralKind, Literals, Origin
from app.domain.rag import Visibility


def literals_to_json(literals: Literals) -> str:
    """Stored form of the exact data of a summary."""
    return json.dumps(
        {
            "facts": [
                {"kind": f.kind, "value": f.value, "origin": f.origin, "latest": f.latest}
                for f in literals.facts
            ],
            "omitted": literals.omitted,
        },
        ensure_ascii=False,
    )


def literals_from_json(value: str) -> Literals:
    """Inverse of literals_to_json. ValueError if it isn't what that function writes."""
    try:
        data: dict[str, Any] = json.loads(value)
        facts = tuple(
            LiteralFact(f["kind"], str(f["value"]), f["origin"], f["latest"] is True)
            for f in data["facts"]
        )
        omitted = int(data["omitted"])
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid summary data") from exc
    if any(f.kind not in get_args(LiteralKind) or f.origin not in get_args(Origin) for f in facts):
        raise ValueError("invalid summary data")
    return Literals(facts, omitted)


def _summary(row: aiosqlite.Row) -> StoredSummary:
    return StoredSummary(
        id=row["id"],
        created_at=datetime.fromisoformat(row["created_at"]),
        content=NewSummary(
            conversation_id=row["conversation_id"],
            first_message_id=row["first_message_id"],
            last_message_id=row["last_message_id"],
            literals=literals_from_json(row["facts"]),
            prose=row["summary"],
            visibility=cast(Visibility, row["visibility"]),
            source_hash=row["source_hash"],
            model=row["model"],
            prompt_version=row["prompt_version"],
        ),
    )


class SqliteSummaryRepository:
    """SummaryRepository on the shared aiosqlite connection.

    It never rolls back: the connection is shared, and that would undo what another request has
    written and not committed yet. Every step is safe on its own instead.
    """

    def __init__(self, db: aiosqlite.Connection) -> None:
        self._db = db

    async def list_for(self, conversation_id: str) -> list[StoredSummary]:
        async with self._db.execute(
            "SELECT * FROM conversation_summaries WHERE conversation_id = ?"
            " ORDER BY first_message_id",
            (conversation_id,),
        ) as cursor:
            return [_summary(row) for row in await cursor.fetchall()]

    async def add(self, summary: NewSummary, replaces: Sequence[int] = ()) -> int | None:
        s = summary
        # Before writing anything, so a value that can't be stored leaves nothing half done.
        values = (
            s.conversation_id,
            s.first_message_id,
            s.last_message_id,
            s.prose,
            literals_to_json(s.literals),
            s.visibility,
            s.source_hash,
            s.model,
            s.prompt_version,
            datetime.now(UTC).isoformat(timespec="microseconds"),
            s.conversation_id,
            s.conversation_id,
            s.last_message_id,
            s.first_message_id,
        )
        # If the insert doesn't happen the replaced ones are lost: they are derived data, and
        # they are written again from the messages.
        for summary_id in replaces:
            await self._db.execute(
                "DELETE FROM conversation_summaries WHERE id = ? AND conversation_id = ?",
                (summary_id, s.conversation_id),
            )
        # One statement, so a conversation deleted meanwhile is no row and not an error.
        cursor = await self._db.execute(
            "INSERT INTO conversation_summaries (conversation_id, first_message_id,"
            " last_message_id, summary, facts, visibility, source_hash, model, prompt_version,"
            " created_at)"
            " SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
            " WHERE EXISTS (SELECT 1 FROM conversations WHERE id = ?)"
            " AND NOT EXISTS (SELECT 1 FROM conversation_summaries WHERE conversation_id = ?"
            " AND first_message_id <= ? AND last_message_id >= ?)",
            values,
        )
        await self._db.commit()
        return cursor.lastrowid if cursor.rowcount == 1 else None

    async def delete_from(self, conversation_id: str, message_id: int = 0) -> int:
        cursor = await self._db.execute(
            "DELETE FROM conversation_summaries WHERE conversation_id = ? AND last_message_id >= ?",
            (conversation_id, message_id),
        )
        await self._db.commit()
        return cursor.rowcount
