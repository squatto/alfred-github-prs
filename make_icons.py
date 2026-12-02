#!/usr/bin/env python3
"""Render the workflow's PNG icons with nothing but the standard library.

Each glyph is a set of strokes (line segments and rings) on a 16-unit grid, drawn white on a
rounded square, anti-aliased with signed distances. Run: python3 make_icons.py
"""

import math
import os
import struct
import zlib

SIZE = 256
SCALE = SIZE / 16.0
STROKE = 1.5  # glyph stroke width in grid units
GLYPH_SCALE = 0.68  # glyph size relative to the square
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")

COLORS = {
    "icon": (36, 41, 47),  # workflow icon: GitHub dark
    "open": (31, 136, 61),
    "draft": (110, 119, 129),
    "merged": (130, 80, 223),
    "closed": (207, 34, 46),
}


def ring(cx, cy, r=1.6):
    return ("ring", cx, cy, r)


def line(x1, y1, x2, y2):
    return ("line", x1, y1, x2, y2)


def polyline(*points):
    return [line(*points[i], *points[i + 1]) for i in range(len(points) - 1)]


# Pull request: two commits on the left, the head on the right, an arrow back into the base.
PR_LEFT = [ring(4, 3.5), ring(4, 12.5), line(4, 5.1, 4, 10.9)]
ARROW = polyline((12, 10.9), (12, 6), (10, 4), (7.5, 4)) + [line(7.5, 4, 9.3, 2.2), line(7.5, 4, 9.3, 5.8)]
GLYPHS = {
    "icon": PR_LEFT + [ring(12, 12.5)] + ARROW,
    "open": PR_LEFT + [ring(12, 12.5)] + ARROW,
    # Draft: the head's line is dashed and there is no arrow yet.
    "draft": PR_LEFT + [ring(12, 12.5), line(12, 9.4, 12, 10.9), line(12, 6.4, 12, 7.9), line(12, 3.4, 12, 4.9)],
    # Merged: the branch curves back into the base line.
    "merged": [ring(4.5, 3.5), ring(4.5, 12.5), ring(12, 8.5), line(4.5, 5.1, 4.5, 10.9)]
    + polyline((4.5, 5.1), (7.6, 8.5), (10.4, 8.5)),
    # Closed: the head carries an X instead of the arrow.
    "closed": PR_LEFT + [ring(12, 12.5), line(12, 8.6, 12, 10.9), line(10.2, 2.7, 13.8, 6.3), line(13.8, 2.7, 10.2, 6.3)],
}


def dist_segment(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def dist_glyph(shapes, px, py):
    best = 1e9
    for shape in shapes:
        if shape[0] == "ring":
            d = abs(math.hypot(px - shape[1], py - shape[2]) - shape[3])
        else:
            d = dist_segment(px, py, *shape[1:])
        best = min(best, d)
    return best - STROKE / 2


def dist_rounded_square(px, py, half=7.4, radius=3.2):
    qx = abs(px - 8) - (half - radius)
    qy = abs(py - 8) - (half - radius)
    outside = math.hypot(max(qx, 0), max(qy, 0))
    return outside + min(max(qx, qy), 0) - radius


def coverage(distance):
    # distance is in grid units; convert to pixels for a one-pixel anti-aliased edge.
    return max(0.0, min(1.0, 0.5 - distance * SCALE))


def render(name):
    bg = COLORS[name]
    shapes = GLYPHS[name]
    rows = []
    for y in range(SIZE):
        row = bytearray([0])  # PNG filter type: none
        py = (y + 0.5) / SCALE
        for x in range(SIZE):
            px = (x + 0.5) / SCALE
            alpha = coverage(dist_rounded_square(px, py))
            # Sample the glyph shrunk toward the center so it sits inside the square with padding.
            gx, gy = 8 + (px - 8) / GLYPH_SCALE, 8 + (py - 8) / GLYPH_SCALE
            glyph = coverage(dist_glyph(shapes, gx, gy) * GLYPH_SCALE) if alpha else 0.0
            r, g, b = (int(c + (255 - c) * glyph) for c in bg)
            row += bytes((r, g, b, int(alpha * 255)))
        rows.append(bytes(row))
    return png(b"".join(rows))


def png(raw):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def main():
    os.makedirs(os.path.join(OUT, "icons"), exist_ok=True)
    for name in GLYPHS:
        path = os.path.join(OUT, "icon.png" if name == "icon" else os.path.join("icons", name + ".png"))
        with open(path, "wb") as handle:
            handle.write(render(name))
        print("wrote", os.path.relpath(path, os.path.dirname(OUT)))


if __name__ == "__main__":
    main()
