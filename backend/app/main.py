"""FastAPI application: wiring of settings, repositories, providers and routers."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.adapters.files.local_storage import LocalFileStorage, sweep_orphans
from app.adapters.llm_factory import build_llm_provider
from app.adapters.sqlite.attachments import SqliteAttachmentRepository
from app.adapters.sqlite.conversations import SqliteConversationRepository
from app.adapters.sqlite.database import connect, sqlite_path
from app.adapters.sqlite.feedback import SqliteFeedbackRepository
from app.adapters.sqlite.labs import SqliteLabRepository
from app.adapters.sqlite.memories import SqliteAppSettingsRepository, SqliteMemoryRepository
from app.adapters.sqlite.osint_sources import SqliteOsintSourceRepository
from app.adapters.sqlite.personalities import SqlitePersonalityRepository
from app.adapters.sqlite.summaries import SqliteSummaryRepository
from app.adapters.sqlite.users import SqliteSessionRepository, SqliteUserRepository
from app.api.dependencies import require_session
from app.api.routes import (
    attachments,
    auth,
    chat,
    conversations,
    feedback,
    health,
    labs,
    memories,
    models,
    osint_sources,
    personalities,
)
from app.core.auth import AuthService
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware, SameOriginMiddleware
from app.domain.builtin_osint_sources import BUILTIN_OSINT_SOURCES
from app.domain.builtin_personalities import BUILTIN_PERSONALITIES
from app.domain.user import ALL_USERS
from app.history.summaries import HistorySummaries
from app.history.summarizer import HistorySummarizer
from app.maintenance import sweep_stale_drafts
from app.rag.runtime import start_rag

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Tests pass their own settings; the lifespan opens the database, the
    providers and the login (AuthService).
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        llm, clients = build_llm_provider(settings)
        app.state.llm_provider = llm
        db = await connect(sqlite_path(settings.database_url))
        # The routes only get these bound to the user of the session (api/dependencies.py).
        app.state.conversations = SqliteConversationRepository(db, ALL_USERS)
        app.state.labs = SqliteLabRepository(db, ALL_USERS)
        app.state.feedback = SqliteFeedbackRepository(db, ALL_USERS)
        app.state.memories = SqliteMemoryRepository(db, ALL_USERS)
        app.state.app_settings = SqliteAppSettingsRepository(db, ALL_USERS)
        attachment_repo = SqliteAttachmentRepository(db, ALL_USERS)
        app.state.attachments = attachment_repo
        file_storage = LocalFileStorage(Path(settings.upload_dir))
        app.state.file_storage = file_storage
        try:
            drafts = await sweep_stale_drafts(
                app.state.conversations, attachment_repo, file_storage
            )
            if drafts:
                logger.info("Removed %d stale draft conversation(s)", drafts)
        except Exception as exc:  # housekeeping must never stop the backend from starting
            logger.warning("Could not sweep draft conversations: %s", type(exc).__name__)
        try:
            orphans = await sweep_orphans(file_storage, set(await attachment_repo.storage_keys()))
            if orphans:
                logger.info("Removed %d orphan upload file(s)", orphans)
        except OSError as exc:
            logger.warning("Could not sweep the upload folder: %s", type(exc).__name__)
        personality_repo = SqlitePersonalityRepository(db, ALL_USERS)
        await personality_repo.seed_builtins(BUILTIN_PERSONALITIES)
        app.state.personalities = personality_repo
        osint_repo = SqliteOsintSourceRepository(db, ALL_USERS)
        await osint_repo.seed_builtins(BUILTIN_OSINT_SOURCES)
        app.state.osint_sources = osint_repo
        app.state.auth_service = AuthService(
            settings, SqliteUserRepository(db), SqliteSessionRepository(db)
        )
        if not await app.state.auth_service.has_accounts():
            logger.warning(
                "There are no accounts yet: the first one to sign up is the owner of this"
                " installation and gets the data it already has"
            )
        app.state.rag = await start_rag(settings, app.state.feedback)
        summaries = HistorySummaries(
            SqliteSummaryRepository(db), app.state.conversations, attachment_repo
        )
        app.state.history_summaries = summaries
        app.state.summarizer = (
            HistorySummarizer(
                settings,
                llm,
                app.state.conversations,
                attachment_repo,
                app.state.feedback,
                summaries,
            )
            if settings.history_summary
            else None
        )
        logger.info("Backend started (env=%s)", settings.app_env)
        try:
            yield
        finally:
            # First: it uses the database and the model.
            if app.state.summarizer is not None:
                await app.state.summarizer.close()
            if app.state.rag is not None:
                await app.state.rag.close()
            await db.close()
            for http_client in clients:
                await http_client.aclose()

    docs_enabled = not settings.is_production
    app = FastAPI(
        title="Txat_bot API",
        lifespan=lifespan,
        docs_url="/api/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs_enabled else None,
    )

    app.state.settings = settings
    register_exception_handlers(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(
        SameOriginMiddleware,
        allowed_hosts=settings.allowed_host_list,
        allowed_origins=settings.cors_origin_list,
    )
    # Added last so it is the outermost user middleware: CORS preflights and errors get an ID too.
    app.add_middleware(RequestContextMiddleware)

    app.include_router(health.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    protected = [Depends(require_session)]
    app.include_router(models.router, prefix="/api", dependencies=protected)
    app.include_router(chat.router, prefix="/api", dependencies=protected)
    app.include_router(conversations.router, prefix="/api", dependencies=protected)
    app.include_router(labs.router, prefix="/api", dependencies=protected)
    app.include_router(attachments.router, prefix="/api", dependencies=protected)
    app.include_router(feedback.router, prefix="/api", dependencies=protected)
    app.include_router(memories.router, prefix="/api", dependencies=protected)
    app.include_router(personalities.router, prefix="/api", dependencies=protected)
    app.include_router(osint_sources.router, prefix="/api", dependencies=protected)
    return app


app = create_app()
