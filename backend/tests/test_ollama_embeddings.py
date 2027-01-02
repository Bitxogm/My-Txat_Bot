import json
import math

import httpx
import pytest

from app.adapters.ollama.embeddings import OllamaEmbedder, prompts_for
from app.core.errors import ModelNotFoundError, ModelUnavailableError
from app.ports.embeddings import Embedder, EmbeddingDocument


def embedder_with(handler, model: str = "embeddinggemma:300m", **kwargs) -> OllamaEmbedder:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://ollama.test"
    )
    return OllamaEmbedder(client, model, **kwargs)


def echo_vectors(requests: list[dict]):
    """Answer each text with a vector [3, 4] (norm 5) and record the payloads."""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        assert request.url.path == "/api/embed"
        return httpx.Response(200, json={"embeddings": [[3, 4] for _ in payload["input"]]})

    return handler


def test_is_an_embedder() -> None:
    embedder: Embedder = embedder_with(lambda _: httpx.Response(200))

    assert embedder.model == "embeddinggemma:300m"


async def test_documents_use_the_model_prompt_and_are_normalized() -> None:
    sent: list[dict] = []
    embedder = embedder_with(echo_vectors(sent), keep_alive="30m")

    vectors = await embedder.embed_documents(
        [EmbeddingDocument("texto", "FTP > vsftpd"), EmbeddingDocument("otro")]
    )

    assert vectors == [[0.6, 0.8], [0.6, 0.8]]
    assert sent[0]["input"] == [
        "title: FTP > vsftpd | text: texto",
        "title: none | text: otro",
    ]
    assert sent[0]["model"] == "embeddinggemma:300m"
    assert sent[0]["truncate"] is True
    assert sent[0]["keep_alive"] == "30m"


async def test_query_uses_the_query_prompt() -> None:
    sent: list[dict] = []

    vector = await embedder_with(echo_vectors(sent)).embed_query("¿vsftpd 2.3.4?")

    assert math.isclose(math.hypot(*vector), 1.0)
    assert sent[0]["input"] == ["task: search result | query: ¿vsftpd 2.3.4?"]


async def test_documents_go_in_batches() -> None:
    sent: list[dict] = []
    embedder = embedder_with(echo_vectors(sent), batch_size=2)

    vectors = await embedder.embed_documents([EmbeddingDocument(str(i)) for i in range(5)])

    assert len(vectors) == 5
    assert [len(p["input"]) for p in sent] == [2, 2, 1]


async def test_no_documents_no_request() -> None:
    sent: list[dict] = []

    assert await embedder_with(echo_vectors(sent)).embed_documents([]) == []
    assert sent == []


@pytest.mark.parametrize(
    ("model", "query", "document"),
    [
        ("qwen3-embedding:0.6b", "Query: q", "T\nx"),
        ("nomic-embed-text:latest", "search_query: q", "search_document: T\nx"),
        ("bge-m3", "q", "T\nx"),
    ],
)
def test_prompts_by_model_family(model: str, query: str, document: str) -> None:
    prompts = prompts_for(model)

    assert prompts.query("q").endswith(query)
    assert prompts.document(EmbeddingDocument("x", "T")) == document


async def test_missing_model_says_how_to_pull_it() -> None:
    embedder = embedder_with(lambda _: httpx.Response(404, json={"error": "not found"}))

    with pytest.raises(ModelNotFoundError, match="ollama pull embeddinggemma:300m"):
        await embedder.embed_query("q")


async def test_server_error_is_unavailable() -> None:
    with pytest.raises(ModelUnavailableError):
        await embedder_with(lambda _: httpx.Response(500)).embed_query("q")


async def test_unreachable_is_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ModelUnavailableError):
        await embedder_with(refuse).embed_query("q")


@pytest.mark.parametrize(
    "body",
    [
        {"embeddings": []},
        {"embeddings": [[0, 0]]},
        {"embeddings": [["a", 1]]},
        {"embeddings": [[True, 1]]},
        {"embeddings": [[]]},
        {"embeddings": "x"},
        {"other": 1},
        [1, 2],
    ],
)
async def test_invalid_responses_are_refused(body: object) -> None:
    embedder = embedder_with(lambda _: httpx.Response(200, json=body))

    with pytest.raises(ModelUnavailableError):
        await embedder.embed_query("q")


async def test_mixed_dimensions_are_refused() -> None:
    embedder = embedder_with(lambda _: httpx.Response(200, json={"embeddings": [[1, 0], [1]]}))

    with pytest.raises(ModelUnavailableError):
        await embedder.embed_documents([EmbeddingDocument("a"), EmbeddingDocument("b")])


async def test_non_json_is_refused() -> None:
    embedder = embedder_with(lambda _: httpx.Response(200, text="nope"))

    with pytest.raises(ModelUnavailableError):
        await embedder.embed_query("q")


@pytest.mark.parametrize(("status", "installed"), [(200, True), (404, False), (500, True)])
async def test_is_installed(status: int, installed: bool) -> None:
    assert await embedder_with(lambda _: httpx.Response(status)).is_installed() is installed
