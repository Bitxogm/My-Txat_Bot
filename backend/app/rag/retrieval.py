"""Fragments for a new message (docs/specs/rag.md, "En cada mensaje" and "Nube").

Embeds the message, searches the sources the chosen model may see, keeps the fragments above
RAG_MIN_SCORE up to RAG_TOP_K and RAG_MAX_TOKENS, and fills in the corrections' text from the
database (the index never holds it). Never fails the chat: any error gives no fragments.
"""

import logging
from typing import Protocol

from app.core.config import Settings
from app.core.errors import AppError
from app.domain.context import text_tokens
from app.domain.rag import CORRECTIONS_SOURCE, RagChunk
from app.ports.embeddings import Embedder
from app.ports.feedback import FeedbackRepository
from app.ports.vector_index import SearchHit, VectorIndex
from app.rag.corrections import correction_text

logger = logging.getLogger(__name__)

# Only the start of a long message (a pasted log) is embedded: the question is usually there.
MAX_QUERY_CHARS = 2000
# Tag, number, source and section around each fragment's text.
FRAGMENT_OVERHEAD_TOKENS = 30
# Hits asked of the index per fragment wanted: some fall to the checks below.
_OVERFETCH = 3


def _visibility(hit: SearchHit, settings: Settings) -> str:
    """The most restrictive of the index and the current configuration (a source changed to
    private without reindexing is private already). Unknown sources are private."""
    if hit.source == CORRECTIONS_SOURCE:
        return "private"
    configured = {s.name: s.visibility for s in settings.rag_source_list}.get(hit.source)
    return "public" if configured == "public" and hit.visibility == "public" else "private"


async def _correction(hit: SearchHit, feedback: FeedbackRepository) -> str | None:
    """The correction's current text, or None if it was deleted, changed or is no longer a 👎
    with a correction (the index may lag behind the database)."""
    try:
        message_id = int(hit.path)
    except ValueError:
        return None
    rating = await feedback.get_by_message(message_id)
    if (
        rating is None
        or rating.rating != -1
        or not rating.correction
        or rating.updated_at.isoformat() != hit.source_version
    ):
        return None
    return correction_text(rating)


class RagSearch(Protocol):
    """What a search needs: the backend's RagRuntime or the battery's read of the index."""

    index: VectorIndex
    embedder: Embedder


async def retrieve(
    rag: RagSearch,
    query: str,
    settings: Settings,
    feedback: FeedbackRepository | None,
    *,
    allow_private: bool,
) -> list[RagChunk]:
    """The fragments to send with a message, most relevant first and numbered from 1.

    Args:
        rag: The index and the embedder (the backend's RAG runtime).
        query: The user's message.
        settings: Configuration (sources, threshold, limits).
        feedback: Ratings repository, to check and read the corrections (None: no corrections).
        allow_private: Whether private sources may be sent (a local model, or the cloud switch
            on).

    Returns:
        The fragments, with their text; empty if none passes or anything fails.
    """
    sources = [
        s.name for s in settings.rag_source_list if allow_private or s.visibility == "public"
    ]
    if allow_private and feedback is not None:
        sources.append(CORRECTIONS_SOURCE)
    text = query.strip()[:MAX_QUERY_CHARS]
    if not sources or not text:
        return []
    try:
        vector = await rag.embedder.embed_query(text)
        hits = await rag.index.search(
            sources, rag.embedder.model, vector, limit=settings.rag_top_k * _OVERFETCH
        )
        chunks: list[RagChunk] = []
        spent = 0
        for hit in hits:  # best first
            if hit.score < settings.rag_min_score or len(chunks) >= settings.rag_top_k:
                break
            visibility = _visibility(hit, settings)
            if visibility == "private" and not allow_private:
                continue
            body = hit.text
            if hit.source == CORRECTIONS_SOURCE:
                body = (await _correction(hit, feedback) if feedback else None) or ""
            if not body.strip():
                continue
            cost = text_tokens(body) + FRAGMENT_OVERHEAD_TOKENS
            if spent + cost > settings.rag_max_tokens:
                continue  # a shorter, less relevant one may still fit
            spent += cost
            chunks.append(
                RagChunk(
                    n=len(chunks) + 1,
                    source=hit.source,
                    visibility=visibility,
                    path=hit.path,
                    heading="Tu corrección" if hit.source == CORRECTIONS_SOURCE else hit.heading,
                    url=hit.url if visibility == "public" else "",
                    score=hit.score,
                    source_version=hit.source_version,
                    text=body,
                )
            )
        return chunks
    except AppError as exc:
        logger.warning("RAG: no fragments for this message (%s)", exc.message)
    except Exception as exc:  # the chat never breaks because of the RAG
        logger.warning("RAG: no fragments for this message (%s)", type(exc).__name__)
    return []
