"""Keyboard-only settings modal for neuro-chat.

Writes config.toml read-modify-write (unknown sections preserved) and stores the
API key in the OS keyring only. The key is never echoed, logged or written to disk.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path

from textual import on
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import DescendantFocus
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, Select, Static, Switch, TextArea

from core.config import DEFAULT_CONFIG_PATH, AppConfig, save_config
from core.keys import stored_secret
from ui.theme import ICON_SETS, THEME_NAMES, resolve_theme_name
from ui.widgets import fade_in_backdrop

KEYRING_SERVICE = "neuro-chat"
KEYRING_USERNAME = "api_key"
ENV_API_KEY = "GEMINI_API_KEY"

THINKING_LEVELS: tuple[str, ...] = ("MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH")
PROVIDERS: tuple[str, ...] = ("fake", "gemini")

# Integer inputs: widget id -> (config key used in messages, minimum value)
_INT_FIELDS: dict[str, tuple[str, int]] = {
    "max-prompt-tokens-input": ("max_prompt_tokens", 1),
    "recent-buffer-size-input": ("recent_buffer_size", 1),
    "summarize-every-input": ("summarize_every_n_turns", 0),
    "retrieval-top-k-input": ("retrieval_top_k", 1),
}


# --------------------------------------------------------------------- keyring


def api_key_state() -> str:
    """Where the key comes from, in words and without the key. The environment variable wins over a stored one."""
    if os.environ.get(ENV_API_KEY, "").strip():
        return f"set by the environment variable {ENV_API_KEY}, which wins over a stored one"
    return "stored" if stored_secret(KEYRING_SERVICE, KEYRING_USERNAME) else "not stored"


def store_api_key(value: str) -> None:
    """Save a non-empty API key in the OS keyring. Never echoes or logs it."""
    import keyring

    keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, value)


# ------------------------------------------------------------------ validation


def _parse_int(raw: str, key: str, minimum: int) -> int:
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ValueError(f"{key} must be a whole number") from None
    if value < minimum:
        raise ValueError(f"{key} must be at least {minimum}")
    return value


def validate_settings(
    *,
    base_config: AppConfig,
    system_prompt: str,
    model_name: str,
    model_fallback: str,
    thinking_level: str,
    max_prompt_tokens: str,
    provider: str,
    memory_enabled: bool,
    recent_buffer_size: str,
    summarize_every_n_turns: str,
    retrieval_top_k: str,
    embedding_model: str | None = None,
    theme: str | None = None,
    icon_set: str | None = None,
    voice_id: str | None = None,
) -> AppConfig:
    """Validate raw form values and return an updated copy of ``base_config``.

    Raises:
        ValueError: with a message naming the offending config key.
    """
    level = str(thinking_level or "").strip().upper()
    if level not in THINKING_LEVELS:
        raise ValueError(f"thinking_level must be one of {', '.join(THINKING_LEVELS)}")
    provider_name = str(provider or "").strip().lower()
    if provider_name not in PROVIDERS:
        raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
    model_default = model_name.strip()
    if not model_default:
        raise ValueError("model.default must not be empty")

    tokens = _parse_int(max_prompt_tokens, "max_prompt_tokens", 1)
    recent = _parse_int(recent_buffer_size, "recent_buffer_size", 1)
    summarize = _parse_int(summarize_every_n_turns, "summarize_every_n_turns", 0)
    top_k = _parse_int(retrieval_top_k, "retrieval_top_k", 1)

    theme_name = base_config.ui.theme if theme is None else str(theme).strip().lower()
    if theme_name not in THEME_NAMES:
        raise ValueError(f"theme must be one of {', '.join(THEME_NAMES)}")
    icons = base_config.ui.icon_set if icon_set is None else str(icon_set).strip().lower()
    if icons not in ICON_SETS:
        raise ValueError(f"icon_set must be one of {', '.join(ICON_SETS)}")
    embed = base_config.memory.embedding_model if embedding_model is None else embedding_model.strip()
    if not embed:
        raise ValueError("embedding_model must not be empty")

    cfg = copy.deepcopy(base_config)
    cfg.personality.system_prompt = system_prompt
    cfg.model.default = model_default
    cfg.model.fallback = model_fallback.strip()
    cfg.model.thinking_level = level
    cfg.model.max_prompt_tokens = tokens
    if provider_name != base_config.app.provider.strip().lower():  # "Gemini" is the same one: not a change, so no restart
        cfg.app.provider = provider_name
    cfg.memory.enabled = bool(memory_enabled)
    cfg.memory.recent_buffer_size = recent
    cfg.memory.summarize_every_n_turns = summarize
    cfg.memory.retrieval_top_k = top_k
    cfg.memory.embedding_model = embed
    cfg.ui.theme = theme_name
    cfg.ui.icon_set = icons
    if voice_id is not None:
        # Fish Audio reference_id; blank = Fish's default voice. The model stays [tts] model.
        cfg.tts.voice_id = voice_id.strip()
    return cfg


# ---------------------------------------------------------------------- screen


def _field(label: str, *widgets: Widget, restart: bool = False, tall: bool = False) -> Horizontal:
    children: list[Widget] = [Static(label, classes="field-label"), *widgets]
    if restart:
        children.append(Static("restart", classes="badge"))
    return Horizontal(*children, classes="field -tall" if tall else "field")


class SettingsScreen(ModalScreen[AppConfig | None]):
    """Modal settings form. Dismisses with the new AppConfig on save, None on cancel."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("ctrl+s", "save", "Save", priority=True, show=False),
        Binding("down", "move_focus(1)", show=False, priority=True),
        Binding("up", "move_focus(-1)", show=False, priority=True),
    ]

    def __init__(self, config: AppConfig, config_path: Path | str = DEFAULT_CONFIG_PATH) -> None:
        super().__init__()
        self.config = config
        self.config_path = Path(config_path)
        self._original_theme = resolve_theme_name(config.ui.theme)

    def compose(self) -> ComposeResult:
        cfg = self.config
        provider = cfg.app.provider.strip().lower()  # as app.build_provider reads it
        icon_set = cfg.ui.icon_set.strip().lower()  # as get_icons does
        with Vertical(id="settings-dialog") as dialog:
            dialog.border_title = "Settings"
            dialog.border_subtitle = "Esc cancel · Ctrl+S save"
            with VerticalScroll(id="settings-body"):
                yield Static("Personality", classes="section")
                yield _field(
                    "System prompt",
                    TextArea(cfg.personality.system_prompt, id="system-prompt-input", soft_wrap=True),
                    tall=True,
                )

                yield Static("Model", classes="section")
                yield _field("Default model", Input(cfg.model.default, id="model-name-input"))
                yield _field("Fallback model", Input(cfg.model.fallback, id="model-fallback-input"))
                yield _field(
                    "Thinking level",
                    Select(
                        [(level.title(), level) for level in THINKING_LEVELS],
                        value=cfg.model.thinking_level.upper()
                        if cfg.model.thinking_level.upper() in THINKING_LEVELS
                        else "MINIMAL",
                        allow_blank=False,
                        id="thinking-level-select",
                    ),
                )
                yield _field(
                    "Max prompt tokens",
                    Input(str(cfg.model.max_prompt_tokens), id="max-prompt-tokens-input", type="integer"),
                )
                yield _field(
                    "Provider",
                    Select(
                        [(name, name) for name in PROVIDERS],
                        value=provider if provider in PROVIDERS else "fake",
                        allow_blank=False,
                        id="provider-select",
                    ),
                    restart=True,
                )

                yield Static("Memory", classes="section")
                yield _field(
                    "Enabled",
                    Switch(cfg.memory.enabled, id="memory-enabled-switch"),
                    Static("store turns, summarize, retrieve", classes="hint"),
                )
                yield _field(
                    "Recent buffer",
                    Input(str(cfg.memory.recent_buffer_size), id="recent-buffer-size-input", type="integer"),
                )
                yield _field(
                    "Summarize every",
                    Input(str(cfg.memory.summarize_every_n_turns), id="summarize-every-input", type="integer"),
                )
                yield _field(
                    "Retrieval top-k",
                    Input(str(cfg.memory.retrieval_top_k), id="retrieval-top-k-input", type="integer"),
                )
                yield _field(
                    "Embedding model",
                    Input(cfg.memory.embedding_model, id="embedding-model-input"),
                    restart=True,
                )

                yield Static("Appearance", classes="section")
                yield _field(
                    "Theme",
                    Select(
                        [(name, name) for name in THEME_NAMES],
                        value=self._original_theme,
                        allow_blank=False,
                        id="theme-select",
                    ),
                )
                yield _field(
                    "Icon set",
                    Select(
                        [("nerd (braille / unicode)", "nerd"), ("ascii", "ascii")],
                        value=icon_set if icon_set in ICON_SETS else "nerd",
                        allow_blank=False,
                        id="icon-set-select",
                    ),
                )

                yield Static("Voice", classes="section")
                yield _field(
                    "Fish voice ID (optional)",
                    Input(
                        cfg.tts.voice_id,
                        placeholder="blank = Fish default voice",
                        id="voice-id-input",
                    ),
                )

                yield Static("Gemini API key", classes="section")
                yield _field(
                    "New key",
                    Input(
                        "",
                        password=True,
                        placeholder="blank = keep current · stored in OS keyring only",
                        id="api-key-input",
                    ),
                )
                yield Static(f"Key is currently: {api_key_state()}", id="api-key-status")

            yield Static("", id="settings-error", markup=False)  # shows error texts
            with Horizontal(id="settings-actions"):
                yield Static("↑↓ move · Enter next/open/toggle", id="settings-help")
                yield Button("Cancel", id="cancel-button")
                yield Button("Save", id="save-button", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#system-prompt-input", TextArea).focus()
        fade_in_backdrop(self)

    # ------------------------------------------------------------- navigation

    def _needs_arrows(self, widget: Widget | None) -> bool:
        if widget is None:
            return False
        if isinstance(widget, TextArea):
            return True
        return any(isinstance(node, Select) and node.expanded for node in widget.ancestors_with_self)

    def action_move_focus(self, direction: int) -> None:
        if self._needs_arrows(self.focused):
            raise SkipAction()
        if direction > 0:
            self.focus_next()
        else:
            self.focus_previous()

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        widget = event.widget
        if isinstance(widget, (Input, Select, Switch, TextArea, Button)):
            self.call_after_refresh(widget.scroll_visible, animate=False)

    @on(Input.Submitted)
    def _advance_on_enter(self, event: Input.Submitted) -> None:
        event.stop()
        self.focus_next()

    # ------------------------------------------------------------- validation

    @on(Input.Changed)
    def _validate_live(self, event: Input.Changed) -> None:
        if event.input.id not in _INT_FIELDS:
            return
        key, minimum = _INT_FIELDS[event.input.id]
        message = ""
        try:
            _parse_int(event.value, key, minimum)
        except ValueError as exc:
            message = str(exc)
        if event.input.parent is not None:
            event.input.parent.set_class(bool(message), "-invalid")
        self._show_error(message or self._first_live_error())

    def _first_live_error(self) -> str:
        for widget_id, (key, minimum) in _INT_FIELDS.items():
            try:
                _parse_int(self.query_one(f"#{widget_id}", Input).value, key, minimum)
            except ValueError as exc:
                return str(exc)
        return ""

    def _show_error(self, message: str) -> None:
        error = self.query_one("#settings-error", Static)
        error.update(message)
        error.set_class(bool(message), "-visible")

    # ---------------------------------------------------------- theme preview

    @on(Select.Changed, "#theme-select")
    def _preview_theme(self, event: Select.Changed) -> None:
        if isinstance(event.value, str) and event.value in THEME_NAMES:
            self.app.theme = event.value

    # ---------------------------------------------------------------- actions

    def action_cancel(self) -> None:
        self.app.theme = self._original_theme
        self.dismiss(None)

    def action_save(self) -> None:
        self._handle_save()

    @on(Button.Pressed, "#save-button")
    def _on_save_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._handle_save()

    @on(Button.Pressed, "#cancel-button")
    def _on_cancel_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_cancel()

    def _value(self, selector: str) -> str:
        return self.query_one(selector, Input).value

    def _select_value(self, selector: str) -> str:
        value = self.query_one(selector, Select).value
        return value if isinstance(value, str) else ""

    def _handle_save(self) -> None:
        try:
            updated = validate_settings(
                base_config=self.config,
                system_prompt=self.query_one("#system-prompt-input", TextArea).text,
                model_name=self._value("#model-name-input"),
                model_fallback=self._value("#model-fallback-input"),
                thinking_level=self._select_value("#thinking-level-select"),
                max_prompt_tokens=self._value("#max-prompt-tokens-input"),
                provider=self._select_value("#provider-select"),
                memory_enabled=self.query_one("#memory-enabled-switch", Switch).value,
                recent_buffer_size=self._value("#recent-buffer-size-input"),
                summarize_every_n_turns=self._value("#summarize-every-input"),
                retrieval_top_k=self._value("#retrieval-top-k-input"),
                embedding_model=self._value("#embedding-model-input"),
                theme=self._select_value("#theme-select"),
                icon_set=self._select_value("#icon-set-select"),
                voice_id=self._value("#voice-id-input"),
            )
        except ValueError as exc:
            self._show_error(str(exc))
            return

        key_input = self.query_one("#api-key-input", Input)
        new_key = key_input.value.strip()
        if new_key:
            try:
                store_api_key(new_key)
            except Exception as exc:  # noqa: BLE001 - never include the key in messages
                self._show_error(f"API key could not be stored in the keyring ({type(exc).__name__})")
                return
            finally:
                key_input.value = ""
            self.query_one("#api-key-status", Static).update("Key is currently: stored")
            if os.environ.get(ENV_API_KEY, "").strip():
                self.app.notify(f"Key stored, but the environment variable {ENV_API_KEY} wins over it", severity="warning", timeout=6)
        try:
            save_config(updated, self.config_path, base=self.config)
        except OSError as exc:
            self._show_error(f"Could not write {self.config_path.name}: {exc.strerror or exc}")
            return
        except ValueError as exc:  # not TOML any more: somebody has edited it by hand
            self._show_error(f"Not saved, {self.config_path.name} has a mistake in it: {exc}")
            return
        self.dismiss(updated)
