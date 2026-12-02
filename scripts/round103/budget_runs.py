# -*- coding: utf-8 -*-
"""第103轮 · 4/20/30/60 分钟时长预算回归（真实模型取舍）。

每个素材跑 3 次 decide.build(use_llm=True)，记录 budget 报告。
目标：30 min 不再超 1.08；4 min 不能因为收紧预算掉到 <0.85。

用法：python -X utf8 scripts/round103/budget_runs.py [--runs 3]
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402

OUT = ROOT / "docs" / "verification" / "round103"
MATS = [
    ("4min", r"C:\RefCutTest\clip_talk_4min.mp4", 120),
    ("20min", r"C:\RefCutTest\v20.mp4", 600),
    ("30min", r"C:\RefCutTest\v30.mp4", 900),
    ("60min", r"C:\RefCutTest\v60.mp4", 900),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    rows = []
    for key, video, target in MATS:
        if not Path(video).exists():
            rows.append({"material": key, "ok": False, "error": "素材缺失"})
            continue
        for i in range(a.runs):
            t0 = time.time()
            r = decide.build(video, target=target, style="variety",
                             use_llm=True, record=False)
            sec = round(time.time() - t0, 1)
            b = ((r.get("plan") or {}).get("budget") or {}) if r.get("ok") else {}
            row = {
                "material": key, "run": i + 1, "target": target,
                "ok": bool(r.get("ok")), "error": r.get("error") or "",
                "seconds": sec,
                "segments": len((r.get("plan") or {}).get("segments") or []),
                "predicted": b.get("predicted"), "final": b.get("final"),
                "deviationPct": b.get("deviationPct"),
                "hardLimit": b.get("hardLimit"),
                "dropped": len(b.get("dropped") or []),
                "mustKeepSeconds": b.get("mustKeepSeconds"),
                "compressibleSeconds": b.get("compressibleSeconds"),
                "overrunReason": b.get("overrunReason") or "",
            }
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "budget-runs.json").write_text(
        json.dumps({"schema": "refcut.round103.budget/1",
                    "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "runs": rows}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    bad = [r for r in rows if not r.get("ok") or
           (r.get("final") or 0) > (r.get("hardLimit") or 1e9) + 0.5]
    print("超出硬上限/失败：", len(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
