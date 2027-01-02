"""Cleaning untrusted text before it goes into the prompt as delimited data.

Shared by every block the model sees (files, RAG fragments, the history summary), so a text can't
close its own block nor open another one's.
"""

import re
import unicodedata

_HIDDEN = frozenset({"Cf", "Co", "Cs", "Cn"})

# Line breaks other than \n: left as they are, one line could show as several.
_LINE_BREAKS = re.compile("\r\n|[\r\v\f\x85\u2028\u2029]")
# Letters that show as nothing (Hangul fillers, empty Braille).
_BLANKS = re.compile("[\u115f\u1160\u3164\uffa0\u2800]")

# Tags of every delimited block the model sees.
_BLOCK_TAG = re.compile(
    r"<([\s/]*(?:fragmento|memoria|fichero|personalidad|catalogo_osint|resumen|conversacion))",
    re.IGNORECASE,
)


def clean_text(text: str) -> str:
    """Untrusted text as the model will read it: NFKC (so look-alike full-width tags become plain
    ASCII) and without invisible characters (format/bidi/zero-width, Unicode tag characters,
    private use) or control characters other than tab and newline, which could carry
    instructions the user can't see. Every kind of line break becomes a newline."""
    text = unicodedata.normalize("NFKC", _LINE_BREAKS.sub("\n", text))
    return "".join(
        ch
        for ch in text
        if ch in "\t\n"
        or (unicodedata.category(ch) not in _HIDDEN and unicodedata.category(ch) != "Cc")
    )


def one_visible_line(text: str) -> str:
    """Untrusted text as one line, without anything that shows as nothing; "" if that is all."""
    return " ".join(clean_text(_BLANKS.sub("", text)).split())


def _skeleton(text: str) -> str:
    """The text without anything that can hide inside a tag: accents and other marks (they are
    kept in the text itself, languages and emojis need them), invisible and blank characters."""
    decomposed = unicodedata.normalize("NFKD", _BLANKS.sub("", text))
    return "".join(
        ch
        for ch in decomposed
        if ch in "\t\n" or unicodedata.category(ch) not in ("Mn", "Me", "Cf", "Cc", "Co", "Cn")
    )


def neutralize_tags(text: str) -> str:
    r"""The text with every block tag broken: ``<`` becomes ``<\``, so no tag can form, not even
    by joining what is left around a removed one.

    In a text that hides a tag (invisible, combining or full-width characters) every ``<`` is
    broken, on its cleaned form. Any other text keeps its characters: documentation about Unicode
    payloads needs them. Letters of another alphabet that look the same are not detected.

    Args:
        text: Untrusted text.

    Returns:
        The text, safe to put inside a delimited block.
    """
    escaped = _BLOCK_TAG.sub(r"<\\\1", text)
    if not _BLOCK_TAG.search(_skeleton(escaped)):
        return escaped
    return clean_text(text).replace("\u226e", "<").replace("<", "<\\")
