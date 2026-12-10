"""App and tray icon, drawn with Pillow: a rounded house with a microphone, plus an optional status dot."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

BG = (3, 169, 244)  # Home Assistant's interface blue
WHITE = (255, 255, 255)
STATUS_COLORS = {"ok": (46, 160, 67), "warn": (230, 160, 20), "error": (210, 50, 50), "off": (120, 120, 120)}

# a square with the top corners cut off, on a 64 x 64 grid (clockwise)
HOUSE = [(1, 26), (26, 1), (38, 1), (63, 26), (63, 63), (1, 63)]
CORNER = 10  # corner radius on the same grid


def _inset(points, r):
    """Move each edge of a convex, clockwise polygon inward by r and intersect the neighbours."""
    lines = []
    n = len(points)
    for i in range(n):
        (x1, y1), (x2, y2) = points[i], points[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        length = (dx * dx + dy * dy) ** 0.5
        nx, ny = -dy / length, dx / length  # inward normal for clockwise order (y down)
        lines.append(((x1 + nx * r, y1 + ny * r), (dx, dy)))
    out = []
    for i in range(n):
        (px, py), (dx, dy) = lines[i - 1]
        (qx, qy), (ex, ey) = lines[i]
        t = ((qx - px) * ey - (qy - py) * ex) / (dx * ey - dy * ex)
        out.append((px + dx * t, py + dy * t))
    return out


def _rounded_polygon(d, points, r, fill):
    """Fill a convex polygon whose corners are arcs of radius r, as one smooth outline."""
    import math
    inner = _inset(points, r)
    n = len(inner)
    outline = []
    for i in range(n):
        (ax, ay), (bx, by), (cx, cy) = inner[i - 1], inner[i], inner[(i + 1) % n]
        # outward normals of the edges before and after this corner
        a1 = math.atan2(-(bx - ax), by - ay)
        a2 = math.atan2(-(cx - bx), cy - by)
        if a2 < a1:
            a2 += 2 * math.pi
        steps = max(2, int((a2 - a1) / (math.pi / 32)))
        for k in range(steps + 1):
            t = a1 + (a2 - a1) * k / steps
            outline.append((bx + r * math.cos(t), by + r * math.sin(t)))
    d.polygon(outline, fill=fill)


def make_icon(size: int = 64, status: str | None = None) -> Image.Image:
    W = size * 4  # draw at 4x and downscale for smooth edges
    u = W / 64
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    _rounded_polygon(d, [(x * u, y * u) for x, y in HOUSE], CORNER * u, BG)

    # microphone, as large as fits
    d.rounded_rectangle((23 * u, 14 * u, 41 * u, 42 * u), radius=9 * u, fill=WHITE)
    sw = round(5 * u)
    d.arc((14 * u, 24 * u, 50 * u, 52 * u), start=0, end=180, fill=WHITE, width=sw)
    d.line((32 * u, 51 * u, 32 * u, 57 * u), fill=WHITE, width=sw)

    if status:
        r = W * 0.16
        cx = cy = W - r - W * 0.01
        ring = W * 0.05
        d.ellipse((cx - r - ring, cy - r - ring, cx + r + ring, cy + r + ring), fill=WHITE)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=STATUS_COLORS.get(status, STATUS_COLORS["off"]))
    return img.resize((size, size), Image.LANCZOS)


make_tray_icon = make_icon


def save_ico(path: str | Path) -> None:
    """Multi-size .ico; each size is drawn on its own so the small ones stay sharp."""
    imgs = [make_icon(n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)]
    imgs[-1].save(path, format="ICO", sizes=[im.size for im in imgs], append_images=imgs[:-1])


if __name__ == "__main__":
    import sys
    save_ico(sys.argv[1] if len(sys.argv) > 1 else "icon.ico")
