"""scripts/rag-fetch.sh and the URLs of the sources it brings (nothing here uses the network)."""

import re
import subprocess
from pathlib import Path

import pytest

from app.domain.rag import public_url

SCRIPT = Path(__file__).parents[2] / "scripts" / "rag-fetch.sh"


def fetch(
    sources: Path, *args: str, path: str = "/usr/bin:/bin"
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": path,
        "TXAT_RAG_SOURCES_DIR": str(sources),
        "TXAT_RAG_STAGING_DIR": str(sources.parent.parent),
    }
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


@pytest.mark.parametrize("source", ["hacktricks", "gtfobins", "wstg", "mastg"])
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


def fake_git(folder: Path, files: list[str]) -> str:
    """A PATH whose ``git`` leaves those files on checkout and says it is at the pinned commit."""
    folder.mkdir()
    commit = re.findall(r'COMMIT="([0-9a-f]{40})"', SCRIPT.read_text().split("\n  mastg)", 1)[1])[0]
    lines = ["#!/bin/bash", 'case "$*" in']
    lines.append(f"*rev-parse*) echo {commit} ;;")
    lines.append("*checkout*)")
    for file in files:
        lines.append(f'mkdir -p "$2/$(dirname {file})"; echo {file} > "$2/{file}"')
    lines += [";;", "esac"]
    (folder / "git").write_text("\n".join(lines) + "\n")
    (folder / "git").chmod(0o755)
    return f"{folder}:/usr/bin:/bin"


def test_mastg_tests_are_laid_out_like_the_site(tmp_path: Path) -> None:
    path = fake_git(
        tmp_path / "bin", ["tests/ios/A/T-1.md", "tests-beta/ios/A/T-2.md", "tests-beta/b/T-3.md"]
    )

    result = fetch(tmp_path / "sources", "mastg", path=path)

    assert result.returncode == 0, result.stderr
    dest = tmp_path / "sources" / "mastg"
    assert sorted(f.relative_to(dest).as_posix() for f in dest.rglob("*.md")) == [
        "tests/b/T-3.md",
        "tests/ios/A/T-1.md",
        "tests/ios/A/T-2.md",
    ]
    assert not (dest / "tests-beta").exists()
    assert [f.name for f in (tmp_path / "sources").iterdir()] == ["mastg"]


def test_a_mastg_clash_keeps_the_previous_copy(tmp_path: Path) -> None:
    path = fake_git(tmp_path / "bin", ["tests/a/T-1.md", "tests-beta/a/T-1.md"])
    (tmp_path / "sources" / "mastg").mkdir(parents=True)
    (tmp_path / "sources" / "mastg" / "anterior.md").write_text("x")

    result = fetch(tmp_path / "sources", "mastg", path=path)

    assert result.returncode == 1 and "T-1.md" in result.stderr
    assert (tmp_path / "sources" / "mastg" / "anterior.md").exists()
    assert [f.name for f in (tmp_path / "sources").iterdir()] == ["mastg"]


LIB = SCRIPT.parent / "lib" / "rag-sources.sh"


def staged(tmp_path: Path, body: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run `body` between rag_begin and the end of a script, in a repo at tmp_path/repo."""
    (tmp_path / "repo").mkdir(exist_ok=True)
    script = f'set -Eeuo pipefail; REPO="$1"; source "$2"; rag_begin demo; {body}'
    return subprocess.run(  # noqa: S603 (fixed commands)
        ["/bin/bash", "-c", script, "bash", str(tmp_path / "repo"), str(LIB)],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_a_source_is_built_out_of_data_and_moved_in(tmp_path: Path) -> None:
    result = staged(tmp_path, 'echo "$NEW"; echo x > "$NEW/a"; ls -A; rag_commit')

    assert result.returncode == 0, result.stderr
    repo = tmp_path / "repo"
    # `ls -A` of the sources folder prints nothing: there is no temporary folder inside data/.
    [new] = result.stdout.splitlines()
    assert Path(new).is_relative_to(repo) and not Path(new).is_relative_to(repo / "data")
    assert (repo / "data/rag/sources/demo/a").read_text() == "x\n"
    assert [f.name for f in repo.iterdir()] == ["data"]


@pytest.mark.parametrize("link", ["rag", "rag/sources", "rag/sources/demo"])
def test_no_part_of_the_path_may_be_a_link(tmp_path: Path, link: str) -> None:
    (tmp_path / "fuera").mkdir()
    planted = tmp_path / "repo/data" / link
    planted.parent.mkdir(parents=True)
    planted.symlink_to(tmp_path / "fuera")

    result = staged(tmp_path, "rag_commit")

    assert result.returncode == 1 and "enlace" in result.stderr
    assert list((tmp_path / "fuera").iterdir()) == []


def test_data_itself_may_be_a_link(tmp_path: Path) -> None:
    (tmp_path / "otro").mkdir()
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo/data").symlink_to(tmp_path / "otro")

    assert staged(tmp_path, "rag_commit").returncode == 0
    assert (tmp_path / "otro/rag/sources/demo").is_dir()


@pytest.mark.parametrize(
    "body", ["false", 'mv() { [[ $3 != */new ]] && /bin/mv "$@"; }; rag_commit']
)
def test_a_failure_brings_the_previous_copy_back(tmp_path: Path, body: str) -> None:
    previous = tmp_path / "repo/data/rag/sources/demo"
    previous.mkdir(parents=True)
    (previous / "a").write_text("anterior")

    assert staged(tmp_path, body).returncode != 0
    assert (previous / "a").read_text() == "anterior"
    assert [f.name for f in (tmp_path / "repo").iterdir()] == ["data"]


def test_a_copy_that_cannot_go_back_is_kept(tmp_path: Path) -> None:
    previous = tmp_path / "repo/data/rag/sources/demo"
    previous.mkdir(parents=True)
    (previous / "a").write_text("anterior")

    result = staged(tmp_path, 'mv -T ./demo "$STAGE/old/demo"; ln -s / ./demo; rag_commit_x')

    assert result.returncode != 0 and "copia anterior" in result.stderr
    [kept] = (tmp_path / "repo").glob(".rag-staging.*/old/demo/a")
    assert kept.read_text() == "anterior"


def test_the_staging_folder_cannot_be_inside_data(tmp_path: Path) -> None:
    (tmp_path / "repo/data/x").mkdir(parents=True)

    result = staged(tmp_path, "true", TXAT_RAG_STAGING_DIR=str(tmp_path / "repo/data/x"))

    assert result.returncode == 1 and "fuera de" in result.stderr


def test_cdpath_does_not_change_the_repo(tmp_path: Path) -> None:
    result = subprocess.run(
        ["/bin/bash", "scripts/rag-fetch.sh"],
        cwd=SCRIPT.parents[1],
        env={"PATH": "/usr/bin:/bin", "CDPATH": str(tmp_path) + ":."},
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert "uso:" in result.stderr


def test_the_real_folder_is_checked_with_the_kernel() -> None:
    # bash's own pwd re-resolves a cached string, and a link swapped back in time passed the check.
    assert '"$(/bin/pwd -P)" == "$SOURCES"' in LIB.read_text()


def test_the_default_folder_given_by_hand_keeps_the_checks(tmp_path: Path) -> None:
    (tmp_path / "fuera").mkdir()
    (tmp_path / "repo/data").mkdir(parents=True)
    (tmp_path / "repo/data/rag").symlink_to(tmp_path / "fuera")
    sources = str(tmp_path / "repo/data/rag/sources")

    result = staged(tmp_path, "rag_commit", TXAT_RAG_SOURCES_DIR=sources)

    assert result.returncode == 1 and "enlace" in result.stderr
    assert list((tmp_path / "fuera").iterdir()) == []


def test_the_staging_folder_is_never_in_data_whatever_the_sources(tmp_path: Path) -> None:
    (tmp_path / "repo/data/st").mkdir(parents=True)
    env = {
        "TXAT_RAG_SOURCES_DIR": str(tmp_path / "repo/data/rag/sources"),
        "TXAT_RAG_STAGING_DIR": str(tmp_path / "repo/data/st"),
    }
    assert "fuera de" in staged(tmp_path, "true", **env).stderr


@pytest.mark.parametrize("path", [".:/usr/bin:/bin", ":/usr/bin:/bin", "/usr/bin::/bin", "/bin:"])
def test_a_relative_path_entry_is_refused(tmp_path: Path, path: str) -> None:
    result = staged(tmp_path, "true", PATH=path)
    assert result.returncode == 1 and "PATH" in result.stderr


def test_read_only_folders_and_leftovers(tmp_path: Path) -> None:
    previous = tmp_path / "repo/data/rag/sources/demo/sub"
    previous.mkdir(parents=True)
    (previous / "a").write_text("x")
    previous.chmod(0o500)
    (tmp_path / "repo/.rag-staging.viejo").mkdir()

    result = staged(tmp_path, "rag_commit")

    assert result.returncode == 0, result.stderr
    assert "ejecución interrumpida" in result.stderr
    assert sorted(f.name for f in (tmp_path / "repo").iterdir()) == [".rag-staging.viejo", "data"]
