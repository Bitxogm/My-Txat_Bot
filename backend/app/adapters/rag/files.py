"""Reading the markdown of a RAG source folder (ADR-027, docs/specs/rag.md).

A source must resolve inside RAG_SOURCES_DIR. Walking it never follows symbolic links (in git a
link is just a blob: a cloned repo could point one at data/txatbot.db or .env and get it indexed
as a public source), reads only regular ``*.md`` files up to a size limit and opens each one with
O_NOFOLLOW, so a file swapped for a link between the check and the read is refused too.

Synchronous file I/O: callers run it off the event loop (``asyncio.to_thread``).
"""

import hashlib
import logging
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 1024 * 1024


class RagSourceError(Exception):
    """The source folder can't be used (missing, or outside RAG_SOURCES_DIR)."""


@dataclass(frozen=True)
class MarkdownFile:
    """One markdown file of a source.

    Attributes:
        path: Path relative to the source folder, with ``/``.
        text: Content, decoded as UTF-8 (invalid bytes replaced).
        sha256: Hash of the raw bytes, to detect changes in ``rag-update``.
    """

    path: str
    text: str
    sha256: str


def resolve_source_dir(sources_dir: str | Path, source_path: str | Path) -> Path:
    """Resolve a source folder and check it stays inside the sources directory.

    Args:
        sources_dir: RAG_SOURCES_DIR (``data/rag/sources``).
        source_path: The source's ``RAG_SOURCE_<NAME>_PATH``, absolute or relative to the
            working directory, like the other paths of the configuration.

    Returns:
        The resolved folder.

    Raises:
        RagSourceError: If either folder doesn't exist, or the source resolves outside the
            sources directory (``..``, an absolute path elsewhere or a link pointing out).
    """
    try:
        root = Path(sources_dir).resolve(strict=True)
        folder = Path(source_path).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RagSourceError(f"no existe la carpeta: {exc.__class__.__name__}") from exc
    if folder == root or not folder.is_relative_to(root):
        raise RagSourceError(f"la carpeta debe estar dentro de {root}")
    if not folder.is_dir():
        raise RagSourceError("no es una carpeta")
    return folder


def _read_regular(name: str, dir_fd: int, max_bytes: int = MAX_FILE_BYTES) -> bytes | None:
    """Bytes of a regular file of an open folder, opened without following links; None if it
    isn't one, has other hard links (it could be a file from outside the folder) or is too big.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except OSError:
        return None  # a link (ELOOP), a vanished file, no permission...
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size > max_bytes:
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
        return data if len(data) <= max_bytes else None
    finally:
        if fd != -1:
            os.close(fd)


def read_regular_file(path: Path, max_bytes: int = MAX_FILE_BYTES) -> bytes | None:
    """Bytes of a small regular file, or None. Neither the file nor its folder may be a link
    (the folder is opened with O_NOFOLLOW and the file relative to it).

    Args:
        path: File to read (e.g. ``<clone>/.git/HEAD``).
        max_bytes: Size limit.

    Returns:
        The bytes, or None if it is missing, a link, not regular or too big.
    """
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        return _read_regular(path.name, dir_fd, max_bytes)
    finally:
        os.close(dir_fd)


def iter_markdown_files(folder: Path) -> Iterator[MarkdownFile]:
    """Every readable markdown file of a resolved source folder, in path order.

    Walks with directory file descriptors (``os.fwalk``) and opens each file relative to its
    folder's descriptor, so a folder swapped for a link during the walk is not followed.
    Hidden folders (``.git``…) and symbolic links are skipped, files and folders alike; so are
    files that aren't regular, have other hard links or are over ``MAX_FILE_BYTES`` (logged,
    without content).

    Args:
        folder: The folder returned by :func:`resolve_source_dir`.

    Yields:
        The markdown files.
    """
    skipped = 0
    for current, dirnames, filenames, dir_fd in os.fwalk(folder, follow_symlinks=False):
        # In place, so fwalk doesn't descend into hidden folders (fwalk never follows links).
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        relative = Path(current).relative_to(folder)
        for name in sorted(filenames):
            if not name.lower().endswith(".md"):
                continue
            data = _read_regular(name, dir_fd)
            if data is None:
                skipped += 1
                continue
            yield MarkdownFile(
                path=(relative / name).as_posix(),
                text=data.decode("utf-8", errors="replace"),
                sha256=hashlib.sha256(data).hexdigest(),
            )
    if skipped:
        logger.warning(
            "RAG source: %d markdown entries skipped (links, not regular, hard links or > 1 MB)",
            skipped,
        )
