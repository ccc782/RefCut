# -*- coding: utf-8 -*-
"""第101轮：逐素材 before/after 对照（只读既有 JSON，便于报告引用）。"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "docs" / "verification" / "round101"


def stat(p):
    p = OUT / p
    if not p.exists():
        return None
    u = json.loads(p.read_text(encoding="utf-8"))
    cov = u.get("coverage") or {}
    evs = u.get("events") or []
    types = {}
    for e in evs:
        t = e.get("type") or "unknown"
        types[t] = types.get(t, 0) + 1
    return {
        "events": len(evs),
        "eventTypes": dict(sorted(types.items(), key=lambda kv: -kv[1])),
        "windowsTotal": cov.get("windowsTotal"),
        "windowsAnalyzed": cov.get("windowsAnalyzed"),
        "coverageRatio": cov.get("coverageRatio"),
        "unprocessedRanges": len(cov.get("unprocessedRanges") or []),
        "analysisComplete": u.get("analysisComplete"),
        "groups": len(u.get("eventGroups") or []),
        "persons": len(u.get("persons") or []),
        "speakers": len(u.get("speakers") or []),
        "recall": u.get("recall"),
        "valueSummary": u.get("valueSummary"),
        "eventEndMax": round(max([e["end"] for e in evs] or [0]), 1),
        "eventStartMin": round(min([e["start"] for e in evs] or [0]), 1),
        "lowConfidence": sum(1 for e in evs if float(e.get("confidence") or 0) < 0.5),
        "crossWindowMerged": sum(1 for e in evs if e.get("crossWindowMerged")),
        "withValue": sum(1 for e in evs if e.get("value")),
        "cost": u.get("cost"),
    }


rows = {}
for tag in ("4min", "20min", "60min"):
    for phase in ("before", "after"):
        s = stat("understanding-%s-%s.json" % (tag, phase))
        if s:
            rows["%s-%s" % (tag, phase)] = s
(OUT / "compare-before-after.json").write_text(
    json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps({k: {kk: v[kk] for kk in ("events", "windowsAnalyzed", "windowsTotal",
                                          "coverageRatio", "groups", "eventEndMax")}
                  for k, v in rows.items()}, ensure_ascii=False, indent=1))
