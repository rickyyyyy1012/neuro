"""Draw Neuro's icon: the black ball with two eyes, in a ring of the brain page's colours with three memories on it.

``python scripts/make_icon.py`` writes ``icon.png`` and ``icon.ico`` in ``desktop/src-tauri/icons/``. The desktop app and both tray icons
use them. Needs Pillow and numpy. The small sizes are drawn on their own, with less in them, so that they stay clear on the taskbar.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import struct

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

ICONS_DIR = Path(__file__).resolve().parent.parent / "desktop" / "src-tauri" / "icons"
SIZES = (32, 16, 20, 24, 40, 48, 64, 256)  # 32 first: Tauri takes the first one for the window and the tray
SMALL = 40  # up to here: no memories on the ring, no glow, bigger eyes
COLORS = ("#338CED", "#9887EF", "#E24D8B", "#E76624", "#D28E05", "#00A888")  # GROUP_COLORS of the brain page, around the ring
MEMORIES = ((-48, 0.052), (165, 0.040), (78, 0.034))  # angle on the ring, radius


def _rgb(color: str) -> tuple[int, ...]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _circle(size: int, x: float, y: float, rx: float, ry: float | None = None) -> Image.Image:
    """A mask; everything is in shares of the size."""
    mask = Image.new("L", (size, size), 0)
    ry = rx if ry is None else ry
    ImageDraw.Draw(mask).ellipse([v * size for v in (x - rx, y - ry, x + rx, y + ry)], fill=255)
    return mask


def _around(size: int) -> Image.Image:
    """The colours, each running into the next around the middle."""
    y, x = np.mgrid[0:size, 0:size] - (size - 1) / 2
    turn = ((np.degrees(np.arctan2(y, x)) + 140) % 360) / 360 * len(COLORS)
    colors = np.array([_rgb(color) for color in (*COLORS, COLORS[0])], dtype=float)
    first = np.minimum(turn.astype(int), len(COLORS) - 1)
    part = (turn - first)[..., None]
    return Image.fromarray((colors[first] * (1 - part) + colors[first + 1] * part).astype(np.uint8))


def _ball(size: int) -> Image.Image:
    """Nearly black, a little lighter at the top left."""
    y, x = np.mgrid[0:size, 0:size] / size
    light = np.clip(1 - np.hypot(x - 0.36, y - 0.28) / 0.62, 0, 1)[..., None] ** 1.5
    return Image.fromarray((np.array([12, 12, 15]) + light * np.array([40, 42, 56])).astype(np.uint8))


def draw(size: int) -> Image.Image:
    small = size <= SMALL
    big = size * max(4, 512 // size)
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    colors = _around(big)
    outer, width = (0.49, 0.085) if small else (0.445, 0.042)
    ring = ImageChops.subtract(_circle(big, 0.5, 0.5, outer), _circle(big, 0.5, 0.5, outer - width))
    image.paste(_ball(big), mask=_circle(big, 0.5, 0.5, outer - width / 2))
    if not small:
        glow = ring.filter(ImageFilter.GaussianBlur(big * 0.02)).point(lambda v: v * 0.7)
        image.alpha_composite(Image.merge("RGBA", (*colors.split(), glow)))
    image.paste(colors, mask=ring)
    if not small:
        for angle, radius in MEMORIES:
            x, y = (0.5 + (outer - width / 2) * float(f(np.radians(angle))) for f in (np.cos, np.sin))
            image.paste((12, 12, 15), mask=_circle(big, x, y, radius + 0.014))
            image.paste(colors, mask=_circle(big, x, y, radius))
            image.paste((255, 255, 255), mask=_circle(big, x, y, radius * 0.45))
    eyes = [_circle(big, x, 0.5, *((0.085, 0.17) if small else (0.066, 0.135))) for x in ((0.345, 0.655) if small else (0.37, 0.63))]
    for eye in eyes:
        if not small:
            glow = eye.filter(ImageFilter.GaussianBlur(big * 0.03)).point(lambda v: v * 0.55)
            image.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", (big, big), (150, 185, 255)).split(), glow)))
        image.paste((255, 255, 255), mask=eye)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def write_ico(path: Path, images: list[Image.Image]) -> None:
    """By hand, because Pillow would sort the sizes."""
    files = []
    for image in images:
        image.save(buffer := BytesIO(), "PNG", optimize=True)
        files.append(buffer.getvalue())
    offset = 6 + 16 * len(files)
    head = struct.pack("<HHH", 0, 1, len(files))
    for image, data in zip(images, files):
        head += struct.pack("<BBBBHHII", image.width % 256, image.height % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(head + b"".join(files))


if __name__ == "__main__":
    draw(512).save(ICONS_DIR / "icon.png", optimize=True)
    write_ico(ICONS_DIR / "icon.ico", [draw(size) for size in SIZES])
