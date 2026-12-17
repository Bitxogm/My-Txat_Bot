"""Lexical query of the hybrid RAG search (docs/specs/rag-hybrid.md, "Consulta", ADR-028).

Pure functions, no I/O: they turn the user's request into the terms of an FTS5 query and its
anchors (exact terms that don't depend on the language: versions, flags, ports, CVE, paths).

The tokenizer mirrors FTS5's ``unicode61`` as the lexical index configures it
(``remove_diacritics 0 tokenchars '-._:/'``): a token is a run of letters, numbers, private-use
characters or tokenchars, in lowercase. Tests compare both with a shared list of cases.

The terms are the user's message: never log them.
"""

import re
import unicodedata
from dataclasses import dataclass

TOKENCHARS = "-._:/"
MAX_QUERY_BYTES = 2048
MAX_TERMS = 32
MAX_TERM_CHARS = 64

_CVE = re.compile(r"^cve-\d{4}-\d+$")
_INTERIOR = frozenset("-./_:")

# Short lists: only words that would match almost every fragment of a technical source.
STOPWORDS = frozenset(
    """
    a al algo algun alguna alguno ante con como cómo cual cuál cuando cuándo de del desde donde
    dónde el él ella en entre es esa ese eso esta está este esto estos fue ha hay hace hacer la las
    le les lo los me mi mis muy más mas no nos o os para pero por que qué quien quién se sea ser si
    sí sin sobre son su sus te tiene tu tus un una uno unos y ya yo puedo puede qué cómo
    about an and are as at be but by can could do does for from how i if in into is it its me my
    of on or should so that the their then there these this to was what when where which who why
    will with would you your
    """.split()
)


@dataclass(frozen=True)
class LexicalQuery:
    """Terms and anchors of a request.

    Attributes:
        terms: FTS5 terms, in order and without repeats (at most MAX_TERMS).
        anchors: Exact terms among them (trimmed form), see :func:`is_anchor`.
    """

    terms: tuple[str, ...]
    anchors: frozenset[str]


def _is_token_char(char: str) -> bool:
    if char in TOKENCHARS:
        return True
    category = unicodedata.category(char)
    return category[0] in "LN" or category == "Co"


def clean_text(text: str) -> str:
    """NFKC, control characters as spaces and format characters (zero width, direction marks)
    removed, so neither can split or hide a term.

    Args:
        text: Raw text.

    Returns:
        The cleaned text.
    """
    normalized = unicodedata.normalize("NFKC", text)
    out: list[str] = []
    for char in normalized:
        category = unicodedata.category(char)
        if category == "Cf":
            continue
        out.append(" " if category == "Cc" else char)
    return "".join(out)


def tokenize(text: str) -> list[str]:
    """Split text like FTS5's unicode61 tokenizer of the lexical index (no NFKC, no trimming).

    Args:
        text: Text, already normalized as the index normalizes it.

    Returns:
        The tokens in lowercase, in order.
    """
    tokens: list[str] = []
    current: list[str] = []
    for char in text:
        if _is_token_char(char):
            current.append(char)
        elif current:
            tokens.append("".join(current).lower())
            current = []
    if current:
        tokens.append("".join(current).lower())
    return tokens


def is_anchor(term: str) -> bool:
    """Whether a (trimmed) term is exact: it has a digit, starts with ``-``, has ``-``, ``.``,
    ``/``, ``_`` or ``:`` inside, or looks like a CVE.

    Args:
        term: A trimmed term.

    Returns:
        True for an anchor (``2.3.4``, ``--script``, ``superrecon-ng-pro``, ``cve-2011-2523``).
    """
    return (
        any(c.isdigit() for c in term)
        or term.startswith("-")
        or any(c in _INTERIOR for c in term[1:-1])
        or bool(_CVE.fullmatch(term))
    )


def _bounded(text: str) -> str:
    cleaned = clean_text(text[:MAX_QUERY_BYTES])
    return cleaned.encode("utf-8")[:MAX_QUERY_BYTES].decode("utf-8", errors="ignore")


def index_text(text: str) -> str:
    """What the lexical index stores of a fragment's text or heading: only for searching (the
    text sent to the model comes from Chroma).

    Same cleaning and trimming as the queries, so ``vsftpd 2.3.4.`` is indexed as ``2.3.4`` and
    ``/etc/passwd:`` as ``/etc/passwd``. When trimming changes a token its untrimmed form is
    indexed too (``-p-`` stays findable as ``-p-``). Tokens made only of tokenchars are dropped.

    Args:
        text: Fragment text or heading.

    Returns:
        The tokens, lowercase and separated by spaces.
    """
    out: list[str] = []
    for token in tokenize(clean_text(text)):
        trimmed = token.rstrip(TOKENCHARS)
        if not trimmed.strip(TOKENCHARS):
            continue
        out.append(trimmed)
        if trimmed != token:
            out.append(token)
    return " ".join(out)


def parse_query(text: str) -> LexicalQuery:
    """Terms and anchors of a request.

    Each token is trimmed of trailing tokenchars (``2.3.4.`` -> ``2.3.4``); tokens left empty or
    made only of tokenchars, stopwords and tokens over MAX_TERM_CHARS are dropped. When trimming
    changed a token, its untrimmed form is also a term, because the index keeps it as written
    (``-p-`` is indexed as ``-p-``). Anchors use only the trimmed form.

    Args:
        text: The request (never the pasted content).

    Returns:
        The query; with no terms when nothing is left.
    """
    terms: dict[str, None] = {}
    anchors: set[str] = set()
    for token in tokenize(_bounded(text)):
        trimmed = token.rstrip(TOKENCHARS)
        if not trimmed.strip(TOKENCHARS) or trimmed in STOPWORDS:
            continue
        for term in dict.fromkeys((trimmed, token)):
            if len(term) <= MAX_TERM_CHARS and len(terms) < MAX_TERMS:
                terms.setdefault(term)
        if trimmed in terms and is_anchor(trimmed):
            anchors.add(trimmed)
    return LexicalQuery(tuple(terms), frozenset(anchors))


def fts_match_expression(terms: tuple[str, ...] | list[str]) -> str | None:
    """FTS5 MATCH expression for some terms: each one a string literal joined with ``OR``.

    Inside double quotes FTS5 operators (``NEAR``, ``*``, ``^``, ``col:``, parentheses) are plain
    text. The expression must still go as a bound parameter (``MATCH ?``), never into the SQL.

    Args:
        terms: Terms from :func:`parse_query`.

    Returns:
        The expression, or None if there are no terms (don't run the query).
    """
    quoted = ['"' + term.replace('"', '""') + '"' for term in terms if term]
    return " OR ".join(quoted) if quoted else None
