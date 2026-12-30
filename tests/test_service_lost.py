"""The terminal and its service: what a lost link, a deleted chat or one bad event may cost. A real in-process service."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from textual.widgets import Input, Static

from core.history import ChatHistory
from core.service_link import remove_service_file, service_file
from tests.test_service_attach import Rig, _until
from ui.chat import SERVICE_LOST, PasteInput
from ui.history import SERVICE_PROBLEMS, HistoryScreen


@pytest.fixture
async def rig(tmp_path: Path):  # type: ignore[no-untyped-def]
    rig = Rig(tmp_path)
    rig.server.history = ChatHistory(rig.history.base_dir)  # the same files, but another process
    with patch("ui.chat.requests_today", return_value=0):
        yield rig
    await rig.server.stop()


def _notes(rig: Rig) -> list[str]:
    return [note.message for note in rig.app._notifications]  # noqa: SLF001


def _box(rig: Rig) -> PasteInput:
    return rig.app.query_one("#chat-input", PasteInput)


async def _attached(rig: Rig, pilot: Any) -> None:
    await _until(lambda: rig.attached)
    await pilot.pause()


# --------------------------------------------------- one event that fails


async def test_an_error_while_an_answer_is_shown_does_not_end_the_link(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        with patch.object(rig.history, "get_chat", side_effect=PermissionError(13, "in use")):  # for the title
            await pilot.press("h", "i", "enter")
            await _until(lambda: not rig.app.is_streaming)
            await pilot.pause()
            assert rig.last(1) == [("assistant", "you said: hi")]
        with patch.object(rig.app, "_refresh_counter", side_effect=RuntimeError("odd")):
            await pilot.press("y", "o", "enter")
            await _until(lambda: any("RuntimeError" in note for note in _notes(rig)))
        assert rig.last(1) == [("assistant", "you said: yo")]
        assert rig.attached and rig.hint_shown()


# --------------------------------------------- the service stops meanwhile


async def _stop(rig: Rig) -> None:
    """As the service does it: its file goes first."""
    remove_service_file(service_file(rig.config), rig.server.token)
    await rig.server.stop()
    await _until(lambda: not rig.attached and not rig.app.is_streaming)


async def _never(*_args: Any, **_options: Any) -> Any:
    await asyncio.Event().wait()


async def test_an_unanswered_message_comes_back_into_the_input_box(rig: Rig) -> None:
    rig.brain.companion_turn = _never  # type: ignore[method-assign]
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        await pilot.press("h", "i", "enter")
        await _until(rig.server._busy.locked)  # noqa: SLF001
        await _stop(rig)
        await pilot.pause()
        assert _box(rig).value == "hi"
        [(kind, text)] = rig.last(1)
        assert kind == "error" and text.startswith(SERVICE_LOST)
        assert ("user", "hi") not in rig.last(9)
        await pilot.press("enter")
        await _until(lambda: len(rig.history.load_messages(rig.app.chat_id)) == 2)  # answered locally, once


async def test_the_next_message_in_the_box_is_kept_and_so_is_the_unanswered_one(rig: Rig) -> None:
    rig.brain.companion_turn = _never  # type: ignore[method-assign]
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        await pilot.press("h", "i", "enter", "m", "o", "r", "e")
        await _until(rig.server._busy.locked)  # noqa: SLF001
        await _stop(rig)
        await pilot.pause()
        assert _box(rig).value == "more"
        assert [kind for kind, _ in rig.last(2)] == ["user", "error"] and rig.last(2)[0][1] == "hi"


@pytest.mark.parametrize("answered", [True, False])
async def test_a_message_that_was_saved_does_not_look_unsent(rig: Rig, answered: bool) -> None:
    async def save(text: str, chat_id: str, **_options: Any) -> Any:
        rig.server.history.append(chat_id, "user", text)
        if answered:
            rig.server.history.append(chat_id, "assistant", "yo")
        await asyncio.Event().wait()

    rig.brain.companion_turn = save  # type: ignore[method-assign]
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        rig.history.append(rig.app.chat_id, "user", "hi")  # the same words, long ago
        rig.history.append(rig.app.chat_id, "assistant", "hello")
        await pilot.press("h", "i", "enter")
        await _until(lambda: len(rig.history.load_messages(rig.app.chat_id)) == 3 + answered)
        await _stop(rig)
        await pilot.pause()
        assert _box(rig).value == ""
        if answered:
            assert rig.last(2) == [("user", "hi"), ("assistant", "yo")]
        else:
            assert rig.last(2)[0] == ("user", "hi") and "is saved" in rig.last(1)[0][1]


async def test_a_message_that_the_service_still_answers_is_not_offered_again(rig: Rig) -> None:
    rig.brain.companion_turn = _never  # type: ignore[method-assign]
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        await pilot.press("h", "i", "enter")
        await _until(rig.server._busy.locked)  # noqa: SLF001
        [ws] = rig.server._sockets  # noqa: SLF001
        rig.server._transports[ws].abort()  # noqa: SLF001 - only the link is gone
        await _until(lambda: not rig.attached and not rig.app.is_streaming)
        await pilot.pause()
        assert _box(rig).value == "" and rig.last(2)[0] == ("user", "hi") and "still runs" in rig.last(1)[0][1]


async def test_a_message_that_could_not_be_sent_comes_back(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        remove_service_file(service_file(rig.config), rig.server.token)
        with patch.object(rig.app._service.link._ws, "send_json", side_effect=ConnectionResetError):  # noqa: SLF001
            await pilot.press("h", "i", "enter")
            await _until(lambda: not rig.attached and not rig.app.is_streaming)
        await pilot.pause()
        assert _box(rig).value == "hi" and rig.last(1)[0][0] == "error" and rig.brain.calls == []


async def test_an_error_stays_visible_when_the_service_stops_later(rig: Rig) -> None:
    async def fail(*_args: Any, **_options: Any) -> Any:
        raise RuntimeError

    rig.brain.companion_turn = fail  # type: ignore[method-assign]
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        await pilot.press("h", "i", "enter")
        await _until(lambda: rig.last(1) == [("error", "Companion error: RuntimeError")])
        await _stop(rig)
        await pilot.pause()
        assert rig.last(1) == [("error", "Companion error: RuntimeError")]


# ------------------------------------------------------- a chat that is gone


async def test_a_message_never_goes_to_a_chat_that_is_gone(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        rig.history.append(rig.app.chat_id, "user", "before")
        (rig.history.base_dir / f"{rig.app.chat_id}.jsonl").rename(rig.history.base_dir / "elsewhere")
        await pilot.press("h", "i", "enter")
        await _until(lambda: rig.last(1) == [("assistant", "you said: hi")])
        asked = rig.brain.chat_kwargs[-1]["chat_id"]
        assert asked == rig.app.chat_id and rig.history.exists(asked)
        assert any("gone" in note for note in _notes(rig))


async def test_without_a_new_chat_the_message_stays_in_the_box(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        rig.history.delete_chat(rig.app.chat_id)
        with patch.object(rig.history, "create_chat", side_effect=PermissionError(13, "no")):
            await pilot.press("h", "i", "enter")
            await pilot.pause()
        assert _box(rig).value == "hi" and rig.brain.calls == [] and not rig.app.is_streaming


# ----------------------------------------- the service renames and deletes


async def _popup(pilot: Any, rig: Rig) -> HistoryScreen:
    await pilot.press("f4")
    await _until(lambda: isinstance(rig.app.screen, HistoryScreen))
    await pilot.pause()
    return rig.app.screen  # type: ignore[return-value]


def _status(screen: HistoryScreen) -> str:
    return str(screen.query_one("#history-status", Static).render())


async def test_while_attached_the_service_renames_and_deletes(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        chat = rig.app.chat_id
        rig.history.append(chat, "user", "first words")
        with patch.object(rig.history, "set_title", side_effect=AssertionError("renamed here")), \
                patch.object(rig.history, "delete_chat", side_effect=AssertionError("deleted here")):
            screen = await _popup(pilot, rig)
            await pilot.press("r")
            screen.query_one("#history-rename", Input).value = "My chat"
            await pilot.press("enter")
            await _until(lambda: rig.history.get_chat(chat).title == "My chat")
            await _until(lambda: [c.title for c in screen.chats] == ["My chat"])
            assert not rig.history.get_chat(chat).auto_title

            async with rig.server._busy:  # noqa: SLF001 - she is answering
                await pilot.press("d", "d")
                await _until(lambda: _status(screen) == SERVICE_PROBLEMS["busy"])
                assert rig.history.exists(chat) and screen.selected_chat_id == chat
            await pilot.press("d", "d")
            await _until(lambda: _status(screen) == "Chat deleted.")
            assert not rig.history.exists(chat)


async def test_what_the_service_cannot_do_is_said(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        rig.history.append(rig.app.chat_id, "user", "first words")
        link = rig.app._service.link  # noqa: SLF001
        with patch.object(rig.server.history, "update_title", side_effect=PermissionError(13, "in use")):  # a 500 without JSON
            assert await link.rename_chat(rig.app.chat_id, "x") == "failed"
        assert await link.rename_chat("2020-01-01-0000", "x") == "not_found"
        assert await link.delete_chat("2020-01-01-0000") == "not_found"
        screen = await _popup(pilot, rig)
        with patch.object(link, "_info", SimpleNamespace(base_url="http://127.0.0.1:9", auth={})):
            await pilot.press("r", "x", "enter")
            await _until(lambda: _status(screen) == SERVICE_PROBLEMS["unreachable"])
        await pilot.press("enter")
        await _until(lambda: rig.history.get_chat(rig.app.chat_id).title == "x")


async def test_an_empty_chat_is_not_deleted_while_somebody_is_answered_in_it(rig: Rig) -> None:
    await rig.start_service()
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await _attached(rig, pilot)
        empty = rig.app.chat_id
        async with rig.server._busy:  # noqa: SLF001 - the desktop app has asked something in it
            await pilot.press("ctrl+n")
            await _until(lambda: all(w.is_finished for w in rig.app.workers if w.group == "service-send"))
            assert rig.app.chat_id != empty and rig.history.exists(empty)
        second = rig.app.chat_id
        await pilot.press("ctrl+n")
        await _until(lambda: not rig.history.exists(second))


async def test_without_a_service_f4_does_it_itself(rig: Rig) -> None:
    async with rig.app.run_test(size=(120, 30)) as pilot:
        await rig.app.workers.wait_for_complete()
        chat = rig.app.chat_id
        rig.history.append(chat, "user", "first words")
        await _popup(pilot, rig)
        await pilot.press("r", "x", "enter")
        await pilot.pause()
        assert rig.history.get_chat(chat).title == "x"
