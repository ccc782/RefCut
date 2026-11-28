#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
配乐
====

按情绪给时间线铺音乐。

做法（学 ChatCut / OpenMontage）：
  1. 先分析素材的情绪曲线（哪里紧张、哪里平缓）
  2. 找到音乐的"好听起点"（跳过前奏）
  3. 在情绪转折点换歌，不是一条音乐铺到底
  4. 有人说话的地方把音乐压低

用户说"要有音乐才加"，没要求就不加。
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core import media  # noqa: E402


# 情绪 → 音乐特征。名字是给 Agent 看的，不是给算法用的。
MOODS = {
    "tense":   {"label": "紧张", "bpm": (110, 150), "energy": 0.65},
    "warm":    {"label": "温暖", "bpm": (70, 100), "energy": 0.35},
    "funny":   {"label": "搞笑", "bpm": (100, 130), "energy": 0.55},
    "calm":    {"label": "平缓", "bpm": (60, 85), "energy": 0.25},
    "hype":    {"label": "高能", "bpm": (130, 175), "energy": 0.85},
}


def analyze_mood(path, start=None, dur=None, hop=0.5):
    """分析一段素材的情绪强度（0~1），用来选音乐。

    media.loudness 返回的是每 hop 秒一个 RMS（0~1 的小数列表）。
    """
    vals = media.loudness(path, hop=hop, start=start, dur=dur)
    if not vals:
        return {"ok": False, "energy": 0.4, "mood": "calm", "label": "平缓"}

    lo, hi = min(vals), max(vals)
    span = max(1e-6, hi - lo)
    import statistics
    mean = statistics.fmean(vals)
    var = statistics.pstdev(vals) if len(vals) > 1 else 0.0
    # RMS 在 0~1 之间，典型对话在 0.02~0.15
    level = min(1.0, mean / 0.12)
    energy = level * 0.6 + min(1.0, var / 0.05) * 0.4

    if energy > 0.75:
        mood = "hype"
    elif energy > 0.55:
        mood = "tense"
    elif energy > 0.35:
        mood = "funny"
    elif energy > 0.20:
        mood = "warm"
    else:
        mood = "calm"

    return {"ok": True, "energy": round(energy, 3), "mood": mood,
            "label": MOODS[mood]["label"], "mean": round(mean, 4),
            "range": (round(lo, 4), round(hi, 4))}


def plan_music(doc, tracks_segments):
    """按情绪分段，给每一段配一首歌。

    tracks_segments: [{start, end, energy, mood}] 情绪段
    返回 [{start, end, mood, label, fadeIn, fadeOut, volume}]
    """
    if not tracks_segments:
        return []

    plan = []
    for i, seg in enumerate(tracks_segments):
        start = float(seg.get("start", 0))
        end = float(seg.get("end", start))
        if end - start < 3.0:
            continue
        plan.append({
            "start": round(start, 2),
            "end": round(end, 2),
            "mood": seg.get("mood", "calm"),
            "label": seg.get("label", ""),
            "energy": seg.get("energy", 0.4),
            "volume": 0.30 if seg.get("energy", 0.4) < 0.5 else 0.22,
            "fadeIn": 0.8 if i == 0 else 0.4,
            "fadeOut": 2.0 if i == len(tracks_segments) - 1 else 0.5,
        })

    # 相邻同情绪合并，避免 3 秒换一首
    merged = []
    for p in plan:
        if merged and merged[-1]["mood"] == p["mood"] and \
                p["start"] - merged[-1]["end"] < 2.0:
            merged[-1]["end"] = p["end"]
        else:
            merged.append(p)
    return merged


def find_usable_start(path, min_lead=1.5, hop=0.25):
    """跳过音乐开头的静音/前奏，从"好听的地方"开始放。"""
    vals = media.loudness(path, hop=hop)
    if not vals:
        return 0.0
    peak = max(vals)
    if peak <= 0:
        return 0.0
    # 找第一个达到峰值 70% 的点
    threshold = peak * 0.7
    for i, v in enumerate(vals):
        t = i * hop
        if v >= threshold and t >= min_lead:
            return round(t, 2)
    return 0.0


def duck_segments(doc):
    """找出有人说话的时间段，配乐在这些区间要压低。"""
    out = []
    for a in doc.assets.values():
        tr = a.get("transcript")
        if not tr:
            continue
        for s in tr:
            if s.get("text"):
                out.append((s["start"], s["end"]))
    out.sort()
    # 合并挨着的
    merged = []
    for a, b in out:
        if merged and a - merged[-1][1] < 0.4:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def describe(plan):
    """给 Agent 看的配乐计划说明。"""
    if not plan:
        return "没有配乐计划"
    lines = []
    for p in plan:
        lines.append(f"{p['start']:.0f}s–{p['end']:.0f}s  {p['label']} "
                     f"(音量 {p['volume']:.0%})")
    return "\n".join(lines)
