"""App and tray icons, drawn with Pillow (no Discord logo: a headset with a status dot)."""
from __future__ import annotations

from PIL import Image, ImageDraw

BG = (88, 80, 160)  # muted violet
STATUS_COLORS = {"ok": (46, 160, 67), "warn": (220, 160, 30), "error": (210, 60, 60), "off": (130, 130, 130)}


def make_icon(size: int = 64, status: str | None = None) -> Image.Image:
    s = 4  # draw at 4x and downscale for smooth edges
    W = size * s
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, W - 1, W - 1), radius=W // 4, fill=BG)
    w = (255, 255, 255)
    lw = max(2, W // 14)
    # headband
    d.arc((W * 0.2, W * 0.18, W * 0.8, W * 0.78), start=180, end=360, fill=w, width=lw)
    d.line((W * 0.2, W * 0.48, W * 0.2, W * 0.58), fill=w, width=lw)
    d.line((W * 0.8, W * 0.48, W * 0.8, W * 0.58), fill=w, width=lw)
    # ear cups
    d.rounded_rectangle((W * 0.14, W * 0.5, W * 0.32, W * 0.78), radius=W // 16, fill=w)
    d.rounded_rectangle((W * 0.68, W * 0.5, W * 0.86, W * 0.78), radius=W // 16, fill=w)
    if status:
        r = W * 0.17
        cx, cy = W - r - W * 0.02, W - r - W * 0.02
        d.ellipse((cx - r - lw, cy - r - lw, cx + r + lw, cy + r + lw), fill=BG)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=STATUS_COLORS.get(status, STATUS_COLORS["off"]))
    return img.resize((size, size), Image.LANCZOS)


def save_ico(path: str) -> None:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    make_icon(256).save(path, format="ICO", sizes=[(n, n) for n in sizes])


if __name__ == "__main__":
    import sys
    save_ico(sys.argv[1] if len(sys.argv) > 1 else "icon.ico")
