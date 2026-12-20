"""Transcript entries and Rich renderers for the neuro-chat TUI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from rich.console import RenderableType
from rich.markdown import Markdown
from rich.table import Table
from rich.text import Text
from textual.color import Color
from textual.screen import Screen
from textual.theme import Theme

from ui.theme import Icons

EntryKind = Literal["banner", "user", "assistant", "error", "info"]


@dataclass(slots=True)
class Entry:
    """One item in the transcript. Kept so the log can be re-rendered on theme/resize."""

    kind: EntryKind
    text: str


@dataclass(frozen=True, slots=True)
class Palette:
    """Hex colours pulled from the active Textual theme for Rich renderables."""

    primary: str
    accent: str
    foreground: str
    muted: str
    error: str
    code_theme: str

    @classmethod
    def from_theme(cls, theme: Theme) -> "Palette":
        muted = theme.variables.get("text-muted") or theme.secondary or "#808080"
        return cls(
            primary=theme.primary,
            accent=theme.accent or theme.primary,
            foreground=theme.foreground or "#E0E0E0",
            muted=muted,
            error=theme.error or "#FF5555",
            code_theme="bw" if theme.name == "mono" else "monokai",
        )


def _gutter(marker: str, style: str, body: RenderableType) -> Table:
    grid = Table.grid(padding=(0, 1), expand=True)
    grid.add_column(width=1, no_wrap=True)
    grid.add_column(ratio=1)
    grid.add_row(Text(marker, style=style), body)
    return grid


def render_entry(
    entry: Entry,
    palette: Palette,
    icons: Icons,
    *,
    cursor: str | None = None,
) -> RenderableType:
    """Render a transcript entry. ``cursor`` appends a streaming cursor glyph."""
    if entry.kind == "user":
        return _gutter(
            icons.user_marker,
            f"bold {palette.accent}",
            Text(entry.text, style=f"bold {palette.foreground}"),
        )
    if entry.kind == "assistant":
        body = entry.text
        if cursor is not None:
            body = f"{body}{cursor}"
        return _gutter(
            icons.assistant_marker,
            palette.primary,
            Markdown(body, code_theme=palette.code_theme, hyperlinks=False),
        )
    if entry.kind == "error":
        return _gutter(
            icons.error_marker,
            f"bold {palette.error}",
            Text(entry.text, style=palette.error),
        )
    if entry.kind == "info":
        return _gutter(icons.info_marker, palette.muted, Text(entry.text, style=f"italic {palette.muted}"))
    # banner
    banner = Text()
    for i, line in enumerate(entry.text.splitlines()):
        if i:
            banner.append("\n")
        if i == 0:
            banner.append(f"{icons.brand} ", style=f"bold {palette.primary}")
            banner.append(line, style=f"bold {palette.foreground}")
        else:
            banner.append(f"  {line}", style=palette.muted)
    return banner


def fade_in_backdrop(screen: Screen[object], alpha: float = 0.7, duration: float = 0.16) -> None:
    """Fade a modal's dimmed backdrop in.

    Only the screen background animates. Animating the dialog's own opacity leaves
    Textual 8.2.8 with cached option-list/dropdown styles computed at opacity 0,
    which hides their highlighted row.
    """
    base = Color.parse(screen.app.current_theme.background or "#000000")
    screen.styles.background = base.with_alpha(0.0)
    screen.styles.animate("background", base.with_alpha(alpha), duration=duration, easing="out_cubic")
