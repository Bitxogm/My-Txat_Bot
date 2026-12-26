"""The battery's RAG (docs/specs/rag.md, "Batería"): the real index, public sources only.

The corrections are never used (they are the user's data and would make a run impossible to
repeat), just as the battery never uses the real memory. The index is opened with the same lock
as ``rag-index``, so ``eval --rag on`` runs with the backend stopped.
"""

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx

from app.adapters.ollama.embeddings import OllamaEmbedder
from app.adapters.ollama.provider import build_chat_timeout
from app.adapters.rag.lexical import LexicalIndexError, LexicalReader
from app.adapters.rag.lock import IndexLock
from app.core.config import Settings
from app.domain.rag import RagChunk
from app.ports.vector_index import VectorIndex


class EvalRagError(Exception):
    """The battery can't use the index (no valid folder, busy, or no public source)."""


@dataclass
class EvalRag:
    """The index, the embedder and the lexical reader the battery searches (a ``RagSearch``)."""

    index: VectorIndex
    embedder: OllamaEmbedder
    # None: RAG_LEXICAL=false or the lexical index can't be read (semantic only).
    lexical: LexicalReader | None = None
    # The battery only uses public sources: the local index is never opened.
    lexical_local: LexicalReader | None = None


@asynccontextmanager
async def open_eval_rag(settings: Settings) -> AsyncIterator[EvalRag]:
    """Open the RAG index for a run of the battery.

    Args:
        settings: Configuration (index folder, embeddings model, sources).

    Yields:
        The index, the embedder and, if RAG_LEXICAL is on and its file can be read, the lexical
        index (the hybrid search of docs/specs/rag-hybrid.md).

    Raises:
        EvalRagError: The index folder is not valid or there is no public source.
        IndexBusyError: The backend (or rag-index) holds the index.
    """
    if not settings.rag_index_dir_is_valid:
        raise EvalRagError("RAG_INDEX_DIR no es una carpeta dentro de la de la base de datos.")
    if not any(s.visibility == "public" for s in settings.rag_source_list):
        raise EvalRagError(
            "La batería solo usa fuentes públicas y no hay ninguna"
            " (RAG_SOURCE_<NOMBRE>_VISIBILITY=public)."
        )
    lock = IndexLock(settings.rag_index_dir)
    lock.acquire()
    lexical: LexicalReader | None = None
    try:
        # Heavy import (Chroma): only with --rag on.
        from app.adapters.rag.chroma import ChromaVectorIndex

        index = await asyncio.to_thread(ChromaVectorIndex, settings.rag_index_dir)
        async with httpx.AsyncClient(
            base_url=settings.ollama_base_url,
            timeout=build_chat_timeout(
                settings.ollama_timeout_seconds, settings.ollama_chat_read_timeout_seconds
            ),
        ) as client:
            embedder = OllamaEmbedder(
                client, settings.rag_embed_model, keep_alive=settings.ollama_keep_alive
            )
            lexical = await _open_lexical(settings)
            yield EvalRag(index, embedder, lexical)
    finally:
        if lexical is not None:
            await lexical.close()
        lock.release()


async def _open_lexical(settings: Settings) -> LexicalReader | None:
    """The lexical reader, or None if RAG_LEXICAL is off or the file can't be read."""
    path = settings.rag_lexical_path
    if not settings.rag_lexical or path is None:
        return None
    reader = LexicalReader(path)
    try:
        await reader.versions()
    except LexicalIndexError:
        await reader.close()
        return None
    return reader


def rag_label(settings: Settings, chunks: Iterable[RagChunk], *, lexical: bool) -> str:
    """What the report says about the RAG of a run: model, threshold, whether the lexical half
    was used and each source's commit.

    Args:
        settings: Configuration.
        chunks: Every fragment used in the run (the commits come from them).
        lexical: Whether the run had the lexical index.

    Returns:
        E.g. "on (embeddinggemma:300m, umbral 0.30, léxico on, hacktricks@1a2b3c4)".
    """
    versions = sorted({f"{c.source}@{c.source_version[:12]}" for c in chunks})
    parts = [
        settings.rag_embed_model,
        f"umbral {settings.rag_min_score:.2f}",
        f"léxico {'on' if lexical else 'off'}",
        *versions,
    ]
    return f"on ({', '.join(parts)})"
