#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 94 轮：真实素材的对齐验收（复用第 93 轮同一批 Whisper 转写结果）。

用法：
    python scripts/round94/bench_align.py --cache <asr_cache.json> \
        --video C:\\RefCutTest\\v20.mp4 --out docs/verification/round94 --name 20min

只重跑"强制对齐"这一段，转写结果直接取第 93 轮同素材的 Whisper medium 输出，
保证两次对比的是同一份文本。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align, gpu  # noqa: E402


def ffmpeg():
    for p in (ROOT / "app" / "bin" / "ffmpeg.exe", ROOT / "app" / "bin" / "ffmpeg"):
        if p.exists():
            return str(p)
    return "ffmpeg"


def to_wav(video, out):
    if out.exists() and out.stat().st_size > 1024:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg(), "-y", "-v", "error", "-i", str(video),
                    "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le",
                    str(out)], check=True, timeout=3600)
    return out


def pseudo_words(seg):
    chars = [c for c in (seg.get("text") or "")
             if not c.isspace() and c not in align._PUNCT]
    if not chars:
        return []
    step = max(0.01, (seg["end"] - seg["start"]) / len(chars))
    return [seg["start"] + i * step for i in range(len(chars))]


def stats(segs):
    d = []
    chars = 0
    ctc = 0
    pseudo_tail = 0
    gaps = 0
    pseudo_gaps = 0
    for s in segs:
        ws = [w for w in (s.get("words") or [])
              if w.get("alignmentMethod") != "punctuation"]
        chars += len(ws)
        ctc += len([w for w in ws if w.get("alignmentMethod") == "ctc"])
        pseudo_tail += len([w for w in ws if w.get("alignmentMethod") == "pseudo"])
        p = pseudo_words(s)
        prev, prev_p = None, None
        for k, w in enumerate(ws):
            if k < len(p):
                if w.get("alignmentMethod") == "ctc":
                    d.append(abs(w["start"] - p[k]))
                if prev_p is not None and p[k] - prev_p > 0.25:
                    pseudo_gaps += 1
                prev_p = p[k]
            if prev is not None and w["start"] - prev > 0.25:
                gaps += 1
            prev = w["end"]
    d.sort()
    def q(x):
        return round(float(np.percentile(d, x)), 3) if d else None
    return {"chars": chars, "ctcChars": ctc, "pseudoChars": pseudo_tail,
            "deltaVsPseudo": {"mean": round(statistics.fmean(d), 3) if d else None,
                              "p50": q(50), "p90": q(90), "max": round(max(d), 3) if d else None},
            "alignedGapsOver250ms": gaps, "pseudoGapsOver250ms": pseudo_gaps}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", required=True)
    ap.add_argument("--video", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs/verification/round94"))
    ap.add_argument("--name", default="")
    ap.add_argument("--wav", default="")
    args = ap.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = args.name or Path(args.video).stem
    asr = json.loads(Path(args.cache).read_text(encoding="utf-8"))
    segs = asr.get("segments") or []
    assert segs, "缓存里没有 segments"
    wav = Path(args.wav) if args.wav else Path(os.environ.get("TEMP", ".")) / f"refcut94-{name}.wav"
    to_wav(args.video, wav)
    before = dict(segments=len(segs), duration=asr.get("duration"))
    t0 = time.perf_counter()
    meta = align.align_segments(str(wav), segs, source=str(args.video))
    wall = time.perf_counter() - t0
    st = stats(segs)
    row = {"name": name, "video": str(args.video), "asr": before,
           "alignment": meta, "wallSeconds": round(wall, 3),
           "stats": st,
           "vram": gpu.vram(),
           "device": meta.get("device")}
    (out_dir / f"align_{name}.json").write_text(
        json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / f"align_{name}_segments.json").write_text(
        json.dumps({"name": name, "alignment": meta, "segments": segs},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in row.items() if k != "vram"},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    raise SystemExit(main())
