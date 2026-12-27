"""Fitting a conversation into the model's context window.

A model can only read `num_ctx` tokens: the system prompt, the history, the new message and the
reply it writes. Instead of letting the request fail (or the reply get cut), the history is
shaped to fit before it is sent: the newest turns are kept, older ones lose first their images,
then their files' contents, and the oldest are dropped, or sent summarised if there is a summary
(ADR-030). The model is told when that happened.

Token counts are estimates (no tokenizer for every model): text at 3 characters per token,
which overestimates Spanish prose and is close for code and Markdown; images from their size.
"""

import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.core.errors import ContextTooLongError
from app.domain.attachment import (
    ATTACHMENT_PROMPT_MAX_CHARS,
    Attachment,
    format_attachments_for_model,
)
from app.domain.chat import ChatMessage, ImageData, Role
from app.domain.history_summary import (
    SummaryPart,
    format_parts,
    format_summary_block,
    summary_overhead_chars,
)

CHARS_PER_TOKEN = 3
MESSAGE_OVERHEAD_TOKENS = 8
# Vision models cut images into 28x28 px tiles, one token each (Qwen-VL family; others use
# fewer). Images are stored at most 1568 px per side, so at most 56 x 56 tiles.
IMAGE_TILE_PX = 28
IMAGE_FALLBACK_TOKENS = 3200
# Room left for the reply: Ollama counts it inside the same window.
REPLY_RESERVE_TOKENS = 2048
# Files of the new message get at least this many characters each, or it doesn't fit.
MIN_FILE_CHARS = 1000
# Most of the history's room that summaries of the dropped turns can take (ADR-030).
SUMMARY_SHARE = 0.25

DROPPED_NOTE = (
    "[Nota del sistema: los {count} mensajes más antiguos de esta conversación no caben en el"
    " contexto del modelo y se han omitido.]"
)
# The same when the oldest ones go summarised (ADR-030), after the summary.
DROPPED_BESIDES_SUMMARY_NOTE = (
    "[Nota del sistema: otros {count} mensajes antiguos, que no están en el resumen, no caben y"
    " se han omitido.]"
)


def text_tokens(text: str) -> int:
    """Estimated tokens of a text (3 characters per token; see the module docstring)."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def image_size(data: bytes) -> tuple[int, int] | None:
    """Width and height of a PNG or JPEG, read from its header. Only for images the server
    re-encoded itself (adapters/files/images.py); anything else gives None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    if data.startswith(b"\xff\xd8"):
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                return None
            marker = data[i + 1]
            length = struct.unpack(">H", data[i + 2 : i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                height, width = struct.unpack(">HH", data[i + 5 : i + 9])
                return width, height
            i += 2 + length
    return None


def image_tokens(image: ImageData) -> int:
    """Estimated tokens of an image: one per 28x28 px tile, or a fixed amount if its size is
    unknown.
    """
    size = image_size(image.data)
    if size is None:
        return IMAGE_FALLBACK_TOKENS
    width, height = size
    return math.ceil(width / IMAGE_TILE_PX) * math.ceil(height / IMAGE_TILE_PX)


def message_tokens(message: ChatMessage) -> int:
    """Estimated tokens of a whole message: overhead, text and images."""
    return (
        MESSAGE_OVERHEAD_TOKENS
        + text_tokens(message.content)
        + sum(image_tokens(image) for image in message.images)
    )


def reply_reserve(budget: int) -> int:
    """Tokens kept free for the model's reply: 2048, or a quarter of a small budget."""
    return min(REPLY_RESERVE_TOKENS, budget // 4)


@dataclass(frozen=True, slots=True)
class Turn:
    """A message of the conversation before formatting. `images` are the ones that may be sent
    (already loaded; empty for a model without vision)."""

    role: Role
    text: str
    files: list[Attachment] = field(default_factory=list)
    images: tuple[ImageData, ...] = ()


@dataclass(frozen=True, slots=True)
class FittedHistory:
    """What fit_history sends, and what it had to leave out (to log it and tell the model).
    `summarized_turns` go as a summary, and don't count as dropped. `history_room` are the tokens
    the earlier turns had, summary included."""

    messages: list[ChatMessage]
    dropped_turns: int
    dropped_images: int
    omitted_files: int
    summarized_turns: int = 0
    history_room: int = 0


def _variants(turn: Turn) -> list[tuple[ChatMessage, int, int]]:
    """Ways to send an earlier turn, richest first, with the images and files each one drops."""
    if turn.role != "user":
        return [(ChatMessage(role=turn.role, content=turn.text), 0, 0)]
    text_files = sum(1 for f in turn.files if f.kind != "image")
    full = format_attachments_for_model(turn.files, turn.text)
    options = [(ChatMessage(role="user", content=full, images=turn.images), 0, 0)]
    if turn.images:
        options.append((ChatMessage(role="user", content=full), len(turn.images), 0))
    if text_files:
        stub = format_attachments_for_model(turn.files, turn.text, max_chars_per_file=0)
        options.append((ChatMessage(role="user", content=stub), len(turn.images), text_files))
    return options


def turn_tokens(turn: Turn) -> int:
    """Tokens of an earlier turn sent whole, with its images and files."""
    return message_tokens(_variants(turn)[0][0])


def _current_message(turn: Turn, room: int) -> ChatMessage:
    """The new message, with its files cut so the whole message fits in `room` tokens."""
    fixed = MESSAGE_OVERHEAD_TOKENS + sum(image_tokens(i) for i in turn.images)
    plain = ChatMessage(role="user", content=format_attachments_for_model(turn.files, turn.text, 0))
    if fixed + text_tokens(plain.content) > room:
        raise ContextTooLongError
    text_files = sum(1 for f in turn.files if f.kind != "image")
    if not text_files:
        return ChatMessage(role="user", content=plain.content, images=turn.images)
    spare_chars = (room - fixed - text_tokens(plain.content)) * CHARS_PER_TOKEN
    per_file = min(ATTACHMENT_PROMPT_MAX_CHARS, spare_chars // text_files - 200)
    if per_file < MIN_FILE_CHARS:
        raise ContextTooLongError
    content = format_attachments_for_model(turn.files, turn.text, per_file)
    return ChatMessage(role="user", content=content, images=turn.images)


def _fill(earlier: Sequence[Turn], room: int) -> tuple[list[ChatMessage], int, int]:
    """The newest turns that fit in `room` tokens, in order, with the images and files left out."""
    kept: list[ChatMessage] = []
    dropped_images = omitted_files = 0
    for turn in reversed(earlier):
        for message, images_lost, files_lost in _variants(turn):
            cost = message_tokens(message)
            if cost <= room:
                kept.append(message)
                room -= cost
                dropped_images += images_lost
                omitted_files += files_lost
                break
        else:
            break  # this turn doesn't fit in any form: it and everything older are left out
    kept.reverse()
    # The history must open with the user's turn, not with a reply to a dropped question.
    while kept and kept[0].role != "user":
        kept.pop(0)
    return kept, dropped_images, omitted_files


def _summarized(
    earlier: Sequence[Turn],
    summaries: Sequence[SummaryPart],
    room: int,
    without: Sequence[ChatMessage],
) -> tuple[list[ChatMessage], int, int, str, int] | None:
    """What to send when the history doesn't fit and part of it is summarised: the turns kept,
    the images and files left out, the summary block and how many messages it covers. None if no
    summary covers what is left out, or there is no room for one.

    `without` is what would be kept without summaries: its last exchange is never given up for
    one."""
    last = next((i for i in reversed(range(len(without))) if without[i].role == "user"), 0)
    spare = room - sum(message_tokens(message) for message in without[last:])
    reserve = min(int(room * SUMMARY_SHARE), spare)
    kept, images, files = _fill(earlier, room - reserve)
    dropped = len(earlier) - len(kept)
    parts = [part for part in summaries if part.start < dropped]
    chars = reserve * CHARS_PER_TOKEN - summary_overhead_chars(len(parts))
    if not parts or chars <= 0:
        return None
    texts = format_parts(parts, chars)
    sent = [(part, text) for part, text in zip(parts, texts, strict=True) if text]
    if not sent:
        return None
    # Rarely the whole reserve is used: what is left goes back to the turns. That can change
    # which ones are dropped, so the parts are chosen again (only fewer, never a larger block).
    block = format_summary_block([text for _, text in sent], 9999)
    kept, images, files = _fill(earlier, room - text_tokens(block))
    dropped = len(earlier) - len(kept)
    sent = [(part, text) for part, text in sent if part.start < dropped]
    if not sent:
        return None
    covered = sum(min(part.end, dropped) - part.start for part, _ in sent)
    return kept, images, files, format_summary_block([t for _, t in sent], covered), covered


def fit_history(
    system_prompt: str,
    earlier: list[Turn],
    current: Turn,
    budget: int,
    summaries: Sequence[SummaryPart] = (),
) -> FittedHistory:
    """The messages to send: system prompt, as much history as fits (newest first) and the new
    message.

    Args:
        system_prompt: Goes first, whole.
        earlier: The history, oldest first.
        current: The new message.
        budget: Tokens of the model's window.
        summaries: Summaries of parts of `earlier`, oldest first and without overlaps (ADR-030).
            Used only if some turn has to be dropped; without them, the result is ADR-018's.

    Returns:
        The messages and what was left out.

    Raises:
        ContextTooLongError: Not even the new message fits.
    """
    system = ChatMessage(role="system", content=system_prompt)
    room = budget - reply_reserve(budget) - message_tokens(system)
    # The note about dropped turns may be added later; keep room for it.
    room -= text_tokens(DROPPED_NOTE.format(count=9999)) + MESSAGE_OVERHEAD_TOKENS
    newest = _current_message(current, room)
    room -= message_tokens(newest)

    kept, dropped_images, omitted_files = _fill(earlier, room)
    dropped, covered, block = len(earlier) - len(kept), 0, ""
    if dropped and summaries:
        summarized = _summarized(earlier, summaries, room, kept)
        if summarized is not None:
            kept, dropped_images, omitted_files, block, covered = summarized
            dropped = len(earlier) - len(kept) - covered

    messages = [system, *kept, newest]
    notes = [block] if block else []
    if dropped:
        note = DROPPED_BESIDES_SUMMARY_NOTE if block else DROPPED_NOTE
        notes.append(note.format(count=dropped))
    if notes:
        first = messages[1]
        messages[1] = ChatMessage(
            role=first.role, content="\n\n".join([*notes, first.content]), images=first.images
        )
    return FittedHistory(
        messages=messages,
        dropped_turns=dropped,
        dropped_images=dropped_images,
        omitted_files=omitted_files,
        summarized_turns=covered,
        history_room=room,
    )
