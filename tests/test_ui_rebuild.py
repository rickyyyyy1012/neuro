"""Offline tests for the rebuilt UI: themes, keyboard-only settings, clipboard keys, animations."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tomllib
from unittest.mock import patch

from textual.widgets import Select, Static, Switch, TextArea

from core.config import load_config
from providers.fake import FakeProvider
from ui.chat import ChatApp, PasteInput
from ui.settings import SettingsScreen
from ui.theme import ASCII_ICONS, THEME_NAME, THEME_NAMES, next_theme_name


def _seed(path: Path, theme: str | None = None) -> None:
    ui = '[ui]\nicon_set = "nerd"\n' + (f'theme = "{theme}"\n' if theme else "")
    path.write_text(
        '[app]\nname = "neuro-chat"\nprovider = "fake"\n\n'
        '[model]\ndefault = "m-default"\nfallback = "m-fallback"\nthinking_level = "MINIMAL"\n'
        "max_prompt_tokens = 15000\n\n"
        '[memory]\nenabled = true\nrecent_buffer_size = 20\nsummarize_every_n_turns = 15\n'
        'retrieval_top_k = 5\nembedding_model = "all-MiniLM-L6-v2"\n\n'
        + ui
        + '\n[custom]\nkeep_me = "preserved"\n',
        encoding="utf-8",
    )


def _app(cfg_path: Path, **provider_kwargs: object) -> ChatApp:
    provider = FakeProvider(**provider_kwargs) if provider_kwargs else FakeProvider(chunk_delay_seconds=0.0)
    return ChatApp(provider=provider, config=load_config(cfg_path), config_path=cfg_path)


# ------------------------------------------------------------------- themes


def test_three_themes_cycle_in_order() -> None:
    assert THEME_NAME == "midnight"
    assert set(THEME_NAMES) == {"midnight", "mono", "amber"}
    seen = [THEME_NAME]
    for _ in range(len(THEME_NAMES)):
        seen.append(next_theme_name(seen[-1]))
    assert seen[-1] == THEME_NAME and len(set(seen)) == 3
    assert next_theme_name("unknown-theme") == next_theme_name(THEME_NAME)


async def test_theme_loaded_from_config_and_f3_cycles_and_persists(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path, theme="amber")
    app = _app(cfg_path)

    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.theme == "amber"
            assert "amber" in str(app.query_one("#theme-status", Static).render())

            await pilot.press("f3")
            await pilot.pause()
            expected = next_theme_name("amber")
            assert app.theme == expected
            assert "F3 theme" in str(app.query_one("#key-hints", Static).render())

    parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed["ui"]["theme"] == expected
    assert parsed["ui"]["icon_set"] == "nerd"
    assert parsed["custom"]["keep_me"] == "preserved"
    assert load_config(cfg_path).ui.theme == expected


async def test_settings_theme_select_previews_saves_and_escape_reverts(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path)
    app = _app(cfg_path)

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value=None),
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            assert app.theme == "midnight"
            await pilot.press("f1")
            await pilot.pause()
            app.screen.query_one("#theme-select", Select).value = "mono"
            await pilot.pause()
            assert app.theme == "mono"  # live preview
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)
            assert app.theme == "midnight"  # reverted on cancel

            await pilot.press("f1")
            await pilot.pause()
            app.screen.query_one("#theme-select", Select).value = "amber"
            app.screen.query_one("#icon-set-select", Select).value = "ascii"
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)
            assert app.theme == "amber"
            assert app.icons == ASCII_ICONS

    parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed["ui"]["theme"] == "amber"
    assert parsed["ui"]["icon_set"] == "ascii"


# ----------------------------------------------------- settings keyboard nav


async def test_settings_fully_keyboard_drivable(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path)
    app = _app(cfg_path)

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value=None),
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, SettingsScreen)

            # First field focused; Down/Enter inside the TextArea stay in it.
            prompt = screen.query_one("#system-prompt-input", TextArea)
            assert screen.focused is prompt
            await pilot.press("down", "enter")
            await pilot.pause()
            assert screen.focused is prompt
            assert "\n" in prompt.text

            # Tab leaves the TextArea; Up/Down then move between fields.
            await pilot.press("tab")
            assert screen.focused.id == "model-name-input"
            await pilot.press("up")
            assert screen.focused.id == "system-prompt-input"
            await pilot.press("tab", "down", "down")
            await pilot.pause()
            thinking = screen.query_one("#thinking-level-select", Select)
            assert screen.focused is thinking

            # Down on a closed Select moves on instead of opening it.
            await pilot.press("down")
            await pilot.pause()
            assert not thinking.expanded
            assert screen.focused.id == "max-prompt-tokens-input"

            # Enter on a Select opens it; arrows drive the open dropdown; Enter picks.
            await pilot.press("shift+tab")
            await pilot.press("enter")
            await pilot.pause()
            assert thinking.expanded
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()
            assert not thinking.expanded
            assert thinking.value == "LOW"
            assert isinstance(app.screen, SettingsScreen)

            # Escape on an open dropdown closes only the dropdown.
            await pilot.press("enter")
            await pilot.pause()
            assert thinking.expanded
            await pilot.press("escape")
            await pilot.pause()
            assert not thinking.expanded
            assert isinstance(app.screen, SettingsScreen)

            # Enter toggles the Switch.
            switch = screen.query_one("#memory-enabled-switch", Switch)
            switch.focus()
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert switch.value is False

            # Focused widgets are scrolled into view and the focused row is marked.
            api_input = screen.query_one("#api-key-input")
            api_input.focus()
            await pilot.pause()
            await pilot.pause()
            body = screen.query_one("#settings-body")
            assert body.scroll_y > 0
            assert api_input.parent is not None and api_input.parent.has_pseudo_class("focus-within")

            # Inline validation shows immediately and blocks saving.
            tokens = screen.query_one("#max-prompt-tokens-input")
            tokens.value = "0"
            await pilot.pause()
            assert "max_prompt_tokens" in str(screen.query_one("#settings-error", Static).render())
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)
            tokens.value = "12000"
            await pilot.pause()
            assert str(screen.query_one("#settings-error", Static).render()) == ""

            await pilot.press("ctrl+s")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen)

    parsed = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed["model"]["thinking_level"] == "LOW"
    assert parsed["model"]["max_prompt_tokens"] == 12000
    assert parsed["memory"]["enabled"] is False
    assert "\n" in parsed["personality"]["system_prompt"]


async def test_hot_reload_applies_without_restart(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path)
    app = _app(cfg_path)

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("keyring.get_password", return_value=None),
    ):
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("f1")
            await pilot.pause()
            app.screen.query_one("#system-prompt-input", TextArea).text = "Hot prompt."
            app.screen.query_one("#model-name-input").value = "m-hot"
            await pilot.click("#save-button")
            await pilot.pause()
            assert app.system_prompt == "Hot prompt."
            assert app.model_label == "m-hot"
            assert "m-hot" in str(app.query_one("#model-status", Static).render())


# ---------------------------------------------------------------- clipboard


async def test_ctrl_c_copies_input_selection_and_ctrl_v_pastes(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path)
    app = _app(cfg_path)

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("ui.chat.set_clipboard", return_value=True) as mock_set,
        patch("ui.chat.get_clipboard", return_value="from clipboard") as mock_get,
    ):
        async with app.run_test(size=(100, 30)) as pilot:
            inp = app.query_one("#chat-input", PasteInput)
            await pilot.pause()
            assert app.focused is inp

            # No selection: Ctrl+C does nothing (and never quits).
            await pilot.press("ctrl+c")
            await pilot.pause()
            assert app.is_running
            mock_set.assert_not_called()

            # Selection in the input: Ctrl+C copies it.
            await pilot.press(*"hello world")
            inp.selection = type(inp.selection)(0, 5)
            await pilot.press("ctrl+c")
            await pilot.pause()
            mock_set.assert_called_once_with(app, "hello")

            # Ctrl+V pastes from the system clipboard, replacing the selection.
            await pilot.press("ctrl+v")
            await pilot.pause()
            mock_get.assert_called()
            assert inp.value == "from clipboard world"


async def test_right_click_on_output_copies_selection(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path)
    app = _app(cfg_path)

    with (
        patch("ui.chat.requests_today", return_value=0),
        patch("ui.chat.set_clipboard", return_value=True) as mock_set,
    ):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            with patch.object(type(app.screen), "get_selected_text", return_value="selected bit"):
                await pilot.click("#chat-pane", button=3)
                await pilot.pause()
            mock_set.assert_called_once_with(app, "selected bit")

            mock_set.reset_mock()
            with patch.object(type(app.screen), "get_selected_text", return_value=None):
                await pilot.click("#chat-pane", button=3)
                await pilot.pause()
            mock_set.assert_not_called()


async def test_ctrl_l_clears_chat(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path)
    app = _app(cfg_path, chunks=["Reply"], chunk_delay_seconds=0.0)

    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press(*"hi", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.messages and app.last_response == "Reply"
            await pilot.press("ctrl+l")
            await pilot.pause()
            assert app.messages == []
            assert [entry.kind for entry in app.transcript] == ["banner"]


# --------------------------------------------------------------- animations


class GatedProvider(FakeProvider):
    """Yields each chunk only when the test releases it; no wall-clock timing.

    ``started`` is set once the app has called ``stream_chat`` (streaming state is on).
    ``consumed[i]`` is set when the app asks for the next chunk, i.e. after it has fully
    handled chunk ``i`` (first-token switch, buffer append, render).
    """

    def __init__(self, chunks: list[str]) -> None:
        super().__init__(chunks=chunks, chunk_delay_seconds=0.0)
        self._gated = chunks
        self.started = asyncio.Event()
        self.release = [asyncio.Event() for _ in chunks]
        self.consumed = [asyncio.Event() for _ in chunks]

    async def stream_chat(self, messages, system):  # type: ignore[override]
        del messages, system
        self.started.set()
        for i, chunk in enumerate(self._gated):
            await self.release[i].wait()
            yield chunk
            self.consumed[i].set()


async def test_spinner_then_cursor_then_both_stop(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    _seed(cfg_path)
    provider = GatedProvider(["slow ", "reply"])
    app = ChatApp(provider=provider, config=load_config(cfg_path), config_path=cfg_path)

    with patch("ui.chat.requests_today", return_value=0):
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press(*"hi", "enter")
            await asyncio.wait_for(provider.started.wait(), 5)
            await pilot.pause()
            assert app.is_streaming
            activity = str(app.query_one("#activity", Static).render())
            assert any(frame in activity for frame in app.icons.spinner_frames)
            assert "Thinking" in activity

            provider.release[0].set()  # first chunk arrives
            await asyncio.wait_for(provider.consumed[0].wait(), 5)
            await pilot.pause()
            view = app.query_one("#stream-view", Static)
            assert view.display
            assert app._first_token_seen  # noqa: SLF001
            assert "slow" in "".join(app._stream_buffer)  # noqa: SLF001

            provider.release[1].set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not app.is_streaming
            assert not view.display
            assert str(app.query_one("#activity", Static).render()) == ""
            assert app._spinner_timer is not None and app._spinner_timer._active.is_set() is False  # noqa: SLF001
            assert app._cursor_timer is not None and app._cursor_timer._active.is_set() is False  # noqa: SLF001
