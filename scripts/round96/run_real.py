#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮：真实素材对齐复跑 + 数据链完整性统计。

跑的是真实 SenseVoice int8 + 真实 Whisper 转写，不用假声学。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align, gpu  # noqa: E402

OUT = ROOT / "docs/verification/round96"
T = Path(os.environ.get("TEMP", "."))
JOBS = [
    ("4min", T / "refcut-asr/asr_f365618f12a7aaef.json",
     T / "refcut94-4min.wav", "clip_talk_4min.mp4"),
    ("20min", T / "refcut-asr/asr_39f3622975733be7.json",
     T / "refcut94-20min.wav", "v20.mp4"),
    ("60min", T / "refcut-asr/asr_d0a8eb772dac3eae.json",
     T / "refcut94-60min.wav", "v60.mp4"),
]


def meta_stats(segs):
    total = 0
    missing = 0
    methods, statuses, estimated, reasons = {}, {}, 0, {}
    unsupported = 0
    for s in segs:
        for w in s.get("words") or []:
            total += 1
            m = w.get("alignmentMethod")
            st = w.get("alignmentStatus")
            if not m or not st or "estimatedTime" not in w:
                missing += 1
            methods[m] = methods.get(m, 0) + 1
            statuses[st] = statuses.get(st, 0) + 1
            if w.get("estimatedTime"):
                estimated += 1
            if m == "unsupported":
                unsupported += 1
            if w.get("reason"):
                reasons[w["reason"]] = reasons.get(w["reason"], 0) + 1
    return {"chars": total, "missingMeta": missing,
            "methods": methods, "statuses": statuses,
            "estimated": estimated, "unsupported": unsupported,
            "reasons": reasons}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    only = args[0] if args else ""
    use_cache = "--cold" not in sys.argv
    rows = []
    for name, cache, wav, video in JOBS:
        if only and only != name:
            continue
        if not (cache.exists() and wav.exists()):
            rows.append({"name": name, "skipped": "素材或转写缓存不存在"})
            continue
        asr = json.loads(cache.read_text(encoding="utf-8"))
        segs = asr["segments"]
        t_hash = time.perf_counter()
        fp = align._wav_fingerprint(wav)
        hash_s = round(time.perf_counter() - t_hash, 3)
        t0 = time.perf_counter()
        meta = align.align_segments(str(wav), segs, source=video,
                                    use_cache=use_cache)
        wall = round(time.perf_counter() - t0, 3)
        row = {"name": name, "video": video, "wallSeconds": wall,
               "hashSeconds": hash_s, "hashMB": round(wav.stat().st_size / 1e6, 1),
               "device": meta.get("device"), "aligned": meta.get("aligned"),
               "partial": meta.get("partial"), "failed": meta.get("failed"),
               "cacheHits": meta.get("cacheHits"),
               "mode": "warm" if use_cache else "cold",
               "cache": meta.get("cache"),
               "issues": meta.get("issues"),
               "audioFingerprint": meta.get("audioFingerprint"),
               "audioSha256": meta.get("audioSha256"),
               "algo": meta.get("algo"),
               "chars": meta_stats(segs),
               "vram": gpu.vram()}
        rows.append(row)
        (OUT / f"align_{name}.json").write_text(
            json.dumps({k: v for k, v in row.items() if k != "vram"},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        (OUT / f"align_{name}_segments.json").write_text(
            json.dumps({"name": name, "alignment": meta, "segments": segs},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({k: row[k] for k in
                          ("name", "wallSeconds", "hashSeconds", "aligned",
                           "partial", "failed", "cacheHits")},
                         ensure_ascii=False))
    agg = OUT / "real_runs.json"
    old = []
    if agg.exists():
        try:
            old = json.loads(agg.read_text(encoding="utf-8")).get("runs") or []
        except (OSError, ValueError):
            old = []
    merged = {r["name"]: r for r in old if r.get("name")}
    merged.update({r["name"]: r for r in rows if r.get("name")})
    (agg).write_text(
        json.dumps({"measuredAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "runs": [merged[k] for k in sorted(merged)]},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
