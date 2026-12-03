"""Round110: deterministic plan repair for source-range overlap.

Only fixes overlaps and a 3s same-event fragment; it does not call models and
does not change event selection. Used for the user-specified piaorou source.
"""
import argparse
import json
from pathlib import Path


def seg_seconds(s):
    return float(s.get("sourceEnd") or 0) - float(s.get("sourceStart") or 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", required=True)
    args = ap.parse_args()

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    segs = [dict(s) for s in (plan.get("segments") or [])]
    repairs = []

    # 1) merge adjacent same-group segments separated by a tiny cleaned pause
    merged = []
    for s in segs:
        if merged:
            prev = merged[-1]
            same_group = (str(prev.get("groupId") or "")
                          and str(prev.get("groupId")) == str(s.get("groupId")))
            gap = float(s.get("sourceStart") or 0) - float(prev.get("sourceEnd") or 0)
            if same_group and -0.01 <= gap <= 0.6:
                old = (prev["segmentId"], s["segmentId"])
                prev["sourceEnd"] = max(float(prev["sourceEnd"]),
                                        float(s["sourceEnd"]))
                ids = list(prev.get("eventIds") or [])
                for e in (s.get("eventIds") or [s.get("eventId")]):
                    if e and e not in ids:
                        ids.append(e)
                prev["eventIds"] = ids
                linked = list(prev.get("linkedEvents") or [])
                for e in (s.get("linkedEvents") or []):
                    if e not in linked:
                        linked.append(e)
                prev["linkedEvents"] = linked
                prev["reason"] = (str(prev.get("reason") or "")
                                  + " / " + str(s.get("reason") or "")).strip(" /")
                repairs.append({
                    "action": "merge_same_group_fragment",
                    "from": old,
                    "sourceStart": prev.get("sourceStart"),
                    "sourceEnd": prev.get("sourceEnd"),
                    "gap": round(gap, 3),
                })
                continue
        merged.append(s)
    segs = merged

    # 2) trim any remaining source overlap by shortening the earlier segment
    for i in range(len(segs) - 1):
        a, b = segs[i], segs[i + 1]
        a_end = float(a.get("sourceEnd") or 0)
        b_start = float(b.get("sourceStart") or 0)
        if a_end > b_start + 0.001:
            old_end = a_end
            a["sourceEnd"] = round(b_start, 3)
            repairs.append({
                "action": "trim_source_overlap",
                "segment": a.get("segmentId"),
                "oldEnd": old_end,
                "newEnd": a["sourceEnd"],
                "nextStart": b_start,
                "removedSeconds": round(old_end - b_start, 3),
            })

    # 3) renumber and rebuild a continuous timeline
    t = 0.0
    for i, s in enumerate(segs, 1):
        dur = round(float(s.get("sourceEnd") or 0)
                    - float(s.get("sourceStart") or 0), 3)
        s["segmentId"] = "s%d" % i
        s["timelineStart"] = round(t, 3)
        s["timelineEnd"] = round(t + dur, 3)
        t = round(t + dur, 3)

    plan["segments"] = segs
    summary = plan.setdefault("summary", {})
    summary["segments"] = len(segs)
    summary["duration"] = round(t, 3)
    summary["avgSegmentSeconds"] = round(t / len(segs), 3) if segs else 0.0
    plan.setdefault("repair", {})["sourceOverlap"] = repairs
    Path(args.out).write_text(json.dumps(plan, ensure_ascii=False, indent=1),
                              encoding="utf-8")
    Path(args.report).write_text(json.dumps({
        "input": args.plan,
        "output": args.out,
        "repairs": repairs,
        "segments": len(segs),
        "duration": round(t, 3),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"segments": len(segs), "duration": round(t, 3),
                      "repairs": repairs}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
