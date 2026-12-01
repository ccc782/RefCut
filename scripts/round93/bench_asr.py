#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮中文 ASR 对照：SenseVoice CPU / Whisper small GPU / Whisper medium GPU。

用法：
    python scripts/round93/bench_asr.py --clip C:\\RefCutTest\\clip_4min.mp4 \
        --out docs/verification/round93

输出每个引擎一份 JSON（segments 全量）+ 汇总表。字符一致率是对 SenseVoice
的交叉比对，不是人工标注的准确率；专有名词命中数另行统计。
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, asr_gpu, asr_sense, gpu  # noqa: E402

HOT = ["东东", "飘柔", "刘旭东", "大将军", "三角洲", "航天", "重楼", "威龙",
       "老板", "打手", "陪玩", "电竞", "开庭", "剧本"]


def norm(text):
    return "".join(ch for ch in (text or "") if not ch.isspace())


def run_one(engine, size, clip, out_dir):
    t0 = time.perf_counter()
    if engine == "sensevoice":
        data = asr_sense.transcribe(str(clip))
        label = "sensevoice_cpu"
    else:
        data = asr_gpu.transcribe(str(clip), size=size)
        label = f"whisper_{size}_gpu"
    wall = time.perf_counter() - t0
    text = data.get("text") or "".join(
        (s.get("text") or "") for s in (data.get("segments") or []))
    segs = data.get("segments") or []
    hits = {w: text.count(w) for w in HOT if text.count(w)}
    row = {
        "engine": engine, "label": label, "size": size,
        "ok": bool(data.get("ok")), "error": data.get("error") or "",
        "wallSeconds": round(wall, 3),
        "audioSeconds": data.get("duration"),
        "rtf": round(wall / float(data["duration"]), 4)
        if data.get("duration") else None,
        "segments": len(segs),
        "chars": len(norm(text)),
        "hotwordHits": hits,
        "hotwordTotal": sum(hits.values()),
        "gpu": data.get("gpu") or "",
        "vramMB": data.get("vramMB"),
        "vramPeakMB": data.get("vramPeakMB"),
        "runSeconds": data.get("runSeconds"),
        "loadSeconds": data.get("loadSeconds"),
        "fallbackReason": data.get("fallbackReason") or "",
        "text": text,
        "segmentList": segs,
    }
    (out_dir / f"asr_{label}.json").write_text(
        json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clip", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs/verification/round93"))
    ap.add_argument("--engines", default="sensevoice,whisper")
    ap.add_argument("--sizes", default="small,medium")
    args = ap.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    if "sensevoice" in args.engines:
        rows.append(run_one("sensevoice", "", args.clip, out_dir))
    if "whisper" in args.engines:
        for size in [x.strip() for x in args.sizes.split(",") if x.strip()]:
            rows.append(run_one("whisper", size, args.clip, out_dir))

    base = next((r for r in rows if r["label"] == "sensevoice_cpu"), None)
    for r in rows:
        if base and r is not base:
            r["agreeWithSenseVoice"] = round(difflib.SequenceMatcher(
                None, norm(base["text"]), norm(r["text"])).ratio(), 4)

    summary = {"clip": str(args.clip), "rows": rows,
               "env": {"vendor": gpu.detect().get("vendor"),
                       "gpu": gpu.gpu_name(), "vram": gpu.vram()}}
    (out_dir / "asr_compare.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{'engine':22} {'sec':>8} {'rtf':>7} {'segs':>5} {'chars':>6} "
          f"{'hot':>4} {'agree':>7} {'vram':>6}")
    for r in rows:
        print(f"{r['label']:22} {r['wallSeconds']:8.2f} "
              f"{str(r['rtf']):>7} {r['segments']:5d} {r['chars']:6d} "
              f"{r['hotwordTotal']:4d} "
              f"{str(r.get('agreeWithSenseVoice','')):>7} "
              f"{str(r.get('vramPeakMB') or r.get('vramMB') or ''):>6}")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    raise SystemExit(main())
