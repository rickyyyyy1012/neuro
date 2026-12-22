"""Main neuro-chat Textual application."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
import re
import time
import tomllib
from typing import Any
import uuid

import tomli_w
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
from core.config import DEFAULT_CONFIG_PATH, AppConfig, load_config
from core.history import ChatHistory, migrate_legacy_recent, write_recent_buffer
from core.memory import MemoryStore
from core.telemetry import today_ok_count
from providers.base import LLMProvider
from ui.history import HistoryResult, HistoryScreen
from ui.settings import SettingsScreen
from ui.theme import THEMES, get_icons, next_theme_name, resolve_theme_name
from ui.widgets import Entry, Palette, render_entry

__all__ = ["ChatApp", "PasteInput", "DAILY_REQUEST_LIMIT"]

DAILY_REQUEST_LIMIT = 500
SPINNER_INTERVAL = 0.08
CURSOR_INTERVAL = 0.5
REPLY_QUOTE_CHARS = 60  # how much of a replied-to Discord message is shown
_REACTION = re.compile(r'\[(.+? reacted \S+) to your message: "(.*)"\]')  # built by discord_bot.bot
KEY_HINTS = "F6 orb  ·  F1 settings  ·  F2 copy  ·  F3 theme  ·  F4 history  ·  ^N/^L new chat  ·  ^Q quit"
ORB_BANNER = "Orb open — chat here goes through the orb  ·  close the orb to return"
ORB_ERROR_TEXT = {
    "busy": "neuro is still answering the last message — try again in a moment.",
    "GeminiRateLimitError": "Rate limited by Gemini — try again in a bit.",
    "MissingAPIKeyError": "No Gemini key set up yet.",
}

# Returns an async context manager yielding the Electron process. Called with
# ``attach=(port, token)`` when a companion service is already running, else without arguments.
OrbSessionFactory = Callable[..., Any]
# Joins a running companion service: core.service_link.AttachedService (``info``, ``link``) or None.
ServiceConnector = Callable[[], Awaitable[Any]]


def _default_orb_session(attach: tuple[int, str] | None = None) -> Any:
    from core.orb_launcher import OrbSession

    return OrbSession(attach=attach)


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
    data: dict[str, object] = {}
    if path.exists():
        with path.open("rb") as f:
            data = tomllib.load(f)
    ui = data.get("ui")
    ui = dict(ui) if isinstance(ui, dict) else {}
    ui["theme"] = theme_name
    data["ui"] = ui
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        tomli_w.dump(data, f)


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
        Binding("f6", "pop_out", "Orb"),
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
        orb_session_factory: OrbSessionFactory | None = None,
        service_connector: ServiceConnector | None = None,
    ) -> None:
        super().__init__()
        self._orb_session_factory = orb_session_factory or _default_orb_session
        self._orb_worker: Worker[None] | None = None
        self.orb_open: bool = False
        # Phase 5 unified chat: while the orb is open, sends go over this link (an
        # core.orb_launcher.OrbLink) and the orb server is the only writer of history/memory.
        self._orb_link: Any | None = None
        self._orb_link_failed = False
        # Service mode (Phase 7a): attached to an always-on companion service, orb open or not.
        # None = local mode, and always None without a connector.
        self._service_connector = service_connector
        self._service: Any | None = None
        self._service_worker: Worker[None] | None = None
        self._orb_pending: str | None = None  # request_id of the terminal message in flight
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
            yield Static(id="brand")
            yield Static(id="chat-title")
            yield Static(id="header-fill")
            yield Static(id="theme-status")
        yield TranscriptLog(id="chat-pane", wrap=True, markup=False, highlight=False, min_width=20)
        yield Static(id="stream-view")
        yield Static(id="activity")
        yield Static(ORB_BANNER, id="orb-banner")
        with Horizontal(id="input-box"):
            yield Static(self.icons.user_marker, id="prompt-marker")
            yield PasteInput(placeholder="Message neuro-chat…", id="chat-input")
        with Horizontal(id="status-bar"):
            yield Static(id="model-status")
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
        self.query_one("#orb-banner", Static).display = False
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
        return f"Requests today: {self.request_count} / {DAILY_REQUEST_LIMIT}"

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
        self.request_count = today_ok_count(self.config.paths.requests_log)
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
        if self.orb_open or self._service is not None:
            self._submit_via_orb(event.input, text)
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

    def _build_request(self, user_text: str) -> tuple[list[dict[str, str]], str]:
        """Assemble outgoing messages and system instruction (memory folded in)."""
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

            if self._memory_enabled() and full_response:
                assert self.memory is not None
                self.memory.add_turn("user", user_text)
                self.memory.add_turn("assistant", full_response)
                await self.memory.maybe_summarize(self._summarize_via_provider)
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
        except OSError as exc:
            self.notify(f"Theme not saved: {exc}", severity="warning", timeout=3)
        self.notify(f"Theme: {name}", timeout=1.5)

    def action_open_history(self) -> None:
        if isinstance(self.screen, (SettingsScreen, HistoryScreen)) or self._orb_blocks("switch chats"):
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
            ),
            self._apply_history_result,
        )

    def _orb_blocks(self, what: str) -> bool:
        """While the orb is open the server owns history and [orb] config: no local writes."""
        if self.orb_open:
            self.notify(f"Close the orb first to {what}", timeout=2)
            return True
        return False

    def action_new_chat(self) -> None:
        if isinstance(self.screen, (SettingsScreen, HistoryScreen)) or self._orb_blocks("start a new chat"):
            return
        if self.is_streaming:
            self.notify("Streaming in progress", severity="warning", timeout=2)
            return
        self._new_chat()

    def action_open_settings(self) -> None:
        if self.is_streaming or isinstance(self.screen, (SettingsScreen, HistoryScreen)):
            return
        if self._orb_blocks("open settings"):
            return
        self.push_screen(
            SettingsScreen(config=self.config, config_path=self.config_path),
            self._apply_settings,
        )

    # ---------------------------------------------------------------- orb (F6)

    def action_pop_out(self) -> None:
        """F6: open the desktop orb. The terminal stays usable; its chats go through the orb."""
        if self.orb_open or isinstance(self.screen, (SettingsScreen, HistoryScreen)):
            return
        if self.is_streaming:
            self.notify("Still responding…", timeout=2)
            return
        self._set_orb_open(True)
        self._orb_worker = self._run_orb()

    def _set_orb_open(self, active: bool) -> None:
        self.orb_open = active
        self.query_one("#orb-banner", Static).display = active
        self.query_one("#input-box").set_class(active, "-orb")
        if not active:
            self.query_one("#chat-input", PasteInput).focus()

    @work(exclusive=True, group="orb")
    async def _run_orb(self) -> None:
        from core.orb_launcher import OrbLaunchError

        reader: asyncio.Task[None] | None = None
        self._orb_link_failed = False
        try:
            # Also covers a service that was started after this terminal.
            await self._attach_service()
            service = self._service
            if service is not None:
                session = self._orb_session_factory(attach=(service.info.port, service.info.token))
            else:
                session = self._orb_session_factory()
            async with session as electron:
                link = service.link if service is not None else getattr(session, "link", None)
                if service is not None:
                    self._orb_link = link  # already read by _read_service
                elif link is None:
                    self._orb_link_failed = True
                    reason = getattr(session, "link_error", None)
                    detail = f" ({reason})" if reason else ""
                    self._add_entry(
                        "error", f"Orb chat link unavailable{detail} — close the orb to chat here."
                    )
                else:
                    self._orb_link = link
                    reader = asyncio.create_task(self._read_orb_link(link))
                    await self._announce_active_chat(link)
                try:
                    await electron.wait()
                finally:
                    self._orb_link = None
                    if reader is not None:
                        reader.cancel()
                        await asyncio.gather(reader, return_exceptions=True)
        except OrbLaunchError as exc:
            self._add_entry("error", f"Orb failed to start: {exc}")
        except Exception as exc:  # noqa: BLE001
            self._add_entry("error", f"Orb error: {exc or exc.__class__.__name__}")
        finally:
            self._orb_link = None
            attached = self._service is not None  # the service outlives the orb: chats go on over it
            if self._orb_pending is not None and not attached:
                self._orb_request_failed(self._orb_pending, "The orb closed before replying.")
            self._set_orb_open(False)
            self._refresh_counter()  # the orb's turns are logged to the same telemetry file
            self._reload_orb_settings()
            if not attached:
                self._reload_chat_after_orb()

    # ------------------------------------------------- service mode (Phase 7a)

    async def _attach_service(self) -> bool:
        """Join the always-on companion service if one is running; otherwise stay local."""
        if self._service is not None:
            return True
        if self._service_connector is None:
            return False
        try:
            service = await self._service_connector()
        except Exception:  # noqa: BLE001 - no service is the normal case
            service = None
        if service is None:
            return False
        if self._service is not None:  # startup and F6 attached at the same time
            await service.link.close()
            return True
        self._service = service
        self._refresh_service_status()
        self._service_worker = self._read_service(service)
        await self._announce_active_chat(service.link)
        return True

    @work(group="service")
    async def _read_service(self, service: Any) -> None:
        """Render the service's events until its socket closes, then fall back to local mode."""
        try:
            await self._read_orb_link(service.link, "Lost the connection to the companion service.")
        finally:
            self._service = None
            await service.link.close()
        self._refresh_service_status()
        self.notify("Companion service stopped — chatting locally", severity="warning", timeout=4)
        if not self.orb_open:
            self._reload_chat_after_orb()

    def _announce_chat_switch(self) -> None:
        if self._service is not None:
            self.run_worker(self._announce_active_chat(self._service.link), group="service-announce")

    # ------------------------------------------------- unified chat (Phase 5)

    def _submit_via_orb(self, chat_input: Input, text: str) -> None:
        """Enter while the orb is open: the orb server runs the turn (single writer)."""
        link = self._orb_link
        if link is None and self._service is not None:
            link = self._service.link
        if link is None or getattr(link, "closed", False):
            if self._orb_link_failed or link is not None:
                self.notify("Orb chat link is down — close the orb to chat here", severity="warning", timeout=3)
            else:
                self.notify("The orb is still starting…", timeout=2)
            return
        chat_input.value = ""
        self._add_entry("user", text)
        self.messages.append({"role": "user", "content": text})
        request_id = uuid.uuid4().hex
        self._orb_pending = request_id
        self._set_streaming(True)  # "Thinking…" spinner until the reply arrives over the WS
        self._send_via_orb(link, text, request_id)

    async def _announce_active_chat(self, link: Any) -> None:
        """Spoken (STT) turns land in the chat the terminal is showing."""
        announce = getattr(link, "set_active_chat", None)
        if announce is None:
            return
        try:
            await announce(self.chat_id)
        except Exception:  # noqa: BLE001 - voice falls back to the Companion chat
            pass

    @work(group="orb-send")
    async def _send_via_orb(self, link: Any, text: str, request_id: str) -> None:
        try:
            sent = await link.send_chat(text, chat_id=self.chat_id, request_id=request_id)
        except Exception:  # noqa: BLE001
            sent = False
        if not sent:
            self._orb_request_failed(request_id, "Could not reach the orb.")

    def _orb_request_failed(self, request_id: str, message: str) -> None:
        if self._orb_pending != request_id:
            return
        self._orb_pending = None
        if self.is_streaming:
            self._set_streaming(False)
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()
        self._add_entry("error", message)
        self.query_one("#chat-pane", TranscriptLog).scroll_end(animate=False)

    async def _read_orb_link(self, link: Any, lost: str = "Lost the connection to the orb.") -> None:
        try:
            async for event in link.events():
                self._on_orb_event(event)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a dropped socket ends the reader
            pass
        if self._orb_pending is not None:
            self._orb_request_failed(self._orb_pending, lost)

    def _on_orb_event(self, event: dict[str, Any]) -> None:
        """Render a server event: replies to any client, proactive turns, errors for us."""
        kind = event.get("type")
        if kind == "error":
            request_id = event.get("request_id")
            code = str(event.get("error") or "error")
            detail = str(event.get("detail") or "")
            if request_id and request_id == self._orb_pending:
                self._orb_request_failed(request_id, ORB_ERROR_TEXT.get(code, f"Orb error: {code}"))
            elif event.get("input_source") == "voice":
                self._add_entry("error", f"Voice turn failed: {ORB_ERROR_TEXT.get(code) or detail or code}")
            return
        if kind == "voice_transcript":
            # A spoken turn: show what was heard; the reply follows as a normal "reply".
            heard = str(event.get("text") or "").strip()
            if heard:
                user_text = f"[voice] {heard}"
                self._add_entry("user", user_text)
                self.messages.append({"role": "user", "content": user_text})
                self.query_one("#chat-pane", TranscriptLog).scroll_end(animate=False)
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
        if kind == "reply" and request_id and request_id == self._orb_pending:
            self._orb_pending = None
            self._set_streaming(False)
            self._refresh_chat_title()  # the server titles a new chat from its first message
        elif kind == "reply" and event.get("input_source") in (
            "voice", "discord", "discord-reaction", "discord-voice"
        ):
            pass  # already shown from "voice_transcript" / "user_message"
        elif kind == "reply":
            # The orb's screenshot button, or the Discord bot's /watch: show what was sent too.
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

    def _reload_chat_after_orb(self) -> None:
        """Back to the local path: re-read the active chat (the orb server wrote to it) and
        rescope memory's recent buffer to it."""
        if self.history is None or self.chat_id is None:
            return
        try:
            if self.history.exists(self.chat_id):
                self._show_chat(self.history.load_messages(self.chat_id))
        except (OSError, ValueError) as exc:
            self.notify(f"Could not reload chat: {exc}", severity="warning", timeout=3)

    def _reload_orb_settings(self) -> None:
        """The orb's settings panel writes [orb] to config.toml while the orb is open.

        Pick that up so a later F1 save (which writes the whole config) does not revert it.
        """
        try:
            if self.config_path.exists():
                self.config.orb = load_config(self.config_path).orb
        except (OSError, ValueError):
            pass

    async def action_quit(self) -> None:
        """Ctrl+Q: close the orb (Electron, and the server F6 started), leave the service, quit.

        An always-on companion service is only disconnected from, never stopped.
        """
        for worker in (self._orb_worker, self._service_worker):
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
            migrate_legacy_recent(self.history, self.memory.recent_path)
        chat_id = self.history.last_chat_id()
        if chat_id is None:
            self._new_chat()
        else:
            self._open_chat(chat_id)

    def _record(self, role: str, content: str) -> None:
        if self.history is None or self.chat_id is None:
            return
        try:
            if not self.history.exists(self.chat_id):
                # The active chat was deleted elsewhere; start a fresh file for it.
                self.chat_id = self.history.create_chat()
                self.history.set_last_chat_id(self.chat_id)
            self.history.append(self.chat_id, role, content)
        except OSError as exc:
            self.notify(f"History not saved: {exc}", severity="warning", timeout=3)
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
        write_recent_buffer(self.memory.recent_path, self.messages, self.memory.recent_buffer_size)

    def _drop_if_empty(self, chat_id: str | None) -> None:
        """Delete an abandoned chat that never got a message, so history stays tidy."""
        assert self.history is not None
        if chat_id and self.history.exists(chat_id) and self.history.get_chat(chat_id).message_count == 0:
            self.history.delete_chat(chat_id)

    def _open_chat(self, chat_id: str) -> None:
        assert self.history is not None
        if chat_id != self.chat_id:
            self._drop_if_empty(self.chat_id)
        self.chat_id = chat_id
        self.history.set_last_chat_id(chat_id)
        self._show_chat(self.history.load_messages(chat_id))
        self._announce_chat_switch()

    def _new_chat(self) -> None:
        if self.history is None:
            self._show_chat([])
            return
        self._drop_if_empty(self.chat_id)
        self.chat_id = self.history.create_chat()
        self.history.set_last_chat_id(self.chat_id)
        self._show_chat([])
        self._announce_chat_switch()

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
            fallback = self.history.last_chat_id()
            if fallback is not None:
                self._open_chat(fallback)
            else:
                self._new_chat()
        else:
            self._refresh_chat_title()  # it may have been renamed

    def _refresh_chat_title(self) -> None:
        title = ""
        if self.history is not None and self.chat_id and self.history.exists(self.chat_id):
            title = self.history.get_chat(self.chat_id).title
        self.query_one("#chat-title", Static).update(f"{self.icons.separator} {title}" if title else "")

    # -------------------------------------------------------------- hot reload

    def _apply_settings(self, updated: AppConfig | None) -> None:
        """Apply saved settings live; provider/embedding_model need a restart."""
        if updated is None:
            # Cancelled: make sure any live theme preview is reverted.
            self.theme = resolve_theme_name(self.config.ui.theme)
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
        update_provider = getattr(self.provider, "update_config", None)
        if callable(update_provider):
            update_provider(updated)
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
            self._preload_memory()

    @work(thread=True, exclusive=True, group="memory-preload")
    def _preload_memory(self) -> None:
        """Load the embedding model off the event loop after enabling memory live."""
        if self.memory is not None:
            try:
                self.memory.preload()
            except Exception as exc:  # noqa: BLE001
                self.call_from_thread(
                    self.notify, f"Memory preload failed: {exc}", severity="error", timeout=4
                )

