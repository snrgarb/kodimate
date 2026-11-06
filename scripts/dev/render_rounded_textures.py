#!/usr/bin/env python3
"""Renders the Live TV view's rounded-shape textures (white, tinted in the
skin with colordiffuse) as anti-aliased RGBA PNGs. Pure Python: no PIL,
rsvg or Chrome needed (render_hint_icons.sh needs macOS Chrome).

- pill.png: 128x60 capsule, drawn at 2x for the 64x30 now and LIVE badges.
- rounded.png: 16x16, radius 4; use with border="4" so any size keeps
  4 px corners (strip badges, progress track and fill).
- rounded_outline.png: as rounded.png, a 2 px ring with a clear centre
  (the outlined HD badge).

Usage: python3 scripts/dev/render_rounded_textures.py
"""
import os
import struct
import zlib

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       '..', '..', 'resources', 'skins', 'Main', 'media')
SUPERSAMPLE = 4


def _inside_rounded_rect(x, y, w, h, r):
    # Distance test against the rect shrunk by r, i.e. a rounded rect.
    cx = min(max(x, r), w - r)
    cy = min(max(y, r), h - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _coverage(w, h, r, stroke=None):
    rows = []
    n = SUPERSAMPLE
    for py in range(h):
        row = []
        for px in range(w):
            hits = 0
            for sy in range(n):
                for sx in range(n):
                    x = px + (sx + 0.5) / n
                    y = py + (sy + 0.5) / n
                    inside = _inside_rounded_rect(x, y, w, h, r)
                    if inside and stroke is not None:
                        inside = not _inside_rounded_rect(
                            x - stroke, y - stroke, w - 2 * stroke, h - 2 * stroke, max(r - stroke, 0))
                    hits += inside
            row.append(int(round(255.0 * hits / (n * n))))
        rows.append(row)
    return rows


def _write_png(path, alpha_rows):
    h = len(alpha_rows)
    w = len(alpha_rows[0])
    raw = b''.join(
        b'\x00' + b''.join(struct.pack('BBBB', 255, 255, 255, a) for a in row)
        for row in alpha_rows)

    def chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xffffffff)

    png = (b'\x89PNG\r\n\x1a\n'
           + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(raw, 9))
           + chunk(b'IEND', b''))
    with open(path, 'wb') as f:
        f.write(png)
    print('wrote %s' % os.path.normpath(path))


def main():
    _write_png(os.path.join(OUT_DIR, 'pill.png'), _coverage(128, 60, 30))
    _write_png(os.path.join(OUT_DIR, 'rounded.png'), _coverage(16, 16, 4))
    _write_png(os.path.join(OUT_DIR, 'rounded_outline.png'), _coverage(16, 16, 4, stroke=2))


if __name__ == '__main__':
    main()
