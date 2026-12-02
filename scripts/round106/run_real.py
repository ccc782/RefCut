# -*- coding: utf-8 -*-
"""第106轮真实素材验收：同一输入连续 3 次 + 1 次离线重放。

用法：
  python -X utf8 scripts/round106/run_real.py --video C:\\RefCutTest\\clip_talk_4min.mp4 \
      --target 120 --tag real-4min

run1 默认复用缓存；run2/run3 用 refresh=True 强制新生成，用来观察模型
非确定性。replay 用 run1 的决策记录离线重算，并断言不请求模型。
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _plan_meta(plan, tag, run, calls, elapsed):
    segs = plan.get("segments") or []
    summary = plan.get("summary") or {}
    kept = []
    for s in segs:
        eid = s.get("eventId")
        if eid and eid not in kept:
            kept.append(eid)
    return {
        "tag": tag,
        "run": run,
        "time": _now(),
        "planId": plan.get("planId"),
        "target": summary.get("target"),
        "duration": summary.get("duration"),
        "deviation": round(float(summary.get("duration") or 0)
                           - float(summary.get("target") or 0), 3),
        "segments": len(segs),
        "keptEventIds": kept,
        "cacheHit": (plan.get("decision") or {}).get("cacheHit"),
        "cacheGeneration": (plan.get("decision") or {}).get("cacheGeneration"),
        "decisionInputSha256": plan.get("decisionInputSha256"),
        "promptVersion": (plan.get("decision") or {}).get("promptVersion"),
        "callKeys": (plan.get("decision") or {}).get("callKeys"),
        "cleanup": plan.get("cleanup") or {},
        "coverage": {
            "coveragePct": (plan.get("coverageAudit") or {}).get("coveragePct"),
            "counts": (plan.get("coverageAudit") or {}).get("counts"),
            "chosenTiers":
                (plan.get("coverageAudit") or {}).get("chosenTiers"),
        },
        "validation": plan.get("validation") or {},
        "budget": plan.get("budget") or {},
        "modelCalls": calls,
        "elapsedSeconds": round(elapsed, 2),
    }


def run_one(video, target, style, tag, run, outdir, refresh, record=True):
    calls = {"n": 0}
    orig = decide._post

    def counted(prompt, timeout=180, temperature=None, seed=None):
        calls["n"] += 1
        return orig(prompt, timeout=timeout, temperature=temperature,
                    seed=seed)

    decide._post = counted
    t0 = time.time()
    try:
        r = decide.build(str(video), target=target, style=style,
                         use_llm=True, record=record, refresh=refresh)
    finally:
        decide._post = orig
    elapsed = time.time() - t0
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error"), "run": run}
    plan = r["plan"]
    meta = _plan_meta(plan, tag, run, calls["n"], elapsed)
    (outdir / ("run%d-plan.json" % run)).write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    rec_path = r.get("record") or ""
    if record and rec_path and Path(rec_path).exists():
        rec = json.loads(Path(rec_path).read_text(encoding="utf-8"))
        (outdir / ("run%d-decision.json" % run)).write_text(
            json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        meta["recordPath"] = str(rec_path)
        meta["recordCopy"] = str(outdir / ("run%d-decision.json" % run))
    (outdir / ("run%d-meta.json" % run)).write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "plan": plan, "meta": meta,
            "record": rec_path, "calls": calls["n"]}


def replay_one(video, tag, outdir, record_src, run=1):
    """离线重放：任何模型请求都算失败。"""
    calls = {"n": 0}

    def forbidden(*a, **kw):
        calls["n"] += 1
        raise RuntimeError("replay 不应请求模型")

    orig = decide._post
    decide._post = forbidden
    t0 = time.time()
    try:
        rep = decide.replay(record_src)
    finally:
        decide._post = orig
    out = {
        "tag": tag,
        "time": _now(),
        "ok": bool(rep.get("ok")),
        "error": rep.get("error") or "",
        "identical": bool((rep.get("compare") or {}).get("identical")),
        "modelCalls": calls["n"],
        "elapsedSeconds": round(time.time() - t0, 2),
        "diffs": (rep.get("compare") or {}).get("diffs") or [],
        "inputSame": ((rep.get("compare") or {}).get("oldInputSha256")
                      == (rep.get("compare") or {}).get("newInputSha256")),
    }
    (outdir / ("replay%d.json" % run)).write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    if rep.get("ok") and rep.get("plan"):
        (outdir / ("replay%d-plan.json" % run)).write_text(
            json.dumps(rep["plan"], ensure_ascii=False, indent=1),
            encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--target", type=float, required=True)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--outdir", default="")
    args = ap.parse_args()
    video = Path(args.video)
    if not video.exists():
        print(json.dumps({"ok": False, "error": "素材不存在: %s" % video},
                         ensure_ascii=False))
        return 2
    outdir = Path(args.outdir) if args.outdir else (
        ROOT / "docs" / "verification" / "round106" / args.tag)
    outdir.mkdir(parents=True, exist_ok=True)
    results = []
    for run, refresh in ((1, False), (2, True), (3, True)):
        print("[%s] run%d refresh=%s ..." % (_now(), run, refresh),
              flush=True)
        r = run_one(video, args.target, args.style, args.tag, run, outdir,
                    refresh)
        print(json.dumps({"run": run, "ok": r.get("ok"),
                          "error": r.get("error"),
                          "calls": r.get("calls"),
                          "duration": (r.get("meta") or {}).get("duration"),
                          "segments": (r.get("meta") or {}).get("segments"),
                          "cacheHit": (r.get("meta") or {}).get("cacheHit")},
                         ensure_ascii=False), flush=True)
        results.append(r)
        if not r.get("ok"):
            break
    if all(x.get("ok") for x in results):
        rep = replay_one(video, args.tag, outdir, results[0]["record"], 1)
        print(json.dumps(rep, ensure_ascii=False), flush=True)
        recs = []
        for i in (1, 2, 3):
            p = outdir / ("run%d-decision.json" % i)
            recs.append(json.loads(p.read_text(encoding="utf-8"))
                        if p.exists() else None)
        diffs = {}
        for a, b, name in ((0, 1, "run1-vs-run2"), (1, 2, "run2-vs-run3")):
            if recs[a] and recs[b]:
                diffs[name] = decide.compare_generations(recs[a], recs[b])
        (outdir / "diff-generations.json").write_text(
            json.dumps(diffs, ensure_ascii=False, indent=1),
            encoding="utf-8")
        metas = [x["meta"] for x in results]
        summary = {
            "tag": args.tag,
            "video": str(video),
            "target": args.target,
            "style": args.style,
            "runs": metas,
            "replay": rep,
            "distinctInputSha": sorted({
                m.get("decisionInputSha256") for m in metas}),
            "distinctDurations": sorted({
                m.get("duration") for m in metas}),
            "distinctPlanIds": sorted({m.get("planId") for m in metas}),
        }
        (outdir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=1),
            encoding="utf-8")
        print(json.dumps({"summary": str(outdir / "summary.json")},
                         ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
