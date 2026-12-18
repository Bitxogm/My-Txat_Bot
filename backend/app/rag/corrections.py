"""The corrections as a private RAG source (docs/specs/rag.md, ADR-027).

Each 👎 with a written correction is one fragment: the original question plus the correction
(never the bad reply alone, so what was wrong isn't retrieved). Only its vector and the id of the
rated message go to the index, never its text: Chroma keeps every write in a log
(``embeddings_queue``) that it doesn't purge on delete, and neither SQLite's VACUUM nor Chroma's
own one remove it, so a deleted correction would stay on disk (and in the backups). The text is
read from the database when a fragment is retrieved, which also means a correction deleted or
changed is never sent with its old text. The change key is ``updated_at``, not a hash of the text
(an unsalted hash of a short correction can be confirmed by guessing).

Rebuilding a collection does purge its log, so when a correction goes away the whole source is
rebuilt (they are few: seconds) and the SQLite compacted: its vector doesn't stay behind either.

For the same reason their lexical half (ADR-028) has no index on disk: :func:`match_corrections`
compares the newest ones, read from the database on each message, with the request's terms.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace

from app.core.errors import AppError
from app.domain.feedback import CorrectionText, Feedback, FeedbackFilter
from app.domain.rag_query import LexicalQuery, index_text
from app.ports.embeddings import Embedder, EmbeddingDocument
from app.ports.feedback import FeedbackRepository
from app.ports.vector_index import IndexedFragment, VectorIndex
from app.rag.indexing import IndexReport

logger = logging.getLogger(__name__)

CORRECTIONS = "corrections"
# Long questions (a pasted log...) would drown the correction in the embedding.
MAX_QUESTION_CHARS = 1000
_TITLE = "Corrección"
# Extra weight of a matching anchor (exact term) over a plain term when ranking by text.
ANCHOR_WEIGHT = 2


def correction_text(feedback: Feedback) -> str:
    """What a correction looks like as a fragment: its question and the correction."""
    question = feedback.turn.question.strip()[:MAX_QUESTION_CHARS]
    return f"Pregunta: {question}\nCorrección: {feedback.correction or ''}"


def match_corrections(
    corrections: Sequence[CorrectionText], query: LexicalQuery, limit: int
) -> list[CorrectionText]:
    """Corrections that share terms with the request, best first, in memory (no index on disk).

    Their question and correction go through ``index_text``, the cleaning the lexical index of
    the sources uses, and are compared token by token with the request's terms: plain set
    membership, never a regular expression built from the user's text. The rank is the number of
    terms in common, each anchor counting ``1 + ANCHOR_WEIGHT``; ties go to the newest.

    Args:
        corrections: The newest corrections (``FeedbackRepository.recent_corrections``).
        query: Terms and anchors of the request (never the pasted content).
        limit: How many to return at most.

    Returns:
        The matching corrections. Whether an anchor exists is left to the candidates that pass
        ``_correction``: an edited correction not synced yet must not decide the anchor filter.
    """
    terms = frozenset(query.terms)
    if not terms:
        return []
    scored: list[tuple[int, CorrectionText]] = []
    for correction in corrections:
        tokens = frozenset(index_text(f"{correction.question}\n{correction.correction}").split())
        anchors = len(query.anchors & tokens)
        common = len(terms & tokens)
        if common:
            scored.append((common + ANCHOR_WEIGHT * anchors, correction))
    scored.sort(key=lambda item: (-item[0], -item[1].updated_at.timestamp()))
    return [correction for _, correction in scored[:limit]]


def _indexable(feedback: Feedback) -> bool:
    return feedback.rating == -1 and bool(feedback.correction)


def _fragment(feedback: Feedback) -> IndexedFragment:
    key = str(feedback.message_id)
    return IndexedFragment(
        id=key,
        text="",
        vector=[],
        path=key,
        heading="",
        url="",
        visibility="private",
        file_sha256=feedback.updated_at.isoformat(),
        source_version=feedback.updated_at.isoformat(),
    )


async def _embedded(embedder: Embedder, corrections: list[Feedback]) -> list[IndexedFragment]:
    if not corrections:
        return []
    vectors = await embedder.embed_documents(
        [EmbeddingDocument(text=correction_text(f), title=_TITLE) for f in corrections]
    )
    return [
        replace(_fragment(f), vector=vector) for f, vector in zip(corrections, vectors, strict=True)
    ]


async def sync_corrections(
    feedback: FeedbackRepository, embedder: Embedder, index: VectorIndex, *, full: bool
) -> IndexReport:
    """Bring the corrections' collection in line with the database.

    Args:
        feedback: Ratings repository.
        embedder: Embeddings model.
        index: Vector index.
        full: Rebuild from scratch. Otherwise only new or changed corrections are embedded; if
            any is gone (rating deleted or changed to 👍, conversation deleted) the source is
            rebuilt and compacted, so nothing of it stays on disk. A collection that doesn't
            exist yet is built in full anyway.

    Returns:
        What was done (``files`` counts the corrections).
    """
    started = time.monotonic()
    corrections = [f for f in await feedback.export(FeedbackFilter(rating=-1)) if _indexable(f)]
    exists = CORRECTIONS in {s.source for s in await index.sources()}
    stored = await index.file_hashes(CORRECTIONS) if exists and not full else {}
    current = {str(f.message_id): f for f in corrections}
    removed = sorted(set(stored) - set(current))
    if full or not exists or removed:
        if removed:
            # Out of the search at once, even if embedding the rest fails (Ollama down).
            await index.delete_paths(CORRECTIONS, removed)
        fragments = await _embedded(embedder, corrections)
        await index.replace_source(CORRECTIONS, embedder.model, fragments)
        await index.compact()
        return IndexReport(
            CORRECTIONS, True, len(corrections), len(corrections), len(removed),
            len(fragments), time.monotonic() - started, "",
        )  # fmt: skip

    changed = [f for key, f in current.items() if stored.get(key) != _fragment(f).file_sha256]
    if changed:
        await index.delete_paths(CORRECTIONS, [str(f.message_id) for f in changed])
        await index.upsert(CORRECTIONS, embedder.model, await _embedded(embedder, changed))
    return IndexReport(
        CORRECTIONS, False, len(corrections), len(changed), 0, len(changed),
        time.monotonic() - started, "",
    )  # fmt: skip


class CorrectionsSync:
    """Runs the incremental sync in the background, one at a time.

    ``schedule`` returns at once; calls that arrive while a sync runs collapse into one more
    run after it, so a burst of ratings costs at most two syncs. A failure (Ollama down, model
    missing) is logged and retried later, waiting twice as long each time (RETRY_SECONDS up to
    MAX_RETRY_SECONDS); every sync compares the whole source, so any later one fixes it.
    """

    RETRY_SECONDS = 30.0
    MAX_RETRY_SECONDS = 900.0

    def __init__(self, run: Callable[[], Awaitable[IndexReport]]) -> None:
        self._run = run
        self._pending = False
        self._task: asyncio.Task[None] | None = None
        self._retry: asyncio.TimerHandle | None = None
        self._delay = self.RETRY_SECONDS

    def schedule(self) -> None:
        """Ask for a sync (the rating or conversation already changed in the database)."""
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        self._pending = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="rag-corrections-sync")

    async def _loop(self) -> None:
        while self._pending:
            self._pending = False
            try:
                report = await self._run()
            except Exception as exc:  # a background task must never die silently
                reason = exc.message if isinstance(exc, AppError) else type(exc).__name__
                logger.warning(
                    "RAG: could not index the corrections (%s); retrying in %.0f s",
                    reason,
                    self._delay,
                )
                if not self._pending:
                    self._retry = asyncio.get_running_loop().call_later(self._delay, self.schedule)
                    self._delay = min(self._delay * 2, self.MAX_RETRY_SECONDS)
            else:
                self._delay = self.RETRY_SECONDS
                if report.changed or report.removed:
                    logger.info(
                        "RAG: corrections indexed (%d changed, %d removed)",
                        report.changed,
                        report.removed,
                    )

    async def wait(self) -> None:
        """Wait for the running sync, if any (tests and shutdown)."""
        if self._task is not None:
            await asyncio.shield(self._task)

    async def close(self) -> None:
        """Cancel the running sync and any retry; the next start compares everything again."""
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
