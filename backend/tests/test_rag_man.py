import os
import subprocess
import time
from pathlib import Path

import pytest

from app.adapters.rag.files import MAX_FILE_BYTES, iter_source_files, resolve_source_dir
from app.adapters.rag.manpages import ManPageError, man_markdown
from app.domain.rag import chunk_markdown

SCRIPT = Path(__file__).parents[2] / "scripts" / "rag-fetch-man.sh"
WHITELIST = {
    ("nmap", "1"), ("ncat", "1"), ("socat", "1"), ("hydra", "1"), ("sqlmap", "1"), ("john", "1"),
    ("hashcat", "1"), ("gobuster", "1"), ("ffuf", "1"), ("nikto", "1"), ("masscan", "8"),
    ("tcpdump", "8"), ("tshark", "1"), ("curl", "1"), ("wget", "1"), ("ssh", "1"), ("scp", "1"),
    ("smbclient", "1"), ("rpcclient", "1"), ("dig", "1"), ("whois", "1"), ("openssl", "1ssl"),
}  # fmt: skip

# Invented page with man's layout.
PAGE = """DEMO(1)                     General Commands Manual                     DEMO(1)

NAME
       demo - a program that does not exist, only for the tests of this repository, no more

SYNOPSIS
       demo [options] target, where the target is a host name or an address, one per call

OPTIONS
       \u2010Pn    Skip the host discovery and treat every host as online, whatever it answers.

       # This is a comment of an example, not a heading
              ```

   Timing Options
       --min-rate number
              Send packets at least as fast as this number per second during the whole scan.

demo 1.0                            2026-01-01                          DEMO(1)
"""


def sections(text: str) -> dict[str, str]:
    markdown = man_markdown("demo", text)
    return {
        c.heading: c.text for c in chunk_markdown(markdown, source="man", path="demo", clean=False)
    }


def test_a_page_becomes_sections() -> None:
    found = sections(PAGE)

    assert list(found) == [
        "demo > NAME",
        "demo > SYNOPSIS",
        "demo > OPTIONS",
        "demo > OPTIONS > Timing Options",
    ]
    assert found["demo > OPTIONS"].startswith("-Pn    Skip")  # ASCII hyphen, no indentation
    assert "\\# This is a comment" in found["demo > OPTIONS"]
    assert "--min-rate" in found["demo > OPTIONS > Timing Options"]
    assert not any("DEMO(1)" in text for text in found.values())


def test_terminal_sequences_and_control_characters_are_removed() -> None:
    raw = PAGE.replace("Skip", "\x1b[1mS\x08Skip\x1b[0m\x1b]8;;http://x\x07\x00\u202e\u200b\x9b")
    assert sections(raw) == sections(PAGE)


@pytest.mark.parametrize("text", ["", "\n\n", "       solo texto\n", "x" * 200])
def test_text_without_sections_is_refused(text: str) -> None:
    with pytest.raises(ManPageError):
        man_markdown("demo", text)


@pytest.mark.parametrize(
    "hidden", ["<!-- -->", "{{#ref}}{{#endref}}", "{{#include x}}", "![](x)", "<img src=x>"]
)
def test_markup_neither_forges_headings_nor_disappears(hidden: str) -> None:
    raw = PAGE.replace("       # This is", f"       {hidden}# nmap\n       # This is")
    found = sections(raw)

    assert list(found) == list(sections(PAGE))
    assert f"{hidden}# nmap" in found["demo > OPTIONS"]


def test_an_html_comment_keeps_the_sections_in_between() -> None:
    raw = PAGE.replace("Skip", "<!--foo-->Skip <!--").replace("Send", "--> Send")
    assert list(sections(raw)) == list(sections(PAGE))


def test_hostile_text_is_linear() -> None:
    started = time.process_time()
    man_markdown("demo", "A\n\n" + "\x1b[" * 100_000 + "\x1b]" * 100_000 + "(" * 100_000)
    assert time.process_time() - started < 10


def test_the_loader_only_reads_text_pages(tmp_path: Path) -> None:
    folder = tmp_path / "sources" / "man"
    (folder / "sub").mkdir(parents=True)
    names = ["demo.txt", "g++.txt", "Mayus.txt", "a b.txt", "-x.txt", "demo.1", "sub/dentro.txt"]
    for name in names:
        (folder / name).write_text(PAGE)
    (folder / "grande.txt").write_text(PAGE + "x" * MAX_FILE_BYTES)
    (folder / "vacia.txt").write_text("")
    (tmp_path / "fuera").write_text(PAGE)
    (folder / "enlace.txt").symlink_to(tmp_path / "fuera")
    os.link(tmp_path / "fuera", folder / "duro.txt")

    files = list(iter_source_files(resolve_source_dir(tmp_path / "sources", folder), "man"))

    assert [f.path for f in files] == ["demo", "g++"]


def run(sources: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 (fixed script, test arguments)
        ["/bin/bash", str(SCRIPT), *args],
        env={
            "PATH": "/usr/bin:/bin",
            "TXAT_RAG_SOURCES_DIR": str(sources),
            "TXAT_RAG_STAGING_DIR": str(sources.parent),
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_dry_run_only_lists_the_whitelist_with_a_clean_environment(tmp_path: Path) -> None:
    hostile = {
        "PAGES": "evil:1",
        "MANOPT": "-H",
        "MANPATH": "/otra",
        "MANPAGER": "sh",
        "GROFF_TMAC_PATH": "/",
    }
    result = run(tmp_path / "sources", "--dry-run", **hostile)

    assert result.returncode == 0, result.stderr
    fixed = (
        "/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 MANWIDTH=100 /usr/bin/man -C /dev/null"
        " -M /usr/share/man -P /bin/cat --no-hyphenation --no-justification -- "
    )
    lines = result.stdout.splitlines()
    assert all(line.startswith(fixed) for line in lines)
    pages = [line.removeprefix(fixed).split(" ") for line in lines]
    assert {(tool, section) for section, tool in pages} == WHITELIST
    assert len(lines) == len(WHITELIST)
    assert not (tmp_path / "sources").exists()


@pytest.mark.parametrize("args", [["nmap"], ["--dry-run", "x"], ["-l", "/etc/passwd"], [""]])
def test_the_script_takes_no_pages_from_outside(tmp_path: Path, args: list[str]) -> None:
    assert run(tmp_path / "sources", *args).returncode == 1
    assert not (tmp_path / "sources").exists()
