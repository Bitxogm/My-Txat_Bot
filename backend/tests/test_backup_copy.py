"""scripts/lib: the backups never follow a link, nor let a planted journal delete a host file."""

import importlib.util
import os
import shutil
import sqlite3
import struct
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
    spec = importlib.util.spec_from_file_location("safe_copy", LIB / "safe_copy.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bash(function: str, source: Path, out: Path) -> int:
    done = subprocess.run(  # noqa: S603 (fixed script, test arguments)
        [
            "/bin/bash",
            "-c",
            f'source "$1"; {function} "$2" "$3"',
            "-",
            str(LIB / "sqlite.sh"),
            str(source),
            str(out),
        ],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        timeout=20,
    )
    return done.returncode


def archive(data: Path) -> tuple[int, Path]:
    out = data.parent / "copia.tar.gz"
    return bash("rag_index_archive", data, out), out


def backup(path: Path) -> tuple[int, Path]:
    out = path.parents[1] / "copia.db"
    return bash("sqlite_backup", path, out), out


def plant_journal(path: Path, victim: Path) -> None:
    """A database with a hot journal whose super-journal is the victim."""
    path.unlink(missing_ok=True)
    work = victim.parent / "trabajo"
    with closing(sqlite3.connect(work, isolation_level=None)) as db:
        db.execute("PRAGMA page_size = 4096")
        db.execute("CREATE TABLE t (x TEXT)")
        db.executemany("INSERT INTO t VALUES (?)", [("a" * 3000,)] * 50)
        db.execute("PRAGMA cache_size = 2")
        db.execute("BEGIN")
        db.execute("UPDATE t SET x = x || 'b'")
        shutil.copy(work, path)
        shutil.copy(f"{work}-journal", f"{path}-journal")
        db.execute("ROLLBACK")
    name = os.fsencode(victim)
    with open(f"{path}-journal", "ab") as journal:
        journal.write(struct.pack(">I", 0x40000000 // 4096 + 1) + name)
        journal.write(struct.pack(">II", len(name), sum(name)))
        journal.write(bytes.fromhex("d9d505f920a163d7"))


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
    except lib.UnsafePathError:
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


def test_the_planted_journal_would_delete_the_file(data: Path) -> None:
    """The attack works on a normal open: without this, the next test would prove nothing."""
    victim = data.parent / "host/data.bin"
    plant_journal(data / "txatbot.db", victim)
    read(data / "txatbot.db")
    assert not victim.exists()


@pytest.mark.parametrize("name", ["txatbot.db", "rag/chroma/chroma.sqlite3", "rag/lexical.sqlite3"])
def test_a_planted_journal_deletes_nothing(data: Path, name: str) -> None:
    victim = data.parent / "host/data.bin"
    plant_journal(data / name, victim)
    status, out = backup(data / name) if name == "txatbot.db" else archive(data)
    assert status == 1 and not out.exists()
    assert victim.read_text() == SECRET


def test_the_main_database_is_copied_in_use_and_after_a_crash(data: Path) -> None:
    path = data / "txatbot.db"
    database(path, "uno")
    with closing(sqlite3.connect(path)) as live:
        live.execute("PRAGMA journal_mode = WAL")
        live.execute("INSERT INTO t VALUES ('en-el-wal')")
        live.commit()
        status, out = backup(path)
        assert status == 0 and read(out) == ["uno", "en-el-wal"]
        crashed = data / "caida.db"  # as a power cut leaves it: a WAL and no -shm
        shutil.copy(path, crashed)
        shutil.copy(f"{path}-wal", f"{crashed}-wal")
    out.unlink()
    status, out = backup(crashed)
    assert status == 0 and read(out) == ["uno", "en-el-wal"]
    out.unlink()
    status, out = backup(path)  # closed: no WAL left
    assert status == 0 and read(out) == ["uno", "en-el-wal"]


def test_a_link_in_place_of_the_main_database_is_refused(data: Path) -> None:
    (data / "txatbot.db").symlink_to(data.parent / "host/chroma.sqlite3")
    status, out = backup(data / "txatbot.db")
    assert status == 1 and not out.exists()
    assert backup(data / "no-existe.db")[0] == 1


def test_the_check_never_runs_what_the_database_brings(tmp_path: Path) -> None:
    """integrity_check evaluates the CHECKs, and edit() in the sqlite3 client runs a program."""
    path = tmp_path / "copia.db"
    with closing(sqlite3.connect(path)) as db:
        db.create_function("edit", 2, lambda _text, _command: 1, deterministic=True)
        db.execute("CREATE TABLE t (x TEXT CHECK (edit(x, 'touch PWNED')))")
        db.execute("INSERT INTO t VALUES ('a')")
        db.commit()
    client = tmp_path / "bin/sqlite3"
    client.parent.mkdir()
    client.write_text(f"#!/bin/sh\ntouch '{tmp_path}/PWNED'\necho ok\n")
    client.chmod(0o755)

    def check(file: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 (fixed script, test arguments)
            [
                "/bin/bash",
                "-c",
                'source "$1"; sqlite_check "$2"',
                "-",
                str(LIB / "sqlite.sh"),
                str(file),
            ],
            env={"PATH": f"{client.parent}:/usr/bin:/bin"},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=20,
        )

    assert check(path).stdout.strip() != "ok"
    healthy = tmp_path / "sana.db"
    database(healthy, "uno")
    assert check(healthy).stdout.strip() == "ok"
    assert not (tmp_path / "PWNED").exists()
