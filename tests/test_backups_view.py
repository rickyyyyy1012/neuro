"""``GET /backups...``, the backups page of the desktop app. Offline, in temporary folders."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from core.backups import run_backup
from core.companion_service import CompanionService
from core.config import AppConfig
from core.fakes import FakeBrain, FakeTTS
from core.features._registry import FEATURES, FeatureContext
from core.features.backups_view import TEXT_MAX_BYTES, made_at, setup
from core.restore import files_in_use, restore
from tests.test_brain_ui import BASE, LEARNING, SPEAKER, database

NOW = datetime(2026, 12, 22, 20, 15, tzinfo=timezone.utc)
DAY, NAME = "2026-12-22", "2026-12-22-2015"


def _chat(root: Path, chat_id: str, title: str, *said: str, **meta: str) -> None:
    lines: list[dict[str, Any]] = [{"type": "meta", "id": chat_id, "title": title, **meta}]
    lines += [{"ts": f"2026-12-20T12:0{n}:00+00:00", "role": "user", "content": text} for n, text in enumerate(said)]
    (root / "history").mkdir(exist_ok=True)
    (root / "history" / f"{chat_id}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _memories(root: Path, *rows: dict[str, Any]) -> None:
    (root / "memory" / "vectors.db").unlink(missing_ok=True)
    database(root / "memory", BASE + SPEAKER + LEARNING, list(rows))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A backup, and what changed after it."""
    memory = tmp_path / "memory"
    (memory / "diary").mkdir(parents=True)
    (tmp_path / "config.toml").write_text("", encoding="utf-8")
    _memories(tmp_path, {"content": "Likes tea", "importance": 1.0}, {"content": "Has a cat"}, {"content": "Rows a boat"})
    (memory / "summary.md").write_text("old summary", encoding="utf-8")
    (memory / "notes_to_self.md").write_text("same", encoding="utf-8")
    (memory / "curiosity.json").write_text("{}", encoding="utf-8")
    (memory / "diary" / "2026-12-21.md").write_text("a day", encoding="utf-8")
    _chat(tmp_path, "2026-12-20-1200", "Friends", "hello", "deleted later")
    _chat(tmp_path, "2026-12-20-1300", "Gone since", "bye")
    _chat(tmp_path, "2026-12-20-1400", "Pirates", mode="roleplay", scenario="At sea")
    run_backup(now=NOW, root=tmp_path, config=AppConfig())

    _memories(tmp_path, {"content": "Likes tea", "importance": 4.0}, {"content": "Has a cat", "superseded_by": "manual"},
              {"content": "Rows a boat"}, {"content": "Plays chess"})
    (memory / "summary.md").write_text("new summary", encoding="utf-8")
    (memory / "curiosity.json").unlink()
    (memory / "diary" / "2026-12-22.md").write_text("another day", encoding="utf-8")
    (memory / "personalities.toml").write_text("mine", encoding="utf-8")
    _chat(tmp_path, "2026-12-20-1200", "Friends", "hello")
    _chat(tmp_path, "2026-12-23-0900", "New one", "a", "b")
    (tmp_path / "history" / "2026-12-20-1300.jsonl").unlink()
    return tmp_path


@asynccontextmanager
async def serving(root: Path) -> AsyncIterator[aiohttp.ClientSession]:
    config = AppConfig()
    ctx = FeatureContext(config, model=None, history=None, memory_dir=root / "memory", config_path=root / "config.toml")
    server = CompanionService(config, FakeBrain(), FakeTTS(), features=[setup(ctx)])
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"
    try:
        async with aiohttp.ClientSession(base, headers={"Authorization": f"Bearer {server.token}"}) as session:
            yield session
    finally:
        await server.stop()


async def get(session: aiohttp.ClientSession, url: str, /, **params: str) -> dict[str, Any]:
    async with session.get(url, params=params) as r:
        assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
        return await r.json()


async def test_listing(root: Path) -> None:
    aside = root / "backups" / "before-restore-2026-12-23-201500"
    aside.mkdir()
    (aside / "vectors.db").write_bytes(b"damaged" * 200)
    (root / "backups" / "something else").mkdir()
    async with serving(root) as session:
        first, second = (await get(session, "/backups"))["backups"]
        assert (first["name"], first["kind"], first["made_at"]) == (NAME, "backup", "2026-12-22T20:15:00+00:00")
        assert (first["chats"], first["memories"], first["files"]) == (3, 3, 8) and first["size"] > 0
        assert (second["kind"], second["memories"], second["made_at"]) == ("before_restore", None, "2026-12-23T20:15:00+00:00")
        assert (await get(session, f"/backups/{aside.name}"))["facts"] is None
    async with aiohttp.ClientSession() as stranger, serving(root) as session:
        async with stranger.get(session._base_url.with_path("/backups")) as r:  # noqa: SLF001
            assert r.status == 401


async def test_no_backups_yet(tmp_path: Path) -> None:
    async with serving(tmp_path) as session:
        assert await get(session, "/backups") == {"backups": []}


async def test_contents_and_chat(root: Path) -> None:
    async with serving(root) as session:
        found = await get(session, f"/backups/{NAME}")
        assert {file["path"] for file in found["files"]} == {
            "vectors.db", "summary.md", "notes_to_self.md", "curiosity.json", "diary/2026-12-21.md",
            "history/2026-12-20-1200.jsonl", "history/2026-12-20-1300.jsonl", "history/2026-12-20-1400.jsonl",
        }
        assert [(chat["title"], chat["message_count"], chat["roleplay"]) for chat in found["chats"]] == [
            ("Friends", 2, False), ("Gone since", 1, False), ("Pirates", 0, True)]
        assert {fact["content"] for fact in found["facts"]} == {"Likes tea", "Has a cat", "Rows a boat"}
        chat = await get(session, f"/backups/{NAME}/chat/2026-12-20-1200")
        assert [message["content"] for message in chat["messages"]] == ["hello", "deleted later"]


async def test_files(root: Path) -> None:
    (root / "backups" / DAY / NAME / "summary.md").write_text("x" * (TEXT_MAX_BYTES + 5), encoding="utf-8")
    (root / "backups" / DAY / NAME / "odd.bin").write_bytes(b"\0")
    async with serving(root) as session:
        url = f"/backups/{NAME}/file"
        long = await get(session, url, path="summary.md")
        assert long["truncated"] and len(long["text"]) == TEXT_MAX_BYTES
        assert await get(session, url, path="summary.md", side="now") == {"kind": "text", "text": "new summary", "truncated": False}
        assert await get(session, url, path="odd.bin") == {"kind": "binary"}
        tables = (await get(session, url, path="vectors.db"))["tables"]
        assert {"name": "memory_entries", "rows": 3} in tables


@pytest.mark.parametrize("path", ["", "../../config.toml", "diary", "diary/../summary.md", "C:/Windows/win.ini", "nothing.md"])
async def test_only_files_of_the_backup_are_served(root: Path, path: str) -> None:
    async with serving(root) as session:
        for side in ("backup", "now"):
            assert await get(session, f"/backups/{NAME}/file", path=path, side=side) == {"error": "unknown_file"}


async def test_unknown_names(root: Path) -> None:
    async with serving(root) as session:
        for name in ("2020-01-01-0000", "something else", "...."):
            assert await get(session, f"/backups/{name}/changes") == {"error": "unknown_backup"}
        assert await get(session, f"/backups/{NAME}/chat/2020-01-01-0000") == {"error": "unknown_chat"}


async def test_changes(root: Path) -> None:
    async with serving(root) as session:
        changes = await get(session, f"/backups/{NAME}/changes")
    assert {item["path"]: item["action"] for item in changes["files"]} == {
        "vectors.db": "overwrite", "summary.md": "overwrite", "notes_to_self.md": "same", "curiosity.json": "add",
        "personalities.toml": "keep", "diary/2026-12-21.md": "same", "diary/2026-12-22.md": "remove",
        "history/2026-12-20-1200.jsonl": "overwrite", "history/2026-12-20-1300.jsonl": "add",
        "history/2026-12-20-1400.jsonl": "same", "history/2026-12-23-0900.jsonl": "remove",
    }
    assert {chat["title"]: (chat["action"], chat["lost"], chat["back"]) for chat in changes["chats"]} == {
        "Friends": ("overwrite", 0, 1), "Gone since": ("add", 0, 1), "Pirates": ("same", 0, 0), "New one": ("remove", 2, 0)}
    memories = changes["memories"]
    assert [fact["content"] for fact in memories["lost"]] == ["Plays chess"]
    assert [fact["content"] for fact in memories["back"]] == ["Has a cat"] and memories["changed"] == 1


async def test_a_restore_does_what_the_page_said(root: Path) -> None:
    config = AppConfig()
    before = {name: file.read_bytes() for name, file in files_in_use(config, root).items()}
    async with serving(root) as session:
        said = {item["path"]: item["action"] for item in (await get(session, f"/backups/{NAME}/changes"))["files"]}
    aside = restore(root / "backups" / DAY / NAME, root=root, config=config, now=NOW + timedelta(days=1))
    after = {name: file.read_bytes() for name, file in files_in_use(config, root).items()}
    did = {name: "add" if name not in before else "remove" if name not in after else
           "unchanged" if before[name] == after[name] else "overwrite" for name in before | after}
    assert did == {name: "unchanged" if action in ("same", "keep") else action for name, action in said.items()}

    async with serving(root) as session:  # and now there is nothing left to do
        changes = await get(session, f"/backups/{NAME}/changes")
        assert {item["action"] for item in changes["files"]} == {"same", "keep"}
        assert changes["memories"] == {"lost": [], "back": [], "changed": 0}
        undo = await get(session, f"/backups/{aside.name}/changes")
        assert [fact["content"] for fact in undo["memories"]["back"]] == ["Plays chess"]


async def test_nothing_is_written(root: Path) -> None:
    def state() -> dict[str, tuple[bytes, int]]:
        return {p.as_posix(): (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}

    before = state()
    async with serving(root) as session:
        for path in ("", f"/{NAME}", f"/{NAME}/changes", f"/{NAME}/file?path=vectors.db"):
            await get(session, f"/backups{path}")
    assert state() == before


async def test_a_damaged_database_is_an_error_not_a_loss(root: Path) -> None:
    (root / "backups" / DAY / NAME / "vectors.db").write_bytes(b"damaged" * 200)
    async with serving(root) as session:
        assert await get(session, f"/backups/{NAME}/changes") == {"error": "unreadable"}


async def test_a_backup_without_the_database_loses_no_memories(root: Path) -> None:
    folder = root / "backups" / DAY / NAME
    (folder / "vectors.db").unlink()
    (folder / "incomplete.json").write_text('["vectors.db"]', encoding="utf-8")
    async with serving(root) as session:
        assert (await get(session, "/backups"))["backups"][0]["missing"] == ["vectors.db"]
        changes = await get(session, f"/backups/{NAME}/changes")
        assert {"path": "vectors.db", "action": "keep"} in changes["files"]
        assert changes["memories"] == {"lost": [], "back": [], "changed": 0}


def test_registered_and_names() -> None:
    assert "backups_view" in FEATURES
    assert made_at("before-restore-odd") is None
