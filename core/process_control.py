"""How the background processes (service, Discord bot) are stopped, and kept to one copy. See ``launcher.py``."""

from __future__ import annotations

import signal
import sys
from typing import Any

_ERROR_ALREADY_EXISTS = 183


def stop_on_ctrl_break() -> None:
    """Treat Ctrl+Break like Ctrl+C, so that asyncio shuts down cleanly instead of dying on the spot.

    Ctrl+Break is the only signal Windows can send to one process group. Python also gets it when the
    console window is closed.
    """
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: signal.raise_signal(signal.SIGINT))


def claim_single_instance(name: str) -> Any | None:
    """A token to keep for as long as the process runs, or None if another process has claimed ``name``.

    Windows releases the claim when the process ends, however it ends. Elsewhere it always succeeds.
    """
    if sys.platform != "win32":
        return object()
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.CreateMutexW(None, False, name)
    if handle and ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle or object()  # could not even ask: better two copies than none
