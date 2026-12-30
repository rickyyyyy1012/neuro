"""Neuro is started while something is wrong with her memory: a damaged database, or a restore that was killed half-way."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from core import companion_service
from core import restore as restore_module
from core.backups import run_backup
from core.config import AppConfig, PathsSection, ServiceSection
from core.memory import DamagedMemory, MemoryStore
import launcher

ROOT = Path(__file__).resolve().parent.parent


def _remember(root: Path, *facts: str) -> bytes:
    store = MemoryStore(AppConfig(), embedder=lambda _text: [1.0] * 384, base_dir=root)
    for fact in facts:
        store.add_fact(fact)
    store.close()
    return (root / "memory" / "vectors.db").read_bytes()


def _facts(root: Path) -> list[str]:
    with closing(sqlite3.connect(root / "memory" / "vectors.db")) as conn:
        return [row[0] for row in conn.execute("SELECT content FROM memory_entries ORDER BY id")]


def _app(root: Path) -> subprocess.CompletedProcess[str]:
    """``python -m app`` in ``root``, with a chat that only says that it was opened."""
    code = (
        f"import sys; sys.path.insert(0, {str(ROOT)!r})\n"
        "from pathlib import Path\nimport app\n"
        "class Chat:\n    def __init__(self, **_options): ...\n    def run(self): print('open')\n"
        "app.ChatApp = Chat\napp.REPO_ROOT = Path.cwd()\napp.main()"
    )
    return subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=60)


async def _service(root: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """``_serve``, which has to end before it listens."""
    monkeypatch.chdir(root)
    monkeypatch.setattr(companion_service, "REPO_ROOT", root)
    monkeypatch.setattr(companion_service, "load_features", lambda _context: pytest.fail("the service was started"))
    return await companion_service._serve(companion_service._parse_args(["--config", str(root / "config.toml")]))


# ------------------------------------------------------------ a damaged database


@pytest.fixture(params=["no header", "cut in half", "no database"])
def damaged(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    good = _remember(tmp_path, *(f"fact {i} " + "x" * 200 for i in range(50)))
    (tmp_path / "history").mkdir()
    run_backup(config=AppConfig(), root=tmp_path)
    bad = {"no header": bytes(4096) + good[4096:], "cut in half": good[: len(good) // 2],
           "no database": b"something else\n" * 500}[request.param]
    (tmp_path / "memory" / "vectors.db").write_bytes(bad)
    return tmp_path


def _untouched(root: Path, before: bytes) -> bool:
    return (root / "memory" / "vectors.db").read_bytes() == before and sorted(p.name for p in (root / "memory").iterdir()) == ["vectors.db"]


async def test_the_service_says_what_to_do_about_a_damaged_database(
    damaged: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = (damaged / "memory" / "vectors.db").read_bytes()
    assert await _service(damaged, monkeypatch) == 1
    [line] = [line for line in capsys.readouterr().err.splitlines() if "vectors.db" in line]
    assert "damaged" in line and "python -m core.restore" in line
    assert _untouched(damaged, before)


def test_the_terminal_says_so_too_and_the_restore_works(damaged: Path) -> None:
    before = (damaged / "memory" / "vectors.db").read_bytes()
    done = _app(damaged)
    assert done.returncode == 1 and done.stdout == "" and "Traceback" not in done.stderr
    assert "vectors.db is damaged" in done.stderr and "python -m core.restore" in done.stderr
    assert _untouched(damaged, before)

    [backup] = restore_module.list_restorable(AppConfig(), damaged)
    assert restore_module.main([backup.name, "--yes"], root=damaged) == 0
    assert _app(damaged).stdout.strip() == "open" and len(_facts(damaged)) == 50


def test_a_database_that_is_only_in_use_is_not_damaged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _remember(tmp_path, "a fact")
    with closing(sqlite3.connect(tmp_path / "memory" / "vectors.db")) as other:
        other.execute("ALTER TABLE memory_entries DROP COLUMN forgotten_at")  # so that there is something to upgrade
        other.commit()
        other.execute("BEGIN EXCLUSIVE")
        connect = sqlite3.connect
        monkeypatch.setattr(sqlite3, "connect", lambda *args, **options: connect(*args, **{**options, "timeout": 0.0}))
        with pytest.raises(sqlite3.OperationalError, match="locked") as caught:
            MemoryStore(AppConfig(), base_dir=tmp_path)
    assert not isinstance(caught.value, DamagedMemory)


# ------------------------------------------------------------ a killed restore


@pytest.fixture
def killed(tmp_path: Path) -> Path:
    """The memory was moved away already, and the backup is not in its place yet."""
    _remember(tmp_path, "old")
    (tmp_path / "history").mkdir()
    backup = run_backup(config=AppConfig(), root=tmp_path)
    _remember(tmp_path, "new")
    code = (
        f"import os, sys; sys.path.insert(0, {str(ROOT)!r})\n"
        "from pathlib import Path\nfrom core import restore\n"
        "real, moved = os.replace, []\n"
        "def replace(source, target):\n"
        "    if str(source).endswith('.tmp'): return real(source, target)\n"
        "    if moved: os._exit(9)\n"
        "    moved.append(real(source, target))\n"
        "restore.os.replace = replace\n"
        "restore.restore(Path(sys.argv[1]), root=Path.cwd())\n"
    )
    assert subprocess.run([sys.executable, "-c", code, str(backup)], cwd=tmp_path, timeout=60).returncode == 9
    assert not (tmp_path / "memory" / "vectors.db").exists() and (tmp_path / "backups" / restore_module.JOURNAL_FILE).exists()
    return tmp_path


def test_the_terminal_takes_a_killed_restore_back(killed: Path) -> None:
    done = _app(killed)
    assert done.stdout.strip() == "open" and "was taken back" in done.stderr
    assert _facts(killed) == ["old", "new"] and not (killed / "backups" / restore_module.JOURNAL_FILE).exists()


def test_the_terminal_does_not_open_an_empty_memory_if_that_fails(killed: Path) -> None:
    (killed / "backups" / restore_module.JOURNAL_FILE).write_text("{", encoding="utf-8")
    done = _app(killed)
    assert done.returncode == 1 and done.stdout == "" and "Traceback" not in done.stderr
    assert "A restore was interrupted" in done.stderr and not (killed / "memory" / "vectors.db").exists()


def test_a_restore_that_runs_right_now_is_left_alone(killed: Path) -> None:
    journal = killed / "backups" / restore_module.JOURNAL_FILE
    journal.write_text(json.dumps({**json.loads(journal.read_text(encoding="utf-8")), "pid": os.getpid()}), encoding="utf-8")
    done = _app(killed)
    assert done.returncode == 1 and "being restored right now" in done.stderr and journal.exists()


def test_the_launcher_says_why_the_chat_did_not_open(tmp_path: Path) -> None:
    config = AppConfig(paths=PathsSection(memory_dir=str(tmp_path / "memory"), logs_dir=str(tmp_path / "logs")),
                       service=ServiceSection(port=0))

    def chat() -> None:
        sys.exit("the memory is damaged")

    broken = (sys.executable, "-c", "raise SystemExit(1)")
    problems = launcher.run(config, chat, service_command=broken, bot_command=broken)
    assert len(problems) == 2 and problems[0] == "the memory is damaged" and "exit code 1" in problems[1]
