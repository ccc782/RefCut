# -*- coding: utf-8 -*-
"""第107轮验收：缓存命中 / 输入指纹一致性检查。

在已经跑过 run1..3 的目录上再构建一次，不刷新缓存。期望：
  - cacheHit=True
  - modelCalls=0
  - planFingerprint / segments 与指定的对照 run 完全一致

用法：
  python -X utf8 scripts/round107/check_cachehit.py --tag real-4min \
      --video C:\\RefCutTest\\clip_talk_4min.mp4 --target 120 --style variety
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402

OUT = ROOT / "docs" / "verification" / "round107"


def _seg_key(plan):
    return [(s.get("eventId"), s.get("sourceStart"), s.get("sourceEnd"),
             s.get("timelineStart")) for s in (plan.get("segments") or [])]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--video", required=True)
    ap.add_argument("--target", type=float, required=True)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--compare-run", default="run3")
    ap.add_argument("--out", default="run4-cachehit.json")
    args = ap.parse_args()

    outdir = OUT / args.tag
    prev_path = outdir / ("%s-plan.json" % args.compare_run)
    prev = json.loads(prev_path.read_text(encoding="utf-8"))

    calls = {"n": 0}
    orig = decide._post

    def counted(prompt, timeout=180, temperature=None, seed=None):
        calls["n"] += 1
        return orig(prompt, timeout=timeout, temperature=temperature,
                    seed=seed)

    decide._post = counted
    try:
        result = decide.build(args.video, target=args.target, style=args.style,
                              use_llm=True, record=False)
    finally:
        decide._post = orig

    plan = result["plan"]
    meta = {
        "tag": args.tag,
        "compareRun": args.compare_run,
        "cacheHit": plan["decision"].get("cacheHit"),
        "cacheGeneration": plan["decision"].get("cacheGeneration"),
        "modelCalls": calls["n"],
        "planId": plan.get("planId"),
        "prevPlanId": prev.get("planId"),
        "fingerprintSame": (decide.plan_fingerprint(plan)
                            == decide.plan_fingerprint(prev)),
        "segmentsSame": _seg_key(plan) == _seg_key(prev),
        "duration": (plan.get("summary") or {}).get("duration"),
        "validationOk": (plan.get("validation") or {}).get("ok"),
    }
    (outdir / args.out).write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))
    return 0 if (meta["cacheHit"] and meta["modelCalls"] == 0
                 and meta["fingerprintSame"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
