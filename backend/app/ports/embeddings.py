"""Port for text embeddings (RAG, ADR-027): turns fragments and questions into vectors."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EmbeddingDocument:
    """A text to embed for the index.

    Attributes:
        text: The fragment's text.
        title: Its heading path (some models take it apart from the text); "" if none.
    """

    text: str
    title: str = ""


class Embedder(Protocol):
    """Contract of the embeddings model server (Ollama in this project).

    Vectors are L2-normalized, so the dot product is the cosine similarity the RAG threshold
    is measured in. Implementations raise ModelUnavailableError / ModelNotFoundError from
    app.core.errors.
    """

    @property
    def model(self) -> str:
        """Embeddings model id; the index records it and never mixes vectors of two models."""
        ...

    async def is_remote(self) -> bool:
        """Whether the server says the model runs somewhere else (a cloud model or an alias of
        one). Unknown counts as remote."""
        ...

    async def is_installed(self) -> bool:
        """False only if the server says it doesn't have the model."""
        ...

    async def embed_documents(self, documents: Sequence[EmbeddingDocument]) -> list[list[float]]:
        """One vector per document, in the same order (empty input, empty list)."""
        ...

    async def embed_query(self, text: str) -> list[float]:
        """Vector of a user question, with the model's query prompt if it has one."""
        ...
