#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工逐字真值集：模板、校验、评分、双人一致性（第 95 轮创建，第 96 轮升级）。

真值必须由人听音频填 human_start / human_end。模板里的 model_start /
model_end 只是参考列，**不能当人工真值**，也不能把模型输出抄到 human_*。

用法：
    python scripts/round95/ground_truth.py make-template [--out DIR]
    python scripts/round95/ground_truth.py validate <csv> [--audio-duration SEC] [--out FILE]
    python scripts/round95/ground_truth.py score    <csv> [--audio-duration SEC] [--out FILE]
    python scripts/round95/ground_truth.py compare  <a.csv> <b.csv> [--out FILE]

退出码：
    0 正常；2 无人工标注（score）/ 参数错；3 校验发现问题或存在超阈值分歧。
"""

from __future__ import annotations

import csv
import json
import math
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

DISAGREE = 0.080          # 双人差异超过 80 ms 需要复核


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _num_or_none(x):
    return _f(x)


# ------------------------------------------------------------------ template

def pick(segs):
    """挑 5 类片段，每类最多 20 字，够人工标注又不至于做不完。"""
    def rate(s):
        n = len("".join((s.get("text") or "").split()))
        return n / max(0.1, s["end"] - s["start"])

    speech = [s for s in segs
              if s.get("words") and s.get("alignmentStatus") in ("aligned", "partial")]
    if not speech:
        speech = [s for s in segs if s.get("words")] or segs
    normal = next((s for s in speech if 3.0 <= rate(s) <= 6.0), speech[0])
    fast = max(speech, key=rate)
    pausy = max(speech, key=lambda s: max(
        [0.0] + [s["words"][i]["start"] - s["words"][i - 1]["end"]
                 for i in range(1, len(s["words"]))]))
    digit = next((s for s in speech if any(ch.isdigit() or (ch.isascii() and ch.isalpha())
                                           for ch in (s.get("text") or ""))),
                 normal)
    low = next((s for s in segs if s.get("alignmentStatus") in ("failed", "partial")),
               pausy)
    return [("正常语速", normal), ("快速语速", fast), ("段内长停顿", pausy),
            ("数字英文", digit), ("低置信/失败", low)]


def make_template(out_dir=None):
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
    dest_dir = Path(out_dir) if out_dir else OUT
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "template_4min.csv"
    with dest.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=COLUMNS)
        wr.writeheader()
        wr.writerows(rows)
    print(f"rows={len(rows)} -> {dest}")
    return 0


# ------------------------------------------------------------------ loading

def load_rows(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _key(r):
    try:
        return (str(r.get("clip_id") or ""), int(r.get("char_index")))
    except (TypeError, ValueError):
        return (str(r.get("clip_id") or ""), -1)


def _stats(vals, thresholds=(0.05, 0.1, 0.15, 0.2)):
    vals = sorted(float(v) for v in vals if v is not None)
    if not vals:
        return {"n": 0}
    def pct(p):
        k = int(round(p / 100 * (len(vals) - 1)))
        return round(vals[max(0, min(len(vals) - 1, k))], 4)
    out = {"n": len(vals),
           "mae": round(statistics.fmean(vals), 4),
           "median": round(statistics.median(vals), 4),
           "p90": pct(90), "p95": pct(95), "max": round(vals[-1], 4)}
    for t in thresholds:
        out[f"le{int(t * 1000)}"] = round(
            sum(1 for v in vals if v <= t) / len(vals), 3)
    return out


# ------------------------------------------------------------------ validate

def validate(path, audio_duration=None, out=None):
    rows = load_rows(path)
    issues = []
    seen = {}
    per_clip = {}

    def add(i, r, level, reason, **kw):
        issues.append({"row": i + 2, "clip_id": r.get("clip_id"),
                       "char_index": r.get("char_index"),
                       "text": r.get("text"), "level": level,
                       "reason": reason, **kw})

    for i, r in enumerate(rows):
        k = _key(r)
        if k in seen:
            add(i, r, "invalid", "duplicate_row", first_row=seen[k])
        else:
            seen[k] = i + 2
        if not str(r.get("text") or ""):
            add(i, r, "invalid", "empty_text")
        hs, he = _num_or_none(r.get("human_start")), _num_or_none(r.get("human_end"))
        raw_s = str(r.get("human_start") or "").strip()
        raw_e = str(r.get("human_end") or "").strip()
        if not raw_s and not raw_e:
            add(i, r, "unfilled", "human_empty")
        elif raw_s and raw_e and (hs is None or he is None):
            add(i, r, "invalid", "human_not_number",
                human_start=raw_s, human_end=raw_e)
        elif hs is None or he is None:
            add(i, r, "invalid", "human_half_filled",
                human_start=raw_s, human_end=raw_e)
        else:
            if he <= hs:
                add(i, r, "invalid", "human_end_le_start", start=hs, end=he)
            if hs < -0.05:
                add(i, r, "invalid", "human_negative", start=hs)
            if audio_duration is not None and he > float(audio_duration) + 0.05:
                add(i, r, "invalid", "human_out_of_audio",
                    end=he, audio=round(float(audio_duration), 3))
            a0, a1 = _num_or_none(r.get("audio_start")), _num_or_none(r.get("audio_end"))
            if a0 is not None and a1 is not None and a1 > a0:
                if hs < a0 - 0.30 or he > a1 + 0.30:
                    add(i, r, "warning", "human_outside_clip",
                        clip=[round(a0, 3), round(a1, 3)],
                        human=[round(hs, 3), round(he, 3)])
            per_clip.setdefault(k[0], []).append(
                (int(r.get("char_index") or -1), hs))
        ms, me = _num_or_none(r.get("model_start")), _num_or_none(r.get("model_end"))
        if ms is None or me is None:
            add(i, r, "invalid", "model_missing",
                model_start=r.get("model_start"), model_end=r.get("model_end"))
        elif me <= ms:
            add(i, r, "invalid", "model_end_le_start", start=ms, end=me)

    for clip, seq in per_clip.items():
        idx = [c for c, _ in seq]
        if idx != sorted(idx):
            issues.append({"row": None, "clip_id": clip, "level": "invalid",
                           "reason": "char_index_out_of_order", "order": idx})

    counts = {}
    for it in issues:
        counts[it["level"]] = counts.get(it["level"], 0) + 1
    result = {"source": str(path), "rows": len(rows),
              "judged": sum(1 for r in rows
                            if _num_or_none(r.get("human_start")) is not None
                            and _num_or_none(r.get("human_end")) is not None),
              "levels": counts, "issues": issues}
    dest = Path(out) if out else None
    if dest:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print(json.dumps({"rows": result["rows"], "judged": result["judged"],
                      "levels": counts}, ensure_ascii=False))
    return 0 if not (counts.get("invalid") or counts.get("unfilled")) else 3


# ------------------------------------------------------------------ score

def score(path, audio_duration=None, out=None, quiet=False):
    rows = load_rows(path)
    judged = [r for r in rows
              if _num_or_none(r.get("human_start")) is not None
              and _num_or_none(r.get("human_end")) is not None]
    if not judged:
        print("no annotations: human_start/human_end 全是空的，无法计算真实误差")
        return 2
    scored, excluded = [], {}
    for r in judged:
        hs, he = _num_or_none(r["human_start"]), _num_or_none(r["human_end"])
        ms, me = _num_or_none(r.get("model_start")), _num_or_none(r.get("model_end"))
        if ms is None or me is None or me <= ms or he <= hs:
            reason = ("model_bad" if ms is None or me is None or me <= ms
                      else "human_bad")
            excluded[reason] = excluded.get(reason, 0) + 1
            continue
        scored.append({
            "group": r.get("group") or "?", "status": r.get("model_status") or "?",
            "d_start": abs(ms - hs), "d_end": abs(me - he),
            "d_center": abs((ms + me) / 2 - (hs + he) / 2),
            "signed_start": ms - hs,
        })
    result = {
        "source": str(path),
        "denominator": {"rows": len(rows), "judged": len(judged),
                        "scored": len(scored), "excluded": excluded},
        "start": _stats([x["d_start"] for x in scored]),
        "end": _stats([x["d_end"] for x in scored]),
        "center": _stats([x["d_center"] for x in scored]),
        "signed_start_mean": (round(statistics.fmean([x["signed_start"] for x in scored]), 4)
                              if scored else None),
    }
    for group in sorted({x["group"] for x in scored}):
        sub = [x for x in scored if x["group"] == group]
        result["group:" + group] = {
            "n": len(sub), "start": _stats([x["d_start"] for x in sub]),
            "end": _stats([x["d_end"] for x in sub])}
    for status in sorted({x["status"] for x in scored}):
        sub = [x for x in scored if x["status"] == status]
        result["status:" + status] = {
            "n": len(sub), "start": _stats([x["d_start"] for x in sub])}
    dest = Path(out) if out else OUT / "score.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    if not quiet:
        print(json.dumps({k: result[k]
                          for k in ("denominator", "start", "end", "center")},
                         ensure_ascii=False, indent=1))
    return 0


# ------------------------------------------------------------------ compare

def compare(a_path, b_path, out=None):
    a = {_key(r): r for r in load_rows(a_path)}
    b = {_key(r): r for r in load_rows(b_path)}
    keys = set(a) | set(b)
    matched, mismatch, mismatch_text = [], [], []
    for k in sorted(keys):
        ra, rb = a.get(k), b.get(k)
        if not ra or not rb:
            mismatch.append({"clip_id": k[0], "char_index": k[1],
                             "missing": "b" if ra else "a"})
            continue
        if str(ra.get("text") or "") != str(rb.get("text") or ""):
            mismatch_text.append({"clip_id": k[0], "char_index": k[1],
                                  "text_a": ra.get("text"),
                                  "text_b": rb.get("text")})
        sa, ea = _num_or_none(ra.get("human_start")), _num_or_none(ra.get("human_end"))
        sb, eb = _num_or_none(rb.get("human_start")), _num_or_none(rb.get("human_end"))
        if None in (sa, ea, sb, eb):
            continue
        matched.append({
            "clip_id": k[0], "char_index": k[1], "text": ra.get("text"),
            "start": abs(sa - sb), "end": abs(ea - eb),
            "center": abs((sa + ea) / 2 - (sb + eb) / 2),
            "note": ra.get("note") or rb.get("note") or "",
        })
    over = [m for m in matched if max(m["start"], m["end"], m["center"]) > DISAGREE]
    result = {
        "a": str(a_path), "b": str(b_path),
        "coverage": {"union": len(keys), "paired": len(matched),
                     "rate": round(len(matched) / max(1, len(keys)), 3)},
        "start": _stats([m["start"] for m in matched], thresholds=(0.02, 0.05, 0.08)),
        "end": _stats([m["end"] for m in matched], thresholds=(0.02, 0.05, 0.08)),
        "center": _stats([m["center"] for m in matched],
                         thresholds=(0.02, 0.05, 0.08)),
        "disagree_over_80ms": len(over),
        "disagreements": sorted(over, key=lambda m: -max(m["start"], m["end"]))[:200],
        "unmatched": mismatch,
        "text_mismatch": mismatch_text,
    }
    dest = Path(out) if out else OUT / "compare.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print(json.dumps({"coverage": result["coverage"],
                      "start": result["start"], "end": result["end"],
                      "center": result["center"],
                      "disagree_over_80ms": result["disagree_over_80ms"]},
                     ensure_ascii=False, indent=1))
    return 0 if not (mismatch or mismatch_text or over) else 3


def _arg(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "make-template":
        return make_template(_arg(argv, "--out"))
    if cmd == "validate" and len(argv) > 2:
        return validate(argv[2], _num_or_none(_arg(argv, "--audio-duration")),
                        _arg(argv, "--out"))
    if cmd == "score" and len(argv) > 2:
        return score(argv[2], _num_or_none(_arg(argv, "--audio-duration")),
                     _arg(argv, "--out"))
    if cmd == "compare" and len(argv) > 3:
        return compare(argv[2], argv[3], _arg(argv, "--out"))
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
