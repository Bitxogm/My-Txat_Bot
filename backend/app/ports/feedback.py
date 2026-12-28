"""Port for the ratings of the assistant's replies (ADR-024)."""

from typing import Protocol

from app.domain.feedback import (
    Feedback,
    FeedbackFilter,
    FeedbackReason,
    Rating,
    RecentCorrections,
    TurnCopy,
)
from app.domain.rag import ReplyUse


class FeedbackRepository(Protocol):
    """Ratings with their copy of the rated turn; one per reply."""

    def for_user(self, user_id: str) -> "FeedbackRepository":
        """The same repository, bound to a user: it only reads and writes what is theirs."""
        ...

    async def upsert(
        self,
        message_id: int,
        conversation_id: str,
        rating: Rating,
        reasons: tuple[FeedbackReason, ...],
        correction: str | None,
        turn: TurnCopy,
    ) -> Feedback:
        """Create the rating of a reply or replace it (one per reply). Keeps `created_at`."""
        ...

    async def get_by_message(self, message_id: int) -> Feedback | None:
        """The rating of a reply, or None if it has none."""

    async def replies_until(self, message_id: int) -> list[ReplyUse]:
        """The replies of a message's conversation up to it (included), in order: what the
        reply may quote, to know whether its correction may be sent."""
        ...

    async def for_conversation(self, conversation_id: str) -> dict[int, Feedback]:
        """Ratings of a conversation's replies, by message id."""
        ...

    async def delete_by_message(self, message_id: int) -> bool:
        """Remove the rating of a reply. False if it had none."""

    async def search(
        self, filters: FeedbackFilter, limit: int, offset: int
    ) -> tuple[list[Feedback], int]:
        """Newest first, and the total matching the filters."""
        ...

    async def export(self, filters: FeedbackFilter) -> list[Feedback]:
        """Every rating matching the filters, oldest first."""
        ...

    async def recent_corrections(self, limit: int, question_chars: int) -> RecentCorrections:
        """The newest 👎 with a non-empty correction (by ``updated_at``), up to `limit`, with only
        their message id, ``updated_at``, the first `question_chars` characters of the question
        and the correction; and whether there are more than `limit`."""
        ...

    async def correction_ids(self) -> list[int]:
        """Message ids of every 👎 with a non-empty correction."""
        ...
