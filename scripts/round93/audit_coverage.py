#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮工作流 GPU 覆盖率审计：真实素材走一遍产品函数并汇总任务行。"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import engine  # noqa: E402
from core import asr, compose, face, gpu, media as coremedia, render  # noqa: E402
from core.doc import Doc  # noqa: E402

CLIP = r"C:\RefCutTest\clip_talk_4min.mp4"
OUT = Path(r"C:\RefCutTest\audit_coverage.mp4")


def main():
    log = Path(os.environ.get("REFCUT_GPU_LOG") or
               (Path(os.environ.get("LOCALAPPDATA") or Path.home())
                / "RefCut" / "logs" / "gpu-tasks.jsonl"))
    start = log.stat().st_size if log.exists() else 0

    t0 = time.perf_counter()
    info = coremedia.info(CLIP)
    gpu.record("media.probe", "cpu", "cpu:ffprobe",
               time.perf_counter() - t0, inputBytes=Path(CLIP).stat().st_size)

    t0 = time.perf_counter()
    thumb = coremedia.thumb(CLIP, 1.0)
    gpu.record("media.thumb", "auto", "cpu:ffmpeg",
               time.perf_counter() - t0, "", thumbBytes=len(thumb or b""))

    fp = face.probe_media(CLIP, samples=3, long_edge=480)

    t0 = time.perf_counter()
    tr = asr.transcribe(CLIP, force=True)
    gpu.record("audit.asr_total", "auto",
               "gpu:directcompute" if tr.get("engine") == "whisper-gpu" else "cpu",
               time.perf_counter() - t0, "", cached=bool(tr.get("cached")),
               segments=len(tr.get("segments") or []))

    doc = Doc()
    asset = doc.add_asset(CLIP, info)
    doc.add_clips([{"assetId": asset["id"], "start": 0,
                    "duration": 20.0, "srcStart": 0, "srcEnd": 20.0}],
                  track="V1")
    t0 = time.perf_counter()
    plan = compose.plan(doc)
    gpu.record("timeline.compose_plan", "cpu", "cpu:compose",
               time.perf_counter() - t0, "",
               clips=len(plan.get("clips") or []), tracks=len(plan.get("tracks") or []))
    t0 = time.perf_counter()
    snap = compose.snapshot(doc, 5.0)
    gpu.record("timeline.preview", "cpu", "cpu:compose",
               time.perf_counter() - t0, "", atSeconds=5.0,
               layers=len(snap.get("layers") or []))

    t0 = time.perf_counter()
    render.render(doc, str(OUT), quality="standard")
    gpu.record("audit.render_total", "auto",
               "gpu:amf" if OUT.exists() else "cpu",
               time.perf_counter() - t0, "", bytes=OUT.stat().st_size if OUT.exists() else 0)

    rows = []
    if log.exists():
        with log.open("r", encoding="utf-8") as fh:
            fh.seek(start)
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    groups = {}
    for r in rows:
        name = r.get("taskName") or r.get("type") or "?"
        g = groups.setdefault(name, {"count": 0, "devices": {}, "vram": [],
                                     "time": 0.0, "fallback": ""})
        g["count"] += 1
        g["devices"][r.get("actualDevice")] = g["devices"].get(r.get("actualDevice"), 0) + 1
        if isinstance(r.get("gpuMemoryUsed"), (int, float)) and r["gpuMemoryUsed"] >= 0:
            g["vram"].append(r["gpuMemoryUsed"])
        g["time"] += float(r.get("executionTime") or 0)
        if r.get("fallbackReason"):
            g["fallback"] = r["fallbackReason"]

    required = [
        "media.probe", "media.thumb", "asset.face", "asr.decide",
        "asr.whisper-gpu", "asr.gender", "timeline.compose_plan",
        "timeline.preview", "render.export",
    ]
    coverage = []
    for name in required:
        g = groups.get(name)
        coverage.append({
            "task": name,
            "inWorkflow": bool(g),
            "count": g["count"] if g else 0,
            "devices": g["devices"] if g else {},
            "maxVramMB": max(g["vram"]) if g and g["vram"] else None,
            "seconds": round(g["time"], 3) if g else 0.0,
            "fallback": g["fallback"] if g else "",
        })
    out = {"clip": CLIP, "rows": len(rows), "groups": groups,
           "coverage": coverage,
           "output": str(OUT), "outputBytes": OUT.stat().st_size if OUT.exists() else 0}
    (ROOT / "docs/verification/round93/coverage_audit.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for c in coverage:
        print(f"{c['task']:26} in={c['inWorkflow']} n={c['count']:3d} "
              f"dev={c['devices']} vram={c['maxVramMB']} t={c['seconds']}s "
              f"{c['fallback'][:40]}")
    print("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
