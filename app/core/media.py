#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
素材层（内核）
==============

给界面和渲染提供素材信息：时长/分辨率/帧率、缩略图、缩略图条、音频波形。

全都带磁盘缓存，同一个文件第二次打开是瞬间的。缓存目录默认
`%TEMP%\\refcut-cache`，可以用环境变量 REFCUT_CACHE 改。

只依赖 ffmpeg，不需要 numpy / Pillow。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from array import array
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine  # noqa: E402  ffmpeg 路径与 run()

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
CACHE = Path(os.environ.get("REFCUT_CACHE")
             or Path(tempfile.gettempdir()) / "refcut-cache")
CACHE.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 缓存

def _stamp(path):
    p = Path(path)
    try:
        st = p.stat()
        raw = f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        raw = str(path)
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]


def _cache_path(path, tag, ext):
    folder = CACHE / _stamp(path)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{tag}.{ext}"


def _uri(path):
    """图片地址。WebView2 不认 file://，必须走本地 HTTP 服务。"""
    if not path or not Path(path).exists():
        return ""
    try:
        from core import httpserver
        return httpserver.url_for(path)
    except Exception:
        pass
    try:
        return Path(path).as_uri()
    except ValueError:
        return ""


def _run(args, timeout=None):
    kwargs = {"capture_output": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.run(args, **kwargs)


def _decode_frame(path, t, width, out, task):
    """取一帧并落盘。解码走 GPU 决策，失败退回 CPU。"""
    try:
        from core import gpu
        gpu.run_ffmpeg(
            lambda pre: [engine.FFMPEG, "-y", "-v", "error",
                         "-ss", f"{float(t):.3f}", *pre, "-i", str(path),
                         "-frames:v", "1", "-vf", f"scale={width}:-2",
                         str(out)],
            path=path, kind="seek", task=task, timeout=120)
    except Exception:
        _run([engine.FFMPEG, "-y", "-v", "error", "-ss", f"{float(t):.3f}",
              "-i", str(path), "-frames:v", "1", "-vf", f"scale={width}:-2",
              str(out)])
    return out


# ---------------------------------------------------------------- 探测

def info(path, refresh=False):
    """素材信息。带缓存。"""
    path = str(path)
    out = _cache_path(path, "info", "json")
    if out.exists() and not refresh:
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except Exception:
            pass
    data = engine.probe(path)
    data.update({"path": path, "name": Path(path).name,
                 "size": Path(path).stat().st_size if Path(path).exists() else 0})
    data["kind"] = _kind_of(path, data)
    out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _kind_of(path, data):
    """判断素材种类。

    以前只看「有没有宽高」：mp3 的 width/height 是 0，被归成 video，
    媒体池显示 0.0s 没缩略图，clipAt() 还会把它当视频选出来黑屏。
    现在三条判据按顺序来：图片扩展名 → 有画面尺寸 → 纯音频。
    """
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if data.get("width") and data.get("height"):
        return "video"
    if ext in AUDIO_EXT or data.get("hasAudio"):
        return "audio"
    return "video"


def is_media(path):
    ext = Path(path).suffix.lower()
    return ext in {".mp4", ".mov", ".mkv", ".avi", ".flv", ".ts", ".m4v",
                   ".webm", ".wmv", ".mp3", ".wav", ".m4a", ".aac", ".flac",
                   ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


# ---------------------------------------------------------------- 缩略图

def thumb(path, t=1.0, width=320):
    """一帧缩略图，返回 file:// 地址。"""
    path = str(path)
    meta = info(path)
    dur = float(meta.get("duration") or 0)
    if dur and t >= dur:
        t = max(0.0, dur * 0.5)
    out = _cache_path(path, f"thumb_{int(t * 100)}_{width}", "jpg")
    if not out.exists():
        _decode_frame(path, t, width, out, "media.thumb")
    return _uri(out) if out.exists() else ""


def filmstrip(path, count=12, width=120, height=68, refresh=False, start=None, dur=None):
    """
    一整条缩略图（一张雪碧图），时间轴上铺在片段里用。

    start / dur 指定这一段素材的时间窗：深度放大时整条素材塞进一张图会
    """
    path = str(path)
    meta = info(path)
    total = float(meta.get("duration") or 0)
    if not total:
        return {"uri": "", "count": 0, "interval": 0}
    t0 = max(0.0, float(start or 0))
    span = float(dur or 0) or (total - t0)
    span = min(span, max(0.0, total - t0))
    if span <= 0:
        t0, span = 0.0, total
    count = max(2, min(60, int(count)))
    out = _cache_path(path, f"strip_{count}_{width}x{height}_{t0:.2f}_{span:.2f}", "jpg")
    if refresh or not out.exists():
        if not _filmstrip_seek(path, span, count, width, height, out, t0):
            # 兜底：老办法整段解码。4K 长片要几十秒，只在 seek 版失败时用。
            fps = count / span
            _run([engine.FFMPEG, "-y", "-v", "error", "-ss", f"{t0:.3f}", "-t", f"{span:.3f}", "-i", path,
                  "-vf", (f"fps={fps:.6f},scale={width}:{height}:force_original_aspect_ratio=increase,"
                          f"crop={width}:{height},tile={count}x1"),
                  "-frames:v", "1", "-q:v", "4", str(out)], timeout=180)
    if not out.exists():
        return {"uri": "", "count": 0, "interval": 0}
    return {"uri": _uri(out), "count": count,
            "interval": round(span / count, 4), "duration": total,
            "start": round(t0, 3), "span": round(span, 3)}


def _filmstrip_seek(path, dur, count, width, height, out, start=0.0):
    """每帧单独 -ss 定位，只解一帧，最后一次 hstack 拼成一条。

    为什么不用 fps+tile：那要整片解码。4K HEVC 220 秒实测 63 秒，
    时间轴要等一分钟才有胶片。按时间点 seek 只要 1~2 秒。
    """
    times = [start + dur * (i + 0.5) / count for i in range(count)]
    args = [engine.FFMPEG, "-y", "-v", "error"]
    for t in times:
        args += ["-ss", f"{t:.3f}", "-i", path]
    chains = [
        f"[{i}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1[v{i}]"
        for i in range(count)
    ]
    labels = "".join(f"[v{i}]" for i in range(count))
    graph = ";".join(chains) + f";{labels}hstack=inputs={count}[out]"
    args += ["-filter_complex", graph, "-map", "[out]",
             "-frames:v", "1", "-q:v", "4", str(out)]
    try:
        _run(args, timeout=60)
    except Exception:
        return False
    return out.exists()


def contact_sheet(path, count=9, width=240, refresh=False):
    """九宫格预览，导入时给用户看一眼。"""
    path = str(path)
    out = _cache_path(path, f"sheet_{count}", "jpg")
    if refresh or not out.exists():
        vf = (f"fps={count / max(1.0, float(info(path).get('duration') or 1)):.6f},"
              f"scale={width}:-2,tile=3x{max(1, count // 3)}")
        try:
            from core import gpu
            gpu.run_ffmpeg(
                lambda pre: [engine.FFMPEG, "-y", "-v", "error", *pre,
                             "-i", path, "-vf", vf, "-frames:v", "1", str(out)],
                path=path, kind="stream", task="media.contact_sheet", timeout=180)
        except Exception:
            _run([engine.FFMPEG, "-y", "-v", "error", "-i", path,
                  "-vf", vf, "-frames:v", "1", str(out)], timeout=180)
    return _uri(out) if out.exists() else ""


def frame_at(path, t, width=960):
    """按秒抽一帧（预览用）。"""
    path = str(path)
    key = f"f_{int(float(t) * 100)}_{width}"
    out = _cache_path(path, key, "jpg")
    if not out.exists():
        _decode_frame(path, float(t), width, out, "media.frame_at")
    return _uri(out) if out.exists() else ""


# ---------------------------------------------------------------- 波形

def waveform(path, buckets=1200, start=None, dur=None, sr=8000, refresh=False):
    """
    音频波形。返回 [min, max] 列表，取值 -1~1，长度 = buckets。

    解码成 8k 单声道再统计，一个 4K 长片也只要一两秒。
    """
    path = str(path)
    meta = info(path)
    if not meta.get("hasAudio"):
        return []
    buckets = max(32, min(8000, int(buckets)))
    tag = f"wave_{buckets}"
    if start is not None or dur is not None:
        tag += f"_{int((start or 0) * 10)}_{int((dur or 0) * 10)}"
    out = _cache_path(path, tag, "json")
    if out.exists() and not refresh:
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except Exception:
            pass

    args = [engine.FFMPEG, "-v", "error"]
    if start:
        args += ["-ss", f"{float(start):.3f}"]
    args += ["-i", path]
    if dur:
        args += ["-t", f"{float(dur):.3f}"]
    args += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    p = _run(args, timeout=300)
    raw = p.stdout or b""
    if not raw:
        return []
    pcm = array("h")
    pcm.frombytes(raw[: len(raw) // 2 * 2])
    n = len(pcm)
    if not n:
        return []
    step = max(1, n // buckets)
    peaks = []
    for i in range(0, n, step):
        chunk = pcm[i:i + step]
        if not chunk:
            continue
        lo = min(chunk) / 32768.0
        hi = max(chunk) / 32768.0
        peaks.append([round(lo, 3), round(hi, 3)])
        if len(peaks) >= buckets:
            break
    out.write_text(json.dumps(peaks), encoding="utf-8")
    return peaks


def loudness(path, hop=0.5, start=None, dur=None):
    """每 hop 秒一个 RMS，用来判断哪里吵哪里静。"""
    path = str(path)
    out = _cache_path(path, f"rms_{int(hop * 100)}", "json")
    if out.exists():
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except Exception:
            pass
    sr = 8000
    args = [engine.FFMPEG, "-v", "error"]
    if start:
        args += ["-ss", f"{float(start):.3f}"]
    args += ["-i", path]
    if dur:
        args += ["-t", f"{float(dur):.3f}"]
    args += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    raw = (_run(args, timeout=300).stdout or b"")
    pcm = array("h")
    pcm.frombytes(raw[: len(raw) // 2 * 2])
    win = max(1, int(sr * hop))
    vals = []
    for i in range(0, len(pcm), win):
        chunk = pcm[i:i + win]
        if not chunk:
            continue
        s = 0.0
        for v in chunk:
            s += float(v) * float(v)
        vals.append(round((s / len(chunk)) ** 0.5 / 32768.0, 4))
    out.write_text(json.dumps(vals), encoding="utf-8")
    return vals


def cache_size():
    total = 0
    for p in CACHE.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total


def clear_cache():
    for p in sorted(CACHE.rglob("*"), reverse=True):
        try:
            p.unlink() if p.is_file() else p.rmdir()
        except OSError:
            pass
