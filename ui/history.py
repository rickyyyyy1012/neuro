"""Keyboard-only chat history popup (F4)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.content import Content
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from core.files import while_in_use
from core.history import ChatHistory, ChatInfo, is_chat_id
from ui.theme import Icons
from ui.widgets import fade_in_backdrop

HELP_TEXT = "↑↓ move · Enter open · N new · R rename · D delete · Esc close"
CHAT_GONE = "That chat is gone: it was deleted somewhere else."
CHAT_IN_USE = "Another program is using that chat's file right now. Try again in a moment."
SERVICE_PROBLEMS = {  # the error codes of core.service_link.TerminalLink
    "not_found": CHAT_GONE,
    "busy": "Neuro is answering a message. Try again in a moment.",
    "unreachable": "The companion service did not answer. Try again in a moment.",
}
IN_USE_TITLE = "(in use right now)"


def chat_problem(exc: OSError) -> str:
    """Why nothing could be done with a chat's file, in a sentence."""
    return CHAT_GONE if isinstance(exc, FileNotFoundError) else CHAT_IN_USE


@dataclass(frozen=True, slots=True)
class HistoryResult:
    """What the popup asks the app to do when it closes."""

    action: str  # "open" | "new"
    chat_id: str | None = None


def human_time(moment: datetime, now: datetime | None = None) -> str:
    """'Today 14:30', 'Yesterday 09:15', 'Dec 18, 22:00' (this year), 'Dec 5, 2025' (older)."""
    now = (now or datetime.now().astimezone()).astimezone()
    local = moment.astimezone()  # not with the zone of ``now``: that is only the offset of today
    days = (now.date() - local.date()).days
    if days == 0:
        return f"Today {local:%H:%M}"
    if days == 1:
        return f"Yesterday {local:%H:%M}"
    if local.year == now.year:
        return f"{local:%b} {local.day}, {local:%H:%M}"
    return f"{local:%b} {local.day}, {local.year}"


class HistoryScreen(ModalScreen[HistoryResult | None]):
    """Lists chats newest-first. Rename and delete happen inline, without extra dialogs."""

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("n", "new_chat", "New", show=False),
        Binding("r", "rename", "Rename", show=False),
        Binding("d", "delete", "Delete", show=False),
    ]

    def __init__(
        self,
        history: ChatHistory,
        *,
        active_chat_id: str | None,
        icons: Icons,
        is_busy: Callable[[], bool],
        link: Callable[[], Any] = lambda: None,
    ) -> None:
        """``link``: the TerminalLink while attached to the service, which renames and deletes then, else None."""
        super().__init__()
        self.history = history
        self.active_chat_id = active_chat_id
        self.icons = icons
        self._is_busy = is_busy
        self._link = link
        self._chats: list[ChatInfo] = []
        self._renaming: str | None = None
        self._pending_delete: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="history-dialog") as dialog:
            dialog.border_title = "Chat history"
            dialog.border_subtitle = "Esc close"
            yield OptionList(id="history-list")
            yield Static("", id="history-empty")
            yield Input(id="history-rename", placeholder="New title — Enter to save, Esc to cancel")
            yield Static("", id="history-status", markup=False)  # shows a chat's title
            yield Static(HELP_TEXT, id="history-help")

    def on_mount(self) -> None:
        self.query_one("#history-rename", Input).display = False
        self._reload(select=self.active_chat_id)
        self.query_one("#history-list", OptionList).focus()
        fade_in_backdrop(self)

    # ---------------------------------------------------------------- list

    @property
    def chats(self) -> list[ChatInfo]:
        return list(self._chats)

    def _row(self, chat: ChatInfo, now: datetime, width: int) -> Content:
        """One line: marker, title (ellipsised), message count and time right-aligned."""
        active = chat.id == self.active_chat_id
        right = f"{chat.message_count:>3} msg  {human_time(chat.updated_at, now):>17}"
        title_width = max(8, width - len(right) - 4)
        title = chat.title if len(chat.title) <= title_width else chat.title[: title_width - 1] + "…"
        weight = "bold" if active else ""
        return Content.assemble(
            (f"{self.icons.assistant_marker if active else ' '} ", weight),
            (title.ljust(title_width), weight),
            "  ",
            (right, "$text-muted"),
        )

    def on_resize(self) -> None:
        if self._chats:
            self._reload()

    def _reload(self, select: str | None = None) -> None:
        option_list = self.query_one("#history-list", OptionList)
        previous = self.selected_chat_id
        index = option_list.highlighted or 0
        self._chats = self._list_chats()
        now = datetime.now().astimezone()
        width = option_list.content_region.width or 76
        option_list.set_options(Option(self._row(chat, now, width), id=chat.id) for chat in self._chats)
        empty = self.query_one("#history-empty", Static)
        empty.update("" if self._chats else "No chats yet — press N to start one.")
        empty.display = not self._chats
        option_list.display = bool(self._chats)
        if not self._chats:
            return
        target = select or previous
        ids = [chat.id for chat in self._chats]
        option_list.highlighted = ids.index(target) if target in ids else min(index, len(ids) - 1)

    def _list_chats(self) -> list[ChatInfo]:
        """All chats. One that cannot be read now is shown as it was the last time, and does not hide the others."""
        try:
            return self.history.list_chats()
        except OSError:
            pass
        known = {chat.id: chat for chat in self._chats}
        chats = []
        for path in self.history.base_dir.glob("*.jsonl"):
            if not is_chat_id(path.stem):
                continue
            try:
                chats.append(self.history.get_chat(path.stem))
            except FileNotFoundError:
                continue  # deleted at this moment
            except OSError:
                now = datetime.now().astimezone()
                chats.append(known.get(path.stem) or ChatInfo(path.stem, IN_USE_TITLE, created_at=now, updated_at=now, message_count=0))
        return sorted(chats, key=lambda chat: (chat.updated_at, chat.id), reverse=True)

    @property
    def selected_chat_id(self) -> str | None:
        option_list = self.query_one("#history-list", OptionList)
        option = option_list.highlighted_option
        return option.id if option is not None else None

    def _set_status(self, message: str, *, warn: bool = False) -> None:
        status = self.query_one("#history-status", Static)
        status.update(message)
        status.set_class(warn, "-warn")

    # ------------------------------------------------------------- actions

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # While the rename box is open, letters belong to it.
        if self._renaming is not None and action in {"new_chat", "rename", "delete"}:
            return False
        return True

    @on(OptionList.OptionSelected, "#history-list")
    def _open_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if self._is_busy():
            self.app.notify("Streaming in progress", severity="warning", timeout=2)
            return
        chat_id = event.option.id
        assert chat_id is not None
        try:
            while_in_use(lambda: self.history.load_messages(chat_id))
        except OSError as exc:
            self._reload()
            self._set_status(chat_problem(exc), warn=True)
            return
        self.dismiss(HistoryResult("open", chat_id))

    def action_new_chat(self) -> None:
        if self._is_busy():
            self.app.notify("Streaming in progress", severity="warning", timeout=2)
            return
        self.dismiss(HistoryResult("new"))

    def action_rename(self) -> None:
        chat_id = self.selected_chat_id
        if chat_id is None:
            return
        self._pending_delete = None
        self._renaming = chat_id
        title = next((c.title for c in self._chats if c.id == chat_id), "")
        box = self.query_one("#history-rename", Input)
        box.value = "" if title == IN_USE_TITLE else title
        box.display = True
        box.focus()
        self._set_status("Renaming — Enter to save, Esc to cancel")

    @on(Input.Submitted, "#history-rename")
    async def _commit_rename(self, event: Input.Submitted) -> None:
        event.stop()
        chat_id, title = self._renaming, event.value.strip()
        if chat_id is None:
            return
        problem = await self._rename(chat_id, title) if title else ""
        if not self.is_attached:
            return  # closed while the service was asked
        if self._renaming is not None and problem in ("", CHAT_GONE):  # else the box stays: Enter tries it again
            self._end_rename()
        self._reload(select=chat_id)
        self._set_status(problem, warn=bool(problem))

    async def _rename(self, chat_id: str, title: str) -> str:
        """What went wrong, in a sentence, or ""."""
        if (link := self._link()) is not None:
            code = await link.rename_chat(chat_id, title)
            return SERVICE_PROBLEMS.get(code, CHAT_IN_USE) if code else ""
        try:
            while_in_use(lambda: self.history.set_title(chat_id, title))
        except OSError as exc:
            return chat_problem(exc)
        return ""

    def _end_rename(self) -> None:
        self._renaming = None
        box = self.query_one("#history-rename", Input)
        box.display = False
        box.value = ""
        self._set_status("")
        self.query_one("#history-list", OptionList).focus()

    async def action_delete(self) -> None:
        chat_id = self.selected_chat_id
        if chat_id is None:
            return
        if self._pending_delete == chat_id:
            await self._confirm_delete(chat_id)
            return
        if chat_id == self.active_chat_id and self._is_busy():
            self.app.notify("Streaming in progress", severity="warning", timeout=2)
            return
        title = next((c.title for c in self._chats if c.id == chat_id), chat_id)
        self._pending_delete = chat_id
        self._set_status(f"Delete “{title}”?  Press D again to confirm, any other key cancels.", warn=True)

    async def on_key(self, event: events.Key) -> None:
        # Second key after D: confirm with d/y, anything else cancels (and is swallowed).
        if self._pending_delete is None:
            return
        chat_id, self._pending_delete = self._pending_delete, None
        event.stop()
        event.prevent_default()
        if event.key in ("d", "y"):
            await self._confirm_delete(chat_id)
        else:
            self._set_status("Delete cancelled.")

    async def _confirm_delete(self, chat_id: str) -> None:
        self._pending_delete = None
        problem = await self._delete(chat_id)
        if not self.is_attached:
            return  # closed while the service was asked
        self._reload()
        self._set_status(problem or "Chat deleted.", warn=bool(problem))

    async def _delete(self, chat_id: str) -> str:
        """What went wrong, in a sentence, or ""."""
        if (link := self._link()) is not None:
            code = await link.delete_chat(chat_id)
            return SERVICE_PROBLEMS.get(code, CHAT_IN_USE) if code else ""
        try:
            while_in_use(lambda: self.history.delete_chat(chat_id))
        except OSError as exc:
            if self.history.exists(chat_id):  # else only the note of the last chat could not be removed
                return chat_problem(exc)
        return ""

    def action_close(self) -> None:
        if self._renaming is not None:
            self._end_rename()
            return
        self.dismiss(None)
