"""Labs (docs/specs/lab-sessions.md): the authorized targets and the chats that work on them."""

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.api.dependencies import (
    get_attachment_repository,
    get_conversation_repository,
    get_file_storage,
    get_lab_repository,
    get_summarizer,
    schedule_corrections_sync,
)
from app.api.routes.conversations import ConversationOut
from app.core.errors import (
    InvalidLabHostError,
    LabChangedError,
    LabLimitError,
    LabNotFoundError,
    LabTargetUnconfirmedError,
)
from app.domain.lab.session import (
    LAB_NAME_MAX_CHARS,
    LAB_NOTES_MAX_CHARS,
    MAX_OWN_ADDRESSES,
    Lab,
    LabFields,
    clean_lab_name,
    clean_lab_notes,
)
from app.domain.lab.targets import (
    MAX_TARGETS,
    HostKind,
    InvalidTargetError,
    Target,
    parse_own_address,
    parse_target,
)
from app.history.summarizer import HistorySummarizer
from app.ports.attachments import AttachmentRepository
from app.ports.conversations import ConversationRepository
from app.ports.file_storage import FileStorage
from app.ports.labs import LabRepository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/labs", tags=["labs"])

LabId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
Repo = Annotated[LabRepository, Depends(get_lab_repository)]
Conversations = Annotated[ConversationRepository, Depends(get_conversation_repository)]

# Longer than any valid one: a range of two IPv6 addresses, or "*." and a domain.
_HOST_MAX_CHARS = 260


class TargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(max_length=_HOST_MAX_CHARS)
    # That there is an authorization, for what may belong to somebody else.
    confirmed: bool = False


class LabIn(BaseModel):
    """POST creates and PUT replaces the whole lab."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(max_length=LAB_NAME_MAX_CHARS), AfterValidator(clean_lab_name)]
    notes: Annotated[
        str, Field(max_length=LAB_NOTES_MAX_CHARS), AfterValidator(clean_lab_notes)
    ] = ""
    targets: list[TargetIn] = Field(default_factory=list, max_length=MAX_TARGETS)
    own_addresses: list[Annotated[str, Field(max_length=_HOST_MAX_CHARS)]] = Field(
        default_factory=list, max_length=MAX_OWN_ADDRESSES
    )


class LabReplace(LabIn):
    # Required: one left out by mistake would empty it.
    notes: Annotated[str, Field(max_length=LAB_NOTES_MAX_CHARS), AfterValidator(clean_lab_notes)]
    targets: list[TargetIn] = Field(max_length=MAX_TARGETS)
    own_addresses: list[Annotated[str, Field(max_length=_HOST_MAX_CHARS)]] = Field(
        max_length=MAX_OWN_ADDRESSES
    )


class TargetOut(BaseModel):
    kind: HostKind
    value: str
    # Whether it may belong to somebody else, so it was confirmed.
    needs_confirmation: bool


class LabOut(BaseModel):
    id: str
    name: str
    notes: str
    targets: list[TargetOut]
    own_addresses: list[str]
    # Every chat, also the ones without messages: the number DELETE asks for.
    conversation_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, lab: Lab) -> "LabOut":
        fields = lab.fields
        return cls(
            id=lab.id,
            name=fields.name,
            notes=fields.notes,
            targets=[
                TargetOut(kind=t.kind, value=t.value, needs_confirmation=t.needs_confirmation)
                for t in fields.targets
            ],
            own_addresses=list(fields.own),
            conversation_count=lab.conversations,
            created_at=lab.created_at,
            updated_at=lab.updated_at,
        )


class LabList(BaseModel):
    labs: list[LabOut]


class LabDetail(LabOut):
    # With at least one message, as in the general list.
    conversations: list[ConversationOut]


def _checked(body: LabIn, stored: tuple[Target, ...] = ()) -> LabFields:
    """The fields in their canonical form. ``stored`` are the targets already confirmed.

    The errors say the position and never the value: they could end up in a log.
    """
    known = {target.value for target in stored}
    targets: list[Target] = []
    for position, item in enumerate(body.targets, start=1):
        try:
            target = parse_target(item.value)
        except InvalidTargetError as exc:
            raise InvalidLabHostError(f"Objetivo {position}: {exc}") from exc
        if target.needs_confirmation and not item.confirmed and target.value not in known:
            raise LabTargetUnconfirmedError(
                f"Objetivo {position}: puede ser de otra persona o empresa."
                " Confirma que tienes autorización."
            )
        targets.append(target)
    own: list[str] = []
    for position, value in enumerate(body.own_addresses, start=1):
        try:
            own.append(parse_own_address(value))
        except InvalidTargetError as exc:
            raise InvalidLabHostError(f"Dirección propia {position}: {exc}") from exc
    return LabFields(
        body.name, body.notes, tuple(dict.fromkeys(targets)), tuple(dict.fromkeys(own))
    )


@router.get("")
async def list_labs(repo: Repo) -> LabList:
    """The user's labs, last saved first."""
    return LabList(labs=[LabOut.of(lab) for lab in await repo.list_all()])


@router.post("", status_code=201)
async def create_lab(body: LabIn, repo: Repo) -> LabOut:
    """Create one, with or without targets."""
    lab = await repo.create(_checked(body))
    if lab is None:
        raise LabLimitError
    return LabOut.of(lab)


@router.get("/{lab_id}")
async def get_lab(lab_id: LabId, repo: Repo, conversations: Conversations) -> LabDetail:
    """A lab with its chats."""
    lab = await repo.get(lab_id)
    if lab is None:
        raise LabNotFoundError
    chats = await conversations.list_all(lab_id=lab_id)
    return LabDetail(
        **LabOut.of(lab).model_dump(), conversations=[ConversationOut.of(c) for c in chats]
    )


@router.put("/{lab_id}")
async def replace_lab(lab_id: LabId, body: LabReplace, repo: Repo) -> LabOut:
    """Replace the name, the notes, the targets and the addresses, all at once."""
    lab = await repo.get(lab_id)
    if lab is None:
        raise LabNotFoundError
    updated = await repo.replace(lab_id, _checked(body, lab.fields.targets))
    if updated is None:  # deleted meanwhile
        raise LabNotFoundError
    return LabOut.of(updated)


@router.delete("/{lab_id}", status_code=204)
async def delete_lab(
    request: Request,
    lab_id: LabId,
    conversations: Annotated[int, Query(ge=0)],
    repo: Repo,
    attachments: Annotated[AttachmentRepository, Depends(get_attachment_repository)],
    storage: Annotated[FileStorage, Depends(get_file_storage)],
    summarizer: Annotated[HistorySummarizer | None, Depends(get_summarizer)],
) -> None:
    """Delete it with its chats and their files. ``conversations`` is how many the user was told:
    if there are others by now, nothing is deleted (409)."""
    if await repo.get(lab_id) is None:
        raise LabNotFoundError
    chats = await repo.conversation_ids(lab_id)
    if len(chats) != conversations:
        raise LabChangedError
    if summarizer is not None:
        for chat in chats:  # their text stops going to the model
            await summarizer.cancel(chat)
    # After the wait above. What arrives from here on stops the deletion.
    keys = [key for chat in chats for key in await attachments.storage_keys(chat)]
    deleted = await repo.delete(lab_id, chats, keys)
    if summarizer is not None:
        for chat in chats:  # a reply that ended in between may have started another one
            await summarizer.cancel(chat)
    if not deleted:
        if await repo.get(lab_id) is None:
            raise LabNotFoundError
        raise LabChangedError
    schedule_corrections_sync(request)  # their ratings went with them
    logger.info("Lab deleted with %d conversation(s) and %d file(s)", len(chats), len(keys))
    for key in keys:
        try:
            await storage.delete(key)
        except OSError as exc:  # the rest still go; the startup sweep retries leftovers
            logger.warning("Could not delete an attachment file: %s", type(exc).__name__)
