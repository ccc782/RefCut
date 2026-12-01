#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 95 轮：人工逐字真值集的模板生成与评分。

真值必须由人听音频填 human_start / human_end。模板里
model_start / model_end 只是参考列，**不能当人工真值**。

用法：
    python scripts/round95/ground_truth.py make-template
    python scripts/round95/ground_truth.py score <filled.csv>
"""

from __future__ import annotations

import csv
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round95/ground_truth"
SEGS = ROOT / "docs/verification/round94/align_4min_segments.json"
MATERIAL = "clip_talk_4min.mp4"

COLUMNS = ["clip_id", "group", "audio_start", "audio_end", "char_index",
           "text", "model_start", "model_end", "model_status",
           "human_start", "human_end", "annotator", "note"]


def pick(segs):
    """挑 5 类片段，每类最多 20 字，够人工标注又不至于做不完。"""
    def rate(s):
        n = len("".join((s.get("text") or "").split()))
        return n / max(0.1, s["end"] - s["start"])

    speech = [s for s in segs
              if s.get("words") and s.get("alignmentStatus") in ("aligned", "partial")]
    normal = next((s for s in speech if 3.0 <= rate(s) <= 6.0), speech[0])
    fast = max(speech, key=rate)
    pausy = max(speech, key=lambda s: max(
        [0.0] + [s["words"][i]["start"] - s["words"][i - 1]["end"]
                 for i in range(1, len(s["words"]))]))
    digit = next((s for s in speech if any(ch.isdigit() or ch.isascii()
                                           and ch.isalpha()
                                           for ch in (s.get("text") or ""))),
                 normal)
    low = next((s for s in segs if s.get("alignmentStatus") in ("failed", "partial")),
               pausy)
    return [("正常语速", normal), ("快速语速", fast), ("段内长停顿", pausy),
            ("数字英文", digit), ("低置信/失败", low)]


def make_template():
    data = json.loads(SEGS.read_text(encoding="utf-8"))
    rows = []
    for gi, (group, s) in enumerate(pick(data["segments"])):
        chars = [w for w in (s.get("words") or [])
                 if w.get("alignmentMethod") not in ("punctuation", "whitespace")]
        for ci, w in enumerate(chars[:20]):
            rows.append({
                "clip_id": f"g{gi + 1}", "group": group,
                "audio_start": round(float(s["start"]), 3),
                "audio_end": round(float(s["end"]), 3),
                "char_index": ci, "text": w.get("text") or "",
                "model_start": w.get("start"), "model_end": w.get("end"),
                "model_status": s.get("alignmentStatus"),
                "human_start": "", "human_end": "",
                "annotator": "", "note": "",
            })
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / "template_4min.csv"
    with dest.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=COLUMNS)
        wr.writeheader()
        wr.writerows(rows)
    print(f"rows={len(rows)} -> {dest}")
    return 0


def _f(x):
    try:
        v = float(x)
        return v
    except (TypeError, ValueError):
        return None


def score(path):
    rows = list(csv.DictReader(Path(path).open(encoding="utf-8-sig")))
    filled = [r for r in rows if _f(r.get("human_start")) is not None
              and _f(r.get("human_end")) is not None]
    if not filled:
        print("no annotations: human_start/human_end 全是空的，无法计算真实误差")
        return 2
    out = []
    for r in filled:
        hs, he = _f(r["human_start"]), _f(r["human_end"])
        ms, me = _f(r.get("model_start")), _f(r.get("model_end"))
        if ms is None or me is None:
            continue
        out.append({
            "group": r["group"], "status": r["model_status"],
            "d_start": abs(ms - hs), "d_end": abs(me - he),
            "d_center": abs((ms + me) / 2 - (hs + he) / 2),
        })

    def stats(vals):
        vals = sorted(vals)
        if not vals:
            return {}
        def pct(p):
            k = min(len(vals) - 1, max(0, int(round(p / 100 * (len(vals) - 1)))))
            return round(vals[k], 4)
        return {"n": len(vals), "mean": round(statistics.mean(vals), 4),
                "median": round(statistics.median(vals), 4),
                "p90": pct(90), "p95": pct(95),
                "le100": round(sum(1 for v in vals if v <= 0.1) / len(vals), 3),
                "le200": round(sum(1 for v in vals if v <= 0.2) / len(vals), 3),
                "le300": round(sum(1 for v in vals if v <= 0.3) / len(vals), 3)}

    result = {"source": str(path), "annotated": len(out)}
    for key in ("d_start", "d_end", "d_center"):
        result[key] = stats([x[key] for x in out])
    for group in sorted({x["group"] for x in out}):
        result["group:" + group] = {
            "n": len([x for x in out if x["group"] == group]),
            "start": stats([x["d_start"] for x in out if x["group"] == group]),
            "end": stats([x["d_end"] for x in out if x["group"] == group]),
        }
    for status in sorted({x["status"] for x in out}):
        result["status:" + status] = {
            "n": len([x for x in out if x["status"] == status]),
            "start": stats([x["d_start"] for x in out if x["status"] == status]),
        }
    dest = OUT / "score.json"
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items()
                      if k in ("annotated", "d_start", "d_end", "d_center")},
                     ensure_ascii=False, indent=1))
    return 0


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    if argv[1] == "make-template":
        return make_template()
    if argv[1] == "score" and len(argv) > 2:
        return score(argv[2])
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
