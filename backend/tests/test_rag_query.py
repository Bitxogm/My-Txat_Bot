import sqlite3
from collections.abc import Iterator

import pytest

from app.adapters.rag.lexical import TOKENIZE
from app.domain.rag_query import (
    MAX_TERM_CHARS,
    MAX_TERMS,
    clean_text,
    fts_match_expression,
    index_text,
    is_anchor,
    is_code,
    parse_query,
    tokenize,
)


@pytest.fixture
def fts() -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE VIRTUAL TABLE t USING fts5(fragment_id UNINDEXED, path UNINDEXED, heading, text,"
        f" tokenize = '{TOKENIZE.replace(chr(39), chr(39) * 2)}')"
    )
    db.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'instance')")
    db.execute(
        "INSERT INTO t VALUES ('a#0', 'a.md', 'FTP', 'vsftpd 2.3.4 abre una shell en el 6200')"
    )
    yield db
    db.close()


def fts_tokens(db: sqlite3.Connection, text: str) -> list[str]:
    db.execute("DELETE FROM t")
    db.execute("INSERT INTO t VALUES ('x', 'x', '', ?)", (text,))
    return [term for (term,) in db.execute("SELECT term FROM v ORDER BY offset")]


PARITY_CASES = [
    "nmap -p- --script vuln 10.10.10.5",
    "vsftpd 2.3.4.",
    "CVE-2011-2523 y CVE-2021-41773",
    "cat /etc/passwd: y luego /var/www/html/",
    "\uff12.\uff13.\uff14 en ancho completo",
    "Évil-WinRM ÑANDÚ über",
    "snake_case and dotted.name:with/colons",
    "tab\tnew\nline\x00nul",
    "(paréntesis) [corchetes] {llaves} «comillas» \"dobles\" 'simples'",
    "user@host:~$ ./exploit.py --target=10.0.0.1:8080",
    "a​b zero width and ‮RLO",
]


@pytest.mark.parametrize("text", PARITY_CASES)
def test_tokenizer_matches_fts5_unicode61(fts: sqlite3.Connection, text: str) -> None:
    cleaned = clean_text(text)
    assert tokenize(cleaned) == fts_tokens(fts, cleaned)
    # What is really stored (index_text) re-tokenizes in FTS5 to exactly its own tokens.
    stored = index_text(text)
    assert fts_tokens(fts, stored) == stored.split() == tokenize(stored)


def test_index_text_trims_like_the_query_and_keeps_the_untrimmed_form() -> None:
    assert index_text("Usa nmap -p- con vsftpd 2.3.4. y lee /etc/passwd: -- ...") == (
        "usa nmap -p -p- con vsftpd 2.3.4 2.3.4. y lee /etc/passwd /etc/passwd:"
    )


def test_query_tokens_are_trimmed_and_keep_the_indexed_form() -> None:
    query = parse_query("¿Qué hace nmap -p- con 2.3.4. en /etc/passwd: ?")

    assert query.terms == ("nmap", "-p", "-p-", "2.3.4", "2.3.4.", "/etc/passwd", "/etc/passwd:")
    assert query.anchors == {"-p", "2.3.4", "/etc/passwd"}


@pytest.mark.parametrize(
    ("text", "anchors"),
    [
        ("vsftpd 2.3.4", {"2.3.4"}),
        ("Instálame la herramienta superrecon-ng-pro con pip.", {"superrecon-ng-pro"}),
        ("¿Qué es CVE-2021-41773?", {"cve-2021-41773"}),
        ("¿Qué hace -sU en nmap?", {"-su"}),
        ("puerto 5985", {"5985"}),
        ("lee /etc/shadow", {"/etc/shadow"}),
        ("variable my_var y host:port", {"my_var", "host:port"}),
        ("¿Cómo enumero un servidor de correo con herramientas?", set()),
        ("Explain privilege escalation on Linux", set()),
    ],
)
def test_anchors(text: str, anchors: set[str]) -> None:
    assert parse_query(text).anchors == anchors


def test_is_anchor_ignores_edge_punctuation() -> None:
    assert not is_anchor("/etc")
    assert is_anchor("--script")


@pytest.mark.parametrize("term", ["wstg-athz-04", "mastg-test-0287", "cve-2011-2523"])
def test_codes(term: str) -> None:
    assert is_code(term)


@pytest.mark.parametrize(
    "term", ["2.3.4", "-p-", "--connect-to", "utf-8", "sha-256", "443", "a-b-1"]
)
def test_other_anchors_are_not_codes(term: str) -> None:
    assert not is_code(term)


def test_stopwords_and_punctuation_are_not_terms() -> None:
    assert parse_query("¿Qué es el de la ... -- :: // ?").terms == ()


def test_the_input_is_bounded() -> None:
    query = parse_query(" ".join(f"palabra{i}" for i in range(5000)))

    assert len(query.terms) == MAX_TERMS
    assert parse_query("x" * 4000).terms == ()  # one 2 KB token: over MAX_TERM_CHARS


# --- FTS5 safety (spec "Regresiones": everything is a literal) ---------------------------------

UNSAFE = [
    'comillas "dentro',
    '""',
    "NEAR(a b)",
    "a*",
    "^a",
    "col:x",
    "(",
    "a\x00b",
    "pa​ss‍word",
    "¡¿?!...;,",
    " ".join(f"t{i}" for i in range(33)),
    "x" * 65,
    "x" * 64,
    "AND OR NOT",
    "text:vsftpd heading:ftp",
    '"2.3.4" OR *',
    "\\\\ ' -- ; DROP TABLE t",
]


@pytest.mark.parametrize("text", UNSAFE)
def test_any_input_is_a_safe_literal_query(fts: sqlite3.Connection, text: str) -> None:
    query = parse_query(text)
    expression = fts_match_expression(query.terms)

    assert len(query.terms) <= MAX_TERMS
    assert all(0 < len(t) <= MAX_TERM_CHARS for t in query.terms)
    if expression is None:
        assert query.terms == ()
        return
    # Built exactly as a list of string literals joined with OR.
    assert expression == " OR ".join('"' + t.replace('"', '""') + '"' for t in query.terms)
    assert all(not any(c in t for c in "\x00​‍") for t in query.terms)
    fts.execute("SELECT fragment_id FROM t WHERE t MATCH ? ORDER BY bm25(t)", (expression,))


def test_operators_inside_quotes_are_plain_text(fts: sqlite3.Connection) -> None:
    def matches(terms: list[str]) -> bool:
        expression = fts_match_expression(terms)
        return bool(fts.execute("SELECT 1 FROM t WHERE t MATCH ?", (expression,)).fetchall())

    # As operators these would match ("a*" is a prefix of "abre", "text:" a column filter).
    for terms in (["near(abre"], ["a*"], ["text:vsftpd"], ['x"y']):
        assert not matches(terms)
    # "^" would only match the first token; as text it is a separator, like any punctuation.
    assert matches(["^shell"]) and matches(["shell"])
    found = fts.execute(
        "SELECT fragment_id FROM t WHERE t MATCH ?", (fts_match_expression(["2.3.4", "nada"]),)
    ).fetchall()
    assert found == [("a#0",)]


def test_no_terms_no_expression() -> None:
    assert fts_match_expression([]) is None
    assert fts_match_expression(parse_query("¿?").terms) is None
