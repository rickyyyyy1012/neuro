"""A chat file that another program has open for a moment costs no message.

On Windows a backup, a sync or a virus scanner does that.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import time
from typing import Any

import pytest

from core.history import DEFAULT_TITLE, ChatHistory
from tests.test_brain import GOOD, NOW, _brain, _FakeModel

LIMIT_S = 0.25  # the event loop stands still while a file is tried again: about 0.2 s for one message, and no longer
RIC = {"id": "7", "name": "Ric", "is_owner": True}


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """How long was waited before each new try. Nothing really sleeps."""
    waited: list[float] = []
    monkeypatch.setattr(time, "sleep", waited.append)
    return waited


class InUse:
    """Another program has the chat files open, so that Windows refuses to open them for writing.

    Each time the first ``times`` tries.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, times: float) -> None:
        self.times = self.left = times
        self.tries = 0
        real = Path.open

        def open_(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if "+" in mode:
                self.tries += 1
                if self.left > 0:
                    self.left -= 1
                    raise PermissionError("in use by another program")
                self.left = self.times
            return real(path, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", open_)


def _refuse_the_next_write(monkeypatch: pytest.MonkeyPatch, written: int | None) -> None:
    """A part of the chat file is locked: the next write to it fails, with the line in the file up to ``written``."""
    real = Path.open

    def open_(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        file = real(path, mode, *args, **kwargs)
        if "+" in mode:
            monkeypatch.setattr(Path, "open", real)  # only this once
            write = file.write

            def refuse(line: bytes) -> int:
                write(bytes(line)[:written])
                raise PermissionError("locked by another program")

            file.write = refuse
        return file

    monkeypatch.setattr(Path, "open", open_)


def _refuse(*_args: Any) -> None:
    raise PermissionError("the text of an error can quote the user")


def _said(history: ChatHistory, chat: str) -> list[str]:
    return [message["content"] for message in history.load_messages(chat)]


@pytest.mark.parametrize("times", [1, 3])
def test_a_file_that_is_in_use_for_a_moment_still_gets_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], times: int
) -> None:
    history = ChatHistory(tmp_path, clock=lambda: NOW)
    chat = history.create_chat("Companion")
    history.append(chat, "user", "before")
    other = InUse(monkeypatch, times)
    history.append(chat, "assistant", "said during a backup")
    assert other.tries == times + 1 and len(waits) == times and 0 < sum(waits) <= LIMIT_S
    for reader in (history, ChatHistory(tmp_path)):  # what is kept in memory, and what is in the file
        assert _said(reader, chat) == ["before", "said during a backup"]


def test_a_file_that_stays_in_use_is_given_up_before_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    history = ChatHistory(tmp_path, clock=lambda: NOW)
    chat = history.create_chat("Companion")
    other = InUse(monkeypatch, math.inf)
    with pytest.raises(PermissionError):
        history.append(chat, "user", "never saved")
    tries = other.tries
    assert tries > 1 and len(waits) == tries - 1 and sum(waits) <= LIMIT_S
    assert waits == sorted(waits) and waits[0] <= 0.005  # most programs are done in no time
    assert _said(history, chat) == []

    waits.clear()
    other.times = other.left = tries - 1  # free again just in time for the last try
    history.append(chat, "user", "saved")
    assert _said(ChatHistory(tmp_path), chat) == ["saved"] and len(waits) == tries - 1


def test_no_other_error_is_waited_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float]) -> None:
    """Only a file in use is over in a moment. This was so before files in use were tried again, and it stays so."""
    history = ChatHistory(tmp_path, clock=lambda: NOW)
    chat = history.create_chat("Companion")
    with pytest.raises(FileNotFoundError):  # there is no such chat, and waiting does not make one
        history.append("2020-01-01-0000", "user", "one")
    assert waits == [] and [file.name for file in tmp_path.iterdir()] == [f"{chat}.jsonl"]

    opened: list[str] = []

    def full(_path: Path, mode: str = "r", *_args: Any, **_kwargs: Any) -> Any:
        opened.append(mode)
        raise OSError("no space left on the disk")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", full)
        with pytest.raises(OSError, match="no space"):
            history.append(chat, "user", "two")
    assert opened == ["r+b"] and waits == [] and _said(history, chat) == []


def test_a_refused_write_is_made_again_unless_a_part_of_it_is_in_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    history = ChatHistory(tmp_path, clock=lambda: NOW)
    chat = history.create_chat("Companion")
    _refuse_the_next_write(monkeypatch, written=0)
    history.append(chat, "user", "one")
    assert _said(history, chat) == _said(ChatHistory(tmp_path), chat) == ["one"] and len(waits) == 1

    _refuse_the_next_write(monkeypatch, written=-1)  # all of it but the end of the line
    with pytest.raises(PermissionError):  # written once more, it would be there twice
        history.append(chat, "user", "two")
    assert len(waits) == 1
    history.append(chat, "user", "three")
    assert _said(history, chat) == _said(ChatHistory(tmp_path), chat) == ["one", "two", "three"]

    _refuse_the_next_write(monkeypatch, written=None)  # all of it, and the error comes only then
    with pytest.raises(PermissionError):
        history.append(chat, "user", "four")
    assert len(waits) == 1
    assert _said(history, chat) == _said(ChatHistory(tmp_path), chat) == ["one", "two", "three", "four"]


def test_a_title_that_cannot_be_set_does_not_cost_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    history = ChatHistory(tmp_path, clock=lambda: NOW)
    chat = history.create_chat()
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", _refuse)  # on Windows while anybody has the file open, even only to read it
        history.append(chat, "user", "plan my trip")
        history.append(chat, "assistant", "where to?")
    warned = capsys.readouterr().err
    assert "PermissionError" in warned and "plan my trip" not in warned and "quote the user" not in warned
    assert [file.name for file in tmp_path.iterdir()] == [f"{chat}.jsonl"]  # no half-made copy is left behind
    for reader in (history, ChatHistory(tmp_path)):
        assert _said(reader, chat) == ["plan my trip", "where to?"] and reader.get_chat(chat).title == DEFAULT_TITLE
    history.append(chat, "user", "to Lisbon")
    assert history.get_chat(chat).title == "to Lisbon" and _said(history, chat) == ["plan my trip", "where to?", "to Lisbon"]


async def test_a_command_and_its_answer_are_both_recorded_while_the_title_cannot_be_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain = _brain(tmp_path, _FakeModel())
    chat = brain.history.create_chat()
    monkeypatch.setattr(os, "replace", _refuse)
    turns = [{"role": "user", "content": "/mood"}, {"role": "assistant", "content": "Energy 0.50, mischief 0.25"}]
    assert await brain.record_turns(chat, turns, RIC) == 2
    assert _said(brain.history, chat) == ["/mood", "Energy 0.50, mischief 0.25"]


async def test_a_turn_is_in_its_chat_although_the_file_was_in_use_for_a_moment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    brain = _brain(tmp_path, _FakeModel())
    chat = brain.companion_chat_id()
    other = InUse(monkeypatch, 2)
    assert (await brain.companion_turn("my exam is on friday", chat)).reply == GOOD["reply"]
    assert _said(ChatHistory(tmp_path / "history"), chat) == ["my exam is on friday", GOOD["reply"]]
    assert other.tries == 6 and len(waits) == 4 and "could not save" not in capsys.readouterr().err
