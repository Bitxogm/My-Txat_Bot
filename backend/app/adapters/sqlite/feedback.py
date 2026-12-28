"""FeedbackRepository on SQLite: ratings with their turn copy, filters and export."""

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, cast

import aiosqlite

from app.adapters.sqlite.conversations import (
    memories_from_json,
    memories_to_json,
    rag_chunks_from_json,
    rag_chunks_to_json,
)
from app.adapters.sqlite.scope import in_own_conversation, owned
from app.domain.feedback import (
    CorrectionText,
    Feedback,
    FeedbackFilter,
    FeedbackReason,
    Rating,
    RecentCorrections,
    TurnCopy,
)
from app.domain.rag import ReplyUse
from app.domain.user import Scope


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _feedback(row: aiosqlite.Row) -> Feedback:
    return Feedback(
        id=row["id"],
        message_id=row["message_id"],
        conversation_id=row["conversation_id"],
        rating=cast(Rating, row["rating"]),
        reasons=tuple(cast(list[FeedbackReason], json.loads(row["reasons"]))),
        correction=row["correction"],
        turn=TurnCopy(
            question=row["question"],
            question_files=tuple(json.loads(row["question_files"])),
            answer=row["answer"],
            model=row["model"],
            model_approximate=bool(row["model_approximate"]),
            provider=row["provider"],
            personality_id=row["personality_id"],
            personality_name=row["personality_name"],
            base_prompt_version=row["base_prompt_version"],
            memories=memories_from_json(row["memories"]),
            rag_chunks=rag_chunks_from_json(row["rag_chunks"]),
        ),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _utc_start(day: date) -> str:
    """Midnight UTC of a date, in the stored ISO format."""
    return datetime.combine(day, time(), tzinfo=UTC).isoformat(timespec="microseconds")


def _where(filters: FeedbackFilter, scope: Scope) -> tuple[str, list[Any]]:
    mine, owner = in_own_conversation(scope)
    clauses: list[str] = [mine]
    params: list[Any] = [*owner]
    if filters.rating is not None:
        clauses.append("rating = ?")
        params.append(filters.rating)
    if filters.model is not None:
        clauses.append("model = ?")
        params.append(filters.model)
    if filters.personality is not None:
        clauses.append("personality_name = ?")
        params.append(filters.personality)
    if filters.reason is not None:
        clauses.append("EXISTS (SELECT 1 FROM json_each(reasons) WHERE value = ?)")
        params.append(filters.reason)
    if filters.date_from is not None:
        clauses.append("created_at >= ?")
        params.append(_utc_start(filters.date_from))
    if filters.date_to is not None:  # inclusive: the whole last day
        clauses.append("created_at < ?")
        params.append(_utc_start(filters.date_to + timedelta(days=1)))
    if filters.conversation_id is not None:
        clauses.append("conversation_id = ?")
        params.append(filters.conversation_id)
    return " WHERE " + " AND ".join(clauses), params


class SqliteFeedbackRepository:
    """FeedbackRepository on the shared aiosqlite connection."""

    def __init__(self, db: aiosqlite.Connection, scope: Scope) -> None:
        self._db = db
        self._scope = scope

    def for_user(self, user_id: str) -> "SqliteFeedbackRepository":
        return SqliteFeedbackRepository(self._db, user_id)

    async def upsert(
        self,
        message_id: int,
        conversation_id: str,
        rating: Rating,
        reasons: tuple[FeedbackReason, ...],
        correction: str | None,
        turn: TurnCopy,
    ) -> Feedback:
        now = _now()
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            "INSERT INTO message_feedback (id, message_id, conversation_id, rating, reasons,"  # noqa: S608
            " correction, question, question_files, answer, model, model_approximate, provider,"
            " personality_id, personality_name, base_prompt_version, created_at, updated_at,"
            " memories, rag_chunks)"
            " SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
            f" WHERE EXISTS (SELECT 1 FROM conversations WHERE id = ? AND {mine})"
            " ON CONFLICT (message_id) DO UPDATE SET rating = excluded.rating,"
            " reasons = excluded.reasons, correction = excluded.correction,"
            " question = excluded.question, question_files = excluded.question_files,"
            " answer = excluded.answer, model = excluded.model,"
            " model_approximate = excluded.model_approximate, provider = excluded.provider,"
            " personality_id = excluded.personality_id,"
            " personality_name = excluded.personality_name,"
            " base_prompt_version = excluded.base_prompt_version,"
            " memories = excluded.memories, rag_chunks = excluded.rag_chunks,"
            " updated_at = excluded.updated_at",
            (
                uuid.uuid4().hex,
                message_id,
                conversation_id,
                rating,
                json.dumps(list(reasons)),
                correction,
                turn.question,
                json.dumps(list(turn.question_files), ensure_ascii=False),
                turn.answer,
                turn.model,
                int(turn.model_approximate),
                turn.provider,
                turn.personality_id,
                turn.personality_name,
                turn.base_prompt_version,
                now,
                now,
                memories_to_json(turn.memories),
                rag_chunks_to_json(turn.rag_chunks),
                conversation_id,
                *owner,
            ),
        )
        if cursor.rowcount != 1:  # deleted meanwhile, or somebody else's
            await self._db.commit()  # nothing was written: only ends the transaction
            raise aiosqlite.IntegrityError("the conversation doesn't exist")
        await self._db.commit()
        saved = await self.get_by_message(message_id)
        if saved is None:  # pragma: no cover - just written
            raise RuntimeError("feedback vanished after insert")
        return saved

    async def get_by_message(self, message_id: int) -> Feedback | None:
        mine, owner = in_own_conversation(self._scope)
        async with self._db.execute(
            f"SELECT * FROM message_feedback WHERE message_id = ? AND {mine}",  # noqa: S608
            (message_id, *owner),
        ) as cursor:
            row = await cursor.fetchone()
        return _feedback(row) if row else None

    async def replies_until(self, message_id: int) -> list[ReplyUse]:
        mine, owner = in_own_conversation(self._scope)
        async with self._db.execute(
            "SELECT model, rag_chunks FROM messages WHERE role = 'assistant' AND id <= ?"  # noqa: S608
            " AND conversation_id = (SELECT conversation_id FROM messages WHERE id = ?)"
            f" AND {mine} ORDER BY id",
            (message_id, message_id, *owner),
        ) as cursor:
            return [
                ReplyUse(row["model"], rag_chunks_from_json(row["rag_chunks"]))
                for row in await cursor.fetchall()
            ]

    async def for_conversation(self, conversation_id: str) -> dict[int, Feedback]:
        mine, owner = in_own_conversation(self._scope)
        async with self._db.execute(
            f"SELECT * FROM message_feedback WHERE conversation_id = ? AND {mine}",  # noqa: S608
            (conversation_id, *owner),
        ) as cursor:
            return {row["message_id"]: _feedback(row) for row in await cursor.fetchall()}

    async def delete_by_message(self, message_id: int) -> bool:
        mine, owner = in_own_conversation(self._scope)
        cursor = await self._db.execute(
            f"DELETE FROM message_feedback WHERE message_id = ? AND {mine}",  # noqa: S608
            (message_id, *owner),
        )
        await self._db.commit()
        return cursor.rowcount > 0

    async def search(
        self, filters: FeedbackFilter, limit: int, offset: int
    ) -> tuple[list[Feedback], int]:
        where, params = _where(filters, self._scope)
        async with self._db.execute(
            f"SELECT COUNT(*) FROM message_feedback{where}",  # noqa: S608 - fixed fragments, values bound
            params,
        ) as cursor:
            row = await cursor.fetchone()
        total = int(row[0]) if row else 0
        async with self._db.execute(
            f"SELECT * FROM message_feedback{where}"  # noqa: S608 - fixed fragments, values bound
            " ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ) as cursor:
            return [_feedback(r) for r in await cursor.fetchall()], total

    async def export(self, filters: FeedbackFilter) -> list[Feedback]:
        where, params = _where(filters, self._scope)
        async with self._db.execute(
            f"SELECT * FROM message_feedback{where}"  # noqa: S608 - fixed fragments, values bound
            " ORDER BY created_at, id",
            params,
        ) as cursor:
            return [_feedback(r) for r in await cursor.fetchall()]

    async def recent_corrections(self, limit: int, question_chars: int) -> RecentCorrections:
        mine, owner = in_own_conversation(self._scope)
        # One row more than asked tells whether there are more, without a COUNT per message.
        async with self._db.execute(
            "SELECT message_id, updated_at, substr(question, 1, ?) AS question, correction"  # noqa: S608
            " FROM message_feedback"  # a 👎 with a correction, as the RAG indexes it
            " WHERE rating = -1 AND correction IS NOT NULL AND correction != ''"
            f" AND {mine} ORDER BY updated_at DESC, message_id DESC LIMIT ?",
            (question_chars, *owner, limit + 1),
        ) as cursor:
            rows = await cursor.fetchall()
        items = tuple(
            CorrectionText(
                message_id=r["message_id"],
                updated_at=datetime.fromisoformat(r["updated_at"]),
                question=r["question"],
                correction=r["correction"],
            )
            for r in rows[:limit]
        )
        return RecentCorrections(items, len(rows) > limit)

    async def correction_ids(self) -> list[int]:
        mine, owner = in_own_conversation(self._scope)
        async with self._db.execute(
            "SELECT message_id FROM message_feedback WHERE rating = -1"  # noqa: S608
            f" AND correction IS NOT NULL AND correction != '' AND {mine} ORDER BY message_id",
            owner,
        ) as cursor:
            return [row["message_id"] for row in await cursor.fetchall()]
