#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 95 轮：60 分钟素材失败原因分布。

输入：%TEMP%\\r95\\align_60min_segments.json（第 95 轮新跑）
输出：docs/verification/round95/analyze60.json / analyze60.md
"""

from __future__ import annotations

import json
import math
import os
import statistics
import sys
import wave
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round95"
SRC = Path(os.environ.get("TEMP", ".")) / "r95" / "align_60min_segments.json"
WAV = Path(os.environ.get("TEMP", ".")) / "refcut94-60min.wav"


def db(x):
    if x.size == 0:
        return -120.0
    r = float(np.sqrt(np.mean((x.astype(np.float64) / 32768.0) ** 2)))
    return round(20 * math.log10(max(r, 1e-6)), 1)


def labels(seg, seg_db, silence_ratio):
    ch = seg.get("alignmentChars") or {}
    text = (seg.get("text") or "").strip()
    dur = max(0.01, float(seg["end"]) - float(seg["start"]))
    n = len("".join(text.split()))
    rate = n / dur
    out = []
    if n <= 3:
        out.append("short_text<=3")
    if rate < 2.0:
        out.append("low_rate<2字/秒")
    if rate > 6.0:
        out.append("high_rate>6字/秒")
    if dur > 15.0:
        out.append("long_segment>15s")
    if seg_db < -40.0:
        out.append("low_energy<-40dBFS")
    if silence_ratio > 0.5:
        out.append("silence_ratio>50%")
    if ch.get("unsupported"):
        out.append("unsupported_chars")
    if ch:
        sup = int(ch.get("supported") or 0)
        if sup == 0:
            out.append("no_vocab_chars")
        elif (ch.get("ctc") or 0) / sup < 0.5:
            out.append("coverage<50%")
    else:
        out.append("no_char_meta")
    conf = seg.get("alignmentConfidence")
    if conf is None:
        out.append("conf_missing")
    elif conf < 0.35:
        out.append("low_conf<0.35")
    reason = seg.get("alignmentReason")
    if reason:
        out.append("reason:" + reason)
    return out, {"chars": n, "rate": round(rate, 2), "db": seg_db,
                 "silence": round(silence_ratio, 3)}


def main():
    data = json.loads(SRC.read_text(encoding="utf-8"))
    segs = data["segments"]
    w = wave.open(str(WAV), "rb")
    sr = w.getframerate()
    raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    w.close()
    rows = []
    tag_by_status = {}
    for i, s in enumerate(segs):
        a = max(0, int(float(s["start"]) * sr))
        b = min(len(raw), int(float(s["end"]) * sr))
        chunk = raw[a:b]
        seg_db = db(chunk)
        if chunk.size:
            frame = max(1, int(0.05 * sr))
            vals = [db(chunk[k:k + frame]) for k in range(0, chunk.size, frame)]
            silence = sum(1 for v in vals if v < -45.0) / max(1, len(vals))
        else:
            silence = 1.0
        tags, nums = labels(s, seg_db, silence)
        st = s.get("alignmentStatus")
        tag_by_status.setdefault(st, Counter()).update(tags)
        if st in ("failed", "partial"):
            rows.append({"index": i, "status": st, "start": s["start"],
                         "end": s["end"], "text": s["text"][:60],
                         "tags": tags, **nums,
                         "conf": s.get("alignmentConfidence"),
                         "chars": s.get("alignmentChars")})
    summary = {st: dict(c) for st, c in tag_by_status.items()}
    failed = [r for r in rows if r["status"] == "failed"]
    partial = [r for r in rows if r["status"] == "partial"]
    all_tags = Counter()
    for r in failed:
        all_tags.update(r["tags"])
    lines = ["# 60 分钟素材失败原因（第 95 轮）", "",
             f"素材：`v60.mp4`，{len(segs)} 段", "",
             "| 状态 | 段数 | 占比 |", "|---|---|---|"]
    for st in ("aligned", "partial", "failed"):
        n = sum(1 for s in segs if s.get("alignmentStatus") == st)
        lines.append(f"| {st} | {n} | {n / len(segs) * 100:.1f}% |")
    lines += ["", "## failed 段标签分布（一段可多标签）", "",
              "| 标签 | 段数 |", "|---|---|"]
    for k, v in all_tags.most_common():
        lines.append(f"| {k} | {v} |")
    lines += ["", "## failed 段明细（前 25 条）", "",
              "| # | 时间 | 字数 | 字/秒 | dBFS | 静音比 | 标签 | 文本 |",
              "|---|---|---|---|---|---|---|---|"]
    for r in failed[:25]:
        lines.append(
            f"| {r['index']} | {r['start']:.1f}–{r['end']:.1f} | {r['chars']} | "
            f"{r['rate']} | {r['db']} | {r['silence']} | "
            f"{', '.join(r['tags'])} | {r['text']} |")
    lines += ["", "## partial 段标签分布（前 10 类）", ""]
    pc = Counter()
    for r in partial:
        pc.update(r["tags"])
    for k, v in pc.most_common(10):
        lines.append(f"- {k}: {v}")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "analyze60.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (OUT / "analyze60.json").write_text(json.dumps({
        "segments": len(segs), "summary": summary,
        "failed": len(failed), "partial": len(partial),
        "failedTags": dict(all_tags),
        "partialTags": dict(pc),
        "failedSamples": failed[:40],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"segments={len(segs)} failed={len(failed)} partial={len(partial)}")
    print("failedTags:", dict(all_tags))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
