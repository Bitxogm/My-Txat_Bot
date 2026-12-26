"""Rendered man pages (plain text) turned into markdown sections (ADR-029, rag-sources spec).

``scripts/rag-fetch-man.sh`` renders the pages on the host; the backend never runs ``man``, it only
reads text. Sections start at the margin (``OPTIONS``) and subsections three spaces in; everything
else is indented. The result is ``# <tool>`` with ``##`` and ``###`` headings.
"""

import re
import unicodedata

from app.domain.rag import escape_markdown

# Lower case, digits and a few signs, like the script's whitelist.
MAN_NAME = re.compile(r"[a-z0-9][a-z0-9._+-]{0,31}")
MAX_HEADING_CHARS = 60
_INDENT = 7  # man's body indentation
_SUBSECTION_INDENT = 3

# Terminal sequences (CSI, OSC), in case a page was rendered with formatting. Bounded: no ReDoS.
_ANSI = re.compile(r"\x1b(?:\[[0-?]{0,32}[ -/]{0,8}[@-~]|\][^\x07\x1b\n]{0,2000}(?:\x07|\x1b\\))")
_OVERSTRIKE = re.compile(r".\x08")
# Header and footer: "SSH(1)   General Commands Manual   SSH(1)".
_PAGE_EDGE = re.compile(r"\S.{0,300}\([0-9][a-zA-Z]{0,8}\)\s*$")
# groff writes an unescaped "-" as U+2010: "Pn" with it would never match "-Pn".
_HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2212": "-"})


class ManPageError(ValueError):
    """The text is not a rendered man page."""


def _clean(text: str) -> str:
    text = _OVERSTRIKE.sub("", _ANSI.sub("", text.replace("\r\n", "\n")))
    text = text.translate(_HYPHENS).expandtabs(8)
    return "".join(c for c in text if c == "\n" or unicodedata.category(c) not in ("Cc", "Cf"))


def _heading(line: str, previous: str) -> tuple[int, str] | None:
    """(level, text) if the line is a section or subsection title: it follows a blank line and its
    indentation is one only titles have."""
    indent = len(line) - len(line.lstrip(" "))
    text = line.strip()
    if previous.strip() or not text or len(text) > MAX_HEADING_CHARS:
        return None
    if indent == 0:
        return 2, text
    return (3, text) if indent == _SUBSECTION_INDENT else None


def man_markdown(tool: str, text: str) -> str:
    """Markdown of a rendered man page.

    Args:
        tool: Name of the page (the file name), already matching ``MAN_NAME``.
        text: Output of ``man`` as plain text.

    Returns:
        ``# <tool>`` with a ``## <SECTION>`` per section and ``###`` per subsection. The text goes
        without man's indentation and can't add headings or code blocks of its own.

    Raises:
        ManPageError: There are no sections in the text.
    """
    lines = _clean(text).strip("\n").split("\n")
    if lines and _PAGE_EDGE.match(lines[0]):
        lines = lines[1:]
    if lines and _PAGE_EDGE.match(lines[-1]):
        lines = lines[:-1]

    result = [f"# {tool}", ""]
    sections = 0
    previous = ""
    for line in lines:
        heading = _heading(line, previous)
        previous = line
        if heading:
            level, title = heading
            sections += level == 2
            result += [f"{'#' * level} {title}", ""]
            continue
        body = line.rstrip()
        indent = len(body) - len(body.lstrip(" "))
        result.append(escape_markdown(body[min(indent, _INDENT) :]))
    if not sections:
        raise ManPageError("sin secciones")
    return "\n".join(result).rstrip() + "\n"
