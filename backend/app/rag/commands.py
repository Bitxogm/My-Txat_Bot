"""``app.cli rag-index`` and ``rag-update``: index the folder sources of RAG_SOURCES.

Lives apart from app/cli.py so Chroma (a heavy import) only loads for these commands.
"""

import asyncio
import logging
import os
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TextIO

import httpx

from app.adapters.ollama.embeddings import OllamaEmbedder
from app.adapters.ollama.provider import build_chat_timeout
from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.files import RagSourceError
from app.adapters.rag.lexical import LexicalIndexError, LexicalWriter
from app.adapters.rag.lock import IndexBusyError, IndexLock
from app.adapters.sqlite.database import connect, sqlite_path
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.core.config import RagSourceConfig, Settings
from app.core.errors import ModelNotFoundError, ModelUnavailableError
from app.ports.vector_index import IndexModelMismatchError
from app.rag.corrections import CORRECTIONS, sync_corrections
from app.rag.indexing import IndexReport, index_source, rebuild_local_lexical
from app.rag.visibility import require_local_embedder

logger = logging.getLogger(__name__)

_BUSY = (
    "El índice lo está usando otro proceso (el backend, o otro rag-index). Para el backend y"
    " lánzalo aparte:\n"
    "  docker compose stop backend\n"
    "  docker compose run --rm backend python -m app.cli rag-index\n"
    "  docker compose up -d backend"
)


def _duration(seconds: float) -> str:
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes} min {secs:02d} s" if minutes else f"{secs} s"


def folder_size(path: Path) -> int:
    """Bytes of the regular files under a folder (links not followed); 0 if it is missing."""
    total = 0
    for current, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                info = os.lstat(Path(current) / name)
            except OSError:
                continue
            if not os.path.islink(Path(current) / name):
                total += info.st_size
    return total


def _megabytes(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} MB"


async def _report(
    name: str, work: Coroutine[object, object, IndexReport], say: Callable[[str], None]
) -> bool:
    try:
        report = await work
    except RagSourceError as exc:
        say(f"{name}: carpeta no válida ({exc}). Revisa RAG_SOURCE_*_PATH.")
    except IndexModelMismatchError:
        say(
            f"{name}: está indexada con otro modelo de embeddings; reconstrúyela"
            f" con rag-index --source {name}"
        )
    except (ModelNotFoundError, ModelUnavailableError) as exc:
        say(f"{name}: {exc.message}. El índice anterior queda como estaba.")
    except LexicalIndexError as exc:
        say(
            f"{name}: no se puede escribir el índice léxico ({exc}). Repite el comando;"
            " hasta entonces la fuente se busca solo por significado."
        )
    else:
        say(_summary(report))
        return True
    return False


def _summary(report: IndexReport) -> str:
    kind = "desde cero" if report.full else "incremental"
    version = f", commit {report.source_version[:12]}" if report.source_version else ""
    unit = "correcciones" if report.source == CORRECTIONS else "ficheros"
    parts = [f"{report.files} {unit}"]
    if not report.full:
        parts.append(f"{report.changed} cambiados, {report.removed} borrados")
    parts.append(f"{report.fragments} fragmentos escritos")
    return f"{report.source} ({kind}{version}): {', '.join(parts)} en {_duration(report.seconds)}"


async def run(
    settings: Settings, *, full: bool, only: str | None = None, out: TextIO = sys.stdout
) -> int:
    """Index the configured folder sources and the corrections (all, or `only`), with progress.

    Args:
        settings: Configuration (RAG_* and Ollama).
        full: True for rag-index (rebuild), False for rag-update (incremental).
        only: Name of a single source ("corrections" or one of RAG_SOURCES), or None for all.
        out: Where progress and results go.

    Returns:
        Process exit code: 0 if every source was indexed, 1 otherwise.
    """

    def say(line: str) -> None:
        out.write(line + "\n")
        out.flush()

    for warning in settings.config_warnings:
        say(f"Aviso: {warning}")
    if not settings.rag_index_dir_is_valid:
        say("RAG_INDEX_DIR debe ser una carpeta dentro de data/: no se indexa nada.")
        return 1
    folders = settings.rag_source_list
    with_corrections = only in (None, CORRECTIONS)
    if only is not None:
        folders = [s for s in folders if s.name == only]
        if not folders and not with_corrections:
            names = ", ".join([CORRECTIONS] + [s.name for s in settings.rag_source_list])
            say(f"La fuente {only!r} no existe (fuentes: {names}).")
            return 1

    lock = IndexLock(settings.rag_index_dir)
    try:
        lock.acquire()
    except IndexBusyError:
        say(_BUSY)
        return 1
    try:
        return await _index_all(settings, folders, with_corrections, full, say)
    finally:
        lock.release()


async def _index_all(
    settings: Settings,
    folders: list[RagSourceConfig],
    with_corrections: bool,
    full: bool,
    say: Callable[[str], None],
) -> int:
    index = ChromaVectorIndex(settings.rag_index_dir)
    await index.drop_leftovers()
    # Sources taken out of RAG_SOURCES. One with a mistake in its variables is still there.
    retired = await index.drop_sources_except({CORRECTIONS, *settings.rag_source_names})
    if retired:
        await index.compact()
        say(f"Fuera del índice, ya no están en RAG_SOURCES: {', '.join(retired)}")
    lexical_path, local_path = settings.rag_lexical_path, settings.rag_local_lexical_path
    if lexical_path is None or local_path is None:
        say("El índice léxico debe quedar dentro de data/: no se indexa nada.")
        return 1
    try:
        lexical = await LexicalWriter.open(lexical_path)
    except LexicalIndexError as exc:
        say(f"No se puede abrir {lexical_path} ({exc}): no se indexa nada. ¿Es un enlace?")
        return 1
    status = 1
    try:
        try:
            # Purge first: a source no longer public loses its text even if indexing fails.
            public = [s.name for s in settings.rag_source_list if s.visibility == "public"]
            await lexical.drop_sources_except(public)
            status = await _index_sources(
                settings, index, lexical, folders, with_corrections, full, say
            )
        finally:
            await lexical.compact()
    except LexicalIndexError as exc:
        say(f"Índice léxico: no se ha podido completar ({exc}). Repite rag-index.")
        status = 1
    finally:
        await lexical.close()
    # Always, also with --source: a source that stopped being local must not stay in this file.
    try:
        skipped = await rebuild_local_lexical(
            settings.rag_source_list, settings.rag_sources_dir, local_path, index
        )
        for name in skipped:
            say(f"{name}: fuera del índice léxico local (carpeta no válida).")
    except (LexicalIndexError, OSError) as exc:
        say(f"Índice léxico local: no se ha rehecho ({type(exc).__name__}). Repite rag-index.")
        status = 1
    size = folder_size(Path(settings.rag_index_dir))
    say(f"Índice: {_megabytes(size)} en {settings.rag_index_dir}")
    for label, path in (("léxico", lexical_path), ("léxico local", local_path)):
        if path.is_file():
            say(f"Índice {label}: {_megabytes(path.stat().st_size)} en {path}")
    return status


async def _index_folder(
    settings: Settings,
    source: RagSourceConfig,
    embedder: OllamaEmbedder,
    index: ChromaVectorIndex,
    full: bool,
    say: Callable[[str], None],
    lexical: LexicalWriter,
) -> IndexReport:
    if source.visibility != "public":
        await require_local_embedder(settings, embedder)
    return await index_source(
        source,
        settings.rag_sources_dir,
        embedder,
        index,
        full=full,
        progress=say,
        lexical=lexical,
    )


async def _sync(
    settings: Settings,
    feedback: SqliteFeedbackRepository,
    embedder: OllamaEmbedder,
    index: ChromaVectorIndex,
    full: bool,
) -> IndexReport:
    await require_local_embedder(settings, embedder)
    return await sync_corrections(feedback, embedder, index, full=full)


async def _index_sources(
    settings: Settings,
    index: ChromaVectorIndex,
    lexical: LexicalWriter,
    folders: list[RagSourceConfig],
    with_corrections: bool,
    full: bool,
    say: Callable[[str], None],
) -> int:
    status = 0
    async with httpx.AsyncClient(
        base_url=settings.ollama_base_url,
        timeout=build_chat_timeout(
            settings.ollama_timeout_seconds, settings.ollama_chat_read_timeout_seconds
        ),
    ) as client:
        embedder = OllamaEmbedder(
            client, settings.rag_embed_model, keep_alive=settings.ollama_keep_alive
        )
        for source in folders:
            say(f"==> {source.name} ({source.visibility}) con {embedder.model}")
            if not await _report(
                source.name,
                _index_folder(settings, source, embedder, index, full, say, lexical),
                say,
            ):
                status = 1
        if with_corrections:
            say(f"==> {CORRECTIONS} (private) con {embedder.model}")
            database = Path(sqlite_path(settings.database_url))
            if not await asyncio.to_thread(database.is_file):
                say(f"{CORRECTIONS}: todavía no hay base de datos ({database}), nada que indexar.")
            else:
                db = await connect(str(database))
                try:
                    feedback = SqliteFeedbackRepository(db)
                    if not await _report(
                        CORRECTIONS, _sync(settings, feedback, embedder, index, full), say
                    ):
                        status = 1
                finally:
                    await db.close()
    return status
