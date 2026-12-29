"""FastAPI dependencies: the get_* functions return what main.py put in app.state (settings,
provider, repositories, storage, auth), so routes can be tested with other instances.

A route never gets a repository of every user: the ones here are bound to the user of the session
(ADR-032), so what belongs to somebody else doesn't exist for it.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Cookie, Depends, Header, Request

from app.core.auth import SESSION_COOKIE, AuthService
from app.core.config import Settings
from app.core.errors import SessionUserChangedError
from app.domain.user import Session
from app.history.summaries import HistorySummaries
from app.history.summarizer import HistorySummarizer
from app.ports.attachments import AttachmentRepository
from app.ports.conversations import ConversationRepository
from app.ports.feedback import FeedbackRepository
from app.ports.file_storage import FileStorage
from app.ports.labs import LabRepository
from app.ports.llm import LLMProvider
from app.ports.memories import AppSettingsRepository, MemoryRepository
from app.ports.osint_sources import OsintSourceRepository
from app.ports.personalities import PersonalityRepository
from app.rag.runtime import RagRuntime


def get_auth_service(request: Request) -> AuthService:
    service: AuthService = request.app.state.auth_service
    return service


async def require_session(
    auth: Annotated[AuthService, Depends(get_auth_service)],
    token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    expected_user: Annotated[str | None, Header(alias="X-Txat-User")] = None,
) -> Session:
    """The session from the cookie, or 401 UNAUTHORIZED. Protects every router but the public
    routes of auth and health.

    The cookie is common to every tab: the header says which user the page believes it is. If
    another one signed in meanwhile, 409 SESSION_USER_CHANGED, so nothing is saved in their account.
    """
    session = await auth.authenticate(token)
    if expected_user is not None and expected_user != session.user_id:
        raise SessionUserChangedError
    return session


CurrentSession = Annotated[Session, Depends(require_session)]


def get_llm_provider(request: Request) -> LLMProvider:
    provider: LLMProvider = request.app.state.llm_provider
    return provider


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_conversation_repository(
    request: Request, session: CurrentSession
) -> ConversationRepository:
    repository: ConversationRepository = request.app.state.conversations
    return repository.for_user(session.user_id)


def get_lab_repository(request: Request, session: CurrentSession) -> LabRepository:
    repository: LabRepository = request.app.state.labs
    return repository.for_user(session.user_id)


def get_feedback_repository(request: Request, session: CurrentSession) -> FeedbackRepository:
    repository: FeedbackRepository = request.app.state.feedback
    return repository.for_user(session.user_id)


def get_rag(request: Request) -> RagRuntime | None:
    """The backend's RAG runtime, or None when the RAG is off (ADR-027)."""
    rag: RagRuntime | None = getattr(request.app.state, "rag", None)
    return rag


def schedule_corrections_sync(request: Request) -> None:
    """Re-sync the corrections of the RAG in the background, if the RAG is on (ADR-027).

    Called after a rating or a conversation changed in the database; never fails the request.
    """
    rag = getattr(request.app.state, "rag", None)
    if rag is not None:
        rag.corrections.schedule()


def get_history_summaries(request: Request) -> HistorySummaries:
    summaries: HistorySummaries = request.app.state.history_summaries
    return summaries


def get_summarizer(request: Request) -> HistorySummarizer | None:
    """The background summaries, or None when HISTORY_SUMMARY is off (ADR-030)."""
    summarizer: HistorySummarizer | None = getattr(request.app.state, "summarizer", None)
    return summarizer


async def reply_in_progress(request: Request) -> AsyncIterator[None]:
    """For the routes that stream a reply: stops the summary in progress, and lets none start
    until the last byte is sent (FastAPI ends it then, also on errors and disconnections)."""
    summarizer = get_summarizer(request)
    if summarizer is None:
        yield
        return
    async with summarizer.reply():
        yield


def get_memory_repository(request: Request, session: CurrentSession) -> MemoryRepository:
    repository: MemoryRepository = request.app.state.memories
    return repository.for_user(session.user_id)


def get_app_settings_repository(request: Request, session: CurrentSession) -> AppSettingsRepository:
    repository: AppSettingsRepository = request.app.state.app_settings
    return repository.for_user(session.user_id)


def get_personality_repository(request: Request, session: CurrentSession) -> PersonalityRepository:
    repository: PersonalityRepository = request.app.state.personalities
    return repository.for_user(session.user_id)


def get_osint_source_repository(request: Request, session: CurrentSession) -> OsintSourceRepository:
    repository: OsintSourceRepository = request.app.state.osint_sources
    return repository.for_user(session.user_id)


def get_attachment_repository(request: Request, session: CurrentSession) -> AttachmentRepository:
    repository: AttachmentRepository = request.app.state.attachments
    return repository.for_user(session.user_id)


def get_file_storage(request: Request) -> FileStorage:
    storage: FileStorage = request.app.state.file_storage
    return storage
