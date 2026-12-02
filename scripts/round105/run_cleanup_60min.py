# -*- coding: utf-8 -*-
"""第105轮 · 60 分钟真实转写上的九阶段清理统计（只读，不落工程）。

用法：python scripts/round105/run_cleanup_60min.py [transcript.json]
默认读取 C:/RefCutTest/v60.transcript.json。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import cleanup  # noqa: E402

OUT = ROOT / "docs" / "verification" / "round105" / "cleanup-60min.json"


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        r"C:\RefCutTest\v60.transcript.json")
    data = json.loads(src.read_text(encoding="utf-8"))
    segments = data["segments"] if isinstance(data, dict) else data
    t0 = time.time()
    res = cleanup.build(segments, asset_id="v60", compact=True)
    elapsed = round(time.time() - t0, 2)
    out = {
        "schema": "refcut.round105.cleanup-60min/1",
        "source": str(src),
        "sourceCount": len(segments),
        "elapsedSeconds": elapsed,
        "stats": res.get("stats"),
        "facts": res.get("facts"),
        "reviewStats": (res.get("review") or {}).get("stats"),
        "policy": res.get("policy"),
        "sampleCuts": (res.get("cuts") or [])[:20],
        "sampleAccepted": (res.get("review") or {}).get("accepted", [])[:20],
        "sampleRejected": (res.get("review") or {}).get("rejected", [])[:20],
        "note": ("这是清理规则给出的候选删除计划，尚未应用到任何工程，"
                 "也没有经过模型/人工二次确认。cutSeconds 是候选删除总时长，"
                 "不能当成成片已经剪掉这么多。"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out["stats"], ensure_ascii=False, indent=1))
    print("elapsed", elapsed)


if __name__ == "__main__":
    main()
