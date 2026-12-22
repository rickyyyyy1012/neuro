"""How the background processes (service, Discord bot) are stopped, found, and kept to one copy.

See ``launcher.py`` and ``neuro_tray.pyw``. Run as ``python -m core.process_control <pid>`` it sends Ctrl+Break
to a process that has a console of its own (``send_ctrl_break``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import subprocess
import sys
from typing import Any

BOT_LOCK_NAME = "bot.lock"  # in memory_dir: the pid of the running Discord bot
_ERROR_ALREADY_EXISTS = 183
_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_CTRL_BREAK_EVENT = 1


def stop_on_ctrl_break() -> None:
    """Treat Ctrl+Break, or SIGTERM outside Windows, like Ctrl+C: asyncio then shuts down cleanly.

    Ctrl+Break is the only signal Windows can send to one process group. Python also gets it when the
    console window is closed. SIGTERM is what ``start_hosted.sh`` and container hosts send.
    """
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: signal.raise_signal(signal.SIGINT))
    else:
        # A shell script starts its background jobs with SIGINT ignored, and Python leaves it that way.
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))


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


@contextmanager
def pid_file(path: Path) -> Iterator[None]:
    """``path`` holds our pid for as long as the block runs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()), encoding="utf-8")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def live_pid(path: Path) -> int | None:
    """The pid in a ``pid_file``, or None if there is none or its process has ended (it may have been killed)."""
    try:
        pid = int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return pid if pid > 0 and _is_python(pid) else None


def _is_python(pid: int) -> bool:
    """Whether the process runs, and is a Python: Windows gives the pid of an ended process to a new one."""
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
    kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, wintypes.LPDWORD)
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code, name, size = wintypes.DWORD(), ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return False
        kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
        return Path(name.value).name.lower().startswith("python")
    finally:
        kernel32.CloseHandle(handle)


def console_python() -> str:
    """``python.exe``, also when we run under ``pythonw.exe``: that one has no console to send Ctrl+Break to."""
    python = Path(sys.executable)
    return str(python.with_name(python.name.lower().replace("pythonw", "python")))


def send_ctrl_break(pid: int) -> None:
    """Ctrl+Break for the process group ``pid``, which has its own (hidden) console. Raises ``OSError``.

    Only a process attached to that console can send it, and a process has one console at a time: a helper
    process does it, so that ours keeps its own.
    """
    done = subprocess.run(
        [console_python(), "-m", "core.process_control", str(pid)], cwd=Path(__file__).resolve().parent.parent,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if done.returncode:
        raise OSError(f"could not send Ctrl+Break (exit code {done.returncode})")


def _send_from_its_console(pid: int) -> int:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.FreeConsole()
    sent = kernel32.AttachConsole(pid) and kernel32.GenerateConsoleCtrlEvent(_CTRL_BREAK_EVENT, pid)
    return 0 if sent else 1


if __name__ == "__main__":
    sys.exit(_send_from_its_console(int(sys.argv[1])))
