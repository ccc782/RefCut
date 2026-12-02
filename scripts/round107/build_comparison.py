# -*- coding: utf-8 -*-
"""第107轮：把 real-4min / real-60min 的原始证据汇总成 comparison.json。

只读取已经落盘的 run*-plan/meta/decision、replay1、run4-cachehit、
apply-export、diff-generations，不重新请求模型。

与第106轮的区别：额外汇总漏答补齐（completion）、叙事组接
（narrative）、预算牺牲明细（budget.dropped）和每次模型调用的
候选/决定数量。
"""
import json
import re
import sys
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "verification" / "round107"
BASE106 = ROOT / "docs" / "verification" / "round106"


def _load(p, default=None):
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def _model_coverage(record):
    """每次模型调用：候选数 / 响应里明确出现的 id 数。"""
    calls = ((record or {}).get("llm") or {}).get("calls") or {}
    out = {}
    for key, call in sorted(calls.items()):
        raw = call.get("raw") or ""
        ids = set(re.findall(r'"id"\s*:\s*"([^"]+)"', raw))
        out[key] = {
            "candidates": call.get("candidates"),
            "decided": len(ids),
            "rawChars": len(raw),
            "replayed": bool(call.get("replayed")),
            "error": call.get("error") or "",
        }
    return out


def _drop_audit(budget):
    rows = []
    for d in (budget or {}).get("dropped") or []:
        rows.append({
            "eventId": d.get("eventId"),
            "importance": d.get("importance"),
            "tier": d.get("tier"),
            "duration": d.get("duration"),
            "valueScore": d.get("valueScore"),
            "reason": d.get("reason") or d.get("dropReason"),
            "alternatives": (d.get("alternativesConsidered")
                             or d.get("dropAlternatives") or [])[:4],
        })
    return rows


def build_case(tag, video, target, style):
    d = OUT / tag
    summary = _load(d / "summary.json", {})
    runs = []
    for meta in summary.get("runs") or []:
        n = meta.get("run")
        rec = _load(d / ("run%d-decision.json" % n), {}) if n else {}
        runs.append({
            "run": n,
            "planId": meta.get("planId"),
            "duration": meta.get("duration"),
            "deviation": meta.get("deviation"),
            "segments": meta.get("segments"),
            "keptEventIds": meta.get("keptEventIds"),
            "cacheHit": meta.get("cacheHit"),
            "cacheGeneration": meta.get("cacheGeneration"),
            "modelCalls": meta.get("modelCalls"),
            "completion": meta.get("completion"),
            "narrative": meta.get("narrative"),
            "cleanup": meta.get("cleanup"),
            "decisionInputSha256": meta.get("decisionInputSha256"),
            "coveragePct": (meta.get("coverage") or {}).get("coveragePct"),
            "validationOk": (meta.get("validation") or {}).get("ok"),
            "budgetTarget": (meta.get("budget") or {}).get("target"),
            "budgetFinal": (meta.get("budget") or {}).get("final"),
            "budgetDropped": _drop_audit(meta.get("budget")),
            "elapsedSeconds": meta.get("elapsedSeconds"),
            "modelCoverage": _model_coverage(rec),
        })

    sets = {r["run"]: set(r.get("keptEventIds") or []) for r in runs}
    diffs = {}
    for a, b in combinations(sorted(sets), 2):
        sa, sb = sets[a], sets[b]
        if sa != sb:
            diffs["run%d_vs_run%d" % (a, b)] = {
                "onlyA": sorted(sa - sb),
                "onlyB": sorted(sb - sa),
                "shared": sorted(sa & sb),
                "jaccard": round(len(sa & sb) / max(1, len(sa | sb)), 4),
            }

    # 只认本轮最终方案的导出探针；-pre-fix / -run1 是历史或旁路证据。
    apply_files = sorted(
        f for f in d.glob("apply-export-*.json")
        if "pre-fix" not in f.name and "-run1" not in f.name)
    apply = _load(apply_files[0], {}) if apply_files else {}
    return {
        "video": video,
        "target": target,
        "style": style,
        "runs": runs,
        "distinctDurations": summary.get("distinctDurations"),
        "distinctPlanIds": summary.get("distinctPlanIds"),
        "distinctEventSets": len({tuple(r.get("keptEventIds") or [])
                                  for r in runs}),
        "eventSetDiffs": diffs,
        "replay": _load(d / "replay1.json"),
        "cacheHitRun": _load(d / "run4-cachehit.json"),
        "applyExport": {
            "file": apply_files[0].name if apply_files else "",
            "total": apply.get("total"),
            "passed": apply.get("passed"),
            "failed": apply.get("failed"),
            "seconds": apply.get("seconds"),
            "checks": apply.get("checks"),
        },
        "exportBlocked": _load(d / "export-blocked-r107-60min.json"),
        "generationDiff": _load(d / "diff-generations.json", {}),
    }


def _baseline106():
    base = _load(BASE106 / "comparison.json", {})
    out = {}
    for tag, case in (base.get("cases") or {}).items():
        out[tag] = {
            "durations": case.get("distinctDurations"),
            "eventSets": case.get("distinctEventSets"),
            "segments": [r.get("segments") for r in case.get("runs") or []],
            "dropped": [[(d.get("eventId"), d.get("importance"))
                         for d in (r.get("budget") or {}).get("dropped") or []]
                        for r in case.get("runs") or []],
            "replayIdentical": (case.get("replay") or {}).get("identical"),
            "cacheHit": (case.get("cacheHitRun") or {}).get("cacheHit"),
            "export": [case.get("applyExport", {}).get("passed"),
                       case.get("applyExport", {}).get("total")],
        }
    return out


def main():
    cases = {
        "real-4min": build_case(
            "real-4min", r"C:\RefCutTest\clip_talk_4min.mp4", 120.0,
            "variety"),
        "real-60min": build_case(
            "real-60min", r"C:\RefCutTest\v60.mp4", 300.0, "variety"),
    }
    payload = {
        "generatedFor": "round107",
        "cases": cases,
        "baselineRound106": _baseline106(),
    }
    (OUT / "comparison.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({
        tag: {
            "runs": len(c["runs"]),
            "durations": c["distinctDurations"],
            "eventSets": c["distinctEventSets"],
            "segments": [r.get("segments") for r in c["runs"]],
            "replayIdentical": (c.get("replay") or {}).get("identical"),
            "cacheHit": (c.get("cacheHitRun") or {}).get("cacheHit"),
            "export": [c["applyExport"].get("passed"),
                       c["applyExport"].get("total")],
        } for tag, c in cases.items()}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
