"""The list of roleplay threads when its file is in use: nothing in it is lost, and no thread goes deaf. Offline."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("discord")

from discord_bot import rp as rp_module  # noqa: E402
from discord_bot.rp import ThreadRegistry  # noqa: E402
from tests.test_discord_bot import _message  # noqa: E402
from tests.test_discord_rp import CHAT, OWNER, SCENARIO, THREAD_ID, FakeThread, Replies, _setup, _start  # noqa: E402

OLD = {"5": {"chat_id": "2026-01-01-0000", "title": "Pirates", "scenario_preview": "At sea", "created_at": "2026-01-01T00:00:00+00:00"}}


class InUse:
    """Another program has the registry open: it can be neither read nor replaced while ``on``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
        self.on, self.tries, self.path = True, 0, path
        read, replace = Path.read_text, os.replace

        def read_text(file: Path, *args: Any, **kw: Any) -> str:
            self._check(file)
            return read(file, *args, **kw)

        def replaced(source: Any, target: Any) -> None:
            self._check(source, target)
            replace(source, target)

        monkeypatch.setattr(Path, "read_text", read_text)
        monkeypatch.setattr(os, "replace", replaced)
        monkeypatch.setattr("core.files.IN_USE_WAITS_S", (0, 0))
        monkeypatch.setattr(rp_module, "TRY_AGAIN_S", 0.0, raising=False)

    def _check(self, *files: Any) -> None:
        if self.on and self.path in map(Path, files):
            self.tries += 1
            raise PermissionError(13, "in use")

    def content(self) -> dict[str, Any]:
        with self.path.open(encoding="utf-8") as file:
            return json.load(file)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    file = tmp_path / "thread_registry.json"
    file.write_text(json.dumps(OLD), encoding="utf-8")
    return file


async def test_threads_come_back_once_the_file_can_be_read(
    path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    in_use = InUse(monkeypatch, path)
    bridge, _, service = _setup(path)
    assert bridge.roleplays.newest_first() == [] and "PermissionError" in caplog.text and "in use" not in caplog.text
    await bridge.on_message(_message("anyone?", channel=FakeThread(5)))
    assert service.sent == [] and in_use.content() == OLD
    in_use.on = False
    await bridge.on_message(_message("ahoy", channel=FakeThread(5)))
    assert [sent["chat_id"] for sent in service.sent] == ["2026-01-01-0000"]
    assert in_use.content() == OLD and [file.name for file in path.parent.iterdir()] == [path.name]
    bridge.stop_all_typing()


async def test_a_roleplay_that_starts_meanwhile_is_added_to_the_old_ones(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    in_use = InUse(monkeypatch, path)
    bridge, channel, service = _setup(path)
    first, second = [await _start(bridge, channel) for _ in range(2)]
    assert len(first.sent) == 1 and in_use.content() == OLD  # it began, and nothing was written over
    replies = Replies()
    await bridge.rp_end(OWNER, first, replies)
    assert replies == [f"Roleplay ended. History kept as chat {CHAT}."] and first.archived and in_use.content() == OLD
    await bridge.on_message(_message("hello", channel=second))
    assert [sent["chat_id"] for sent in service.sent] == [f"{CHAT}-2"]
    in_use.on = False
    assert [thread_id for thread_id, _ in bridge.roleplays.newest_first()] == [str(second.id), "5"]
    assert list(in_use.content()) == ["5", str(second.id)] == list(dict(reversed(ThreadRegistry(path).newest_first())))
    bridge.stop_all_typing()


async def test_a_failed_save_breaks_nothing_and_is_made_up_for(
    path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    bridge, channel, _ = _setup(path)
    in_use = InUse(monkeypatch, path)
    replies = Replies()
    await bridge.rp_start(OWNER, channel, SCENARIO, "One", replies)
    thread = channel.threads[0][2]
    assert replies == [f"Roleplay started → {thread.mention}"] and len(thread.sent) == 1
    assert in_use.content() == OLD and "could not write thread_registry.json (PermissionError)" in caplog.text
    await bridge.rp_rename(OWNER, thread, "Two", replies)
    await bridge.rp_end(OWNER, FakeThread(5), replies)
    assert replies[1:] == ["Renamed.", "Roleplay ended. History kept as chat 2026-01-01-0000."]
    in_use.on = False
    bridge.roleplays.add(6, chat_id="c", title="t", scenario_preview="s")
    assert {key: entry["title"] for key, entry in in_use.content().items()} == {str(THREAD_ID): "Two", "6": "t"}


async def test_a_failed_save_does_not_wait_for_the_next_roleplay(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, channel, _ = _setup(path)
    in_use = InUse(monkeypatch, path)
    thread = await _start(bridge, channel)
    in_use.on = False
    await bridge.on_message(_message("I light a cigarette", channel=thread))
    assert set(in_use.content()) == {"5", str(THREAD_ID)}
    bridge.stop_all_typing()


def test_a_save_that_is_refused_for_a_moment_is_tried_again(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = ThreadRegistry(path)
    in_use = InUse(monkeypatch, path)
    check = in_use._check  # noqa: SLF001

    def once(*files: Any) -> None:
        try:
            check(*files)
        finally:
            in_use.on = False

    monkeypatch.setattr(in_use, "_check", once)
    registry.remove(5)
    assert in_use.tries == 1 and in_use.content() == {}


def test_a_damaged_file_that_cannot_be_set_aside_is_not_written_over(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path.write_text("{oops", encoding="utf-8")
    replace = os.replace

    def refuse(source: Any, target: Any) -> None:
        if refused and str(target).endswith(".bad"):
            raise PermissionError
        replace(source, target)

    refused = True
    monkeypatch.setattr(os, "replace", refuse)
    monkeypatch.setattr("core.files.IN_USE_WAITS_S", ())
    monkeypatch.setattr(rp_module, "TRY_AGAIN_S", 0.0, raising=False)
    registry = ThreadRegistry(path)
    registry.add(1, chat_id=CHAT, title="t", scenario_preview="s")
    assert path.read_text(encoding="utf-8") == "{oops"
    refused = False
    assert registry.get(1) is not None
    assert path.with_suffix(".json.bad").read_text(encoding="utf-8") == "{oops"
    assert ThreadRegistry(path).get(1) is not None


def test_a_file_that_stays_in_use_is_not_tried_at_every_message(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each try holds up the event loop."""
    in_use = InUse(monkeypatch, path)
    monkeypatch.setattr(rp_module, "TRY_AGAIN_S", 60.0, raising=False)
    registry = ThreadRegistry(path)
    tries = in_use.tries
    assert tries and [registry.get(5) for _ in range(5)] == [None] * 5 and in_use.tries == tries
