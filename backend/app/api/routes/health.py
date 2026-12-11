"""Health check for Docker and the frontend."""

import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.dependencies import get_llm_provider, get_rag
from app.ports.llm import LLMProvider
from app.rag.runtime import RagRuntime

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

RagStatus = Literal["on", "off", "reindex"]


class HealthResponse(BaseModel):
    status: Literal["ok"]
    ollama: Literal["up", "down"]
    # off: no index (or in use by rag-index); reindex: a source was indexed with another
    # embeddings model and is left out of the searches until rag-index (ADR-027).
    rag: RagStatus


# /api/health needs no session: the index is read at most once a minute, so flooding it can't
# slow down the chat's searches (they share the index lock).
_CACHE_SECONDS = 60.0
_cache: dict[int, tuple[float, RagStatus]] = {}


async def _rag_status(rag: RagRuntime | None) -> RagStatus:
    if rag is None:
        return "off"
    now = time.monotonic()
    cached = _cache.get(id(rag))
    if cached is not None and now - cached[0] < _CACHE_SECONDS:
        return cached[1]
    status = await _read_status(rag)
    _cache.clear()
    _cache[id(rag)] = (now, status)
    return status


async def _read_status(rag: RagRuntime) -> RagStatus:
    try:
        sources = await rag.index.sources()
    except Exception as exc:  # the health check never fails because of the RAG
        logger.warning("RAG index unreadable: %s", type(exc).__name__)
        return "off"
    return "reindex" if any(s.embed_model != rag.embedder.model for s in sources) else "on"


@router.get("/health")
async def health(
    llm: Annotated[LLMProvider, Depends(get_llm_provider)],
    rag: Annotated[RagRuntime | None, Depends(get_rag)],
) -> HealthResponse:
    """Always 200 while the backend runs; says whether Ollama answers and the RAG state."""
    # Ollama being down must not mark the container unhealthy: it runs on another machine.
    return HealthResponse(
        status="ok",
        ollama="up" if await llm.is_available() else "down",
        rag=await _rag_status(rag),
    )
