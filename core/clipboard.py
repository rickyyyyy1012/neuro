"""Clipboard helpers with pyperclip primary and Textual OSC 52 fallback.

Never logs, prints, or echoes clipboard contents.
"""

from __future__ import annotations

from textual.app import App


def set_clipboard(app: App[object], text: str) -> bool:
    """Copy text to the system clipboard.

    Tries ``pyperclip.copy`` first (reliable on Windows), falling back to
    Textual's ``app.copy_to_clipboard`` (OSC 52). Returns True on success.
    """
    try:
        import pyperclip

        pyperclip.copy(text)
        return True
    except Exception:  # noqa: BLE001
        pass

    try:
        app.copy_to_clipboard(text)
        return True
    except Exception:  # noqa: BLE001
        return False


def get_clipboard(app: App[object]) -> str:
    """Read text from the system clipboard without logging or echoing it.

    Tries ``pyperclip.paste`` first, falling back to Textual's ``App.clipboard``.
    """
    try:
        import pyperclip

        data = pyperclip.paste()
        if isinstance(data, str):
            return data
    except Exception:  # noqa: BLE001
        pass

    try:
        data = getattr(app, "clipboard", "")
        return data if isinstance(data, str) else ""
    except Exception:  # noqa: BLE001
        return ""
