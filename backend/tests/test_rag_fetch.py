"""scripts/rag-fetch.sh and the URLs of the sources it brings (nothing here uses the network)."""

import re
import subprocess
from pathlib import Path

import pytest

from app.domain.rag import public_url

SCRIPT = Path(__file__).parents[2] / "scripts" / "rag-fetch.sh"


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


@pytest.mark.parametrize("source", ["hacktricks", "gtfobins", "wstg"])
def test_every_source_is_pinned_to_a_commit(source: str) -> None:
    block = SCRIPT.read_text().split(f"\n  {source})", 1)[1].split(";;", 1)[0]

    assert re.search(r'^    COMMIT="[0-9a-f]{40}"$', block, re.MULTILINE)
    assert re.search(r'^    URL="https://github\.com/[\w./-]+\.git"$', block, re.MULTILINE)
    assert re.search(r"^    PATHS=\('/", block, re.MULTILINE)


@pytest.mark.parametrize(
    ("path", "page"),
    [
        (
            "09-Authorization/04-Insecure_Direct_Object_References.md",
            "09-Authorization/04-Insecure_Direct_Object_References",
        ),
        ("09-Authorization/README.md", "09-Authorization/index"),
    ],
)
def test_wstg_pages(path: str, page: str) -> None:
    template = "https://wstg.owasp.org/latest/{path}"
    assert public_url(template, path) == f"https://wstg.owasp.org/latest/{page}"
