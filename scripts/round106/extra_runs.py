# -*- coding: utf-8 -*-
"""第106轮验收：在已有 run1..N 之后追加若干次“重新生成”运行。

只追加 run<N>-plan/decision/meta 并更新 summary.json 与逐次差异，
不改写已有运行，保证已导出的 run1-plan 仍然对得上。

用法：
  python -X utf8 scripts/round106/extra_runs.py --tag real-60min \
      --video C:\\RefCutTest\\v60.mp4 --target 300 --start 4 --count 2
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "scripts" / "round106"))

from core import decide  # noqa: E402
import run_real as rr  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--video", required=True)
    ap.add_argument("--target", type=float, required=True)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--start", type=int, default=4)
    ap.add_argument("--count", type=int, default=2)
    args = ap.parse_args()

    outdir = ROOT / "docs" / "verification" / "round106" / args.tag
    summary_path = outdir / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    runs = summary.get("runs") or []
    known = {r.get("run") for r in runs}
    added = []

    for run in range(args.start, args.start + args.count):
        if run in known:
            continue
        print("[%s] run%d refresh=True ..." % (rr._now(), run), flush=True)
        r = rr.run_one(Path(args.video), args.target, args.style, args.tag,
                       run, outdir, True)
        print(json.dumps({"run": run, "ok": r.get("ok"),
                          "error": r.get("error"),
                          "calls": r.get("calls"),
                          "duration": (r.get("meta") or {}).get("duration"),
                          "segments": (r.get("meta") or {}).get("segments")},
                         ensure_ascii=False), flush=True)
        if not r.get("ok"):
            break
        runs.append(r["meta"])
        added.append(r)

    summary["runs"] = runs
    summary["distinctInputSha"] = sorted({r.get("decisionInputSha256")
                                          for r in runs if r.get("inputSha256")
                                          or r.get("decisionInputSha256")})
    summary["distinctDurations"] = sorted({r.get("duration") for r in runs})
    summary["distinctPlanIds"] = sorted({r.get("planId") for r in runs})
    summary["distinctEventSets"] = len({
        tuple(r.get("keptEventIds") or []) for r in runs})
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                            encoding="utf-8")

    # 追加逐次差异（保持已有 key 不变）
    diff_path = outdir / "diff-generations.json"
    diffs = (json.loads(diff_path.read_text(encoding="utf-8"))
             if diff_path.exists() else {})
    prev_run = max(known) if known else None
    for r in added:
        prev_path = outdir / ("run%d-decision.json" % prev_run)
        cur_path = outdir / ("run%d-decision.json" % r["meta"]["run"])
        if prev_path.exists() and cur_path.exists():
            a = json.loads(prev_path.read_text(encoding="utf-8"))
            b = json.loads(cur_path.read_text(encoding="utf-8"))
            diffs["run%d-vs-run%d" % (prev_run, r["meta"]["run"])] = \
                decide.compare_generations(a, b)
        prev_run = r["meta"]["run"]
    diff_path.write_text(json.dumps(diffs, ensure_ascii=False, indent=1),
                         encoding="utf-8")
    print(json.dumps({"added": [r["meta"]["run"] for r in added],
                      "totalRuns": len(runs)}, ensure_ascii=False))
    return 0 if len(added) == args.count else 1


if __name__ == "__main__":
    raise SystemExit(main())
