from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path

import aiosqlite
import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI

from app.adapters.files.local_storage import LocalFileStorage
from app.adapters.sqlite.attachments import SqliteAttachmentRepository
from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.database import connect
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.adapters.sqlite.labs import SqliteLabRepository
from app.adapters.sqlite.memories import SqliteAppSettingsRepository, SqliteMemoryRepository
from app.adapters.sqlite.osint_sources import SqliteOsintSourceRepository
from app.adapters.sqlite.personalities import SqlitePersonalityRepository
from app.adapters.sqlite.summaries import SqliteSummaryRepository
from app.adapters.sqlite.users import SqliteSessionRepository, SqliteUserRepository
from app.api.dependencies import get_llm_provider
from app.core.auth import AuthService
from app.core.config import Settings
from app.core.errors import AppError
from app.domain.builtin_osint_sources import BUILTIN_OSINT_SOURCES
from app.domain.builtin_personalities import BUILTIN_PERSONALITIES
from app.domain.chat import ChatMessage, ModelCatalog, ModelInfo, UnavailableProvider
from app.domain.personality import GenerationParams
from app.history.summaries import HistorySummaries
from app.main import create_app


class FakeLLMProvider:
    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.models: list[ModelInfo] = [ModelInfo(name="fake:7b", size_bytes=1)]
        self.chunks: list[str] = ["Hola", " mundo"]
        self.fail_before: AppError | None = None
        self.fail_after: AppError | None = None
        self.calls: list[tuple[str, list[ChatMessage]]] = []
        self.params: list[GenerationParams | None] = []
        self.vision_models: set[str] = set()
        self.remote_models: set[str] = set()
        self.unavailable: tuple[UnavailableProvider, ...] = ()
        self.on_cpu: list[str] = []

    async def is_available(self) -> bool:
        return self.available

    async def catalog(self) -> ModelCatalog:
        return ModelCatalog(tuple(await self.list_models()), self.unavailable)

    async def models_on_cpu(self) -> list[str]:
        return self.on_cpu

    async def list_models(self) -> list[ModelInfo]:
        if self.fail_before:
            raise self.fail_before
        return self.models

    async def supports_vision(self, model: str) -> bool:
        return model in self.vision_models

    async def is_remote(self, model: str) -> bool:
        return model in self.remote_models

    async def stream_chat(
        self,
        model: str,
        messages: Sequence[ChatMessage],
        params: GenerationParams | None = None,
    ) -> AsyncIterator[str]:
        self.calls.append((model, list(messages)))
        self.params.append(params)
        if self.fail_before:
            raise self.fail_before
        for chunk in self.chunks:
            yield chunk
        if self.fail_after:
            raise self.fail_after


TEST_USERNAME = "void"
TEST_PASSWORD = "correct horse battery staple"
# Cheap parameters keep the suite fast; verification reads them from the hash itself.
CHEAP_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
TEST_PASSWORD_HASH = CHEAP_HASHER.hash(TEST_PASSWORD)
TEST_USER_ID = "0" * 32


def make_settings(**overrides: object) -> Settings:
    return Settings(app_env="test", _env_file=None, **overrides)  # type: ignore[call-arg, arg-type]


async def add_test_user(db: aiosqlite.Connection) -> None:
    """The account most tests use, with a known id. It is the first one: the owner."""
    await db.execute(
        "INSERT INTO users (id, username, username_key, password_hash, recovery_hash, is_owner,"
        " created_at, password_changed_at) VALUES (?, ?, ?, ?, '-', 1, '', '')",
        (TEST_USER_ID, TEST_USERNAME, TEST_USERNAME, TEST_PASSWORD_HASH),
    )
    await db.commit()


async def with_auth(application: FastAPI, db: aiosqlite.Connection) -> FastAPI:
    """What the lifespan does for the login, with cheap hashes."""
    application.state.auth_service = AuthService(
        application.state.settings,
        SqliteUserRepository(db),
        SqliteSessionRepository(db),
        hasher=CHEAP_HASHER,
    )
    return application


async def log_in(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/auth/sign-in", json={"username": TEST_USERNAME, "password": TEST_PASSWORD}
    )
    assert response.status_code == 204, response.text


@pytest.fixture
def fake_llm() -> FakeLLMProvider:
    return FakeLLMProvider()


@pytest.fixture
async def empty_db() -> AsyncIterator[aiosqlite.Connection]:
    """A new database, without accounts."""
    connection = await connect(":memory:")
    yield connection
    await connection.close()


@pytest.fixture
async def db(empty_db: aiosqlite.Connection) -> aiosqlite.Connection:
    await add_test_user(empty_db)
    return empty_db


@pytest.fixture
def repo(db: aiosqlite.Connection) -> SqliteConversationRepository:
    return SqliteConversationRepository(db, TEST_USER_ID)


@pytest.fixture
async def personality_repo(db: aiosqlite.Connection) -> SqlitePersonalityRepository:
    repository = SqlitePersonalityRepository(db, TEST_USER_ID)
    await repository.seed_builtins(BUILTIN_PERSONALITIES)
    return repository


@pytest.fixture
async def osint_repo(db: aiosqlite.Connection) -> SqliteOsintSourceRepository:
    repository = SqliteOsintSourceRepository(db, TEST_USER_ID)
    await repository.seed_builtins(BUILTIN_OSINT_SOURCES)
    return repository


@pytest.fixture
async def app(
    fake_llm: FakeLLMProvider,
    repo: SqliteConversationRepository,
    personality_repo: SqlitePersonalityRepository,
    osint_repo: SqliteOsintSourceRepository,
    db: aiosqlite.Connection,
    tmp_path: Path,
) -> FastAPI:
    # ASGITransport doesn't run the lifespan, so wire what it would have created.
    application = create_app(make_settings())
    application.dependency_overrides[get_llm_provider] = lambda: fake_llm
    application.state.conversations = repo
    application.state.labs = SqliteLabRepository(db, TEST_USER_ID)
    application.state.personalities = personality_repo
    application.state.osint_sources = osint_repo
    application.state.attachments = SqliteAttachmentRepository(db, TEST_USER_ID)
    application.state.feedback = SqliteFeedbackRepository(db, TEST_USER_ID)
    application.state.memories = SqliteMemoryRepository(db, TEST_USER_ID)
    application.state.app_settings = SqliteAppSettingsRepository(db, TEST_USER_ID)
    application.state.file_storage = LocalFileStorage(tmp_path / "uploads")
    application.state.history_summaries = HistorySummaries(
        SqliteSummaryRepository(db), repo, application.state.attachments
    )
    return await with_auth(application, db)


@pytest.fixture
def make_client() -> Callable[[FastAPI], httpx.AsyncClient]:
    def _make(application: FastAPI) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=application)
        return httpx.AsyncClient(transport=transport, base_url="http://testserver")

    return _make


@pytest.fixture
async def anon_client(
    app: FastAPI, make_client: Callable[[FastAPI], httpx.AsyncClient]
) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(app) as c:
        yield c


@pytest.fixture
async def client(anon_client: httpx.AsyncClient) -> httpx.AsyncClient:
    await log_in(anon_client)
    return anon_client
