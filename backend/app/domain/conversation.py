"""Conversations, their stored messages and the personality snapshot each one keeps (ADR-013)."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from app.domain.chat import Role
from app.domain.memory import MemorySnapshot
from app.domain.personality import GenerationParams
from app.domain.rag import RagChunk

MessageStatus = Literal["done", "stopped", "error"]

TITLE_MAX_CHARS = 80


@dataclass(frozen=True, slots=True)
class PersonalitySnapshot:
    """The personality a conversation was created with, frozen at that moment (ADR-013).

    Editing or deleting the personality later does not change it. `id` is None for
    conversations created before personalities existed, or if the personality was deleted.
    """

    id: str | None = None
    name: str | None = None
    icon: str | None = None
    system_prompt: str = ""
    params: GenerationParams = field(default_factory=GenerationParams)


@dataclass(frozen=True, slots=True)
class LabRef:
    """The lab a conversation works on, fixed when it is created (docs/specs/lab-sessions.md)."""

    id: str
    name: str


# A draft (a conversation with no messages, ADR-022) older than this is deleted at startup.
DRAFT_MAX_AGE_HOURS = 24


@dataclass(frozen=True, slots=True)
class Conversation:
    """A conversation: title, last model used and the personality it was created with."""

    id: str
    title: str
    model: str
    created_at: datetime
    updated_at: datetime
    personality: PersonalitySnapshot = field(default_factory=PersonalitySnapshot)
    # Look up RAG fragments for its messages (the composer's "Conocimiento" switch).
    rag_enabled: bool = True
    lab: LabRef | None = None


@dataclass(frozen=True, slots=True)
class HistoryUse:
    """How many of the oldest messages a reply was sent summarised, or not at all (ADR-030)."""

    summarized: int
    dropped: int


@dataclass(frozen=True, slots=True)
class Generation:
    """What produced an assistant reply. Replies saved before it was recorded have none."""

    model: str
    provider: str
    base_prompt_version: str
    # The memories injected into this reply (ADR-025): () when it had none (e.g. a cloud model
    # with the switch off), None for replies saved before this was recorded.
    memories: tuple[MemorySnapshot, ...] | None = None
    # The RAG fragments it was sent, without their text (docs/specs/rag.md): () none, None for
    # replies saved before this was recorded.
    rag_chunks: tuple[RagChunk, ...] | None = None
    # None when it was sent the whole history, or saved before this was recorded.
    history: HistoryUse | None = None


@dataclass(frozen=True, slots=True)
class StoredMessage:
    """A stored message. Assistant replies record what generated them (`generation`,
    ADR-024/025).
    """

    id: int
    conversation_id: str
    role: Role
    content: str
    status: MessageStatus
    created_at: datetime
    generation: Generation | None = None


def title_from_message(content: str) -> str:
    """First line of the first user message, trimmed to a sidebar-friendly length."""
    first_line = " ".join(content.strip().split("\n", 1)[0].split())
    if len(first_line) <= TITLE_MAX_CHARS:
        return first_line or "Nueva conversación"
    return first_line[: TITLE_MAX_CHARS - 1].rstrip() + "…"
