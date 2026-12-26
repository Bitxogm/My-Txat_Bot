"""Copy the databases out of data/ for a backup (sqlite_backup and rag_index_archive, sqlite.sh).

    python3 -I safe_copy.py database <file> <new file>
    python3 -I safe_copy.py index <data> <empty folder>

The backend can write in data/, so a compromised one could:

- Swap a folder or a database for a link to another file of the host while the copy runs. Checking
  a path and then opening it leaves that gap: here the folders are pinned with descriptors, nothing
  is opened through a link, and each SQLite is checked once it is already open.
- Leave a rollback journal that names any file of the host as its super-journal: recovering it
  deletes that file. The databases are opened read only, and SQLite then refuses to recover.

Linux only (/proc).

The SQLite files are copied with the backup API; the HNSW ones as they are, so a copy made while
the backend writes may be incomplete (rag-index rebuilds it).
"""

import os
import shutil
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

CHROMA_DB = "chroma.sqlite3"
LEXICAL = ("lexical.sqlite3", "lexical-local.sqlite3")
_SIDE_FILES = ("-journal", "-wal", "-shm")
_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class UnsafePathError(Exception):
    """What is there isn't a plain file or folder of its own."""


def _lstat(name: str, folder: int) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _open_files() -> dict[int, os.stat_result]:
    files = {}
    for fd in map(int, os.listdir("/proc/self/fd")):
        try:
            files[fd] = os.fstat(fd)
        except OSError:
            continue  # the one listdir used: closed, and SQLite may get its number next
    return files


def _check_opened(before: dict[int, os.stat_result], folder: int) -> None:
    """Every file SQLite has opened must be one that is, right now, directly in the folder."""
    own = {(s.st_dev, s.st_ino) for n in os.listdir(folder) if (s := _lstat(n, folder))}
    opened = [info for fd, info in _open_files().items() if fd not in before]
    if not opened or not all(
        stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) in own for info in opened
    ):
        raise UnsafePathError


def copy_database(folder: int, name: str, target: Path) -> bool:
    """Copy a SQLite database with the backup API.

    Args:
        folder: Descriptor of the folder it is in.
        name: File name.
        target: File to create.

    Returns:
        False if there is no such database.

    Raises:
        UnsafePathError: It is a link, or what SQLite opened isn't the file in the folder.
        sqlite3.Error: It can't be read, or it has a journal to recover.
    """
    info = _lstat(name, folder)
    if info is None:
        return False
    # Never opened here to pin it: closing any descriptor of a file drops SQLite's own locks on it.
    sides = [s for suffix in _SIDE_FILES if (s := _lstat(name + suffix, folder))]
    if not all(stat.S_ISREG(s.st_mode) for s in (info, *sides)):
        raise UnsafePathError
    uri = f"file:/proc/self/fd/{folder}/{quote(name)}?mode=ro"
    before = _open_files()
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
        # The first read opens the journal or the WAL too, and the transaction keeps them.
        db.execute("BEGIN")
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
        _check_opened(before, folder)
        os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        with closing(sqlite3.connect(target)) as copy:
            db.backup(copy)
    return True


def _copy_file(folder: int, name: str, target: Path) -> None:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with open(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafePathError
        with open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            shutil.copyfileobj(source, out)


def _raise(error: OSError) -> None:
    raise error


def copy_index(data: Path, target: Path) -> None:
    """Copy ``rag/chroma`` and the lexical indexes; nothing if there is no index.

    Args:
        data: The data folder (its own path is trusted: the backend can't change it).
        target: Empty folder to fill.

    Raises:
        UnsafePathError: There is a link or a special file in the index.
        OSError: A file can't be read (also a folder that is a link).
        sqlite3.Error: A database can't be read.
    """
    try:
        rag = os.open(data / "rag", _FOLDER)
    except FileNotFoundError:
        return
    try:
        try:
            chroma = os.open("chroma", _FOLDER, dir_fd=rag)
        except FileNotFoundError:
            return
        try:
            skipped = {CHROMA_DB, *(CHROMA_DB + suffix for suffix in _SIDE_FILES)}
            for path, folders, files, fd in os.fwalk(".", dir_fd=chroma, onerror=_raise):
                here = target / "chroma" / path
                here.mkdir(mode=0o700)
                for name in folders:
                    info = _lstat(name, fd)
                    if info is None or not stat.S_ISDIR(info.st_mode):
                        raise UnsafePathError
                for name in files:
                    if path != "." or name not in skipped:
                        _copy_file(fd, name, here / name)
            copy_database(chroma, CHROMA_DB, target / "chroma" / CHROMA_DB)
        finally:
            os.close(chroma)
        for name in LEXICAL:
            copy_database(rag, name, target / name)
    finally:
        os.close(rag)


def main(what: str, source: str, target: str) -> None:
    """Run one of the two copies.

    Args:
        what: ``database`` or ``index``.
        source: The database, or the data folder.
        target: File to create, or empty folder to fill.
    """
    if what == "index":
        copy_index(Path(source), Path(target))
        return
    # The folder's own path is trusted, like in copy_index; what is inside it isn't.
    path = Path(source)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if not copy_database(folder, path.name, Path(target)):
            raise FileNotFoundError(source)
    finally:
        os.close(folder)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except UnsafePathError:
        sys.exit("Sin copiar: hay un enlace o un fichero especial donde no debe")
    except (OSError, sqlite3.Error) as exc:
        sys.exit(
            f"Sin copiar: {type(exc).__name__}. Si junto a la base ha quedado un fichero -journal"
            " de un proceso que murió, se recupera al arrancar el backend o con rag-update"
        )
