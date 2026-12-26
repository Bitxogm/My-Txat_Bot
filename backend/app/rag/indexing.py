"""Indexing of RAG folder sources (``app.cli rag-index`` / ``rag-update``, docs/specs/rag.md).

Reads a source folder (adapters/rag/files.py), splits each file (domain/rag.py), embeds the
fragments through the Embedder port and writes them to the VectorIndex port. A full index
rebuilds the source aside and swaps it in at the end; an update only touches the files whose
hash changed and removes the ones that are gone.

Public sources also go to the lexical index (FTS5, ADR-028) in the same pass, with the same
fragments and ids, and both record the source's commit. An update whose lexical part is missing
or at another commit than Chroma's rebuilds that part from every file (no embeddings needed).

Local sources (ADR-029) leave no trace of what is deleted or edited out: an update that finds any
change rebuilds the whole source and compacts Chroma, whose log keeps every write otherwise (the
same reason as the corrections, rag/corrections.py), and their lexical index is always built anew
by :func:`rebuild_local_lexical`.
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path

from app.adapters.rag.files import (
    MarkdownFile,
    RagSourceError,
    iter_source_files,
    read_regular_file,
    resolve_source_dir,
)
from app.adapters.rag.lexical import (
    LexicalBatch,
    LexicalWriter,
    remove_index,
    replace_index,
)
from app.core.config import RagSourceConfig
from app.domain.rag import chunk_markdown, public_url
from app.ports.embeddings import Embedder, EmbeddingDocument
from app.ports.vector_index import IndexedFragment, VectorIndex

# Fragments embedded and written per step: bounds memory and paces the progress lines.
STEP_FRAGMENTS = 256
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
# Chroma's version of a source while an update is half done (never a commit or ""): if the
# update dies, it no longer matches the lexical index, so the next update rebuilds that part.
_PENDING = "pending"
# In front of the version of a local source, once its rebuild is also compacted. Without it (it
# was private or public until now, or the run died halfway) an update rebuilds the source.
_LOCAL_CLEAN = "local:"

Progress = Callable[[str], None]


@dataclass(frozen=True)
class IndexReport:
    """What an indexing run did to one source.

    Attributes:
        source: Source name.
        full: True for a full rebuild (rag-index or a source not indexed yet).
        files: Markdown files in the folder.
        changed: Files (re)indexed.
        removed: Files no longer in the folder, removed from the index.
        fragments: Fragments written.
        seconds: Wall time.
        source_version: Commit of the source's git clone, or "" if it isn't one.
    """

    source: str
    full: bool
    files: int
    changed: int
    removed: int
    fragments: int
    seconds: float
    source_version: str


def source_version(folder: Path, sources_dir: Path) -> str:
    """Commit the source folder is checked out at: the detached ``HEAD`` of the git clone that
    contains it (searched up to the sources directory, never above). "" if there is none.

    Args:
        folder: Resolved source folder.
        sources_dir: Resolved RAG_SOURCES_DIR.

    Returns:
        The 40-hex commit, or "" (not a clone, or a branch checkout instead of a pinned commit).
    """
    current = folder
    while current.is_relative_to(sources_dir) and current != sources_dir:
        head = read_regular_file(current / ".git" / "HEAD", max_bytes=256)
        if head is not None:
            text = head.decode("ascii", errors="replace").strip()
            return text if _COMMIT.fullmatch(text) else ""
        current = current.parent
    return ""


def _fragments(source: RagSourceConfig, file: MarkdownFile, version: str) -> list[IndexedFragment]:
    url = public_url(source.url_template, file.path) or ""
    return [
        IndexedFragment(
            id=f"{file.path}#{chunk.ordinal}",
            text=chunk.text,
            vector=[],
            path=file.path,
            heading=chunk.heading,
            url=url,
            visibility=source.visibility,
            file_sha256=file.sha256,
            source_version=version,
        )
        for chunk in chunk_markdown(
            file.text, source=source.name, path=file.path, clean=source.format == "markdown"
        )
    ]


async def _embedded(
    embedder: Embedder, fragments: Sequence[IndexedFragment]
) -> list[IndexedFragment]:
    vectors = await embedder.embed_documents(
        [EmbeddingDocument(text=f.text, title=f.heading) for f in fragments]
    )
    return [
        IndexedFragment(**{**f.__dict__, "vector": vector})
        for f, vector in zip(fragments, vectors, strict=True)
    ]


class _Pacer:
    """Prints a progress line every STEP_FRAGMENTS fragments (files, fragments, rate)."""

    def __init__(self, source: str, total_files: int, progress: Progress) -> None:
        self._source = source
        self._total = total_files
        self._progress = progress
        self._started = time.monotonic()

    def report(self, files: int, fragments: int) -> None:
        elapsed = max(time.monotonic() - self._started, 1e-6)
        self._progress(
            f"  {self._source}: {files}/{self._total} ficheros, {fragments} fragmentos,"
            f" {fragments / elapsed:.1f} fragmentos/s"
        )


async def _write_in_steps(
    files: Sequence[MarkdownFile],
    source: RagSourceConfig,
    version: str,
    embedder: Embedder,
    write: Callable[[Sequence[IndexedFragment]], Awaitable[None]],
    pacer: _Pacer,
) -> int:
    pending: list[IndexedFragment] = []
    written = 0

    async def flush() -> None:
        nonlocal pending, written
        if pending:
            await write(await _embedded(embedder, pending))
            written += len(pending)
            pending = []

    for done, file in enumerate(files, start=1):
        pending.extend(_fragments(source, file, version))
        if len(pending) >= STEP_FRAGMENTS:
            await flush()
            pacer.report(done, written)
    await flush()
    pacer.report(len(files), written)
    return written


async def index_source(
    source: RagSourceConfig,
    sources_dir: str | Path,
    embedder: Embedder,
    index: VectorIndex,
    *,
    full: bool,
    progress: Progress,
    lexical: LexicalWriter | None = None,
) -> IndexReport:
    """Index one folder source, fully or incrementally.

    Args:
        source: The source's configuration.
        sources_dir: RAG_SOURCES_DIR.
        embedder: Embeddings model.
        index: Vector index.
        full: Rebuild from scratch (rag-index). False (rag-update) only reindexes changed
            files; a source not indexed yet is rebuilt in full anyway.
        progress: Receives the progress lines.
        lexical: Lexical index to write too; only used if the source is public.

    Returns:
        What was done.

    Raises:
        RagSourceError: The folder is missing or outside RAG_SOURCES_DIR.
        IndexModelMismatchError: An update over a source indexed with another model.
        ModelUnavailableError, ModelNotFoundError: From the embeddings model.
        LexicalIndexError: The lexical index can't be written (Chroma is left as it was).
    """
    started = time.monotonic()
    root = await asyncio.to_thread(lambda: Path(sources_dir).resolve(strict=True))
    folder = await asyncio.to_thread(resolve_source_dir, root, source.path)
    files = await asyncio.to_thread(lambda: list(iter_source_files(folder, source.format)))
    version = await asyncio.to_thread(source_version, folder, root)
    pacer = _Pacer(source.name, len(files), progress)
    if source.visibility != "public":
        lexical = None

    stored = {} if full else await index.file_hashes(source.name)
    current = {f.path: f.sha256 for f in files}
    local = source.visibility == "local"
    if local and stored and stored == current:
        versions = {s.source: s.source_version for s in await index.sources()}
        if versions.get(source.name) != _LOCAL_CLEAN + version:
            full = True
    if full or not stored or (local and stored != current):
        gone = len(set(stored) - set(current))
        async with AsyncExitStack() as stack:
            rebuild = await stack.enter_async_context(
                index.rebuild_source(source.name, embedder.model, _PENDING if local else version)
            )
            batch = (
                await stack.enter_async_context(lexical.rebuild_source(source.name, version))
                if lexical is not None
                else None
            )
            written = await _write_in_steps(
                files, source, version, embedder, _both(rebuild.add, batch), pacer
            )
        if local:
            await index.compact()
            await index.set_source_version(source.name, _LOCAL_CLEAN + version)
        return IndexReport(
            source.name, True, len(files), len(files), gone, written,
            time.monotonic() - started, version,
        )  # fmt: skip

    changed = [f for f in files if stored.get(f.path) != f.sha256]
    removed = sorted(set(stored) - set(current))
    lexical_full = lexical is not None and await _lexical_behind(source.name, index, lexical)

    async def upsert(fragments: Sequence[IndexedFragment]) -> None:
        await index.upsert(source.name, embedder.model, fragments)

    if changed or removed:
        await index.set_source_version(source.name, _PENDING)
    async with AsyncExitStack() as stack:
        batch = None
        if lexical is not None:
            batch = await stack.enter_async_context(
                lexical.rebuild_source(source.name, version)
                if lexical_full
                else lexical.update_source(source.name, version)
            )
            if lexical_full:
                unchanged = [f for f in files if stored.get(f.path) == f.sha256]
                for file in unchanged:
                    await batch.add(_fragments(source, file, version))
            else:
                await batch.delete_paths([f.path for f in changed] + removed)
        await index.delete_paths(source.name, [f.path for f in changed] + removed)
        written = await _write_in_steps(
            changed, source, version, embedder, _both(upsert, batch), pacer
        )
        if not local:
            await index.set_source_version(source.name, version)
    return IndexReport(
        source.name, False, len(files), len(changed), len(removed), written,
        time.monotonic() - started, version,
    )  # fmt: skip


async def rebuild_local_lexical(
    sources: Sequence[RagSourceConfig], sources_dir: str | Path, path: Path, index: VectorIndex
) -> list[str]:
    """Build the lexical index of the local sources from scratch, from their files (no
    embeddings), and swap it in. Without local sources the file is deleted.

    Args:
        sources: Every configured source; only the local ones are used.
        sources_dir: RAG_SOURCES_DIR.
        path: ``Settings.rag_local_lexical_path``.
        index: Vector index: only sources it holds are included.

    Returns:
        The sources left out because their folder can't be read.

    Raises:
        LexicalIndexError: The index can't be written; the previous one stays.
    """
    indexed = {s.source: s.source_version for s in await index.sources()}
    local = [s for s in sources if s.visibility == "local" and s.name in indexed]
    if not local:
        await remove_index(path)
        return []
    skipped: list[str] = []
    root = await asyncio.to_thread(lambda: Path(sources_dir).resolve(strict=True))
    async with replace_index(path) as writer:
        for source in local:
            try:
                files = await asyncio.to_thread(_read_files, root, source)
            except RagSourceError:
                skipped.append(source.name)
                continue
            version = indexed[source.name]
            async with writer.rebuild_source(source.name, version) as batch:
                for file in files:
                    await batch.add(_fragments(source, file, version))
    return skipped


def _read_files(root: Path, source: RagSourceConfig) -> list[MarkdownFile]:
    return list(iter_source_files(resolve_source_dir(root, source.path), source.format))


def _both(
    write: Callable[[Sequence[IndexedFragment]], Awaitable[None]], batch: LexicalBatch | None
) -> Callable[[Sequence[IndexedFragment]], Awaitable[None]]:
    if batch is None:
        return write

    async def both(fragments: Sequence[IndexedFragment]) -> None:
        await write(fragments)
        await batch.add(fragments)

    return both


async def _lexical_behind(source: str, index: VectorIndex, lexical: LexicalWriter) -> bool:
    """Whether the lexical part of a source is missing or at another commit than Chroma's."""
    chroma = {s.source: s.source_version for s in await index.sources()}
    versions = await lexical.versions()
    return source not in versions or versions[source] != chroma.get(source)
