import io
from collections.abc import Sequence
from pathlib import Path

import pytest

from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.files import RagSourceError
from app.core.config import RagSourceConfig, Settings
from app.core.errors import ModelUnavailableError
from app.ports.embeddings import EmbeddingDocument
from app.ports.vector_index import IndexModelMismatchError
from app.rag import commands
from app.rag.indexing import index_source, source_version

COMMIT = "15530bc0a5bfe23279eccaef373b14c6b0961cdd"
SECTION = "Texto suficiente para pasar del mínimo de caracteres de una sección del troceado. " * 2


class FakeEmbedder:
    """Vector by the first letter of the text, so searches are predictable."""

    def __init__(self, model: str = "fake-embed", fail: bool = False) -> None:
        self.model = model
        self.fail = fail
        self.remote = False
        self.installed = True
        self.embedded: list[str] = []

    async def is_installed(self) -> bool:
        return self.installed

    async def is_remote(self) -> bool:
        return self.remote

    async def embed_documents(self, documents: Sequence[EmbeddingDocument]) -> list[list[float]]:
        if self.fail:
            raise ModelUnavailableError
        self.embedded.extend(d.title for d in documents)
        return [[1.0, float(len(d.text) % 7)] for d in documents]

    async def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0]


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    folder = tmp_path / "data" / "rag" / "sources" / "ht" / "src"
    (folder / "net").mkdir(parents=True)
    (folder / "net" / "ftp.md").write_text(f"# FTP\n{SECTION}\n## vsftpd 2.3.4\n{SECTION}")
    (folder / "README.md").write_text(f"# Inicio\n{SECTION}")
    git = tmp_path / "data" / "rag" / "sources" / "ht" / ".git"
    git.mkdir()
    (git / "HEAD").write_text(COMMIT + "\n")
    return tmp_path / "data" / "rag" / "sources"


def config(path: Path, visibility: str = "public") -> RagSourceConfig:
    return RagSourceConfig(
        name="hacktricks",
        path=str(path / "ht" / "src"),
        visibility=visibility,  # type: ignore[arg-type]
        url_template="https://book.test/en/{path}.html",
    )


async def run(sources: Path, index, embedder, full: bool, lines: list[str] | None = None):
    return await index_source(
        config(sources),
        sources,
        embedder,
        index,
        full=full,
        progress=(lines if lines is not None else []).append,
    )


async def test_full_index_writes_fragments_with_metadata(sources: Path, tmp_path: Path) -> None:
    index = ChromaVectorIndex(tmp_path / "chroma")
    embedder = FakeEmbedder()
    lines: list[str] = []

    report = await run(sources, index, embedder, full=True, lines=lines)

    assert (report.full, report.files, report.fragments, report.source_version) == (
        True,
        2,
        3,
        COMMIT,
    )
    assert "FTP > vsftpd 2.3.4" in embedder.embedded
    assert lines and "2/2 ficheros" in lines[-1]
    [info] = await index.sources()
    assert (info.source, info.embed_model, info.fragments) == ("hacktricks", "fake-embed", 3)
    hits = await index.search(["hacktricks"], "fake-embed", [1.0, 0.0], limit=10)
    ftp = next(h for h in hits if h.path == "net/ftp.md")
    assert ftp.url == "https://book.test/en/net/ftp.html"
    assert (ftp.visibility, ftp.source_version) == ("public", COMMIT)


async def test_update_only_reindexes_changed_and_removes_deleted(
    sources: Path, tmp_path: Path
) -> None:
    index = ChromaVectorIndex(tmp_path / "chroma")
    await run(sources, index, FakeEmbedder(), full=True)
    (sources / "ht" / "src" / "README.md").unlink()
    (sources / "ht" / "src" / "net" / "ftp.md").write_text(f"# FTP\n{SECTION}cambio")
    (sources / "ht" / "src" / "new.md").write_text(f"# Nuevo\n{SECTION}")
    embedder = FakeEmbedder()

    report = await run(sources, index, embedder, full=False)

    assert (report.full, report.changed, report.removed) == (False, 2, 1)
    assert sorted(embedder.embedded) == ["FTP", "Nuevo"]
    assert set(await index.file_hashes("hacktricks")) == {"net/ftp.md", "new.md"}


async def test_update_without_changes_embeds_nothing(sources: Path, tmp_path: Path) -> None:
    index = ChromaVectorIndex(tmp_path / "chroma")
    await run(sources, index, FakeEmbedder(), full=True)
    embedder = FakeEmbedder()

    report = await run(sources, index, embedder, full=False)

    assert (report.changed, report.removed, report.fragments) == (0, 0, 0)
    assert embedder.embedded == []


async def test_update_of_a_new_source_is_a_full_index(sources: Path, tmp_path: Path) -> None:
    report = await run(sources, ChromaVectorIndex(tmp_path / "chroma"), FakeEmbedder(), full=False)

    assert report.full is True


async def test_failed_rebuild_keeps_the_previous_index(sources: Path, tmp_path: Path) -> None:
    index = ChromaVectorIndex(tmp_path / "chroma")
    await run(sources, index, FakeEmbedder(), full=True)

    with pytest.raises(ModelUnavailableError):
        await run(sources, index, FakeEmbedder(fail=True), full=True)

    assert [(i.source, i.fragments) for i in await index.sources()] == [("hacktricks", 3)]


async def test_update_with_another_model_is_refused(sources: Path, tmp_path: Path) -> None:
    index = ChromaVectorIndex(tmp_path / "chroma")
    await run(sources, index, FakeEmbedder("old"), full=True)
    (sources / "ht" / "src" / "README.md").write_text(f"# Cambio\n{SECTION}")

    with pytest.raises(IndexModelMismatchError):
        await run(sources, index, FakeEmbedder("new"), full=False)


async def test_folder_outside_sources_is_refused(sources: Path, tmp_path: Path) -> None:
    outside = RagSourceConfig(name="x", path=str(tmp_path), visibility="public")

    with pytest.raises(RagSourceError):
        await index_source(
            outside, sources, FakeEmbedder(), ChromaVectorIndex(tmp_path / "c"), full=True,
            progress=lambda _: None,
        )  # fmt: skip


def test_source_version_needs_a_pinned_commit(sources: Path) -> None:
    folder = (sources / "ht" / "src").resolve()
    root = sources.resolve()

    assert source_version(folder, root) == COMMIT
    (sources / "ht" / ".git" / "HEAD").write_text("ref: refs/heads/master\n")
    assert source_version(folder, root) == ""


def test_source_version_ignores_a_linked_git_folder(sources: Path, tmp_path: Path) -> None:
    git = sources / "ht" / ".git"
    (git / "HEAD").unlink()
    git.rmdir()
    elsewhere = tmp_path / "fake-git"
    elsewhere.mkdir()
    (elsewhere / "HEAD").write_text(COMMIT)
    git.symlink_to(elsewhere)

    assert source_version((sources / "ht" / "src").resolve(), sources.resolve()) == ""


def command_settings(tmp_path: Path, **values: object) -> Settings:
    defaults: dict[str, object] = {
        "database_url": f"sqlite:///{tmp_path / 'data' / 'txatbot.db'}",
        "rag_sources_dir": str(tmp_path / "data" / "rag" / "sources"),
        "rag_index_dir": str(tmp_path / "data" / "rag" / "chroma"),
    }
    return Settings(_env_file=None, **{**defaults, **values})  # type: ignore[call-arg]


async def test_command_indexes_and_reports(
    sources: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "hacktricks")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_PATH", str(sources / "ht" / "src"))
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_VISIBILITY", "public")
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder())
    out = io.StringIO()

    status = await commands.run(command_settings(tmp_path), full=True, out=out)

    assert status == 0
    text = out.getvalue()
    assert "hacktricks (desde cero, commit 15530bc0a5bf): 2 ficheros" in text
    assert "Índice:" in text


async def test_command_unknown_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_SOURCES", "")
    out = io.StringIO()

    status = await commands.run(command_settings(tmp_path), full=True, only="nope", out=out)

    assert status == 1
    assert "no existe" in out.getvalue()


async def test_command_reports_a_down_embeddings_model(
    sources: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "hacktricks")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_PATH", str(sources / "ht" / "src"))
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder(fail=True))
    out = io.StringIO()

    status = await commands.run(command_settings(tmp_path), full=True, out=out)

    assert status == 1
    assert "El índice anterior queda como estaba" in out.getvalue()


async def test_command_refuses_an_index_dir_outside_data(tmp_path: Path) -> None:
    out = io.StringIO()

    status = await commands.run(
        command_settings(tmp_path, rag_index_dir=str(tmp_path)), full=True, out=out
    )

    assert status == 1
    assert "RAG_INDEX_DIR" in out.getvalue()


async def test_command_refuses_while_the_index_is_locked(
    sources: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.adapters.rag.lock import IndexLock

    monkeypatch.setenv("RAG_SOURCES", "hacktricks")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_PATH", str(sources / "ht" / "src"))
    settings = command_settings(tmp_path)
    held = IndexLock(settings.rag_index_dir)
    held.acquire()
    out = io.StringIO()
    try:
        status = await commands.run(settings, full=True, out=out)
    finally:
        held.release()

    assert status == 1
    assert "docker compose stop backend" in out.getvalue()


async def test_command_indexes_the_corrections_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.adapters.sqlite.database import connect

    monkeypatch.setenv("RAG_SOURCES", "")
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder())
    settings = command_settings(tmp_path)
    out = io.StringIO()

    assert await commands.run(settings, full=True, out=out) == 0
    assert "corrections: todavía no hay base de datos" in out.getvalue()

    db = await connect(str(tmp_path / "data" / "txatbot.db"))
    await db.close()
    out = io.StringIO()
    assert await commands.run(settings, full=False, only="corrections", out=out) == 0
    assert "corrections (desde cero): 0 correcciones" in out.getvalue()
