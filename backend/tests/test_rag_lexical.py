import io
import logging
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.lexical import (
    LexicalIndexError,
    LexicalReader,
    LexicalWriter,
    table_name,
)
from app.domain.rag_query import fts_match_expression, parse_query
from app.ports.vector_index import IndexedFragment
from app.rag import commands
from app.rag.indexing import index_source
from tests.test_rag_indexing import (
    COMMIT,
    SECTION,
    FakeEmbedder,
    command_settings,
    config,
    sources,  # noqa: F401
)

OTHER = "0" * 40


def fragment(path: str, n: int, text: str) -> IndexedFragment:
    return IndexedFragment(f"{path}#{n}", text, [], path, "H", "", "public", "h", COMMIT)


async def build(path: Path, source: str = "hacktricks", version: str = COMMIT) -> None:
    writer = await LexicalWriter.open(path)
    async with writer.rebuild_source(source, version) as batch:
        await batch.add([fragment("net/ftp.md", 0, "vsftpd 2.3.4 abre una shell en el 6200")])
        await batch.add([fragment("nfs.md", 0, "showmount -e para ver los exports")])
    await writer.compact()
    await writer.close()


async def search(reader: LexicalReader, text: str, source: str = "hacktricks") -> list[str]:
    expression = fts_match_expression(parse_query(text).terms)
    assert expression is not None
    return [hit.fragment_id for hit in await reader.search(source, expression, 10)]


# --- the file ---------------------------------------------------------------------------------


async def test_build_and_search(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)
    reader = LexicalReader(path)

    assert await search(reader, "¿Qué tiene vsftpd 2.3.4?") == ["net/ftp.md#0"]
    assert await search(reader, "showmount") == ["nfs.md#0"]
    assert await search(reader, "superrecon-ng-pro") == []
    assert await search(reader, "vsftpd", source="otra") == []
    assert await reader.versions() == {"hacktricks": COMMIT}
    await reader.close()


async def test_trailing_punctuation_does_not_hide_an_anchor(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    writer = await LexicalWriter.open(path)
    async with writer.rebuild_source("hacktricks", COMMIT) as batch:
        await batch.add(
            [
                fragment("ftp.md", 0, "La versión vulnerable es vsftpd 2.3.4."),
                fragment("lfi.md", 0, "Prueba a leer /etc/passwd: si sale, hay LFI."),
                fragment("nmap.md", 0, "Todos los puertos con nmap -p-."),
            ]
        )
    await writer.close()
    reader = LexicalReader(path)

    assert parse_query("vsftpd 2.3.4").anchors == {"2.3.4"}
    assert await search(reader, "2.3.4") == ["ftp.md#0"]
    assert parse_query("/etc/passwd").anchors == {"/etc/passwd"}
    assert await search(reader, "/etc/passwd") == ["lfi.md#0"]
    assert await search(reader, "-p-") == ["nmap.md#0"]
    assert await search(reader, "-p") == ["nmap.md#0"]


async def test_file_is_private_and_without_wal(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(os.listdir(tmp_path)) == ["lexical.sqlite3"]
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


async def test_existing_file_gets_0600(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    path.touch(mode=0o644)
    path.chmod(0o644)

    await (await LexicalWriter.open(path)).close()

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def test_a_linked_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.sqlite3"
    await build(target)
    link = tmp_path / "lexical.sqlite3"
    link.symlink_to(target)

    with pytest.raises(LexicalIndexError):
        await LexicalWriter.open(link)
    with pytest.raises(LexicalIndexError):
        await LexicalReader(link).versions()


async def test_a_hard_linked_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.sqlite3"
    await build(target)
    path = tmp_path / "lexical.sqlite3"
    os.link(target, path)

    with pytest.raises(LexicalIndexError):
        await LexicalWriter.open(path)
    with pytest.raises(LexicalIndexError):
        await LexicalReader(path).versions()


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
async def test_a_planted_sidecar_link_is_refused(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)
    target = tmp_path / "elsewhere"
    path.with_name(path.name + suffix).symlink_to(target)

    with pytest.raises(LexicalIndexError):
        await LexicalWriter.open(path)
    assert not target.exists()


async def test_a_regular_leftover_journal_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)
    (tmp_path / "lexical.sqlite3-journal").write_bytes(b"")

    await (await LexicalWriter.open(path)).close()


async def test_manipulated_metadata_never_reaches_the_sql(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)
    with sqlite3.connect(path) as db:
        for evil in ("Hacktricks", "x; DROP TABLE src_hacktricks", "../src_hacktricks", "src_"):
            db.execute("INSERT INTO lexical_sources VALUES (?, '', '')", (evil,))
        db.execute('CREATE TABLE "src_Evil; x" (a)')
    writer = await LexicalWriter.open(path)

    assert await writer.drop_sources_except(["hacktricks"]) == []
    await writer.close()

    assert await LexicalReader(path).versions() == {"hacktricks": COMMIT}
    with sqlite3.connect(path) as db:
        names = {n for (n,) in db.execute("SELECT name FROM sqlite_master")}
    assert "src_hacktricks" in names and "src_Evil; x" in names


@pytest.mark.parametrize("state", ["missing", "corrupt"])
async def test_reading_a_broken_index_fails_in_a_controlled_way(
    tmp_path: Path, state: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "lexical.sqlite3"
    if state == "corrupt":
        path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    reader = LexicalReader(path)

    with caplog.at_level(logging.WARNING), pytest.raises(LexicalIndexError):
        await reader.search("hacktricks", fts_match_expression(["vsftpd"]) or "", 5)
    with pytest.raises(LexicalIndexError):
        await reader.versions()

    assert len(caplog.records) == 1  # warned once, with no text of the query
    assert "vsftpd" not in caplog.text
    assert not path.exists() or state == "corrupt"  # read mode never creates it


async def test_the_reader_cannot_write(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)
    reader = LexicalReader(path)

    with pytest.raises(LexicalIndexError):
        await reader._run(lambda db: db.execute("DELETE FROM lexical_sources"))
    assert await reader.versions() == {"hacktricks": COMMIT}


def test_table_names_only_from_valid_source_names() -> None:
    assert table_name("hacktricks") == "src_hacktricks"
    for bad in ("x; DROP TABLE y", "Hack", "a-b", "", "x" * 41):
        with pytest.raises(ValueError):
            table_name(bad)


async def test_failed_rebuild_keeps_the_previous_table(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)
    writer = await LexicalWriter.open(path)

    with pytest.raises(RuntimeError):
        async with writer.rebuild_source("hacktricks", OTHER) as batch:
            await batch.add([fragment("otro.md", 0, "otro texto")])
            raise RuntimeError
    await writer.close()

    reader = LexicalReader(path)
    assert await reader.versions() == {"hacktricks": COMMIT}
    assert await search(reader, "vsftpd") == ["net/ftp.md#0"]


async def test_drop_sources_except(tmp_path: Path) -> None:
    path = tmp_path / "lexical.sqlite3"
    await build(path)
    await build(path, source="old")
    writer = await LexicalWriter.open(path)

    assert await writer.drop_sources_except(["hacktricks"]) == ["old"]
    await writer.compact()
    await writer.close()

    assert await LexicalReader(path).versions() == {"hacktricks": COMMIT}
    assert b"showmount" in path.read_bytes()  # hacktricks keeps its text
    with sqlite3.connect(path) as db:
        names = {n for (n,) in db.execute("SELECT name FROM sqlite_master")}
    assert not any(n.startswith("src_old") for n in names)


# --- indexing ---------------------------------------------------------------------------------


async def run(folder: Path, tmp_path: Path, *, full: bool, visibility: str = "public"):
    index = ChromaVectorIndex(tmp_path / "chroma")
    writer = await LexicalWriter.open(tmp_path / "lexical.sqlite3")
    try:
        report = await index_source(
            config(folder, visibility), folder, FakeEmbedder(), index, full=full,
            progress=lambda _: None, lexical=writer,
        )  # fmt: skip
        await writer.compact()
    finally:
        await writer.close()
    return report, index


async def lexical_ids(tmp_path: Path) -> set[str]:
    with sqlite3.connect(tmp_path / "lexical.sqlite3") as db:
        return {i for (i,) in db.execute("SELECT fragment_id FROM src_hacktricks")}


async def chroma_ids(index: ChromaVectorIndex) -> set[str]:
    hits = await index.search(["hacktricks"], "fake-embed", [1.0, 0.0], limit=100)
    return {h.fragment_id for h in hits}


async def test_rag_index_writes_the_lexical_part_with_the_same_ids(
    sources: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    _, index = await run(sources, tmp_path, full=True)

    ids = await lexical_ids(tmp_path)
    assert ids == await chroma_ids(index) and len(ids) == 3
    reader = LexicalReader(tmp_path / "lexical.sqlite3")
    assert await reader.versions() == {"hacktricks": COMMIT}
    assert [i.source_version for i in await index.sources()] == [COMMIT]
    assert await search(reader, "vsftpd 2.3.4") == ["net/ftp.md#1"]


async def test_a_private_source_never_reaches_the_lexical_index(
    sources: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    await run(sources, tmp_path, full=True, visibility="private")

    assert await LexicalReader(tmp_path / "lexical.sqlite3").versions() == {}
    assert b"vsftpd" not in (tmp_path / "lexical.sqlite3").read_bytes()


async def test_rag_update_changes_and_deletes_by_path(
    sources: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    await run(sources, tmp_path, full=True)
    src = sources / "ht" / "src"
    (src / "README.md").unlink()
    (src / "net" / "ftp.md").write_text(f"# FTP\n{SECTION}cambio")
    (src / "new.md").write_text(f"# Nuevo\nproftpd 1.3.5 {SECTION}")

    report, index = await run(sources, tmp_path, full=False)

    assert (report.full, report.changed, report.removed) == (False, 2, 1)
    ids = await lexical_ids(tmp_path)
    assert ids == await chroma_ids(index) == {"net/ftp.md#0", "new.md#0"}
    reader = LexicalReader(tmp_path / "lexical.sqlite3")
    assert await search(reader, "vsftpd 2.3.4") == []
    assert await search(reader, "proftpd 1.3.5") == ["new.md#0"]
    assert b"vsftpd 2.3.4" not in (tmp_path / "lexical.sqlite3").read_bytes()  # optimize+VACUUM


async def test_rag_update_rebuilds_a_missing_lexical_part_without_embedding(
    sources: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    await run(sources, tmp_path, full=True)
    (tmp_path / "lexical.sqlite3").unlink()

    report, index = await run(sources, tmp_path, full=False)

    assert report.changed == 0
    assert await lexical_ids(tmp_path) == await chroma_ids(index)
    assert await LexicalReader(tmp_path / "lexical.sqlite3").versions() == {"hacktricks": COMMIT}


async def test_a_half_done_update_is_caught_by_the_next_one(
    sources: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    from app.core.errors import ModelUnavailableError

    await run(sources, tmp_path, full=True)
    (sources / "ht" / "src" / "README.md").write_text(f"# Cambio\n{SECTION}")
    index = ChromaVectorIndex(tmp_path / "chroma")
    writer = await LexicalWriter.open(tmp_path / "lexical.sqlite3")
    with pytest.raises(ModelUnavailableError):
        await index_source(
            config(sources), sources, FakeEmbedder(fail=True), index, full=False,
            progress=lambda _: None, lexical=writer,
        )  # fmt: skip
    await writer.close()

    [info] = await index.sources()
    assert info.source_version != COMMIT  # no longer matches the lexical part: /api/health
    report, index = await run(sources, tmp_path, full=False)
    assert await lexical_ids(tmp_path) == await chroma_ids(index)
    assert [i.source_version for i in await index.sources()] == [COMMIT]
    assert report.changed == 1


async def test_a_source_turned_private_is_purged_even_if_indexing_fails(
    sources: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "hacktricks")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_PATH", str(sources / "ht" / "src"))
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_VISIBILITY", "private")
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder(fail=True))
    path = tmp_path / "data" / "rag" / "lexical.sqlite3"
    await build(path)
    out = io.StringIO()

    assert await commands.run(command_settings(tmp_path), full=True, out=out) == 1

    assert "El índice anterior queda como estaba" in out.getvalue()
    assert await LexicalReader(path).versions() == {}
    assert b"vsftpd" not in path.read_bytes()  # purged and vacuumed


async def test_command_writes_and_prunes_the_lexical_index(
    sources: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "hacktricks")
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_PATH", str(sources / "ht" / "src"))
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_VISIBILITY", "public")
    monkeypatch.setattr(commands, "OllamaEmbedder", lambda *a, **k: FakeEmbedder())
    settings = command_settings(tmp_path)
    path = tmp_path / "data" / "rag" / "lexical.sqlite3"
    assert settings.rag_lexical_path == path
    await build(path, source="retired")
    out = io.StringIO()

    assert await commands.run(settings, full=True, out=out) == 0

    assert "Índice léxico:" in out.getvalue()
    assert await LexicalReader(path).versions() == {"hacktricks": COMMIT}

    # The source turns private: rag-update drops its lexical table.
    monkeypatch.setenv("RAG_SOURCE_HACKTRICKS_VISIBILITY", "private")
    assert await commands.run(command_settings(tmp_path), full=False, out=io.StringIO()) == 0
    assert await LexicalReader(path).versions() == {}
    assert b"vsftpd" not in path.read_bytes()


async def test_command_refuses_a_linked_lexical_index(
    sources: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_SOURCES", "")
    settings = command_settings(tmp_path)
    path = tmp_path / "data" / "rag" / "lexical.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(tmp_path / "data" / "elsewhere")
    out = io.StringIO()

    assert await commands.run(settings, full=True, out=out) == 1
    assert "lexical.sqlite3 (OSError)" in out.getvalue()
    assert not (tmp_path / "data" / "elsewhere").exists()
    # A link that resolves outside data/ isn't even a valid path.
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert await commands.run(settings, full=True, out=io.StringIO()) == 1


def test_lexical_path_is_next_to_the_index_and_inside_data(tmp_path: Path) -> None:
    settings = command_settings(tmp_path)
    assert settings.rag_lexical is True
    assert settings.rag_lexical_path == tmp_path / "data" / "rag" / "lexical.sqlite3"
    assert (
        command_settings(tmp_path, rag_index_dir=str(tmp_path / "chroma")).rag_lexical_path is None
    )
    # data/chroma -> data/lexical.sqlite3, still inside data/.
    inside = command_settings(tmp_path, rag_index_dir=str(tmp_path / "data" / "chroma"))
    assert inside.rag_lexical_path == tmp_path / "data" / "lexical.sqlite3"
