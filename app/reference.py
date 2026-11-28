#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""参考视频 → RefCut 模板

只测量 ffprobe / ffmpeg 真能给出的东西：

    时长、画幅、帧率、码率
    场景切点、镜头长度、平均镜头、每分钟切点、最短/最长镜头
    前 3 秒切点数（钩子强度）
    10% / 50% / 90% 三帧的平均色（scale=1:1 + rgb24，不依赖 PIL）
    有音轨时的 mean_volume / max_volume（volumedetect）
    内嵌字幕流（ffprobe stream 列表）

不做的：文案语义、人物/物体/情绪识别、BPM 猜测、硬字幕/花字 OCR。
这些字段要么不出现，要么明确写 detected=False + reason。

用法：

    python -m app.reference <video> [--out DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib
from datetime import datetime
from pathlib import Path

try:
    from . import engine as _engine
except ImportError:  # 直接 `python app\reference.py` 时走这里
    try:
        import engine as _engine
    except ImportError:
        _engine = None


CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

FFMPEG = getattr(_engine, "FFMPEG", None) or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = getattr(_engine, "FFPROBE", None) or shutil.which("ffprobe") or "ffprobe"

DEFAULT_THRESHOLD = 0.22
SCENE_FALLBACK_THRESHOLD = 0.35
PALETTE_RATIOS = (0.10, 0.50, 0.90)

_RESERVED_NAMES = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


# ---------------------------------------------------------------- 进程

def _run(args, timeout=180):
    kwargs = {"capture_output": True, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    try:
        return subprocess.run([str(a) for a in args], **kwargs)
    except FileNotFoundError as exc:
        raise RuntimeError(f"找不到可执行文件：{args[0]}") from exc


def _text(data):
    if not data:
        return ""
    return data.decode("utf-8", "ignore")


def _ratio(value, default=0.0):
    try:
        text = str(value)
        if "/" in text:
            a, b = text.split("/", 1)
            return float(a) / float(b) if float(b) else default
        return float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return default


# ---------------------------------------------------------------- 探测

def _probe(path):
    cmd = [
        FFPROBE, "-v", "error", "-show_entries",
        "format=duration,size,bit_rate:"
        "stream=index,codec_type,codec_name,width,height,"
        "r_frame_rate,avg_frame_rate,bit_rate,duration:"
        "stream_tags=language,title",
        "-of", "json", str(path),
    ]
    p = _run(cmd, timeout=60)
    if p.returncode != 0:
        raise RuntimeError(
            "ffprobe 读取失败：" + (_text(p.stderr)[-400:] or f"exit {p.returncode}")
        )
    data = json.loads(_text(p.stdout) or "{}")
    fmt = data.get("format") or {}
    streams = data.get("streams") or []

    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    duration = 0.0
    for raw in (fmt.get("duration"), video.get("duration")):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            duration = value
            break

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    fps = _ratio(video.get("r_frame_rate")) or _ratio(video.get("avg_frame_rate"))

    bitrate = 0
    for raw in (fmt.get("bit_rate"), video.get("bit_rate")):
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            continue
        if value > 0:
            bitrate = value
            break
    if bitrate <= 0 and duration > 0:
        try:
            bitrate = int(float(fmt.get("size") or 0) * 8 / duration)
        except (TypeError, ValueError):
            bitrate = 0

    subtitle_streams = []
    for stream in subs:
        tags = stream.get("tags") or {}
        subtitle_streams.append({
            "index": stream.get("index"),
            "codec": stream.get("codec_name"),
            "language": tags.get("language"),
            "title": tags.get("title"),
        })

    return {
        "duration": duration,
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "has_audio": bool(audios),
        "has_video": bool(video),
        "bitrate": bitrate,
        "size": int(float(fmt.get("size") or 0) or 0),
        "audio_streams": len(audios),
        "subtitle_streams": subtitle_streams,
    }


# ---------------------------------------------------------------- 切点

def _clean_cuts(raw, duration):
    items = sorted(
        (float(t), float(score))
        for t, score in raw
        if t is not None and float(t) > 0.02
        and (duration <= 0 or float(t) < duration - 0.02)
    )
    merged = []
    for t, score in items:
        if merged and t - merged[-1][0] <= 0.35:
            if score > merged[-1][1]:
                merged[-1] = (t, score)
        else:
            merged.append((t, score))
    return merged


def _scene_cuts(path, duration, threshold):
    """优先复用项目已有的 engine.scene_cuts；失败再走 ffmpeg showinfo。"""
    if _engine is not None and hasattr(_engine, "scene_cuts"):
        try:
            raw = [(float(t), float(score))
                   for t, score in _engine.scene_cuts(str(path), threshold)]
            return _clean_cuts(raw, duration), "engine.scene_cuts"
        except Exception:
            pass

    vf = f"scale=480:-2,select='gt(scene,{SCENE_FALLBACK_THRESHOLD})',showinfo"
    cmd = [FFMPEG, "-hide_banner", "-i", str(path), "-vf", vf,
           "-an", "-f", "null", "-"]
    timeout = max(120, min(900, int(max(duration, 1.0) * 4)))
    p = _run(cmd, timeout=timeout)
    text = _text(p.stderr)
    raw = [(float(m.group(1)), 0.0)
           for m in re.finditer(r"pts_time:\s*([0-9.]+)", text)]
    source = "ffmpeg.showinfo(fallback)"
    if p.returncode != 0:
        source += f", exit {p.returncode}"
    return _clean_cuts(raw, duration), source


def _scenes(cut_times, duration):
    if duration <= 0:
        return [], []
    bounds = [0.0] + [t for t in cut_times if 0 < t < duration] + [duration]
    scenes, lengths = [], []
    for start, end in zip(bounds, bounds[1:]):
        length = end - start
        if length <= 0.01:
            continue
        scenes.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "dur": round(length, 2),
        })
        lengths.append(length)
    return scenes, lengths


# ---------------------------------------------------------------- 画面

def _color_at(path, t):
    cmd = [
        FFMPEG, "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(path),
        "-frames:v", "1", "-an", "-vf", "scale=1:1",
        "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
    ]
    p = _run(cmd, timeout=60)
    if p.returncode != 0:
        return None, (_text(p.stderr)[-200:] or f"exit {p.returncode}")
    data = p.stdout or b""
    if len(data) < 3:
        return None, f"只拿到 {len(data)} 字节"
    r, g, b = data[0], data[1], data[2]
    return f"#{r:02X}{g:02X}{b:02X}", None


# ---------------------------------------------------------------- 声音

def _audio_stats(path):
    cmd = [
        FFMPEG, "-hide_banner", "-nostats", "-i", str(path),
        "-vn", "-af", "volumedetect", "-f", "null", "-",
    ]
    p = _run(cmd, timeout=300)
    text = _text(p.stderr)
    mean = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", text)
    peak = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", text)
    if not mean:
        return {
            "present": True,
            "mean_db": None,
            "max_db": None,
            "reason": "volumedetect 未返回 mean_volume",
            "bpm": None,
            "bpm_reason": "按要求不猜 BPM",
        }
    return {
        "present": True,
        "mean_db": round(float(mean.group(1)), 2),
        "max_db": round(float(peak.group(1)), 2) if peak else None,
        "reason": None,
        "bpm": None,
        "bpm_reason": "按要求不猜 BPM",
    }


def _subtitle_info(info):
    streams = info.get("subtitle_streams") or []
    if streams:
        languages = sorted({
            str(s.get("language")) for s in streams if s.get("language")
        })
        return {
            "detected": True,
            "kind": "soft-stream",
            "count": len(streams),
            "languages": languages,
            "streams": streams,
            "reason": "检测到内嵌字幕流（可读取字幕轨，不是 OCR）",
        }
    return {
        "detected": False,
        "kind": "none",
        "count": 0,
        "languages": [],
        "streams": [],
        "reason": "未检测到字幕流；硬字幕/花字需要 OCR 或逐帧识别，本地未做，因此不判断",
    }


# ---------------------------------------------------------------- 关键帧

def _keyframes(path, duration, limit=40):
    """ffprobe 的 I 帧时间戳；长片只均匀抽 40 个，保留首尾。"""
    cmd = [
        FFPROBE, "-v", "error", "-select_streams", "v:0",
        "-skip_frame", "nokey", "-show_entries", "frame=pts_time",
        "-of", "csv=p=0", str(path),
    ]
    p = _run(cmd, timeout=60)
    if p.returncode != 0:
        return []

    times = []
    for line in _text(p.stdout).splitlines():
        text = line.strip().rstrip(",")
        if not text:
            continue
        try:
            t = float(text.split(",")[0])
        except ValueError:
            continue
        if t < 0 or (duration > 0 and t >= duration):
            continue
        times.append(t)

    times = sorted({round(t, 3) for t in times})
    if len(times) > limit:
        step = (len(times) - 1) / (limit - 1)
        times = sorted({times[round(i * step)] for i in range(limit)})
    return times


# ---------------------------------------------------------------- 结构

def _aspect_label(width, height):
    if not width or not height:
        return "未知画幅"
    ratio = width / height
    if ratio < 0.85:
        return f"竖屏 {width}×{height}"
    if ratio > 1.25:
        return f"横屏 {width}×{height}"
    return f"方形 {width}×{height}"


def _hook_info(duration, hook_cuts):
    window = min(3.0, duration) if duration > 0 else 0.0
    if 0 < duration < 3.0:
        strength = "视频不足3秒"
    elif hook_cuts >= 4:
        strength = "强"
    elif hook_cuts >= 2:
        strength = "中"
    elif hook_cuts == 1:
        strength = "弱"
    else:
        strength = "无快切"
    return {
        "window": round(window, 2),
        "cuts": hook_cuts,
        "strength": strength,
        "basis": "前 3 秒内的场景切点计数，非语义判断",
    }


def _estimate_minutes(duration, shots, factor=1.0):
    base = max(0.0, float(duration or 0)) / 60.0 * 1.5
    base += max(1, int(shots or 0)) * 0.25
    return max(1, int(round(base * factor)))


def _concepts(duration, width, height, scenes, avg, cpm, hook_cuts, palette):
    count = len(scenes)
    aspect = _aspect_label(width, height)
    palette_note = " / ".join(palette) if palette else None
    base = _estimate_minutes(duration, count, 1.0)
    fast = _estimate_minutes(duration, count, 1.15)
    slow = _estimate_minutes(duration, count, 0.9)

    common_kept = [f"画幅（{aspect}）"]
    if palette_note:
        common_kept.append(f"主色调（{palette_note}）")

    concepts = []

    if cpm > 0:
        concepts.append({
            "name": "同节奏换题",
            "angle": (
                f"按实测 {cpm:.1f} 次/分钟、平均镜头 {avg:.2f}s 复刻切点密度，"
                f"共 {count} 个镜头；只换主题与画面，不改节奏"
            ),
            "kept": [
                f"切点密度 {cpm:.1f} 次/分钟",
                f"平均镜头 {avg:.2f}s",
                *common_kept,
            ],
            "changed": ["主题", "人物/场景", "文案"],
            "cost_estimate": f"本机 0 元 / 约 {base} 分钟",
        })
    else:
        concepts.append({
            "name": "单镜头换题",
            "angle": (
                f"实测没有切点，单镜头 {duration:.2f}s；保留长镜头和画幅，"
                f"换主题后按需补 2–3 个切点"
            ),
            "kept": [f"单镜头 {duration:.2f}s", *common_kept],
            "changed": ["主题", "人物/场景", "文案"],
            "cost_estimate": f"本机 0 元 / 约 {base} 分钟",
        })

    if hook_cuts < 3:
        target = min(5, hook_cuts + 2)
        concepts.append({
            "name": "前3秒补钩",
            "angle": (
                f"前 3 秒实测 {hook_cuts} 个切点，补到约 {target} 个；"
                f"正片维持 {cpm:.1f} 次/分钟，先把前 3 秒的划走率压下来"
            ),
            "kept": [f"前 3 秒 {hook_cuts} 个切点", f"画幅（{aspect}）"],
            "changed": ["主题", "前 3 秒剪辑密度", "旁白方式"],
            "cost_estimate": f"本机 0 元 / 约 {fast} 分钟",
        })
    else:
        target = round(max(avg * 1.6, avg + 0.5), 2)
        concepts.append({
            "name": "快钩子慢正片",
            "angle": (
                f"保留前 3 秒 {hook_cuts} 个快切，正片镜头从 {avg:.2f}s 拉到约 {target}s，"
                f"形成快钩子 / 慢叙事"
            ),
            "kept": [f"前 3 秒 {hook_cuts} 个切点", f"画幅（{aspect}）"],
            "changed": ["主题", "正片剪辑密度", "旁白方式"],
            "cost_estimate": f"本机 0 元 / 约 {fast} 分钟",
        })

    slow_avg = round(max(avg * 1.6, avg + 0.5), 2) if avg > 0 else round(max(duration, 3.0), 2)
    slow_cpm = round(60.0 / slow_avg, 1) if slow_avg > 0 else 0.0
    slow_kept = [f"画幅（{aspect}）"]
    if palette_note:
        slow_kept.append(f"主色调（{palette_note}）")
    concepts.append({
        "name": "慢剪留白版" if avg < 4 else "长镜头叙事版",
        "angle": (
            f"把平均镜头从 {avg:.2f}s 拉到约 {slow_avg}s（约 {slow_cpm} 次/分钟），"
            f"保留画幅与主色，适合口播 / 访谈 / 情绪段落"
        ),
        "kept": slow_kept,
        "changed": ["主题", "剪辑密度", "旁白方式"],
        "cost_estimate": f"本机 0 元 / 约 {slow} 分钟",
    })

    return concepts[:3]


# ---------------------------------------------------------------- 主分析

def analyze_reference(path, threshold=DEFAULT_THRESHOLD):
    """分析参考视频，返回可直接给模板使用的字典。

    只写实测字段；语义、BPM、硬字幕/花字不猜。
    """
    src = Path(path).expanduser()
    if not src.exists():
        raise FileNotFoundError(f"参考视频不存在：{src}")
    if not src.is_file():
        raise ValueError(f"不是文件：{src}")
    src = src.resolve()

    info = _probe(src)
    duration = float(info["duration"] or 0.0)
    width, height = info["width"], info["height"]
    fps = info["fps"]
    has_audio = info["has_audio"]

    cuts, cut_source = _scene_cuts(src, duration, threshold)
    cut_times = [t for t, _ in cuts]
    scenes, shot_lengths = _scenes(cut_times, duration)
    keyframes = _keyframes(src, duration)

    avg = round(sum(shot_lengths) / len(shot_lengths), 2) if shot_lengths else 0.0
    cpm = round(len(cut_times) / duration * 60.0, 1) if duration > 0 else 0.0
    hook_cuts = sum(1 for t in cut_times if t < 3.0)
    hook = _hook_info(duration, hook_cuts)

    palette, palette_samples = [], []
    for ratio in PALETTE_RATIOS:
        if duration > 0:
            t = min(max(duration * ratio, 0.0), max(duration - 0.05, 0.0))
        else:
            t = 0.0
        hex_value, error = _color_at(src, t)
        palette_samples.append({
            "at": round(t, 2),
            "ratio": ratio,
            "hex": hex_value,
            "error": error,
        })
        if hex_value:
            palette.append(hex_value)

    if has_audio:
        audio = _audio_stats(src)
    else:
        audio = {
            "present": False,
            "mean_db": None,
            "max_db": None,
            "reason": "没有音轨",
            "bpm": None,
            "bpm_reason": "没有音轨，未测 BPM",
        }

    subtitles = _subtitle_info(info)
    aspect = _aspect_label(width, height)

    style = {
        "palette": palette,
        "palette_samples": palette_samples,
        "avg_shot": avg,
        "cuts_per_min": cpm,
        "transition": "hard-cut" if cut_times else "none-detected",
        "transition_note": "按帧差切点判定；未细分叠化/划像",
        "shot_count": len(scenes),
        "min_shot": round(min(shot_lengths), 2) if shot_lengths else None,
        "max_shot": round(max(shot_lengths), 2) if shot_lengths else None,
        "hook_cuts_3s": hook_cuts,
        "aspect": aspect,
    }

    kept, kept_evidence = [], {}
    if duration > 0:
        kept.append("节奏")
        kept_evidence["节奏"] = f"实测 {cpm:.1f} 次/分钟，平均镜头 {avg:.2f}s"
    if hook_cuts:
        kept.append("钩子风格")
        kept_evidence["钩子风格"] = (
            f"前 {min(3.0, duration):.1f} 秒 {hook_cuts} 个切点"
        )
    if scenes:
        kept.append("结构")
        if len(scenes) >= 2:
            kept_evidence["结构"] = (
                f"{len(scenes)} 个镜头，最短 {min(shot_lengths):.2f}s / "
                f"最长 {max(shot_lengths):.2f}s"
            )
        else:
            kept_evidence["结构"] = f"单镜头 {duration:.2f}s"
    if palette:
        kept.append("基调")
        kept_evidence["基调"] = f"抽帧主色 {' / '.join(palette)}"
    if width and height and height > width:
        kept.append("画幅")
        kept_evidence["画幅"] = f"{width}×{height} 竖屏"

    changed = ["主题", "视觉处理", "角度", "旁白方式"]

    if duration >= 3:
        hook_note = f"前3秒 {hook_cuts} 个切点"
    else:
        hook_note = f"前{duration:.1f}秒 {hook_cuts} 个切点（视频不足3秒）"
    beats = [{"t": 0.0, "type": "hook", "note": hook_note}]
    if duration > 3.2:
        body_cuts = sum(1 for t in cut_times if 3.0 <= t < duration)
        beats.append({
            "t": 3.0,
            "type": "body",
            "note": f"3 秒后 {body_cuts} 个切点",
        })
    if scenes and scenes[-1]["start"] > 3.5:
        beats.append({
            "t": scenes[-1]["start"],
            "type": "close",
            "note": f"最后镜头 {scenes[-1]['dur']:.2f}s",
        })

    concepts = _concepts(
        duration, width, height, scenes, avg, cpm, hook_cuts, palette
    )
    cost = (
        f"本机 0 元（纯 ffmpeg，无 API）；按 {duration:.1f}s / {len(scenes)} 个镜头"
        f"套模板约 {_estimate_minutes(duration, len(scenes))} 分钟，"
        f"不含拍摄与素材生成"
    )

    measured = [
        "时长/画幅/帧率/码率：ffprobe format + video stream",
        (
            "场景切点：engine.scene_cuts（ffmpeg scene score）"
            if cut_source.startswith("engine")
            else "场景切点：ffmpeg select/showinfo 兜底"
        ),
        "镜头长度/平均镜头/每分钟切点/最短最长：由切点时间计算",
        "前 3 秒切点数：切点时间过滤",
        "关键帧：ffprobe -skip_frame nokey 的 I 帧时间戳",
        "主色：10%/50%/90% 抽帧，scale=1:1 + rgb24 读 3 字节",
        (
            "mean_volume/max_volume：ffmpeg volumedetect"
            if has_audio
            else "音轨：ffprobe 判定无音轨"
        ),
        "字幕流：ffprobe stream 列表",
    ]
    not_measured = [
        "文案语义、人物/物体、情绪、剧情：未做识别",
        "BPM/节拍：按要求不猜，未做节拍检测",
        "硬字幕/花字：无字幕流时无法可靠检测，未做 OCR",
        "转场类型细分：只按帧差判切点，未区分叠化/划像/闪白",
    ]

    return {
        "source": str(src),
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": fps,
        "has_audio": has_audio,
        "bitrate": info["bitrate"],
        "kept": kept,
        "kept_evidence": kept_evidence,
        "changed": changed,
        "beats": beats,
        "scenes": scenes,
        "shot_durations": [s["dur"] for s in scenes],
        "style": style,
        "concepts": concepts,
        "cost_estimate": cost,
        "hook": hook,
        "audio": audio,
        "subtitles": subtitles,
        "cuts": [round(t, 2) for t in cut_times],
        "keyframes": [round(t, 2) for t in keyframes],
        "keyframe_count": len(keyframes),
        "scene_source": cut_source,
        "measured": measured,
        "not_measured": not_measured,
    }


# ---------------------------------------------------------------- 模板

def _slug(name):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", str(name or "reference"))
    text = re.sub(r"\s+", "-", text.strip())
    text = re.sub(r"-{2,}", "-", text).strip("- .")
    if not text:
        text = "reference"
    if text.upper() in _RESERVED_NAMES:
        text = "_" + text
    return text[:80]


def _hex_rgb(value):
    text = str(value or "").strip().lstrip("#")
    if len(text) == 6:
        try:
            return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            pass
    return (32, 32, 32)


def _write_solid_png(path, color, width=640, height=360):
    """纯标准库写一张纯色 PNG，作为抽帧失败时的占位图。"""
    r, g, b = _hex_rgb(color)
    row = b"\x00" + bytes((r, g, b)) * width
    raw = row * height

    def chunk(tag, payload):
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    Path(path).write_bytes(png)


def _write_json_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _extract_preview(src, out):
    if not src or not Path(src).exists():
        return False, "源视频不存在"
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        FFMPEG, "-y", "-v", "error", "-ss", "0", "-i", str(src),
        "-frames:v", "1", "-an",
        "-vf", "scale=w='min(960,iw)':h=-2",
        "-update", "1", str(out),
    ]
    p = _run(cmd, timeout=120)
    if p.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        return False, (_text(p.stderr)[-300:] or f"exit {p.returncode}")
    return True, None


def save_template(analysis, out_dir):
    """把分析结果写成模板目录。

    目录：<out_dir>/<视频文件名 slug>/
    文件：template.json + preview.png（第 1 帧，宽 ≤960）
    返回模板目录路径。
    """
    if not isinstance(analysis, dict):
        raise TypeError("analysis 必须是 analyze_reference() 返回的字典")

    src = Path(str(analysis.get("source") or "")).expanduser()
    root = Path(out_dir).expanduser().resolve() if out_dir else (
        Path(__file__).resolve().parent / "templates" / "reference"
    )
    slug = _slug(src.stem or "reference")
    tdir = root / slug

    # 同名不同源：加 6 位路径哈希，避免互相覆盖；同源重复分析则原地更新。
    if tdir.exists() and not tdir.is_dir():
        tdir = root / f"{slug}-{hashlib.sha1(str(src).encode('utf-8')).hexdigest()[:6]}"
    elif tdir.is_dir():
        meta = tdir / "template.json"
        if meta.exists():
            try:
                old = json.loads(meta.read_text(encoding="utf-8"))
                old_source = str(old.get("source") or "")
                if old_source and Path(old_source).resolve() != src.resolve():
                    tdir = root / (
                        f"{slug}-{hashlib.sha1(str(src).encode('utf-8')).hexdigest()[:6]}"
                    )
            except Exception:
                pass

    tdir.mkdir(parents=True, exist_ok=True)
    preview = tdir / "preview.png"
    preview_ok, preview_error = _extract_preview(src, preview)
    if preview_ok:
        preview_note = "ffmpeg 抽取第 1 帧（宽 ≤960）"
    else:
        palette = (analysis.get("style") or {}).get("palette") or ["#202020"]
        _write_solid_png(preview, palette[0])
        preview_note = f"ffmpeg 抽帧失败，用主色生成占位图：{preview_error}"

    scenes = analysis.get("scenes") or []
    style = analysis.get("style") or {}
    beats = analysis.get("beats") or []
    template = {
        "schema": "refcut.reference-template/1",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": str(src),
        "source_name": src.name,
        "source_size": src.stat().st_size if src.exists() else None,
        "duration": analysis.get("duration"),
        "width": analysis.get("width"),
        "height": analysis.get("height"),
        "fps": analysis.get("fps"),
        "has_audio": analysis.get("has_audio"),
        "bitrate": analysis.get("bitrate"),
        "kept": analysis.get("kept") or [],
        "kept_evidence": analysis.get("kept_evidence") or {},
        "changed": analysis.get("changed") or [],
        "beats": beats,
        "scenes": scenes,
        "style": style,
        "concepts": analysis.get("concepts") or [],
        "cost_estimate": analysis.get("cost_estimate"),
        "hook": analysis.get("hook"),
        "audio": analysis.get("audio"),
        "subtitles": analysis.get("subtitles"),
        "cuts": analysis.get("cuts") or [],
        "keyframes": analysis.get("keyframes") or [],
        "apply": {
            "target_duration": analysis.get("duration"),
            "shot_count": len(scenes),
            "cut_points": [s.get("start") for s in scenes[1:]],
            "aspect": style.get("aspect"),
            "avg_shot": style.get("avg_shot"),
            "cuts_per_min": style.get("cuts_per_min"),
            "palette": style.get("palette") or [],
            "keyframes": analysis.get("keyframes") or [],
            "beats": beats,
        },
        "preview": "preview.png",
        "preview_note": preview_note,
    }
    _write_json_atomic(tdir / "template.json", template)
    return str(tdir)


# ---------------------------------------------------------------- CLI

def _configure_stdio():
    """管道/重定向时用 UTF-8，终端里保持系统编码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def main(argv=None):
    _configure_stdio()
    parser = argparse.ArgumentParser(
        prog="python -m app.reference",
        description="参考视频 → RefCut 模板（只做本地 ffprobe/ffmpeg 测量）",
    )
    parser.add_argument("video", help="参考视频路径")
    parser.add_argument(
        "--out", default=None,
        help="模板输出目录（默认 app/templates/reference）",
    )
    parser.add_argument(
        "--threshold", type=float, default=DEFAULT_THRESHOLD,
        help=f"场景切点阈值，默认 {DEFAULT_THRESHOLD}",
    )
    parser.add_argument(
        "--no-save", action="store_true",
        help="只分析，不写模板",
    )
    args = parser.parse_args(argv)

    try:
        analysis = analyze_reference(args.video, threshold=args.threshold)
        print(json.dumps(analysis, ensure_ascii=False, indent=2))
        if not args.no_save:
            out = args.out or (Path(__file__).resolve().parent / "templates" / "reference")
            tdir = Path(save_template(analysis, out))
            print("")
            print(f"模板目录: {tdir}")
            print(f"template.json: {tdir / 'template.json'}")
            print(f"preview.png: {tdir / 'preview.png'}")
        return 0
    except Exception as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
