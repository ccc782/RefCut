# -*- coding: utf-8 -*-
"""Score saved ASR runs against the dataset segment annotations."""
import json
import re
from pathlib import Path

from zhconv import convert

BASE = Path(__file__).resolve().parent.parent
WIN = 452.5
TXT = re.compile(r"^\[([\d.]+),([\d.]+)\]\s+(\S+)\s+(\S+)\s+(.*)$")
TAG = re.compile(r"\[[^\]]*\]")
KEEP = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")


def norm(text):
    text = convert(TAG.sub("", text), "zh-cn")
    return KEEP.sub("", text)


def cer(ref, hyp):
    n, m = len(ref), len(hyp)
    prev = list(range(m + 1))
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        for j in range(1, m + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ref[i - 1] != hyp[j - 1]))
        prev = cur
    return prev[m] / max(1, n), prev[m]


def load_gt(ch):
    spk = "G0019" if ch == "L" else "G0020"
    rows = []
    path = BASE / "source" / ("A1012_S0007_0_%s.txt" % spk)
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = TXT.match(line.strip())
        if not m:
            continue
        s, e = float(m.group(1)) - WIN, float(m.group(2)) - WIN
        if s < 0 or e > 298:
            continue
        text = TAG.sub("", m.group(5)).strip()
        if not text:
            continue
        rows.append({"start": s, "end": e, "text": text, "norm": norm(text)})
    return rows


def overlap(a1, a2, b1, b2):
    return max(0.0, min(a2, b2) - max(a1, b1))


def boundaries(gt, segs):
    used = set()
    ds, de, matched, missed = [], [], 0, 0
    detail = []
    for g in gt:
        gd = g["end"] - g["start"]
        hit = [i for i, s in enumerate(segs)
               if overlap(g["start"], g["end"], s["start"], s["end"]) > 0]
        cov = sum(overlap(g["start"], g["end"], segs[i]["start"], segs[i]["end"]) for i in hit)
        if not hit or cov < 0.5 * gd:
            missed += 1
            detail.append({"gt": [round(g["start"], 2), round(g["end"], 2)], "hit": False})
            continue
        matched += 1
        used.update(hit)
        s0 = min(segs[i]["start"] for i in hit)
        e0 = max(segs[i]["end"] for i in hit)
        ds.append(s0 - g["start"])
        de.append(e0 - g["end"])
        detail.append({"gt": [round(g["start"], 2), round(g["end"], 2)],
                       "asr": [round(s0, 2), round(e0, 2)],
                       "d_start": round(s0 - g["start"], 2),
                       "d_end": round(e0 - g["end"], 2)})
    spur = 0
    for i, s in enumerate(segs):
        if i in used:
            continue
        cov = sum(overlap(s["start"], s["end"], g["start"], g["end"]) for g in gt)
        if cov < 0.1 * (s["end"] - s["start"]):
            spur += 1

    def stats(v):
        if not v:
            return {"n": 0}
        v2 = sorted(abs(x) for x in v)
        return {
            "n": len(v),
            "mean_signed": round(sum(v) / len(v), 3),
            "mae": round(sum(v2) / len(v2), 3),
            "p50": round(v2[len(v2) // 2], 3),
            "p90": round(v2[min(len(v2) - 1, int(len(v2) * 0.9))], 3),
            "max": round(v2[-1], 3),
            "within_0.3s": round(sum(x <= 0.3 for x in v2) / len(v2), 3),
            "within_0.5s": round(sum(x <= 0.5 for x in v2) / len(v2), 3),
            "within_1.0s": round(sum(x <= 1.0 for x in v2) / len(v2), 3),
        }
    return {"matched": matched, "missed": missed, "spurious_segments": spur,
            "start": stats(ds), "end": stats(de), "detail": detail}


def chars(segs):
    out = {"total": 0, "real_ctc": 0, "pseudo": 0, "punctuation": 0, "other": 0, "estimated_time": 0}
    for s in segs:
        for w in s.get("words") or []:
            out["total"] += 1
            method = w.get("alignmentMethod")
            status = w.get("alignmentStatus")
            if method == "ctc" and status == "aligned":
                out["real_ctc"] += 1
            elif method in (None, "pseudo"):
                out["pseudo"] += 1
            elif method == "punctuation":
                out["punctuation"] += 1
            else:
                out["other"] += 1
            if w.get("estimatedTime"):
                out["estimated_time"] += 1
    if out["total"]:
        out["real_ctc_ratio"] = round(out["real_ctc"] / out["total"], 3)
    return out


def char_quality(segs, gt):
    """Coarse sanity check: do aligned character times sit inside a GT utterance?"""
    inside = outside = 0
    bad_order = zero_len = 0
    for s in segs:
        prev_end = None
        for w in s.get("words") or []:
            if w.get("alignmentMethod") != "ctc" or w.get("alignmentStatus") != "aligned":
                continue
            st, en = w.get("start"), w.get("end")
            if st is None or en is None:
                continue
            if en - st <= 0:
                zero_len += 1
            if prev_end is not None and st < prev_end - 1e-6:
                bad_order += 1
            prev_end = en
            mid = (st + en) / 2
            host = [g for g in gt if g["start"] - 0.3 <= mid <= g["end"] + 0.3]
            if host:
                if all(st >= g["start"] - 0.3 and en <= g["end"] + 0.3 for g in host):
                    inside += 1
                else:
                    outside += 1
            else:
                outside += 1
    total = inside + outside
    return {"ctc_chars": total,
            "inside_gt_utterance": inside,
            "outside_gt_utterance": outside,
            "inside_ratio": round(inside / total, 3) if total else None,
            "non_monotonic": bad_order,
            "zero_length": zero_len}


def main():
    report = {"window_s": [0.0, 298.0], "channels": {}}
    for ch in ("L", "R"):
        gt = load_gt(ch)
        gt_text = "".join(g["norm"] for g in gt)
        entry = {"speaker": "G0019" if ch == "L" else "G0020",
                 "gt": {"segments": len(gt), "chars": len(gt_text),
                        "speech_seconds": round(sum(g["end"] - g["start"] for g in gt), 2)},
                 "engines": {}}
        for name, fname in (("whisper_raw", "whisper-gpu_%s.json" % ch),
                            ("whisper_t2s", "whisper-gpu_%s_t2s.json" % ch),
                            ("sensevoice", "sensevoice_%s.json" % ch),
                            ("sensevoice_aligned", "sensevoice_%s_aligned.json" % ch)):
            data = json.loads((BASE / "asr_run" / "results" / fname).read_text(encoding="utf-8"))
            segs = data["result"]["segments"]
            hyp = norm("".join(s.get("text", "") for s in segs))
            rate, dist = cer(gt_text, hyp)
            entry["engines"][name] = {
                "segments": len(segs),
                "chars": len(hyp),
                "cer": round(rate, 4),
                "edit_distance": dist,
                "wall_seconds": data.get("wall_seconds"),
                "bounds": boundaries(gt, segs),
                "char_status": chars(segs),
                "char_quality": char_quality(segs, gt),
            }
        report["channels"][ch] = entry
    (BASE / "asr_run" / "score_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    for ch, entry in report["channels"].items():
        print("==", ch, entry["speaker"], "gt_seg", entry["gt"]["segments"],
              "gt_chars", entry["gt"]["chars"])
        for name, e in entry["engines"].items():
            b = e["bounds"]
            print("  %-11s seg=%3d cer=%.3f start_mae=%.2f end_mae=%.2f p90=(%.2f,%.2f) hit0.5=(%.2f,%.2f) ctc=%s" % (
                name, e["segments"], e["cer"], b["start"].get("mae", -1), b["end"].get("mae", -1),
                b["start"].get("p90", -1), b["end"].get("p90", -1),
                b["start"].get("within_0.5s", -1), b["end"].get("within_0.5s", -1),
                e["char_status"].get("real_ctc_ratio")))


if __name__ == "__main__":
    main()
