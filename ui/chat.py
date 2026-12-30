"""Main neuro-chat Textual application."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
import re
import time
from typing import Any
import uuid

from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.containers import Horizontal
from textual.theme import Theme
from textual.timer import Timer
from textual.selection import Selection
from textual.widgets import Input, RichLog, Static
from textual.worker import Worker, WorkerCancelled, WorkerFailed

from core.clipboard import get_clipboard, set_clipboard
from core.config import DEFAULT_CONFIG_PATH, AppConfig, _read_toml, load_config, write_toml
from core.files import while_in_use
from core.history import ChatHistory, migrate_legacy_recent, parse_ts, write_recent_buffer
from core.memory import MemoryStore
from core.persona import roleplay_block
from core.quota import daily_limit
from core.telemetry import requests_today
from providers.base import LLMProvider
from ui.history import HistoryResult, HistoryScreen, chat_problem
from ui.settings import SettingsScreen
from ui.theme import THEMES, get_icons, next_theme_name, resolve_theme_name
from ui.widgets import Entry, Palette, render_entry

__all__ = ["ChatApp", "PasteInput"]

SPINNER_INTERVAL = 0.08
CURSOR_INTERVAL = 0.5
SERVICE_LOST = "Lost the connection to the companion service."
REPLY_QUOTE_CHARS = 60  # how much of a replied-to Discord message is shown
_REACTION = re.compile(r'\[(.+? reacted \S+) to your message: "(.*)"\]')  # built by discord_bot.bridge
KEY_HINTS = "F1 settings  ·  F2 copy  ·  F3 theme  ·  F4 history  ·  ^N/^L new chat  ·  ^Q quit"
SERVICE_ERROR_TEXT = {
    "busy": "neuro is still answering the last message — try again in a moment.",
    "timeout": "neuro took too long to answer, so she stopped — try again.",
    "GeminiRateLimitError": "Rate limited by Gemini — try again in a bit.",
    "GeminiBlockedError": "Gemini's filters stopped that one — try putting it another way.",
    "PromptBudgetExceeded": "That is too much text at once — try a shorter message.",
    "MissingAPIKeyError": "No Gemini key set up yet.",
}

# Joins a running companion service: core.service_link.AttachedService (``info``, ``link``) or None.
ServiceConnector = Callable[[], Awaitable[Any]]


def _reply_context(reply_to: Any) -> str:
    """`` (replying to NAME: "...")`` for a Discord reply, on one line; empty if it is not one."""
    if not isinstance(reply_to, dict):
        return ""
    quote = " ".join(str(reply_to.get("content") or "").split())
    if len(quote) > REPLY_QUOTE_CHARS:
        quote = quote[:REPLY_QUOTE_CHARS] + "..."
    return f' (replying to {reply_to.get("author_name") or "unknown"}: "{quote}")'


def _reaction_line(text: str) -> str:
    """The bot's ``[NAME reacted EMOJI to your message: "..."]`` as a line for the terminal."""
    match = _REACTION.fullmatch(" ".join(text.split()))
    if match is None:
        return f"[discord reaction] {text}"
    who, quote = match.groups()
    if len(quote) > REPLY_QUOTE_CHARS:
        quote = quote[:REPLY_QUOTE_CHARS] + "..."
    return f'[discord reaction] {who} to "{quote}"'


def persist_ui_theme(path: Path, theme_name: str) -> None:
    """Read-modify-write only ``[ui] theme`` in config.toml, preserving everything else."""
    data: dict[str, object] = _read_toml(path)
    ui = data.get("ui")
    ui = dict(ui) if isinstance(ui, dict) else {}
    ui["theme"] = theme_name
    data["ui"] = ui
    write_toml(path, data)


class TranscriptLog(RichLog):
    """Append-only transcript with text selection and right-click copy."""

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
    """Input whose Ctrl+V / right-click paste reads the system clipboard."""

    def action_paste(self) -> None:
        self._paste_from_clipboard()

    def on_click(self, event: events.Click) -> None:
        if event.button in (2, 3):
            self._paste_from_clipboard()
            event.stop()

    def _paste_from_clipboard(self) -> None:
        text = get_clipboard(self.app)
        if not text:
            return
        # Single-line input: collapse newlines so a multi-line paste stays usable.
        text = " ".join(text.splitlines())
        start, end = sorted(self.selection)
        self.replace(text, start, end)


class ChatApp(App[None]):
    """Coding-agent-style chat TUI: transcript, streaming reply, bordered input, status footer."""

    CSS_PATH = "neuro.tcss"
    TITLE = "neuro-chat"

    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", priority=True),
        Binding("ctrl+c", "copy_selection", "Copy", priority=True, show=False),
        Binding("f1", "open_settings", "Settings"),
        Binding("f2", "copy_last_response", "Copy reply"),
        Binding("f3", "cycle_theme", "Theme"),
        Binding("f4", "open_history", "History"),
        Binding("ctrl+n", "new_chat", "New chat"),
        Binding("ctrl+l", "new_chat", "New chat"),  # "clear chat" == start a fresh chat
    ]

    def __init__(
        self,
        provider: LLMProvider,
        system_prompt: str | None = None,
        app_title: str | None = None,
        model_label: str | None = None,
        memory: MemoryStore | None = None,
        config: AppConfig | None = None,
        config_path: Path | str | None = None,
        history: ChatHistory | None = None,
        service_connector: ServiceConnector | None = None,
    ) -> None:
        super().__init__()
        # Service mode: attached to an always-on companion service, which runs the turns and is then the
        # only writer of history and memory. None = local mode, and always None without a connector.
        self._service_connector = service_connector
        self._service: Any | None = None
        self._service_worker: Worker[None] | None = None
        self._pending_request: str | None = None  # request_id of the terminal message in flight
        self._pending_text = ""  # what it says
        self._pending_since = datetime.now(timezone.utc)  # when it was sent
        self.provider = provider
        self.config = config if config is not None else AppConfig()
        self.config_path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
        self.system_prompt = (
            system_prompt if system_prompt is not None else self.config.personality.system_prompt
        )
        self.app_title = app_title or self.config.app.name or "neuro-chat"
        self.model_label = model_label or self.config.model.default or provider.name
        self.memory = memory
        self.history = history
        self.chat_id: str | None = None
        self.icons = get_icons(self.config.ui.icon_set)

        self.messages: list[dict[str, str]] = []
        self.transcript: list[Entry] = []
        self.last_response: str = ""
        self.request_count: int = 0
        self.is_streaming: bool = False

        self._stream_buffer: list[str] = []
        self._first_token_seen = False
        self._stream_started_at = 0.0
        self._spinner_index = 0
        self._cursor_visible = True
        self._spinner_timer: Timer | None = None
        self._cursor_timer: Timer | None = None
        self._resize_timer: Timer | None = None

        for theme in THEMES:
            self.register_theme(theme)
        self.theme = resolve_theme_name(self.config.ui.theme)

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        with Horizontal(id="header"):
            # markup=False wherever the text is not ours: "[/b]" in a chat's title is a MarkupError otherwise
            yield Static(id="brand", markup=False)
            yield Static(id="chat-title", markup=False)
            yield Static(id="header-fill")
            yield Static(id="theme-status")
        yield TranscriptLog(id="chat-pane", wrap=True, markup=False, highlight=False, min_width=20)
        yield Static(id="stream-view")
        yield Static(id="activity")
        with Horizontal(id="input-box"):
            yield Static(self.icons.user_marker, id="prompt-marker")
            yield PasteInput(placeholder="Message neuro-chat…", id="chat-input")
        with Horizontal(id="status-bar"):
            yield Static(id="model-status", markup=False)
            yield Static(self.icons.separator, classes="sep")
            yield Static(self._format_memory_status(), id="memory-status")
            yield Static(self.icons.separator, classes="sep")
            yield Static(id="request-counter")
            yield Static(self.icons.separator, id="service-sep", classes="sep")
            yield Static("Service: attached", id="service-status")
        yield Static(KEY_HINTS, id="key-hints")

    def on_mount(self) -> None:
        self.title = self.app_title
        self._spinner_timer = self.set_interval(SPINNER_INTERVAL, self._tick_spinner, pause=True)
        self._cursor_timer = self.set_interval(CURSOR_INTERVAL, self._tick_cursor, pause=True)
        self.theme_changed_signal.subscribe(self, self._on_theme_changed)
        self.query_one("#stream-view", Static).display = False
        self._refresh_header()
        self._refresh_model_status()
        self._refresh_counter(initial=True)
        self._refresh_service_status()
        self._start_history()
        self.query_one("#chat-input", PasteInput).focus()
        self.run_worker(self._attach_service(), group="service-attach")

    # ----------------------------------------------------------------- helpers

    @property
    def palette(self) -> Palette:
        return Palette.from_theme(self.current_theme)

    def _banner_text(self) -> str:
        return (
            f"Welcome to {self.app_title}\n"
            "Type a message and press Enter.  F1 settings, F3 theme, F4 chat history."
        )

    def _memory_enabled(self) -> bool:
        return bool(self.memory is not None and self.memory.enabled)

    def _format_memory_status(self) -> str:
        return f"Memory: {'on' if self._memory_enabled() else 'off'}"

    def _format_counter(self) -> str:
        return f"Requests today: {self.request_count} / {daily_limit(self.config)}"

    def _refresh_header(self) -> None:
        self.query_one("#brand", Static).update(f"{self.icons.brand} {self.app_title}")
        self.query_one("#theme-status", Static).update(self.theme)

    def _refresh_model_status(self) -> None:
        label = self.model_label
        if self.provider.name == "fake":
            label = f"{label} (fake provider)"
        self.query_one("#model-status", Static).update(label)

    def _refresh_memory_status(self) -> None:
        widget = self.query_one("#memory-status", Static)
        widget.update(self._format_memory_status())
        widget.set_class(self._memory_enabled(), "-on")

    def _refresh_service_status(self) -> None:
        attached = self._service is not None
        self.query_one("#service-sep", Static).display = attached
        self.query_one("#service-status", Static).display = attached

    def _refresh_counter(self, *, initial: bool = False) -> None:
        previous = self.request_count
        self.request_count = requests_today(self.config.paths.requests_log)
        counter = self.query_one("#request-counter", Static)
        counter.update(self._format_counter())
        if not initial and self.request_count != previous:
            counter.add_class("-bump")
            self.set_timer(0.8, lambda: counter.remove_class("-bump"))

    # -------------------------------------------------------------- transcript

    def _write_entry(self, entry: Entry) -> None:
        log = self.query_one("#chat-pane", TranscriptLog)
        log.write(render_entry(entry, self.palette, self.icons), expand=True)
        log.write("")

    def _add_entry(self, kind: str, text: str) -> None:
        entry = Entry(kind=kind, text=text)  # type: ignore[arg-type]
        self.transcript.append(entry)
        self._write_entry(entry)

    def _rerender_transcript(self) -> None:
        try:
            log = self.query_one("#chat-pane", TranscriptLog)
        except NoMatches:
            return  # the debounced resize timer fired while the app was shutting down
        log.clear()
        for entry in self.transcript:
            self._write_entry(entry)
        if self.is_streaming:
            self._render_stream_view()

    def _on_theme_changed(self, _theme: Theme) -> None:
        self._refresh_header()
        self._rerender_transcript()

    def on_resize(self) -> None:
        # RichLog does not re-wrap old content; re-render once the resize settles.
        if self._resize_timer is not None:
            self._resize_timer.stop()
        self._resize_timer = self.set_timer(0.15, self._rerender_transcript)

    # -------------------------------------------------------------- animation

    def _tick_spinner(self) -> None:
        self._spinner_index = (self._spinner_index + 1) % len(self.icons.spinner_frames)
        self._render_activity()

    def _tick_cursor(self) -> None:
        self._cursor_visible = not self._cursor_visible
        self._render_stream_view()
        self._render_activity()

    def _render_activity(self) -> None:
        activity = self.query_one("#activity", Static)
        if not self.is_streaming:
            activity.update("")
            return
        elapsed = time.monotonic() - self._stream_started_at
        if not self._first_token_seen:
            frame = self.icons.spinner_frames[self._spinner_index]
            activity.update(f"{frame} Thinking…  {elapsed:.1f}s")
        else:
            activity.update(f"  Responding…  {elapsed:.1f}s")

    def _render_stream_view(self) -> None:
        view = self.query_one("#stream-view", Static)
        if not self.is_streaming or not self._first_token_seen:
            return
        cursor = self.icons.cursor if self._cursor_visible else " "
        entry = Entry(kind="assistant", text="".join(self._stream_buffer))
        view.update(render_entry(entry, self.palette, self.icons, cursor=cursor))

    def _set_streaming(self, active: bool) -> None:
        self.is_streaming = active
        assert self._spinner_timer is not None and self._cursor_timer is not None
        self.query_one("#input-box").set_class(active, "-busy")
        view = self.query_one("#stream-view", Static)
        if active:
            self._stream_buffer = []
            self._first_token_seen = False
            self._stream_started_at = time.monotonic()
            self._spinner_index = 0
            self._cursor_visible = True
            self._spinner_timer.resume()
        else:
            self._spinner_timer.pause()
            self._cursor_timer.pause()
            view.update("")
            view.display = False
        self._render_activity()

    def _on_first_token(self) -> None:
        self._first_token_seen = True
        assert self._spinner_timer is not None and self._cursor_timer is not None
        self._spinner_timer.pause()
        self._cursor_timer.resume()
        self.query_one("#stream-view", Static).display = True

    # --------------------------------------------------------------- chatting

    @on(Input.Submitted, "#chat-input")
    def _on_chat_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        if self.is_streaming:
            self.notify("Still responding…", timeout=2)
            return
        if self._service is not None:
            self._submit_via_service(self._service.link, event.input, text)
            return
        event.input.value = ""
        self._add_entry("user", text)
        self.messages.append({"role": "user", "content": text})
        # The user turn is written to the history file together with the reply, only on
        # success, so a failed request never leaves a dangling user message on disk.
        self._set_streaming(True)
        self._stream_response(text)

    async def _summarize_via_provider(self, prompt: str) -> str:
        parts: list[str] = []
        async for chunk in self.provider.stream_chat(
            [{"role": "user", "content": prompt}],
            system="You summarize conversations concisely and accurately.",
        ):
            parts.append(chunk)
        return "".join(parts)

    def _scenario(self) -> str | None:
        """The open chat's scenario if it is a roleplay (Discord ``/rp``), else None."""
        if self.history is None or self.chat_id is None:
            return None
        chat_id = self.chat_id
        return while_in_use(lambda: self.history.roleplay_scenario(chat_id))  # an OSError must not make it a normal chat

    def _build_request(self, user_text: str) -> tuple[list[dict[str, str]], str]:
        """Assemble outgoing messages and system instruction (memory folded in, except in a roleplay)."""
        scenario = self._scenario()
        if scenario is not None:
            recent = self.messages[-self.config.memory.recent_buffer_size:]
            return list(recent), f"{self.system_prompt}\n\n{roleplay_block(scenario)}"
        if self._memory_enabled():
            assert self.memory is not None
            ctx = self.memory.get_context(user_text, system_prompt=self.system_prompt)
            system = (
                f"{self.system_prompt}\n\n[Memory Summary]\n{ctx.system_extra}"
                if ctx.system_extra
                else self.system_prompt
            )
            return list(ctx.context_turns), system
        return list(self.messages), self.system_prompt

    @work(exclusive=True, group="chat")
    async def _stream_response(self, user_text: str) -> None:
        log = self.query_one("#chat-pane", TranscriptLog)
        try:
            remembers = self._memory_enabled() and self._scenario() is None  # once: after the reply the file may be in use
            if remembers:
                assert self.memory is not None
                # Still loading, or not loaded at all if the service was there until now.
                await asyncio.to_thread(self.memory.preload)
            outgoing, system = self._build_request(user_text)
            async for chunk in self.provider.stream_chat(outgoing, system):
                if not chunk:
                    continue
                if not self._first_token_seen:
                    self._on_first_token()
                self._stream_buffer.append(chunk)
                self._render_stream_view()
                log.scroll_end(animate=False)

            full_response = "".join(self._stream_buffer)
            self._set_streaming(False)
            if full_response:
                self.messages.append({"role": "assistant", "content": full_response})
                self.last_response = full_response
                self._add_entry("assistant", full_response)
                self._record("user", user_text)
                self._record("assistant", full_response)
            else:
                self.messages.pop()
                self._add_entry("info", "(empty response)")

            if remembers and full_response:
                assert self.memory is not None
                self.memory.add_turn("user", user_text)
                self.memory.add_turn("assistant", full_response)
                self._update_summary()
        except Exception as exc:  # noqa: BLE001
            if self.is_streaming:
                self._set_streaming(False)
                if self.messages and self.messages[-1]["role"] == "user":
                    self.messages.pop()
            self._add_entry("error", str(exc) or exc.__class__.__name__)
        finally:
            if self.is_streaming:
                self._set_streaming(False)
            self._refresh_counter()
            log.scroll_end(animate=False)

    @work(group="summary")  # not exclusive: this runs after every reply, and would end a summary that is being made
    async def _update_summary(self) -> None:
        """In a worker of its own: the next message can be sent meanwhile, and one of the two would be lost."""
        assert self.memory is not None
        try:
            await self.memory.maybe_summarize(self._summarize_via_provider)
        except Exception as exc:  # noqa: BLE001
            self._add_entry("error", str(exc) or exc.__class__.__name__)
        self._refresh_counter()

    # ---------------------------------------------------------------- actions

    def action_copy_selection(self) -> None:
        """Ctrl+C: copy the current selection if there is one; never quits."""
        text = self.screen.get_selected_text() or ""
        if not text and self.focused is not None:
            selected = getattr(self.focused, "selected_text", "")
            text = selected if isinstance(selected, str) else ""
        if text:
            set_clipboard(self, text)
            self.notify("Copied", timeout=2)

    def action_copy_last_response(self) -> None:
        if not self.last_response:
            self.notify("No assistant response yet", timeout=2)
            return
        if set_clipboard(self, self.last_response):
            self.notify("Copied", timeout=2)
        else:
            self.notify("Clipboard unavailable", severity="warning", timeout=3)

    def action_cycle_theme(self) -> None:
        if isinstance(self.screen, (SettingsScreen, HistoryScreen)):
            return
        name = next_theme_name(self.theme)
        self.theme = name
        self.config.ui.theme = name
        try:
            persist_ui_theme(self.config_path, name)
        except (OSError, ValueError) as exc:  # ValueError: config.toml has a typo. It is left as it is
            self.notify(f"Theme not saved: {exc}", severity="warning", timeout=3, markup=False)
        self.notify(f"Theme: {name}", timeout=1.5)

    def action_open_history(self) -> None:
        if isinstance(self.screen, (SettingsScreen, HistoryScreen)):
            return
        if self.history is None:
            self.notify("Chat history is not enabled", timeout=2)
            return
        self.push_screen(
            HistoryScreen(
                self.history,
                active_chat_id=self.chat_id,
                icons=self.icons,
                is_busy=lambda: self.is_streaming,
                link=lambda: self._service.link if self._service is not None else None,
            ),
            self._apply_history_result,
        )

    def action_new_chat(self) -> None:
        if isinstance(self.screen, (SettingsScreen, HistoryScreen)):
            return
        if self.is_streaming:
            self.notify("Streaming in progress", severity="warning", timeout=2)
            return
        self._new_chat()

    def action_open_settings(self) -> None:
        if self.is_streaming or isinstance(self.screen, (SettingsScreen, HistoryScreen)):
            return
        self.push_screen(
            SettingsScreen(config=self._saved_config(), config_path=self.config_path),
            self._apply_settings,
        )

    def _saved_config(self) -> AppConfig:
        """config.toml as it is now: the desktop app may have changed it since we loaded it. Our own copy if it cannot be used."""
        try:
            if self.config_path.stat().st_size:
                return load_config(self.config_path)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):  # missing, not TOML, or a value of the wrong kind
            pass
        return self.config

    # ----------------------------------------------------------- service mode

    async def _attach_service(self) -> None:
        """Join the always-on companion service if one is running; otherwise stay local."""
        service = None
        if self._service_connector is not None:
            try:
                service = await self._service_connector()
            except Exception:  # noqa: BLE001 - no service is the normal case
                pass
        if service is None:
            self._preload_memory()  # only now: the model takes a lot of RAM, and while attached nothing here uses it
            return
        self._service = service
        self._refresh_service_status()
        self._service_worker = self._read_service(service)

    @work(group="service")
    async def _read_service(self, service: Any) -> None:
        """Render the service's events until its socket closes, then fall back to local mode."""
        try:
            await self._read_link(service.link)
        finally:
            self._service = None
            await service.link.close()
        self._refresh_service_status()
        self.notify("Companion service stopped — chatting locally", severity="warning", timeout=4)
        if self._pending_request is not None:
            self._lost_while_answering(await service.still_runs())
        else:
            self._reload_chat()

    def _lost_while_answering(self, still_runs: bool) -> None:
        """The link ended before the answer to our message came. The chat's file says whether the message went with it."""
        text, self._pending_request = self._pending_text, None
        self._set_streaming(False)
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()
        shown = self._reload_chat()
        saved = self._what_was_saved(text)
        if saved and any(entry["role"] == "assistant" for entry in saved):
            return  # answered: both are on the screen now
        if saved:
            self._add_entry("error", f"{SERVICE_LOST} Your message is saved, but it has no answer.")
        elif saved is None:
            self._add_entry("error", f"{SERVICE_LOST} The chat cannot be read now, so your message may be lost.")
        elif still_runs:
            if shown:
                self._add_entry("user", text)
            self._add_entry("error", f"{SERVICE_LOST} It still runs, so the answer will be in this chat: restart the terminal to see it.")
        else:
            chat_input = self.query_one("#chat-input", PasteInput)
            if chat_input.value:  # the next message is being typed
                if shown:
                    self._add_entry("user", text)
                self._add_entry("error", f"{SERVICE_LOST} Your message was not answered.")
            else:
                chat_input.value = text
                chat_input.cursor_position = len(text)
                self._add_entry("error", f"{SERVICE_LOST} Your message is in the input box again.")
        self.query_one("#chat-pane", TranscriptLog).scroll_end(animate=False)

    def _what_was_saved(self, text: str) -> list[dict[str, str]] | None:
        """Our last message in the chat's file and what came after it; [] if it is not there, None if nobody knows.

        The service can have joined it with others that were sent right before or after it."""
        if self.history is None or self.chat_id is None:
            return []
        try:
            entries = while_in_use(lambda: self.history.load_entries(self.chat_id))
        except FileNotFoundError:
            return []
        except OSError:
            return None
        for n, entry in enumerate(entries):
            at = parse_ts(entry["ts"])
            if entry["role"] == "user" and at is not None and at >= self._pending_since and f"\n{text}\n" in f"\n{entry['content']}\n":
                return entries[n:]
        return []

    def _submit_via_service(self, link: Any, chat_input: Input, text: str) -> None:
        """Enter while attached: the service runs the turn (single writer)."""
        if link.closed:  # _read_service is about to fall back to local mode
            self.notify("Lost the companion service — press Enter again in a moment", severity="warning", timeout=3)
            return
        if self.history is not None and (self.chat_id is None or not self.history.exists(self.chat_id)):
            # The service would take a message for a chat that is gone into the main Discord chat.
            if not self._new_chat():
                return
            self.notify("That chat is gone, so your message starts a new one", severity="warning", timeout=5)
        chat_input.value = ""
        self._add_entry("user", text)
        self.messages.append({"role": "user", "content": text})
        request_id = uuid.uuid4().hex
        self._pending_request, self._pending_text, self._pending_since = request_id, text, datetime.now(timezone.utc)
        self._set_streaming(True)  # "Thinking…" spinner until the reply arrives over the WS
        self._send_via_service(link, text, request_id)

    @work(group="service-send")
    async def _send_via_service(self, link: Any, text: str, request_id: str) -> None:
        try:
            sent = await link.send_chat(text, chat_id=self.chat_id, request_id=request_id)
        except Exception:  # noqa: BLE001
            sent = False
        if not sent:
            await link.close()  # ends _read_service, which says so and gives the message back

    def _request_failed(self, request_id: str, message: str) -> None:
        if self._pending_request != request_id:
            return
        self._pending_request = None
        if self.is_streaming:
            self._set_streaming(False)
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()
        self._add_entry("error", message)
        self.query_one("#chat-pane", TranscriptLog).scroll_end(animate=False)

    async def _read_link(self, link: Any) -> None:
        try:
            async for event in link.events():
                try:
                    self._on_service_event(event)
                except Exception as exc:  # noqa: BLE001 - one event that cannot be shown is not a lost service
                    self.notify(f"A message could not be shown ({type(exc).__name__})", severity="warning", timeout=4)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a dropped socket ends the reader
            pass

    def _on_service_event(self, event: dict[str, Any]) -> None:
        """Render a server event: replies to any client, proactive turns, errors for us."""
        kind = event.get("type")
        if kind == "error":
            request_id = event.get("request_id")
            code = str(event.get("error") or "error")
            if request_id and request_id == self._pending_request:
                self._request_failed(request_id, SERVICE_ERROR_TEXT.get(code) or f"Companion error: {event.get('detail') or code}")
            return
        if kind == "user_message":
            # Typed on another client (Discord); its reply follows as a normal "reply".
            source = event.get("source") or "other"
            shown = f"[{'discord voice' if source == 'discord-voice' else source}]" + _reply_context(event.get("reply_to"))
            if event.get("has_image"):
                shown += " [image]"
            text = str(event.get("text") or "")
            speaker = event.get("speaker")
            if source in ("discord", "discord-voice") and isinstance(speaker, dict) and speaker.get("name"):
                text = f"{speaker['name']}: {text}" if text else str(speaker["name"])
            user_text = f"{shown} {text}".rstrip()
            if event.get("source") == "discord-reaction":
                user_text = _reaction_line(str(event.get("text") or ""))
            self._add_entry("user", user_text)
            self.messages.append({"role": "user", "content": user_text})
            self.query_one("#chat-pane", TranscriptLog).scroll_end(animate=False)
            return
        if kind not in ("reply", "proactive"):
            return
        reply = str(event.get("reply") or "")
        request_id = event.get("request_id")
        if kind == "reply" and request_id and request_id == self._pending_request:
            self._pending_request = None
            self._set_streaming(False)
            self._refresh_chat_title()  # the server titles a new chat from its first message
        elif kind == "reply" and event.get("input_source") in ("discord", "discord-reaction", "discord-voice"):
            pass  # already shown from "user_message"
        elif kind == "reply":
            # A screenshot, or the Discord bot's /watch: show what was sent too.
            user_text = str(event.get("user_text") or "")
            if event.get("has_image"):
                label = "watch" if event.get("input_source") == "watch" else "screenshot"
                user_text = f"[{label}] {user_text}".rstrip()
            if user_text:
                self._add_entry("user", user_text)
                self.messages.append({"role": "user", "content": user_text})
        if reply:
            self.messages.append({"role": "assistant", "content": reply})
            self.last_response = reply
            self._add_entry("assistant", reply)
        self._refresh_counter()
        self.query_one("#chat-pane", TranscriptLog).scroll_end(animate=False)

    def _reload_chat(self) -> bool:
        """Back to the local path: re-read the active chat (the service wrote to it) and
        rescope memory's recent buffer to it. False if the screen stays as it is. Errors at the end of it stay visible."""
        if self.history is None or self.chat_id is None or not self.history.exists(self.chat_id):
            return False
        try:
            messages = while_in_use(lambda: self.history.load_messages(self.chat_id))
        except (OSError, ValueError) as exc:
            self.notify(f"Could not reload chat: {exc}", severity="warning", timeout=3, markup=False)
            return False
        errors = []
        while self.transcript and self.transcript[-1].kind == "error":
            errors.append(self.transcript.pop().text)
        self._show_chat(messages)
        for error in reversed(errors):
            self._add_entry("error", error)
        return True

    async def action_quit(self) -> None:
        """Ctrl+Q: leave the companion service (it is only disconnected from, never stopped) and quit."""
        worker = self._service_worker
        if worker is not None and worker.is_running:
            worker.cancel()
            try:
                await worker.wait()
            except (WorkerCancelled, WorkerFailed):
                pass
        self.exit()

    # ------------------------------------------------------------ chat history

    def _start_history(self) -> None:
        """Resume the last chat (or start one). Without a ChatHistory, chats are ephemeral."""
        if self.history is None:
            self._show_chat([])
            return
        if self.memory is not None:
            try:
                migrate_legacy_recent(self.history, self.memory.recent_path)
            except OSError as exc:
                self.notify(f"Old messages not taken over: {exc}", severity="warning", timeout=3, markup=False)
        self._open_last_chat()
        if self.chat_id is None:  # not even a new one: there is a notice about it
            self._show_chat([])

    def _open_last_chat(self) -> None:
        """The chat that was used last, or a new one if there is none or it cannot be read now."""
        assert self.history is not None
        try:
            chat_id = while_in_use(self.history.last_chat_id)
        except OSError as exc:
            self.notify(chat_problem(exc), severity="warning", timeout=5)
            chat_id = None
        if chat_id is None or not self._open_chat(chat_id):
            self._new_chat()

    def _record(self, role: str, content: str) -> None:
        if self.history is None:
            return
        try:
            if self.chat_id is None or not self.history.exists(self.chat_id):
                # The active chat was deleted elsewhere, or could not be made; start a fresh file for it.
                self.chat_id = self.history.create_chat()
                self._remember_chat()
            self.history.append(self.chat_id, role, content)
        except OSError as exc:
            self.notify(f"History not saved: {exc}", severity="warning", timeout=3, markup=False)
        self._refresh_chat_title()

    def _show_chat(self, messages: list[dict[str, str]]) -> None:
        """Replace the conversation and transcript with ``messages``."""
        self.messages = [dict(m) for m in messages]
        self.last_response = next(
            (m["content"] for m in reversed(self.messages) if m["role"] == "assistant"), ""
        )
        self.transcript = []
        self.query_one("#chat-pane", TranscriptLog).clear()
        self._add_entry("banner", self._banner_text())
        for message in self.messages:
            self._add_entry(message["role"], message["content"])
        self._sync_recent_buffer()
        self._refresh_chat_title()
        self.query_one("#chat-pane", TranscriptLog).scroll_end(animate=False)

    def _sync_recent_buffer(self) -> None:
        """Scope memory's recent buffer to the active chat (summary + vectors stay global)."""
        if self.memory is None or self.history is None:
            return
        path, size = self.memory.recent_path, self.memory.recent_buffer_size
        try:
            while_in_use(lambda: write_recent_buffer(path, self.messages, size))
        except OSError as exc:
            self.notify(f"Recent messages not saved: {exc}", severity="warning", timeout=3, markup=False)

    def _drop_if_empty(self, chat_id: str | None) -> None:
        """Delete an abandoned chat that never got a message, so history stays tidy.

        Not a roleplay: its Discord thread is waiting for the first message."""
        assert self.history is not None
        try:
            if not chat_id or not self.history.exists(chat_id) or self.history.roleplay_scenario(chat_id) is not None:
                return
            if self.history.get_chat(chat_id).message_count:
                return
            if self._service is not None:  # it may be answering somebody else in there, and refuses then
                self._delete_via_service(self._service.link, chat_id)
            else:
                self.history.delete_chat(chat_id)
        except OSError:
            pass  # in use: an empty chat too many does no harm

    @work(group="service-send")
    async def _delete_via_service(self, link: Any, chat_id: str) -> None:
        await link.delete_chat(chat_id)

    def _remember_chat(self) -> None:
        """Note which chat the next start opens."""
        assert self.history is not None and self.chat_id is not None
        chat_id = self.chat_id
        try:
            while_in_use(lambda: self.history.set_last_chat_id(chat_id))
        except OSError:
            pass  # then it opens another one

    def _open_chat(self, chat_id: str) -> bool:
        """False, with a notice, if it cannot be read. Then the chat that was open stays."""
        assert self.history is not None
        try:
            messages = while_in_use(lambda: self.history.load_messages(chat_id))
        except OSError as exc:
            self.notify(chat_problem(exc), severity="warning", timeout=5)
            return False
        if chat_id != self.chat_id:
            self._drop_if_empty(self.chat_id)
        self.chat_id = chat_id
        self._remember_chat()
        self._show_chat(messages)
        return True

    def _new_chat(self) -> bool:
        """False, with a notice, if none could be made. Then the chat that was open stays."""
        if self.history is None:
            self._show_chat([])
            return True
        try:
            chat_id = self.history.create_chat()
        except OSError as exc:
            self.notify(f"No new chat: {exc}", severity="warning", timeout=5, markup=False)
            return False
        if chat_id != self.chat_id:  # one that was just deleted leaves its id free
            self._drop_if_empty(self.chat_id)
        self.chat_id = chat_id
        self._remember_chat()
        self._show_chat([])
        return True

    def _apply_history_result(self, result: HistoryResult | None) -> None:
        assert self.history is not None
        if result is not None and result.action == "new":
            self._new_chat()
        elif result is not None and result.action == "open" and result.chat_id:
            if result.chat_id != self.chat_id:
                self._open_chat(result.chat_id)
            else:
                self._refresh_chat_title()
        elif self.chat_id is not None and not self.history.exists(self.chat_id):
            # The active chat was deleted from the popup.
            self._open_last_chat()
        else:
            self._refresh_chat_title()  # it may have been renamed

    def _refresh_chat_title(self) -> None:
        title = ""
        if self.history is not None and self.chat_id and self.history.exists(self.chat_id):
            try:
                title = self.history.get_chat(self.chat_id).title
            except OSError:
                return  # in use: the old one stays until the next message
        self.query_one("#chat-title", Static).update(f"{self.icons.separator} {title}" if title else "")

    # -------------------------------------------------------------- hot reload

    def _apply_settings(self, updated: AppConfig | None) -> None:
        """Apply saved settings live; provider/embedding_model need a restart."""
        if updated is None:
            # Cancelled: make sure any live theme preview is reverted.
            self.theme = resolve_theme_name(self.config.ui.theme)
            self._update_provider()  # a new key is stored before config.toml is written, which may have failed
            return
        previous = self.config
        restart_needed = [
            label
            for label, changed in (
                ("provider", previous.app.provider != updated.app.provider),
                ("embedding_model", previous.memory.embedding_model != updated.memory.embedding_model),
            )
            if changed
        ]

        self.config = updated
        self.system_prompt = updated.personality.system_prompt
        self.model_label = updated.model.default or self.provider.name
        self._update_provider()
        self._reload_memory(updated)

        self.icons = get_icons(updated.ui.icon_set)
        self.query_one("#prompt-marker", Static).update(self.icons.user_marker)
        for sep in self.query(".sep").results(Static):
            sep.update(self.icons.separator)
        new_theme = resolve_theme_name(updated.ui.theme)
        if new_theme != self.theme:
            self.theme = new_theme  # re-renders via theme_changed_signal
        else:
            self._refresh_header()
            self._rerender_transcript()

        self._refresh_model_status()
        self._refresh_memory_status()
        message = "Settings saved"
        if restart_needed:
            message += f" — restart to apply {', '.join(restart_needed)}"
        if self._service is not None:
            message += " — restart the companion service for it to use them"
        self.notify(message, timeout=3)

    def _update_provider(self) -> None:
        update_config = getattr(self.provider, "update_config", None)
        if callable(update_config):
            update_config(self.config)

    def _reload_memory(self, updated: AppConfig) -> None:
        memory = self.memory
        if memory is None:
            return
        memory.config = updated
        memory.enabled = updated.memory.enabled
        memory.recent_buffer_size = updated.memory.recent_buffer_size
        memory.summarize_every_n_turns = updated.memory.summarize_every_n_turns
        memory.retrieval_top_k = updated.memory.retrieval_top_k
        memory.max_prompt_tokens = updated.model.max_prompt_tokens
        if memory.enabled and memory._conn is None:  # noqa: SLF001
            memory._init_db()  # noqa: SLF001
            if self._service is None:
                self._preload_memory()

    @work(thread=True, exclusive=True, group="memory-preload")
    def _preload_memory(self) -> None:
        """Load the embedding model off the event loop."""
        if self.memory is not None:
            try:
                self.memory.preload()
            except Exception as exc:  # noqa: BLE001
                self.call_from_thread(
                    self.notify, f"Memory preload failed: {exc}", severity="error", timeout=4, markup=False
                )

