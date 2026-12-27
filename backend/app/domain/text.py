"""Cleaning untrusted text before it goes into the prompt as delimited data.

Shared by every block the model sees (files, RAG fragments, the history summary), so a text can't
close its own block nor open another one's.
"""

import re
import unicodedata

_HIDDEN = frozenset({"Cf", "Co", "Cs", "Cn"})

# Tags of every delimited block the model sees. A slash is needed between the two runs of spaces:
# with it optional, "<" plus many spaces would take quadratic time.
_BLOCK_TAG = re.compile(
    r"<(\s*(?:/\s*)?(?:fragmento|memoria|fichero|personalidad|catalogo_osint|resumen|conversacion))",
    re.IGNORECASE,
)


def clean_text(text: str) -> str:
    """Untrusted text as the model will read it: NFKC (so look-alike full-width tags become plain
    ASCII) and without invisible characters (format/bidi/zero-width, Unicode tag characters,
    private use) or control characters other than tab and newline, which could carry
    instructions the user can't see."""
    text = unicodedata.normalize("NFKC", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(
        ch
        for ch in text
        if ch in "\t\n"
        or (unicodedata.category(ch) not in _HIDDEN and unicodedata.category(ch) != "Cc")
    )


def neutralize_tags(text: str) -> str:
    r"""The text with every block tag broken: ``<`` becomes ``<\``, so no tag can form, not even
    by joining what is left around a removed one.

    A text that hides a tag (invisible or full-width characters) is replaced by its cleaned form.
    Any other text keeps its characters: documentation about Unicode payloads needs them.

    Args:
        text: Untrusted text.

    Returns:
        The text, safe to put inside a delimited block.
    """
    escaped = _BLOCK_TAG.sub(r"<\\\1", text)
    cleaned = clean_text(escaped)
    return _BLOCK_TAG.sub(r"<\\\1", cleaned) if _BLOCK_TAG.search(cleaned) else escaped
