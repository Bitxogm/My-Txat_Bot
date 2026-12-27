"""Port for the stored summaries of old messages (ADR-030)."""

from collections.abc import Sequence
from typing import Protocol

from app.domain.history_summary import NewSummary, StoredSummary


class SummaryRepository(Protocol):
    """Summaries of each conversation. Changing or deleting a message deletes those that cover
    it or come later, in the same transaction."""

    async def list_for(self, conversation_id: str) -> list[StoredSummary]:
        """Oldest first. ValueError if what is stored can't be read."""
        ...

    async def add(self, summary: NewSummary, replaces: Sequence[int] = ()) -> int | None:
        """Store it, first deleting the ones it `replaces` (their ids). Returns its id, or None
        if the conversation no longer exists or it overlaps another one."""
        ...

    async def delete_from(self, conversation_id: str, message_id: int = 0) -> int:
        """Delete those that cover this message or a later one (all by default). Returns how
        many."""
        ...
