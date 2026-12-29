"""Port for conversations and their messages (persistence of the chat)."""

from datetime import datetime
from typing import Protocol

from app.domain.chat import Role
from app.domain.conversation import (
    Conversation,
    Generation,
    MessageStatus,
    PersonalitySnapshot,
    StoredMessage,
)


class ConversationRepository(Protocol):
    """Conversations with their personality snapshot, and their messages in order."""

    def for_user(self, user_id: str) -> "ConversationRepository":
        """The same repository, bound to a user: it only reads and writes what is theirs."""
        ...

    async def create(
        self,
        title: str,
        model: str,
        personality: PersonalitySnapshot | None = None,
        lab_id: str | None = None,
    ) -> Conversation:
        """`personality` is stored as an immutable snapshot, and the lab can't change later.
        LabNotFoundError if it isn't one of the user's."""
        ...

    async def list_all(self, lab_id: str | None = None) -> list[Conversation]:
        """Most recently updated first; only the ones of a lab, if given."""
        ...

    async def get(self, conversation_id: str) -> Conversation | None:
        """One conversation, or None if it doesn't exist."""

    async def update(
        self,
        conversation_id: str,
        *,
        title: str | None = None,
        model: str | None = None,
        rag_enabled: bool | None = None,
    ) -> Conversation | None:
        """Change the title, the model and/or the RAG switch; None if it doesn't exist."""

    async def delete(self, conversation_id: str) -> bool:
        """Delete it with its messages, files and ratings (cascade). False if it didn't exist."""

    async def set_personality_if_draft(
        self, conversation_id: str, personality: PersonalitySnapshot
    ) -> bool:
        """Change the personality while the conversation is a draft (no user message, ADR-022)."""
        ...

    async def stale_drafts(self, created_before: datetime) -> list[str]:
        """Drafts (no messages at all) created before the given time."""
        ...

    async def messages(self, conversation_id: str) -> list[StoredMessage]:
        """Oldest first."""
        ...

    async def get_message(self, message_id: int) -> StoredMessage | None:
        """Any stored message by id, or None (used to rate a reply)."""

    async def previous_user_message(
        self, conversation_id: str, before_id: int
    ) -> StoredMessage | None:
        """The user message right before `before_id` (the question an answer replies to)."""
        ...

    async def add_message(
        self,
        conversation_id: str,
        role: Role,
        content: str,
        status: MessageStatus,
        generation: Generation | None = None,
    ) -> StoredMessage:
        """Append a message and bump the conversation's updated_at. `generation` records what
        produced an assistant reply."""
        ...

    async def delete_message(self, conversation_id: str, message_id: int) -> None:
        """Delete one message of the conversation (undo of a failed turn)."""
