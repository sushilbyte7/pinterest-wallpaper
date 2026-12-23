#!/usr/bin/env python3
"""Generate the Wallpaper App icon (assets/app-icon.ico + .png).

Artwork matches the app UI brand mark: purple gradient (#7c5cff ->
#4f2ee0) rounded square with a white image glyph (frame, sun,
mountains), drawn with Pillow at 4x and downscaled for clean edges.
Run: python tools/make_icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

BASE_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = BASE_DIR / "assets"
ICO_SIZES = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40),
             (48, 48), (64, 64), (128, 128), (256, 256)]
TOP = (124, 92, 255)      # #7c5cff, UI --accent
BOTTOM = (79, 46, 224)    # #4f2ee0, UI brand gradient end


def _gradient(size: int) -> Image.Image:
    """Diagonal purple gradient, like the UI brand mark."""
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            px[x, y] = tuple(round(a + (b - a) * t)
                             for a, b in zip(TOP, BOTTOM))
    return img


def render(size: int = 1024) -> Image.Image:
    """Render the icon artwork at `size` px (RGBA, transparent corners)."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size - 1, size - 1], radius=round(size * 0.22), fill=255)
    img.paste(_gradient(size), (0, 0), mask)
    d = ImageDraw.Draw(img)
    s = size / 24.0  # glyph drawn on the UI SVG's 24x24 grid
    w = max(2, round(1.9 * s))
    white = (255, 255, 255, 255)
    # image frame
    d.rounded_rectangle([3 * s, 5 * s, 21 * s, 19 * s],
                        radius=2 * s, outline=white, width=w)
    # sun
    r = 1.7 * s
    d.ellipse([8.5 * s - r, 10 * s - r, 8.5 * s + r, 10 * s + r],
              fill=white)
    # mountains
    d.line([(20.4 * s, 15.6 * s), (16.5 * s, 10.5 * s), (9 * s, 18 * s)],
           fill=white, width=w, joint="curve")
    return img


def main() -> None:
    ASSETS_DIR.mkdir(exist_ok=True)
    master = render(1024)
    master.resize((256, 256), Image.LANCZOS).save(
        ASSETS_DIR / "app-icon.png")
    master.save(ASSETS_DIR / "app-icon.ico", format="ICO",
                sizes=ICO_SIZES)
    print(f"Wrote {ASSETS_DIR / 'app-icon.ico'} and app-icon.png")


if __name__ == "__main__":
    main()
