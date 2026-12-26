"""The guard against committing real Discord ids. Uses repositories of its own in temporary folders."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest

from scripts.check_ids import HOOK, ID, ROOT, git, install, problems

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
FAKE = "123456789012345678"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "config.toml").write_text("guild_id = 0\n", encoding="utf-8")
    git(tmp_path, "add", "config.toml")
    return tmp_path


def test_the_committed_config_has_no_ids() -> None:
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    assert not ID.search(git(ROOT, "show", ":config.toml"))  # the staged one: the user's own file does have them
    assert not ID.search(git(ROOT, "show", "HEAD:config.toml"))


def test_ids_that_are_only_in_the_users_file_are_fine(repo: Path) -> None:
    (repo / "config.toml").write_text(f"guild_id = {FAKE}\n", encoding="utf-8")
    assert problems(repo) == []


def test_staged_ids_are_refused_and_not_printed(repo: Path) -> None:
    (repo / "config.toml").write_text(f"guild_id = {FAKE}\n", encoding="utf-8")
    git(repo, "add", "config.toml")
    found = problems(repo)
    assert len(found) == 1 and "config.toml" in found[0] and FAKE not in found[0]


def test_a_real_id_in_another_file_is_refused_but_a_made_up_one_is_not(repo: Path) -> None:
    (repo / "config.toml").write_text(f"guild_id = {FAKE}\n", encoding="utf-8")
    (repo / "notes.md").write_text(f"the server is {FAKE}\n", encoding="utf-8")
    (repo / "test_x.py").write_text("X = 876543210987654321\n", encoding="utf-8")
    git(repo, "add", "notes.md", "test_x.py")
    assert problems(repo) == ["notes.md has one of your Discord ids in it"]


def test_install_keeps_a_hook_of_somebody_else(repo: Path) -> None:
    assert install(repo).startswith("Installed")
    hook = repo / ".git" / "hooks" / "pre-commit"
    assert hook.read_text(encoding="utf-8") == HOOK
    hook.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    assert "left alone" in install(repo) and "mine" in hook.read_text(encoding="utf-8")
