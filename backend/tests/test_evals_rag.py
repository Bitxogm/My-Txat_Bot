"""eval --rag (docs/specs/rag.md, "Batería"): public sources only, never corrections."""

import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.lock import IndexLock
from app.cli import main
from app.domain.rag import RagChunk
from app.evals.checks import Question, cites_reason
from app.evals.relevance import Relevance, question_metrics
from app.evals.runner import Result, RunInfo, ask, render_report, report_path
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


# --- --private on: the invented writeup, never the real ones ---------------------------------

FIXTURE = Question(id="25", question="¿txat-eval-lab?", private=True, cites="^evalfixture/lab")


@pytest.fixture
def battery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The CLI with an index of a public source, real writeups, private notes and the fixture."""
    env = {"RAG_SOURCES": "hacktricks,notas,writeups,evalfixture"}
    for name, visibility in (("NOTAS", "private"), ("WRITEUPS", "local"), ("EVALFIXTURE", "local")):
        env[f"RAG_SOURCE_{name}_PATH"] = str(tmp_path / "data/rag/sources" / name.lower())
        env[f"RAG_SOURCE_{name}_VISIBILITY"] = visibility
    settings = rag_settings(
        tmp_path, monkeypatch, env=env, rag_index_dir=str(tmp_path / "data/rag/chroma")
    )

    async def fill() -> ChromaVectorIndex:
        index = await filled_index(Path(settings.rag_index_dir))
        for name, text in (("writeups", "Writeup real"), ("evalfixture", "Token de lunabox")):
            await index.replace_source(
                name, MODEL, [fragment("lab", 0.95, text, visibility="local")]
            )
        return index

    index = asyncio.run(fill())
    questions = tmp_path / "questions.yaml"
    questions.write_text(
        "- {id: 9, question: '¿vsftpd 2.3.4?'}\n"
        "- {id: 25, question: '¿txat-eval-lab?', private: true, cites: '^evalfixture/lab'}\n"
    )
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.cli.get_settings", lambda: settings)
    monkeypatch.setattr("app.evals.rag.OllamaEmbedder", lambda *_a, **_k: FakeEmbedder(MODEL))
    llm = _fake_cli(monkeypatch)
    out = tmp_path / "reports"

    def run(*args: str, model: str = "qwen3.5:9b") -> int:
        return main(
            ["eval", "--models", model, "--questions", str(questions), "--out", str(out), *args]
        )

    return SimpleNamespace(run=run, llm=llm, out=out, index=index, settings=settings)


def sent(battery: SimpleNamespace) -> str:
    return "\n".join(m.content for call in battery.llm.calls for m in call[1])


def test_private_on_adds_the_fixture_and_never_the_users_sources(
    battery: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert battery.run("--rag", "on", "--private", "on") == 0

    assert "Token de lunabox" in sent(battery) and "vsftpd 2.3.4 abre" in sent(battery)
    assert "Writeup real" not in sent(battery) and "Nota privada" not in sent(battery)
    [report] = battery.out.glob("*.md")
    assert "evalfixture · lab" in report.read_text() and "writeups" not in report.read_text()

    assert main(["rag-search", "¿txat-eval-lab?", "--private", "on", "--show-text"]) == 0
    shown = capsys.readouterr().out
    assert "Token de lunabox" in shown and "Writeup real" not in shown


def test_without_private_the_question_is_skipped_not_failed(
    battery: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert battery.run("--rag", "on") == 0

    assert len(battery.llm.calls) == 1 and "Token de lunabox" not in sent(battery)
    assert "Omitidas: 25" in capsys.readouterr().out
    [report], [saved] = battery.out.glob("*.md"), battery.out.glob("*.json")
    assert "1/1 superan" in report.read_text() and "omitidas: 25" in report.read_text()
    info = run_from_json(saved.read_text()).info
    assert info is not None and info.skipped == ("25",)


def test_without_the_fixture_indexed_the_question_is_skipped(battery: SimpleNamespace) -> None:
    asyncio.run(battery.index.drop_sources_except({"hacktricks", "writeups"}))
    assert battery.run("--rag", "on", "--private", "on") == 0
    assert len(battery.llm.calls) == 1 and "Writeup real" not in sent(battery)


def test_private_on_without_rag_asks_it_without_fragments(battery: SimpleNamespace) -> None:
    assert battery.run("--private", "on") == 0
    assert len(battery.llm.calls) == 2 and "Token de lunabox" not in sent(battery)


@pytest.mark.parametrize("model", ["qwen3.5:9b-cloud", "x:cloud", "groq/openai/gpt-oss-120b"])
def test_private_on_refuses_a_cloud_model_before_asking(
    battery: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    model: str,
) -> None:
    if model.startswith("groq/"):
        monkeypatch.setattr("app.core.config.Settings.is_local_model", lambda _s, m: "/" not in m)
    code = battery.run("--rag", "on", "--private", "on", model=model)
    assert code == 1 and battery.llm.calls == [] and not battery.out.exists()
    assert model in capsys.readouterr().err


def test_private_on_refuses_an_alias_of_a_cloud_model(
    battery: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    battery.llm.remote_models = {"qwen3.5:9b"}  # a local name, but the server says it is remote
    assert battery.run("--rag", "on", "--private", "on") == 1
    assert battery.llm.calls == [] and not list(battery.out.glob("*"))
    assert "qwen3.5:9b" in capsys.readouterr().err


def test_a_source_turned_public_stays_out_until_it_is_reindexed(
    battery: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for source in battery.settings._rag_sources:
        if source.name == "writeups":
            battery.settings._rag_sources.remove(source)
            battery.settings._rag_sources.append(source.model_copy(update={"visibility": "public"}))
            break
    assert battery.run("--rag", "on", "--private", "on") == 0
    assert "Token de lunabox" in sent(battery) and "Writeup real" not in sent(battery)
    capsys.readouterr()
    assert main(["rag-search", "¿txat-eval-lab?", "--private", "on"]) == 0
    assert "writeups" not in capsys.readouterr().out


def test_labels_and_cites_see_the_source_of_each_fragment() -> None:
    chunk = RagChunk(1, "wstg", "local", "lab", "", "", 0.9, "v", "")
    other = replace(chunk, n=2, source="evalfixture")
    assert cites_reason(FIXTURE, "Sí [1].", (chunk, other)) is not None
    assert cites_reason(FIXTURE, "Sí [2].", (chunk, other)) is None
    result = Result(FIXTURE, "", "Sí [2].", 1.0, [], rag_chunks=(chunk, other))
    metrics = question_metrics(result, {"25": Relevance(("^evalfixture/",))})
    assert metrics is not None and metrics.irrelevant == 1 and metrics.missed is False
