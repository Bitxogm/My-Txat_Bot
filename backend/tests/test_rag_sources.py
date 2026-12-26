import os
from pathlib import Path

import pytest

from app.adapters.rag.files import (
    MAX_FILE_BYTES,
    RagSourceError,
    iter_markdown_files,
    resolve_source_dir,
)
from app.core.config import Settings


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_rag_source_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_SOURCES", "hacktricks")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_PATH", "data/rag/sources/hacktricks/src")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_VISIBILITY", "public")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_URL", "https://book.hacktricks.wiki/en/{path}.html")

    [source] = settings().rag_source_list

    assert source.name == "hacktricks"
    assert source.visibility == "public"
    assert source.url_template == "https://book.hacktricks.wiki/en/{path}.html"


def test_rag_source_is_local_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_SOURCES", "notes")
    monkeypatch.setenv("RAG_SOURCE_NOTES_PATH", "data/rag/sources/notes")

    [source] = settings().rag_source_list

    assert source.visibility == "local"
    assert source.url_template == ""


@pytest.mark.parametrize(
    ("variables", "reason"),
    [
        ({}, "falta"),
        ({"RAG_SOURCE_NOTES_VISIBILITY": "publica"}, "VISIBILITY"),
        (
            {
                "RAG_SOURCE_NOTES_URL": "http://example.test/{path}",
                "RAG_SOURCE_NOTES_VISIBILITY": "public",
            },
            "https",
        ),
        (
            {
                "RAG_SOURCE_NOTES_URL": "https://example.test/page",
                "RAG_SOURCE_NOTES_VISIBILITY": "private",
            },
            "{path}",
        ),
    ],
)
def test_broken_rag_source_is_left_out_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], reason: str
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "notes")
    if variables:
        monkeypatch.setenv("RAG_SOURCE_NOTES_PATH", "data/rag/sources/notes")
    for key, value in variables.items():
        monkeypatch.setenv(key, value)

    loaded = settings()

    assert loaded.rag_source_list == []
    assert any("notes" in w and reason in w for w in loaded.config_warnings)


def test_corrections_is_a_reserved_source_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_SOURCES", "corrections")
    monkeypatch.setenv("RAG_SOURCE_CORRECTIONS_PATH", "data/rag/sources/x")

    assert settings().rag_source_list == []


def test_rag_defaults() -> None:
    loaded = settings()

    assert loaded.rag_embed_model == "embeddinggemma:300m"
    assert (loaded.rag_min_score, loaded.rag_max_tokens, loaded.rag_top_k) == (0.30, 2000, 4)


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    root = tmp_path / "sources"
    (root / "ht" / "net").mkdir(parents=True)
    return root


def test_source_inside_the_sources_dir_resolves(sources: Path) -> None:
    assert resolve_source_dir(sources, sources / "ht") == (sources / "ht").resolve()


def test_source_outside_the_sources_dir_is_refused(sources: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()

    with pytest.raises(RagSourceError):
        resolve_source_dir(sources, tmp_path / "elsewhere")
    with pytest.raises(RagSourceError):
        resolve_source_dir(sources, sources / "ht" / ".." / "..")
    with pytest.raises(RagSourceError):
        resolve_source_dir(sources, sources)


def test_link_to_a_folder_outside_is_refused(sources: Path, tmp_path: Path) -> None:
    (tmp_path / "secret").mkdir()
    (sources / "escape").symlink_to(tmp_path / "secret")

    with pytest.raises(RagSourceError):
        resolve_source_dir(sources, sources / "escape")


def test_missing_source_is_refused(sources: Path) -> None:
    with pytest.raises(RagSourceError):
        resolve_source_dir(sources, sources / "nope")


def test_walk_reads_only_regular_markdown(sources: Path, tmp_path: Path) -> None:
    folder = sources / "ht"
    (folder / "README.md").write_text("# Raíz\n")
    (folder / "net" / "ftp.md").write_text("# FTP\n")
    (folder / "net" / ".pyc.md").write_text("# Ficheros .pyc\n")
    (folder / "net" / "notes.txt").write_text("no")
    (folder / ".git").mkdir()
    (folder / ".git" / "x.md").write_text("# oculto\n")
    secret = tmp_path / "txatbot.md"
    secret.write_text("SECRETO")
    (folder / "link.md").symlink_to(secret)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "a.md").write_text("FUERA")
    (folder / "linked-dir").symlink_to(tmp_path / "outside")
    os.mkfifo(folder / "pipe.md")
    (folder / "big.md").write_bytes(b"#" * (MAX_FILE_BYTES + 1))

    files = list(iter_markdown_files(resolve_source_dir(sources, folder)))

    assert [f.path for f in files] == ["README.md", "net/.pyc.md", "net/ftp.md"]
    assert all("SECRETO" not in f.text and "FUERA" not in f.text for f in files)
    assert len(files[0].sha256) == 64


def test_walk_skips_hard_links(sources: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("FUERA")
    os.link(outside, sources / "ht" / "hard.md")

    assert list(iter_markdown_files(resolve_source_dir(sources, sources / "ht"))) == []


@pytest.mark.parametrize("sources_dir", [".", "/", "./data"])
def test_sources_dir_outside_data_disables_rag(
    monkeypatch: pytest.MonkeyPatch, sources_dir: str
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "notes")
    monkeypatch.setenv("RAG_SOURCE_NOTES_PATH", "data/rag/sources/notes")

    loaded = settings(rag_sources_dir=sources_dir)

    assert loaded.rag_source_list == []
    assert any("RAG_SOURCES_DIR" in w for w in loaded.config_warnings)


def test_walk_decodes_invalid_utf8(sources: Path) -> None:
    (sources / "ht" / "bad.md").write_bytes(b"# T\n\xff\xfe texto")

    [file] = iter_markdown_files(resolve_source_dir(sources, sources / "ht"))

    assert "texto" in file.text
