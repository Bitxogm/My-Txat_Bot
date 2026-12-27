import pytest

from app.domain.rag import (
    MAX_CHUNK_CHARS,
    chunk_markdown,
    clean_markdown,
    public_url,
    title_with_page_id,
)

FILLER = "Texto de relleno suficiente para que la sección supere el mínimo de caracteres. " * 2


def chunk(text: str, url: str | None = None):
    return chunk_markdown(text, source="hacktricks", path="ftp/README.md", url=url)


def test_splits_by_headings_with_heading_path() -> None:
    text = f"# FTP\n{FILLER}\n## vsftpd\n{FILLER}\n### 2.3.4\n{FILLER}\n## Otro\n{FILLER}"

    headings = [c.heading for c in chunk(text)]

    assert headings == ["FTP", "FTP > vsftpd", "FTP > vsftpd > 2.3.4", "FTP > Otro"]


def test_headings_inside_code_blocks_are_content() -> None:
    text = f"# Redis\n{FILLER}\n```bash\n# not a heading\nredis-cli\n```\n"

    chunks = chunk(text)

    assert len(chunks) == 1
    assert "# not a heading" in chunks[0].text


def test_info_string_inside_a_block_does_not_close_it() -> None:
    text = f"# A\n{FILLER}\n```\n```bash\n# still code\n```\n"

    assert [c.heading for c in chunk(text)] == ["A"]


def test_short_sections_join_the_next_one() -> None:
    text = f"# Título\nCorto.\n## Detalle\n{FILLER}"

    chunks = chunk(text)

    assert len(chunks) == 1
    assert chunks[0].heading == "Título > Detalle"
    assert chunks[0].text.startswith("Corto.")


def test_short_last_section_joins_the_previous_one() -> None:
    chunks = chunk(f"# A\n{FILLER}\n# B\nfinal")

    assert len(chunks) == 1
    assert chunks[0].text.endswith("final")


def test_long_sections_split_by_paragraphs_without_cutting_code() -> None:
    code = "```bash\n" + "\n\n".join(f"echo {i}" for i in range(40)) + "\n```"
    paragraphs = "\n\n".join(f"Párrafo {i}. " + "x" * 200 for i in range(15))
    text = f"# Largo\n{paragraphs}\n\n{code}\n\n{paragraphs}"

    chunks = chunk(text)

    assert len(chunks) > 1
    assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)
    assert sum(code in c.text for c in chunks) == 1
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_a_code_block_longer_than_the_limit_keeps_its_fence_in_each_piece() -> None:
    code = "```python\n" + "\n".join(f"print({i})  # {'y' * 60}" for i in range(80)) + "\n```"

    chunks = chunk(f"# Código\n{code}")

    assert len(chunks) > 1
    for c in chunks:
        assert len(c.text) <= MAX_CHUNK_CHARS
        assert c.text.startswith("```python\n")
        assert c.text.endswith("\n```")


def test_clean_removes_mdbook_comments_and_images() -> None:
    raw = (
        "{{#include ../banners/hacktricks-training.md}}\nTexto\n"
        "{{#ref}}\n../otra.md\n{{#endref}}\n<!-- nota -->\n![img](a.png)<img src='b.png'>fin"
    )

    cleaned = clean_markdown(raw)

    for gone in ("{{#", "otra.md", "nota", "a.png", "b.png"):
        assert gone not in cleaned
    assert "Texto" in cleaned and "fin" in cleaned


def test_heading_markup_and_anchors_are_removed() -> None:
    chunks = chunk(f"# **Redis** `RCE` {{#rce}}\n{FILLER}")

    assert chunks[0].heading == "Redis RCE"


def test_chunks_carry_source_path_and_url() -> None:
    c = chunk(f"# A\n{FILLER}", url="https://example.test/ftp/index.html")[0]

    assert (c.source, c.path, c.url) == (
        "hacktricks",
        "ftp/README.md",
        "https://example.test/ftp/index.html",
    )


def test_empty_file_gives_no_chunks() -> None:
    assert chunk("") == []
    assert chunk("# Solo título\n") == []


def test_public_url_follows_mdbook_paths() -> None:
    template = "https://book.hacktricks.wiki/en/{path}.html"

    assert public_url(template, "network/pentesting-ftp/README.md") == (
        "https://book.hacktricks.wiki/en/network/pentesting-ftp/index.html"
    )
    assert public_url(template, "linux/nfs no_root.md") == (
        "https://book.hacktricks.wiki/en/linux/nfs%20no_root.html"
    )
    assert public_url("", "a.md") is None


def test_hostile_input_is_chunked_quickly() -> None:
    import time

    hostile = [
        "# a" + " " * 3000 + "x",
        "{{#ref}}" + "x" * 240_000,
        "<!--" + "y" * 240_000,
        "![" + "z" * 200_000,
        "![a](" + "z" * 200_000,
        "<img " + "w" * 200_000,
        "{{#" + "v" * 200_000,
        "# " + "#" * 100_000 + " " * 100_000 + "x",
    ]
    for text in hostile:
        started = time.perf_counter()
        chunk(text)
        assert time.perf_counter() - started < 1.0, text[:12]


def test_trailing_hashes_are_removed_from_headings() -> None:
    assert chunk(f"## Redis ##\n{FILLER}")[0].heading == "Redis"


WSTG_PAGE = (
    "# Insecure Direct Object References\n\n|ID          |\n|------------|\n|WSTG-ATHZ-04|\n\n"
)


def test_the_id_table_of_a_page_goes_to_every_heading() -> None:
    chunks = chunk(f"{WSTG_PAGE}## Summary\n{FILLER}\n## How to Test\n{FILLER}")

    title = "Insecure Direct Object References (WSTG-ATHZ-04)"
    assert [c.heading for c in chunks] == [f"{title} > Summary", f"{title} > How to Test"]
    assert "|" not in chunks[0].text


@pytest.mark.parametrize(
    "page",
    [
        "# Ports\n\n|Port|\n|----|\n|TCP-443-1|\n\n",  # another column
        "# Users\n\n|ID|\n|----|\n|1|\n|2|\n\n",  # data, not the page's id
        "# Users\n\n|ID|Name|\n|----|----|\n|AB-1|root|\n\n",
        "Intro\n\n|ID|\n|----|\n|WSTG-ATHZ-04|\n\n",  # no title
    ],
)
def test_other_tables_stay_as_they_are(page: str) -> None:
    text = f"{page}{FILLER}"

    assert title_with_page_id(text) == text
