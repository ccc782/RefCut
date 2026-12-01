#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 94 轮：对齐任务取消 + 缓存键隔离 + 内存/显存回落。"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align, gpu  # noqa: E402

WAV = Path(os.environ.get("TEMP", ".")) / "refcut94-20min.wav"
SEGS = ROOT / "docs/verification/round94/align_20min_segments.json"


def main():
    out = {}
    data = json.loads(SEGS.read_text(encoding="utf-8"))
    segs = [dict(s) for s in data["segments"]]
    ev = threading.Event()
    threading.Timer(1.0, ev.set).start()
    v0 = gpu.vram()
    t0 = time.perf_counter()
    meta = align.align_segments(str(WAV), segs, cancel=ev.is_set,
                                source=r"C:\RefCutTest\v20.mp4", use_cache=False)
    elapsed = time.perf_counter() - t0
    v1 = gpu.vram()
    out["cancel"] = {"seconds": round(elapsed, 3), "error": meta.get("error"),
                     "status": meta.get("status"),
                     "ok": bool(meta.get("error") == "已取消" and elapsed < 6.0),
                     "processedBeforeCancel": meta.get("aligned", 0) + meta.get("partial", 0),
                     "total": len(segs)}
    out["vram"] = {"beforeProcessMB": v0.get("processMB"),
                   "afterProcessMB": v1.get("processMB"),
                   "state": v1.get("state")}

    # 缓存键：同一段文本两次 → 第二次命中；改一个字 → 不命中
    one = [dict(segs[0])]
    m1 = align.align_segments(str(WAV), one, source=r"C:\RefCutTest\v20.mp4")
    one2 = [dict(segs[0])]
    m2 = align.align_segments(str(WAV), one2, source=r"C:\RefCutTest\v20.mp4")
    one3 = [dict(segs[0])]
    one3[0]["text"] = one3[0]["text"] + "补" + str(int(time.time() * 1000) % 100000)
    m3 = align.align_segments(str(WAV), one3, source=r"C:\RefCutTest\v20.mp4")
    out["cache"] = {"firstHits": m1.get("cacheHits"), "secondHits": m2.get("cacheHits"),
                    "changedTextHits": m3.get("cacheHits"),
                    "ok": bool(m2.get("cacheHits") == 1 and m3.get("cacheHits") == 0)}
    out["ok"] = bool(out["cancel"]["ok"] and out["cache"]["ok"])
    dest = ROOT / "docs/verification/round94/cancel_test.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
