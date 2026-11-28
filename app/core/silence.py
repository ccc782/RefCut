# -*- coding: utf-8 -*-
"""音频静音扫描 · 转录看不见的那种「句子里面的空」。

文字稿的停顿只能看到两句之间的空档（词与词之间）。但如果一句话内部就
垫了 1 秒多没声，转写会把它算成同一个词/同一句，在文字稿上完全看不出来
——ChatCut 那次就是撞在这里，扫了两轮才发现。

这里直接量音频：ffmpeg silencedetect，低阈值、短窗口，拿到的就是真实
无声段；再和转写句子做交集，只留「句内」的，句间的交给文字稿那套，
避免重复标。
"""

from __future__ import annotations

import engine

NOISE_DB = -38.0      # 比默认 -32 更敏感：只要确实没声就算
MIN_SEC = 0.25        # 最短静音，低于这个不处理（换气）
EDGE = 0.06           # 贴着句子头尾的不算句内


def _num(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def scan(path, noise_db=NOISE_DB, min_sec=MIN_SEC):
    """整条音频的真静音 → [(起, 止)]。失败返回空表，不抛。"""
    if not path:
        return []
    try:
        return engine.silences(str(path), noise_db, min_sec)
    except Exception:
        return []


def pads_from(sils, segments, edge=EDGE, min_sec=0.35):
    """静音段里「落在某一句内部」的那些（句内空）。"""
    segs = [(_num(s.get("start")), _num(s.get("end")))
            for s in (segments or []) if _num(s.get("end")) > _num(s.get("start"))]
    out = []
    for a, b in sils or []:
        if b - a < min_sec:
            continue
        for s0, s1 in segs:
            if a >= s0 + edge and b <= s1 - edge:
                out.append({"s": round(a, 3), "e": round(b, 3),
                            "dur": round(b - a, 3)})
                break
    return out


def gaps_from(sils, segments, edge=0.02):
    """静音段里落在句子之间（含片头片尾）的那些。"""
    segs = [(_num(s.get("start")), _num(s.get("end")))
            for s in (segments or [])]
    out = []
    for a, b in sils or []:
        inside = any(a >= s0 - edge and b <= s1 + edge for s0, s1 in segs)
        if not inside:
            out.append({"s": round(a, 3), "e": round(b, 3),
                        "dur": round(b - a, 3)})
    return out


def cuts(pads, keep_in=0.10, keep_out=0.10, min_keep=0.35):
    """句内空 → 要剪掉的区间。两头各留一点，防切字。"""
    out = []
    for p in pads or []:
        a = _num(p.get("s")) + keep_in
        b = _num(p.get("e")) - keep_out
        if b - a >= min_keep:
            out.append([round(a, 3), round(b, 3)])
    return out
