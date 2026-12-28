"""Lexical half of the corrections (docs/specs/rag-hybrid.md "Correcciones", criteria 4-5,
ADR-028): matched in memory from the database, never written to disk."""

import asyncio
import logging
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import aiosqlite
import pytest
from pydantic import ValidationError

from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.domain.feedback import CorrectionText, RecentCorrections, TurnCopy
from app.domain.rag import CORRECTIONS_SOURCE
from app.domain.rag_query import LexicalQuery, parse_query
from app.ports.embeddings import EmbeddingDocument
from app.rag import retrieval
from app.rag.corrections import match_corrections, sync_corrections
from app.rag.retrieval import DROP_EMPTY, retrieve, trace_retrieval
from tests.conftest import TEST_USER_ID, make_settings
from tests.test_rag_chat import vector
from tests.test_rag_hybrid import build, frag, settings_for
from tests.test_rag_indexing import FakeEmbedder

QUESTION = "¿Para qué sirve -sV?"
MARKER = "MARCADORLEXICO"


class LowEmbedder(FakeEmbedder):
    """Every correction gets a similarity of 0.5 with the query: below the sources' fragments,
    so it is out of the semantic top and only the lexical half brings it."""

    async def embed_documents(self, documents: Sequence[EmbeddingDocument]) -> list[list[float]]:
        return [vector(0.5) for _ in documents]


class SpyFeedback(SqliteFeedbackRepository):
    def __init__(self, db: aiosqlite.Connection, fail: bool = False) -> None:
        super().__init__(db, TEST_USER_ID)
        self.calls: list[int] = []
        self.fail = fail

    async def recent_corrections(self, limit: int, question_chars: int) -> RecentCorrections:
        self.calls.append(limit)
        if self.fail:
            raise RuntimeError(f"broken {MARKER}")
        return await super().recent_corrections(limit, question_chars)


@pytest.fixture(autouse=True)
def _fresh_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval, "_over_max_logged", False)


async def rate(
    db: aiosqlite.Connection,
    feedback: SqliteFeedbackRepository,
    correction: str | None,
    question: str = "¿Cómo veo versiones?",
    rating: int = -1,
) -> int:
    """A rated reply in the database; returns its message id."""
    conversations = SqliteConversationRepository(db, TEST_USER_ID)
    conversation = await conversations.create("t", "m")
    await conversations.add_message(conversation.id, "user", question, "done")
    reply = await conversations.add_message(conversation.id, "assistant", "mal", "done")
    await rerate(feedback, reply.id, conversation.id, correction, question, rating)
    return reply.id


async def rerate(
    feedback: SqliteFeedbackRepository,
    message_id: int,
    conversation_id: str,
    correction: str | None,
    question: str = "¿Cómo veo versiones?",
    rating: int = -1,
) -> None:
    await asyncio.sleep(0.002)  # a distinct updated_at
    turn = TurnCopy(
        question=question,
        question_files=(),
        answer="mal",
        model="m",
        model_approximate=False,
        provider=None,
        personality_id=None,
        personality_name=None,
        base_prompt_version=None,
    )
    await feedback.upsert(message_id, conversation_id, rating, (), correction, turn)  # type: ignore[arg-type]


async def setup(tmp_path: Path) -> SimpleNamespace:
    """Six public fragments more similar than any correction (the semantic top with
    RAG_TOP_K=2), none with the request's terms."""
    return await build(
        tmp_path,
        {
            "hacktricks": [
                frag(f"p{i}#0", 0.95 - i * 0.05, f"texto {i}", f"Sección {i}") for i in range(6)
            ]
        },
    )


def lexical_files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.startswith("lexical"))


def candidate(trace: retrieval.RetrievalTrace, message_id: int) -> retrieval.Candidate | None:
    return next(
        (
            c
            for c in trace.candidates
            if c.source == CORRECTIONS_SOURCE and c.fragment_id == str(message_id)
        ),
        None,
    )


# --- the repository --------------------------------------------------------------------------


async def test_recent_corrections_reads_only_thumbs_down_with_a_correction(
    db: aiosqlite.Connection,
) -> None:
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    old = await rate(db, feedback, "vieja", question="x" * 1500)
    await rate(db, feedback, None)
    await rate(db, feedback, "")
    await rate(db, feedback, "buena", rating=1)
    new = await rate(db, feedback, "nueva")

    recent = await feedback.recent_corrections(10, 1000)

    assert not recent.over_limit
    assert [c.message_id for c in recent.items] == [new, old]
    assert len(recent.items[1].question) == 1000
    assert recent.items[0].correction == "nueva"
    stored = await feedback.get_by_message(new)
    assert stored is not None and recent.items[0].updated_at == stored.updated_at

    limited = await feedback.recent_corrections(1, 1000)
    assert [c.message_id for c in limited.items] == [new] and limited.over_limit
    exact = await feedback.recent_corrections(2, 1000)
    assert len(exact.items) == 2 and not exact.over_limit


# --- matching in memory ----------------------------------------------------------------------


def correction(message_id: int, text: str, second: int = 0) -> CorrectionText:
    from datetime import UTC, datetime

    return CorrectionText(message_id, datetime(2026, 1, 1, 0, 0, second, tzinfo=UTC), "q", text)


def test_anchors_weigh_more_and_ties_go_to_the_newest() -> None:
    query = parse_query("nmap -sV versiones")
    items = [
        correction(1, "nmap versiones", second=1),  # two plain terms: 2
        correction(2, "usa -sV", second=2),  # one anchor: 1 + 2 = 3
        correction(3, "nmap", second=3),  # 1
        correction(4, "nmap", second=4),  # 1, newer
        correction(5, "nada que ver", second=5),
    ]

    matched = match_corrections(items, query, limit=3)

    assert [c.message_id for c in matched] == [2, 1, 4]


def test_regex_characters_are_plain_text() -> None:
    # As a regex ".*" would match everything and "[" would raise.
    query = LexicalQuery(terms=(".*", "[", "a+(", "-sv"), anchors=frozenset({".*", "-sv"}))

    assert match_corrections([correction(1, "cualquier cosa aaa")], query, limit=5) == []
    matched = match_corrections([correction(2, "usa -sV")], query, limit=5)
    assert [c.message_id for c in matched] == [2]


# --- retrieval -------------------------------------------------------------------------------


async def test_a_correction_with_the_exact_anchor_comes_through_the_lexical_half(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: aiosqlite.Connection
) -> None:
    rag = await setup(tmp_path)
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    rated = await rate(db, feedback, f"Es nmap -sV {MARKER}")
    await sync_corrections(feedback, LowEmbedder("fake-embed"), rag.index, full=True)
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2)

    trace = await trace_retrieval(rag, QUESTION, settings, feedback, level="local")

    found = candidate(trace, rated)
    assert found is not None
    assert found.semantic_rank is None and found.lexical_rank == 1
    assert found.score == pytest.approx(0.5) and found.dropped is None
    assert "-sv" in found.anchors
    sent = [c for c in trace.chunks if c.source == CORRECTIONS_SOURCE]
    assert [c.heading for c in sent] == ["Tu corrección"]
    assert f"Corrección: Es nmap -sV {MARKER}" in sent[0].text

    # Without the lexical half (RAG_LEXICAL=false) it stays out of the top.
    off = settings_for(tmp_path, monkeypatch, rag_top_k=2, rag_lexical=False)
    chunks = await retrieve(rag, QUESTION, off, feedback, level="local")
    assert CORRECTIONS_SOURCE not in {c.source for c in chunks}


@pytest.mark.parametrize("why", ["host", "alias"])
async def test_what_is_asked_to_a_local_model_never_goes_to_a_remote_embedder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db: aiosqlite.Connection,
    caplog: pytest.LogCaptureFixture,
    why: str,
) -> None:
    rag = await setup(tmp_path)
    embedder = rag.embedder
    assert isinstance(embedder, FakeEmbedder)
    asked: list[str] = []
    embed = embedder.embed_query

    async def record(text: str) -> list[float]:
        asked.append(text)
        return await embed(text)

    embedder.embed_query = record  # type: ignore[method-assign]
    settings = settings_for(tmp_path, monkeypatch)
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    assert await retrieve(rag, QUESTION, settings, feedback, level="local")
    assert len(asked) == 1

    if why == "alias":
        embedder.remote = True
    else:
        settings = settings.model_copy(update={"ollama_base_url": "https://ollama.example.com"})
    assert await retrieve(rag, QUESTION, settings, feedback, level="local") == []
    assert len(asked) == 1
    assert "RAG_EMBED_MODEL" in caplog.text and QUESTION not in caplog.text
    # A cloud model already gets the message: the public sources are still searched.
    assert await retrieve(rag, QUESTION, settings, feedback, level="public")


async def test_without_private_sources_the_repository_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: aiosqlite.Connection
) -> None:
    rag = await setup(tmp_path)
    feedback = SpyFeedback(db)
    await rate(db, feedback, "Es nmap -sV")
    await sync_corrections(feedback, LowEmbedder("fake-embed"), rag.index, full=True)
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2)

    chunks = await retrieve(rag, QUESTION, settings, feedback, level="public")

    assert feedback.calls == []
    assert chunks and CORRECTIONS_SOURCE not in {c.source for c in chunks}
    await retrieve(rag, QUESTION, settings, None, level="local")
    assert feedback.calls == []


async def test_a_deleted_correction_is_gone_and_never_reaches_the_lexical_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: aiosqlite.Connection
) -> None:
    rag = await setup(tmp_path)
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    rated = await rate(db, feedback, f"Es nmap -sV {MARKER}")
    await sync_corrections(feedback, LowEmbedder("fake-embed"), rag.index, full=True)
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2)
    lexical_file = tmp_path / "lexical.sqlite3"
    before = lexical_file.read_bytes()
    assert await retrieve(rag, QUESTION, settings, feedback, level="local")

    await feedback.delete_by_message(rated)  # the index isn't synced yet: it still has it
    trace = await trace_retrieval(rag, QUESTION, settings, feedback, level="local")

    found = candidate(trace, rated)
    assert found is None or (found.lexical_rank is None and found.n is None)
    assert CORRECTIONS_SOURCE not in {c.source for c in trace.chunks}
    # The lexical file is never written by a search and never held the correction.
    assert lexical_file.read_bytes() == before
    assert MARKER.encode() not in before and b"-sV" not in before
    assert lexical_files(tmp_path) == ["lexical.sqlite3"]  # no journal or -wal either


async def test_an_anchor_only_in_an_unsynced_edit_does_not_decide_the_anchor_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: aiosqlite.Connection
) -> None:
    rag = await setup(tmp_path)
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    rated = await rate(db, feedback, "Es nmap con versiones")
    await sync_corrections(feedback, LowEmbedder("fake-embed"), rag.index, full=True)
    stored = await feedback.get_by_message(rated)
    assert stored is not None
    await rerate(feedback, rated, stored.conversation_id, "Es nmap -sV")  # not synced
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2)

    trace = await trace_retrieval(rag, QUESTION, settings, feedback, level="local")

    found = candidate(trace, rated)
    assert found is not None and found.lexical_rank == 1 and found.dropped == DROP_EMPTY
    assert trace.anchors_found is False  # the anchor is nowhere a checked candidate has it
    assert [c.path for c in trace.chunks] == ["p0", "p1"]  # the public fragments still go


async def test_a_changed_correction_is_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: aiosqlite.Connection
) -> None:
    rag = await setup(tmp_path)
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    rated = await rate(db, feedback, "Es nmap -sV")
    await sync_corrections(feedback, LowEmbedder("fake-embed"), rag.index, full=True)
    stored = await feedback.get_by_message(rated)
    assert stored is not None
    await rerate(feedback, rated, stored.conversation_id, f"Es nmap -sV -p- {MARKER}")
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2)

    trace = await trace_retrieval(rag, QUESTION, settings, feedback, level="local")

    found = candidate(trace, rated)
    assert found is not None and found.lexical_rank == 1  # the new text matches...
    assert found.dropped == DROP_EMPTY  # ...but the index has the old updated_at
    assert all(MARKER not in c.text for c in trace.chunks)


async def test_only_the_newest_corrections_enter_by_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db: aiosqlite.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rag = await setup(tmp_path)
    feedback = SpyFeedback(db)
    ids = [await rate(db, feedback, f"Es nmap -sV {MARKER} {i}") for i in range(3)]
    await sync_corrections(feedback, LowEmbedder("fake-embed"), rag.index, full=True)
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2, rag_corrections_lexical_max=2)

    with caplog.at_level(logging.INFO, logger="app.rag.retrieval"):
        trace = await trace_retrieval(rag, QUESTION, settings, feedback, level="local")
        await trace_retrieval(rag, QUESTION, settings, feedback, level="local")

    oldest = candidate(trace, ids[0])
    assert oldest is None or oldest.lexical_rank is None
    assert {candidate(trace, i).lexical_rank for i in ids[1:]} == {1, 2}  # type: ignore[union-attr]
    notices = [r.getMessage() for r in caplog.records if "RAG_CORRECTIONS_LEXICAL_MAX" in r.message]
    assert notices == ["RAG: more than 2 corrections, only the newest are also searched by text "
                       "(RAG_CORRECTIONS_LEXICAL_MAX)"]  # fmt: skip
    assert MARKER not in caplog.text

    feedback.calls.clear()
    zero = settings_for(tmp_path, monkeypatch, rag_top_k=2, rag_corrections_lexical_max=0)
    await trace_retrieval(rag, QUESTION, zero, feedback, level="local")
    assert feedback.calls == []


@pytest.mark.parametrize("value", [-1, 2001])
def test_the_maximum_is_validated(value: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(rag_corrections_lexical_max=value)


def test_the_maximum_defaults_to_500(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAG_CORRECTIONS_LEXICAL_MAX", raising=False)

    assert make_settings().rag_corrections_lexical_max == 500
    assert make_settings(rag_corrections_lexical_max=0).rag_corrections_lexical_max == 0


async def test_a_failing_repository_leaves_the_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db: aiosqlite.Connection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rag = await setup(tmp_path)
    feedback = SpyFeedback(db, fail=True)
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2)

    with caplog.at_level(logging.WARNING, logger="app.rag.retrieval"):
        chunks = await retrieve(rag, QUESTION, settings, feedback, level="local")

    assert feedback.calls == [500]
    assert [c.path for c in chunks] == ["p0", "p1"]
    assert "RuntimeError" in caplog.text and MARKER not in caplog.text


async def test_regex_characters_in_the_message_do_not_break_the_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: aiosqlite.Connection
) -> None:
    rag = await setup(tmp_path)
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    rated = await rate(db, feedback, "Es nmap -sV")
    other = await rate(db, feedback, "Usa gobuster")
    await sync_corrections(feedback, LowEmbedder("fake-embed"), rag.index, full=True)
    settings = settings_for(tmp_path, monkeypatch, rag_top_k=2)

    trace = await trace_retrieval(
        rag, "¿Qué hace .*( y [ con -sV? a+ (?=x) \\d", settings, feedback, level="local"
    )

    assert candidate(trace, rated).lexical_rank == 1  # type: ignore[union-attr]
    unrelated = candidate(trace, other)
    assert unrelated is None or unrelated.lexical_rank is None
