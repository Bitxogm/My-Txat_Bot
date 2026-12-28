"""VectorIndex over ChromaDB embedded in the backend process (ADR-027).

Chroma persists to ``data/rag/chroma`` (inside ``data/``, so it is in the backups). Its client
is synchronous: every call runs in a worker thread, one at a time (a lock), so the event loop
never blocks and concurrent writes can't interleave.

Network: Chroma must never reach the internet. Telemetry is off, and collections are created
with ``embedding_function=None`` and always given vectors computed by the backend through
Ollama; Chroma's default embedding function would download an ONNX model.
"""

import asyncio
import logging
import re
import sqlite3
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from collections.abc import Collection as Names
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any, TypeVar, cast

import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection
from chromadb.config import Settings as ChromaSettings

from app.domain.rag import strictest
from app.ports.vector_index import (
    IndexedFragment,
    IndexModelMismatchError,
    SearchHit,
    SourceIndexInfo,
    Visibility,
)

logger = logging.getLogger(__name__)

_PREFIX = "rag-"
_TEMPORARY_SUFFIX = "-rebuild"
_MODEL_KEY = "embed_model"
_VERSION_KEY = "source_version"
# Chroma caps how many records one add() takes; stay well under it.
_WRITE_BATCH = 1000

T = TypeVar("T")

# Same rule as RAG_SOURCES names (letters and digits): no "-", so a source can never be named
# like another one's temporary collection ("rag-x-rebuild").
_SOURCE_NAME = re.compile(r"^[a-z0-9]{1,40}$")
_POSTHOG = "chromadb.telemetry.product.posthog.Posthog"


def _sql_text(value: str) -> str:
    """A SQL string literal (PRAGMA values can't be bound as parameters)."""
    return "'" + value.replace("'", "''") + "'"


def _collection_name(source: str) -> str:
    if not _SOURCE_NAME.fullmatch(source):
        raise ValueError(f"Nombre de fuente no válido para el índice: {source!r}")
    return f"{_PREFIX}{source}"


def _metadata(fragment: IndexedFragment) -> dict[str, str]:
    return {
        "path": fragment.path,
        "heading": fragment.heading,
        "url": fragment.url,
        "visibility": fragment.visibility,
        "file_sha256": fragment.file_sha256,
        "source_version": fragment.source_version,
    }


def _visibility(value: object) -> Visibility:
    # Anything unexpected in the stored metadata is local (never sent out).
    return strictest(str(value))


class ChromaVectorIndex:
    """VectorIndex implementation backed by an embedded, persistent ChromaDB."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).resolve()
        self._path.mkdir(parents=True, exist_ok=True)
        self._client: ClientAPI = chromadb.PersistentClient(
            path=str(self._path),
            # Chroma's settings also read CHROMA_* variables and a .env in the working directory
            # (backend/.env here): fixed explicitly, so nothing there can turn on the OTLP
            # exporter or load another telemetry class.
            settings=ChromaSettings(
                _env_file=None,  # type: ignore[call-arg]
                anonymized_telemetry=False,
                allow_reset=False,
                chroma_otel_collection_endpoint="",
                chroma_otel_collection_headers={},
                chroma_product_telemetry_impl=_POSTHOG,
                chroma_telemetry_impl=_POSTHOG,
            ),
        )
        self._lock = asyncio.Lock()

    async def _run(self, work: Callable[[], T]) -> T:
        async with self._lock:
            return await asyncio.to_thread(work)

    def _create(self, name: str, embed_model: str, source_version: str = "") -> Collection:
        return self._client.create_collection(
            name,
            embedding_function=None,
            metadata={_MODEL_KEY: embed_model, _VERSION_KEY: source_version},
            configuration={"hnsw": {"space": "cosine"}},
        )

    def _existing(self, source: str) -> Collection | None:
        name = _collection_name(source)
        if name not in {c.name for c in self._client.list_collections()}:
            return None
        return self._client.get_collection(name, embedding_function=None)

    @staticmethod
    def _write(collection: Collection, fragments: Sequence[IndexedFragment]) -> None:
        for start in range(0, len(fragments), _WRITE_BATCH):
            batch = fragments[start : start + _WRITE_BATCH]
            collection.upsert(
                ids=[f.id for f in batch],
                embeddings=cast(Any, [f.vector for f in batch]),
                documents=[f.text for f in batch],
                metadatas=cast(Any, [_metadata(f) for f in batch]),
            )

    async def sources(self) -> list[SourceIndexInfo]:
        def work() -> list[SourceIndexInfo]:
            found: list[SourceIndexInfo] = []
            for collection in self._client.list_collections():
                name = collection.name
                if not name.startswith(_PREFIX) or name.endswith(_TEMPORARY_SUFFIX):
                    continue
                metadata = collection.metadata or {}
                found.append(
                    SourceIndexInfo(
                        source=name.removeprefix(_PREFIX),
                        embed_model=str(metadata.get(_MODEL_KEY, "")),
                        fragments=collection.count(),
                        source_version=str(metadata.get(_VERSION_KEY, "")),
                    )
                )
            return sorted(found, key=lambda info: info.source)

        return await self._run(work)

    @asynccontextmanager
    async def rebuild_source(
        self, source: str, embed_model: str, source_version: str = ""
    ) -> AsyncIterator["_ChromaRebuild"]:
        name = _collection_name(source)
        temporary = name + _TEMPORARY_SUFFIX

        def start() -> Collection:
            if temporary in {c.name for c in self._client.list_collections()}:
                self._client.delete_collection(temporary)  # left by a rebuild that died
            return self._create(temporary, embed_model, source_version)

        collection = await self._run(start)
        rebuild = _ChromaRebuild(self, collection)
        try:
            yield rebuild
        except BaseException:
            await self._run(lambda: self._client.delete_collection(temporary))
            raise

        def swap() -> None:
            # Only renames from here: the old collection goes only once the new one is
            # complete. A search in between finds nothing and answers without RAG.
            if name in {c.name for c in self._client.list_collections()}:
                self._client.delete_collection(name)
            collection.modify(name=name)

        await self._run(swap)
        logger.info("RAG index: source %s rebuilt (%d fragments)", source, rebuild.written)

    async def replace_source(
        self, source: str, embed_model: str, fragments: Sequence[IndexedFragment]
    ) -> None:
        async with self.rebuild_source(source, embed_model) as rebuild:
            await rebuild.add(fragments)

    async def set_source_version(self, source: str, source_version: str) -> None:
        def work() -> None:
            collection = self._existing(source)
            if collection is None:
                return
            # modify() replaces the whole metadata: keep the model.
            metadata = dict(collection.metadata or {})
            if metadata.get(_VERSION_KEY) != source_version:
                metadata[_VERSION_KEY] = source_version
                collection.modify(metadata=metadata)

        await self._run(work)

    async def compact(self) -> None:
        def work() -> None:
            # Own connection to Chroma's SQLite (it works with Chroma's client open). The temporary
            # copy goes next to the index: /tmp is a 128 MB tmpfs in the container and the file
            # is bigger with HackTricks.
            with closing(sqlite3.connect(self._path / "chroma.sqlite3", timeout=30)) as db:
                db.execute("PRAGMA temp_store_directory = " + _sql_text(str(self._path)))
                db.execute("VACUUM")

        await self._run(work)

    async def drop_sources_except(self, keep: Names[str]) -> list[str]:
        def work() -> list[str]:
            names = {c.name for c in self._client.list_collections()}
            # Only compared: a mistaken name of RAG_SOURCES may be here, so it isn't validated.
            kept = {_PREFIX + source for source in keep}
            stale = sorted(
                n
                for n in names - kept
                if n.startswith(_PREFIX) and not n.endswith(_TEMPORARY_SUFFIX)
            )
            for name in stale:
                self._client.delete_collection(name)
            return [n.removeprefix(_PREFIX) for n in stale]

        return await self._run(work)

    async def drop_leftovers(self) -> list[str]:
        def work() -> list[str]:
            dropped: list[str] = []
            for collection in self._client.list_collections():
                name = collection.name
                if name.startswith(_PREFIX) and name.endswith(_TEMPORARY_SUFFIX):
                    self._client.delete_collection(name)
                    dropped.append(name.removeprefix(_PREFIX).removesuffix(_TEMPORARY_SUFFIX))
            return dropped

        dropped = await self._run(work)
        if dropped:
            logger.warning("RAG index: dropped unfinished rebuilds of %s", ", ".join(dropped))
        return dropped

    async def upsert(
        self, source: str, embed_model: str, fragments: Sequence[IndexedFragment]
    ) -> None:
        def work() -> None:
            collection = self._existing(source)
            if collection is None:
                collection = self._create(_collection_name(source), embed_model)
            elif (collection.metadata or {}).get(_MODEL_KEY) != embed_model:
                raise IndexModelMismatchError(source)
            self._write(collection, fragments)

        await self._run(work)

    async def delete_paths(self, source: str, paths: Sequence[str]) -> None:
        if not paths:
            return

        def work() -> None:
            collection = self._existing(source)
            if collection is None:
                return
            for start in range(0, len(paths), _WRITE_BATCH):
                collection.delete(
                    where={"path": {"$in": list(paths[start : start + _WRITE_BATCH])}}
                )

        await self._run(work)

    async def file_hashes(self, source: str) -> dict[str, str]:
        def work() -> dict[str, str]:
            collection = self._existing(source)
            if collection is None:
                return {}
            stored = collection.get(include=cast(Any, ["metadatas"]))
            hashes: dict[str, str] = {}
            for metadata in stored.get("metadatas") or []:
                if metadata:
                    hashes[str(metadata.get("path", ""))] = str(metadata.get("file_sha256", ""))
            return hashes

        return await self._run(work)

    async def search(
        self,
        sources: Sequence[str],
        embed_model: str,
        vector: Sequence[float],
        limit: int,
        *,
        only_paths: Mapping[str, Names[str]] | None = None,
    ) -> list[SearchHit]:
        if limit < 1 or not sources:
            return []

        def work() -> list[SearchHit]:
            hits: list[SearchHit] = []
            for source in dict.fromkeys(sources):
                paths = None if only_paths is None else only_paths.get(source)
                if paths is not None and not paths:
                    continue
                collection = self._existing(source)
                if collection is None:
                    continue
                if (collection.metadata or {}).get(_MODEL_KEY) != embed_model:
                    logger.warning(
                        "RAG index: source %s was indexed with another model; run rag-index",
                        source,
                    )
                    continue
                count = collection.count()
                if count == 0:
                    continue
                result = collection.query(
                    query_embeddings=cast(Any, [list(vector)]),
                    n_results=min(limit, count),
                    where=None if paths is None else cast(Any, {"path": {"$in": list(paths)}}),
                    include=cast(Any, ["documents", "metadatas", "distances"]),
                )
                hits.extend(_hits(source, result))
            hits.sort(key=lambda hit: hit.score, reverse=True)
            return hits[:limit]

        return await self._run(work)

    async def fragments(
        self, source: str, embed_model: str, ids: Sequence[str]
    ) -> list[IndexedFragment]:
        if not ids:
            return []

        def work() -> list[IndexedFragment]:
            collection = self._existing(source)
            if collection is None or (collection.metadata or {}).get(_MODEL_KEY) != embed_model:
                return []
            stored = collection.get(
                ids=list(dict.fromkeys(ids)),
                include=cast(Any, ["documents", "metadatas", "embeddings"]),
            )
            found: list[IndexedFragment] = []
            embeddings = stored.get("embeddings")
            for position, fragment_id in enumerate(stored.get("ids") or []):
                meta = (stored.get("metadatas") or [])[position] or {}
                found.append(
                    IndexedFragment(
                        id=str(fragment_id),
                        text=str((stored.get("documents") or [])[position] or ""),
                        vector=[float(x) for x in embeddings[position]]
                        if embeddings is not None
                        else [],
                        path=str(meta.get("path", "")),
                        heading=str(meta.get("heading", "")),
                        url=str(meta.get("url", "")),
                        visibility=_visibility(meta.get("visibility")),
                        file_sha256=str(meta.get("file_sha256", "")),
                        source_version=str(meta.get("source_version", "")),
                    )
                )
            return found

        return await self._run(work)


class _ChromaRebuild:
    """SourceRebuild over the temporary collection of a ChromaVectorIndex."""

    def __init__(self, index: ChromaVectorIndex, collection: Collection) -> None:
        self._index = index
        self._collection = collection
        self.written = 0

    async def add(self, fragments: Sequence[IndexedFragment]) -> None:
        await self._index._run(lambda: ChromaVectorIndex._write(self._collection, fragments))
        self.written += len(fragments)


def _hits(source: str, result: Any) -> list[SearchHit]:
    ids = (result.get("ids") or [[]])[0]
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    hits: list[SearchHit] = []
    for fragment_id, text, metadata, distance in zip(
        ids, documents, metadatas, distances, strict=True
    ):
        meta = metadata or {}
        hits.append(
            SearchHit(
                source=source,
                fragment_id=str(fragment_id),
                text=str(text or ""),
                path=str(meta.get("path", "")),
                heading=str(meta.get("heading", "")),
                url=str(meta.get("url", "")),
                visibility=_visibility(meta.get("visibility")),
                source_version=str(meta.get("source_version", "")),
                # Cosine distance = 1 - cosine similarity.
                score=1.0 - float(distance),
            )
        )
    return hits
