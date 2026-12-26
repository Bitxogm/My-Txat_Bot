"""scripts/rag-sync-writeups.sh: what it accepts and what it copies."""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "rag-sync-writeups.sh"


def sync(tmp_path: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "TXAT_RAG_SOURCES_DIR": str(tmp_path / "data/sources"),
        "TXAT_RAG_STAGING_DIR": str(tmp_path / "staging"),
        **extra,
    }
    return subprocess.run(  # noqa: S603 (fixed script, test arguments)
        ["/bin/bash", str(SCRIPT), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name in ("home/writeups/htb", "staging", "data"):
        (tmp_path / name).mkdir(parents=True)
    source = tmp_path / "home/writeups"
    (source / "htb/lame.md").write_text("# Lame")
    return source


def copied(tmp_path: Path) -> list[str]:
    root = tmp_path / "data/sources/writeups"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir())


def test_only_visible_regular_markdown_is_copied(tmp_path: Path, folder: Path) -> None:
    (tmp_path / "secreto.md").write_text("fuera")
    (folder / "enlace.md").symlink_to(tmp_path / "secreto.md")
    (folder / "carpeta").symlink_to(tmp_path)
    (folder / ".oculto.md").write_text("x")
    (folder / ".git").mkdir()
    (folder / ".git/nota.md").write_text("x")
    (folder / "clave.txt").write_text("x")
    (folder / "vacia").mkdir()
    (folder / "con espacio; $(id).md").write_text("x")
    (folder / "htb/lame.md").chmod(0o777)

    result = sync(tmp_path, str(folder))

    assert result.returncode == 0, result.stderr
    assert copied(tmp_path) == ["con espacio; $(id).md", "htb/lame.md"]
    root = tmp_path / "data/sources/writeups"
    assert not (root / "vacia").exists()
    assert (root / "htb/lame.md").stat().st_mode & 0o777 == 0o600
    assert (root / "htb").stat().st_mode & 0o777 == 0o700
    assert list((tmp_path / "staging").iterdir()) == []


def test_a_deleted_writeup_disappears_and_an_empty_folder_changes_nothing(
    tmp_path: Path, folder: Path
) -> None:
    (folder / "otro.md").write_text("x")
    assert sync(tmp_path, str(folder)).returncode == 0
    (folder / "otro.md").unlink()
    assert sync(tmp_path, str(folder)).returncode == 0
    assert copied(tmp_path) == ["htb/lame.md"]

    (folder / "htb/lame.md").unlink()
    result = sync(tmp_path, str(folder))
    assert result.returncode == 1 and "ningún .md" in result.stderr
    assert copied(tmp_path) == ["htb/lame.md"]
    assert sync(tmp_path, "--allow-empty", str(folder)).returncode == 0
    assert copied(tmp_path) == []


@pytest.mark.parametrize(
    "args",
    [
        [],
        [""],
        ["a", "b"],
        ["-x"],
        ["--delete"],
        ["--allow-empty"],
        ["--allow-empty", "-x"],
        ["host:ruta"],
        ["rsync://h/x"],
        ["/"],
    ],
)
def test_bad_arguments_are_refused(tmp_path: Path, folder: Path, args: list[str]) -> None:
    assert sync(tmp_path, *args).returncode == 1
    assert not (tmp_path / "data/sources").exists()


def test_home_the_repo_and_data_are_refused(tmp_path: Path, folder: Path) -> None:
    repo = SCRIPT.parents[1]
    (tmp_path / "enlace").symlink_to(repo / "docs")
    inside = tmp_path / "data/sources/otra"
    inside.mkdir(parents=True)
    refused = [folder.parent, repo, repo / "docs", repo.parent, tmp_path / "enlace", inside]
    for path in [*refused, tmp_path, folder / "htb/lame.md"]:
        result = sync(tmp_path, str(path))
        assert result.returncode == 1, path
    assert not (tmp_path / "data/sources/writeups").exists()


def test_a_local_folder_with_a_colon_is_not_a_remote_host(tmp_path: Path, folder: Path) -> None:
    (tmp_path / "host:ruta").mkdir()
    (tmp_path / "host:ruta/a.md").write_text("x")

    result = sync(tmp_path, "host:ruta", RSYNC_RSH="touch pwned", RSYNC_PARTIAL_DIR="x")

    assert result.returncode == 0, result.stderr
    assert copied(tmp_path) == ["a.md"]
    assert not (tmp_path / "pwned").exists()


def test_the_aliases_of_popt_do_not_count(tmp_path: Path, folder: Path) -> None:
    (tmp_path / "home/.popt").write_text("rsync alias -r --copy-links --recursive\n")
    (tmp_path / "secreto").write_text("x")
    (folder / "enlace.md").symlink_to(tmp_path / "secreto")

    assert sync(tmp_path, str(folder)).returncode == 0
    assert copied(tmp_path) == ["htb/lame.md"]
