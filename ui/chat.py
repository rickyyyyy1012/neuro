"""Textual terminal chat UI for neuro-chat (coding-agent style)."""

from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.selection import Selection
from textual.timer import Timer
from textual.widgets import Input, RichLog, Static

from core.clipboard import get_clipboard, set_clipboard
from core.config import AppConfig, DEFAULT_CONFIG_PATH, load_config
from core.memory import MemoryStore
from core.telemetry import today_ok_count
from providers.base import LLMProvider
from ui.settings import SettingsScreen
from ui.theme import NEURO_DARK_THEME, THEME_NAME, get_icons

DAILY_REQUEST_LIMIT = 500


class SelectableRichLog(RichLog):
    """RichLog subclass that extracts full transcript lines for text selection."""

    ALLOW_SELECT = True

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        if not self.lines:
            return None
        full_text = "\n".join(line.text for line in self.lines)
        extracted = selection.extract(full_text)
        if not extracted:
            return None
        return extracted, "\n"

    def on_click(self, event: events.Click) -> None:
        if event.button in (2, 3):
            selected = self.screen.get_selected_text()
            if selected:
                set_clipboard(self.app, selected)
                self.app.notify("Copied", timeout=2)
                event.stop()


class PasteInput(Input):
    """Chat input with right-click paste support (preserving selection)."""

    def on_click(self, event: events.Click) -> None:
        if event.button in (2, 3):
            text = get_clipboard(self.app)
            if text:
                pos = self.cursor_position
                self.insert_text_at_cursor(text)
                self.cursor_position = pos + len(text)
            event.stop()


class ChatApp(App[None]):
    """Terminal chatbot UI wired to an abstract LLMProvider."""

    CSS = """
    Screen {
        background: $background;
        color: $foreground;
    }

    #header-bar {
        height: 1;
        background: $surface;
        color: $text-muted;
        padding: 0 2;
        border-bottom: solid $panel;
    }

    #header-title {
        width: 1fr;
        color: $foreground;
        text-style: bold;
    }

    #header-meta {
        width: auto;
        color: $text-muted;
    }

    #chat-pane {
        height: 1fr;
        padding: 1 2 0 2;
        border: none;
        background: $background;
    }

    #streaming-line {
        height: auto;
        min-height: 0;
        padding: 0 2;
        color: $foreground;
        background: $surface;
        border-left: thick $primary;
        margin: 0 2;
        display: none;
    }

    #streaming-line.visible {
        display: block;
    }

    #status-row {
        height: 1;
        padding: 0 2;
        background: $background;
        color: $text-muted;
        display: none;
    }

    #status-row.visible {
        display: block;
    }

    #spinner-text {
        width: 4;
        height: 1;
        color: $accent;
    }

    #status-label {
        width: 1fr;
        height: 1;
        color: $text-muted;
        text-style: italic;
    }

    #input-container {
        height: auto;
        padding: 0 1;
    }

    #chat-input {
        border: round $primary;
        background: $surface;
        color: $foreground;
        padding: 0 1;
    }

    #chat-input:focus {
        border: round $accent;
        background: $panel;
    }

    #footer-bar {
        height: 1;
        background: $surface;
        color: $text-muted;
        padding: 0 2;
        border-top: solid $panel;
    }

    #footer-hints {
        width: 1fr;
    }

    #memory-status {
        width: auto;
        color: $secondary;
        padding-right: 2;
    }

    #request-counter {
        width: auto;
        color: $primary;
    }
    """

    BINDINGS = [
        Binding("f1", "open_settings", "Settings"),
        Binding("f2", "copy_last_response", "Copy last"),
        Binding("ctrl+c", "copy_selection", "Copy"),
        Binding("ctrl+l", "clear_chat", "Clear"),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(
        self,
        provider: LLMProvider,
        system_prompt: str = "",
        app_title: str = "neuro-chat",
        model_label: str = "",
        memory: MemoryStore | None = None,
        config: AppConfig | None = None,
        config_path: Path | str = DEFAULT_CONFIG_PATH,
    ) -> None:
        super().__init__()
        self.provider = provider
        self.system_prompt = system_prompt
        self.app_title = app_title
        self.model_label = model_label or provider.name
        self.memory = memory
        self.config_path = Path(config_path)
        self.config = config if config is not None else load_config(self.config_path)
        self.icons = get_icons(self.config.ui.icon_set)
        self.messages: list[dict[str, str]] = []
        self.request_count: int = 0
        self.is_streaming: bool = False
        self._stream_buffer: list[str] = []
        self._spinner_index: int = 0
        self._cursor_visible: bool = True
        self._spinner_timer: Timer | None = None
        self._cursor_timer: Timer | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="header-bar"):
            yield Static(
                f"{self.icons.brand_icon} {self.app_title}",
                id="header-title",
            )
            yield Static(self._format_header_meta(), id="header-meta")
        yield SelectableRichLog(id="chat-pane", wrap=True, highlight=True, markup=False)
        yield Static("", id="streaming-line")
        with Horizontal(id="status-row"):
            yield Static(self.icons.spinner_frames[0], id="spinner-text")
            yield Static("Thinking...", id="status-label")
        with Vertical(id="input-container"):
            yield PasteInput(
                placeholder="Message neuro-chat... (Enter to send)",
                id="chat-input",
            )
        with Horizontal(id="footer-bar"):
            yield Static(
                "Ctrl+V paste · Ctrl+C copy · F2 copy last · Ctrl+Q quit · F1 settings",
                id="footer-hints",
            )
            yield Static(self._format_memory_status(), id="memory-status")
            yield Static(self._format_counter(), id="request-counter")

    def on_mount(self) -> None:
        self.register_theme(NEURO_DARK_THEME)
        self.theme = THEME_NAME

        log = self.query_one("#chat-pane", SelectableRichLog)
        intro = Text(
            f"Welcome to {self.app_title} (provider: {self.provider.name}). Type a message below to begin.",
            style="dim italic",
        )
        log.write(intro)
        log.write("")
        self._refresh_counter()
        self._refresh_header_meta()
        self.query_one("#chat-input", PasteInput).focus()

    def _format_header_meta(self) -> str:
        mem_state = "on" if self._memory_enabled() else "off"
        return (
            f"model: {self.model_label}  ·  "
            f"{self.icons.request_icon} {self.request_count}  ·  "
            f"{self.icons.memory_icon} {mem_state}"
        )

    def _refresh_header_meta(self) -> None:
        self.query_one("#header-meta", Static).update(self._format_header_meta())

    def _format_counter(self) -> str:
        return f"Requests today: {self.request_count} / {DAILY_REQUEST_LIMIT}"

    def _refresh_counter(self) -> None:
        self.request_count = today_ok_count()
        self.query_one("#request-counter", Static).update(self._format_counter())
        self._refresh_header_meta()

    def _memory_enabled(self) -> bool:
        return bool(self.memory is not None and self.memory.enabled)

    def _format_memory_status(self) -> str:
        return f"Memory: {'on' if self._memory_enabled() else 'off'}"

    def _refresh_memory_status(self) -> None:
        self.query_one("#memory-status", Static).update(self._format_memory_status())
        self._refresh_header_meta()

    def action_copy_selection(self) -> None:
        selected = self.screen.get_selected_text()
        if not selected:
            focused = self.focused
            if isinstance(focused, Input) and focused.selected_text:
                selected = focused.selected_text
        if selected:
            set_clipboard(self, selected)
            self.notify("Copied", timeout=2)
        else:
            self.notify("Nothing selected", timeout=2)

    def action_copy_last_response(self) -> None:
        for msg in reversed(self.messages):
            if msg.get("role") == "assistant" and msg.get("content"):
                set_clipboard(self, msg["content"])
                self.notify("Copied", timeout=2)
                return
        self.notify("No assistant response yet", timeout=2)

    def _apply_hot_reload(self, updated: AppConfig | None) -> None:
        if updated is None:
            return
        self.config = updated
        self.system_prompt = updated.personality.system_prompt
        self.model_label = updated.model.default or self.provider.name
        if hasattr(self.provider, "update_config"):
            self.provider.update_config(updated)
        if self.memory is not None:
            self.memory.config = updated
            self.memory.enabled = updated.memory.enabled
            self.memory.recent_buffer_size = updated.memory.recent_buffer_size
            self.memory.summarize_every_n_turns = updated.memory.summarize_every_n_turns
            self.memory.retrieval_top_k = updated.memory.retrieval_top_k
            self.memory.max_prompt_tokens = updated.model.max_prompt_tokens
            if updated.memory.enabled and self.memory._conn is None:
                self.memory._init_db()
        self._refresh_memory_status()

        log = self.query_one("#chat-pane", SelectableRichLog)
        log.write(
            Text(
                "Settings saved (provider/embedding_model changes require restart).",
                style="dim italic",
            )
        )
        log.write("")

    def action_open_settings(self) -> None:
        if self.is_streaming:
            return
        current = load_config(self.config_path) if self.config_path.exists() else self.config
        self.push_screen(
            SettingsScreen(config=current, config_path=self.config_path),
            self._apply_hot_reload,
        )

    def action_clear_chat(self) -> None:
        if self.is_streaming:
            return
        self.messages.clear()
        log = self.query_one("#chat-pane", SelectableRichLog)
        log.clear()
        log.write(Text("Conversation cleared.", style="dim italic"))
        log.write("")

    def _tick_spinner(self) -> None:
        frames = self.icons.spinner_frames
        self._spinner_index = (self._spinner_index + 1) % len(frames)
        self.query_one("#spinner-text", Static).update(frames[self._spinner_index])

    def _tick_cursor(self) -> None:
        self._cursor_visible = not self._cursor_visible
        self._render_streaming_line()

    def _render_streaming_line(self) -> None:
        streaming_line = self.query_one("#streaming-line", Static)
        preview = Text()
        preview.append(self.icons.assistant_prefix, style="bold #6ea8fe")
        preview.append("".join(self._stream_buffer), style="#e6edf3")
        if self._cursor_visible:
            preview.append(self.icons.cursor, style="#22d3ee")
        streaming_line.update(preview)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        user_text = event.value.strip()
        if not user_text or self.is_streaming:
            return

        input_widget = self.query_one("#chat-input", PasteInput)
        input_widget.value = ""
        self._append_user_message(user_text)
        self.messages.append({"role": "user", "content": user_text})
        self._stream_response(user_text)

    def _append_user_message(self, content: str) -> None:
        log = self.query_one("#chat-pane", SelectableRichLog)
        msg = Text()
        msg.append(self.icons.user_prefix, style="bold #22d3ee")
        msg.append(content, style="#e6edf3")
        log.write(msg)
        log.scroll_end(animate=False)

    def _append_assistant_message(self, content: str) -> None:
        log = self.query_one("#chat-pane", SelectableRichLog)
        msg = Text()
        msg.append(self.icons.assistant_prefix, style="bold #6ea8fe")
        msg.append(content, style="#e6edf3")
        log.write(msg)
        log.write("")
        log.scroll_end(animate=False)

    def _set_streaming_ui(self, active: bool) -> None:
        self.is_streaming = active
        status_row = self.query_one("#status-row", Horizontal)
        streaming_line = self.query_one("#streaming-line", Static)
        input_widget = self.query_one("#chat-input", PasteInput)

        if active:
            self._stream_buffer = []
            self._spinner_index = 0
            self._cursor_visible = True
            self.query_one("#spinner-text", Static).update(self.icons.spinner_frames[0])
            status_row.add_class("visible")
            streaming_line.add_class("visible")
            self._render_streaming_line()
            input_widget.disabled = True
            self._spinner_timer = self.set_interval(0.08, self._tick_spinner)
            self._cursor_timer = self.set_interval(0.5, self._tick_cursor)
        else:
            if self._spinner_timer is not None:
                self._spinner_timer.stop()
                self._spinner_timer = None
            if self._cursor_timer is not None:
                self._cursor_timer.stop()
                self._cursor_timer = None
            status_row.remove_class("visible")
            streaming_line.remove_class("visible")
            streaming_line.update("")
            input_widget.disabled = False
            input_widget.focus()

    async def _summarize_via_provider(self, prompt: str) -> str:
        parts: list[str] = []
        async for chunk in self.provider.stream_chat(
            [{"role": "user", "content": prompt}],
            system="You summarize conversations concisely and accurately.",
        ):
            if chunk:
                parts.append(chunk)
        return "".join(parts)

    @work(exclusive=True)
    async def _stream_response(self, user_text: str) -> None:
        self._set_streaming_ui(True)

        try:
            if self.memory is not None and self.memory.enabled:
                ctx = self.memory.get_context(user_text, system_prompt=self.system_prompt)
                outgoing_messages = ctx.context_turns
                outgoing_system = (
                    f"{self.system_prompt}\n\n[Memory Summary]\n{ctx.system_extra}"
                    if ctx.system_extra
                    else self.system_prompt
                )
            else:
                outgoing_messages = self.messages
                outgoing_system = self.system_prompt

            async for chunk in self.provider.stream_chat(outgoing_messages, outgoing_system):
                if not chunk:
                    continue
                self._stream_buffer.append(chunk)
                self._render_streaming_line()
                self.query_one("#chat-pane", SelectableRichLog).scroll_end(animate=False)

            full_response = "".join(self._stream_buffer)
            self.messages.append({"role": "assistant", "content": full_response})
            self._append_assistant_message(full_response)

            if self.memory is not None and self.memory.enabled:
                self.memory.add_turn("user", user_text)
                self.memory.add_turn("assistant", full_response)
                await self.memory.maybe_summarize(self._summarize_via_provider)
        except Exception as exc:  # noqa: BLE001
            log = self.query_one("#chat-pane", SelectableRichLog)
            err = Text()
            err.append("error › ", style="bold #f87171")
            err.append(str(exc), style="#f87171")
            log.write(err)
            log.write("")
        finally:
            self._refresh_counter()
            self._set_streaming_ui(False)
