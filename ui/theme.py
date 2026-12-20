"""Single cohesive custom Textual theme and icon set definitions for neuro-chat."""

from __future__ import annotations

from dataclasses import dataclass

from textual.theme import Theme

THEME_NAME = "neuro-dark"

NEURO_DARK_THEME = Theme(
    name=THEME_NAME,
    primary="#6ea8fe",       # soft blue
    secondary="#a78bfa",     # violet
    accent="#22d3ee",        # cyan
    foreground="#e6edf3",
    background="#0b101b",    # deep blue-grey
    surface="#131a29",
    panel="#1a2234",
    success="#4ade80",       # green
    warning="#fbbf24",       # amber
    error="#f87171",         # red
    dark=True,
)


@dataclass(frozen=True, slots=True)
class IconSet:
    spinner_frames: tuple[str, ...]
    cursor: str
    user_prefix: str
    assistant_prefix: str
    memory_icon: str
    request_icon: str
    settings_icon: str
    brand_icon: str


NERD_ICONS = IconSet(
    spinner_frames=("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"),
    cursor="▌",
    user_prefix="you ❯ ",
    assistant_prefix="neuro ◆ ",
    memory_icon="◈",
    request_icon="⇄",
    settings_icon="⚙",
    brand_icon="◆",
)

ASCII_ICONS = IconSet(
    spinner_frames=(".  ", ".. ", "...", " ..", "  .", "   "),
    cursor="|",
    user_prefix="you > ",
    assistant_prefix="neuro > ",
    memory_icon="*",
    request_icon="#",
    settings_icon="*",
    brand_icon="*",
)


def get_icons(icon_set: str) -> IconSet:
    """Return the requested icon set ('nerd' or 'ascii'), defaulting to 'nerd'."""
    if icon_set.strip().lower() == "ascii":
        return ASCII_ICONS
    return NERD_ICONS
