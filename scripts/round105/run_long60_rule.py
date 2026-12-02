# -*- coding: utf-8 -*-
"""第105轮 · 60 分钟真实快照上的规则层只读分析。

不请求模型、不生成剪辑方案、不改工程；只验证 units / take 组 /
叙事前置在长素材上是否真的触发。默认读本机 RefCut 理解缓存。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide as D  # noqa: E402

DEFAULT = Path(os.environ.get("LOCALAPPDATA", "")) / "RefCut" / "understanding" / \
    "69f95224cf47" / "understanding.json"
OUT = ROOT / "docs" / "verification" / "round105" / "long60-rule-analysis.json"


def main():
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    u = json.loads(p.read_text(encoding="utf-8"))
    m = u.get("material") or {}
    units, bad = D._units(u, float(m.get("duration") or 0))
    kept = []
    for x in sorted(units, key=lambda z: (round(float(z["start"]), 3),
                                          round(float(z["end"]), 3),
                                          z["unitId"])):
        x["importance"] = D._score(x, kept, "variety")
        if x["importance"] < 0.12 and not x.get("quotes"):
            continue
        kept.append(x)
    groups = D.TG.build(kept)
    need = [x for x in kept if x.get("requires")]
    prev = [x for x in kept if x.get("prevUnitId")]
    threads = sorted({x.get("thread") for x in kept if x.get("thread")})
    out = {
        "schema": "refcut.round105.long60-rule-analysis/1",
        "material": m.get("name"),
        "duration": m.get("duration"),
        "windows": len(u.get("windows") or []),
        "events": len(u.get("events") or []),
        "units": len(units),
        "candidates": len(kept),
        "invalid": len(bad),
        "takeGroups": len(groups),
        "takeGroupSizes": [len(g.get("unitIds") or g.get("ids") or [])
                           for g in groups],
        "unitsWithRequires": len(need),
        "unitsWithPrev": len(prev),
        "narrativeThreads": len(threads),
        "takeGroupSamples": groups[:10],
        "requiresSamples": [{"unitId": x["unitId"], "requires": x.get("requires"),
                             "type": x.get("type")} for x in need[:10]],
        "threadSamples": threads[:8],
        "note": ("只读规则层：未请求模型、未生成剪辑方案、未改工程。"
                 "用于验证第105轮 take 组与叙事前置在 60 分钟真实快照上的"
                 "实际触发情况。"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1)[:1200])


if __name__ == "__main__":
    main()
