"""Conversations and their messages: the persistent chat (personality snapshot, memory,
attachments).
"""

import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.api.dependencies import (
    CurrentSession,
    get_app_settings,
    get_app_settings_repository,
    get_attachment_repository,
    get_conversation_repository,
    get_feedback_repository,
    get_file_storage,
    get_history_summaries,
    get_lab_repository,
    get_llm_provider,
    get_memory_repository,
    get_osint_source_repository,
    get_personality_repository,
    get_rag,
    get_summarizer,
    reply_in_progress,
    schedule_corrections_sync,
)
from app.api.generation import context_for
from app.api.routes.chat import MAX_CONTENT_CHARS
from app.api.routes.personalities import PERSONALITY_ID_PATTERN
from app.api.streaming import stream_reply
from app.core.config import RagSourceConfig, Settings
from app.core.errors import (
    AttachmentNotFoundError,
    BadRequestError,
    ContextTooLongError,
    ConversationNotFoundError,
    LabLocalOnlyError,
    LabNotFoundError,
    ModelWithoutVisionError,
    PersonalityLockedError,
    PersonalityNotFoundError,
)
from app.domain.attachment import (
    MAX_ATTACHMENTS_PER_MESSAGE,
    MAX_IMAGES_PER_REQUEST,
    Attachment,
)
from app.domain.chat import ImageData, Role
from app.domain.context import Turn, fit_history
from app.domain.conversation import (
    TITLE_MAX_CHARS,
    Conversation,
    Generation,
    HistoryUse,
    MessageStatus,
    PersonalitySnapshot,
    StoredMessage,
    title_from_message,
)
from app.domain.feedback import Feedback, FeedbackReason, Rating
from app.domain.history_summary import SummaryPart, format_parts, to_parts
from app.domain.memory import MemorySnapshot, format_memory_block, sent_memories
from app.domain.osint import format_osint_catalog, needs_osint_catalog
from app.domain.personality import DEFAULT_PERSONALITY_ID, Personality
from app.domain.prompts import BASE_PROMPT_VERSION, compose_system_prompt
from app.domain.rag import (
    PRIVATE_REPLY_OMITTED,
    RagChunk,
    ReplyUse,
    Visibility,
    allowed,
    format_fragments_block,
)
from app.domain.summary_prompt import SUMMARY_PROMPT_VERSION
from app.history.summaries import HistorySummaries
from app.history.summarizer import HistorySummarizer, SummaryJob, is_history
from app.ports.attachments import AttachmentRepository
from app.ports.conversations import ConversationRepository
from app.ports.feedback import FeedbackRepository
from app.ports.file_storage import FileStorage
from app.ports.labs import LabRepository
from app.ports.llm import LLMProvider
from app.ports.memories import AppSettingsRepository, MemoryRepository
from app.ports.osint_sources import OsintSourceRepository
from app.ports.personalities import PersonalityRepository
from app.rag.retrieval import retrieve
from app.rag.runtime import RagRuntime
from app.rag.visibility import EffectiveVisibility

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations", tags=["conversations"])

ConversationId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
Repo = Annotated[ConversationRepository, Depends(get_conversation_repository)]


class PersonalityRef(BaseModel):
    """The personality a conversation was created with (snapshot, read-only).

    `id` is null if that personality has since been deleted; name and icon are kept.
    """

    id: str | None
    name: str
    icon: str | None


class LabRefOut(BaseModel):
    """The lab of a conversation, for the lists."""

    id: str
    name: str


class ConversationOut(BaseModel):
    id: str
    title: str
    model: str
    created_at: datetime
    updated_at: datetime
    personality: PersonalityRef | None
    rag_enabled: bool
    lab: LabRefOut | None = None

    @classmethod
    def of(cls, c: Conversation) -> "ConversationOut":
        snap = c.personality
        return cls(
            id=c.id,
            title=c.title,
            model=c.model,
            created_at=c.created_at,
            updated_at=c.updated_at,
            rag_enabled=c.rag_enabled,
            lab=LabRefOut(id=c.lab.id, name=c.lab.name) if c.lab else None,
            # Conversations from before personalities existed have no snapshot name.
            personality=(
                PersonalityRef(id=snap.id, name=snap.name, icon=snap.icon) if snap.name else None
            ),
        )


class MessageAttachment(BaseModel):
    id: str
    filename: str
    kind: str
    size_bytes: int
    truncated: bool


class MessageFeedback(BaseModel):
    """The rating of an assistant reply, as shown next to it."""

    rating: Rating
    reasons: list[FeedbackReason]
    correction: str | None

    @classmethod
    def of(cls, f: Feedback) -> "MessageFeedback":
        return cls(rating=f.rating, reasons=list(f.reasons), correction=f.correction)


class RagSourceOut(BaseModel):
    """A fragment a reply was sent, for its [n] citations (docs/specs/rag.md). No text: a
    correction links to its rating by message id (``path``). ``label`` is the source's name for
    the user, from the current configuration (its plain name if it is no longer there). A source
    that is no longer public loses its links, also in older replies."""

    n: int
    source: str
    label: str
    visibility: str
    path: str
    heading: str
    url: str

    @classmethod
    def of(cls, c: RagChunk, sources: Mapping[str, RagSourceConfig]) -> "RagSourceOut":
        configured = sources.get(c.source)
        return cls(
            n=c.n,
            source=c.source,
            label=configured.label if configured else c.source,
            visibility=c.visibility,
            path=c.path,
            heading=c.heading,
            url=c.url if configured is None or configured.visibility == "public" else "",
        )


class HistoryUseOut(BaseModel):
    """What a reply wasn't sent whole: how many of the oldest messages went summarised, and how
    many didn't go at all (ADR-030)."""

    summarized: int
    dropped: int

    @classmethod
    def of(cls, h: HistoryUse | None) -> "HistoryUseOut | None":
        return cls(summarized=h.summarized, dropped=h.dropped) if h else None


class MessageOut(BaseModel):
    id: int
    role: Role
    content: str
    status: MessageStatus
    created_at: datetime
    attachments: list[MessageAttachment] = []
    feedback: MessageFeedback | None = None
    # The RAG fragments the reply was sent; None for user messages and older replies.
    sources: list["RagSourceOut"] | None = None
    # None if it was sent the whole history, for user messages and for older replies.
    context: HistoryUseOut | None = None

    @classmethod
    def of(
        cls,
        m: StoredMessage,
        attachments: list[Attachment] | None = None,
        feedback: Feedback | None = None,
        *,
        rag_sources: Mapping[str, RagSourceConfig],
    ) -> "MessageOut":
        return cls(
            id=m.id,
            role=m.role,
            content=m.content,
            status=m.status,
            created_at=m.created_at,
            feedback=MessageFeedback.of(feedback) if feedback else None,
            context=HistoryUseOut.of(m.generation.history) if m.generation else None,
            sources=(
                [RagSourceOut.of(c, rag_sources) for c in m.generation.rag_chunks]
                if m.generation and m.generation.rag_chunks is not None
                else None
            ),
            attachments=[
                MessageAttachment(
                    id=a.id,
                    filename=a.filename,
                    kind=a.kind,
                    size_bytes=a.size_bytes,
                    truncated=a.truncated,
                )
                for a in attachments or []
            ],
        )


class ConversationList(BaseModel):
    conversations: list[ConversationOut]


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class ConversationPatch(BaseModel):
    # The title is always editable. The personality only while the conversation is a draft, with
    # no user message yet (ADR-022); after that its snapshot is fixed (ADR-013).
    model_config = ConfigDict(extra="forbid")

    title: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_MAX_CHARS),
        ]
        | None
    ) = None
    personality_id: str | None = Field(default=None, pattern=PERSONALITY_ID_PATTERN)
    # The composer's "Conocimiento" switch (RAG), always editable.
    rag_enabled: bool | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> "ConversationPatch":
        if self.title is None and self.personality_id is None and self.rag_enabled is None:
            raise ValueError("Indica title, personality_id o rag_enabled")
        return self


AttachmentRef = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class SendMessage(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_CONTENT_CHARS)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    # Files uploaded to this conversation and not sent yet (POST .../attachments).
    attachment_ids: list[AttachmentRef] = Field(
        default_factory=list, max_length=MAX_ATTACHMENTS_PER_MESSAGE
    )


Attachments = Annotated[AttachmentRepository, Depends(get_attachment_repository)]


# Far above what a part can take: the view shows them whole.
SUMMARY_VIEW_MAX_CHARS = 100_000


def _by_message(attachments: list[Attachment]) -> dict[int, list[Attachment]]:
    grouped: dict[int, list[Attachment]] = {}
    for attachment in attachments:
        if attachment.message_id is not None:
            grouped.setdefault(attachment.message_id, []).append(attachment)
    return grouped


class NewConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str | None = Field(default=None, min_length=1, max_length=200)
    personality_id: str | None = Field(default=None, pattern=PERSONALITY_ID_PATTERN)
    # It can't change later (docs/specs/lab-sessions.md).
    lab_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


async def _require(repo: ConversationRepository, conversation_id: str) -> Conversation:
    conversation = await repo.get(conversation_id)
    if conversation is None:
        raise ConversationNotFoundError
    return conversation


def _snapshot_of(personality: Personality) -> PersonalitySnapshot:
    fields = personality.fields
    return PersonalitySnapshot(
        id=personality.id,
        name=fields.name,
        icon=fields.icon,
        system_prompt=fields.system_prompt,
        params=fields.params,
    )


async def _snapshot(
    personalities: PersonalityRepository, personality_id: str
) -> PersonalitySnapshot:
    personality = await personalities.get(personality_id)
    if personality is None:
        raise PersonalityNotFoundError
    return _snapshot_of(personality)


def _resolve_model(requested: str | None, fallback: str, settings: Settings) -> str:
    model = requested or fallback or settings.default_model
    if not model:
        raise BadRequestError("Indica un modelo: no hay DEFAULT_MODEL configurado")
    return model


async def _is_remote(model: str, settings: Settings, llm: LLMProvider) -> bool:
    """Whether what is sent to a model may leave the user's machines. Fails closed (rag-sources
    spec): by its id and settings (Ollama's cloud tags, a remote Ollama, a provider without
    _LOCAL), then by what the server says (an alias of a cloud model)."""
    return not settings.is_local_model(model) or await llm.is_remote(model)


@router.get("")
async def list_conversations(repo: Repo) -> ConversationList:
    """The conversations with at least one message, most recent first (drafts are hidden,
    ADR-022).
    """
    return ConversationList(conversations=[ConversationOut.of(c) for c in await repo.list_all()])


@router.post("", status_code=201)
async def create_conversation(
    body: NewConversation,
    repo: Repo,
    personalities: Annotated[PersonalityRepository, Depends(get_personality_repository)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    labs: Annotated[LabRepository, Depends(get_lab_repository)],
    llm: Annotated[LLMProvider, Depends(get_llm_provider)],
) -> ConversationOut:
    """The personality is fixed here: its prompt and parameters are copied into the conversation.
    The lab too, and with one the model has to be local (409)."""
    if body.lab_id is not None and await labs.get(body.lab_id) is None:
        raise LabNotFoundError
    personality = await personalities.get(body.personality_id or DEFAULT_PERSONALITY_ID)
    if personality is None:
        raise PersonalityNotFoundError
    model = _resolve_model(body.model, personality.fields.default_model or "", settings)
    if body.lab_id is not None and await _is_remote(model, settings, llm):
        raise LabLocalOnlyError
    snapshot = _snapshot_of(personality)
    return ConversationOut.of(await repo.create("Nueva conversación", model, snapshot, body.lab_id))


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: ConversationId,
    repo: Repo,
    attachments: Attachments,
    feedback: Annotated[FeedbackRepository, Depends(get_feedback_repository)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ConversationDetail:
    """A conversation with its messages, their files and their ratings."""
    conversation = await _require(repo, conversation_id)
    messages = await repo.messages(conversation_id)
    by_message = _by_message(await attachments.list_for_conversation(conversation_id))
    ratings = await feedback.for_conversation(conversation_id)
    return ConversationDetail(
        **ConversationOut.of(conversation).model_dump(),
        messages=[
            MessageOut.of(
                m,
                by_message.get(m.id),
                ratings.get(m.id),
                rag_sources=settings.rag_sources_by_name,
            )
            for m in messages
        ],
    )


@router.patch("/{conversation_id}")
async def update_conversation(
    conversation_id: ConversationId,
    body: ConversationPatch,
    repo: Repo,
    personalities: Annotated[PersonalityRepository, Depends(get_personality_repository)],
) -> ConversationOut:
    """Rename it, turn its RAG on or off, or change the personality of a draft (409 once it
    has a message)."""
    await _require(repo, conversation_id)
    if body.personality_id is not None:
        snapshot = await _snapshot(personalities, body.personality_id)
        if not await repo.set_personality_if_draft(conversation_id, snapshot):
            await _require(repo, conversation_id)  # deleted meanwhile -> 404, not 409
            raise PersonalityLockedError
    updated = await repo.update(conversation_id, title=body.title, rag_enabled=body.rag_enabled)
    if updated is None:
        raise ConversationNotFoundError
    return ConversationOut.of(updated)


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(
    request: Request,
    conversation_id: ConversationId,
    repo: Repo,
    attachments: Attachments,
    storage: Annotated[FileStorage, Depends(get_file_storage)],
    summarizer: Annotated[HistorySummarizer | None, Depends(get_summarizer)],
) -> None:
    """Delete it with its messages, ratings and files (also on disk)."""
    await _require(repo, conversation_id)  # before touching the work of somebody else's
    if summarizer is not None:
        await summarizer.cancel(conversation_id)  # its text stops going to the model
    # The rows go with the conversation (ON DELETE CASCADE); the files on disk are removed here.
    keys = await attachments.storage_keys(conversation_id)
    deleted = await repo.delete(conversation_id)
    if summarizer is not None:
        # Again: a reply that ended in between may have started another one.
        await summarizer.cancel(conversation_id)
    if not deleted:
        raise ConversationNotFoundError
    schedule_corrections_sync(request)  # its ratings went with it
    for key in keys:
        try:
            await storage.delete(key)
        except OSError as exc:  # the rest still go; the startup sweep retries leftovers
            logger.warning("Could not delete an attachment file: %s", type(exc).__name__)


class SummaryPartOut(BaseModel):
    """A run of old messages as the model gets it. The text is plain: it may quote anything that
    was pasted in the conversation."""

    first_message_id: int
    last_message_id: int
    messages: int
    text: str
    model: str
    created_at: datetime


class SummaryOut(BaseModel):
    # Whether HISTORY_SUMMARY is on: with it off the parts are kept, but not sent.
    enabled: bool
    parts: list[SummaryPartOut]


@router.get("/{conversation_id}/summary")
async def get_summary(
    conversation_id: ConversationId,
    repo: Repo,
    summaries: Annotated[HistorySummaries, Depends(get_history_summaries)],
    feedback: Annotated[FeedbackRepository, Depends(get_feedback_repository)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SummaryOut:
    """The summary of its old messages as it is now, only what still matches them."""
    await _require(repo, conversation_id)
    messages = await repo.messages(conversation_id)
    ids = [m.id for m in messages if is_history(m)]
    parts: list[SummaryPartOut] = []
    for summary in await summaries.valid(
        conversation_id, messages, EffectiveVisibility(settings, feedback), SUMMARY_PROMPT_VERSION
    ):
        for part in to_parts([summary], ids):
            parts.append(
                SummaryPartOut(
                    first_message_id=summary.content.first_message_id,
                    last_message_id=summary.content.last_message_id,
                    messages=part.end - part.start,
                    text="\n".join(format_parts([part], SUMMARY_VIEW_MAX_CHARS)),
                    model=summary.content.model,
                    created_at=summary.created_at,
                )
            )
    return SummaryOut(enabled=settings.history_summary, parts=parts)


@router.delete("/{conversation_id}/summary", status_code=204)
async def delete_summary(
    conversation_id: ConversationId,
    repo: Repo,
    summaries: Annotated[HistorySummaries, Depends(get_history_summaries)],
    summarizer: Annotated[HistorySummarizer | None, Depends(get_summarizer)],
) -> None:
    """Discard the summary; the messages stay. It is written again after a later reply."""
    await _require(repo, conversation_id)
    if summarizer is not None:
        await summarizer.cancel(conversation_id)
    await summaries.discard(conversation_id)


async def _summary_parts(
    summaries: HistorySummaries,
    conversation_id: str,
    messages: list[StoredMessage],
    effective: EffectiveVisibility,
) -> list[SummaryPart]:
    """The summaries as parts of the history that is sent. Any error is the same as having none:
    the history is trimmed as always."""
    try:
        valid = await summaries.valid(conversation_id, messages, effective, SUMMARY_PROMPT_VERSION)
    except Exception as exc:
        logger.warning("Could not read the history summaries: %s", type(exc).__name__)
        return []
    return to_parts(valid, [m.id for m in messages if is_history(m)])


@router.post(
    "/{conversation_id}/messages",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
    dependencies=[Depends(reply_in_progress)],
)
async def send_message(
    conversation_id: ConversationId,
    body: SendMessage,
    session: CurrentSession,
    repo: Repo,
    llm: Annotated[LLMProvider, Depends(get_llm_provider)],
    osint_sources: Annotated[OsintSourceRepository, Depends(get_osint_source_repository)],
    attachments: Attachments,
    storage: Annotated[FileStorage, Depends(get_file_storage)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    memories: Annotated[MemoryRepository, Depends(get_memory_repository)],
    app_settings: Annotated[AppSettingsRepository, Depends(get_app_settings_repository)],
    feedback: Annotated[FeedbackRepository, Depends(get_feedback_repository)],
    rag: Annotated[RagRuntime | None, Depends(get_rag)],
    summaries: Annotated[HistorySummaries, Depends(get_history_summaries)],
    summarizer: Annotated[HistorySummarizer | None, Depends(get_summarizer)],
) -> StreamingResponse:
    """Save the user message, stream the reply (same SSE events as /api/chat) and save it.

    The reply is saved as `done`, `stopped` (client disconnected) or `error`. Failed turns and
    empty replies are not sent back to the model as history.
    """
    conversation = await _require(repo, conversation_id)
    model = _resolve_model(body.model, conversation.model, settings)

    # Attachments must belong to this conversation and not have been sent before.
    requested = list(dict.fromkeys(body.attachment_ids))
    sending: list[Attachment] = []
    for attachment_id in requested:
        attachment = await attachments.get(conversation_id, attachment_id)
        if attachment is None:
            raise AttachmentNotFoundError
        if attachment.message_id is not None:
            raise BadRequestError("Ese fichero ya se envió en otro mensaje")
        sending.append(attachment)

    remote = await _is_remote(model, settings, llm)
    if remote and conversation.lab is not None:
        raise LabLocalOnlyError  # nothing was stored nor sent
    vision = await llm.supports_vision(model)
    if not vision and any(a.kind == "image" for a in sending):
        raise ModelWithoutVisionError

    previous = await repo.messages(conversation_id)
    is_first_message = not any(m.role == "user" for m in previous)
    snapshot = conversation.personality
    budget, params = context_for(model, snapshot.params, settings)

    # The system prompt is composed on every turn (never stored as a message): the base layer
    # comes from code, so a fix to it also reaches older conversations; the personality layer
    # is the conversation's own snapshot (ADR-013).
    # The OSINT catalog is knowledge, not part of the snapshot: the Auditor always gets the
    # sources that are active right now (ADR-014).
    reference = ""
    if needs_osint_catalog(snapshot.id):
        reference = format_osint_catalog(await osint_sources.list_all(active_only=True))
    # The user's memory (ADR-025) goes to local models; to cloud ones only if the user allowed it.
    injected: list[MemorySnapshot] = []
    if not remote or await app_settings.memory_to_remote():
        injected = sent_memories(await memories.in_use(datetime.now(UTC)))
    system_prompt = compose_system_prompt(
        snapshot.system_prompt, reference, format_memory_block(injected)
    )
    # RAG fragments (docs/specs/rag.md): private sources follow the same rule as the memory,
    # with their own switch. They only go into what is sent, never into the stored message.
    chunks: list[RagChunk] = []
    # Local sources never go to a cloud model, whatever the switch says (ADR-029).
    level: Visibility = "local"
    if remote:
        level = "private" if await app_settings.rag_private_to_remote() else "public"
    if conversation.rag_enabled and rag is not None:
        # The writeups and the other personal sources are the owner's: anyone in the network can
        # sign up, and would only have to ask for them (ADR-032).
        searched = settings if session.is_owner else settings.with_shared_rag_sources()
        chunks = await retrieve(rag, body.content, searched, feedback, level=level)

    # File contents go inside the user's message as delimited DATA, never in the system prompt.
    by_message = _by_message(await attachments.list_for_conversation(conversation_id))
    earlier = [m for m in previous if is_history(m)]
    # Images travel as images, only to a vision model, and only the newest few (each costs
    # hundreds of tokens and GPU time on every turn); older ones keep just their name.
    images = [
        a
        for m in earlier
        if m.role == "user"
        for a in by_message.get(m.id, [])
        if a.kind == "image"
    ] + [a for a in sending if a.kind == "image"]
    chosen = {a.id for a in images[-MAX_IMAGES_PER_REQUEST:]} if vision else set()

    async def images_of(files: list[Attachment]) -> tuple[ImageData, ...]:
        loaded: list[ImageData] = []
        for a in files:
            if a.id not in chosen:
                continue
            try:
                loaded.append(ImageData(mime=a.mime, data=await storage.read(a.storage_key)))
            except (FileNotFoundError, ValueError):
                logger.warning("Image attachment file missing")
        return tuple(loaded)

    turns: list[Turn] = []
    # A reply written with private or local fragments may quote them: it doesn't go to a model
    # that may not see them, even as history. Worked out again on every request.
    replies = [m for m in earlier if m.role == "assistant"]
    hidden: set[int] = set()
    effective = EffectiveVisibility(settings, feedback)
    if level != "local":
        visibilities = await effective.replies(
            ReplyUse(m.generation.model, m.generation.rag_chunks)
            if m.generation
            else ReplyUse(None, None)
            for m in replies
        )
        hidden = {m.id for m, v in zip(replies, visibilities, strict=True) if not allowed(v, level)}
    for m in earlier:
        files = by_message.get(m.id, []) if m.role == "user" else []
        text = PRIVATE_REPLY_OMITTED if m.id in hidden else m.content
        turns.append(Turn(role=m.role, text=text, files=files, images=await images_of(files)))
    sending_images = await images_of(sending)
    # Only a local model gets summaries, whatever they cover: to a cloud one they would take old
    # messages that trimming keeps at home (ADR-030).
    parts: list[SummaryPart] = []
    if summarizer is not None and not remote:
        parts = await _summary_parts(summaries, conversation_id, previous, effective)
    # Shaped to the model's window BEFORE anything is stored: a message that can't fit is
    # refused (400 CONTEXT_TOO_LONG) instead of failing at the model. Fragments go before the
    # history; if even the message doesn't fit with them, the least relevant go first.
    while True:
        current = Turn(
            role="user",
            text=format_fragments_block(chunks, body.content),
            files=sending,
            images=sending_images,
        )
        try:
            fitted = fit_history(system_prompt, turns, current, budget, parts)
            break
        except ContextTooLongError:
            if not chunks:
                raise
            chunks = chunks[:-1]
    if (
        fitted.dropped_turns
        or fitted.summarized_turns
        or fitted.dropped_images
        or fitted.omitted_files
    ):
        logger.info(
            "History fitted to %d tokens: %d turns summarised, %d dropped, %d images and %d files"
            " left out",
            budget,
            fitted.summarized_turns,
            fitted.dropped_turns,
            fitted.dropped_images,
            fitted.omitted_files,
        )

    if conversation.lab is not None and await _is_remote(model, settings, llm):
        # Again: the RAG search takes a while, and `ollama create` can turn the name into an
        # alias of a cloud model meanwhile.
        raise LabLocalOnlyError
    user_message = await repo.add_message(conversation_id, "user", body.content, "done")
    # The checks above and this update are separate steps: a concurrent send may have taken a
    # file in between. Only the update decides; on a shortfall the turn is undone.
    linked = await attachments.attach_to_message(conversation_id, requested, user_message.id)
    if linked != len(requested):
        await attachments.release(user_message.id)
        await repo.delete_message(conversation_id, user_message.id)
        raise BadRequestError("Ese fichero ya se envió en otro mensaje")
    # The snapshot was read before the slow steps above; a draft's personality may have changed
    # in between (ADR-022). From here on the user message exists, so it can't change any more:
    # if it did, undo and let the client send again with what it now shows.
    current = await repo.get(conversation_id)
    if current is None or current.personality != snapshot:
        await attachments.release(user_message.id)
        await repo.delete_message(conversation_id, user_message.id)
        raise PersonalityLockedError(
            "La personalidad de la conversación ha cambiado; vuelve a enviar el mensaje"
        )

    provider = settings.provider_for(model)
    generation = Generation(
        model=model,
        provider=provider.name if provider else "ollama",
        base_prompt_version=BASE_PROMPT_VERSION,
        # The same list that went into the prompt, not one read again later.
        memories=tuple(injected),
        rag_chunks=tuple(replace(c, text="") for c in chunks),
        history=(
            HistoryUse(fitted.summarized_turns, fitted.dropped_turns)
            if fitted.summarized_turns or fitted.dropped_turns
            else None
        ),
    )

    async def save_reply(content: str, status: MessageStatus) -> StoredMessage:
        saved = await repo.add_message(conversation_id, "assistant", content, status, generation)
        if summarizer is not None and not remote and status != "error":
            # It starts once this reply has been sent whole.
            summarizer.schedule(
                SummaryJob(conversation_id, model, params, budget, fitted.history_room)
            )
        return saved

    async def undo_turn() -> None:
        # The model failed before answering (rate limit, unreachable...): the turn didn't
        # happen. The client puts the text back in the composer and the files are pending again.
        await attachments.release(user_message.id)
        await repo.delete_message(conversation_id, user_message.id)

    response = await stream_reply(
        llm,
        model,
        fitted.messages,
        on_finish=save_reply,
        params=params,
        on_early_error=undo_turn,
        sources=[RagSourceOut.of(c, settings.rag_sources_by_name).model_dump() for c in chunks],
        history=used.model_dump() if (used := HistoryUseOut.of(generation.history)) else None,
    )
    # Only once the model has started answering does the conversation take its model and title.
    await repo.update(
        conversation_id,
        model=model,
        title=title_from_message(body.content) if is_first_message else None,
    )
    return response
