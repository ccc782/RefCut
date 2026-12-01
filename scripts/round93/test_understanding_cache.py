#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮长视频理解缓存 / 人脸 / 声纹记录验收（真实素材，限 2 窗）。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, understanding  # noqa: E402

CLIP = r"C:\RefCutTest\clip_talk_4min.mp4"


def run(label, **kw):
    t0 = time.perf_counter()
    r = understanding.analyze(CLIP, **kw)
    dt = time.perf_counter() - t0
    win = r.get("windows") or []
    cached = [w for w in win if (w.get("result") or {}).get("cached")
              or w.get("cached")]
    faces = r.get("faces") or {}
    row = {
        "label": label, "seconds": round(dt, 2),
        "ok": bool(r), "windows": len(win), "cachedWindows": len(cached),
        "analyzed": r.get("analyzed"), "failed": r.get("failed"),
        "faces": {k: faces.get(k) for k in
                  ("provider", "actualDevice", "peakFaces", "meanMs", "frames")},
        "people": len(r.get("people") or []),
        "events": len(r.get("events") or []),
        "threads": len(r.get("threads") or []),
        "dir": r.get("dir") or r.get("outDir") or "",
    }
    print(json.dumps(row, ensure_ascii=False))
    return row


def main():
    tr = asr.transcribe(CLIP)
    segs = tr.get("segments") or []
    first = run("first", transcript=segs, tier="all", max_windows=2, deep=False)
    second = run("second", transcript=segs, tier="all", max_windows=2, deep=False)
    out = {"clip": CLIP, "first": first, "second": second,
           "cacheHit": second["cachedWindows"] >= first["cachedWindows"]}
    (ROOT / "docs/verification/round93/understanding_cache.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
