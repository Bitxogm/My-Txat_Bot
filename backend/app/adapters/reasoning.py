"""Removes what a model leaks of its reasoning at the start of a reply."""

import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from typing import cast

from app.core.errors import EmptyReplyError

# Only <think> opens a block: a reply may well start with an XML example of another name.
_OPENING = re.compile(r"<\s*think\s*>", re.IGNORECASE)
_CLOSING = re.compile(r"<\s*/\s*think\s*>", re.IGNORECASE)
# A closing tag on its own, whole or without its first characters.
_LEFTOVER = re.compile(
    r"(?:<\s*/|/)?\s*(?:think|thinking|thought|reasoning)\s*>",
    re.IGNORECASE,
)
_TAGS = (
    "<think>",
    *(
        f"{start}{name}>"
        for name in ("think", "thinking", "thought", "reasoning")
        for start in ("</", "/", "")
    ),
)
# Blank and invisible characters that may come before a tag.
_BLANK = " \t\r\n\u200b\u200c\u200d\u2060\ufeff"
# The longest a tag may be, with spaces inside: enough to find one split between two chunks.
_TAG_MAX_CHARS = 20


def _may_be_a_tag(text: str) -> bool:
    compact = "".join(text.lower().split())
    return len(text) < _TAG_MAX_CHARS and any(tag.startswith(compact) for tag in _TAGS)


async def without_reasoning(chunks: AsyncIterator[str]) -> AsyncIterator[str]:
    """The reply without the reasoning tags it starts with, nor what is inside a <think> block.

    The servers already separate the reasoning, but some models write part of it in the reply.
    Only the start is touched: further on, a tag may be what the user asked about. Text before a
    closing tag that never had its opening one stays: by then it has already been streamed.

    Args:
        chunks: The reply as the provider streams it.

    Yields:
        The same chunks, except the first ones if they have to be cleaned. While a block is
        dropped, empty ones: the answer has to start for the user to be able to stop it.

    Raises:
        EmptyReplyError: There was nothing but reasoning.
    """
    pending = ""
    inside = removed = started = False
    # Closed with this one: the user stopping the reply has to reach the model server.
    async with aclosing(cast(AsyncGenerator[str], chunks)) as source:
        async for chunk in source:
            if started:
                yield chunk
                continue
            pending += chunk
            while True:
                if inside:
                    closing = _CLOSING.search(pending)
                    if closing is None:
                        pending = pending[-_TAG_MAX_CHARS:]
                        yield ""
                        break
                    pending, inside = pending[closing.end() :], False
                    continue
                text = pending.lstrip(_BLANK)
                tag = _OPENING.match(text) or _LEFTOVER.match(text)
                if tag is not None:
                    inside, removed = tag.re is _OPENING, True
                    pending = text[tag.end() :]
                    continue
                if not _may_be_a_tag(text):
                    started = True
                    yield text if removed else pending
                break
    if started:
        return
    rest = "" if inside else pending
    if removed and not rest.strip(_BLANK):
        raise EmptyReplyError
    if rest:
        yield rest.lstrip(_BLANK) if removed else rest
