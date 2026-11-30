#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
逐秒帧缓存（第 1 层 · 缓存层）
==============================

原片永远不动。缓存目录里放 1 秒 1 张的 jpg，文件名就是秒数。

为什么是 1 秒 1 张，不是逐帧
--------------------------
60 帧的片子，相邻两帧只差 16 毫秒，人眼看不出，模型也看不出。
一秒钟里真正"变了"的画面通常只有 1~3 个。

所以分工：
    · 逐帧   → 给算法（测切点），不落盘
    · 逐秒   → 给模型（看内容），落盘常驻
    · 某一帧 → grab() 从原片定点取，几百毫秒

缓存目录
--------
    %TEMP%\\refcut-cache\\frames\\<指纹>\\00000.jpg ...
指纹 = 绝对路径 + 文件大小 + 修改时间。原片一改就换目录，永远不会读到旧帧。

对外
----
    probe(video)                     时长/帧率/宽高
    ensure_1fps(video)               建缓存，返回 {count, dir, fps, ...}
    grab(video, t)                   取某一秒（精确到帧）的一帧
    grab_range(video, t0, t1)        取一段的逐帧（第 3 层 · 精确层）
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine  # noqa: E402  ffmpeg/ffprobe 路径与 run()
from core import gpu  # noqa: E402  GPU 优先：解码决策与任务记录

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
CACHE = Path(os.environ.get("REFCUT_CACHE")
             or Path(tempfile.gettempdir()) / "refcut-cache")
FRAMES = CACHE / "frames"

# 缓存帧的长边。480 够模型认人和构图，不够读小字（小字用 grab 取全尺寸）。
LONG_EDGE = 480


def _stamp(path):
    p = Path(path)
    st = p.stat()
    return f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}"


def cache_dir(video, long_edge=LONG_EDGE):
    key = hashlib.sha1(_stamp(video).encode("utf-8")).hexdigest()[:16]
    return FRAMES / f"{key}-{int(long_edge)}"


def _fps_of(text):
    """ffprobe 的 r_frame_rate 是 '50/1' 这种分数。"""
    if not text:
        return 0.0
    m = re.match(r"^\s*(\d+)\s*/\s*(\d+)\s*$", str(text))
    if m:
        num, den = int(m.group(1)), int(m.group(2))
        return num / den if den else 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def probe(video):
    """读时长/帧率/宽高。失败抛 RuntimeError，不猜。"""
    args = [
        engine.FFPROBE, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate,avg_frame_rate:format=duration",
        "-of", "json", str(video),
    ]
    res = engine.run(args, timeout=60)
    if res.returncode != 0:
        raise RuntimeError("ffprobe 读不了这个文件: "
                           + res.stderr.decode("utf-8", "replace")[:300])
    data = json.loads(res.stdout.decode("utf-8", "replace") or "{}")
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}
    duration = 0.0
    for raw in (fmt.get("duration"), stream.get("duration")):
        try:
            duration = float(raw)
            if duration > 0:
                break
        except (TypeError, ValueError):
            continue
    fps = _fps_of(stream.get("avg_frame_rate")) or _fps_of(stream.get("r_frame_rate"))
    return {
        "path": str(Path(video).resolve()),
        "duration": duration,
        "fps": round(fps, 3),
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
    }


def _manifest_path(directory):
    return directory / "manifest.json"


def _read_manifest(directory, info):
    path = _manifest_path(directory)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("source") != info["path"]:
        return None
    if abs(float(data.get("duration") or 0) - info["duration"]) > 0.05:
        return None
    frames = sorted(directory.glob("*.jpg"))
    if len(frames) != int(data.get("count") or 0):
        return None
    return data


def ensure_1fps(video, long_edge=LONG_EDGE, force=False):
    """建（或复用）1 秒 1 张的帧缓存。

    返回 {dir, count, seconds, fps, width, height, duration, cached}
    """
    info = probe(video)
    if info["duration"] <= 0:
        raise RuntimeError("读不到时长，不能建逐秒缓存")
    directory = cache_dir(video, long_edge)
    if not force:
        data = _read_manifest(directory, info)
        if data:
            data["dir"] = str(directory)
            data["cached"] = True
            return data

    directory.mkdir(parents=True, exist_ok=True)
    for old in directory.glob("*.jpg"):
        try:
            old.unlink()
        except OSError:
            pass

    width = info["width"] or long_edge
    target = int(long_edge) if width > int(long_edge) else (width // 2 * 2 or 2)
    def _build(pre):
        return [
            engine.FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            *pre, "-i", str(video),
            "-vf", f"fps=1,scale={target}:-2",
            "-an", "-sn", "-dn",
            "-q:v", "4", "-start_number", "0",
            str(directory / "%05d.jpg"),
        ]

    res = gpu.run_ffmpeg(_build, path=video, kind="stream",
                         task="frames.ensure_1fps", timeout=1800)
    if res.returncode != 0:
        raise RuntimeError("抽帧失败: "
                           + res.stderr.decode("utf-8", "replace")[:400])

    frames = sorted(directory.glob("*.jpg"))
    count = len(frames)
    if count == 0:
        raise RuntimeError("抽帧结果为空，检查这个文件是不是视频")

    data = {
        "source": info["path"],
        "duration": round(info["duration"], 3),
        "fps": info["fps"],
        "width": info["width"],
        "height": info["height"],
        "long_edge": int(long_edge),
        "count": count,
        "seconds": count,
        "dir": str(directory),
        "cached": False,
    }
    _manifest_path(directory).write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def frames_of(data):
    """缓存里的帧，按秒排好：[{second, path}]"""
    directory = Path(data["dir"])
    out = []
    for index, path in enumerate(sorted(directory.glob("*.jpg"))):
        out.append({"second": index, "path": str(path)})
    return out


def grab(video, t, out=None, long_edge=1280):
    """从原片精确取第 t 秒的一帧（第 3 层 · 精确层）。"""
    directory = FRAMES / "_grab"
    directory.mkdir(parents=True, exist_ok=True)
    if out is None:
        out = directory / f"{hashlib.sha1(f'{video}|{t}'.encode()).hexdigest()[:12]}.jpg"
    out = Path(out)
    width = probe(video)["width"] or long_edge
    target = int(long_edge) if width > int(long_edge) else width
    def _build(pre):
        return [
            engine.FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{max(0.0, float(t)):.3f}",
            *pre, "-i", str(video),
            "-frames:v", "1",
            "-vf", f"scale={target}:-2",
            "-q:v", "2",
            str(out),
        ]

    res = gpu.run_ffmpeg(_build, path=video, kind="seek",
                         task="frames.grab", timeout=120)
    if res.returncode != 0 or not out.exists():
        raise RuntimeError("取帧失败: "
                           + res.stderr.decode("utf-8", "replace")[:300])
    return str(out)


def grab_range(video, t0, t1, out_dir=None, long_edge=720):
    """取 [t0, t1] 的逐帧（第 3 层 · 精确层）。t1 不含。

    给切点前后、动作瞬间用。一次最多建议 2 秒（60 帧的片子 = 120 张）。
    """
    t0 = max(0.0, float(t0))
    t1 = max(t0 + 0.001, float(t1))
    if out_dir is None:
        out_dir = FRAMES / "_range" / hashlib.sha1(
            f"{video}|{t0}|{t1}".encode()).hexdigest()[:12]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.jpg"):
        try:
            old.unlink()
        except OSError:
            pass
    width = probe(video)["width"] or long_edge
    target = int(long_edge) if width > int(long_edge) else width
    def _build(pre):
        return [
            engine.FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{t0:.3f}", *pre, "-i", str(video), "-t", f"{t1 - t0:.3f}",
            "-vf", f"scale={target}:-2",
            "-fps_mode", "passthrough", "-q:v", "3", "-start_number", "0",
            str(out_dir / "%05d.jpg"),
        ]

    res = gpu.run_ffmpeg(_build, path=video, kind="stream",
                         task="frames.grab_range", timeout=600)
    if res.returncode != 0:
        raise RuntimeError("逐帧提取失败: "
                           + res.stderr.decode("utf-8", "replace")[:300])
    return [str(p) for p in sorted(out_dir.glob("*.jpg"))]


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="逐秒帧缓存")
    parser.add_argument("video")
    parser.add_argument("--long-edge", type=int, default=LONG_EDGE)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    data = ensure_1fps(args.video, long_edge=args.long_edge, force=args.force)
    print(json.dumps(data, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
