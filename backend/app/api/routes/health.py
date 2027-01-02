"""Health check for Docker and the frontend."""

import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.adapters.rag.lexical import LexicalIndexError
from app.api.dependencies import get_app_settings, get_llm_provider, get_rag
from app.core.config import Settings
from app.ports.llm import LLMProvider
from app.ports.vector_index import SourceIndexInfo
from app.rag.indexing import LOCAL_VERSION
from app.rag.runtime import RagRuntime

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

RagStatus = Literal["on", "off", "reindex"]


class HealthResponse(BaseModel):
    status: Literal["ok"]
    ollama: Literal["up", "down"]
    # off: no sources or no index (or in use by rag-index); reindex: a source was indexed with
    # another embeddings model and is left out of the searches until rag-index (ADR-027), or a
    # public source's lexical part is missing or at another commit than Chroma's (ADR-028).
    rag: RagStatus


# /api/health needs no session: the index is read at most once a minute, so flooding it can't
# slow down the chat's searches (they share the index lock).
_CACHE_SECONDS = 60.0
_cache: dict[int, tuple[float, RagStatus]] = {}


async def _rag_status(rag: RagRuntime | None, settings: Settings) -> RagStatus:
    # Without sources there is nothing to look up but the corrections: saying "on" would hide
    # that RAG_SOURCES is missing.
    if rag is None or not settings.rag_source_list:
        return "off"
    now = time.monotonic()
    cached = _cache.get(id(rag))
    if cached is not None and now - cached[0] < _CACHE_SECONDS:
        return cached[1]
    status = await _read_status(rag, settings)
    _cache.clear()
    _cache[id(rag)] = (now, status)
    return status


async def _read_status(rag: RagRuntime, settings: Settings) -> RagStatus:
    try:
        sources = await rag.index.sources()
    except Exception as exc:  # the health check never fails because of the RAG
        logger.warning("RAG index unreadable: %s", type(exc).__name__)
        return "off"
    if any(s.embed_model != rag.embedder.model for s in sources):
        return "reindex"
    return "reindex" if await _lexical_behind(rag, settings, sources) else "on"


async def _lexical_behind(
    rag: RagRuntime, settings: Settings, sources: list[SourceIndexInfo]
) -> bool:
    """Whether a public source in Chroma lacks its lexical part or has it at another commit."""
    if not settings.rag_lexical:
        return False
    # The local sources' index is only opened by a search of a local model (ADR-029): here, just
    # whether it is there.
    local = {s.name for s in settings.rag_source_list if s.visibility == "local"}
    path = settings.rag_local_lexical_path
    mine = [s for s in sources if s.source in local]
    if mine and (path is None or not path.is_file()):
        return True
    if any(not s.source_version.startswith(LOCAL_VERSION) for s in mine):
        return True  # indexed before being local: rag-update rebuilds it
    public = {s.name for s in settings.rag_source_list if s.visibility == "public"}
    indexed = {s.source: s.source_version for s in sources if s.source in public}
    if not indexed:
        return False
    if rag.lexical is None:
        return True
    try:
        versions = await rag.lexical.versions()
    except LexicalIndexError:
        return True  # missing or broken: rag-index rebuilds it (already logged)
    except Exception as exc:
        logger.warning("RAG lexical index unreadable: %s", type(exc).__name__)
        return True
    return any(versions.get(name) != version for name, version in indexed.items())


@router.get("/health")
async def health(
    llm: Annotated[LLMProvider, Depends(get_llm_provider)],
    rag: Annotated[RagRuntime | None, Depends(get_rag)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> HealthResponse:
    """Always 200 while the backend runs; says whether Ollama answers and the RAG state."""
    # Ollama being down must not mark the container unhealthy: it runs on another machine.
    return HealthResponse(
        status="ok",
        ollama="up" if await llm.is_available() else "down",
        rag=await _rag_status(rag, settings),
    )
