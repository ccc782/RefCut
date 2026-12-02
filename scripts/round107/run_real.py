# -*- coding: utf-8 -*-
"""第107轮真实素材验收：3 次生成 + 离线重放 + 漏答/叙事/预算记录。"""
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


def _meta(plan, tag, run, calls, elapsed):
    segs = plan.get("segments") or []
    summary = plan.get("summary") or {}
    budget = plan.get("budget") or {}
    contract = plan.get("contract") or {}
    narrative = plan.get("narrative") or {}
    kept = []
    for s in segs:
        eid = s.get("eventId")
        if eid and eid not in kept:
            kept.append(eid)
    return {
        "tag": tag, "run": run, "time": _now(),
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
        "modelCalls": calls,
        "completion": {
            "initialMissing": contract.get("initialMissing"),
            "filledByLlm": contract.get("filledByLlm"),
            "modelOmitted": contract.get("modelOmitted"),
            "fillCalls": contract.get("fillCalls"),
            "chunks": contract.get("completion"),
        },
        "narrative": {
            "events": narrative.get("narrativeEvents"),
            "segments": narrative.get("segments"),
            "avgSegmentSeconds": narrative.get("avgSegmentSeconds"),
            "avgEventSeconds": narrative.get("avgEventSeconds"),
            "shortSegments": narrative.get("shortSegments"),
            "isolatedSegments": narrative.get("isolatedSegments"),
            "incompleteDialogues": narrative.get("incompleteDialogues"),
            "fragmentation": narrative.get("fragmentation"),
        },
        "cleanup": plan.get("cleanup") or {},
        "coverage": {
            "coveragePct": (plan.get("coverageAudit") or {}).get("coveragePct"),
            "counts": (plan.get("coverageAudit") or {}).get("counts"),
        },
        "validation": plan.get("validation") or {},
        "budget": budget,
        "elapsedSeconds": round(elapsed, 2),
    }


def run_one(video, target, style, tag, run, outdir, refresh):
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
                         use_llm=True, record=True, refresh=refresh)
    finally:
        decide._post = orig
    elapsed = time.time() - t0
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error"), "run": run}
    plan = r["plan"]
    meta = _meta(plan, tag, run, calls["n"], elapsed)
    (outdir / ("run%d-plan.json" % run)).write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    rec_path = r.get("record") or ""
    if rec_path and Path(rec_path).exists():
        rec = json.loads(Path(rec_path).read_text(encoding="utf-8"))
        (outdir / ("run%d-decision.json" % run)).write_text(
            json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        meta["recordPath"] = str(rec_path)
        meta["recordCopy"] = str(outdir / ("run%d-decision.json" % run))
    (outdir / ("run%d-meta.json" % run)).write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "plan": plan, "meta": meta,
            "record": rec_path, "calls": calls["n"]}


def replay_one(tag, outdir, record_src):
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
        "tag": tag, "time": _now(), "ok": bool(rep.get("ok")),
        "error": rep.get("error") or "",
        "identical": bool((rep.get("compare") or {}).get("identical")),
        "modelCalls": calls["n"],
        "elapsedSeconds": round(time.time() - t0, 2),
        "diffs": (rep.get("compare") or {}).get("diffs") or [],
        "inputSame": ((rep.get("compare") or {}).get("oldInputSha256")
                      == (rep.get("compare") or {}).get("newInputSha256")),
    }
    (outdir / "replay1.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    if rep.get("ok") and rep.get("plan"):
        (outdir / "replay1-plan.json").write_text(
            json.dumps(rep["plan"], ensure_ascii=False, indent=1),
            encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--target", type=float, required=True)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--refresh-all", action="store_true",
                    help="三次都强制新生成（改代码后避免复用旧缓存）")
    args = ap.parse_args()
    video = Path(args.video)
    outdir = ROOT / "docs" / "verification" / "round107" / args.tag
    outdir.mkdir(parents=True, exist_ok=True)
    results = []
    plan_runs = ((1, True), (2, True), (3, True)) if args.refresh_all \
        else ((1, False), (2, True), (3, True))
    for run, refresh in plan_runs:
        print("[%s] run%d refresh=%s ..." % (_now(), run, refresh),
              flush=True)
        r = run_one(video, args.target, args.style, args.tag, run, outdir,
                    refresh)
        print(json.dumps({"run": run, "ok": r.get("ok"),
                          "error": r.get("error"),
                          "calls": r.get("calls"),
                          "duration": (r.get("meta") or {}).get("duration"),
                          "segments": (r.get("meta") or {}).get("segments"),
                          "missing": (r.get("meta") or {}).get(
                              "completion", {}).get("modelOmitted")},
                         ensure_ascii=False), flush=True)
        results.append(r)
        if not r.get("ok"):
            break
    rec = results[0].get("record") if results and results[0].get("ok") else ""
    rep = replay_one(args.tag, outdir, rec) if rec else {"ok": False}
    diffs = {}
    for a, b in ((1, 2), (2, 3)):
        pa = outdir / ("run%d-decision.json" % a)
        pb = outdir / ("run%d-decision.json" % b)
        if pa.exists() and pb.exists():
            diffs["run%d-vs-run%d" % (a, b)] = decide.compare_generations(
                json.loads(pa.read_text(encoding="utf-8")),
                json.loads(pb.read_text(encoding="utf-8")))
    (outdir / "diff-generations.json").write_text(
        json.dumps(diffs, ensure_ascii=False, indent=1), encoding="utf-8")
    metas = [r["meta"] for r in results if r.get("ok")]
    summary = {
        "tag": args.tag, "video": str(video), "target": args.target,
        "style": args.style, "time": _now(),
        "runs": metas, "replay": rep,
        "distinctDurations": sorted({r["duration"] for r in metas}),
        "distinctPlanIds": sorted({r["planId"] for r in metas}),
        "distinctEventSets": len({tuple(r["keptEventIds"]) for r in metas}),
    }
    (outdir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"summary": str(outdir / "summary.json")},
                     ensure_ascii=False))
    return 0 if len(metas) == 3 else 1


if __name__ == "__main__":
    raise SystemExit(main())
