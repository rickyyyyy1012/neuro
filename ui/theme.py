"""Theme palette and icon sets for the neuro-chat TUI.

Three restrained themes are registered on the app; ``[ui] theme`` in
config.toml picks one at startup and F3 / the settings modal switch them live.
"""

from __future__ import annotations

from dataclasses import dataclass

from textual.theme import Theme

MIDNIGHT = Theme(
    name="midnight",
    primary="#7AA2F7",
    secondary="#8A94A8",
    accent="#E0B872",
    foreground="#C8D0DC",
    background="#10141B",
    surface="#151A23",
    panel="#1B2130",
    success="#9ECE8A",
    warning="#E0B872",
    error="#F27C8A",
    dark=True,
    variables={
        "text-muted": "#6B7489",
        "border": "#7AA2F7",
        "border-blurred": "#2A3245",
        "input-selection-background": "#7AA2F7 30%",
    },
)

MONO = Theme(
    name="mono",
    primary="#FFFFFF",
    secondary="#9A9A9A",
    accent="#D7D7D7",
    foreground="#F2F2F2",
    background="#000000",
    surface="#0B0B0B",
    panel="#161616",
    success="#E6E6E6",
    warning="#FFFFFF",
    error="#FF6B6B",
    dark=True,
    variables={
        "text-muted": "#8C8C8C",
        "border": "#FFFFFF",
        "border-blurred": "#3A3A3A",
        "input-selection-background": "#FFFFFF 25%",
    },
)

AMBER = Theme(
    name="amber",
    primary="#FFB000",
    secondary="#B08A40",
    accent="#FFD580",
    foreground="#F5C46A",
    background="#140E02",
    surface="#1B1404",
    panel="#251B07",
    success="#FFB000",
    warning="#FFD580",
    error="#FF6A3D",
    dark=True,
    variables={
        "text-muted": "#8F6E2E",
        "border": "#FFB000",
        "border-blurred": "#3D2E0D",
        "input-selection-background": "#FFB000 30%",
    },
)

THEMES: tuple[Theme, ...] = (MIDNIGHT, MONO, AMBER)
THEME_NAMES: tuple[str, ...] = tuple(theme.name for theme in THEMES)
THEME_NAME = MIDNIGHT.name  # default theme
_THEMES_BY_NAME = {theme.name: theme for theme in THEMES}


def resolve_theme_name(name: str | None) -> str:
    """Return ``name`` if it is a known theme, else the default theme name."""
    cleaned = (name or "").strip().lower()
    return cleaned if cleaned in _THEMES_BY_NAME else THEME_NAME


def next_theme_name(current: str) -> str:
    """Return the theme that follows ``current`` in the F3 cycle."""
    current = resolve_theme_name(current)
    index = THEME_NAMES.index(current)
    return THEME_NAMES[(index + 1) % len(THEME_NAMES)]


def get_theme(name: str) -> Theme:
    return _THEMES_BY_NAME[resolve_theme_name(name)]


@dataclass(frozen=True, slots=True)
class Icons:
    """Glyphs used by the chat UI for one icon set."""

    spinner_frames: tuple[str, ...]
    cursor: str
    user_marker: str
    assistant_marker: str
    error_marker: str
    info_marker: str
    brand: str
    separator: str


NERD_ICONS = Icons(
    spinner_frames=("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"),
    cursor="▌",
    user_marker="›",
    assistant_marker="●",
    error_marker="✕",
    info_marker="·",
    brand="◆",
    separator="·",
)

ASCII_ICONS = Icons(
    spinner_frames=("|", "/", "-", "\\"),
    cursor="|",
    user_marker=">",
    assistant_marker="*",
    error_marker="x",
    info_marker="-",
    brand="#",
    separator="|",
)

ICON_SETS: tuple[str, ...] = ("nerd", "ascii")


def get_icons(icon_set: str) -> Icons:
    """Return the icon set for ``icon_set`` (``"nerd"`` or ``"ascii"``)."""
    return ASCII_ICONS if (icon_set or "").strip().lower() == "ascii" else NERD_ICONS
