"""ConversationRepository on SQLite, with the generation and memories of each reply as columns."""

import json
import uuid
from datetime import UTC, datetime
from typing import cast

import aiosqlite

from app.adapters.sqlite.scope import in_own_conversation, owned, owner_of
from app.core.errors import LabNotFoundError
from app.domain.chat import Role
from app.domain.conversation import (
    Conversation,
    Generation,
    HistoryUse,
    LabRef,
    MessageStatus,
    PersonalitySnapshot,
    StoredMessage,
)
from app.domain.memory import MemoryCategory, MemorySnapshot
from app.domain.personality import GenerationParams
from app.domain.rag import RagChunk
from app.domain.user import Scope

_WITH_LAB = "c.*, (SELECT name FROM labs WHERE id = c.lab_id) AS lab_name"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _conversation(row: aiosqlite.Row) -> Conversation:
    return Conversation(
        id=row["id"],
        title=row["title"],
        model=row["model"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        rag_enabled=bool(row["rag_enabled"]),
        lab=LabRef(row["lab_id"], row["lab_name"]) if row["lab_id"] else None,
        personality=PersonalitySnapshot(
            id=row["personality_id"],
            name=row["personality_name"],
            icon=row["personality_icon"],
            system_prompt=row["system_prompt"],
            params=GenerationParams(
                temperature=row["temperature"], top_p=row["top_p"], num_ctx=row["num_ctx"]
            ),
        ),
    )


def memories_to_json(memories: tuple[MemorySnapshot, ...] | None) -> str | None:
    """Stored form of the memories a reply had: JSON list, or NULL when unknown (ADR-025)."""
    if memories is None:
        return None
    return json.dumps(
        [{"category": m.category, "text": m.text} for m in memories], ensure_ascii=False
    )


def memories_from_json(value: str | None) -> tuple[MemorySnapshot, ...] | None:
    """Inverse of memories_to_json: None stays None (unknown), "[]" is no memory."""
    if value is None:
        return None
    return tuple(
        MemorySnapshot(category=cast(MemoryCategory, m["category"]), text=str(m["text"]))
        for m in json.loads(value)
    )


def rag_chunks_to_json(chunks: tuple[RagChunk, ...] | None) -> str | None:
    """Stored form of the fragments a reply was sent: JSON without their text, or NULL."""
    if chunks is None:
        return None
    return json.dumps(
        [
            {
                "n": c.n,
                "source": c.source,
                "visibility": c.visibility,
                "path": c.path,
                "heading": c.heading,
                "url": c.url,
                "score": round(c.score, 4),
                "source_version": c.source_version,
            }
            for c in chunks
        ],
        ensure_ascii=False,
    )


def rag_chunks_from_json(value: str | None) -> tuple[RagChunk, ...] | None:
    """Inverse of rag_chunks_to_json: None stays None (unknown), "[]" is no fragments."""
    if value is None:
        return None
    return tuple(
        RagChunk(
            n=int(c["n"]),
            source=str(c["source"]),
            visibility=str(c["visibility"]),
            path=str(c["path"]),
            heading=str(c["heading"]),
            url=str(c["url"]),
            score=float(c["score"]),
            source_version=str(c["source_version"]),
        )
        for c in json.loads(value)
    )


def _history_to_json(history: HistoryUse | None) -> str | None:
    if history is None:
        return None
    return json.dumps({"summarized": history.summarized, "dropped": history.dropped})


def _history_from_json(value: str | None) -> HistoryUse | None:
    if value is None:
        return None
    data = json.loads(value)
    return HistoryUse(summarized=int(data["summarized"]), dropped=int(data["dropped"]))


def _message(row: aiosqlite.Row) -> StoredMessage:
    return StoredMessage(
        id=row["id"],
        conversation_id=row["conversation_id"],
        role=cast(Role, row["role"]),
        content=row["content"],
        status=cast(MessageStatus, row["status"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        generation=(
            Generation(
                model=row["model"],
                provider=row["provider"] or "",
                base_prompt_version=row["base_prompt_version"] or "",
                memories=memories_from_json(row["memories"]),
                rag_chunks=rag_chunks_from_json(row["rag_chunks"]),
                history=_history_from_json(row["context"]),
            )
            if row["model"]
            else None
        ),
    )


class SqliteConversationRepository:
    """ConversationRepository on a single aiosqlite connection (few users, low concurrency)."""

    def __init__(self, db: aiosqlite.Connection, scope: Scope) -> None:
        self._db = db
        self._scope = scope

    def for_user(self, user_id: str) -> "SqliteConversationRepository":
        return SqliteConversationRepository(self._db, user_id)

    async def create(
        self,
        title: str,
        model: str,
        personality: PersonalitySnapshot | None = None,
        lab_id: str | None = None,
    ) -> Conversation:
        now = _now()
        conversation_id = uuid.uuid4().hex
        snap = personality or PersonalitySnapshot()
        owner = owner_of(self._scope)
        # One statement: a lab deleted meanwhile, or somebody else's, is no row.
        cursor = await self._db.execute(
            "INSERT INTO conversations (id, title, model, created_at, updated_at,"
            " personality_id, personality_name, personality_icon, system_prompt,"
            " temperature, top_p, num_ctx, user_id, lab_id)"
            " SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
            " WHERE ? IS NULL OR EXISTS (SELECT 1 FROM labs WHERE id = ? AND user_id = ?)",
            (
                conversation_id,
                title,
                model,
                now,
                now,
                snap.id,
                snap.name,
                snap.icon,
                snap.system_prompt,
                snap.params.temperature,
                snap.params.top_p,
                snap.params.num_ctx,
                owner,
                lab_id,
                lab_id,
                lab_id,
                owner,
            ),
        )
        await self._db.commit()
        if cursor.rowcount != 1:
            raise LabNotFoundError
        created = await self.get(conversation_id)
        if created is None:  # pragma: no cover - just inserted
            raise RuntimeError("conversation vanished after insert")
        return created

    async def list_all(self, lab_id: str | None = None) -> list[Conversation]:
        # Drafts (no user message yet, ADR-022) are not listed: they only exist to hold files
        # attached before the first message, or a first message that failed.
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT {_WITH_LAB} FROM conversations c WHERE {mine}"  # noqa: S608 - fixed fragments
            " AND (? IS NULL OR c.lab_id = ?) AND EXISTS ("
            " SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.role = 'user')"
            " ORDER BY updated_at DESC, id",
            (*owner, lab_id, lab_id),
        ) as cursor:
            return [_conversation(row) for row in await cursor.fetchall()]

    async def set_personality_if_draft(
        self, conversation_id: str, personality: PersonalitySnapshot
    ) -> bool:
        """Replace the personality snapshot only while there is no user message (atomically).
        Returns whether it changed."""
        snap = personality
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            "UPDATE conversations SET personality_id = ?, personality_name = ?,"  # noqa: S608
            " personality_icon = ?, system_prompt = ?, temperature = ?, top_p = ?, num_ctx = ?"
            f" WHERE id = ? AND {mine} AND NOT EXISTS ("
            " SELECT 1 FROM messages m WHERE m.conversation_id = ? AND m.role = 'user')",
            (
                snap.id,
                snap.name,
                snap.icon,
                snap.system_prompt,
                snap.params.temperature,
                snap.params.top_p,
                snap.params.num_ctx,
                conversation_id,
                *owner,
                conversation_id,
            ),
        )
        await self._db.commit()
        return cursor.rowcount == 1

    async def stale_drafts(self, created_before: datetime) -> list[str]:
        """Ids of conversations without any message created before the given time."""
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT id FROM conversations c WHERE {mine} AND c.created_at < ?"  # noqa: S608
            " AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id)",
            # Stored as UTC ISO text: compare in the same zone and format.
            (*owner, created_before.astimezone(UTC).isoformat(timespec="microseconds")),
        ) as cursor:
            return [row[0] for row in await cursor.fetchall()]

    async def get(self, conversation_id: str) -> Conversation | None:
        mine, owner = owned(self._scope)
        async with self._db.execute(
            f"SELECT {_WITH_LAB} FROM conversations c WHERE id = ? AND {mine}",  # noqa: S608
            (conversation_id, *owner),
        ) as cursor:
            row = await cursor.fetchone()
        return _conversation(row) if row else None

    async def update(
        self,
        conversation_id: str,
        *,
        title: str | None = None,
        model: str | None = None,
        rag_enabled: bool | None = None,
    ) -> Conversation | None:
        # updated_at tracks activity (new messages), so renaming doesn't reorder the list.
        mine, owner = owned(self._scope)
        await self._db.execute(
            "UPDATE conversations SET title = COALESCE(?, title),"  # noqa: S608 - fixed fragment
            " model = COALESCE(?, model), rag_enabled = COALESCE(?, rag_enabled)"
            f" WHERE id = ? AND {mine}",
            (
                title,
                model,
                None if rag_enabled is None else int(rag_enabled),
                conversation_id,
                *owner,
            ),
        )
        await self._db.commit()
        return await self.get(conversation_id)

    async def delete(self, conversation_id: str) -> bool:
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            f"DELETE FROM conversations WHERE id = ? AND {mine}",  # noqa: S608 - fixed fragment
            (conversation_id, *owner),
        )
        await self._db.commit()
        return cursor.rowcount > 0

    async def messages(self, conversation_id: str) -> list[StoredMessage]:
        mine, owner = in_own_conversation(self._scope)
        async with self._db.execute(
            f"SELECT * FROM messages WHERE conversation_id = ? AND {mine} ORDER BY id",  # noqa: S608
            (conversation_id, *owner),
        ) as cursor:
            return [_message(row) for row in await cursor.fetchall()]

    async def get_message(self, message_id: int) -> StoredMessage | None:
        mine, owner = in_own_conversation(self._scope)
        async with self._db.execute(
            f"SELECT * FROM messages WHERE id = ? AND {mine}",  # noqa: S608 - fixed fragment
            (message_id, *owner),
        ) as cur:
            row = await cur.fetchone()
        return _message(row) if row else None

    async def previous_user_message(
        self, conversation_id: str, before_id: int
    ) -> StoredMessage | None:
        mine, owner = in_own_conversation(self._scope)
        async with self._db.execute(
            "SELECT * FROM messages WHERE conversation_id = ? AND role = 'user'"  # noqa: S608
            f" AND id < ? AND {mine} ORDER BY id DESC LIMIT 1",
            (conversation_id, before_id, *owner),
        ) as cursor:
            row = await cursor.fetchone()
        return _message(row) if row else None

    async def add_message(
        self,
        conversation_id: str,
        role: Role,
        content: str,
        status: MessageStatus,
        generation: Generation | None = None,
    ) -> StoredMessage:
        now = _now()
        gen = generation
        mine, owner = owned(self._scope)
        cursor = await self._db.execute(
            "INSERT INTO messages (conversation_id, role, content, status, created_at,"  # noqa: S608
            " model, provider, base_prompt_version, memories, rag_chunks, context)"
            " SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?"
            f" WHERE EXISTS (SELECT 1 FROM conversations WHERE id = ? AND {mine})",
            (
                conversation_id,
                role,
                content,
                status,
                now,
                gen.model if gen else None,
                gen.provider if gen else None,
                gen.base_prompt_version if gen else None,
                memories_to_json(gen.memories) if gen else None,
                rag_chunks_to_json(gen.rag_chunks) if gen else None,
                _history_to_json(gen.history) if gen else None,
                conversation_id,
                *owner,
            ),
        )
        if cursor.rowcount != 1:  # deleted meanwhile, or somebody else's
            await self._db.commit()  # nothing was written: only ends the transaction
            raise aiosqlite.IntegrityError("the conversation doesn't exist")
        await self._db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id)
        )
        await self._db.commit()
        return StoredMessage(
            id=int(cursor.lastrowid or 0),
            conversation_id=conversation_id,
            role=role,
            content=content,
            status=status,
            created_at=datetime.fromisoformat(now),
            generation=generation,
        )

    async def delete_message(self, conversation_id: str, message_id: int) -> None:
        mine, owner = in_own_conversation(self._scope)
        await self._db.execute(
            f"DELETE FROM messages WHERE id = ? AND conversation_id = ? AND {mine}",  # noqa: S608
            (message_id, conversation_id, *owner),
        )
        await self._db.commit()
