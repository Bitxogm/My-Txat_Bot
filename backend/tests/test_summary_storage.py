"""Stored summaries: migration, triggers, fingerprint, races and inherited visibility."""

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
import pytest

from app.adapters.sqlite.attachments import SqliteAttachmentRepository
from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.database import MIGRATIONS, connect
from app.adapters.sqlite.summaries import (
    SqliteSummaryRepository,
    literals_from_json,
    literals_to_json,
)
from app.domain.attachment import Attachment
from app.domain.conversation import Generation
from app.domain.history_summary import NewSummary, StoredSummary, to_parts
from app.domain.literals import LiteralFact, Literals
from app.domain.rag import RagChunk
from app.history.summaries import HistorySummaries
from app.rag.visibility import EffectiveVisibility
from tests.conftest import TEST_USER_ID, add_test_user, make_settings

LITERALS = Literals((LiteralFact("ip", "10.10.11.42", "user", latest=True),), omitted=2)
PROMPT = "p1"


@pytest.fixture
def summaries(db: aiosqlite.Connection) -> SqliteSummaryRepository:
    return SqliteSummaryRepository(db)


@pytest.fixture
def history(
    db: aiosqlite.Connection,
    repo: SqliteConversationRepository,
    summaries: SqliteSummaryRepository,
) -> HistorySummaries:
    return HistorySummaries(summaries, repo, SqliteAttachmentRepository(db, TEST_USER_ID))


def effective(**settings: object) -> EffectiveVisibility:
    return EffectiveVisibility(make_settings(**settings), None)


async def conversation(repo: SqliteConversationRepository, turns: int = 4) -> tuple[str, list[int]]:
    created = await repo.create("T", "m")
    ids = []
    for i in range(turns):
        ids.append((await repo.add_message(created.id, "user", f"pregunta {i}", "done")).id)
        reply = await repo.add_message(created.id, "assistant", f"respuesta {i}", "done")
        ids.append(reply.id)
    return created.id, ids


async def summary(
    history: HistorySummaries,
    repo: SqliteConversationRepository,
    conversation_id: str,
    first: int,
    last: int,
) -> NewSummary:
    messages = await repo.messages(conversation_id)
    return NewSummary(
        conversation_id=conversation_id,
        first_message_id=first,
        last_message_id=last,
        literals=LITERALS,
        prose="Se probó FTP.",
        visibility="public",
        source_hash=await history.fingerprint(conversation_id, messages, first, last),
        model="m",
        prompt_version=PROMPT,
    )


async def valid(
    history: HistorySummaries,
    repo: SqliteConversationRepository,
    conversation_id: str,
    visibility: EffectiveVisibility | None = None,
    prompt: str = PROMPT,
) -> list[StoredSummary]:
    messages = await repo.messages(conversation_id)
    return await history.valid(conversation_id, messages, visibility or effective(), prompt)


async def three(
    history: HistorySummaries, repo: SqliteConversationRepository
) -> tuple[str, list[int]]:
    """A conversation of 4 turns with the first 3 summarised, one by one."""
    conversation_id, ids = await conversation(repo)
    for i in (0, 2, 4):
        assert await history.save(await summary(history, repo, conversation_id, ids[i], ids[i + 1]))
    return conversation_id, ids


# --- storing -------------------------------------------------------------------------------


async def test_a_summary_comes_back_as_it_was_saved(
    history: HistorySummaries, repo: SqliteConversationRepository
) -> None:
    conversation_id, ids = await conversation(repo)
    new = await summary(history, repo, conversation_id, ids[0], ids[3])

    assert await history.save(new)

    [stored] = await valid(history, repo, conversation_id)
    assert stored.content == new
    assert (await repo.messages(conversation_id))[0].content == "pregunta 0"


async def test_overlaps_are_refused_and_merging_replaces(
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    conversation_id, ids = await three(history, repo)
    merged = await summary(history, repo, conversation_id, ids[0], ids[3])

    assert not await history.save(merged)
    assert len(await summaries.list_for(conversation_id)) == 3

    old = await summaries.list_for(conversation_id)
    assert await history.save(merged, replaces=[old[0].id, old[1].id])
    stored = await summaries.list_for(conversation_id)
    assert [(s.content.first_message_id, s.content.last_message_id) for s in stored] == [
        (ids[0], ids[3]),
        (ids[4], ids[5]),
    ]


@pytest.mark.parametrize(
    "value",
    [
        "[]",
        "{}",
        "no json",
        '{"facts": [{"kind": "ip"}], "omitted": 0}',
        '{"facts": [{"kind": "orden", "value": "x", "origin": "user", "latest": false}],'
        ' "omitted": 0}',
        '{"facts": [{"kind": "ip", "value": "x", "origin": "sistema", "latest": false}],'
        ' "omitted": 0}',
    ],
)
def test_invalid_stored_data_is_a_value_error(value: str) -> None:
    with pytest.raises(ValueError):
        literals_from_json(value)


def test_literals_round_trip() -> None:
    assert literals_from_json(literals_to_json(LITERALS)) == LITERALS


async def test_unreadable_summaries_count_as_none(
    db: aiosqlite.Connection,
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    conversation_id, _ = await three(history, repo)
    await db.execute("UPDATE conversation_summaries SET facts = '{}'")
    await db.commit()

    assert await valid(history, repo, conversation_id) == []
    assert await summaries.list_for(conversation_id) == []


# --- invalidation --------------------------------------------------------------------------

Change = Callable[[aiosqlite.Connection, int], Awaitable[object]]


async def edit(db: aiosqlite.Connection, message_id: int) -> None:
    await db.execute("UPDATE messages SET content = 'otra cosa' WHERE id = ?", (message_id,))


async def fail(db: aiosqlite.Connection, message_id: int) -> None:
    await db.execute("UPDATE messages SET status = 'error' WHERE id = ?", (message_id,))


async def delete(db: aiosqlite.Connection, message_id: int) -> None:
    await db.execute("DELETE FROM messages WHERE id = ?", (message_id,))


@pytest.mark.parametrize("change", [edit, fail, delete])
async def test_the_trigger_deletes_it_with_the_later_ones(
    change: Change,
    db: aiosqlite.Connection,
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    conversation_id, ids = await three(history, repo)
    other, _ = await three(history, repo)

    await change(db, ids[3])

    # Before anything checks the fingerprint, and in the same transaction.
    kept = await summaries.list_for(conversation_id)
    assert [s.content.first_message_id for s in kept] == [ids[0]]
    assert len(await summaries.list_for(other)) == 3


async def test_changes_outside_leave_it(
    db: aiosqlite.Connection, history: HistorySummaries, repo: SqliteConversationRepository
) -> None:
    conversation_id, ids = await three(history, repo)

    await edit(db, ids[7])
    await delete(db, ids[7])
    await db.execute("UPDATE messages SET model = 'otro' WHERE id = ?", (ids[1],))
    await repo.add_message(conversation_id, "user", "nuevo", "done")

    assert len(await valid(history, repo, conversation_id)) == 3


async def test_the_fingerprint_sees_what_the_trigger_does_not(
    db: aiosqlite.Connection,
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    conversation_id, ids = await conversation(repo)
    attachments = SqliteAttachmentRepository(db, TEST_USER_ID)
    file = Attachment(
        id="a" * 32,
        conversation_id=conversation_id,
        message_id=None,
        filename="scan.nmap",
        mime="text/plain",
        kind="text",
        size_bytes=1,
        sha256="",
        storage_key="k" * 32,
        text="x",
        truncated=False,
        created_at=datetime.now(UTC),
    )
    assert await attachments.add_if_room(file, 5, 10**9)
    for i in (0, 2, 4):
        assert await history.save(await summary(history, repo, conversation_id, ids[i], ids[i + 1]))

    await attachments.attach_to_message(conversation_id, [file.id], ids[2])

    assert len(await summaries.list_for(conversation_id)) == 3
    assert len(await valid(history, repo, conversation_id)) == 1
    assert len(await summaries.list_for(conversation_id)) == 1


async def test_a_new_prompt_makes_them_stale(
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    conversation_id, _ = await three(history, repo)

    assert await valid(history, repo, conversation_id, prompt="p2") == []
    assert await summaries.list_for(conversation_id) == []


async def test_discarding_keeps_the_messages(
    history: HistorySummaries, repo: SqliteConversationRepository
) -> None:
    conversation_id, ids = await three(history, repo)

    assert await history.discard(conversation_id) == 3
    assert await valid(history, repo, conversation_id) == []
    assert len(await repo.messages(conversation_id)) == len(ids)


# --- races ---------------------------------------------------------------------------------


async def test_a_message_changed_while_summarising_stores_nothing(
    db: aiosqlite.Connection,
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    conversation_id, ids = await conversation(repo)
    new = await summary(history, repo, conversation_id, ids[0], ids[1])

    await edit(db, ids[0])  # its trigger finds no summary yet

    assert not await history.save(new)
    assert await summaries.list_for(conversation_id) == []


async def test_a_conversation_deleted_while_summarising_is_not_an_error(
    db: aiosqlite.Connection, history: HistorySummaries, repo: SqliteConversationRepository
) -> None:
    conversation_id, ids = await conversation(repo)
    new = await summary(history, repo, conversation_id, ids[0], ids[1])
    other = await repo.create("Otra", "m")
    await repo.delete(conversation_id)
    # Another request wrote and hasn't committed: the connection is shared.
    await db.execute(
        "INSERT INTO messages (conversation_id, role, content, status, created_at)"
        " VALUES (?, 'user', 'a medias', 'done', '2026-12-27')",
        (other.id,),
    )

    assert not await history.save(new)

    assert [m.content for m in await repo.messages(other.id)] == ["a medias"]


async def test_deleting_the_conversation_deletes_them(
    db: aiosqlite.Connection, history: HistorySummaries, repo: SqliteConversationRepository
) -> None:
    conversation_id, _ = await three(history, repo)

    await repo.delete(conversation_id)

    async with db.execute("SELECT COUNT(*) FROM conversation_summaries") as cursor:
        row = await cursor.fetchone()
    assert row is not None and row[0] == 0


async def test_cancelling_never_leaves_it_half_done(
    db: aiosqlite.Connection,
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    """A new message cancels the summary in progress, at any point."""
    cancelled = 0
    for steps in range(40):
        conversation_id, ids = await three(history, repo)
        old = await summaries.list_for(conversation_id)
        stale = await summary(history, repo, conversation_id, ids[0], ids[3])
        # Changed without the trigger seeing the ones it would merge.
        stale = replace(stale, source_hash="otra")
        task = asyncio.create_task(history.save(stale, replaces=[old[0].id, old[1].id]))
        for _ in range(steps):
            await asyncio.sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            cancelled += 1

        assert not db.in_transaction
        kept = [s.content.source_hash for s in await summaries.list_for(conversation_id)]
        assert "otra" not in kept
    assert cancelled


@pytest.mark.parametrize("action", ["save", "discard", "valid"])
async def test_cancelled_between_a_write_and_its_commit(
    action: str,
    db: aiosqlite.Connection,
    history: HistorySummaries,
    repo: SqliteConversationRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The transaction would stay open on the connection every request shares."""
    conversation_id, ids = await three(history, repo)
    messages = await repo.messages(conversation_id)
    new = await summary(history, repo, conversation_id, ids[6], ids[7])
    writing, go = asyncio.Event(), asyncio.Event()
    commit = db.commit

    async def slow() -> None:
        writing.set()
        await go.wait()
        await commit()

    monkeypatch.setattr(db, "commit", slow)
    work: Coroutine[object, object, object] = {
        "save": lambda: history.save(new),
        "discard": lambda: history.discard(conversation_id),
        "valid": lambda: history.valid(conversation_id, messages, effective(), "otro prompt"),
    }[action]()
    task = asyncio.ensure_future(work)
    await asyncio.wait_for(writing.wait(), 5)
    task.cancel()
    await asyncio.sleep(0.01)
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not db.in_transaction


# --- visibility ----------------------------------------------------------------------------


async def test_visibility_is_inherited_and_follows_the_configuration(
    history: HistorySummaries,
    repo: SqliteConversationRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def source(visibility: str) -> EffectiveVisibility:
        monkeypatch.setenv("RAG_SOURCE_NOTAS_PATH", "./x")
        monkeypatch.setenv("RAG_SOURCE_NOTAS_VISIBILITY", visibility)
        return effective(rag_sources="notas")

    created = await repo.create("T", "m")
    chunk = RagChunk(1, "notas", "public", "a.md", "", "", 0.9, "v")
    ids = []
    for chunks in ((), (chunk,), ()):
        ids.append((await repo.add_message(created.id, "user", "p", "done")).id)
        generation = Generation("m", "ollama", "x", rag_chunks=chunks)
        reply = await repo.add_message(created.id, "assistant", "r", "done", generation)
        ids.append(reply.id)
    for i in (0, 2, 4):
        assert await history.save(await summary(history, repo, created.id, ids[i], ids[i + 1]))

    async def now(visibility: str) -> list[str]:
        found = await valid(history, repo, created.id, source(visibility))
        return [s.content.visibility for s in found]

    assert await now("public") == ["public", "public", "public"]
    # Marked local afterwards: also what comes after it, but not what came before.
    assert await now("local") == ["public", "local", "local"]


async def test_the_stored_visibility_is_a_floor(
    history: HistorySummaries, repo: SqliteConversationRepository
) -> None:
    conversation_id, ids = await conversation(repo)
    new = await summary(history, repo, conversation_id, ids[0], ids[1])
    await history.save(replace(new, visibility="local"))

    [stored] = await valid(history, repo, conversation_id)

    assert stored.content.visibility == "local"


# --- positions and migration ---------------------------------------------------------------


async def test_positions_in_the_history_sent(
    history: HistorySummaries, repo: SqliteConversationRepository
) -> None:
    conversation_id, ids = await three(history, repo)
    stored = await valid(history, repo, conversation_id)

    parts = to_parts(stored, ids)
    assert [(p.start, p.end) for p in parts] == [(0, 2), (2, 4), (4, 6)]
    # A failed reply isn't sent as history, so positions don't match the stored messages.
    without = [i for i in ids if i not in (ids[1], ids[2], ids[3])]
    assert [(p.start, p.end) for p in to_parts(stored, without)] == [(0, 1), (1, 3)]


async def test_upgrading_a_database_keeps_its_messages(tmp_path: Path) -> None:
    path = str(tmp_path / "txat.db")
    old = await aiosqlite.connect(path)
    for version, sql in enumerate(MIGRATIONS[:9], start=1):
        await old.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
    await old.executescript(
        "INSERT INTO conversations (id, title, model, created_at, updated_at)"
        " VALUES ('c', 'T', 'm', '2026-12-01', '2026-12-01');"
        "INSERT INTO messages (conversation_id, role, content, status, created_at)"
        " VALUES ('c', 'user', 'hola', 'done', '2026-12-01');"
    )
    await old.close()

    db = await connect(path)
    await add_test_user(db)

    assert [
        m.content for m in await SqliteConversationRepository(db, TEST_USER_ID).messages("c")
    ] == ["hola"]
    async with db.execute("PRAGMA foreign_key_check") as cursor:
        assert await cursor.fetchall() == []
    await db.close()


async def test_merging_keeps_the_strictest_visibility(
    history: HistorySummaries,
    summaries: SqliteSummaryRepository,
    repo: SqliteConversationRepository,
) -> None:
    """Its source was local when they were written and is public now."""
    conversation_id, ids = await conversation(repo)
    for first, visibility in ((0, "local"), (2, "public")):
        new = await summary(history, repo, conversation_id, ids[first], ids[first + 1])
        await history.save(replace(new, visibility=visibility))
    old = [s.id for s in await summaries.list_for(conversation_id)]
    merged = await summary(history, repo, conversation_id, ids[0], ids[3])

    assert await history.save(merged, replaces=old)

    [stored] = await summaries.list_for(conversation_id)
    assert stored.content.visibility == "local"
    # One of them is gone: what it was merged from no longer exists.
    assert not await history.save(merged, replaces=[old[0]])
