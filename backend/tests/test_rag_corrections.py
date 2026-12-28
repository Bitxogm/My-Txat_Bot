import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import aiosqlite
import httpx
import pytest
from fastapi import FastAPI

from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.lock import IndexBusyError, IndexLock, lock_path
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.core.errors import ModelUnavailableError
from app.rag.corrections import (
    CORRECTIONS,
    MAX_QUESTION_CHARS,
    CorrectionsSync,
    correction_text,
    sync_corrections,
)
from app.rag.indexing import IndexReport
from tests.conftest import TEST_USER_ID, FakeLLMProvider
from tests.rag_disk import on_disk
from tests.test_feedback_api import ask, conversation, rate
from tests.test_rag_indexing import FakeEmbedder

SECRET = "Es nmap -sV MARCADORPRIVADO"


@pytest.fixture
def index(tmp_path: Path) -> ChromaVectorIndex:
    return ChromaVectorIndex(tmp_path / "chroma")


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def wired(
    app: FastAPI, db: aiosqlite.Connection, index: ChromaVectorIndex, embedder: FakeEmbedder
) -> CorrectionsSync:
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    sync = CorrectionsSync(lambda: sync_corrections(feedback, embedder, index, full=False))
    app.state.rag = SimpleNamespace(corrections=sync)
    return sync


async def stored(index: ChromaVectorIndex) -> dict[str, str]:
    return await index.file_hashes(CORRECTIONS)


async def test_a_correction_is_indexed_without_its_text(
    client: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    wired: CorrectionsSync,
    index: ChromaVectorIndex,
    embedder: FakeEmbedder,
    tmp_path: Path,
) -> None:
    reply = await ask(client, await conversation(client), "¿Cómo veo versiones con nmap?")
    await rate(client, reply, rating=-1, correction=SECRET)
    await wired.wait()

    assert list(await stored(index)) == [str(reply)]
    assert embedder.embedded == ["Corrección"]
    [hit] = await index.search([CORRECTIONS], embedder.model, [1.0, 0.0], limit=5)
    assert (hit.path, hit.text, hit.visibility, hit.heading) == (str(reply), "", "private", "")
    assert on_disk(tmp_path / "chroma", "MARCADORPRIVADO") == []
    assert on_disk(tmp_path / "chroma", "versiones con nmap") == []


async def test_changes_and_removals_follow_the_database(
    client: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    wired: CorrectionsSync,
    index: ChromaVectorIndex,
    embedder: FakeEmbedder,
) -> None:
    conversation_id = await conversation(client)
    first = await ask(client, conversation_id)
    second = await ask(client, conversation_id, "¿Y UDP?")
    kept = await ask(client, await conversation(client), "Otra")
    for reply in (first, second, kept):
        await rate(client, reply, rating=-1, correction=f"Corrección {reply}")
    await wired.wait()
    assert set(await stored(index)) == {str(first), str(second), str(kept)}
    before = await stored(index)
    embedder.embedded.clear()

    await rate(client, kept, rating=-1, correction="Cambiada")
    await wired.wait()
    assert embedder.embedded == ["Corrección"]
    assert (await stored(index))[str(kept)] != before[str(kept)]

    await rate(client, second, rating=1)  # 👍: no correction any more
    await wired.wait()
    assert str(second) not in await stored(index)

    await client.delete(f"/api/messages/{kept}/feedback")
    await wired.wait()
    assert str(kept) not in await stored(index)

    assert (await client.delete(f"/api/conversations/{conversation_id}")).status_code == 204
    await wired.wait()
    assert await stored(index) == {}


async def test_thumbs_down_without_correction_is_not_indexed(
    client: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    wired: CorrectionsSync,
    index: ChromaVectorIndex,
) -> None:
    await rate(client, await ask(client, await conversation(client)), rating=-1)
    await wired.wait()

    assert await stored(index) == {}


async def test_without_rag_the_routes_still_work(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider, app: FastAPI
) -> None:
    app.state.rag = None
    response = await rate(client, await ask(client, await conversation(client)), rating=-1)

    assert response.status_code == 200


def test_long_questions_are_cut() -> None:
    feedback = SimpleNamespace(
        turn=SimpleNamespace(question="x" * 5000), correction="Bien", rating=-1
    )

    text = correction_text(feedback)  # type: ignore[arg-type]

    assert text == f"Pregunta: {'x' * MAX_QUESTION_CHARS}\nCorrección: Bien"


async def test_sync_runs_collapse_and_failures_are_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runs = 0
    release = asyncio.Event()

    async def run() -> IndexReport:
        nonlocal runs
        runs += 1
        await release.wait()
        if runs == 1:
            raise ModelUnavailableError
        return IndexReport(CORRECTIONS, False, 0, 0, 0, 0, 0.0, "")

    sync = CorrectionsSync(run)
    with caplog.at_level(logging.WARNING):
        sync.schedule()
        await asyncio.sleep(0)  # the first run starts and waits
        for _ in range(4):
            sync.schedule()
        release.set()
        await sync.wait()

    assert runs == 2
    assert "could not index the corrections" in caplog.text


def test_the_index_lock_is_exclusive(tmp_path: Path) -> None:
    first = IndexLock(tmp_path / "data" / "rag" / "chroma")
    second = IndexLock(tmp_path / "data" / "rag" / "chroma")
    first.acquire()

    with pytest.raises(IndexBusyError):
        second.acquire()
    first.release()
    second.acquire()
    second.release()
    assert lock_path(tmp_path / "data" / "rag" / "chroma").name == "chroma.lock"


def test_the_lock_file_cannot_be_a_link(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.write_text("")
    lock_path(tmp_path / "chroma").symlink_to(target)

    with pytest.raises(OSError):
        IndexLock(tmp_path / "chroma").acquire()


async def test_the_backend_holds_the_index_while_it_runs(
    tmp_path: Path, db: aiosqlite.Connection
) -> None:
    from app.rag.runtime import start_rag
    from tests.test_rag_indexing import command_settings

    settings = command_settings(tmp_path)
    rag = await start_rag(settings, SqliteFeedbackRepository(db, TEST_USER_ID))
    assert rag is not None
    await rag.corrections.wait()
    assert [s.source for s in await rag.index.sources()] == [CORRECTIONS]
    with pytest.raises(IndexBusyError):
        IndexLock(settings.rag_index_dir).acquire()

    assert await start_rag(settings, SqliteFeedbackRepository(db, TEST_USER_ID)) is None
    await rag.close()
    IndexLock(settings.rag_index_dir).acquire()


async def test_no_rag_when_the_index_dir_is_outside_data(
    tmp_path: Path, db: aiosqlite.Connection
) -> None:
    from app.rag.runtime import start_rag
    from tests.test_rag_indexing import command_settings

    settings = command_settings(tmp_path, rag_index_dir=str(tmp_path / "chroma"))

    assert await start_rag(settings, SqliteFeedbackRepository(db, TEST_USER_ID)) is None


async def test_a_removed_correction_leaves_nothing_in_chromas_log(
    client: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    wired: CorrectionsSync,
    index: ChromaVectorIndex,
    tmp_path: Path,
) -> None:
    import sqlite3

    gone = await ask(client, await conversation(client))
    kept = await ask(client, await conversation(client), "Otra")
    for reply in (gone, kept):
        await rate(client, reply, rating=-1, correction="Algo")
    await wired.wait()

    await client.delete(f"/api/messages/{gone}/feedback")
    await wired.wait()

    with sqlite3.connect(tmp_path / "chroma" / "chroma.sqlite3") as db:
        ids = {row[0] for row in db.execute("SELECT id FROM embeddings_queue")}
    assert ids == {str(kept)}


async def test_a_failed_sync_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    done = asyncio.Event()

    async def run() -> IndexReport:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ModelUnavailableError
        done.set()
        return IndexReport(CORRECTIONS, False, 0, 0, 0, 0, 0.0, "")

    monkeypatch.setattr(CorrectionsSync, "RETRY_SECONDS", 0.01)
    sync = CorrectionsSync(run)
    sync.schedule()

    await asyncio.wait_for(done.wait(), timeout=2)
    assert calls == 2
    await sync.close()
