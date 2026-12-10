import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.adapters.rag.chroma import ChromaVectorIndex
from app.ports.vector_index import IndexedFragment, IndexModelMismatchError, VectorIndex

MODEL = "embeddinggemma:300m"


def fragment(path: str, n: int, vector: list[float], **kw: str) -> IndexedFragment:
    return IndexedFragment(
        id=f"{path}#{n}",
        text=kw.get("text", f"texto {path} {n}"),
        vector=vector,
        path=path,
        heading=kw.get("heading", "H"),
        url=kw.get("url", ""),
        visibility="public" if kw.get("visibility") == "public" else "private",
        file_sha256=kw.get("sha", "s1"),
        source_version=kw.get("version", "c1"),
    )


@pytest.fixture
def index(tmp_path: Path) -> ChromaVectorIndex:
    return ChromaVectorIndex(tmp_path / "chroma")


def test_is_a_vector_index(index: ChromaVectorIndex) -> None:
    assert isinstance(index, ChromaVectorIndex)
    _: VectorIndex = index


async def test_replace_and_search_returns_cosine_scores(index: ChromaVectorIndex) -> None:
    await index.replace_source(
        "hacktricks",
        MODEL,
        [
            fragment("ftp.md", 0, [1.0, 0.0], visibility="public", url="https://x.test/ftp"),
            fragment("redis.md", 0, [0.6, 0.8], visibility="public"),
        ],
    )

    hits = await index.search(["hacktricks"], MODEL, [1.0, 0.0], limit=5)

    assert [h.fragment_id for h in hits] == ["ftp.md#0", "redis.md#0"]
    assert hits[0].score == pytest.approx(1.0)
    assert hits[1].score == pytest.approx(0.6)
    assert (hits[0].source, hits[0].url, hits[0].visibility) == (
        "hacktricks",
        "https://x.test/ftp",
        "public",
    )


async def test_search_merges_sources_and_limits(index: ChromaVectorIndex) -> None:
    await index.replace_source("a", MODEL, [fragment("1.md", 0, [1.0, 0.0])])
    await index.replace_source("b", MODEL, [fragment("2.md", 0, [0.8, 0.6])])

    hits = await index.search(["a", "b", "missing"], MODEL, [0.8, 0.6], limit=1)

    assert [(h.source, h.path) for h in hits] == [("b", "2.md")]


async def test_replace_swaps_the_whole_source(index: ChromaVectorIndex) -> None:
    await index.replace_source("a", MODEL, [fragment("old.md", 0, [1.0, 0.0])])
    await index.replace_source("a", MODEL, [fragment("new.md", 0, [1.0, 0.0])])

    assert await index.file_hashes("a") == {"new.md": "s1"}
    assert [(i.source, i.fragments) for i in await index.sources()] == [("a", 1)]


async def test_failed_rebuild_keeps_the_previous_collection(index: ChromaVectorIndex) -> None:
    await index.replace_source("a", MODEL, [fragment("old.md", 0, [1.0, 0.0])])

    with pytest.raises(Exception):  # noqa: B017 - Chroma's own error for mixed dimensions
        await index.replace_source(
            "a", MODEL, [fragment("x.md", 0, [1.0, 0.0]), fragment("y.md", 0, [1.0, 0.0, 0.0])]
        )

    assert await index.file_hashes("a") == {"old.md": "s1"}
    assert [i.source for i in await index.sources()] == ["a"]


async def test_upsert_and_delete_paths(index: ChromaVectorIndex) -> None:
    await index.upsert(
        "notes", MODEL, [fragment("a.md", 0, [1.0, 0.0]), fragment("b.md", 0, [0.0, 1.0])]
    )
    await index.upsert("notes", MODEL, [fragment("a.md", 0, [1.0, 0.0], sha="s2")])
    await index.delete_paths("notes", ["b.md", "unknown.md"])

    assert await index.file_hashes("notes") == {"a.md": "s2"}


async def test_other_model_is_refused_and_not_searched(index: ChromaVectorIndex) -> None:
    await index.replace_source("a", "other-model", [fragment("1.md", 0, [1.0, 0.0])])

    with pytest.raises(IndexModelMismatchError):
        await index.upsert("a", MODEL, [fragment("2.md", 0, [1.0, 0.0])])
    assert await index.search(["a"], MODEL, [1.0, 0.0], limit=5) == []
    assert [(i.source, i.embed_model) for i in await index.sources()] == [("a", "other-model")]


async def test_empty_and_missing_sources(index: ChromaVectorIndex) -> None:
    assert await index.search([], MODEL, [1.0], limit=3) == []
    assert await index.search(["nope"], MODEL, [1.0], limit=3) == []
    assert await index.file_hashes("nope") == {}
    await index.delete_paths("nope", ["a.md"])
    await index.replace_source("empty", MODEL, [])
    assert await index.search(["empty"], MODEL, [1.0], limit=3) == []


async def test_index_survives_a_new_client(tmp_path: Path) -> None:
    await ChromaVectorIndex(tmp_path / "c").replace_source(
        "a", MODEL, [fragment("1.md", 0, [1.0, 0.0])]
    )

    hits = await ChromaVectorIndex(tmp_path / "c").search(["a"], MODEL, [1.0, 0.0], limit=1)

    assert [h.path for h in hits] == ["1.md"]


def test_chroma_opens_no_network_connections(tmp_path: Path) -> None:
    # In a fresh process, so the audit hook (which can't be removed) only lives there. Any
    # DNS lookup or socket connection while importing Chroma, creating the index, writing and
    # searching makes the process fail.
    script = textwrap.dedent(
        f"""
        import asyncio, sys

        def no_network(event, args):
            if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname"):
                raise RuntimeError(f"network access: {{event}} {{args!r:.120}}")

        sys.addaudithook(no_network)

        from app.adapters.rag.chroma import ChromaVectorIndex
        from app.ports.vector_index import IndexedFragment

        async def main():
            index = ChromaVectorIndex({str(tmp_path / "net")!r})
            f = IndexedFragment("a#0", "t", [1.0, 0.0], "a", "h", "", "public", "s", "c")
            await index.replace_source("a", "m", [f])
            await index.upsert("a", "m", [f])
            assert await index.search(["a"], "m", [1.0, 0.0], 1)
            await index.sources()

        asyncio.run(main())
        print("ok")
        """
    )
    # Would make Chroma export traces over OTLP/gRPC if its settings read the environment.
    env = {**os.environ, "CHROMA_OTEL_COLLECTION_ENDPOINT": "http://192.0.2.1:4317"}
    done = subprocess.run(  # noqa: S603 - fixed script, current interpreter
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=Path(__file__).resolve().parents[1],
    )

    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().endswith("ok")


@pytest.mark.parametrize("name", ["x-rebuild", "Mayus", "", "a/b", "x" * 41])
async def test_invalid_source_names_are_refused(index: ChromaVectorIndex, name: str) -> None:
    with pytest.raises(ValueError):
        await index.replace_source(name, MODEL, [])


async def test_leftover_rebuilds_are_dropped(index: ChromaVectorIndex) -> None:
    await index.replace_source("a", MODEL, [fragment("1.md", 0, [1.0, 0.0])])
    index._client.create_collection("rag-gone-rebuild", embedding_function=None)

    assert await index.drop_leftovers() == ["gone"]
    assert [i.source for i in await index.sources()] == ["a"]
