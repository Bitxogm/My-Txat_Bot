import json

import httpx
import pytest

from app.adapters import llm_factory
from app.adapters.ollama.provider import OllamaProvider
from app.core.config import Settings
from app.core.errors import EmptyReplyError, ModelNotFoundError, ModelUnavailableError
from app.domain.chat import ChatMessage, ModelInfo
from app.domain.personality import GenerationParams


def provider_with(handler: httpx.MockTransport) -> OllamaProvider:
    return OllamaProvider(httpx.AsyncClient(transport=handler, base_url="http://ollama.test"))


async def test_available_when_version_answers() -> None:
    provider = provider_with(
        httpx.MockTransport(lambda _: httpx.Response(200, json={"version": "0.0.0"}))
    )

    assert await provider.is_available() is True


async def test_unavailable_on_error_status() -> None:
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(500)))

    assert await provider.is_available() is False


async def test_unavailable_when_unreachable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    provider = provider_with(httpx.MockTransport(refuse))

    assert await provider.is_available() is False


def ndjson(*objs: object) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objs)


async def collect(provider: OllamaProvider) -> list[str]:
    return [c async for c in provider.stream_chat("m", [ChatMessage(role="user", content="hola")])]


async def test_list_models_maps_tags() -> None:
    tags = {
        "models": [
            {
                "name": "llama3.1:8b",
                "size": 4920753328,
                "details": {
                    "family": "llama",
                    "parameter_size": "8.0B",
                    "quantization_level": "Q4_K_M",
                },
            }
        ]
    }
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(200, json=tags)))

    assert await provider.list_models() == [
        ModelInfo(
            name="llama3.1:8b",
            size_bytes=4920753328,
            family="llama",
            parameter_size="8.0B",
            quantization="Q4_K_M",
        )
    ]


async def test_list_models_unreachable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ModelUnavailableError):
        await provider_with(httpx.MockTransport(refuse)).list_models()


async def test_stream_chat_yields_content_until_done() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            seen.append(json.loads(request.content))
        body = ndjson(
            {"message": {"role": "assistant", "content": "Ho"}, "done": False},
            {"message": {"role": "assistant", "content": "la"}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True},
        )
        return httpx.Response(200, content=body)

    assert await collect(provider_with(httpx.MockTransport(handler))) == ["Ho", "la"]
    assert seen[0] == {
        "model": "m",
        "messages": [{"role": "user", "content": "hola"}],
        "stream": True,
        "think": False,
    }


async def test_stream_chat_unknown_model() -> None:
    provider = provider_with(
        httpx.MockTransport(lambda _: httpx.Response(404, json={"error": "model not found"}))
    )

    with pytest.raises(ModelNotFoundError):
        await collect(provider)


async def test_stream_chat_error_line() -> None:
    body = ndjson({"message": {"content": "a"}, "done": False}, {"error": "out of memory"})
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(200, content=body)))

    with pytest.raises(ModelUnavailableError):
        await collect(provider)


async def test_stream_chat_unreachable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ModelUnavailableError):
        await collect(provider_with(httpx.MockTransport(refuse)))


async def test_think_can_be_enabled() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            seen.append(json.loads(request.content))
        return httpx.Response(200, content=ndjson({"message": {"content": "a"}, "done": True}))

    provider = OllamaProvider(
        httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://o.test"),
        think=True,
    )
    await collect(provider)

    assert seen[0]["think"] is True


async def test_reply_with_only_thinking_is_an_empty_reply() -> None:
    body = ndjson(
        {"message": {"content": "", "thinking": "hmm"}, "done": False},
        {"message": {"content": ""}, "done": True, "done_reason": "stop"},
    )
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(200, content=body)))

    with pytest.raises(EmptyReplyError) as exc:
        await collect(provider)
    assert exc.value.message == "El modelo no devolvió ninguna respuesta"


async def test_length_limit_without_text_explains_why() -> None:
    body = ndjson(
        {"message": {"content": "", "thinking": "..."}, "done": False},
        {"message": {"content": ""}, "done": True, "done_reason": "length"},
    )
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(200, content=body)))

    with pytest.raises(EmptyReplyError) as exc:
        await collect(provider)
    assert "límite de longitud" in exc.value.message
    assert exc.value.status_code == 502


async def test_truncated_reply_with_text_is_kept() -> None:
    body = ndjson(
        {"message": {"content": "parcial"}, "done": False},
        {"message": {"content": ""}, "done": True, "done_reason": "length"},
    )
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(200, content=body)))

    assert await collect(provider) == ["parcial"]


async def test_keep_alive_is_sent_with_every_chat_request() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            seen.append(json.loads(request.content))
        return httpx.Response(200, content=ndjson({"message": {"content": "a"}, "done": True}))

    provider = OllamaProvider(
        httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://o.test"),
        keep_alive="30m",
    )
    await collect(provider)
    await collect(provider)

    assert [request["keep_alive"] for request in seen] == ["30m", "30m"]


async def test_factory_passes_the_configured_keep_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            seen.append(json.loads(request.content))
        return httpx.Response(200, content=ndjson({"message": {"content": "a"}, "done": True}))

    monkeypatch.setattr(
        llm_factory,
        "build_ollama_client",
        lambda base_url, _timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url=base_url
        ),
    )
    settings = Settings(ollama_keep_alive="1h", _env_file=None)  # type: ignore[call-arg]
    provider, clients = llm_factory.build_llm_provider(settings)
    try:
        [_ async for _ in provider.stream_chat("m", [ChatMessage(role="user", content="x")])]
    finally:
        for client in clients:
            await client.aclose()

    assert seen[0]["keep_alive"] == "1h"


CAPABILITIES = {
    "qwen3.5:9b": ["completion", "vision"],
    "embeddinggemma:300m": ["embedding"],
    "raro:1b": [],  # Ollama didn't say: kept, a failed /api/show must not hide models
}


def ollama_with_embeddings(calls: list[str]) -> OllamaProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/tags":
            models = [{"name": n, "digest": "d1"} for n in CAPABILITIES]
            return httpx.Response(200, json={"models": models})
        if request.url.path == "/api/show":
            model = json.loads(request.content)["model"]
            return httpx.Response(200, json={"capabilities": CAPABILITIES[model]})
        body = json.dumps({"message": {"content": "ok"}, "done": True}).encode() + b"\n"
        return httpx.Response(200, content=body)

    return provider_with(httpx.MockTransport(handler))


async def test_embedding_models_are_not_listed_and_capabilities_are_cached() -> None:
    calls: list[str] = []
    provider = ollama_with_embeddings(calls)

    first = await provider.list_models()
    second = await provider.list_models()

    assert [m.name for m in first] == ["qwen3.5:9b", "raro:1b"]
    assert first == second and first[0].vision
    assert calls.count("/api/show") == len(CAPABILITIES)  # once per model, not per request


async def test_an_embedding_model_cannot_chat() -> None:
    calls: list[str] = []
    provider = ollama_with_embeddings(calls)
    message = [ChatMessage(role="user", content="hola")]

    with pytest.raises(ModelNotFoundError, match="embeddings"):
        _ = [c async for c in provider.stream_chat("embeddinggemma:300m", message)]

    assert "/api/chat" not in calls
    assert [c async for c in provider.stream_chat("qwen3.5:9b", message)] == ["ok"]


async def test_cloud_models_and_their_aliases_are_remote_by_api_show() -> None:
    shown = {
        "qwen3.5:9b": {"capabilities": ["completion"]},
        "gpt-oss:120b-cloud": {"capabilities": ["completion"], "remote_host": "https://ollama.com"},
        "mi-alias:latest": {"capabilities": ["completion"], "remote_model": "gpt-oss:120b"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n} for n in shown]})
        model = json.loads(request.content)["model"]
        if model not in shown:
            return httpx.Response(404, json={"error": "model not found"})
        return httpx.Response(200, json=shown[model])

    provider = provider_with(httpx.MockTransport(handler))

    remote = {m.name: m.remote for m in await provider.list_models()}
    assert remote == {"qwen3.5:9b": False, "gpt-oss:120b-cloud": True, "mi-alias:latest": True}
    assert await provider.is_remote("qwen3.5:9b") is False
    assert await provider.is_remote("mi-alias:latest") is True
    # Unknown, or Ollama down: fails closed.
    assert await provider.is_remote("no-existe:1b") is True


async def test_is_remote_fails_closed_when_ollama_is_down() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    assert await provider_with(httpx.MockTransport(refuse)).is_remote("qwen3.5:9b") is True


async def test_is_remote_sees_a_name_recreated_from_a_cloud_model() -> None:
    shown: dict[str, object] = {"capabilities": ["completion"]}
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(200, json=shown)))
    assert await provider.is_remote("mio") is False

    shown["remote_host"] = "https://ollama.com"  # ollama create mio, now from a cloud model
    assert await provider.is_remote("mio") is True


async def test_output_limit_and_reasoning_of_one_request() -> None:
    sent: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion"]})
        sent.append(json.loads(request.content))
        return httpx.Response(200, text='{"message":{"content":"a"},"done":true}\n')

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://o")
    provider = OllamaProvider(client, think=True)
    message = [ChatMessage(role="user", content="x")]
    for params in (None, GenerationParams(max_tokens=400, think=False)):
        assert [c async for c in provider.stream_chat("m", message, params)] == ["a"]

    assert sent[0]["think"] is True and "options" not in sent[0]
    assert sent[1]["think"] is False and sent[1]["options"] == {"num_predict": 400}


async def test_an_invalid_line_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="SECRETO sin json\n")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://o")
    with pytest.raises(ModelUnavailableError):
        message = [ChatMessage(role="user", content="x")]
        [c async for c in OllamaProvider(client).stream_chat("m", message)]

    assert "SECRETO" not in caplog.text


@pytest.mark.parametrize(
    ("status", "body"),
    [(500, '{"error":"failed to parse: SECRETO"}'), (200, '{"error":"raw=SECRETO"}\n')],
)
async def test_server_errors_are_logged_without_their_text(
    status: int, body: str, caplog: pytest.LogCaptureFixture
) -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, text=body)),
        base_url="http://o",
    )
    with pytest.raises(ModelUnavailableError):
        message = [ChatMessage(role="user", content="x")]
        [c async for c in OllamaProvider(client).stream_chat("m", message)]

    assert "Ollama" in caplog.text and "SECRETO" not in caplog.text


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (
            {
                "models": [
                    {"name": "cpu:1b", "size": 10, "size_vram": 0},
                    {"name": "a-medias:35b", "size": 10, "size_vram": 4},
                    {"name": "gpu:9b", "size": 10, "size_vram": 10},
                    {"name": "no-lo-dice:1b", "size": 10},
                ]
            },
            ["cpu:1b"],
        ),
        ({"models": None}, []),
        ([], []),
    ],
)
async def test_models_on_cpu(answer: object, expected: list[str]) -> None:
    provider = provider_with(httpx.MockTransport(lambda _: httpx.Response(200, json=answer)))
    assert await provider.models_on_cpu() == expected


async def test_models_on_cpu_is_empty_when_ollama_is_down() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x", request=request)

    assert await provider_with(httpx.MockTransport(refuse)).models_on_cpu() == []
