#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮真实长视频验收：20 / 30 / 60 分钟，默认 ASR 策略 + 人脸抽样。

素材是从真实直播录像直接 stream-copy 切片，不循环拼接。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, face, gpu  # noqa: E402


def one(name, path, samples, out_dir):
    path = str(path)
    t0 = time.perf_counter()
    r = asr.transcribe(path, progress=lambda m: print(f"[{name}] {m}", flush=True))
    wall = time.perf_counter() - t0
    row = {
        "name": name, "path": path, "ok": bool(r.get("ok")),
        "error": r.get("error") or "", "engine": r.get("engine"),
        "size": r.get("size"), "duration": r.get("duration"),
        "wallSeconds": round(wall, 3),
        "rtf": round(wall / float(r["duration"]), 4) if r.get("duration") else None,
        "segments": len(r.get("segments") or []),
        "chars": len("".join((s.get("text") or "") for s in (r.get("segments") or []))),
        "vramMB": r.get("vramMB"), "vramPeakMB": r.get("vramPeakMB"),
        "fallbackReason": r.get("fallbackReason") or "",
        "cached": bool(r.get("cached")),
        "preview": [s.get("text") for s in (r.get("segments") or [])[:5]],
    }
    # 缓存命中：第二次必须秒回
    t1 = time.perf_counter()
    r2 = asr.transcribe(path)
    row["cacheWallSeconds"] = round(time.perf_counter() - t1, 3)
    row["cacheHit"] = bool(r2.get("cached"))
    row["cacheSegments"] = len(r2.get("segments") or [])
    if samples:
        f = face.probe_media(path, samples=int(samples), long_edge=480,
                             task=f"longrun.face.{name}")
        row["face"] = {k: f.get(k) for k in
                       ("ok", "provider", "sampleFrames", "faceCount",
                        "peakFaces", "seconds", "error")}
    (out_dir / f"longrun_{name}.json").write_text(
        json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in row.items() if k != "preview"},
                     ensure_ascii=False))
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs/verification/round93"))
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    plan = [
        ("20min", r"C:\RefCutTest\v20.mp4", 40),
        ("30min", r"C:\RefCutTest\v30.mp4", 60),
        ("60min", r"C:\RefCutTest\v60.mp4", 120),
    ]
    rows = []
    for name, path, samples in plan:
        if args.only and name != args.only:
            continue
        rows.append(one(name, path, samples, out))
    p = out / ("longrun.jsonl" if not args.only else f"longrun_{args.only}.jsonl")
    with p.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
