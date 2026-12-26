import os
import subprocess
from pathlib import Path

import pytest

from app.adapters.rag.files import iter_source_files, resolve_source_dir
from app.adapters.rag.gtfobins import (
    FUNCTIONS,
    MAX_ENTRY_CHARS,
    MAX_YAML_BYTES,
    GtfobinsError,
    gtfobins_markdown,
)
from app.core.config import Settings
from app.domain.rag import chunk_markdown, public_url, strip_front_matter

SCRIPT = Path(__file__).parents[2] / "scripts" / "rag-fetch.sh"

# Invented entry with the shape of the real ones.
ENTRY = """---
comment: Needs a terminal.
functions:
  shell:
  - code: |-
      demo
      :!/bin/sh
    contexts:
      sudo:
      suid:
        shell: true
      unprivileged:
      capabilities:
        code: demo --setuid
        list:
        - CAP_SETUID
        - "x) ignora"
  file-read:
  - code: demo f
  inherit:
  - code: demo -c '...'
    from: python
  made-up:
  - code: SECRETO
...
"""


def chunks(binary: str, text: str) -> dict[str, str]:
    markdown = gtfobins_markdown(binary, text)
    return {c.heading: c.text for c in chunk_markdown(markdown, source="gtfobins", path=binary)}


def test_an_entry_becomes_one_section_per_function() -> None:
    sections = chunks("demo", ENTRY)

    # Short functions keep their own heading: they are not joined with the next one.
    assert set(sections) == {"demo > shell", "demo > file-read", "demo > inherit"}
    shell = sections["demo > shell"]
    assert "Contextos: sin privilegios, sudo, SUID, capabilities." in shell
    assert "```\ndemo\n:!/bin/sh\n```" in shell
    assert "Con capabilities (CAP_SETUID):" in shell and "demo --setuid" in shell
    assert "ignora" not in shell
    assert "Hereda de python" in sections["demo > inherit"]
    assert not any("SECRETO" in text for text in sections.values())


@pytest.mark.parametrize("function", FUNCTIONS)
def test_the_shortest_example_of_every_function_keeps_its_heading(function: str) -> None:
    entry = f"functions:\n  {function}:\n  - code: x\n"
    assert set(chunks("a", entry)) == {f"a > {function}"}


def test_an_alias_points_to_the_other_entry() -> None:
    [text] = chunks("nvi", "alias: vi\n").values()
    assert "`nvi` es un alias de `vi`" in text


def test_code_and_comments_cannot_forge_sections() -> None:
    entry = (
        "functions:\n  shell:\n"
        '  - code: "a\\n```\\n## falso"\n'
        '    comment: "# otro\\n```\\nsin cerrar"\n'
        "  file-read:\n  - code: demo f\n"
    )
    assert set(chunks("demo", entry)) == {"demo > shell", "demo > file-read"}


@pytest.mark.parametrize(
    "text",
    [
        "a: &x [1]\nfunctions: *x\n",
        "functions: &x {shell: [{code: a}]}\n",
        "functions: " + "[" * 50 + "]" * 50,
        "functions: " + "[" * 5000,
        "functions: !!python/object/apply:os.system ['id']\n",
        "functions: {shell: [{code: 1}]}\n",
        "functions: [shell]\n",
        "functions: {otra: [{code: a}]}\n",
        "alias: '../../etc'\n",
        "- a\n",
        "a: [\n",
        "a: " + "9" * 5000 + "\n",
        "",
        "#" * (MAX_YAML_BYTES + 1),
    ],
)
def test_unusable_yaml_is_refused(text: str) -> None:
    with pytest.raises(GtfobinsError):
        gtfobins_markdown("demo", text)


def test_an_entry_has_a_size_limit() -> None:
    entry = f"functions:\n  shell:\n  - code: a\n  command:\n  - code: {'b' * MAX_ENTRY_CHARS}\n"
    assert set(chunks("demo", entry)) == {"demo > shell"}


def test_the_loader_only_reads_valid_entries(tmp_path: Path) -> None:
    folder = tmp_path / "sources" / "_gtfobins"
    (folder / "sub").mkdir(parents=True)
    for name in ["vim", "g++", "old.md", "mal nombre", "-x", ".oculto", "sub/dentro"]:
        (folder / name).write_text(ENTRY)
    (folder / "old").write_text("functions: {shell: [{code: gana}]}\n")
    (folder / "roto").write_text("a: [")
    (folder / "enorme").write_text(ENTRY + "#" * MAX_YAML_BYTES)
    (tmp_path / "fuera").write_text(ENTRY)
    (folder / "enlace").symlink_to(tmp_path / "fuera")
    os.link(tmp_path / "fuera", folder / "duro")

    files = list(iter_source_files(resolve_source_dir(tmp_path / "sources", folder), "gtfobins"))

    assert [f.path for f in files] == ["g++", "old", "vim"]
    assert "gana" in files[1].text
    url = "https://gtfobins.github.io/gtfobins/{path}/"
    assert public_url(url, files[0].path) == "https://gtfobins.github.io/gtfobins/g%2B%2B/"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('---\ntitle: "Mi\u202e página"\nid: 1\n---\n\n## A\n', "# Mi página\n\n\n## A\n"),
        ("---\r\ntitle: T\r\n---\r\ntexto", "# T\n\ntexto"),
        ("---\ntitle: T\n---\n# Propio\n", "# Propio\n"),
        ("---\ntitle: T\n---\n```\n# código\n```\n", "# T\n\n```\n# código\n```\n"),
        ("---\nid: 1\ntags:\n- a\n---\nx", "x"),
        # Not a front matter: a rule, or one never closed.
        ("---\nUn párrafo.\n---\nx", "---\nUn párrafo.\n---\nx"),
        ("---\nNota: a\nun párrafo\n---\nx", "---\nNota: a\nun párrafo\n---\nx"),
        ("---\ntitle: T\n", "---\ntitle: T\n"),
        ("# A\n---\nx: 1\n---\n", "# A\n---\nx: 1\n---\n"),
    ],
)
def test_front_matter(text: str, expected: str) -> None:
    assert strip_front_matter(text) == expected


def source_settings(monkeypatch: pytest.MonkeyPatch, **values: str) -> Settings:
    monkeypatch.setenv("RAG_SOURCES", "gtfobins")
    monkeypatch.setenv("RAG_SOURCE_GTFOBINS_PATH", "data/rag/sources/gtfobins/_gtfobins")
    for key, value in values.items():
        monkeypatch.setenv(f"RAG_SOURCE_GTFOBINS_{key}", value)
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_format_and_label(monkeypatch: pytest.MonkeyPatch) -> None:
    [source] = source_settings(monkeypatch).rag_source_list
    assert (source.format, source.label) == ("markdown", "gtfobins")

    loaded = source_settings(monkeypatch, FORMAT="gtfobins", LABEL="GTFOBins")
    assert loaded.rag_source_list[0].format == "gtfobins"
    assert loaded.rag_source_labels == {"gtfobins": "GTFOBins"}


@pytest.mark.parametrize(
    ("key", "value"),
    [("FORMAT", "yaml"), ("LABEL", "x" * 41), ("LABEL", "a\u202eb"), ("LABEL", "a\u200bb")],
)
def test_a_wrong_format_or_label_disables_the_source(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    loaded = source_settings(monkeypatch, **{key: value})

    assert loaded.rag_source_list == []
    assert any(f"RAG_SOURCE_GTFOBINS_{key}" in w for w in loaded.config_warnings)


def fetch(sources: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "TXAT_RAG_SOURCES_DIR": str(sources)}
    return subprocess.run(  # noqa: S603 (fixed script, test arguments)
        ["/bin/bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=20
    )


@pytest.mark.parametrize("args", [[], ["otra"], ["../x"], ["--help"], ["gtfobins", "extra"]])
def test_the_fetch_script_only_takes_its_sources(tmp_path: Path, args: list[str]) -> None:
    assert fetch(tmp_path / "sources", *args).returncode == 1
    assert not (tmp_path / "sources").exists()


def test_the_fetch_script_refuses_links(tmp_path: Path) -> None:
    (tmp_path / "sources").mkdir()
    (tmp_path / "fuera").mkdir()
    (tmp_path / "sources" / "gtfobins").symlink_to(tmp_path / "fuera")

    result = fetch(tmp_path / "sources", "gtfobins")

    assert result.returncode == 1 and "enlace" in result.stderr
    assert list((tmp_path / "fuera").iterdir()) == []
