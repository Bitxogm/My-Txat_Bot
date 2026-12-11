"""Exclusive lock of the RAG index between the backend and the CLI.

Chroma's PersistentClient doesn't support two processes writing the same folder (the HNSW files
can get corrupted), and a process that keeps a client open doesn't see collections another one
swapped. The backend takes this lock at startup and keeps it; ``rag-index``/``rag-update`` refuse
to run while it is held, so folder sources are indexed with the backend stopped.
"""

import fcntl
import os
from pathlib import Path


class IndexBusyError(Exception):
    """Another process (the backend or another rag-index) holds the index."""


def lock_path(index_dir: str | Path) -> Path:
    """The lock file of an index folder: a sibling ``<folder>.lock`` (data/rag/chroma.lock)."""
    folder = Path(index_dir)
    return folder.with_name(folder.name + ".lock")


class IndexLock:
    """flock on the index's lock file, held until ``release`` or the process ends."""

    def __init__(self, index_dir: str | Path) -> None:
        self._path = lock_path(index_dir)
        self._fd: int | None = None

    def acquire(self) -> None:
        """Take the lock without waiting.

        Raises:
            IndexBusyError: Another process holds it.
            OSError: The lock file can't be created (e.g. it is a link).
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise IndexBusyError(str(self._path)) from None
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        """Let the lock go (closing the file releases it)."""
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
