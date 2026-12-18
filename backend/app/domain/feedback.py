"""Ratings of the assistant's replies (ADR-024).

A rating keeps a copy of the turn (question, reply, model, personality, base layer) taken when it
is saved, so the exported dataset doesn't depend on later changes. The model never sees ratings
yet: they are meant for the RAG (phase 4), the evaluation battery and, later, fine-tuning.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, get_args

from app.domain.memory import MemorySnapshot
from app.domain.rag import RagChunk

Rating = Literal[1, -1]
FeedbackReason = Literal[
    "incorrect", "wrong_command", "incomplete", "too_long", "off_personality", "other"
]
FEEDBACK_REASONS: tuple[FeedbackReason, ...] = get_args(FeedbackReason)

MAX_CORRECTION_CHARS = 4000
# Replies that can be rated: finished or stopped by the user. Failed or empty ones can't.
RATEABLE_STATUSES = frozenset({"done", "stopped"})


@dataclass(frozen=True, slots=True)
class TurnCopy:
    """The rated turn as it was when rated."""

    question: str
    question_files: tuple[str, ...]
    answer: str
    model: str
    # True for replies saved before the model of each reply was recorded: the model is then
    # the conversation's last one, which may not be the one that wrote this reply.
    model_approximate: bool
    provider: str | None
    personality_id: str | None
    personality_name: str | None
    # None when unknown (replies saved before it was recorded).
    base_prompt_version: str | None
    # The memories the reply had (ADR-025): () none, None unknown (replies saved before).
    memories: tuple[MemorySnapshot, ...] | None = None
    # The RAG fragments the reply was sent, without text: () none, None unknown (older replies).
    rag_chunks: tuple[RagChunk, ...] | None = None


@dataclass(frozen=True, slots=True)
class Feedback:
    """The rating of one assistant reply, with the copy of its turn taken when it was rated."""

    id: str
    message_id: int
    conversation_id: str
    rating: Rating
    reasons: tuple[FeedbackReason, ...]
    correction: str | None
    turn: TurnCopy
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class FeedbackFilter:
    """Filters of the ratings list and its export; None means any. Dates are inclusive, in UTC."""

    rating: Rating | None = None
    model: str | None = None
    personality: str | None = None
    reason: FeedbackReason | None = None
    date_from: date | None = None
    date_to: date | None = None
    conversation_id: str | None = None


@dataclass(frozen=True, slots=True)
class CorrectionText:
    """What the lexical half of the RAG reads of a 👎 with a correction (ADR-028): only for
    matching in memory; the text sent to the model is read again with ``get_by_message``."""

    message_id: int
    updated_at: datetime
    question: str  # first MAX_QUESTION_CHARS characters
    correction: str


@dataclass(frozen=True, slots=True)
class RecentCorrections:
    """The newest corrections up to a limit, and whether there are more than that."""

    items: tuple[CorrectionText, ...]
    over_limit: bool
