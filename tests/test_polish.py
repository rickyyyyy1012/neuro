"""Offline tests for Phase B polish: clipboard, keyboard settings, theme, and icons."""

from __future__ import annotations

from pathlib import Path
import tomllib
from unittest.mock import MagicMock, patch

from textual import events
from textual.widgets import Button, Input

from core.clipboard import get_clipboard, set_clipboard
from core.config import load_config
from providers.fake import FakeProvider
from ui.chat import ChatApp, PasteInput
from ui.settings import SettingsScreen
from ui.theme import THEME_NAME, get_icons


def _write_seed_config(path: Path) -> None:
    path.write_text(
        """
[app]
name = "neuro-chat"
provider = "fake"

[model]
default = "gemini-3.5-flash-lite"
fallback = "gemini-3.1-flash-lite"
thinking_level = "MINIMAL"
max_prompt_tokens = 15000

[personality]
system_prompt = "Initial prompt."

[memory]
enabled = true
recent_buffer_size = 20
summarize_every_n_turns = 15
retrieval_top_k = 5
embedding_model = "all-MiniLM-L6-v2"

[ui]
icon_set = "nerd"
""".strip()
        + "\n",
        encoding="utf-8",
    )


def test_clipboard_prefers_pyperclip_and_falls_back() -> None:
    fake_app = MagicMock()
    fake_app.clipboard = "textual-clip"

    with patch("pyperclip.copy") as mock_copy:
        assert set_clipboard(fake_app, "hello") is True
        mock_copy.assert_called_once_with("hello")
        fake_app.copy_to_clipboard.assert_not_called()

    with patch("pyperclip.copy", side_effect=RuntimeError("no clipboard")):
        assert set_clipboard(fake_app, "fallback") is True
        fake_app.copy_to_clipboard.assert_called_once_with("fallback")

    with patch("pyperclip.paste", return_value="pyper-text"):
        assert get_clipboard(fake_app) == "pyper-text"

    with patch("pyperclip.paste", side_effect=RuntimeError("no clipboard")):
        assert get_clipboard(fake_app) == "textual-clip"


def test_icon_sets() -> None:
    nerd = get_icons("nerd")
    ascii_icons = get_icons("ascii")
    assert nerd.cursor == "▌"
    assert ascii_icons.cursor == "|"
    assert all(ch.isascii() for frame in ascii_icons.spinner_frames for ch in frame)


async def test_ctrl_c_does_not_quit_and_f2_copies_last_response(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunks=["Answer ", "42"], chunk_delay_seconds=0.0),
        config=load_config(cfg_path),
        config_path=cfg_path,
    )

    with (
        patch("ui.chat.today_ok_count", return_value=0),
        patch("ui.chat.set_clipboard") as mock_set,
    ):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.theme == THEME_NAME

            # Ctrl+C must NOT exit the app
            await pilot.press("ctrl+c")
            await pilot.pause()
            assert app.is_running

            # Send a message and copy last assistant response with F2
            await pilot.click("#chat-input")
            await pilot.press(*"Question")
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()

            await pilot.press("f2")
            await pilot.pause()
            mock_set.assert_called_once_with(app, "Answer 42")


async def test_right_click_pastes_into_chat_input(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunk_delay_seconds=0.0),
        config=load_config(cfg_path),
        config_path=cfg_path,
    )

    with (
        patch("ui.chat.today_ok_count", return_value=0),
        patch("ui.chat.get_clipboard", return_value="pasted text"),
    ):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            inp = app.query_one("#chat-input", PasteInput)
            inp.focus()
            await pilot.pause()
            await pilot.click("#chat-input", button=3)
            await pilot.pause()
            assert inp.value == "pasted text"


async def test_settings_modal_keyboard_navigation_and_escape(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _write_seed_config(cfg_path)
    app = ChatApp(
        provider=FakeProvider(chunk_delay_seconds=0.0),
        config=load_config(cfg_path),
        config_path=cfg_path,
    )

    with (
        patch("ui.chat.today_ok_count", return_value=0),
        patch("keyring.get_password", return_value=None),
        patch("keyring.set_password"),
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)
            assert app.screen.focused is not None
            assert app.screen.focused.id == "system-prompt-input"

            # Move focus to model-name-input, test Down and Enter move focus forward
            model_inp = app.screen.query_one("#model-name-input", Input)
            model_inp.focus()
            await pilot.pause()
            await pilot.press("down")
            await pilot.pause()
            assert app.screen.focused.id == "model-fallback-input"

            await pilot.press("enter")
            await pilot.pause()
            assert app.screen.focused.id == "thinking-level-select"

            # Escape closes without modifying config.toml
            model_inp.value = "should-not-save"
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)
            assert tomllib.loads(cfg_path.read_text(encoding="utf-8"))["model"]["default"] == (
                "gemini-3.5-flash-lite"
            )

            # Re-open, change model, focus Save button, press Enter -> writes config.toml
            await pilot.press("f1")
            await pilot.pause()
            app.screen.query_one("#model-name-input", Input).value = "gemini-saved-via-enter"
            app.screen.query_one("#save-button", Button).focus()
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)
            assert tomllib.loads(cfg_path.read_text(encoding="utf-8"))["model"]["default"] == (
                "gemini-saved-via-enter"
            )
