# -*- coding: utf-8 -*-
"""第102轮 · 决策确定性验收。

两种口径，必须分开看：

  A. 端到端 5 次真实运行
     外部模型 ag/agnes-3.0-flash 不保证逐字确定（见 docs/第102轮 报告实测），
     所以这里比对的是"模型响应 → 方案"这一层之外的整体稳定性：
     候选顺序、unitId、排序规则、预算裁剪只要有一处不稳，就会在这里暴露。

  B. 固定响应重放 5 次
     用 A 里任意一次记录中的原始模型输出重放，不再请求模型。
     这一项才是"决策层确定性"的硬指标：必须 5/5 完全一致。

用法：
  python -X utf8 scripts/round102/determinism.py --video C:\\RefCutTest\\clip_talk_4min.mp4 ^
      --target 100 --runs 5 --tag 4min
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402

OUT = ROOT / "docs" / "verification" / "round102"


def summarize(plan):
    return {
        "planId": plan["planId"],
        "segments": [{
            "segmentId": s["segmentId"],
            "eventId": s["eventId"],
            "groupId": s.get("groupId"),
            "sourceStart": s["sourceStart"],
            "sourceEnd": s["sourceEnd"],
            "timelineStart": s["timelineStart"],
            "timelineEnd": s["timelineEnd"],
            "role": s.get("role"),
            "decision": s.get("decision"),
        } for s in plan["segments"]],
        "duration": plan["summary"]["duration"],
        "fingerprint": decide.plan_fingerprint(plan),
        "chosenUnits": [s["segmentId"] for s in plan["segments"]],
    }


def same(a, b, fields=("segments", "duration", "fingerprint")):
    diff = []
    for f in fields:
        if a[f] != b[f]:
            diff.append(f)
    return diff


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--target", type=float, default=100)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--tag", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    tag = args.tag or Path(args.video).stem
    rows = []
    print("=== A. 端到端 %d 次真实运行 | %s | target=%s ===" %
          (args.runs, tag, args.target), flush=True)
    for i in range(1, args.runs + 1):
        t0 = time.time()
        ev = []
        r = decide.build(args.video, target=args.target, style=args.style,
                         use_llm=True, on_event=lambda m: ev.append(m))
        if not r.get("ok"):
            rows.append({"run": i, "ok": False, "error": r.get("error")})
            print("run %d FAILED %s" % (i, r.get("error")), flush=True)
            continue
        s = summarize(r["plan"])
        rec = json.loads(Path(r["record"]).read_text(encoding="utf-8"))
        calls = rec.get("llm", {}).get("calls") or {}
        s.update({
            "run": i,
            "ok": True,
            "elapsed": round(time.time() - t0, 2),
            "record": r["record"],
            "llmRawSha1": {k: v.get("rawSha1") for k, v in calls.items()},
            "llmReplayed": {k: v.get("replayed") for k, v in calls.items()},
            "chosenUnitIds": rec.get("selection", {}).get("chosen"),
            "autoFilled": rec.get("selection", {}).get("autoFilled"),
            "dropped": rec.get("selection", {}).get("dropped"),
            "events": ev,
        })
        rows.append(s)
        print("run %d: %d 段 / %.3f 秒 / %s / raw=%s" %
              (i, len(s["segments"]), s["duration"], s["fingerprint"][:12],
               ",".join(str(v)[:8] for v in s["llmRawSha1"].values())), flush=True)

    ok_rows = [r for r in rows if r.get("ok")]
    e2e = {"runs": len(rows), "ok": len(ok_rows), "variants": {}}
    for r in ok_rows:
        key = json.dumps([r["chosenUnitIds"], r["duration"]], ensure_ascii=False)
        e2e["variants"].setdefault(key, []).append(r["run"])
    e2e["identical"] = len(e2e["variants"]) == 1
    e2e["distinctOutcomes"] = len(e2e["variants"])
    base = ok_rows[0] if ok_rows else None
    e2e["diffVsRun1"] = {}
    for r in ok_rows[1:]:
        e2e["diffVsRun1"][r["run"]] = {
            "fields": same(base, r),
            "duration": r["duration"],
            "fingerprint": r["fingerprint"],
            "llmRawSha1": r["llmRawSha1"],
            "baseRawSha1": base["llmRawSha1"],
        }
    print("\n端到端：%d 次运行产生 %d 种结果%s" %
          (len(ok_rows), e2e["distinctOutcomes"],
           "（完全一致）" if e2e["identical"] else ""), flush=True)

    print("\n=== B. 固定响应重放 %d 次（不请求模型）===" % args.runs, flush=True)
    rep_rows = []
    if base:
        for i in range(1, args.runs + 1):
            r = decide.replay(base["record"])
            if not r.get("ok"):
                rep_rows.append({"run": i, "ok": False, "error": r.get("error")})
                print("replay %d FAILED %s" % (i, r.get("error")), flush=True)
                continue
            s = summarize(r["plan"])
            s.update({"run": i, "ok": True,
                      "identicalToRecord": r["compare"]["identical"],
                      "diffs": r["compare"]["diffs"]})
            rep_rows.append(s)
            print("replay %d: %d 段 / %.3f 秒 / %s / 与记录一致=%s" %
                  (i, len(s["segments"]), s["duration"],
                   s["fingerprint"][:12], s["identicalToRecord"]), flush=True)
    rep_ok = [r for r in rep_rows if r.get("ok")]
    replay = {
        "runs": len(rep_rows),
        "ok": len(rep_ok),
        "identicalRuns": sum(1 for r in rep_ok if r["identicalToRecord"]
                             and r["fingerprint"] == rep_ok[0]["fingerprint"]),
        "allIdentical": bool(rep_ok) and all(
            r["identicalToRecord"] and r["fingerprint"] == rep_ok[0]["fingerprint"]
            for r in rep_ok),
        "record": base["record"] if base else "",
        "fingerprint": rep_ok[0]["fingerprint"] if rep_ok else "",
    }
    print("重放：%d/%d 次与记录完全一致，指纹 %s" %
          (replay["identicalRuns"], replay["ok"], replay["fingerprint"][:12]),
          flush=True)

    result = {
        "schema": "refcut.round102.determinism/1",
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "video": args.video,
        "tag": tag,
        "target": args.target,
        "style": args.style,
        "params": {"seed": decide.DECISION_SEED,
                   "temperature": decide.DECISION_TEMPERATURE,
                   "topP": decide.DECISION_TOP_P,
                   "orderPolicy": decide.ORDER_POLICY},
        "e2e": e2e,
        "replay": replay,
        "runs": rows,
        "replayRuns": rep_rows,
    }
    dst = Path(args.out) if args.out else OUT / ("determinism-%s.json" % tag)
    dst.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print("\n写出 %s" % dst, flush=True)
    return 0 if (e2e["ok"] == args.runs and replay["allIdentical"]) else 2


if __name__ == "__main__":
    sys.exit(main())
