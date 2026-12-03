"""Round110: regenerate real 4min/60min plans from round105/107 decision
records via offline replay (no model calls). Writes plan + decision record
into docs/verification/round110 and a small summary for the report.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402


CASES = [
    ("docs/verification/round105/real-4min/after105-run1-decision.json",
     "docs/verification/round110/real-4min", "after110-4min", "4min"),
    ("docs/verification/round107/real-60min/run3-decision.json",
     "docs/verification/round110/real-60min", "after110-60min", "60min"),
]


def main():
    for rec_rel, out_rel, tag, label in CASES:
        rec = json.loads((ROOT / rec_rel).read_text(encoding="utf-8"))
        params = rec.get("params") or {}
        calls = (rec.get("llm") or {}).get("calls") or {}
        print("[%s] replay %s (calls=%d)" % (label, rec["planId"], len(calls)))

        result = decide.build(
            rec["source"]["path"],
            # requestedTarget 才是「用户当初要的」；0 = 当时是自动时长。
            target=(params.get("requestedTarget")
                    if params.get("requestedTarget") is not None
                    else (params.get("target") or 0.0)),
            style=params.get("style") or "variety",
            extra=params.get("extra") or "",
            use_llm=bool(params.get("use_llm", True)),
            replay=calls,
            record=True,
            on_event=lambda m: print("  " + str(m)),
        )
        if not result.get("ok"):
            raise SystemExit("[%s] replay failed: %s" % (label, result.get("error")))

        outdir = ROOT / out_rel
        outdir.mkdir(parents=True, exist_ok=True)
        plan = result["plan"]
        (outdir / ("%s-plan.json" % tag)).write_text(
            json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        rec_src = Path(result["record"])
        rec_dst = outdir / ("%s-decision.json" % tag)
        rec_dst.write_text(rec_src.read_text(encoding="utf-8"), encoding="utf-8")

        summary = plan.get("summary") or {}
        contract = plan.get("contract") or {}
        segs = plan.get("segments") or []
        ids = [s.get("eventId") or s.get("id") for s in segs]
        def seg_seconds(s):
            try:
                return float(s.get("timelineEnd")) - float(s.get("timelineStart"))
            except (TypeError, ValueError):
                return float(s.get("sourceEnd") or 0) - float(s.get("sourceStart") or 0)

        info = {
            "label": label,
            "sourceRecord": rec_rel,
            "sourcePlanId": rec.get("planId"),
            "planId": plan.get("planId"),
            "segments": len(segs),
            "durationSeconds": round(sum(seg_seconds(s) for s in segs), 3),
            "target": params.get("target"),
            "eventIds": ids,
            "validationOk": (plan.get("validation") or {}).get("ok"),
            "takeRepaired": summary.get("takeRepaired"),
            "highValueProtected": summary.get("highValueProtected"),
            "narrativeClosures": summary.get("narrativeClosures"),
            "eventCoverageRepairs": summary.get("eventCoverageRepairs"),
            "takeRepairActions": len(contract.get("takeRepair") or []),
            "highValueAudit": len(contract.get("highValueAudit") or []),
            "fingerprint": result.get("fingerprint"),
            "offlineReplay": True,
        }
        (outdir / "summary.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
        print("[%s] %s seg=%d dur=%.3f ok=%s" % (
            label, plan.get("planId"), info["segments"],
            info["durationSeconds"], info["validationOk"]))


if __name__ == "__main__":
    main()
