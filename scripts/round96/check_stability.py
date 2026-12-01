#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮：真实 4min 素材的确定性与缓存一致性。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align  # noqa: E402

OUT = ROOT / "docs/verification/round96"
T = Path(os.environ.get("TEMP", "."))
ASR = T / "refcut-asr/asr_f365618f12a7aaef.json"
WAV = T / "refcut94-4min.wav"


def sig(segs):
    return [(s.get("alignmentStatus"), s.get("alignmentReason"),
             tuple((w.get("text"), w.get("start"), w.get("end"),
                    w.get("alignmentMethod"), w.get("alignmentStatus"),
                    bool(w.get("estimatedTime")), w.get("reason"))
                   for w in s.get("words") or []))
            for s in segs]


def load():
    return json.loads(ASR.read_text(encoding="utf-8"))["segments"]


def main():
    a = load()
    m1 = align.align_segments(str(WAV), a, source="clip_talk_4min.mp4",
                              use_cache=False)
    sa = sig(a)
    b = load()
    m2 = align.align_segments(str(WAV), b, source="clip_talk_4min.mp4",
                              use_cache=False)
    sb = sig(b)
    c = load()
    m3 = align.align_segments(str(WAV), c, source="clip_talk_4min.mp4",
                              use_cache=True)
    sc = sig(c)
    result = {
        "coldRun1": {k: m1.get(k) for k in ("aligned", "partial", "failed",
                                            "cacheHits", "seconds")},
        "coldRun2": {k: m2.get(k) for k in ("aligned", "partial", "failed",
                                            "cacheHits", "seconds")},
        "warmRun": {k: m3.get(k) for k in ("aligned", "partial", "failed",
                                           "cacheHits", "seconds")},
        "deterministic": sa == sb,
        "warmEqualsCold": sa == sc,
        "charsCompared": sum(len(x[2]) for x in sa),
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "stability.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["deterministic"] and result["warmEqualsCold"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
