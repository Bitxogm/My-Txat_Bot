"""Visibility ``local`` (docs/specs/rag-sources.md, ADR-029): never to a cloud model, whatever the
switch says, directly or through the history, the corrections or the lexical index."""

import io
import json
import sqlite3
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import aiosqlite
import httpx
import pytest
from fastapi import FastAPI

from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.lexical import LexicalReader, LexicalWriter
from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.core.config import Settings
from app.domain.conversation import Generation
from app.domain.rag import RagChunk, ReplyUse, allowed, strictest
from app.rag import commands
from app.rag.corrections import sync_corrections
from app.rag.retrieval import DROP_PRIVATE, retrieve, trace_retrieval
from app.rag.visibility import EffectiveVisibility
from tests.conftest import TEST_USER_ID, FakeLLMProvider
from tests.rag_disk import LEAKY, on_disk
from tests.test_conversations_api import parse_sse
from tests.test_feedback_api import conversation
from tests.test_feedback_api import rate as rate_api
from tests.test_rag_chat import MODEL, fragment, rag_settings
from tests.test_rag_corrections_lexical import rate, rerate
from tests.test_rag_hybrid import build, frag, settings_for
from tests.test_rag_indexing import SECTION, FakeEmbedder, command_settings

SECRET = "SECRETO"
CLOUD = "groq/openai/gpt-oss-120b"
GROQ = {
    "PROVIDERS": "groq",
    "PROVIDER_GROQ_BASE_URL": "https://api.groq.com/openai/v1",
    "PROVIDER_GROQ_API_KEY": "k",
}


# --- the rule --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("visibility", "levels"),
    [
        ("public", {"public", "private", "local"}),
        ("private", {"private", "local"}),
        ("local", {"local"}),
        ("", {"local"}),
        ("foo", {"local"}),
        ("PUBLIC", {"local"}),
    ],
)
def test_allowed(visibility: str, levels: set[str]) -> None:
    assert {x for x in ("public", "private", "local") if allowed(visibility, x)} == levels
    # An unknown level only gets what is public.
    assert allowed(visibility, "foo") is (visibility == "public")


def test_strictest() -> None:
    assert strictest("public", "public") == "public"
    assert strictest("public", "private") == "private"
    assert strictest("private", "local") == "local"
    assert strictest("public", "foo") == strictest("") == strictest() == "local"


def chunk(source: str, visibility: str, path: str = "p") -> RagChunk:
    return RagChunk(1, source, visibility, path, "", "", 0.9, "v")


def local_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, visibility: str = "local"
) -> Settings:
    return rag_settings(tmp_path, monkeypatch, visibility=visibility, rag_min_score=0.3, env=GROQ)


async def test_effective_visibility_of_stored_fragments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = EffectiveVisibility(local_settings(tmp_path, monkeypatch), None)
    assert await now.chunk(chunk("hacktricks", "private")) == "local"
    assert await now.chunk(chunk("hacktricks", "public")) == "local"
    assert await now.chunk(chunk("retirada", "public")) == "local"
    assert await now.chunk(chunk("corrections", "private", "1")) == "local"  # can't be checked

    public = EffectiveVisibility(local_settings(tmp_path, monkeypatch, "public"), None)
    assert await public.chunk(chunk("hacktricks", "public")) == "public"
    assert await public.chunk(chunk("hacktricks", "local")) == "local"
    assert await public.chunk(chunk("hacktricks", "")) == "local"


async def test_a_reply_without_fragments_inherits_what_its_model_saw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effective = EffectiveVisibility(local_settings(tmp_path, monkeypatch, "public"), None)
    clean = ReplyUse("qwen", (chunk("hacktricks", "public"),))
    writeup = ReplyUse("qwen", (chunk("writeups", "local"),))
    replies = [
        clean,
        writeup,
        ReplyUse(CLOUD, ()),  # what it saw depended on that moment's settings
        ReplyUse("qwen", ()),  # a summary
        ReplyUse(None, None),
    ]
    assert await effective.replies(replies) == [
        "public",
        "local",
        "local",
        "local",
        "local",
    ]
    # Private isn't inherited by a cloud reply, or a cloud chat would lose its own history.
    private = [ReplyUse("qwen", (chunk("corrections", "private", "x"),)), ReplyUse(CLOUD, ())]
    monkeypatch.setattr(effective, "_corrections", {"x": "private"})
    assert await effective.replies(private) == ["private", "public"]
    assert await effective.replies([private[0], ReplyUse("qwen", ())]) == ["private", "private"]


# --- retrieval -------------------------------------------------------------------------------


class NeverOpened:
    """A local lexical reader that records any use (the search swallows what it raises)."""

    def __init__(self) -> None:
        self.used = 0

    async def versions(self) -> dict[str, str]:
        self.used += 1
        return {"writeups": ""}

    async def search(self, *_: object) -> list[object]:
        self.used += 1
        return []


WRITEUPS = {
    "RAG_SOURCES": "hacktricks,writeups",
    "RAG_SOURCE_WRITEUPS_PATH": "data/rag/sources/writeups",
}


async def with_writeups(tmp_path: Path, indexed_as: str = "local") -> SimpleNamespace:
    notes = [
        frag("lame#0", 0.9, f"{SECRET} vsftpd 2.3.4", "Lame", visibility=indexed_as),
        frag("lejos#0", 0.5, f"{SECRET} puerto 8443/tcp en txat-lab", "Lab", visibility=indexed_as),
    ]
    rag = await build(
        tmp_path, {"hacktricks": [frag("ftp#0", 0.8, "vsftpd 2.3.4 abre una shell", "FTP")]}
    )
    await rag.index.replace_source("writeups", MODEL, notes)
    writer = await LexicalWriter.open(tmp_path / "lexical-local.sqlite3", secure_delete=True)
    async with writer.rebuild_source("writeups", "") as batch:
        await batch.add(notes)
    await writer.close()
    rag.lexical_local = LexicalReader(tmp_path / "lexical-local.sqlite3")
    return rag


@pytest.mark.parametrize("level", ["public", "private"])
@pytest.mark.parametrize("indexed_as", ["public", "private", "local"])
async def test_a_local_source_never_reaches_a_cloud_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str, indexed_as: str
) -> None:
    rag = await with_writeups(tmp_path, indexed_as)
    rag.lexical_local = NeverOpened()
    settings = settings_for(tmp_path, monkeypatch, env=WRITEUPS)

    trace = await trace_retrieval(rag, "¿vsftpd 2.3.4?", settings, None, level=level)  # type: ignore[arg-type]

    assert {c.source for c in trace.candidates} == {"hacktricks"}
    assert trace.lexical == "on" and trace.chunks
    assert SECRET not in "".join(c.text for c in trace.chunks)
    assert rag.lexical_local.used == 0
    await trace_retrieval(rag, "¿vsftpd 2.3.4?", settings, None, level="local")  # type: ignore[arg-type]
    assert rag.lexical_local.used > 0  # the spy does see a use


async def test_a_local_model_gets_the_writeups_also_by_exact_term(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rag = await with_writeups(tmp_path)
    settings = settings_for(tmp_path, monkeypatch, env=WRITEUPS)

    trace = await trace_retrieval(rag, "¿Qué hay en txat-lab?", settings, None, level="local")  # type: ignore[arg-type]

    found = next(c for c in trace.candidates if c.path == "lejos")
    assert found.lexical_rank == 1 and found.dropped is None
    [sent] = [c for c in trace.chunks if c.path == "lejos"]
    assert (sent.visibility, sent.url) == ("local", "")


async def test_a_candidate_the_index_marks_local_is_dropped_in_a_public_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rag = await build(
        tmp_path, {"hacktricks": [frag("a#0", 0.9, f"{SECRET} vsftpd", "A", visibility="foo")]}
    )
    settings = settings_for(tmp_path, monkeypatch)
    for level in ("public", "private"):
        trace = await trace_retrieval(rag, "¿vsftpd?", settings, None, level=level)  # type: ignore[arg-type]
        assert [c.dropped for c in trace.candidates] == [DROP_PRIVATE] and not trace.chunks


async def test_a_broken_local_index_leaves_the_public_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rag = await with_writeups(tmp_path)
    rag.lexical_local = LexicalReader(tmp_path / "no-existe.sqlite3")
    settings = settings_for(tmp_path, monkeypatch, env=WRITEUPS)

    trace = await trace_retrieval(rag, "¿vsftpd 2.3.4?", settings, None, level="local")  # type: ignore[arg-type]

    assert trace.lexical == "on"
    assert next(c for c in trace.candidates if c.path == "ftp").lexical_rank == 1


async def test_a_correction_of_a_reply_with_writeups_is_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: aiosqlite.Connection
) -> None:
    rag = await build(tmp_path, {"hacktricks": [frag("ftp#0", 0.5, "texto", "FTP")]})
    feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    repo = SqliteConversationRepository(db, TEST_USER_ID)
    chat = await repo.create("t", "m")
    # Written while the source was still `private`; the second reply summarises the first.
    used = Generation("m", "ollama", "v", (), (chunk("writeups", "private"),))
    ids = []
    for generation in (used, replace(used, rag_chunks=())):
        await repo.add_message(chat.id, "user", "q", "done")
        reply = await repo.add_message(chat.id, "assistant", "r", "done", generation)
        await rerate(feedback, reply.id, chat.id, f"{SECRET} vsftpd")
        ids.append(str(reply.id))
    plain = await rate(db, feedback, "Corrección normal de vsftpd")
    await sync_corrections(feedback, FakeEmbedder(MODEL), rag.index, full=True)

    async def sent(level: str, visibility: str = "local") -> set[str]:
        env = {**WRITEUPS, "RAG_SOURCE_WRITEUPS_VISIBILITY": visibility}
        settings = settings_for(tmp_path, monkeypatch, env=env)
        chunks = await retrieve(rag, "¿vsftpd?", settings, feedback, level=level)  # type: ignore[arg-type]
        return {c.path for c in chunks if c.source == "corrections"}

    assert await sent("public") == set()
    assert await sent("private") == {str(plain)}
    assert await sent("local") == {*ids, str(plain)}
    assert await sent("private", "private") == {*ids, str(plain)}


# --- the chat --------------------------------------------------------------------------------


@pytest.fixture
async def wired(app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    index = ChromaVectorIndex(tmp_path / "chroma")
    await index.replace_source("hacktricks", MODEL, [fragment("ftp", 0.9, f"{SECRET} vsftpd")])
    app.state.rag = SimpleNamespace(
        index=index,
        embedder=FakeEmbedder(MODEL),
        corrections=SimpleNamespace(schedule=lambda: None),
        lexical=None,
        lexical_local=None,
    )
    app.state.settings = local_settings(tmp_path, monkeypatch)
    await app.state.app_settings.set_rag_private_to_remote(True)
    return app


async def send(client: httpx.AsyncClient, chat: str, text: str, model: str = "") -> httpx.Response:
    body = {"content": text, **({"model": model} if model else {})}
    response = await client.post(f"/api/conversations/{chat}/messages", json=body)
    assert response.status_code == 200, response.text
    return response


@pytest.mark.parametrize("model", [CLOUD, "gpt-oss:120b-cloud"])
@pytest.mark.parametrize("saved_as", ["private", "local"])
async def test_with_the_switch_on_nothing_of_a_writeup_leaves(
    client: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    wired: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    saved_as: str,
) -> None:
    wired.state.settings = local_settings(tmp_path, monkeypatch, saved_as)
    chat = await conversation(client)
    fake_llm.chunks = [f"Según tu writeup: {SECRET}"]
    first = await send(client, chat, "ftp")
    assert SECRET in fake_llm.calls[-1][1][-1].content
    [source] = parse_sse(first.text)[0][1]["sources"]  # type: ignore[index]
    assert (source["visibility"], source["url"]) == (saved_as, "")
    # A summary by the local model: no fragments of its own, same content.
    wired.state.settings = wired.state.settings.model_copy(update={"rag_min_score": 1.0})
    await send(client, chat, "resúmelo")

    wired.state.settings = local_settings(tmp_path, monkeypatch)
    fake_llm.chunks = ["Respuesta de la nube"]
    await send(client, chat, "¿Y el ftp?", model)
    sent = [m.content for m in fake_llm.calls[-1][1]]
    assert not any(SECRET in m for m in sent)
    assert "<fragmentos>" not in sent[-1]  # the system prompt names the tag
    assert sum(m.startswith("[Respuesta omitida") for m in sent) == 2

    # Later replies of the cloud are left out too: what each model saw isn't stored.
    await send(client, chat, "sigue", model)
    sent = [m.content for m in fake_llm.calls[-1][1]]
    assert "Respuesta de la nube" not in sent and not any(SECRET in m for m in sent)


async def test_a_cloud_summary_from_when_it_was_private_does_not_leave_again(
    client: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    wired: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wired.state.settings = local_settings(tmp_path, monkeypatch, "private")
    chat = await conversation(client)
    fake_llm.chunks = [SECRET]
    await send(client, chat, "ftp")
    wired.state.settings = wired.state.settings.model_copy(update={"rag_min_score": 1.0})
    await send(client, chat, "resúmelo", CLOUD)  # allowed then: private, switch on

    wired.state.settings = local_settings(tmp_path, monkeypatch)
    await send(client, chat, "¿y?", "gpt-oss:120b-cloud")
    assert not any(SECRET in m.content for m in fake_llm.calls[-1][1])


async def test_a_source_turned_local_loses_its_links_in_older_replies(
    client: httpx.AsyncClient,
    wired: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wired.state.settings = local_settings(tmp_path, monkeypatch, "public")
    chat = await conversation(client)

    async def url() -> str:
        stored = (await client.get(f"/api/conversations/{chat}")).json()
        return stored["messages"][-1]["sources"][0]["url"]

    await send(client, chat, "ftp")
    assert (await url()).startswith("https://")
    wired.state.settings = local_settings(tmp_path, monkeypatch)
    assert await url() == ""


async def test_the_export_can_leave_out_the_local_sources(
    client: httpx.AsyncClient,
    fake_llm: FakeLLMProvider,
    wired: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def rated(text: str) -> None:
        chat = await conversation(client)
        await send(client, chat, text)
        stored = (await client.get(f"/api/conversations/{chat}")).json()
        await rate_api(client, stored["messages"][-1]["id"], rating=1)

    await rated("con writeup")
    wired.state.settings = wired.state.settings.model_copy(update={"rag_min_score": 1.0})
    await rated("sin writeup")

    async def questions(query: str) -> list[str]:
        response = await client.get(f"/api/feedback/export{query}")
        return [json.loads(line)["question"] for line in response.text.splitlines()]

    assert await questions("") == ["con writeup", "sin writeup"]
    assert await questions("?exclude_local=true") == ["sin writeup"]
    assert (await client.get("/api/feedback/export?exclude_local=x")).status_code == 422


# --- configuration and indexing ---------------------------------------------------------------


def test_the_url_of_a_local_source_is_dropped_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"RAG_SOURCE_HACKTRICKS_URL": "https://kali.test/{path}"}
    settings = rag_settings(tmp_path, monkeypatch, visibility="local", env=env)
    assert settings.rag_source_list[0].url_template == ""
    [warning] = [w for w in settings.config_warnings if "URL" in w]
    assert "HACKTRICKS" in warning and "kali.test" not in warning


@pytest.fixture
def writeups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "data/rag/sources/writeups"
    folder.mkdir(parents=True)
    (folder / "lame.md").write_text(f"# Lame\nvsftpd-lame {SECTION}")
    (folder / "blue.md").write_text(f"# Blue\nborrame-blue {SECTION}")
    monkeypatch.setenv("RAG_SOURCES", "writeups")
    monkeypatch.setenv("RAG_SOURCE_WRITEUPS_PATH", str(folder))
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder())
    return folder


async def test_the_local_index_is_apart_and_a_deleted_writeup_leaves_no_trace(
    writeups: Path, tmp_path: Path
) -> None:
    settings = command_settings(tmp_path)
    data = tmp_path / "data/rag"
    path = data / "lexical-local.sqlite3"
    assert settings.rag_local_lexical_path == path
    out = io.StringIO()
    assert await commands.run(settings, full=True, out=out) == 0, out.getvalue()

    assert "Índice léxico local:" in out.getvalue()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    reader = LexicalReader(path)
    assert [h.path for h in await reader.search("writeups", '"borrame-blue"', 5)] == ["blue.md"]
    await reader.close()
    assert await LexicalReader(data / "lexical.sqlite3").versions() == {}
    index_files = {*on_disk(data / "chroma", "borrame-blue"), *on_disk(path.parent, "borrame-blue")}
    assert index_files == {"chroma.sqlite3", "lexical-local.sqlite3", "blue.md"}

    (writeups / "blue.md").unlink()
    out = io.StringIO()
    assert await commands.run(settings, full=False, out=out) == 0, out.getvalue()

    assert on_disk(data, "borrame-blue") == []
    assert set(on_disk(data, "vsftpd-lame")) == {
        "chroma.sqlite3",
        "lexical-local.sqlite3",
        "lame.md",
    }


@pytest.mark.xfail(
    reason="chromadb writes uninitialised memory to its vector files (docs/security.md)",
    strict=False,
)
async def test_chroma_writes_process_memory_to_its_vector_files(
    writeups: Path, tmp_path: Path
) -> None:
    """Expected to fail: the space not in use should be zeros. It can pass by chance, so a pass
    doesn't mean chromadb fixed it."""
    settings = command_settings(tmp_path)
    assert await commands.run(settings, full=True, out=io.StringIO()) == 0
    files = [p for p in (tmp_path / "data/rag/chroma").rglob("*") if p.name in LEAKY]
    assert files, "chromadb no longer writes these files"
    capacity, used = 100, 2  # vectors: chromadb's minimum, and one per writeup
    dirty = {p.name for p in files if any(p.read_bytes()[p.stat().st_size // capacity * used :])}
    assert dirty == set()


async def test_an_edited_writeup_leaves_no_trace_and_no_change_embeds_nothing(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = command_settings(tmp_path)
    assert await commands.run(settings, full=True, out=io.StringIO()) == 0
    (writeups / "blue.md").write_text(f"# Blue\nnuevo-blue {SECTION}")
    assert await commands.run(settings, full=False, out=io.StringIO()) == 0
    assert on_disk(tmp_path / "data/rag", "borrame-blue") == []

    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder(fail=True))
    assert await commands.run(settings, full=False, out=io.StringIO()) == 0


async def test_a_failed_compaction_is_repeated_by_the_next_update(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = command_settings(tmp_path)
    assert await commands.run(settings, full=True, out=io.StringIO()) == 0
    (writeups / "blue.md").unlink()

    async def broken(self: ChromaVectorIndex) -> None:
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(ChromaVectorIndex, "compact", broken)
        out = io.StringIO()
        assert await commands.run(settings, full=False, out=out) == 1
        assert "no se ha podido compactar" in out.getvalue()

    assert await commands.run(settings, full=False, out=io.StringIO()) == 0
    assert on_disk(tmp_path / "data/rag", "borrame-blue") == []


@pytest.mark.parametrize("before", ["private", "public"])
async def test_what_was_deleted_before_being_local_goes_too(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    monkeypatch.setenv("RAG_SOURCE_WRITEUPS_VISIBILITY", before)
    assert await commands.run(command_settings(tmp_path), full=True, out=io.StringIO()) == 0
    (writeups / "blue.md").unlink()
    assert await commands.run(command_settings(tmp_path), full=False, out=io.StringIO()) == 0

    monkeypatch.setenv("RAG_SOURCE_WRITEUPS_VISIBILITY", "local")
    assert await commands.run(command_settings(tmp_path), full=False, out=io.StringIO()) == 0
    assert on_disk(tmp_path / "data/rag", "borrame-blue") == []


async def test_a_retired_source_leaves_the_index_but_a_mistaken_one_stays(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await commands.run(command_settings(tmp_path), full=True, out=io.StringIO()) == 0
    for name in ("lame.md", "blue.md"):
        (writeups / name).unlink()

    monkeypatch.setenv("RAG_SOURCE_WRITEUPS_VISIBILITY", "pública")
    await commands.run(command_settings(tmp_path), full=False, out=io.StringIO())
    assert on_disk(tmp_path / "data/rag/chroma", "borrame-blue") == ["chroma.sqlite3"]

    # Neither an empty list (a .env that didn't load) nor --source deletes anything on its own.
    monkeypatch.setenv("RAG_SOURCES", "")
    out = io.StringIO()
    assert await commands.run(command_settings(tmp_path), full=False, out=out) == 0
    assert "--drop-retired" in out.getvalue()
    monkeypatch.setenv("RAG_SOURCES", "otra")
    await commands.run(command_settings(tmp_path), full=False, only="corrections", out=out)
    assert on_disk(tmp_path / "data/rag/chroma", "borrame-blue") == ["chroma.sqlite3"]

    monkeypatch.setenv("RAG_SOURCES", "")
    out = io.StringIO()
    settings = command_settings(tmp_path)
    assert await commands.run(settings, full=False, drop_retired=True, out=out) == 0
    assert "ya no están en RAG_SOURCES: writeups" in out.getvalue()
    assert on_disk(tmp_path / "data/rag", "borrame-blue") == []


async def test_an_invalid_name_does_not_stop_the_others(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "writeups,hack-tricks")
    out = io.StringIO()
    assert await commands.run(command_settings(tmp_path), full=True, out=out) == 1
    assert "error de configuración: hack-tricks" in out.getvalue()
    assert on_disk(tmp_path / "data/rag/chroma", "borrame-blue") == ["chroma.sqlite3"]


async def test_a_retired_source_is_compacted_by_the_next_run_if_the_first_failed(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await commands.run(command_settings(tmp_path), full=True, out=io.StringIO()) == 0
    (writeups / "blue.md").unlink()
    other = tmp_path / "data/rag/sources/otra"
    other.mkdir()
    monkeypatch.setenv("RAG_SOURCES", "otra")
    monkeypatch.setenv("RAG_SOURCE_OTRA_PATH", str(other))

    async def broken(self: ChromaVectorIndex) -> None:
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(ChromaVectorIndex, "compact", broken)
        assert await commands.run(command_settings(tmp_path), full=False, out=io.StringIO()) == 1
    assert await commands.run(command_settings(tmp_path), full=False, out=io.StringIO()) == 0
    assert on_disk(tmp_path / "data/rag", "borrame-blue") == []


async def test_a_writeup_of_a_failed_rebuild_leaves_no_trace_once_removed(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = command_settings(tmp_path)
    assert await commands.run(settings, full=True, out=io.StringIO()) == 0

    class DiesAfterTheFirstBatch(FakeEmbedder):
        async def embed_documents(self, documents):  # type: ignore[no-untyped-def]
            self.fail = bool(self.embedded)
            return await super().embed_documents(documents)

    monkeypatch.setattr("app.rag.indexing.STEP_FRAGMENTS", 1)
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: DiesAfterTheFirstBatch())
    (writeups / "aaa.md").write_text(f"# Nuevo\nefimero-aaa {SECTION}")
    assert await commands.run(settings, full=False, out=io.StringIO()) == 1
    (writeups / "aaa.md").unlink()
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder())
    assert await commands.run(settings, full=False, out=io.StringIO()) == 0
    assert on_disk(tmp_path / "data/rag", "efimero-aaa") == []


@pytest.mark.parametrize("why", ["host", "tag", "alias", "provider"])
@pytest.mark.parametrize("visibility", ["local", "private"])
async def test_nothing_but_public_goes_to_a_remote_embeddings_model(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str, visibility: str
) -> None:
    monkeypatch.setenv("RAG_SOURCE_WRITEUPS_VISIBILITY", visibility)
    embedder = FakeEmbedder("x:cloud" if why == "tag" else MODEL)
    embedder.remote = why == "alias"
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: embedder)
    if why == "provider":  # embeddings always go to Ollama, also with a local provider's prefix
        monkeypatch.setenv("PROVIDERS", "lms")
        monkeypatch.setenv("PROVIDER_LMS_BASE_URL", "http://127.0.0.1:1234/v1")
        monkeypatch.setenv("PROVIDER_LMS_LOCAL", "true")
        embedder.model = "lms/emb"
    remote_host = why in ("host", "provider")
    host = "https://ollama.example.com" if remote_host else "http://127.0.0.1:11434"
    settings = command_settings(tmp_path, ollama_base_url=host)
    out = io.StringIO()

    assert await commands.run(settings, full=True, out=out) == 1
    assert embedder.embedded == [] and "no es local" in out.getvalue()

    monkeypatch.setenv("RAG_SOURCE_WRITEUPS_VISIBILITY", "public")
    settings = command_settings(tmp_path, ollama_base_url=host)
    assert await commands.run(settings, full=True, out=io.StringIO()) == 0
    assert embedder.embedded


async def test_a_missing_embeddings_model_is_said_to_be_missing(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    embedder = FakeEmbedder(MODEL)
    embedder.remote, embedder.installed = True, False  # what Ollama says of an unknown one
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: embedder)
    out = io.StringIO()

    assert await commands.run(command_settings(tmp_path), full=True, out=out) == 1

    assert "no está instalado" in out.getvalue() and f"ollama pull {MODEL}" in out.getvalue()
    assert "no es local" not in out.getvalue()
    assert embedder.embedded == []


@pytest.mark.parametrize("change", ["public", "removed"])
async def test_the_local_index_goes_when_no_source_is_local(
    writeups: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    assert await commands.run(command_settings(tmp_path), full=True, out=io.StringIO()) == 0
    path = tmp_path / "data/rag/lexical-local.sqlite3"
    assert path.is_file()

    if change == "public":
        monkeypatch.setenv("RAG_SOURCE_WRITEUPS_VISIBILITY", "public")
    else:
        monkeypatch.setenv("RAG_SOURCES", "")
    assert await commands.run(command_settings(tmp_path), full=False, out=io.StringIO()) == 0
    assert not path.exists()


async def test_a_link_in_place_of_the_new_file_is_removed_not_followed(
    writeups: Path, tmp_path: Path
) -> None:
    victim = tmp_path / "victima"
    victim.write_text("intacto")
    data = tmp_path / "data/rag"
    for name in ("lexical-local.sqlite3.new", "lexical-local.sqlite3.new-journal"):
        (data / name).symlink_to(victim)
    (data / "lexical-local.sqlite3-journal").symlink_to(victim)

    assert await commands.run(command_settings(tmp_path), full=True, out=io.StringIO()) == 0

    assert victim.read_text() == "intacto"
    assert sorted(p.name for p in data.glob("lexical-local*")) == ["lexical-local.sqlite3"]
    with sqlite3.connect(data / "lexical-local.sqlite3") as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


async def test_health_asks_for_the_missing_local_index_without_opening_it(
    client: httpx.AsyncClient, wired: FastAPI, tmp_path: Path
) -> None:
    from app.api.routes import health

    path = tmp_path / "data/rag/lexical-local.sqlite3"
    wired.state.settings = wired.state.settings.model_copy(
        update={"rag_index_dir": str(tmp_path / "data/rag/chroma")}
    )
    wired.state.rag.lexical_local = NeverOpened()
    health._cache.clear()
    assert (await client.get("/api/health")).json()["rag"] == "reindex"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    health._cache.clear()
    assert (await client.get("/api/health")).json()["rag"] == "reindex"  # not indexed as local
    await wired.state.rag.index.set_source_version("hacktricks", "local:")
    health._cache.clear()
    assert (await client.get("/api/health")).json()["rag"] == "on"
