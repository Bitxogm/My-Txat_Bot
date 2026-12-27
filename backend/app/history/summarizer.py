"""Writes the summaries in the background, one at a time and only when nobody is waiting for a
reply (ADR-030, docs/specs/history-summary.md, "Cuándo se genera").

There is a single GPU: the chat goes first. A new message, in any conversation, cancels the
summary in progress and waits until its connection to the model is closed. Nothing here can fail
a request: without a summary the history is trimmed as always (ADR-018).
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, replace

from app.core.config import Settings
from app.core.errors import EmptyReplyError
from app.domain.attachment import Attachment
from app.domain.chat import ChatMessage
from app.domain.context import CHARS_PER_TOKEN, SUMMARY_SHARE, Turn, turn_tokens
from app.domain.conversation import StoredMessage
from app.domain.history_summary import NewSummary, StoredSummary, SummaryPart, format_parts
from app.domain.literals import extract_literals, keep_supported_prose
from app.domain.personality import GenerationParams
from app.domain.summary_prompt import (
    OUTPUT_TOKENS,
    PROSE_MAX_CHARS,
    SUMMARY_PROMPT_VERSION,
    Exchange,
    input_limit,
    merge_request,
    summary_request,
    to_summarize,
)
from app.history.summaries import HistorySummaries, visibility_until
from app.ports.attachments import AttachmentRepository
from app.ports.conversations import ConversationRepository
from app.ports.feedback import FeedbackRepository
from app.ports.llm import LLMProvider
from app.rag.visibility import EffectiveVisibility

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 60.0
# The model's output is cut here even if it ignores its own limit.
OUTPUT_MAX_CHARS = 4 * PROSE_MAX_CHARS
MAX_FAILURES = 2
TURNS_BEFORE_RETRY = 2
_MAX_TRACKED_FAILURES = 200


@dataclass(frozen=True, slots=True)
class SummaryJob:
    """What a reply leaves to do.

    Attributes:
        conversation_id: Its conversation.
        model: The model that has just replied: another one would have to be loaded.
        params: Its parameters; with another num_ctx Ollama would load it again.
        budget: Tokens of its window.
        history_room: Tokens the history had in that reply.
    """

    conversation_id: str
    model: str
    params: GenerationParams
    budget: int
    history_room: int


def is_history(message: StoredMessage) -> bool:
    """Whether a message is sent to the model as history: not failed, and with text."""
    return message.status != "error" and bool(message.content.strip())


def exchanges_of(
    messages: Sequence[StoredMessage], attachments: Sequence[Attachment]
) -> list[Exchange]:
    """The messages grouped by question.

    Args:
        messages: Every message of the conversation, in order.
        attachments: Its files.

    Returns:
        One exchange per user message, oldest first.
    """
    files: dict[int, list[Attachment]] = {}
    for attachment in attachments:
        if attachment.message_id is not None:
            files.setdefault(attachment.message_id, []).append(attachment)
    groups: list[list[StoredMessage]] = []
    for message in messages:
        if message.role == "user" or not groups:
            groups.append([])
        groups[-1].append(message)
    result: list[Exchange] = []
    for group in groups:
        used = [m for m in group if is_history(m)]
        own = files.get(group[0].id, [])
        result.append(
            Exchange(
                first_message_id=group[0].id,
                last_message_id=group[-1].id,
                messages=tuple(ChatMessage(role=m.role, content=m.content) for m in used),
                filenames=tuple(a.filename for a in own),
                tokens=sum(
                    turn_tokens(Turn(m.role, m.content, files=own if m.role == "user" else []))
                    for m in used
                ),
            )
        )
    return result


class HistorySummarizer:
    """The background task, and what makes it wait or stop."""

    def __init__(
        self,
        settings: Settings,
        llm: LLMProvider,
        conversations: ConversationRepository,
        attachments: AttachmentRepository,
        feedback: FeedbackRepository,
        summaries: HistorySummaries,
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._conversations = conversations
        self._attachments = attachments
        self._feedback = feedback
        self._summaries = summaries
        self._replies = 0
        self._pending: SummaryJob | None = None
        self._running: SummaryJob | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        # Failures in a row, and how many messages there were at the last one, by conversation
        # and first message to summarise.
        self._failures: dict[tuple[str, int], tuple[int, int]] = {}

    @asynccontextmanager
    async def reply(self) -> AsyncIterator[None]:
        """Around a whole reply, from the request to its last byte: no summary runs meanwhile."""
        self._replies += 1
        try:
            await self._stop()
            yield
        finally:
            self._replies -= 1
            self._start()

    def schedule(self, job: SummaryJob) -> None:
        """Leave a job for when no reply is in progress. It replaces the one waiting.

        Args:
            job: What to do.
        """
        self._pending = job
        self._start()

    async def cancel(self, conversation_id: str) -> None:
        """Stop, and wait for, whatever is being done or waiting for a conversation.

        Args:
            conversation_id: The conversation.
        """
        if self._pending is not None and self._pending.conversation_id == conversation_id:
            self._pending = None
        if self._running is not None and self._running.conversation_id == conversation_id:
            await self._stop()

    async def close(self) -> None:
        """Stop for good. Before closing the database and the HTTP clients."""
        self._closed = True
        self._pending = None
        await self._stop()

    async def wait(self) -> None:
        """Wait for the job in progress, if any (tests and the evaluation battery)."""
        if self._task is not None:
            await asyncio.wait([self._task])

    async def _stop(self) -> None:
        # Not started again after the reply: by then another model may be loaded.
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait([task])

    def _start(self) -> None:
        if self._closed or self._replies or self._pending is None or self._task is not None:
            return
        self._running, self._pending = self._pending, None
        self._task = asyncio.create_task(self._run(self._running))
        self._task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._task = self._running = None
        self._start()

    async def _run(self, job: SummaryJob) -> None:
        try:
            await self._summarize(job)
        except Exception as exc:
            # Never its text: it may quote the conversation.
            logger.warning("Could not summarise the history: %s", type(exc).__name__)

    async def _summarize(self, job: SummaryJob) -> None:
        conversation_id = job.conversation_id
        messages = await self._conversations.messages(conversation_id)
        if not messages:
            return
        effective = EffectiveVisibility(self._settings, self._feedback)
        stored = await self._summaries.valid(
            conversation_id, messages, effective, SUMMARY_PROMPT_VERSION
        )
        covered = stored[-1].content.last_message_id if stored else 0
        files = await self._attachments.list_for_conversation(conversation_id)
        pending = [m for m in messages if m.id > covered]
        # Long texts: out of the event loop, like everything below that reads them whole.
        exchanges = await asyncio.to_thread(exchanges_of, pending, files)
        limit = input_limit(job.budget)
        chosen = to_summarize(exchanges, job.history_room, limit)
        if chosen:
            first, last = chosen[0].first_message_id, chosen[-1].last_message_id
            request = await asyncio.to_thread(summary_request, chosen, limit)
            replaced: list[StoredSummary] = []
        elif self._too_long(stored, job.history_room):
            replaced = stored[:2]
            first = replaced[0].content.first_message_id
            last = replaced[1].content.last_message_id
            request = merge_request([s.content.prose for s in replaced], limit)
        else:
            return
        key = (conversation_id, first)
        failures, seen = self._failures.get(key, (0, 0))
        questions = sum(1 for m in messages if m.role == "user")
        if failures >= MAX_FAILURES and questions < seen + TURNS_BEFORE_RETRY:
            return
        # Taken before the model reads them: if they change meanwhile, it isn't stored.
        fingerprint = await self._summaries.fingerprint(conversation_id, messages, first, last)
        started = time.perf_counter()
        # The only place where this text leaves the backend. Checked right before sending it: only
        # a local model, by its id and settings and by what the server says (an alias).
        if not self._settings.is_local_model(job.model) or await self._llm.is_remote(job.model):
            return
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                prose = await self._write(job, request)
        except Exception as exc:
            # Also an answer with an odd shape: it would fail the same way after every reply.
            if len(self._failures) >= _MAX_TRACKED_FAILURES:
                self._failures.clear()
            self._failures[key] = (failures + 1, questions)
            logger.warning("Could not summarise the history: %s", type(exc).__name__)
            return
        self._failures.pop(key, None)
        originals = [
            ChatMessage(role=m.role, content=m.content)
            for m in messages
            if first <= m.id <= last and is_history(m)
        ]
        # Regular expressions over long untrusted text: out of the event loop.
        literals = await asyncio.to_thread(extract_literals, originals)
        prose = await asyncio.to_thread(keep_supported_prose, prose, originals, PROSE_MAX_CHARS)
        saved = await self._summaries.save(
            NewSummary(
                conversation_id=conversation_id,
                first_message_id=first,
                last_message_id=last,
                literals=literals,
                prose=prose,
                visibility=await visibility_until(effective, messages, last),
                source_hash=fingerprint,
                model=job.model,
                prompt_version=SUMMARY_PROMPT_VERSION,
            ),
            replaces=[s.id for s in replaced],
        )
        logger.info(
            "History summary %s: %d messages, %d data, %d characters in %.1f s",
            "saved" if saved else "discarded",
            len(originals),
            len(literals.facts),
            len(prose),
            time.perf_counter() - started,
        )

    @staticmethod
    def _too_long(stored: Sequence[StoredSummary], history_room: int) -> bool:
        """Whether there are several and they don't fit whole in their share of the history."""
        if len(stored) < 2:
            return False
        parts = [SummaryPart(0, 1, s.content.literals, s.content.prose) for s in stored]
        size = sum(len(text) for text in format_parts(parts, 1_000_000))
        return size > history_room * SUMMARY_SHARE * CHARS_PER_TOKEN

    async def _write(self, job: SummaryJob, request: Sequence[ChatMessage]) -> str:
        params = replace(
            job.params, temperature=0.0, top_p=None, max_tokens=OUTPUT_TOKENS, think=False
        )
        prose = ""
        stream = self._llm.stream_chat(job.model, request, params)
        # Closed explicitly, so the server stops writing when the output is cut or cancelled.
        async with aclosing(stream) as chunks:  # type: ignore[type-var]
            async for chunk in chunks:
                prose += chunk
                if len(prose) >= OUTPUT_MAX_CHARS:
                    break
        if not prose.strip():
            raise EmptyReplyError
        return prose
