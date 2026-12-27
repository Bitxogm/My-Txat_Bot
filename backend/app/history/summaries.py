"""Reading and saving the summaries of a conversation, only while they match its messages
(ADR-030, docs/specs/history-summary.md, "Invalidación").

The triggers of the database already delete a summary when a message it covers changes. Here is
the second check, the fingerprint, which also covers what they can't see: files, a new prompt, a
database edited by hand or a message changed while its summary was being written.
"""

import asyncio
import logging
from collections.abc import Coroutine, Sequence
from dataclasses import replace

from app.domain.conversation import StoredMessage
from app.domain.history_summary import NewSummary, StoredSummary, source_hash
from app.domain.rag import ReplyUse, Visibility, strictest
from app.ports.attachments import AttachmentRepository
from app.ports.conversations import ConversationRepository
from app.ports.summaries import SummaryRepository
from app.rag.visibility import EffectiveVisibility

logger = logging.getLogger(__name__)


async def visibility_until(
    effective: EffectiveVisibility, messages: Sequence[StoredMessage], last_message_id: int
) -> Visibility:
    """What a text written from the messages up to this one may tell: the most restrictive of
    all their replies. Not only of those summarised: any of them may quote an earlier one.

    Args:
        effective: Visibility with the current configuration, for this request.
        messages: The messages of the conversation, in order.
        last_message_id: The last message that counts.

    Returns:
        The visibility.
    """
    replies = await effective.replies(
        ReplyUse(m.generation.model, m.generation.rag_chunks)
        if m.generation
        else ReplyUse(None, None)
        for m in messages
        if m.role == "assistant" and m.id <= last_message_id
    )
    return strictest("public", *replies)


async def _to_the_end[T](work: Coroutine[object, object, T]) -> T:
    """Run some writes to the end even if the caller is cancelled, which every new message does
    to the summary in progress. Cut halfway they would leave a stale summary, or a transaction
    open on the shared connection. The cancellation is raised once they finish."""
    task = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.wait([task])
            except asyncio.CancelledError:
                continue
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Could not store a summary: %s", type(task.exception()).__name__)
        raise


class HistorySummaries:
    """The summaries of each conversation, checked against its messages."""

    def __init__(
        self,
        repository: SummaryRepository,
        conversations: ConversationRepository,
        attachments: AttachmentRepository,
    ) -> None:
        self._repository = repository
        self._conversations = conversations
        self._attachments = attachments

    async def valid(
        self,
        conversation_id: str,
        messages: Sequence[StoredMessage],
        effective: EffectiveVisibility,
        prompt_version: str,
    ) -> list[StoredSummary]:
        """The summaries that still match the messages, with their visibility of now. The first
        one that doesn't is deleted with all the later ones.

        Args:
            conversation_id: The conversation.
            messages: All its messages, in order.
            effective: Visibility with the current configuration, for this request.
            prompt_version: Fingerprint of the current prompt: summaries of another are stale.

        Returns:
            The summaries, oldest first.
        """
        try:
            stored = await self._repository.list_for(conversation_id)
        except ValueError:
            logger.warning("Unreadable history summaries deleted")
            await _to_the_end(self._repository.delete_from(conversation_id))
            return []
        if not stored:
            return []
        filenames = await self._filenames(conversation_id)
        result: list[StoredSummary] = []
        for summary in stored:
            content = summary.content
            first, last = content.first_message_id, content.last_message_id
            if (
                content.prompt_version != prompt_version
                or source_hash(messages, filenames, first, last) != content.source_hash
            ):
                deleted = await _to_the_end(self._repository.delete_from(conversation_id, first))
                logger.info("Stale history summaries deleted: %d", deleted)
                break
            now = await visibility_until(effective, messages, last)
            content = replace(content, visibility=strictest(content.visibility, now))
            result.append(replace(summary, content=content))
        return result

    async def fingerprint(
        self, conversation_id: str, messages: Sequence[StoredMessage], first: int, last: int
    ) -> str:
        """Fingerprint of some messages, to take before summarising them.

        Args:
            conversation_id: The conversation.
            messages: Its messages.
            first: Id of the first one covered.
            last: Id of the last one, included.

        Returns:
            The value for :attr:`NewSummary.source_hash`.
        """
        return source_hash(messages, await self._filenames(conversation_id), first, last)

    async def save(self, summary: NewSummary, replaces: Sequence[int] = ()) -> bool:
        """Store a summary if its messages are still those it was written from.

        They are checked after storing it, not before: a change in between would find no summary
        to delete. From the moment it is stored, the triggers see every change. If the caller is
        cancelled, it still ends one way or the other before raising.

        A merged summary is written from the text of the ones it replaces, so it is never less
        restrictive than they were.

        Args:
            summary: The summary, with the fingerprint taken before writing it.
            replaces: Ids of the summaries it merges.

        Returns:
            Whether it stayed.
        """
        return await _to_the_end(self._save(summary, replaces))

    async def _save(self, summary: NewSummary, replaces: Sequence[int]) -> bool:
        if replaces:
            stored = await self._repository.list_for(summary.conversation_id)
            old = [s.content.visibility for s in stored if s.id in replaces]
            if len(old) != len(set(replaces)):
                return False  # one was deleted meanwhile: its messages changed
            summary = replace(summary, visibility=strictest(summary.visibility, *old))
        if await self._repository.add(summary, replaces) is None:
            return False
        conversation_id, first = summary.conversation_id, summary.first_message_id
        messages = await self._conversations.messages(conversation_id)
        now = await self.fingerprint(conversation_id, messages, first, summary.last_message_id)
        if now != summary.source_hash:
            await self._repository.delete_from(conversation_id, first)
            return False
        return True

    async def discard(self, conversation_id: str) -> int:
        """Delete every summary of a conversation; its messages stay.

        Args:
            conversation_id: The conversation.

        Returns:
            How many there were.
        """
        return await _to_the_end(self._repository.delete_from(conversation_id))

    async def _filenames(self, conversation_id: str) -> dict[int, list[str]]:
        names: dict[int, list[str]] = {}
        for attachment in await self._attachments.list_for_conversation(conversation_id):
            if attachment.message_id is not None:
                names.setdefault(attachment.message_id, []).append(attachment.filename)
        return names
