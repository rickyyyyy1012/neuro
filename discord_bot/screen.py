"""Screenshots of the PC the bot runs on (primary monitor only), kept in memory and never written to disk."""

from __future__ import annotations

import io

MAX_PNG_BYTES = 5 * 1024 * 1024  # the bot's image cap; the service refuses more than 6 MB
SHRINK_FACTOR = 0.75


class ScreenCaptureError(RuntimeError):
    """The screen could not be captured; the message is only the kind of error."""


def shrink_png(png: bytes, limit: int = MAX_PNG_BYTES) -> bytes:
    """Scale a PNG down until it is at most ``limit`` bytes."""
    if len(png) <= limit:
        return png
    from PIL import Image

    with Image.open(io.BytesIO(png)) as image:
        original = image.convert("RGB")
    scale = 1.0
    while len(png) > limit:
        scale *= SHRINK_FACTOR
        size = (max(1, round(original.width * scale)), max(1, round(original.height * scale)))
        out = io.BytesIO()
        original.resize(size, Image.Resampling.LANCZOS).save(out, format="PNG")
        png = out.getvalue()
        if size == (1, 1):
            break
    return png


def capture_primary_png() -> bytes:
    """The primary monitor as PNG. Blocking: call it in a thread. Raises ``ScreenCaptureError``."""
    try:
        import mss
        import mss.tools

        with mss.MSS() as screen:
            shot = screen.grab(screen.primary_monitor)
        png = mss.tools.to_png(shot.rgb, shot.size)
        if not png:
            raise ValueError("empty capture")
        return shrink_png(png)
    except Exception as exc:  # noqa: BLE001 - missing package, locked screen, no monitor, ...
        raise ScreenCaptureError(type(exc).__name__) from exc
