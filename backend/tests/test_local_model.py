"""What counts as a local model: it decides whether the memory and private RAG sources may go
(docs/specs/rag-sources.md, "Qué es un modelo local"). It must fail closed."""

import httpx
import pytest

from app.core.config import is_ollama_cloud_model
from app.domain.chat import ModelInfo
from tests.conftest import FakeLLMProvider, make_settings

PROVIDERS = {
    "PROVIDERS": "groq,lmstudio",
    "PROVIDER_GROQ_BASE_URL": "https://api.groq.com/openai/v1",
    "PROVIDER_GROQ_API_KEY": "k",
    "PROVIDER_LMSTUDIO_BASE_URL": "http://127.0.0.1:1234/v1",
    "PROVIDER_LMSTUDIO_LOCAL": "true",
}


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in PROVIDERS.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize(
    ("model", "cloud"),
    [
        ("gpt-oss:120b-cloud", True),
        ("qwen3-coder:cloud", True),
        ("deepseek-cloud", True),
        ("Kimi-K2:1T-CLOUD", True),
        ("qwen3.5:9b", False),
        ("cloudy:7b", False),
        ("huihui_ai/qwen3:8b", False),
    ],
)
def test_ollama_cloud_model_ids(model: str, cloud: bool) -> None:
    assert is_ollama_cloud_model(model) is cloud


@pytest.mark.parametrize(
    ("base_url", "model", "local"),
    [
        ("http://localhost:11434", "qwen3.5:9b", True),
        ("http://ollama:11434", "qwen3.5:9b", True),
        ("http://host.docker.internal:11434", "gemma4:12b", True),
        ("http://192.168.1.20:11434", "qwen3.5:9b", True),
        ("http://100.101.102.103:11434", "qwen3.5:9b", True),
        # Ollama's cloud models run on ollama.com through the local server.
        ("http://localhost:11434", "gpt-oss:120b-cloud", False),
        # An Ollama somewhere on the internet is not ours.
        ("https://ollama.example.com", "qwen3.5:9b", False),
        ("http://8.8.8.8:11434", "qwen3.5:9b", False),
        # An unknown prefix goes to Ollama (RoutingLLMProvider), and follows its rule.
        ("http://localhost:11434", "huihui_ai/qwen3:8b", True),
        ("http://[::1]:11434", "qwen3.5:9b", True),
        ("http://LOCALHOST:11434", "qwen3.5:9b", True),
        ("http://[::ffff:8.8.8.8]:11434", "qwen3.5:9b", False),
        # userinfo: the host is evil.com.
        ("http://127.0.0.1@evil.com:11434", "qwen3.5:9b", False),
        # A dotted name that isn't Tailscale or .local fails closed.
        ("http://ollama.lan:11434", "qwen3.5:9b", False),
    ],
)
def test_ollama_models_are_local_only_on_a_private_host_and_without_cloud_tags(
    base_url: str, model: str, local: bool
) -> None:
    assert make_settings(ollama_base_url=base_url).is_local_model(model) is local


@pytest.mark.usefixtures("providers")
def test_provider_models_follow_their_local_flag() -> None:
    settings = make_settings()

    assert settings.is_local_model("lmstudio/qwen") is True
    assert settings.is_local_model("groq/openai/gpt-oss-120b") is False


def _system_prompt(fake_llm: FakeLLMProvider) -> str:
    return fake_llm.calls[-1][1][0].content


async def _send(client: httpx.AsyncClient, model: str) -> None:
    created = await client.post("/api/conversations", json={"model": model})
    response = await client.post(
        f"/api/conversations/{created.json()['id']}/messages", json={"content": "hola"}
    )
    assert response.status_code == 200, response.text


async def test_ollama_cloud_models_and_a_remote_ollama_get_no_memory(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider, app: object
) -> None:
    await _send(client, "qwen3.5:9b")
    assert "<memoria>" in _system_prompt(fake_llm)

    await _send(client, "gpt-oss:120b-cloud")
    assert "<memoria>" not in _system_prompt(fake_llm)

    app.state.settings = make_settings(ollama_base_url="https://ollama.example.com")  # type: ignore[attr-defined]
    await _send(client, "qwen3.5:9b")
    assert "<memoria>" not in _system_prompt(fake_llm)


async def test_the_model_list_marks_ollama_cloud_models_as_remote(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider
) -> None:
    fake_llm.models = [ModelInfo("qwen3.5:9b", 1), ModelInfo("gpt-oss:120b-cloud", 0)]

    response = await client.get("/api/models")

    remote = {m["name"]: m["remote"] for m in response.json()["models"]}
    assert remote == {"qwen3.5:9b": False, "gpt-oss:120b-cloud": True}


async def test_an_alias_of_a_cloud_model_counts_as_remote_by_what_ollama_says(
    client: httpx.AsyncClient, fake_llm: FakeLLMProvider
) -> None:
    fake_llm.remote_models = {"mi-alias:latest"}

    await _send(client, "mi-alias:latest")

    assert "<memoria>" not in _system_prompt(fake_llm)
