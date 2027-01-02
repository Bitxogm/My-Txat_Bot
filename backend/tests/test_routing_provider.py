from collections.abc import AsyncIterator, Sequence

import pytest

from app.adapters.routing import RoutingLLMProvider
from app.core.errors import EmptyReplyError, ModelUnavailableError
from app.domain.chat import ChatMessage, ModelInfo, UnavailableProvider
from app.domain.personality import GenerationParams


class Stub:
    def __init__(self, name: str, models: list[str], fail: bool = False) -> None:
        self.name = name
        self._models = models
        self._fail = fail
        self.calls: list[str] = []

    async def is_available(self) -> bool:
        return not self._fail

    async def list_models(self) -> list[ModelInfo]:
        if self._fail:
            raise ModelUnavailableError()
        return [ModelInfo(name=m, size_bytes=0, remote=self.name != "local") for m in self._models]

    async def is_remote(self, model: str) -> bool:
        return self.name != "local"

    async def stream_chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        params: GenerationParams | None = None,
    ) -> AsyncIterator[str]:
        self.calls.append(model)
        yield self.name


MSG = [ChatMessage(role="user", content="x")]


async def drain(it: AsyncIterator[str]) -> list[str]:
    return [c async for c in it]


async def test_merges_models_with_remote_prefix() -> None:
    router = RoutingLLMProvider(
        Stub("local", ["qwen3.5:9b"]), [Stub("groq", ["openai/gpt-oss-120b"])]
    )

    models = await router.list_models()

    assert [(m.name, m.remote) for m in models] == [
        ("qwen3.5:9b", False),
        ("groq/openai/gpt-oss-120b", True),
    ]


async def test_routes_by_prefix() -> None:
    local, groq = Stub("local", []), Stub("groq", [])
    router = RoutingLLMProvider(local, [groq])

    assert await drain(router.stream_chat("groq/openai/gpt-oss-120b", MSG)) == ["groq"]
    assert await drain(router.stream_chat("qwen3.5:9b", MSG)) == ["local"]
    assert await drain(router.stream_chat("hf.co/user/model", MSG)) == ["local"]
    assert groq.calls == ["openai/gpt-oss-120b"]


async def test_one_failing_provider_does_not_hide_the_other() -> None:
    router = RoutingLLMProvider(Stub("local", ["q"], fail=True), [Stub("groq", ["g"])])

    assert [m.name for m in await router.list_models()] == ["groq/g"]
    assert [p.name for p in (await router.catalog()).unavailable] == ["ollama"]


async def test_all_failing_raises() -> None:
    router = RoutingLLMProvider(Stub("local", [], fail=True), [Stub("groq", [], fail=True)])

    with pytest.raises(ModelUnavailableError):
        await router.list_models()


async def test_health_reflects_local_only() -> None:
    router = RoutingLLMProvider(Stub("local", [], fail=True), [Stub("groq", [])])

    assert await router.is_available() is False


async def test_is_remote_asks_the_provider_the_model_belongs_to() -> None:
    routing = RoutingLLMProvider(Stub("local", ["qwen:9b"]), [Stub("groq", ["gpt"])])

    assert await routing.is_remote("groq/gpt") is True
    assert await routing.is_remote("qwen:9b") is False
    # An unknown prefix goes to the local provider (Ollama), like the chat.
    assert await routing.is_remote("otro/modelo") is False


async def test_a_failing_provider_is_reported_with_its_reason() -> None:
    router = RoutingLLMProvider(Stub("local", []), [Stub("groq", [], fail=True)])

    catalog = await router.catalog()

    assert catalog.models == ()
    assert catalog.unavailable == (UnavailableProvider("groq", ModelUnavailableError.message),)


class Chunks(Stub):
    """Streams these chunks, and remembers whether it was closed."""

    def __init__(self, chunks: list[str]) -> None:
        super().__init__("local", [])
        self.chunks = chunks
        self.closed = False

    async def stream_chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        params: GenerationParams | None = None,
    ) -> AsyncIterator[str]:
        try:
            for chunk in self.chunks:
                yield chunk
        finally:
            self.closed = True


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("</think>\n\nHola", "Hola"),
        ("\n</think>\n\nHola", "Hola"),
        ("/think>Hola", "Hola"),
        ("think>\nHola", "Hola"),
        ("<think>\n\n</think>\n\nHola", "Hola"),
        ("<think>a ver... 1 < 2</think>Hola", "Hola"),
        ("<THINK>a</THINK></thinking> Hola", "Hola"),
        ("< think >a</ think >Hola", "Hola"),
        ("\u200b</think>Hola", "Hola"),
        ("<think>\u0130\u0130\u0130</think>respuesta", "respuesta"),
        ("<reasoning>ejemplo</reasoning>", "<reasoning>ejemplo</reasoning>"),
        ("Hola", "Hola"),
        ("  think bien", "  think bien"),
        ("<b>Hola</b>", "<b>Hola</b>"),
        ("La etiqueta </think> cierra", "La etiqueta </think> cierra"),
        ("th", "th"),
        ("  ", "  "),
    ],
)
async def test_removes_what_is_left_of_the_reasoning(reply: str, expected: str) -> None:
    for size in (1, 3, 100):
        pieces = [reply[i : i + size] for i in range(0, len(reply), size)]
        router = RoutingLLMProvider(Chunks(pieces))
        assert "".join(await drain(router.stream_chat("m", MSG))) == expected


@pytest.mark.parametrize("reply", ["<think>sin acabar", "</think>\n", "<think></think>"])
async def test_only_reasoning_is_an_empty_reply(reply: str) -> None:
    with pytest.raises(EmptyReplyError):
        await drain(RoutingLLMProvider(Chunks([reply])).stream_chat("m", MSG))


async def test_a_dropped_block_lets_the_answer_start() -> None:
    local = Chunks(["<think>", "a", "b", "</think>", "Hola"])
    stream = RoutingLLMProvider(local).stream_chat("m", MSG)
    assert await anext(stream) == ""  # with the first one the user can already stop it
    await stream.aclose()  # type: ignore[attr-defined]
    assert local.closed


async def test_stopping_the_reply_reaches_the_provider() -> None:
    local = Chunks(["a", "b"])
    stream = RoutingLLMProvider(local).stream_chat("m", MSG)
    assert await anext(stream) == "a"
    await stream.aclose()  # type: ignore[attr-defined]
    assert local.closed
