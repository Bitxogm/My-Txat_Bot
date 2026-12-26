"""scripts/lib: the backup of the RAG index never follows a link, not even one planted halfway."""

import importlib.util
import os
import sqlite3
import subprocess
import tarfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import ModuleType

import pytest

LIB = Path(__file__).parents[2] / "scripts" / "lib"
SECRET = "secreto-del-host"


def database(path: Path, text: str) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE t (x TEXT)")
        db.execute("INSERT INTO t VALUES (?)", (text,))
        db.commit()


def read(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as db:
        return [row[0] for row in db.execute("SELECT x FROM t")]


@pytest.fixture
def data(tmp_path: Path) -> Path:
    chroma = tmp_path / "data/rag/chroma"
    (chroma / "seg").mkdir(parents=True)
    (chroma / "seg/data.bin").write_bytes(b"hnsw")
    database(chroma / "chroma.sqlite3", "semantico")
    database(tmp_path / "data/rag/lexical.sqlite3", "lexico")
    host = tmp_path / "host"
    host.mkdir()
    database(host / "chroma.sqlite3", SECRET)
    (host / "data.bin").write_text(SECRET)
    (tmp_path / "out").mkdir()
    return tmp_path / "data"


@pytest.fixture
def lib() -> ModuleType:
    spec = importlib.util.spec_from_file_location("rag_index_copy", LIB / "rag_index_copy.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def archive(data: Path) -> tuple[int, Path]:
    out = data.parent / "copia.tar.gz"
    done = subprocess.run(  # noqa: S603 (fixed script, test arguments)
        [
            "/bin/bash",
            "-c",
            'source "$1"; rag_index_archive "$2" "$3"',
            "-",
            str(LIB / "sqlite.sh"),
            str(data),
            str(out),
        ],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        timeout=20,
    )
    return done.returncode, out


def test_the_archive_has_the_index_also_with_the_databases_in_use(
    data: Path, tmp_path: Path
) -> None:
    with closing(sqlite3.connect(data / "rag/chroma/chroma.sqlite3")) as live:
        live.execute("PRAGMA journal_mode = WAL")
        live.execute("INSERT INTO t VALUES ('en-el-wal')")
        live.commit()
        status, out = archive(data)
    assert status == 0
    with tarfile.open(out) as tar:
        names = {m.name for m in tar.getmembers() if m.isfile()}
        tar.extractall(tmp_path / "restored", filter="data")
    assert names == {"chroma/chroma.sqlite3", "chroma/seg/data.bin", "lexical.sqlite3"}
    assert read(tmp_path / "restored/chroma/chroma.sqlite3") == ["semantico", "en-el-wal"]
    assert read(tmp_path / "restored/lexical.sqlite3") == ["lexico"]


def test_without_an_index_there_is_no_archive(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    status, out = archive(tmp_path / "data")
    assert status == 0 and not out.exists()


@pytest.mark.parametrize(
    "link",
    [
        "rag",
        "rag/chroma",
        "rag/chroma/seg",
        "rag/chroma/seg/data.bin",
        "rag/chroma/chroma.sqlite3",
        "rag/lexical.sqlite3",
        "rag/lexical.sqlite3-journal",
    ],
)
def test_a_link_is_refused(data: Path, link: str) -> None:
    path = data / link
    if path.exists():
        path.rename(data / "apartado")
    path.symlink_to(data.parent / ("host/data.bin" if "." in path.name else "host"))
    status, out = archive(data)
    assert status == 1 and not out.exists()
    assert (data.parent / "host/chroma.sqlite3").exists()


def swap_database(data: Path) -> None:
    path = data / "rag/chroma/chroma.sqlite3"
    path.unlink()
    path.symlink_to(data.parent / "host/chroma.sqlite3")


def swap_folder(data: Path) -> None:
    (data / "rag/chroma").rename(data / "rag/apartada")
    (data / "rag/chroma").symlink_to(data.parent / "host")


@pytest.mark.parametrize("swap", [swap_database, swap_folder])
def test_a_link_planted_right_before_opening_copies_nothing_of_the_host(
    data: Path, lib: ModuleType, monkeypatch: pytest.MonkeyPatch, swap: Callable[[Path], None]
) -> None:
    connect = sqlite3.connect
    swapped = False

    def late(*args: object, **kwargs: object) -> sqlite3.Connection:
        nonlocal swapped
        if not swapped:
            swapped = True
            swap(data)
        return connect(*args, **kwargs)  # type: ignore[call-overload,no-any-return]

    out = data.parent / "out"
    monkeypatch.setattr(sqlite3, "connect", late)
    try:
        lib.copy_index(data, out)
    except lib.UnsafeIndexError:
        assert swap is swap_database
    assert swapped
    for path in out.rglob("*"):
        assert path.is_dir() or SECRET.encode() not in path.read_bytes()
    monkeypatch.undo()
    assert read(data.parent / "host/chroma.sqlite3") == [SECRET]


def test_a_file_swapped_while_listing_is_not_followed(
    data: Path, lib: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    walk = os.fwalk

    def late(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        for step in walk(*args, **kwargs):  # type: ignore[call-overload]
            if "data.bin" in step[2]:
                (data / "rag/chroma/seg/data.bin").unlink()
                (data / "rag/chroma/seg/data.bin").symlink_to(data.parent / "host/data.bin")
            yield step

    monkeypatch.setattr(os, "fwalk", late)
    with pytest.raises(OSError):
        lib.copy_index(data, data.parent / "out")
