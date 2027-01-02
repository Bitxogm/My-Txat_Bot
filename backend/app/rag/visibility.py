"""Effective visibility of what is already stored (docs/specs/rag-sources.md, ADR-029).

A stored visibility is only a floor: each request takes the most restrictive of it and the
current configuration, so a source changed to ``local`` stops leaving at once, also through the
replies and corrections written while it was ``private``.
"""

from collections.abc import Iterable, Sequence

from app.core.config import Settings, is_ollama_cloud_model
from app.core.errors import EmbedderNotInstalledError, RemoteEmbedderError
from app.domain.rag import CORRECTIONS_SOURCE, RagChunk, ReplyUse, Visibility, strictest
from app.ports.embeddings import Embedder, EmbeddingDocument
from app.ports.feedback import FeedbackRepository


class LocalOnlyEmbedder:
    """An embedder for what isn't public. Everything embedded is sent to the embeddings model (the
    fragments when indexing, the message when searching), so each call first checks that it runs on
    our own machines."""

    def __init__(self, settings: Settings, embedder: Embedder) -> None:
        self._settings = settings
        self._embedder = embedder

    @property
    def model(self) -> str:
        """Id of the model."""
        return self._embedder.model

    async def is_remote(self) -> bool:
        """Whether it isn't local, by the configuration or by what the server says."""
        return (
            not self._settings.is_local_ollama_model(self.model) or await self._embedder.is_remote()
        )

    async def _check(self) -> None:
        if not await self.is_remote():
            return
        # A model that isn't there can't be checked, so it counts as remote: say what it is.
        if (
            self._settings.is_local_ollama_model(self.model)
            and not await self._embedder.is_installed()
        ):
            raise EmbedderNotInstalledError(self.model)
        raise RemoteEmbedderError

    async def embed_documents(self, documents: Sequence[EmbeddingDocument]) -> list[list[float]]:
        """Embed the documents; RemoteEmbedderError, sending nothing, if it isn't local."""
        await self._check()
        return await self._embedder.embed_documents(documents)

    async def embed_query(self, text: str) -> list[float]:
        """Embed a query (the user's message); RemoteEmbedderError, sending nothing, if it isn't
        local."""
        await self._check()
        return await self._embedder.embed_query(text)


class EffectiveVisibility:
    """Visibility of sources, corrections and replies for one request (it caches the corrections,
    so it must not outlive the request)."""

    def __init__(self, settings: Settings, feedback: FeedbackRepository | None) -> None:
        self._settings = settings
        self._feedback = feedback
        self._configured = {s.name: s.visibility for s in settings.rag_source_list}
        self._corrections: dict[str, Visibility] = {}

    def source(self, name: str, stored: str) -> Visibility:
        """Of a fragment of a folder source; one no longer configured is local.

        Args:
            name: Source name.
            stored: Visibility in the index or in the stored reply.

        Returns:
            The most restrictive of the stored one and the current configuration.
        """
        return strictest(stored, self._configured.get(name, "local"))

    async def correction(self, message_id: str) -> Visibility:
        """Of a correction: at least private, and what the reply it corrects may quote.

        Args:
            message_id: Id of the rated message (the ``path`` of its fragment).

        Returns:
            Its visibility; local if the rating is gone (it can't be checked any more).
        """
        if message_id not in self._corrections:
            # Closed while it is being worked out, so a cycle can't recurse for ever.
            self._corrections[message_id] = "local"
            self._corrections[message_id] = await self._correction(message_id)
        return self._corrections[message_id]

    async def _correction(self, message_id: str) -> Visibility:
        if self._feedback is None or not message_id.isdecimal():
            return "local"
        rating = await self._feedback.get_by_message(int(message_id))
        if rating is None:
            return "local"
        replies = await self.replies(await self._feedback.replies_until(int(message_id)))
        rated = [await self.chunk(c) for c in rating.turn.rag_chunks or ()]
        return strictest("private", *replies[-1:], *rated)

    async def chunk(self, chunk: RagChunk) -> Visibility:
        """Of a fragment stored with a reply."""
        if chunk.source == CORRECTIONS_SOURCE:
            return strictest(chunk.visibility, await self.correction(chunk.path))
        return self.source(chunk.source, chunk.visibility)

    async def replies(self, replies: Iterable[ReplyUse]) -> list[Visibility]:
        """Of each reply of a conversation, given in order.

        A reply may quote its own fragments and also the earlier replies its model was sent: a
        summary of an answer about a writeup has no fragments, but still tells the writeup. A
        ``local`` one is inherited by every later reply, whatever model wrote it: whether it saw
        the writeup depended on the configuration of that moment, which isn't stored. ``private``
        isn't inherited by the replies of a cloud model, or a cloud chat would lose its own
        history after a single correction.

        Args:
            replies: Every reply of the conversation up to the one that matters.

        Returns:
            Their visibilities, in the same order.
        """
        result: list[Visibility] = []
        carried: Visibility = "public"
        for reply in replies:
            own = [await self.chunk(c) for c in reply.chunks or ()]
            seen = carried
            if carried == "private" and self._ran_in_the_cloud(reply.model):
                seen = "public"
            visibility = strictest(seen, *own)
            carried = strictest(carried, visibility)
            result.append(visibility)
        return result

    def _ran_in_the_cloud(self, model: str | None) -> bool:
        # Not is_local_model: a remote OLLAMA_BASE_URL today doesn't tell where the model of an
        # older reply ran. Only what is a cloud model by itself counts.
        if model is None:
            return False
        provider = self._settings.provider_for(model)
        return not provider.local if provider is not None else is_ollama_cloud_model(model)
