#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
拼图（第 2 层 · 理解层 / 第 3 层 · 精确层）
============================================

把一帧一帧的图拼成「一页」，每格底下烧上时间码，交给多模态模型看。

常数照抄 ChatCut（`file-ref-args.js` 的 computeStitchLayout / getCellLabelStyle）：

    FRAME_GRID_MAX_LONG_EDGE = 1568     整页长边上限
    FRAME_PREVIEW_MAX_COUNT  = 25       单页格数上限（精确层用）
    FRAME_CAPTION_HEIGHT     = 28       每格下面那条标签带
    标签底 #eeeeee / 字 #111111 / monospace 18px / padding 5
    JPEG quality = 80

排版算法也照抄：枚举 1..N 列，选出「单格最宽」的那个排列，
而不是写死 5x5。这样 10 格会排成 5x2，不会排成 4x3 留两个空。

两种页
------
理解层（1 秒 1 张）：30 格一页 = 30 秒一页，标签 MM:SS
精确层（原生逐帧）：按帧率对齐整秒
    24 帧 → 24 格/页 = 1 秒
    25 帧 → 25 格/页 = 1 秒
    30 帧 → 30 格/页 = 1 秒
    50 帧 → 25 格/页 = 半秒
    60 帧 → 20 格/页 = 1/3 秒
    标签 SS.mmm（照抄 ChatCut 的 3 位小数）
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core import frames as _frames  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError as exc:  # pragma: no cover
    raise SystemExit("需要 Pillow：python -m pip install pillow") from exc

# ---------------------------------------------------------------- 照抄的常数

FRAME_GRID_MAX_LONG_EDGE = 1568
FRAME_PREVIEW_MAX_COUNT = 25
FRAME_CAPTION_HEIGHT = 28
JPEG_QUALITY = 80

LABEL_BOX = (238, 238, 238)      # #eeeeee
LABEL_INK = (17, 17, 17)         # #111111
LABEL_SIZE = 18
LABEL_PAD = 5

FOOTER_HEIGHT = 34
FOOTER_BG = (27, 27, 27)
FOOTER_INK = (232, 232, 232)

FONT_MONO = [
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/Cour.ttf",
    "C:/Windows/Fonts/arial.ttf",
]
FONT_UI = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/arial.ttf",
]

# 理解层：一格 = 1 秒，一页 30 格 = 30 秒
UNDERSTAND_CELLS = 30


def _font(candidates, size):
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


# ---------------------------------------------------------------- 排版（照抄）

def stitch_layout(comp_w, comp_h, count, max_long_edge=FRAME_GRID_MAX_LONG_EDGE,
                  draw_labels=True):
    """ChatCut computeStitchLayout 的逐行移植。

    枚举列数，选出单格最宽的那个；标签带高度算进行高里。
    """
    if count < 1:
        raise ValueError("count 必须 >= 1")
    aspect = float(comp_w) / float(comp_h)
    caption = FRAME_CAPTION_HEIGHT if draw_labels else 0
    grid = {"cols": 1, "rows": count}
    cell_width = 0
    for cols in range(1, count + 1):
        rows = -(-count // cols)
        candidate = int(min(
            max_long_edge / cols,
            (int(max_long_edge / rows) - caption) * aspect,
        ))
        if candidate > cell_width:
            cell_width = candidate
            grid = {"cols": cols, "rows": rows}
    if cell_width < 1:
        raise ValueError("尺寸算不出来，检查 comp_w/comp_h")
    image_height = max(1, int(cell_width / aspect))
    cell_height = image_height + caption
    return {
        "captionHeight": caption,
        "cellWidth": cell_width,
        "imageHeight": image_height,
        "cellHeight": cell_height,
        "width": cell_width * grid["cols"],
        "height": cell_height * grid["rows"],
        "grid": grid,
        "cells": [{"col": i % grid["cols"], "row": i // grid["cols"]}
                  for i in range(count)],
    }


def cells_for_fps(fps):
    """精确层：让一页正好覆盖整数秒。

    返回 (每页格数, 每页覆盖秒数)。
    """
    try:
        value = float(fps or 30)
    except (TypeError, ValueError):
        value = 30.0
    # 23.976 / 29.97 / 59.94 都按整数帧率算
    rounded = int(round(value))
    if rounded in (24, 25, 30):
        return rounded, 1.0
    if rounded in (48, 50):
        return 25, 25.0 / rounded
    if rounded >= 55:
        return 20, 20.0 / rounded
    if rounded <= 12:
        return rounded, 1.0
    return 25, 25.0 / rounded


# ---------------------------------------------------------------- 时间标签

def label_mmss(second):
    second = int(second)
    return f"{second // 60:02d}:{second % 60:02d}"


def label_seconds(value):
    """照抄 ChatCut：`(ms/1000).toFixed(3) + 's'`"""
    return f"{float(value):.3f}s"


# ---------------------------------------------------------------- 拼页

def _compose(entries, comp_w, comp_h, out_path, footer=None,
             max_long_edge=FRAME_GRID_MAX_LONG_EDGE):
    """entries: [{path, label}]。返回页面信息。"""
    layout = stitch_layout(comp_w, comp_h, len(entries),
                           max_long_edge=max_long_edge,
                           draw_labels=True)
    footer_h = FOOTER_HEIGHT if footer else 0
    canvas = Image.new("RGB", (layout["width"], layout["height"] + footer_h),
                       (0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    font = _font(FONT_MONO, LABEL_SIZE)
    cell_w = layout["cellWidth"]
    image_h = layout["imageHeight"]
    cap_h = layout["captionHeight"]

    for index, entry in enumerate(entries):
        cell = layout["cells"][index]
        left = cell["col"] * cell_w
        top = cell["row"] * layout["cellHeight"]
        with Image.open(entry["path"]) as raw:
            picture = raw.convert("RGB").resize((cell_w, image_h),
                                                Image.LANCZOS)
        canvas.paste(picture, (left, top))
        if cap_h:
            band_top = top + image_h
            draw.rectangle([left, band_top, left + cell_w, band_top + cap_h],
                           fill=LABEL_BOX)
            draw.text((left + LABEL_PAD, band_top + cap_h / 2),
                      entry["label"], font=font, fill=LABEL_INK, anchor="lm")

    if footer:
        top = layout["height"]
        draw.rectangle([0, top, layout["width"], top + footer_h],
                       fill=FOOTER_BG)
        draw.text((10, top + footer_h / 2), footer,
                  font=_font(FONT_UI, 20), fill=FOOTER_INK, anchor="lm")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return {
        "path": str(out_path),
        "width": canvas.width,
        "height": canvas.height,
        "grid": layout["grid"],
        "cellWidth": layout["cellWidth"],
        "imageHeight": layout["imageHeight"],
        "count": len(entries),
    }


def build_understanding(video, out_dir, cells=UNDERSTAND_CELLS,
                        long_edge=480, footer=True, limit=None):
    """理解层：1 秒 1 张，30 格一页。返回 {pages:[...], ...}"""
    data = _frames.ensure_1fps(video, long_edge=long_edge)
    items = _frames.frames_of(data)
    if limit:
        items = items[:int(limit)]
    if not items:
        raise RuntimeError("没有帧可拼")
    comp_w = data["width"] or 1920
    comp_h = data["height"] or 1080
    total_pages = -(-len(items) // int(cells))
    pages = []
    for page_index in range(total_pages):
        chunk = items[page_index * cells:(page_index + 1) * cells]
        entries = [{"path": item["path"], "label": label_mmss(item["second"])}
                   for item in chunk]
        first = chunk[0]["second"]
        last = chunk[-1]["second"]
        text = (f"第 {page_index + 1}/{total_pages} 页 · "
                f"{label_mmss(first)} – {label_mmss(last)} · "
                f"每格 1 秒 · 共 {data['count']} 秒")
        out = Path(out_dir) / f"understand-{page_index + 1:02d}.jpg"
        info = _compose(entries, comp_w, comp_h, out,
                        footer=text if footer else None)
        info["firstSecond"] = first
        info["lastSecond"] = last
        pages.append(info)
    return {
        "mode": "understanding",
        "source": data["source"],
        "fps": data["fps"],
        "width": comp_w,
        "height": comp_h,
        "seconds": data["count"],
        "cells": int(cells),
        "pages": pages,
        "framesDir": data["dir"],
    }


def build_precise(video, t0, t1, out_dir, long_edge=720, footer=True):
    """精确层：某一秒的逐帧，按帧率对齐整秒。"""
    info = _frames.probe(video)
    fps = info["fps"] or 30.0
    cells, span = cells_for_fps(fps)
    paths = _frames.grab_range(video, t0, t1, long_edge=long_edge)
    if not paths:
        raise RuntimeError("这一段没有取到帧")
    comp_w = info["width"] or 1920
    comp_h = info["height"] or 1080
    entries = []
    for index, path in enumerate(paths):
        entries.append({"path": path,
                        "label": label_seconds(float(t0) + index / fps)})
    total_pages = -(-len(entries) // cells)
    pages = []
    for page_index in range(total_pages):
        chunk = entries[page_index * cells:(page_index + 1) * cells]
        start = float(t0) + (page_index * cells) / fps
        end = start + (len(chunk) - 1) / fps
        text = (f"第 {page_index + 1}/{total_pages} 页 · "
                f"{label_seconds(start)} – {label_seconds(end)} · "
                f"{fps:g} 帧 · 每页 {cells} 格")
        out = Path(out_dir) / f"precise-{page_index + 1:02d}.jpg"
        page = _compose(chunk, comp_w, comp_h, out,
                        footer=text if footer else None)
        page["startSeconds"] = round(start, 3)
        page["endSeconds"] = round(end, 3)
        pages.append(page)
    return {
        "mode": "precise",
        "source": info["path"],
        "fps": fps,
        "cells": cells,
        "secondsPerPage": round(span, 4),
        "frames": len(entries),
        "pages": pages,
    }


# ---------------------------------------------------------------- 节奏条

def structure(video, out_path, long_edge=480):
    """用缓存里的 1 秒帧算「画面变化量」，画成一条带峰值的节奏条。

    这就是切点的粗定位：柱子高 = 这一秒和上一秒差得多。
    """
    data = _frames.ensure_1fps(video, long_edge=long_edge)
    items = _frames.frames_of(data)
    small = []
    for item in items:
        with Image.open(item["path"]) as raw:
            small.append(list(raw.convert("L").resize((64, 36)).getdata()))

    diffs = [0.0]
    for index in range(1, len(small)):
        prev, cur = small[index - 1], small[index]
        total = sum(abs(a - b) for a, b in zip(prev, cur))
        diffs.append(total / len(cur))

    peak = max(diffs) or 1.0
    values = [d / peak for d in diffs]
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    cut_at = mean + 1.5 * (var ** 0.5)

    width = FRAME_GRID_MAX_LONG_EDGE
    plot_h = 200
    axis_h = 40
    canvas = Image.new("RGB", (width, plot_h + axis_h), (16, 16, 16))
    draw = ImageDraw.Draw(canvas)
    step = width / max(1, len(values))
    for index, value in enumerate(values):
        x0 = int(index * step)
        x1 = max(x0 + 1, int((index + 1) * step) - 1)
        height = max(1, int(value * (plot_h - 8)))
        color = (222, 74, 58) if value >= cut_at else (208, 170, 86)
        draw.rectangle([x0, plot_h - height, x1, plot_h - 1], fill=color)

    # 每秒一根细线，每 10 秒标一次
    for second in range(0, len(values), 10):
        x = int(second * step)
        draw.line([x, plot_h, x, plot_h + 6], fill=(120, 120, 120))
        draw.text((x + 4, plot_h + 8), label_mmss(second),
                  font=_font(FONT_MONO, 16), fill=(170, 170, 170))
    draw.text((10, 10),
              f"画面变化量 · 共 {len(values)} 秒 · 红线 = 切点候选（阈值 {cut_at:.2f}）",
              font=_font(FONT_UI, 18), fill=(230, 230, 230))

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=85, optimize=True)
    return {
        "path": str(out_path),
        "seconds": len(values),
        "threshold": round(cut_at, 4),
        "cuts": [index for index, value in enumerate(values) if value >= cut_at],
    }


# ---------------------------------------------------------------- 命令行

def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="逐秒拼图 / 逐帧拼图 / 节奏条")
    parser.add_argument("video")
    parser.add_argument("--out", default="docs/sheets")
    parser.add_argument("--cells", type=int, default=UNDERSTAND_CELLS)
    parser.add_argument("--long-edge", type=int, default=480)
    parser.add_argument("--precise", nargs=2, type=float, metavar=("T0", "T1"))
    parser.add_argument("--structure", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args(argv)

    out_dir = Path(args.out)
    result = {}
    if args.precise:
        result["precise"] = build_precise(args.video, args.precise[0],
                                          args.precise[1], out_dir)
    else:
        result["understanding"] = build_understanding(
            args.video, out_dir, cells=args.cells,
            long_edge=args.long_edge, limit=args.limit)
    if args.structure:
        result["structure"] = structure(
            args.video, out_dir / "structure.jpg", long_edge=args.long_edge)

    index = out_dir / "index.json"
    index.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
