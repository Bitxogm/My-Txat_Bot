"""The RAG pieces the running backend holds: index lock, Chroma, the lexical indexes (read only),
embedder and corrections sync."""

import asyncio
import logging
from dataclasses import dataclass

import httpx

from app.adapters.ollama.embeddings import OllamaEmbedder
from app.adapters.ollama.provider import build_chat_timeout
from app.adapters.rag.lexical import LexicalReader
from app.adapters.rag.lock import IndexBusyError, IndexLock
from app.core.config import Settings
from app.ports.feedback import FeedbackRepository
from app.ports.vector_index import VectorIndex
from app.rag.corrections import CorrectionsSync, sync_corrections
from app.rag.indexing import IndexReport
from app.rag.visibility import LocalOnlyEmbedder

logger = logging.getLogger(__name__)


@dataclass
class RagRuntime:
    """What the backend keeps open while it runs (``app.state.rag``)."""

    index: VectorIndex
    embedder: OllamaEmbedder
    corrections: CorrectionsSync
    # Opened on first use; a missing or broken file only leaves the search semantic (ADR-028).
    lexical: LexicalReader | None
    # Only opened by a search of a local model (ADR-029).
    lexical_local: LexicalReader | None
    _lock: IndexLock
    _client: httpx.AsyncClient

    async def close(self) -> None:
        """Stop the background sync, close the HTTP client and release the index."""
        await self.corrections.close()
        for reader in (self.lexical, self.lexical_local):
            if reader is not None:
                await reader.close()
        await self._client.aclose()
        self._lock.release()


async def start_rag(settings: Settings, feedback: FeedbackRepository) -> RagRuntime | None:
    """Open the index and start syncing the corrections in the background.

    Never stops the backend from starting: if the index can't be opened the chat goes on
    without RAG and the log says why.

    Args:
        settings: Configuration.
        feedback: Ratings repository (the corrections source).

    Returns:
        The runtime, or None if the RAG is off for this run.
    """
    if not settings.rag_index_dir_is_valid:
        logger.info("RAG off: RAG_INDEX_DIR is not a folder inside the database's folder")
        return None
    lock = IndexLock(settings.rag_index_dir)
    try:
        lock.acquire()
    except IndexBusyError:
        logger.warning("RAG off: the index is in use by another process (rag-index?)")
        return None
    except OSError as exc:
        logger.warning("RAG off: could not lock the index: %s", type(exc).__name__)
        return None
    try:
        # Heavy import (Chroma): only when the RAG is on.
        from app.adapters.rag.chroma import ChromaVectorIndex

        index = await asyncio.to_thread(ChromaVectorIndex, settings.rag_index_dir)
    except Exception as exc:
        lock.release()
        logger.warning("RAG off: could not open the index: %s", type(exc).__name__)
        return None
    client = httpx.AsyncClient(
        base_url=settings.ollama_base_url,
        timeout=build_chat_timeout(
            settings.ollama_timeout_seconds, settings.ollama_chat_read_timeout_seconds
        ),
    )
    embedder = OllamaEmbedder(
        client, settings.rag_embed_model, keep_alive=settings.ollama_keep_alive
    )

    async def run_sync() -> IndexReport:
        # They are never public.
        local_only = LocalOnlyEmbedder(settings, embedder)
        return await sync_corrections(feedback, local_only, index, full=False)

    corrections = CorrectionsSync(run_sync)
    corrections.schedule()  # picks up ratings changed while the backend was down
    logger.info("RAG on: index at %s, embeddings with %s", settings.rag_index_dir, embedder.model)
    lexical_path = settings.rag_lexical_path
    lexical = LexicalReader(lexical_path) if lexical_path is not None else None
    local_path = settings.rag_local_lexical_path
    lexical_local = LexicalReader(local_path) if local_path is not None else None
    return RagRuntime(index, embedder, corrections, lexical, lexical_local, lock, client)
