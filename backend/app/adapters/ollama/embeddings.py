"""Embedder over Ollama's /api/embed (RAG, ADR-027).

Some embedding models are trained with task prompts in front of the text, and retrieval is
noticeably worse without them: they are applied here by model family, so the rest of the
backend only says "document" or "query".
"""

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import httpx

from app.adapters.ollama.provider import OllamaProvider
from app.core.errors import ModelNotFoundError, ModelUnavailableError
from app.ports.embeddings import EmbeddingDocument

logger = logging.getLogger(__name__)

# Texts per request: big enough to keep the GPU busy, small enough for the read timeout.
BATCH_SIZE = 32


@dataclass(frozen=True)
class _Prompts:
    query: Callable[[str], str]
    document: Callable[[EmbeddingDocument], str]


def _plain(document: EmbeddingDocument) -> str:
    return f"{document.title}\n{document.text}" if document.title else document.text


# Prompt formats from each model's card. Unknown models get the plain text.
_PROMPTS: dict[str, _Prompts] = {
    "embeddinggemma": _Prompts(
        query=lambda q: f"task: search result | query: {q}",
        document=lambda d: f"title: {d.title or 'none'} | text: {d.text}",
    ),
    "qwen3-embedding": _Prompts(
        query=lambda q: (
            "Instruct: Given a question about penetration testing, retrieve passages that"
            f" answer it\nQuery: {q}"
        ),
        document=_plain,
    ),
    "nomic-embed-text": _Prompts(
        query=lambda q: f"search_query: {q}",
        document=lambda d: f"search_document: {_plain(d)}",
    ),
}
_NO_PROMPTS = _Prompts(query=lambda q: q, document=_plain)


def prompts_for(model: str) -> _Prompts:
    """Prompt format for a model id such as "embeddinggemma:300m" (family = name before ":")."""
    family = model.rsplit("/", 1)[-1].split(":", 1)[0].lower()
    return _PROMPTS.get(family, _NO_PROMPTS)


class OllamaEmbedder:
    """Embedder implementation backed by Ollama's /api/embed."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        model: str,
        timeout: httpx.Timeout | None = None,
        keep_alive: str | None = None,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        self._client = client
        self._model = model
        self._prompts = prompts_for(model)
        # Loading the model on the GPU the first time takes longer than the quick calls allow.
        self._timeout = timeout or client.timeout
        self._keep_alive = keep_alive
        self._batch_size = max(1, batch_size)

    @property
    def model(self) -> str:
        return self._model

    async def is_remote(self) -> bool:
        return await OllamaProvider(self._client).is_remote(self._model)

    async def is_installed(self) -> bool:
        try:
            response = await self._client.post("/api/show", json={"model": self._model})
        except httpx.HTTPError as exc:
            logger.warning("Ollama /api/show failed: %s", type(exc).__name__)
            return True
        return response.status_code != httpx.codes.NOT_FOUND

    async def embed_documents(self, documents: Sequence[EmbeddingDocument]) -> list[list[float]]:
        texts = [self._prompts.document(d) for d in documents]
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            vectors.extend(await self._embed(texts[start : start + self._batch_size]))
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        [vector] = await self._embed([self._prompts.query(text)])
        return vector

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        # truncate: a text longer than the model's window is cut instead of failing the batch.
        payload: dict[str, object] = {"model": self._model, "input": texts, "truncate": True}
        if self._keep_alive is not None:
            payload["keep_alive"] = self._keep_alive
        try:
            response = await self._client.post("/api/embed", json=payload, timeout=self._timeout)
        except httpx.HTTPError as exc:
            logger.warning("Ollama /api/embed failed: %s", type(exc).__name__)
            raise ModelUnavailableError("El servidor de modelos no respondió") from exc
        if response.status_code == httpx.codes.NOT_FOUND:
            raise ModelNotFoundError(
                f"El modelo de embeddings '{self._model}' no está instalado en Ollama"
                f" (descárgalo con: ollama pull {self._model})"
            )
        if response.status_code != httpx.codes.OK:
            logger.warning("Ollama answered %d on /api/embed", response.status_code)
            raise ModelUnavailableError
        return _vectors(response, expected=len(texts))


def _vectors(response: httpx.Response, expected: int) -> list[list[float]]:
    """The normalized vectors of an /api/embed response, checked: as many as texts sent, one
    dimension, finite numbers and not all zero."""
    invalid = ModelUnavailableError("Respuesta no válida del servidor de modelos")
    try:
        raw = response.json().get("embeddings")
    except (ValueError, AttributeError) as exc:
        raise invalid from exc
    if not isinstance(raw, list) or len(raw) != expected:
        raise invalid
    vectors: list[list[float]] = []
    for item in raw:
        if not isinstance(item, list) or not item:
            raise invalid
        if not all(isinstance(x, int | float) and not isinstance(x, bool) for x in item):
            raise invalid
        values = [float(x) for x in item]
        norm = math.sqrt(math.fsum(x * x for x in values))
        if not math.isfinite(norm) or norm == 0:
            raise invalid
        vectors.append([x / norm for x in values])
    if len({len(v) for v in vectors}) != 1:
        raise invalid
    return vectors
