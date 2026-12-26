"""Lexical index of the hybrid RAG search: SQLite FTS5 (ADR-028, docs/specs/rag-hybrid.md).

``lexical.sqlite3`` lives next to Chroma's folder (``data/rag/lexical.sqlite3``), never inside it.
One FTS5 table per public source (``src_<name>``), with the same fragment ids as Chroma, plus a
table with the commit each source was indexed at. Only public sources: FTS5 keeps deleted rows in
its segments until they are merged, so private text (corrections, private sources) could stay on
disk after being deleted. The ``local`` sources have their own file, ``lexical-local.sqlite3``,
never updated in place: :func:`replace_index` builds it anew and swaps it in (ADR-029).

Two modes:

- :class:`LexicalWriter`, only for ``rag-index``/``rag-update`` (backend stopped, under the index
  lock): creates the file with 0600 and ``journal_mode=DELETE`` (no ``-wal``), rebuilds or updates
  a source inside one transaction and compacts at the end (``optimize`` + ``VACUUM``).
- :class:`LexicalReader`, for the backend: read only (``mode=ro`` + ``query_only``) with
  ``temp_store=MEMORY``. A missing, linked, corrupt or locked file raises
  :class:`LexicalIndexError` (logged without any text of the user): the caller falls back to the
  semantic search.

The sqlite3 module is synchronous: every call runs in a worker thread, one at a time.
Table names only come from source names already validated by the configuration, never from
external text; the MATCH expression always goes as a bound parameter.
"""

import asyncio
import logging
import os
import re
import sqlite3
import stat
from collections.abc import AsyncIterator, Callable, Collection, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

from app.domain.rag_query import index_text
from app.ports.vector_index import IndexedFragment

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Same rule as the RAG_SOURCES names and Chroma's collections.
_SOURCE_NAME = re.compile(r"^[a-z0-9]{1,40}$")
_TABLE_NAME = re.compile(r"^src_[a-z0-9]{1,40}$")
TOKENIZE = "unicode61 remove_diacritics 0 tokenchars '-._:/'"
_META = "lexical_sources"
_WRITE_BATCH = 1000


class LexicalIndexError(Exception):
    """The lexical index can't be used (missing, a link, corrupt or locked)."""


@dataclass(frozen=True)
class LexicalHit:
    """A fragment found by a lexical search.

    Attributes:
        fragment_id: Its id in the source (the same as in Chroma).
        path: Relative path of its file.
        heading: Heading path.
        bm25: FTS5 rank: lower is better.
    """

    fragment_id: str
    path: str
    heading: str
    bm25: float


def table_name(source: str) -> str:
    """FTS5 table of a source.

    Args:
        source: Source name, validated by the configuration.

    Returns:
        ``src_<source>``.

    Raises:
        ValueError: The name isn't a valid source name (it would go into the SQL).
    """
    if not _SOURCE_NAME.fullmatch(source):
        raise ValueError(f"Nombre de fuente no válido para el índice léxico: {source!r}")
    return f"src_{source}"


def _sql_text(value: str) -> str:
    """A SQL string literal (PRAGMA values can't be bound as parameters)."""
    return "'" + value.replace("'", "''") + "'"


_SIDECARS = ("-journal", "-wal", "-shm")


def _check_regular(path: Path) -> tuple[int, int]:
    """Refuse a missing file, a link, anything but a regular file or a file with other hard links
    (it could be a file from elsewhere). Returns its (st_dev, st_ino), to check after opening
    that the path still names the same file."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise LexicalIndexError(type(exc).__name__) from exc
    if stat.S_ISLNK(info.st_mode):
        raise LexicalIndexError("symlink")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise LexicalIndexError("not a regular file")
    return info.st_dev, info.st_ino


def _check_sidecars(path: Path) -> None:
    """Refuse a ``-journal``/``-wal``/``-shm`` next to the file that is a link, not regular or
    hard-linked: SQLite would write through it (a regular leftover journal is legitimate)."""
    for suffix in _SIDECARS:
        try:
            info = os.lstat(path.with_name(path.name + suffix))
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise LexicalIndexError(type(exc).__name__) from exc
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise LexicalIndexError(f"unexpected {suffix}")


def _same_file(db: sqlite3.Connection, path: Path, identity: tuple[int, int]) -> None:
    """Close `db` and fail if the path was swapped between the checks and the open."""
    try:
        if _check_regular(path) != identity:
            raise LexicalIndexError("file swapped while opening")
    except BaseException:
        db.close()
        raise


# --- reading (backend) -----------------------------------------------------------------------


class LexicalReader:
    """Read-only access to ``lexical.sqlite3``, opened on first use."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).absolute()
        self._db: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()
        self._warned = False

    def _connect(self) -> sqlite3.Connection:
        if self._db is None:
            identity = _check_regular(self._path)
            db = sqlite3.connect(
                self._path.as_uri() + "?mode=ro", uri=True, check_same_thread=False
            )
            _same_file(db, self._path, identity)
            try:
                db.execute("PRAGMA query_only = 1")
                db.execute("PRAGMA temp_store = MEMORY")
            except BaseException:
                db.close()
                raise
            self._db = db
        return self._db

    def _close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def _guarded(self, work: Callable[[sqlite3.Connection], T]) -> T:
        try:
            result = work(self._connect())
        except (LexicalIndexError, sqlite3.Error) as exc:
            self._close()
            if not self._warned:
                # Only the error's type: the query is the user's message.
                logger.warning("RAG lexical index unavailable: %s", type(exc).__name__)
                self._warned = True
            if isinstance(exc, LexicalIndexError):
                raise
            raise LexicalIndexError(type(exc).__name__) from exc
        self._warned = False
        return result

    async def _run(self, work: Callable[[sqlite3.Connection], T]) -> T:
        async with self._lock:
            return await asyncio.to_thread(self._guarded, work)

    async def versions(self) -> dict[str, str]:
        """Commit each source of the lexical index was built from.

        Returns:
            ``{source: commit}`` ("" for a folder that isn't a pinned git clone).

        Raises:
            LexicalIndexError: The index can't be read.
        """

        def work(db: sqlite3.Connection) -> dict[str, str]:
            rows = db.execute(f"SELECT source, source_version FROM {_META}").fetchall()  # noqa: S608
            return {str(source): str(version) for source, version in rows}

        return await self._run(work)

    async def search(self, source: str, match_expr: str, limit: int) -> list[LexicalHit]:
        """Best fragments of a source for a MATCH expression, by bm25.

        Args:
            source: Source name (validated by the configuration).
            match_expr: Expression from ``fts_match_expression``; bound as a parameter.
            limit: Maximum hits.

        Returns:
            The hits, best first; empty if the source isn't in the lexical index.

        Raises:
            LexicalIndexError: The index can't be read.
        """
        table = table_name(source)
        if limit < 1 or not match_expr:
            return []

        def work(db: sqlite3.Connection) -> list[LexicalHit]:
            known = db.execute(
                f"SELECT 1 FROM {_META} WHERE source = ?",  # noqa: S608
                (source,),
            ).fetchone()
            if known is None:
                return []
            # `table` comes from table_name() (a validated source name), never from the query.
            rows = db.execute(
                f"SELECT fragment_id, path, heading, bm25({table}) AS rank FROM {table}"  # noqa: S608
                f" WHERE {table} MATCH ? ORDER BY rank LIMIT ?",
                (match_expr, limit),
            ).fetchall()
            return [LexicalHit(str(f), str(p), str(h), float(r)) for f, p, h, r in rows]

        return await self._run(work)

    async def close(self) -> None:
        """Close the connection (it reopens on the next call)."""
        async with self._lock:
            await asyncio.to_thread(self._close)


# --- writing (rag-index / rag-update) ----------------------------------------------------------


def _open_for_writing(path: Path, secure_delete: bool) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # O_NOFOLLOW: a planted link is refused instead of written through.
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        raise LexicalIndexError(type(exc).__name__) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise LexicalIndexError("not a regular file")
        os.fchmod(fd, 0o600)
        identity = (info.st_dev, info.st_ino)
    finally:
        os.close(fd)
    _check_sidecars(path)
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=30)
    _same_file(db, path, identity)
    try:
        db.execute("PRAGMA journal_mode = DELETE")
        if secure_delete:
            db.execute("PRAGMA secure_delete = ON")
        # VACUUM's temporary copy goes next to the file: /tmp is a small tmpfs in the container.
        # This PRAGMA is deprecated and global to the process (every connection): acceptable in
        # the short-lived indexing CLI, never in the backend (the reader doesn't use it).
        db.execute("PRAGMA temp_store_directory = " + _sql_text(str(path.parent.absolute())))
        db.execute(
            f"CREATE TABLE IF NOT EXISTS {_META} (source TEXT PRIMARY KEY,"
            " source_version TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
    except sqlite3.Error as exc:
        db.close()
        raise LexicalIndexError(type(exc).__name__) from exc
    except BaseException:
        db.close()
        raise
    return db


def _remove(path: Path) -> None:
    """Delete an index file and its sidecars; a link is removed, never followed."""
    for suffix in ("", *_SIDECARS):
        try:
            os.unlink(path.with_name(path.name + suffix))
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise LexicalIndexError(type(exc).__name__) from exc


async def remove_index(path: Path) -> None:
    """Delete a lexical index (no source uses it any more), and any half-built copy.

    Args:
        path: The index file.

    Raises:
        LexicalIndexError: It can't be deleted.
    """
    await asyncio.to_thread(_remove, path)
    await asyncio.to_thread(_remove, _building(path))


def _building(path: Path) -> Path:
    return path.with_name(path.name + ".new")


@asynccontextmanager
async def replace_index(path: Path) -> AsyncIterator["LexicalWriter"]:
    """Build a lexical index from scratch and swap it in when the block ends without errors, so
    nothing of the previous one stays in its pages. On an error the previous one stays.

    Args:
        path: The index file (``Settings.rag_local_lexical_path``).

    Yields:
        The writer of the new file (0600, ``secure_delete``).

    Raises:
        LexicalIndexError: The file can't be written or replaced.
    """
    building = _building(path)
    await asyncio.to_thread(_remove, building)
    writer = await LexicalWriter.open(building, secure_delete=True)
    try:
        try:
            yield writer
            await writer.compact()
        finally:
            await writer.close()

        def swap() -> None:
            try:
                for suffix in _SIDECARS:  # one left behind would be applied to the new file
                    path.with_name(path.name + suffix).unlink(missing_ok=True)
                os.replace(building, path)
            except OSError as exc:
                raise LexicalIndexError(type(exc).__name__) from exc

        await asyncio.to_thread(swap)
    except BaseException:
        await asyncio.to_thread(_remove, building)
        raise


class LexicalWriter:
    """Write access to a lexical index; only for the indexing commands."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self._lock = asyncio.Lock()
        self._dirty = False

    @classmethod
    async def open(cls, path: str | Path, *, secure_delete: bool = False) -> "LexicalWriter":
        """Open (or create, with 0600) the lexical index for writing.

        Args:
            path: ``lexical.sqlite3`` (``Settings.rag_lexical_path``).
            secure_delete: Overwrite what is deleted with zeros.

        Returns:
            The writer.

        Raises:
            LexicalIndexError: The path is a link, not a regular file or not a usable database.
        """
        return cls(await asyncio.to_thread(_open_for_writing, Path(path), secure_delete))

    async def _run(self, work: Callable[[sqlite3.Connection], T]) -> T:
        async with self._lock:
            try:
                return await asyncio.to_thread(work, self._db)
            except sqlite3.Error as exc:
                raise LexicalIndexError(type(exc).__name__) from exc

    async def versions(self) -> dict[str, str]:
        """``{source: commit}`` of the sources in the lexical index."""

        def work(db: sqlite3.Connection) -> dict[str, str]:
            rows = db.execute(f"SELECT source, source_version FROM {_META}").fetchall()  # noqa: S608
            return {str(source): str(version) for source, version in rows}

        return await self._run(work)

    @asynccontextmanager
    async def _transaction(
        self, source: str, version: str, *, rebuild: bool
    ) -> AsyncIterator["LexicalBatch"]:
        table = table_name(source)

        def begin(db: sqlite3.Connection) -> None:
            db.execute("BEGIN IMMEDIATE")
            if rebuild:
                db.execute(f"DROP TABLE IF EXISTS {table}")
            db.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5("
                "fragment_id UNINDEXED, path UNINDEXED, heading, text,"
                f" tokenize = {_sql_text(TOKENIZE)})"
            )

        def commit(db: sqlite3.Connection) -> None:
            db.execute(
                f"INSERT INTO {_META} (source, source_version, updated_at) VALUES (?, ?, ?)"  # noqa: S608
                " ON CONFLICT(source) DO UPDATE SET source_version = excluded.source_version,"
                " updated_at = excluded.updated_at",
                (source, version, datetime.now(UTC).isoformat()),
            )
            db.execute("COMMIT")

        def rollback(db: sqlite3.Connection) -> None:
            if db.in_transaction:
                db.execute("ROLLBACK")

        await self._run(begin)
        self._dirty = True
        try:
            yield LexicalBatch(self, table)
        except BaseException:
            await self._run(rollback)
            raise
        try:
            await self._run(commit)
        except BaseException:
            await self._run(rollback)
            raise

    def rebuild_source(
        self, source: str, version: str
    ) -> AbstractAsyncContextManager["LexicalBatch"]:
        """Replace a source's table, in one transaction: on an error nothing changes.

        Args:
            source: Public source name.
            version: Commit of the source, recorded when the block ends without errors.

        Returns:
            Async context manager yielding the batch to add fragments to.
        """
        return self._transaction(source, version, rebuild=True)

    def update_source(
        self, source: str, version: str
    ) -> AbstractAsyncContextManager["LexicalBatch"]:
        """Change some paths of a source (``rag-update``), in one transaction.

        Args:
            source: Public source name.
            version: Commit of the source, recorded when the block ends without errors.

        Returns:
            Async context manager yielding the batch (delete_paths, then add).
        """
        return self._transaction(source, version, rebuild=False)

    async def drop_sources_except(self, keep: Collection[str]) -> list[str]:
        """Drop the tables of sources no longer configured as public.

        Args:
            keep: Names of the public sources of RAG_SOURCES.

        Returns:
            The sources dropped.
        """

        def work(db: sqlite3.Connection) -> list[str] | None:
            # Only names that pass _TABLE_NAME ever go into the SQL; rows of the metadata table
            # are deleted through a bound parameter, whatever they contain.
            tables = sorted(
                str(name)
                for (name,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                    " AND sql LIKE 'CREATE VIRTUAL TABLE%'"
                )
                if _TABLE_NAME.fullmatch(str(name)) and str(name)[4:] not in keep
            )
            stale = [
                str(s)
                for (s,) in db.execute(f"SELECT source FROM {_META}")  # noqa: S608
                if s not in keep
            ]
            if not tables and not stale:
                return None
            db.execute("BEGIN IMMEDIATE")
            try:
                for table in tables:
                    db.execute(f"DROP TABLE {table}")
                for source in stale:
                    db.execute(f"DELETE FROM {_META} WHERE source = ?", (source,))  # noqa: S608
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            return [table[4:] for table in tables]

        dropped = await self._run(work)
        if dropped is None:
            return []
        self._dirty = True
        if dropped:
            logger.info("RAG lexical index: dropped %s", ", ".join(dropped))
        return dropped

    async def compact(self) -> None:
        """Merge the FTS5 segments of every table (``optimize``) and ``VACUUM``, so deleted
        rows leave no trace and the file doesn't grow with each update. Nothing if no write."""
        if not self._dirty:
            return

        def work(db: sqlite3.Connection) -> None:
            names = [
                str(name)
                for (name,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                    " AND sql LIKE 'CREATE VIRTUAL TABLE%'"
                )
                if _TABLE_NAME.fullmatch(str(name))
            ]
            for name in names:
                db.execute(f"INSERT INTO {name}({name}) VALUES ('optimize')")  # noqa: S608
            db.execute("VACUUM")

        await self._run(work)
        self._dirty = False

    async def close(self) -> None:
        """Close the file."""
        async with self._lock:
            await asyncio.to_thread(self._db.close)


class LexicalBatch:
    """Writes of one source inside an open transaction of a LexicalWriter."""

    def __init__(self, writer: LexicalWriter, table: str) -> None:
        self._writer = writer
        self._table = table

    async def delete_paths(self, paths: Sequence[str]) -> None:
        """Remove every fragment of these paths (one pass over the table per batch)."""
        if not paths:
            return
        table = self._table

        def work(db: sqlite3.Connection) -> None:
            for start in range(0, len(paths), _WRITE_BATCH):
                batch = list(paths[start : start + _WRITE_BATCH])
                marks = ", ".join("?" * len(batch))
                db.execute(f"DELETE FROM {table} WHERE path IN ({marks})", batch)  # noqa: S608

        await self._writer._run(work)

    async def add(self, fragments: Sequence[IndexedFragment]) -> None:
        """Add fragments; heading and text as `index_text` leaves them (searching only)."""
        if not fragments:
            return
        table = self._table
        rows = [(f.id, f.path, index_text(f.heading), index_text(f.text)) for f in fragments]

        def work(db: sqlite3.Connection) -> None:
            db.executemany(
                f"INSERT INTO {table} (fragment_id, path, heading, text) VALUES (?, ?, ?, ?)",  # noqa: S608
                rows,
            )

        await self._writer._run(work)
