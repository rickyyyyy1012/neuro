"""The guard against real Discord ids, through real commits with the installed hook. Repositories of its own, made-up ids."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import check_ids
from scripts.check_ids import ROOT, git, install, problems

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
FAKE = "123456789012345678"
OTHER = "876543210987654321"  # not in config.toml
ONE_OF_YOURS = "has one of your Discord ids in it"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """Git without the settings of whoever runs the tests, and ``python`` as the hook calls it."""
    clean = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    path = f"{Path(sys.executable).parent}{os.pathsep}{clean.get('PATH', '')}"
    if shutil.which("python", path=path) is None:
        pytest.skip("no python for the hook")
    who = {f"GIT_{role}_{what}": "a@example.invalid" for role in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
    return {**clean, **who, "PATH": path, "GIT_CONFIG_GLOBAL": str(tmp_path / "none"), "GIT_CONFIG_NOSYSTEM": "1"}


@pytest.fixture
def repo(tmp_path: Path, env: dict[str, str]) -> Path:
    """A repository with the script, its hook and a committed config with zeros. The user's own config has an id."""
    repo = tmp_path / "main"
    for name in ("scripts/check_ids.py", "core/__init__.py", "core/files.py"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / name).exists():
            shutil.copyfile(ROOT / name, repo / name)
    (repo / "config.toml").write_text("guild_id = 0\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
    assert install(repo).startswith("Installed")
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    assert commit(repo, env, ".").returncode == 0
    (repo / "config.toml").write_text(f"guild_id = {FAKE}\n", encoding="utf-8")
    return repo


def commit(root: Path, env: dict[str, str], *names: str, options: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    if names:
        subprocess.run(["git", "add", "--", *names], cwd=root, check=True, env=env)
    done = subprocess.run(["git", *options, "commit", "-m", "x"], cwd=root, env=env, capture_output=True, text=True, encoding="utf-8")
    assert FAKE not in done.stdout + done.stderr
    return done


def refused(done: subprocess.CompletedProcess[str], why: str = ONE_OF_YOURS) -> bool:
    return done.returncode != 0 and "Commit refused: " in done.stderr and why in done.stderr


@pytest.fixture
def worktree(repo: Path, env: dict[str, str], tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    subprocess.run(["git", "worktree", "add", "-q", str(tree)], cwd=repo, check=True, env=env)
    return tree


def test_an_ordinary_commit_goes_through(repo: Path, env: dict[str, str]) -> None:
    (repo / "a.md").write_text(f"made up: {OTHER}\n", encoding="utf-8")
    (repo / "b.bin").write_bytes(bytes(range(256)) * 50)
    assert commit(repo, env, "a.md", "b.bin").returncode == 0


def test_a_worktree_knows_the_ids_of_the_main_checkout(worktree: Path, env: dict[str, str]) -> None:
    assert "guild_id = 0" in (worktree / "config.toml").read_text(encoding="utf-8")
    (worktree / "notes.md").write_text(f"the server is {FAKE}\n", encoding="utf-8")
    assert refused(commit(worktree, env, "notes.md"))
    (worktree / "notes.md").write_text("the server is mine\n", encoding="utf-8")
    assert commit(worktree, env, "notes.md").returncode == 0


def test_a_worktree_still_knows_its_own_ids(repo: Path, worktree: Path, env: dict[str, str]) -> None:
    (worktree / "config.toml").write_text(f"guild_id = {OTHER}\n", encoding="utf-8")
    (worktree / "notes.md").write_text(OTHER, encoding="utf-8")
    assert refused(commit(worktree, env, "notes.md"))
    (worktree / "notes.md").unlink()
    (repo / "config.toml").unlink()  # nothing to know there
    assert refused(commit(worktree, env, "notes.md", "config.toml"), "config.toml has Discord ids in it")


@pytest.mark.parametrize("data", [
    f"id {FAKE}\n".encode("utf-16"), f"id {FAKE}\n".encode("utf-16-be"), f"id {FAKE}\n".encode("utf-32"),
    f"id {FAKE}\n".encode("utf-8-sig"), b"\0" + FAKE.encode() + b"\0" + b"7", f"first\rthen {FAKE}\rlast".encode(),
], ids=["utf-16", "utf-16-be", "utf-32", "bom", "binary", "lone-cr"])
def test_every_kind_of_file_is_read(repo: Path, env: dict[str, str], data: bytes) -> None:
    (repo / "notes.txt").write_bytes(data)
    assert refused(commit(repo, env, "notes.txt"))


def test_the_config_in_utf_16_is_read_too(repo: Path, env: dict[str, str]) -> None:
    (repo / "config.toml").write_bytes(f"guild_id = {FAKE}\n".encode("utf-16"))
    assert refused(commit(repo, env, "config.toml"), "config.toml has Discord ids in it")


@pytest.mark.parametrize("options", [
    ("-c", "color.ui=always"), ("-c", "diff.noprefix=true"), ("-c", "diff.external=true"), ("-c", "diff.hidden.textconv=echo"),
], ids=["color", "noprefix", "external", "textconv"])
def test_the_users_git_settings_hide_nothing(repo: Path, env: dict[str, str], options: tuple[str, ...]) -> None:
    (repo / ".gitattributes").write_text("*.md diff=hidden\n", encoding="utf-8")
    assert commit(repo, env, ".gitattributes").returncode == 0
    (repo / "a file.md").write_text(f"{FAKE}\n", encoding="utf-8")
    assert refused(commit(repo, env, "a file.md", options=options))


def test_an_id_in_a_files_name_is_refused_and_not_printed(repo: Path, env: dict[str, str]) -> None:
    (repo / f"log-{FAKE}.md").write_text("nothing\n", encoding="utf-8")
    assert refused(commit(repo, env, f"log-{FAKE}.md"), f"the name of log-<id>.md {ONE_OF_YOURS}")


def test_a_commit_of_named_files_looks_at_those_only(repo: Path, env: dict[str, str]) -> None:
    """Git makes another index for it, and names that in GIT_INDEX_FILE."""
    for name in ("good.md", "bad.md"):
        (repo / name).write_text("fine\n", encoding="utf-8")
    assert commit(repo, env, "good.md", "bad.md").returncode == 0
    (repo / "good.md").write_text("still fine\n", encoding="utf-8")
    (repo / "bad.md").write_text(FAKE, encoding="utf-8")
    subprocess.run(["git", "add", "bad.md"], cwd=repo, check=True, env=env)
    run = lambda name: subprocess.run(["git", "commit", "-m", "x", "--", name], cwd=repo, env=env, capture_output=True, text=True)
    assert run("good.md").returncode == 0
    assert refused(run("bad.md"))


def test_what_was_committed_long_ago_does_not_stop_the_work(repo: Path, env: dict[str, str]) -> None:
    (repo / "old.md").write_text(f"{FAKE}\n", encoding="utf-8")
    subprocess.run(["git", "add", "old.md"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "x"], cwd=repo, check=True, env=env)
    (repo / "old.md").write_text(f"{FAKE}\nmore\n", encoding="utf-8")
    assert commit(repo, env, "old.md").returncode == 0
    (repo / "old.md").write_text(f"{FAKE}\nmore\n{FAKE}\n", encoding="utf-8")
    assert refused(commit(repo, env, "old.md"))
    (repo / "old.md").unlink()
    assert commit(repo, env, "old.md").returncode == 0  # taking it out is always right


def test_a_config_that_cannot_be_read_refuses_and_a_missing_one_does_not(worktree: Path, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (worktree / "notes.md").write_text(FAKE, encoding="utf-8")
    git(worktree, "add", "notes.md")
    real = Path.read_text

    def in_use(path: Path, *args: object, **options: object) -> str:
        if path.name == "config.toml" and path.parent.samefile(repo):
            raise PermissionError(13, "in use", str(path))
        return real(path, *args, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", in_use)
    [problem] = problems(worktree)
    assert "cannot be read" in problem and FAKE not in problem
    monkeypatch.undo()
    (repo / "config.toml").unlink()
    assert problems(worktree) == []


def test_it_starts_few_git_processes(repo: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """However many files there are: on Windows each process takes a while."""
    for n in range(40):
        (repo / f"{n}.md").write_text("x\n" * n, encoding="utf-8")
    git(repo, "add", ".gitignore", *(f"{n}.md" for n in range(40)))
    started, real = [], subprocess.run
    monkeypatch.setattr(check_ids.subprocess, "run", lambda *args, **options: started.append(args) or real(*args, **options))
    assert problems(repo) == []
    assert len(started) <= 5
