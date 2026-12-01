#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 95 轮：三份素材的状态 / 字符级异常 / 字幕状态汇总。"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr  # noqa: E402

SRC = Path(os.environ.get("TEMP", ".")) / "r95"
OUT = ROOT / "docs/verification/round95"


def main():
    res = {}
    for name in ("4min", "20min", "60min"):
        p = SRC / f"align_{name}_segments.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        segs = d["segments"]
        reasons = Counter()
        levels = Counter()
        for s in segs:
            for it in s.get("alignmentIssues") or []:
                reasons[it["reason"]] += 1
                levels[it["level"]] += 1
        cues = asr.to_captions(segs)
        cs = Counter(c["alignmentStatus"] for c in cues)
        chars = Counter()
        for c in cues:
            for k, v in (c.get("alignmentChars") or {}).items():
                chars[k] += v
        res[name] = {
            "segments": len(segs),
            "status": dict(Counter(s.get("alignmentStatus") for s in segs)),
            "alignment": d["alignment"],
            "issues": {"levels": dict(levels), "reasons": dict(reasons)},
            "captions": len(cues), "captionStatus": dict(cs),
            "captionChars": dict(chars),
        }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(res, ensure_ascii=False,
                                                 indent=1), encoding="utf-8")
    for k, v in res.items():
        print(k, v["status"], "issues", v["issues"]["levels"],
              "captions", v["captions"], v["captionStatus"])
        print("   reasons", v["issues"]["reasons"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
