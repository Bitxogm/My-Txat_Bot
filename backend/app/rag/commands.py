"""``app.cli rag-index`` and ``rag-update``: index the folder sources of RAG_SOURCES.

Lives apart from app/cli.py so Chroma (a heavy import) only loads for these commands.
"""

import logging
import os
import sys
from pathlib import Path
from typing import TextIO

import httpx

from app.adapters.ollama.embeddings import OllamaEmbedder
from app.adapters.ollama.provider import build_chat_timeout
from app.adapters.rag.chroma import ChromaVectorIndex
from app.adapters.rag.files import RagSourceError
from app.core.config import Settings
from app.core.errors import ModelNotFoundError, ModelUnavailableError
from app.ports.vector_index import IndexModelMismatchError
from app.rag.indexing import IndexReport, index_source

logger = logging.getLogger(__name__)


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


def _summary(report: IndexReport) -> str:
    kind = "desde cero" if report.full else "incremental"
    version = f", commit {report.source_version[:12]}" if report.source_version else ""
    parts = [f"{report.files} ficheros"]
    if not report.full:
        parts.append(f"{report.changed} cambiados, {report.removed} borrados")
    parts.append(f"{report.fragments} fragmentos escritos")
    return f"{report.source} ({kind}{version}): {', '.join(parts)} en {_duration(report.seconds)}"


async def run(
    settings: Settings, *, full: bool, only: str | None = None, out: TextIO = sys.stdout
) -> int:
    """Index the configured folder sources (all, or `only`) and print progress and a summary.

    Args:
        settings: Configuration (RAG_* and Ollama).
        full: True for rag-index (rebuild), False for rag-update (incremental).
        only: Name of a single source, or None for all of RAG_SOURCES.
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
    sources = settings.rag_source_list
    if only is not None:
        sources = [s for s in sources if s.name == only]
        if not sources:
            names = ", ".join(s.name for s in settings.rag_source_list) or "ninguna"
            say(f"La fuente {only!r} no está en RAG_SOURCES (configuradas: {names}).")
            return 1
    if not sources:
        say("No hay fuentes en RAG_SOURCES (ver backend/.env.example, sección RAG).")
        return 1

    index = ChromaVectorIndex(settings.rag_index_dir)
    await index.drop_leftovers()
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
        for source in sources:
            say(f"==> {source.name} ({source.visibility}) con {embedder.model}")
            try:
                report = await index_source(
                    source, settings.rag_sources_dir, embedder, index, full=full, progress=say
                )
            except RagSourceError as exc:
                say(f"{source.name}: carpeta no válida ({exc}). Revisa RAG_SOURCE_*_PATH.")
                status = 1
            except IndexModelMismatchError:
                say(
                    f"{source.name}: está indexada con otro modelo de embeddings; reconstrúyela"
                    f" con rag-index --source {source.name}"
                )
                status = 1
            except (ModelNotFoundError, ModelUnavailableError) as exc:
                say(f"{source.name}: {exc.message}. El índice anterior queda como estaba.")
                status = 1
            else:
                say(_summary(report))
    size = folder_size(Path(settings.rag_index_dir))
    say(f"Índice: {_megabytes(size)} en {settings.rag_index_dir}")
    return status
