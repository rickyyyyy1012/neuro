"""In-app Textual settings modal for neuro-chat (fully keyboard-navigable)."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, Select, Static, Switch, TextArea

from core.config import AppConfig, DEFAULT_CONFIG_PATH, save_config

KEYRING_SERVICE = "neuro-chat"
KEYRING_USERNAME = "api_key"

VALID_THINKING_LEVELS: tuple[str, ...] = ("MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH")
VALID_PROVIDERS: tuple[str, ...] = ("fake", "gemini")


def has_stored_api_key() -> bool:
    """Return True if an API key exists in the OS keyring without exposing it."""
    try:
        import keyring

        val = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
        return bool(val and val.strip())
    except Exception:  # noqa: BLE001
        return False


def store_api_key(value: str) -> None:
    """Save a non-empty API key in the OS keyring. Never echoes or logs it."""
    import keyring

    keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, value)


def _parse_positive_int(raw: str, label: str) -> int:
    text = raw.strip()
    try:
        val = int(text)
    except ValueError as exc:
        raise ValueError(f"{label} must be an integer greater than 0.") from exc
    if val <= 0:
        raise ValueError(f"{label} must be an integer greater than 0.")
    return val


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
) -> AppConfig:
    """Validate form values and return an updated AppConfig copy."""
    clean_thinking = thinking_level.strip().upper()
    if clean_thinking not in VALID_THINKING_LEVELS:
        allowed = ", ".join(VALID_THINKING_LEVELS)
        raise ValueError(f"thinking_level must be one of: {allowed}.")

    clean_provider = provider.strip().lower()
    if clean_provider not in VALID_PROVIDERS:
        allowed = ", ".join(VALID_PROVIDERS)
        raise ValueError(f"provider must be one of: {allowed}.")

    parsed_max_tokens = _parse_positive_int(max_prompt_tokens, "max_prompt_tokens")
    parsed_recent = _parse_positive_int(recent_buffer_size, "recent_buffer_size")
    parsed_summarize = _parse_positive_int(summarize_every_n_turns, "summarize_every_n_turns")
    parsed_top_k = _parse_positive_int(retrieval_top_k, "retrieval_top_k")

    updated = deepcopy(base_config)
    updated.personality.system_prompt = system_prompt
    updated.model.default = model_name.strip()
    updated.model.fallback = model_fallback.strip()
    updated.model.thinking_level = clean_thinking
    updated.model.max_prompt_tokens = parsed_max_tokens
    updated.app.provider = clean_provider
    updated.memory.enabled = bool(memory_enabled)
    updated.memory.recent_buffer_size = parsed_recent
    updated.memory.summarize_every_n_turns = parsed_summarize
    updated.memory.retrieval_top_k = parsed_top_k
    return updated


class SettingsScreen(ModalScreen[AppConfig | None]):
    """Modal screen for viewing and editing non-secret config and keyring API key."""

    CSS = """
    SettingsScreen {
        align: center middle;
        background: rgba(5, 8, 15, 0.72);
    }

    #settings-dialog {
        width: 80;
        max-width: 94%;
        height: 90%;
        border: round $primary;
        background: $surface;
        padding: 1 2;
    }

    #settings-title {
        text-style: bold;
        color: $foreground;
        padding-bottom: 1;
    }

    #settings-scroll {
        height: 1fr;
    }

    .field-label {
        color: $foreground;
        margin-top: 1;
    }

    .meta-note {
        color: $text-muted;
        text-style: italic;
    }

    .restart-note {
        color: $warning;
    }

    .key-status {
        color: $text-muted;
    }

    #settings-dialog Input,
    #settings-dialog Select,
    #settings-dialog TextArea {
        border: round $panel;
        background: $background;
    }

    #settings-dialog Input:focus,
    #settings-dialog Select:focus,
    #settings-dialog TextArea:focus,
    #settings-dialog Switch:focus,
    #settings-dialog Button:focus {
        border: round $accent;
        background: $panel;
    }

    #system-prompt-input {
        height: 5;
    }

    .switch-row {
        height: auto;
        margin-top: 1;
    }

    .switch-label {
        width: auto;
        padding-left: 1;
        padding-top: 1;
        color: $foreground;
    }

    #settings-error {
        color: $error;
        height: auto;
        min-height: 1;
        margin-top: 1;
    }

    #settings-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }

    #settings-buttons Button {
        margin-left: 1;
    }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", priority=True),
    ]

    def __init__(
        self,
        config: AppConfig,
        config_path: Path | str = DEFAULT_CONFIG_PATH,
    ) -> None:
        super().__init__()
        self._config = config
        self._config_path = Path(config_path)

    def compose(self) -> ComposeResult:
        key_stored = has_stored_api_key()
        key_status_text = (
            "key is currently: stored" if key_stored else "key is currently: not stored"
        )
        thinking_value = (
            self._config.model.thinking_level.strip().upper()
            if self._config.model.thinking_level.strip().upper() in VALID_THINKING_LEVELS
            else "MINIMAL"
        )
        provider_value = (
            self._config.app.provider.strip().lower()
            if self._config.app.provider.strip().lower() in VALID_PROVIDERS
            else "fake"
        )

        with Vertical(id="settings-dialog"):
            yield Static("Settings — neuro-chat", id="settings-title")
            yield Static(
                "Up/Down/Tab navigate · Enter advance/toggle · Esc cancel",
                classes="meta-note",
            )
            with VerticalScroll(id="settings-scroll"):
                yield Static("[personality] system_prompt", classes="field-label")
                yield TextArea(self._config.personality.system_prompt, id="system-prompt-input")

                yield Static("[model] name", classes="field-label")
                yield Input(value=self._config.model.default, id="model-name-input")

                yield Static("[model] fallback", classes="field-label")
                yield Input(value=self._config.model.fallback, id="model-fallback-input")

                yield Static("[model] thinking_level", classes="field-label")
                yield Select(
                    [(level, level) for level in VALID_THINKING_LEVELS],
                    value=thinking_value,
                    allow_blank=False,
                    id="thinking-level-select",
                )

                yield Static("[model] max_prompt_tokens", classes="field-label")
                yield Input(
                    value=str(self._config.model.max_prompt_tokens),
                    id="max-prompt-tokens-input",
                )

                yield Static(
                    "[app] provider  [dim](restart required)[/]",
                    classes="field-label",
                )
                yield Select(
                    [(prov, prov) for prov in VALID_PROVIDERS],
                    value=provider_value,
                    allow_blank=False,
                    id="provider-select",
                )

                with Horizontal(classes="switch-row"):
                    yield Switch(value=self._config.memory.enabled, id="memory-enabled-switch")
                    yield Static("[memory] enabled", classes="switch-label")

                yield Static("[memory] recent_buffer_size", classes="field-label")
                yield Input(
                    value=str(self._config.memory.recent_buffer_size),
                    id="recent-buffer-size-input",
                )

                yield Static("[memory] summarize_every_n_turns", classes="field-label")
                yield Input(
                    value=str(self._config.memory.summarize_every_n_turns),
                    id="summarize-every-input",
                )

                yield Static("[memory] retrieval_top_k", classes="field-label")
                yield Input(
                    value=str(self._config.memory.retrieval_top_k),
                    id="retrieval-top-k-input",
                )

                yield Static(
                    f"[memory] embedding_model: {self._config.memory.embedding_model}  [dim](restart required)[/]",
                    classes="meta-note",
                )

                yield Static(
                    "API key (leave blank to keep current key)",
                    classes="field-label",
                )
                yield Static(key_status_text, id="api-key-status", classes="key-status")
                yield Input(
                    value="",
                    placeholder="Paste new API key (stored in OS keyring, never config.toml)",
                    password=True,
                    id="api-key-input",
                )

            yield Static("", id="settings-error")
            with Horizontal(id="settings-buttons"):
                yield Button("Save", variant="primary", id="save-button")
                yield Button("Cancel", id="cancel-button")

    def on_mount(self) -> None:
        self.query_one("#system-prompt-input", TextArea).focus()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        widget: Widget = event.widget
        widget.scroll_visible(animate=False)

    def _is_select_expanded(self, widget: Widget | None) -> bool:
        return isinstance(widget, Select) and bool(getattr(widget, "expanded", False))

    def on_key(self, event: events.Key) -> None:
        focused = self.focused
        if focused is None:
            return

        key = event.key

        if key == "down":
            if isinstance(focused, TextArea) or self._is_select_expanded(focused):
                return
            event.prevent_default()
            event.stop()
            self.focus_next()
            return

        if key == "up":
            if isinstance(focused, TextArea) or self._is_select_expanded(focused):
                return
            event.prevent_default()
            event.stop()
            self.focus_previous()
            return

        if key == "enter":
            if isinstance(focused, TextArea):
                return
            if isinstance(focused, Input):
                if focused.id == "api-key-input":
                    event.prevent_default()
                    event.stop()
                    return
                event.prevent_default()
                event.stop()
                self.focus_next()
                return
            if isinstance(focused, Select):
                if not getattr(focused, "expanded", False):
                    event.prevent_default()
                    event.stop()
                    focused.expanded = True
                return
            if isinstance(focused, Switch):
                event.prevent_default()
                event.stop()
                focused.toggle()
                return
            if isinstance(focused, Button):
                event.prevent_default()
                event.stop()
                focused.press()
                return

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel-button":
            self.dismiss(None)
            return
        if event.button.id == "save-button":
            self._handle_save()

    def _handle_save(self) -> None:
        error_widget = self.query_one("#settings-error", Static)
        thinking_sel = self.query_one("#thinking-level-select", Select).value
        provider_sel = self.query_one("#provider-select", Select).value

        try:
            updated = validate_settings(
                base_config=self._config,
                system_prompt=self.query_one("#system-prompt-input", TextArea).text,
                model_name=self.query_one("#model-name-input", Input).value,
                model_fallback=self.query_one("#model-fallback-input", Input).value,
                thinking_level="" if thinking_sel is Select.BLANK else str(thinking_sel),
                max_prompt_tokens=self.query_one("#max-prompt-tokens-input", Input).value,
                provider="" if provider_sel is Select.BLANK else str(provider_sel),
                memory_enabled=self.query_one("#memory-enabled-switch", Switch).value,
                recent_buffer_size=self.query_one("#recent-buffer-size-input", Input).value,
                summarize_every_n_turns=self.query_one("#summarize-every-input", Input).value,
                retrieval_top_k=self.query_one("#retrieval-top-k-input", Input).value,
            )
        except ValueError as exc:
            error_widget.update(str(exc))
            return

        new_key = self.query_one("#api-key-input", Input).value.strip()
        try:
            save_config(updated, self._config_path)
            if new_key:
                store_api_key(new_key)
        except Exception as exc:  # noqa: BLE001
            error_widget.update(f"Failed to save settings: {type(exc).__name__}")
            return

        error_widget.update("")
        self.dismiss(updated)
