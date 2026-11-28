#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
剪辑工具集
==========

全部只依赖 ffmpeg，不需要额外安装任何东西。

借鉴 OpenMontage 的几个核心工具（思路和参数设计），代码自己写：

    silence_cutter   静音检测与剪除（三种模式）
    audio_energy     找音乐"好听的那段"起点
    subtitle_gen     词级时间戳 → SRT
    visual_qa        渲染后抽帧自检
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import engine

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


# ---------------------------------------------------------------- 静音剪除

def detect_silences(path, threshold_db=-35.0, min_duration=0.5):
    """找出静音段。返回 [(start, end, duration)]。"""
    p = engine.run([
        engine.FFMPEG, "-hide_banner", "-i", str(path), "-vn",
        "-af", f"silencedetect=noise={threshold_db}dB:d={min_duration}",
        "-f", "null", "-"])
    text = (p.stderr or b"").decode("utf-8", "ignore")

    starts = [engine.parse_time(m)
              for m in re.findall(r"silence_start:\s*([0-9:.]+)", text)]
    ends = [engine.parse_time(m)
            for m in re.findall(r"silence_end:\s*([0-9:.]+)", text)]

    out = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else None
        if e is not None and e > s:
            out.append((round(s, 3), round(e, 3), round(e - s, 3)))
    return out


def plan_silence_cuts(path, mode="remove", threshold_db=-35.0,
                      min_duration=0.5, padding=0.08, speed_up_factor=6.0):
    """算出怎么处理静音，但不真的渲染。

    三种模式（学 OpenMontage）：
      remove   硬跳切。短视频用，节奏快。
      speed_up 静音处 6 倍速快进。长视频用，不突兀。
      mark     只标出来，不剪。给人看。

    返回 clips 列表，可直接塞进时间线。
    """
    info = engine.probe(path)
    total = info["duration"]
    sils = detect_silences(path, threshold_db, min_duration)

    if not sils:
        return {"ok": True, "mode": mode, "clips": [
            {"srcStart": 0.0, "srcEnd": total, "duration": total,
             "speed": 1.0, "reason": "没有静音，整条保留"}],
            "removed": 0.0, "silenceCount": 0}

    clips = []
    cursor = 0.0

    for a, b, d in sils:
        # padding：静音前后各留一点，防止切到字
        keep_a = max(0.0, a - padding)
        keep_b = min(total, b + padding)

        if keep_a > cursor + 0.05:
            seg = keep_a - cursor
            clips.append({"srcStart": round(cursor, 3),
                          "srcEnd": round(keep_a, 3),
                          "duration": round(seg, 3),
                          "speed": 1.0,
                          "reason": "保留说话"})

        if mode == "speed_up":
            # 静音处加速，而不是剪掉
            raw = keep_b - keep_a
            if raw > 0.1:
                clips.append({"srcStart": round(keep_a, 3),
                              "srcEnd": round(keep_b, 3),
                              "duration": round(raw / speed_up_factor, 3),
                              "speed": speed_up_factor,
                              "reason": f"静音 {raw:.1f}s 加速 {speed_up_factor:g}x"})
        elif mode == "mark":
            # 标记模式：也保留，只是标出来
            raw = keep_b - keep_a
            if raw > 0.1:
                clips.append({"srcStart": round(keep_a, 3),
                              "srcEnd": round(keep_b, 3),
                              "duration": round(raw, 3),
                              "speed": 1.0,
                              "reason": f"[静音 {raw:.1f}s，待人工确认]"})

        cursor = keep_b

    if cursor < total - 0.05:
        clips.append({"srcStart": round(cursor, 3), "srcEnd": round(total, 3),
                      "duration": round(total - cursor, 3), "speed": 1.0,
                      "reason": "保留说话"})

    removed = sum(c["duration"] for c in clips
                  if "静音" in c.get("reason", "") and mode == "remove")
    kept = sum(c["duration"] for c in clips)

    # 时间轴位置
    cur = 0.0
    for c in clips:
        c["start"] = round(cur, 3)
        cur += c["duration"]

    return {
        "ok": True,
        "mode": mode,
        "clips": clips,
        "duration": round(cur, 2),
        "original": round(total, 2),
        "silenceCount": len(sils),
        "removed": round(total - kept, 2) if mode == "remove" else 0.0,
        "compressed": round(total - kept, 2) if mode == "speed_up" else 0.0,
    }


# ---------------------------------------------------------------- 音乐能量

def audio_energy(path, threshold=0.55, hop=0.1):
    """找音乐"好听的那段"的起点。

    用 ffmpeg 的 ebur128 响度表，每 100ms 一个值。
    音乐开头常有一段很轻的铺垫，直接放上去前 5 秒是空的。
    这个函数告诉你从哪里开始放最合适。
    """
    p = engine.run([
        engine.FFMPEG, "-hide_banner", "-i", str(path), "-vn",
        "-af", "ebur128=metadata=1", "-f", "null", "-"])
    text = (p.stderr or b"").decode("utf-8", "ignore")

    # ebur128 输出形如：t: 1.2  M: -23.4 S: -25.1
    vals = []
    for line in text.splitlines():
        m = re.search(r"t:\s*([0-9.]+).*?M:\s*(-?[0-9.]+)", line)
        if m:
            vals.append((float(m.group(1)), float(m.group(2))))

    if not vals:
        return {"ok": False, "reason": "读不到响度"}

    peaks = [v for _, v in vals]
    lo, hi = min(peaks), max(peaks)
    if hi - lo < 1.0:
        return {"ok": True, "offset": 0.0, "profile": vals[:50],
                "reason": "整条响度平稳，从头放"}

    target = lo + (hi - lo) * threshold
    for t, v in vals:
        if v >= target and t >= 0.5:
            return {"ok": True, "offset": round(t, 2),
                    "profile": vals[:100],
                    "reason": f"从 {t:.1f}s 开始响度够，跳过前奏"}

    return {"ok": True, "offset": 0.0, "profile": vals[:100],
            "reason": "找不到高点，从头放"}


# ---------------------------------------------------------------- 字幕

def srt_time(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", ",")


def subtitle_gen(segments, out_path=None, max_words=8, max_chars=22):
    """词级时间戳 → SRT。

    segments 形如：
      [{"start": 1.2, "end": 3.4, "text": "我倒闭了",
        "words": [{"start":1.2,"end":1.8,"word":"我"}, ...]}]
    """
    cues = []

    for seg in segments:
        words = seg.get("words") or []
        text = (seg.get("text") or "").strip()
        if not words:
            if text:
                cues.append((seg["start"], seg["end"], text))
            continue

        # 按词数或字数切句
        buf, buf_start = [], None
        for w in words:
            wd = w["word"].strip()
            if not wd:
                continue
            if buf_start is None:
                buf_start = w["start"]
            buf.append(wd)
            joined = "".join(buf)
            if len(buf) >= max_words or len(joined) >= max_chars:
                cues.append((buf_start, w["end"], joined))
                buf, buf_start = [], None
        if buf:
            cues.append((buf_start, words[-1]["end"], "".join(buf)))

    lines = []
    for i, (a, b, t) in enumerate(cues, 1):
        lines.append(f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{t}\n")

    body = "\n".join(lines)
    if out_path:
        Path(out_path).write_text(body, encoding="utf-8")
        return {"ok": True, "path": str(out_path), "count": len(cues)}
    return {"ok": True, "srt": body, "count": len(cues)}


# ---------------------------------------------------------------- 画面自检

def visual_qa(video_path, points=None, count=6):
    """渲染后抽几帧，看有没有黑屏、花屏、画面缺失。

    返回每帧的亮度，太暗的标出来。
    """
    info = engine.probe(video_path)
    total = info["duration"]

    if points is None:
        step = total / (count + 1)
        points = [step * (i + 1) for i in range(count)]

    tmp = Path(tempfile.mkdtemp(prefix="qa-"))
    results = []

    for i, t in enumerate(points):
        f = tmp / f"{i}.jpg"
        engine.run([engine.FFMPEG, "-y", "-v", "error", "-ss", f"{t:.3f}",
                    "-i", str(video_path), "-frames:v", "1",
                    "-vf", "scale=160:-2", str(f)])
        if not f.exists():
            results.append({"t": round(t, 2), "ok": False, "why": "抽不到帧"})
            continue

        # 用 ffmpeg 算平均亮度
        p = engine.run([engine.FFMPEG, "-v", "error", "-i", str(f),
                        "-vf", "signalstats,metadata=print:file=-",
                        "-frames:v", "1", "-f", "null", "-"])
        # metadata=print 默认写 stderr，加 :file=- 才走 stdout
        text = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "ignore")
        m = re.search(r"lavfi\.signalstats\.YAVG=([0-9.]+)", text)
        yavg = float(m.group(1)) if m else None

        ok = yavg is None or yavg > 16
        results.append({"t": round(t, 2), "ok": ok, "yavg": yavg,
                        "why": "" if ok else "画面接近全黑"})

    bad = [r for r in results if not r["ok"]]
    return {"ok": len(bad) == 0, "frames": results, "bad": bad,
            "path": str(video_path)}


# ---------------------------------------------------------------- 转场判断

def plan_transitions(clips, source_path=None, default="cut"):
    """给每一刀定转场。

    规则（从对标片量出来的）：
      - 短切（<1.2s）→ 硬切，不要转场
      - 声音起伏大 → 闪白（0.1s），强化冲击
      - 长段之间 → 叠化（0.3s），让观众喘口气
      - 其余 → 硬切
    """
    for i, c in enumerate(clips):
        if i == 0:
            c["transitionIn"] = "cut"
            continue
        prev = clips[i - 1]
        d = c["duration"]

        if c.get("score", 0) > 0.4 and d < 3:
            c["transitionIn"] = "flash"
            c["transitionDuration"] = 0.1
        elif d >= 5 and prev["duration"] >= 5:
            c["transitionIn"] = "dissolve"
            c["transitionDuration"] = 0.3
        else:
            c["transitionIn"] = "cut"
    return clips
