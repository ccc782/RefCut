"""Round110 restart on a user-specified real source.

Runs understanding (ASR + window analysis) then decision, and writes the
plan/decision/summary into docs/verification/round110/real-piaorou.
No mock data, no synthetic clips.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import understanding as U  # noqa: E402
from core import decide  # noqa: E402
from core import asr  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--target", type=float, default=120.0)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--outdir", default="docs/verification/round110/real-piaorou")
    ap.add_argument("--tag", default="piaorou")
    args = ap.parse_args()

    src = str(args.source)
    print("[source]", src, flush=True)
    info = U.material_info(src)
    print("[material]", json.dumps(info, ensure_ascii=False), flush=True)

    outdir = ROOT / args.outdir
    outdir.mkdir(parents=True, exist_ok=True)
    transcript_path = outdir / "asr.json"
    if not transcript_path.exists():
        print("[asr] start", flush=True)
        a = asr.transcribe(
            src, progress=lambda m: print("[asr]", m, flush=True))
        if not a.get("ok"):
            raise SystemExit("[asr] failed: %s" % a.get("error"))
        transcript_path.write_text(
            json.dumps(a, ensure_ascii=False, indent=1), encoding="utf-8")
        print("[asr] segments=%d" % len(a.get("segments") or []), flush=True)
    else:
        print("[asr] reuse", transcript_path, flush=True)

    print("[analysis] start", flush=True)
    a = U.analyze(
        src, transcript=str(transcript_path),
        tier="auto", deep=True, link=True, recall=True,
        on_event=lambda m: print("[analysis]", m, flush=True),
        progress=lambda m: print("[progress]", m, flush=True),
    )
    print("[analysis] done", flush=True)
    if isinstance(a, dict):
        print("[analysis] keys", sorted(a.keys())[:20], flush=True)
        print("[analysis] events", len(a.get("events") or []), flush=True)

    print("[decide] start", flush=True)
    r = decide.build(
        src, target=args.target, style=args.style, use_llm=True,
        record=True,
        on_event=lambda m: print("[decide]", m, flush=True),
    )
    if not r.get("ok"):
        raise SystemExit("[decide] failed: %s" % r.get("error"))

    plan = r["plan"]
    (outdir / ("%s-plan.json" % args.tag)).write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    (outdir / ("%s-decision.json" % args.tag)).write_text(
        Path(r["record"]).read_text(encoding="utf-8"), encoding="utf-8")
    segs = plan.get("segments") or []
    info_out = {
        "source": src,
        "sourceId": info.get("id"),
        "duration": info.get("duration"),
        "target": args.target,
        "style": args.style,
        "planId": plan.get("planId"),
        "segments": len(segs),
        "durationSeconds": round(sum(
            float(s.get("timelineEnd") or 0) - float(s.get("timelineStart") or 0)
            for s in segs), 3),
        "eventIds": [s.get("eventId") for s in segs],
        "validationOk": (plan.get("validation") or {}).get("ok"),
        "summary": plan.get("summary"),
        "fingerprint": r.get("fingerprint"),
    }
    (outdir / "summary.json").write_text(
        json.dumps(info_out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", json.dumps(info_out, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
