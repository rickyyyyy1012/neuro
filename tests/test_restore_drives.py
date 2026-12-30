"""A restore swaps by renaming, which cannot be done from one drive to another. That is said before anything is touched."""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import shutil
import tempfile

import pytest

from core import restore as restore_module
from core.backups import run_backup
from core.config import AppConfig, PathsSection
from core.restore import RestoreError, main, restore


def _files(*folders: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for folder in folders for path in folder.rglob("*") if path.is_file()}


def _neuro(root: Path, memory_dir: Path) -> tuple[AppConfig, Path]:
    config = AppConfig(paths=PathsSection(memory_dir=str(memory_dir)))
    memory_dir.mkdir()
    (root / "history").mkdir()
    (memory_dir / "summary.md").write_text("old", encoding="utf-8")
    backup = run_backup(config=config, root=root)
    (memory_dir / "summary.md").write_text("new", encoding="utf-8")
    return config, backup


@pytest.fixture
def other_drive(tmp_path: Path) -> Iterator[Path]:
    memory = Path("/dev/shm")
    if not memory.is_dir() or memory.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("there is only one drive here")
    folder = Path(tempfile.mkdtemp(dir=memory))
    yield folder
    shutil.rmtree(folder)


def test_a_memory_on_another_drive(tmp_path: Path, other_drive: Path) -> None:
    config, backup = _neuro(tmp_path, other_drive / "memory")
    before = _files(tmp_path, other_drive)
    with pytest.raises(RestoreError, match="on another drive") as caught:
        restore(backup, config=config, root=tmp_path)
    assert "open" not in str(caught.value) and str(other_drive / "memory") in str(caught.value)
    assert _files(tmp_path, other_drive) == before and [p.name for p in (tmp_path / "backups").iterdir()] == [backup.parent.name]

    # What the message says to do.
    config.paths.memory_dir = "memory"
    restore(backup, config=config, root=tmp_path)
    assert (tmp_path / "memory" / "summary.md").read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("name", ["memory", "history"])
def test_the_command_says_it_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """Also a folder that is a link to another drive, or one that is not there yet."""
    _config, backup = _neuro(tmp_path, tmp_path / "memory")
    capsys.readouterr()
    monkeypatch.setattr(restore_module, "_drive", lambda path: 2 if path.name == name else 1)
    monkeypatch.setattr(restore_module.os, "replace", lambda *_args: pytest.fail("something was moved"))
    assert main([backup.name, "--yes"], root=tmp_path) == 1
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("Not restored: ") and str(tmp_path / name) in line and "Nothing was changed" in line


def test_a_folder_that_is_not_there_yet_is_on_the_drive_of_the_one_above(tmp_path: Path) -> None:
    assert restore_module._drive(tmp_path / "a" / "b") == os.stat(tmp_path).st_dev
