import httpx

from app.core.errors import ModelUnavailableError
from app.domain.chat import ModelInfo, UnavailableProvider
from tests.conftest import FakeLLMProvider


async def test_lists_models(client: httpx.AsyncClient, fake_llm: FakeLLMProvider) -> None:
    fake_llm.models = [
        ModelInfo(
            name="qwen2.5:7b",
            size_bytes=4_700_000_000,
            family="qwen2",
            parameter_size="7.6B",
            quantization="Q4_K_M",
        )
    ]

    response = await client.get("/api/models")

    assert response.status_code == 200
    assert response.json() == {
        "models": [
            {
                "name": "qwen2.5:7b",
                "label": None,
                "size_bytes": 4_700_000_000,
                "family": "qwen2",
                "parameter_size": "7.6B",
                "quantization": "Q4_K_M",
                "remote": False,
                "vision": False,
                "provider": "ollama",
            }
        ],
        "unavailable": [],
        "default_model": None,
    }


async def test_models_when_ollama_down(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider
) -> None:
    fake_llm.fail_before = ModelUnavailableError()

    response = await client.get("/api/models")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MODEL_UNAVAILABLE"


async def test_says_which_provider_failed_and_why(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider
) -> None:
    fake_llm.unavailable = (UnavailableProvider("groq", "groq no disponible"),)

    body = (await client.get("/api/models")).json()

    assert body["unavailable"] == [{"name": "groq", "message": "groq no disponible"}]
    assert [m["name"] for m in body["models"]] == ["fake:7b"]


async def test_models_on_cpu(client: httpx.AsyncClient, fake_llm: FakeLLMProvider) -> None:
    fake_llm.on_cpu = ["fake:7b"]
    assert (await client.get("/api/models/on-cpu")).json() == {"models": ["fake:7b"]}
