"""eval --rag (docs/specs/rag.md, "Batería"): public sources only, never corrections."""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.lock import IndexLock
from app.evals.checks import Question
from app.evals.runner import RunInfo, ask, render_report, report_path
from app.evals.store import run_from_json, run_to_json
from tests.conftest import FakeLLMProvider, make_settings
from tests.test_evals import SPANISH, _fake_cli
from tests.test_rag_chat import MODEL, fragment, rag_settings
from tests.test_rag_indexing import FakeEmbedder

QUESTION = Question(id="9", question="¿vsftpd 2.3.4?")


async def filled_index(path: Path) -> ChromaVectorIndex:
    index = ChromaVectorIndex(path)
    await index.replace_source(
        "hacktricks", MODEL, [fragment("ftp", 0.9, "vsftpd 2.3.4 abre una shell en el 6200")]
    )
    await index.replace_source(
        "notas", MODEL, [fragment("mis", 0.95, "Nota privada", visibility="private")]
    )
    await index.replace_source(
        "corrections", MODEL, [fragment("7", 0.99, "", visibility="private")]
    )
    return index


def cli_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    return rag_settings(
        tmp_path, monkeypatch, rag_index_dir=str(tmp_path / "data" / "rag" / "chroma")
    )


async def test_ask_sends_only_public_fragments_and_keeps_them_without_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = rag_settings(
        tmp_path,
        monkeypatch,
        env={"RAG_SOURCES": "hacktricks,notas", "RAG_SOURCE_NOTAS_PATH": str(tmp_path / "n")},
    )
    rag = SimpleNamespace(
        index=await filled_index(tmp_path / "chroma"),
        embedder=FakeEmbedder(MODEL),
        lexical=None,
        lexical_local=None,
    )
    llm = FakeLLMProvider()
    llm.chunks = [SPANISH]

    result = await ask(llm, "fake:7b", QUESTION, None, settings, rag=rag)

    user = llm.calls[-1][1][-1].content
    assert "abre una shell en el 6200" in user and user.rstrip().endswith("¿vsftpd 2.3.4?")
    assert "Nota privada" not in user
    assert result.rag_chunks is not None
    assert [(c.source, c.text) for c in result.rag_chunks] == [("hacktricks", "")]


async def test_without_rag_nothing_changes() -> None:
    llm = FakeLLMProvider()
    llm.chunks = [SPANISH]

    result = await ask(llm, "fake:7b", QUESTION, None, make_settings())

    assert result.rag_chunks is None
    assert llm.calls[-1][1][-1].content == QUESTION.question


async def test_the_report_and_the_json_keep_the_fragments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = rag_settings(tmp_path, monkeypatch)
    rag = SimpleNamespace(
        index=await filled_index(tmp_path / "chroma"),
        embedder=FakeEmbedder(MODEL),
        lexical=None,
        lexical_local=None,
    )
    llm = FakeLLMProvider()
    llm.chunks = [SPANISH]
    result = await ask(llm, "fake:7b", QUESTION, None, settings, rag=rag)
    info = RunInfo(rag="on (fake-embed, umbral 0.30, hacktricks@abc)")
    at = datetime(2026, 12, 11, 9, 0)

    report = render_report("fake:7b", None, [result], at, info)
    saved = run_from_json(run_to_json("fake:7b", None, at, [result], info))

    assert "RAG on (fake-embed" in report
    assert "- [1] hacktricks · ftp · FTP > vsftpd 2.3.4 · 0.90" in report
    assert saved.info is not None and saved.info.rag == info.rag
    assert saved.answers[0].rag_chunks == result.rag_chunks
    assert report_path(tmp_path, "m", None, at, rag=True).name.endswith("-m-rag.md")


def test_the_cli_refuses_while_the_backend_holds_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.cli import main

    settings = cli_settings(tmp_path, monkeypatch)
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    llm = _fake_cli(monkeypatch)
    backend = IndexLock(settings.rag_index_dir)
    backend.acquire()
    try:
        code = main(["eval", "--models", "qwen3.5:9b", "--only", "6", "--rag", "on"])
    finally:
        backend.release()

    assert code == 1
    assert "necesita el backend parado" in capsys.readouterr().err
    assert llm.calls == []


def test_the_cli_runs_with_rag_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from app.cli import main

    settings = cli_settings(tmp_path, monkeypatch)
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    asyncio.run(filled_index(Path(settings.rag_index_dir)))
    monkeypatch.setattr("app.evals.rag.OllamaEmbedder", lambda *_a, **_k: FakeEmbedder(MODEL))
    llm = _fake_cli(monkeypatch)
    out = tmp_path / "reports"

    code = main(["eval", "--models", "qwen3.5:9b", "--only", "9", "--rag", "on", "--out", str(out)])

    assert code == 0
    assert "abre una shell en el 6200" in llm.calls[-1][1][-1].content
    [saved] = out.glob("*-rag.json")
    info = run_from_json(saved.read_text()).info
    assert (
        info is not None
        and info.rag == "on (embeddinggemma:300m, umbral 0.30, léxico off, hacktricks@abc)"
    )
