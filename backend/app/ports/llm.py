"""Port for the model servers: Ollama and OpenAI-compatible providers behind one interface."""

from collections.abc import AsyncIterator, Sequence
from typing import Protocol

from app.domain.chat import ChatMessage, ModelCatalog, ModelInfo
from app.domain.personality import GenerationParams


class LLMProvider(Protocol):
    """Contract the backend uses to talk to a model server (ADR-002).

    Implementations raise ModelUnavailableError / ModelNotFoundError from app.core.errors.
    """

    async def is_available(self) -> bool:
        """True if the model server answers. Never raises."""
        ...

    async def list_models(self) -> list[ModelInfo]:
        """Models the server offers, with what the selector shows (size, vision, provider)."""

    async def supports_vision(self, model: str) -> bool:
        """True if `model` accepts images. False when unknown or the server is down."""
        ...

    async def is_remote(self, model: str) -> bool:
        """True if `model` runs on a third-party service, whatever its id says (e.g. an Ollama
        alias of a cloud model). True when it can't be told: it fails closed."""
        ...

    def stream_chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        params: GenerationParams | None = None,
    ) -> AsyncIterator[str]:
        """Yield the assistant reply in text chunks as the model produces them.

        Images on a message (ChatMessage.images) are only sent to models that support vision;
        callers check supports_vision first.

        `params` (temperature, top_p, num_ctx, max_tokens, think) are applied when the backend
        supports them and silently ignored when it doesn't; None values keep the model's defaults.
        """
        ...


class ModelCatalogProvider(Protocol):
    """What the model selector needs besides the chat."""

    async def catalog(self) -> ModelCatalog:
        """The models of every provider and the ones that failed. Raises ModelUnavailableError
        if Ollama fails and there is no model at all."""
        ...

    async def models_on_cpu(self) -> list[str]:
        """Ollama's models in memory that don't use the GPU at all. Empty if it can't be told."""
        ...
