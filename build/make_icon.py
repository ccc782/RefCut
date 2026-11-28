#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生成 RefCut 图标（纯标准库，不需要 Pillow）。

画一个圆角方块 + 渐变 + 播放三角，输出多尺寸 .ico，
给窗口、exe、安装包共用。
"""

import struct
from pathlib import Path

SIZES = [16, 24, 32, 48, 64, 128, 256]

TOP = (0x5E, 0x9E, 0xFF)
BOTTOM = (0x1E, 0x35, 0x63)
ACCENT = (0xFF, 0xB4, 0x54)


def lerp(a, b, t):
    return a + (b - a) * t


def inside_round(x, y, w, r):
    px, py = x + 0.5, y + 0.5
    cx = min(max(px, r), w - r)
    cy = min(max(py, r), w - r)
    dx, dy = px - cx, py - cy
    return dx * dx + dy * dy <= r * r


def point_in_tri(px, py, tri):
    (x1, y1), (x2, y2), (x3, y3) = tri
    d1 = (px - x2) * (y1 - y2) - (x1 - x2) * (py - y2)
    d2 = (px - x3) * (y2 - y3) - (x2 - x3) * (py - y3)
    d3 = (px - x1) * (y3 - y1) - (x3 - x1) * (py - y1)
    neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
    pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
    return not (neg and pos)


def render(size, ss):
    w = size * ss
    buf = bytearray(w * w * 4)
    r = w * 0.235

    for y in range(w):
        t = y / max(1, w - 1)
        cr = int(lerp(TOP[0], BOTTOM[0], t))
        cg = int(lerp(TOP[1], BOTTOM[1], t))
        cb = int(lerp(TOP[2], BOTTOM[2], t))
        row = y * w
        for x in range(w):
            if not inside_round(x, y, w, r):
                continue
            i = (row + x) * 4
            buf[i] = cr
            buf[i + 1] = cg
            buf[i + 2] = cb
            buf[i + 3] = 255

    tri = ((0.395, 0.275), (0.395, 0.725), (0.760, 0.500))
    for y in range(w):
        py = (y + 0.5) / w
        row = y * w
        for x in range(w):
            if not point_in_tri((x + 0.5) / w, py, tri):
                continue
            i = (row + x) * 4
            if buf[i + 3] == 0:
                continue
            buf[i] = ACCENT[0]
            buf[i + 1] = ACCENT[1]
            buf[i + 2] = ACCENT[2]
    return buf, w


def downsample(buf, w, size, ss):
    out = bytearray(size * size * 4)
    n = ss * ss
    for y in range(size):
        for x in range(size):
            rs = gs = bs = a = 0
            for dy in range(ss):
                base = ((y * ss + dy) * w + x * ss) * 4
                for dx in range(ss):
                    i = base + dx * 4
                    al = buf[i + 3]
                    rs += buf[i] * al
                    gs += buf[i + 1] * al
                    bs += buf[i + 2] * al
                    a += al
            j = (y * size + x) * 4
            if a:
                out[j] = rs // a
                out[j + 1] = gs // a
                out[j + 2] = bs // a
                out[j + 3] = a // n
    return out


def bmp_entry(pixels, size):
    """ICO 里每个尺寸是一张 32 位 BMP（含 AND 掩码）。"""
    header = struct.pack(
        "<IiiHHIIiiII",
        40, size, size * 2, 1, 32, 0, size * size * 4, 0, 0, 0, 0)

    rows = bytearray()
    for y in range(size - 1, -1, -1):
        for x in range(size):
            i = (y * size + x) * 4
            rows += bytes((pixels[i + 2], pixels[i + 1], pixels[i], pixels[i + 3]))

    mask_row = ((size + 31) // 32) * 4
    return header + bytes(rows) + bytes(mask_row * size)


def build(out_path):
    images = []
    for size in SIZES:
        ss = 3 if size <= 64 else 2
        buf, w = render(size, ss)
        images.append((size, bmp_entry(downsample(buf, w, size, ss), size)))
        print(f"  画好 {size}x{size}")

    offset = 6 + 16 * len(images)
    head = struct.pack("<HHH", 0, 1, len(images))
    entries = bytearray()
    for size, data in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32,
                               len(data), offset)
        offset += len(data)

    with open(out_path, "wb") as f:
        f.write(head)
        f.write(bytes(entries))
        for _, data in images:
            f.write(data)
    return out_path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    out = root / "app" / "icon.ico"
    print("生成图标……")
    build(out)
    print(f"  完成：{out}  ({out.stat().st_size // 1024} KB)")
