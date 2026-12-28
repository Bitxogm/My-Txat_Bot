"""The battery's RAG (docs/specs/rag.md, "Batería"): the real index, public sources only.

With ``--private on`` (docs/specs/rag-sources.md, "Batería"), also ``evalfixture``, a writeup
invented for the battery. Never any other source that isn't public: the runs can be repeated, and
no report carries paths or headings of the user's own writeups.

The corrections are never used (they are the user's data and would make a run impossible to
repeat), just as the battery never uses the real memory. The index is opened with the same lock
as ``rag-index``, so ``eval --rag on`` runs with the backend stopped.
"""

import asyncio
from collections.abc import AsyncIterator, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.adapters.ollama.embeddings import OllamaEmbedder
from app.adapters.ollama.provider import build_chat_timeout
from app.adapters.rag.lexical import LexicalIndexError, LexicalReader
from app.adapters.rag.lock import IndexLock
from app.core.config import Settings
from app.domain.rag import RagChunk
from app.ports.vector_index import IndexedFragment, SearchHit, SourceIndexInfo, VectorIndex

# Source name of evals/fixtures/writeups, indexed only to measure.
EVAL_FIXTURE = "evalfixture"


class EvalRagError(Exception):
    """The battery can't use the index (no valid folder, busy, or no public source)."""


class BatteryIndex:
    """The index as a run sees it: only what was indexed as public, and the fixture.

    ``eval_settings`` already leaves out the other sources, but by the current configuration: one
    changed to public and not reindexed yet still has its fragments stored as ``local``, and a
    search with level ``local`` would take them.
    """

    def __init__(self, index: VectorIndex) -> None:
        self._index = index

    async def sources(self) -> list[SourceIndexInfo]:
        """Every source in the index."""
        return await self._index.sources()

    async def search(
        self,
        sources: Sequence[str],
        embed_model: str,
        vector: Sequence[float],
        limit: int,
        *,
        only_paths: Mapping[str, Collection[str]] | None = None,
    ) -> list[SearchHit]:
        """The nearest fragments the battery may use."""
        hits = await self._index.search(
            sources, embed_model, vector, limit=limit, only_paths=only_paths
        )
        return [h for h in hits if _usable(h.source, h.visibility)]

    async def fragments(
        self, source: str, embed_model: str, ids: Sequence[str]
    ) -> list[IndexedFragment]:
        """Those of the given ids the battery may use."""
        found = await self._index.fragments(source, embed_model, ids)
        return [f for f in found if _usable(source, f.visibility)]


def _usable(source: str, visibility: str) -> bool:
    return source == EVAL_FIXTURE or visibility == "public"


@dataclass
class EvalRag:
    """The index, the embedder and the lexical reader the battery searches (a ``RagSearch``)."""

    index: BatteryIndex
    embedder: OllamaEmbedder
    # None: RAG_LEXICAL=false or the lexical index can't be read (semantic only).
    lexical: LexicalReader | None = None
    # Only with --private on, for the fixture (``eval_settings`` leaves out the other sources).
    lexical_local: LexicalReader | None = None


def eval_settings(settings: Settings, *, private: bool) -> Settings:
    """The configuration of a run: the public sources and, with ``private``, the fixture.

    Args:
        settings: Configuration of the app.
        private: Whether the run is ``--private on``.

    Returns:
        A copy without the other sources: a search with level ``local`` can't reach them.
    """
    names = {s.name for s in settings.rag_source_list if s.visibility == "public"}
    return settings.with_rag_sources(names | {EVAL_FIXTURE} if private else names)


@asynccontextmanager
async def open_eval_rag(settings: Settings, *, private: bool = False) -> AsyncIterator[EvalRag]:
    """Open the RAG index for a run of the battery.

    Args:
        settings: Configuration (index folder, embeddings model, sources).
        private: Open the local lexical index too (``--private on``).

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
    lexical_local: LexicalReader | None = None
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
            lexical = await _open_lexical(settings, settings.rag_lexical_path)
            if private:
                lexical_local = await _open_lexical(settings, settings.rag_local_lexical_path)
            yield EvalRag(BatteryIndex(index), embedder, lexical, lexical_local)
    finally:
        for reader in (lexical, lexical_local):
            if reader is not None:
                await reader.close()
        lock.release()


async def fixture_is_indexed(settings: Settings, rag: EvalRag) -> bool:
    """Whether the fixture is configured and in the index.

    Args:
        settings: Configuration.
        rag: The open index.

    Returns:
        False if a question about it could only fail.
    """
    return EVAL_FIXTURE in settings.rag_sources_by_name and any(
        s.source == EVAL_FIXTURE for s in await rag.index.sources()
    )


async def _open_lexical(settings: Settings, path: Path | None) -> LexicalReader | None:
    """The lexical reader, or None if RAG_LEXICAL is off or the file can't be read."""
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
