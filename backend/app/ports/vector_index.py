"""Port for the RAG vector index (ADR-027): one collection of fragments per source."""

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

from app.domain.rag import Visibility


class IndexModelMismatchError(Exception):
    """A source was indexed with another embeddings model: it must be rebuilt (rag-index)."""


@dataclass(frozen=True)
class IndexedFragment:
    """A fragment stored in the index, with its vector.

    Attributes:
        id: Unique within its source (e.g. ``"net/ftp.md#3"``).
        text: Fragment text.
        vector: Normalized embedding of the text.
        path: Relative path of its file (or the correction id) inside the source.
        heading: Heading path.
        url: Public URL, or "" if none.
        visibility: Visibility when indexed. Retrieval also checks the current configuration
            and keeps the most restrictive of both.
        file_sha256: Hash of the file it came from, for incremental updates.
        source_version: Commit of the source, or ``updated_at`` of a correction.
    """

    id: str
    text: str
    vector: list[float]
    path: str
    heading: str
    url: str
    visibility: Visibility
    file_sha256: str
    source_version: str


@dataclass(frozen=True)
class SearchHit:
    """A fragment found by a search.

    Attributes:
        source: Source name.
        fragment_id: Its id in the source.
        text: Fragment text.
        path: Relative path of its file.
        heading: Heading path.
        url: Public URL, or "".
        visibility: Visibility stored in the index.
        source_version: Commit or ``updated_at`` it was indexed from.
        score: Cosine similarity with the question, from -1 to 1.
    """

    source: str
    fragment_id: str
    text: str
    path: str
    heading: str
    url: str
    visibility: Visibility
    source_version: str
    score: float


@dataclass(frozen=True)
class SourceIndexInfo:
    """What the index holds for a source.

    Attributes:
        source: Source name.
        embed_model: Embeddings model its vectors were made with.
        fragments: Number of fragments.
        source_version: Commit the source was last indexed at ("" if unknown or indexed before
            it was recorded). The lexical index records the same one (ADR-028).
    """

    source: str
    embed_model: str
    fragments: int
    source_version: str = ""


class SourceRebuild(Protocol):
    """A source being rebuilt: fragments are added in batches and only replace the current
    collection when the rebuild finishes without errors."""

    async def add(self, fragments: Sequence[IndexedFragment]) -> None:
        """Write a batch of fragments to the collection being built."""
        ...


class VectorIndex(Protocol):
    """Contract of the vector store. One collection per source, tagged with the embeddings
    model: a source indexed with another model is never searched (its vectors aren't
    comparable) until it is indexed again.
    """

    async def sources(self) -> list[SourceIndexInfo]:
        """Sources in the index, with their model and size."""
        ...

    def rebuild_source(
        self, source: str, embed_model: str, source_version: str = ""
    ) -> AbstractAsyncContextManager[SourceRebuild]:
        """Rebuild a source from scratch, in batches (a big source doesn't fit in memory at
        once). Written aside and swapped in when the ``async with`` block ends without errors;
        on an error the partial copy is deleted and the previous collection stays as it was.
        The collection records `source_version` (the source's commit)."""
        ...

    async def set_source_version(self, source: str, source_version: str) -> None:
        """Record the commit a source is now indexed at (after ``rag-update``); nothing if the
        source isn't in the index."""
        ...

    async def replace_source(
        self, source: str, embed_model: str, fragments: Sequence[IndexedFragment]
    ) -> None:
        """Rebuild a source from scratch in one go (``rebuild_source`` with a single batch)."""
        ...

    async def compact(self) -> None:
        """Rewrite the index's storage so rows already deleted leave no trace in free pages."""
        ...

    async def drop_sources_except(self, keep: Collection[str]) -> list[str]:
        """Delete the collections of sources not in `keep` (compact() afterwards leaves no trace
        of them). Returns their names."""
        ...

    async def drop_leftovers(self) -> list[str]:
        """Delete the temporary collections of rebuilds that died halfway (they may hold
        private fragments of a source no longer configured). Returns their source names."""
        ...

    async def upsert(
        self, source: str, embed_model: str, fragments: Sequence[IndexedFragment]
    ) -> None:
        """Add or replace fragments of a source (created if missing). Refuses a source
        indexed with another model (raise IndexModelMismatchError)."""
        ...

    async def delete_paths(self, source: str, paths: Sequence[str]) -> None:
        """Remove every fragment of these paths from a source; unknown paths are ignored."""
        ...

    async def file_hashes(self, source: str) -> dict[str, str]:
        """``{path: file_sha256}`` of a source, to find what changed; empty if missing."""
        ...

    async def search(
        self,
        sources: Sequence[str],
        embed_model: str,
        vector: Sequence[float],
        limit: int,
        *,
        only_paths: Mapping[str, Collection[str]] | None = None,
    ) -> list[SearchHit]:
        """Most similar fragments across sources, best first, up to `limit`. Sources missing
        or indexed with another model are skipped. Of a source in `only_paths`, only those
        paths are searched (none if it is empty)."""
        ...

    async def fragments(
        self, source: str, embed_model: str, ids: Sequence[str]
    ) -> list[IndexedFragment]:
        """Stored fragments of a source by id, with their vectors (the hybrid search scores the
        ones only the lexical half found). Unknown ids are skipped; nothing if the source is
        missing or indexed with another model."""
        ...
