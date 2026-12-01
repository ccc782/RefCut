#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 98 轮：人工逐字真值工具（盲标包 / 一致性 / 裁决 / 评分）。

与第 95 轮工具的差别：
    - 标注包不含 model_* 列，两名标注人看到的文件完全一致（盲标）。
    - 支持 undetermined 标记，不再用空值同时表示"没标"和"听不清"。
    - 双人一致性输出 mean / P50 / P90 / max / >80ms 清单。
    - 裁决只把双人 <=80ms 的共同标注记为 consensus；超阈值进复核队列。
    - 评分按场景与 CTC 状态分组，分开统计样本量 / 有效量 / 排除原因。
    - 起点/终点分别输出 MAE / P50 / P90 / max 与 ±50/100/150/200ms 命中率。

本工具不生成任何时间戳，只读取人工文件和模型预测文件。

用法：
    python scripts/round98/truth.py packets --out docs/verification/round98
    python scripts/round98/truth.py validate <csv> [--audio-duration SEC] [--out F]
    python scripts/round98/truth.py compare  <a.csv> <b.csv> [--out F]
    python scripts/round98/truth.py adjudicate <a.csv> <b.csv> --out DIR
    python scripts/round98/truth.py score --truth T.csv --model M.csv [--out F]
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import statistics
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core.alignmeta import norm_words  # noqa: E402

DISAGREE = 0.080
LIMIT = 20
SEGS = ROOT / "docs/verification/round94/align_4min_segments.json"
WAV = Path(__import__("os").environ.get("TEMP", ".")) / "refcut94-4min.wav"
VIDEO = "clip_talk_4min.mp4"

PKT_COLUMNS = ["clip_id", "group", "audio_start", "audio_end", "char_index",
               "text", "human_start", "human_end", "undetermined",
               "annotator", "note"]
MODEL_COLUMNS = ["clip_id", "group", "audio_start", "audio_end", "char_index",
                 "text", "model_start", "model_end", "method", "char_status",
                 "segment_status", "confidence", "estimated_time", "reason"]
TRUTH_COLUMNS = ["clip_id", "group", "audio_start", "audio_end", "char_index",
                 "text", "human_start", "human_end", "truth_status", "note"]
REVIEW_COLUMNS = ["clip_id", "group", "audio_start", "audio_end", "char_index",
                  "text", "a_start", "a_end", "b_start", "b_end",
                  "start_diff", "end_diff", "max_diff", "issue",
                  "reviewed", "human_start", "human_end", "review_note"]


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _truthy(x) -> bool:
    return str(x or "").strip().lower() in ("1", "true", "yes", "y", "是", "无法判定")


def _key(r):
    try:
        return (str(r.get("clip_id") or ""), int(r.get("char_index")))
    except (TypeError, ValueError):
        return (str(r.get("clip_id") or ""), -1)


def load_rows(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, columns, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=columns)
        wr.writeheader()
        wr.writerows({k: r.get(k, "") for k in columns} for r in rows)
    return path


def sha256(path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def _percentile(vals, p):
    vals = sorted(vals)
    if not vals:
        return None
    k = max(0, min(len(vals) - 1, int(math.ceil(p / 100 * len(vals))) - 1))
    return round(vals[k], 4)


def _stats(vals, thresholds=(0.05, 0.10, 0.15, 0.20)):
    vals = [float(v) for v in vals if v is not None]
    if not vals:
        return {"n": 0}
    out = {
        "n": len(vals),
        "mae": round(statistics.fmean(vals), 4),
        "p50": round(statistics.median(vals), 4),
        "p90": _percentile(vals, 90),
        "max": round(max(vals), 4),
    }
    for t in thresholds:
        out[f"le{int(t * 1000)}"] = round(
            sum(1 for v in vals if v <= t) / len(vals), 4)
    return out


def _rate(seg):
    text = "".join((seg.get("text") or "").split())
    return len(text) / max(0.1, float(seg["end"]) - float(seg["start"]))


def _chars(seg):
    ws = norm_words(seg.get("words") or [])
    return [w for w in ws
            if w["alignmentMethod"] not in ("punctuation", "whitespace")]


def select_groups(segs):
    """按可复现规则挑 6 个片段：5 类场景 + partial/failed 各一条。"""
    cand = []
    for i, s in enumerate(segs):
        chars = _chars(s)
        if len(chars) < 3:
            continue
        cand.append((i, s, chars))
    chosen = []

    def add(kind, pool, score):
        pool = [x for x in pool if x[0] not in {c[0] for c in chosen}]
        if not pool:
            return None
        best = max(pool, key=score)
        chosen.append((best[0], kind, best[1], best[2]))
        return best

    normal_pool = [x for x in cand if 3.0 <= _rate(x[1]) <= 6.0
                   and len(x[2]) >= 12
                   and x[1].get("alignmentStatus") == "aligned"]
    add("正常语速", normal_pool, lambda x: -x[0])

    fast_pool = [x for x in cand if len(x[2]) >= 10
                 and x[1].get("alignmentStatus") == "aligned"]
    add("快速语速", fast_pool, lambda x: _rate(x[1]))

    def gap(x):
        ws = x[2]
        return max([0.0] + [ws[i]["start"] - ws[i - 1]["end"]
                            for i in range(1, len(ws))])

    pause_pool = [x for x in cand if len(x[2]) >= 10
                  and x[1].get("alignmentStatus") == "aligned"]
    add("段内长停顿", pause_pool, gap)

    def digit_score(x):
        return sum(1 for ch in (x[1].get("text") or "")
                   if ch.isdigit() or (ch.isascii() and ch.isalpha()))

    digit_pool = [x for x in cand if len(x[2]) >= 8 and digit_score(x) > 0]
    add("数字英文", digit_pool, lambda x: (digit_score(x), len(x[2]), -x[0]))

    partial_pool = [x for x in cand if len(x[2]) >= 8
                    and x[1].get("alignmentStatus") == "partial"]
    add("CTC partial", partial_pool, lambda x: len(x[2]))

    failed_pool = [x for x in cand if len(x[2]) >= 1
                   and x[1].get("alignmentStatus") == "failed"]
    add("CTC failed", failed_pool, lambda x: (len(x[2]), -x[0]))

    out = []
    for n, (idx, kind, seg, chars) in enumerate(chosen, 1):
        out.append({"clip_id": f"g{n}", "group": kind, "segment_index": idx,
                    "start": round(float(seg["start"]), 3),
                    "end": round(float(seg["end"]), 3),
                    "segment_status": seg.get("alignmentStatus"),
                    "segment_method": seg.get("alignmentMethod"),
                    "chars": chars[:LIMIT]})
    return out


def cmd_packets(out_dir, force=False):
    out = Path(out_dir)
    a_path = out / "packets/annotator_A.csv"
    b_path = out / "packets/annotator_B.csv"
    if (a_path.exists() or b_path.exists()) and not force:
        print(f"refuse: {a_path} 或 {b_path} 已存在；人工数据不许覆盖（用 --force 明确重建空包）")
        return 3
    data = json.loads(SEGS.read_text(encoding="utf-8"))
    groups = select_groups(data["segments"])
    rows = []
    model_rows = []
    for g in groups:
        seg = data["segments"][g["segment_index"]]
        for ci, w in enumerate(g["chars"]):
            base = {"clip_id": g["clip_id"], "group": g["group"],
                    "audio_start": g["start"], "audio_end": g["end"],
                    "char_index": ci, "text": w["text"]}
            rows.append({**base, "human_start": "", "human_end": "",
                         "undetermined": "", "annotator": "", "note": ""})
            model_rows.append({
                **base,
                "model_start": w["start"], "model_end": w["end"],
                "method": w["alignmentMethod"],
                "char_status": w["alignmentStatus"],
                "segment_status": g["segment_status"],
                "confidence": "" if w["confidence"] is None else w["confidence"],
                "estimated_time": int(bool(w["estimatedTime"])),
                "reason": w["reason"] or "",
            })
    a_rows = [dict(r, annotator="A") for r in rows]
    b_rows = [dict(r, annotator="B") for r in rows]
    write_csv(a_path, PKT_COLUMNS, a_rows)
    write_csv(b_path, PKT_COLUMNS, b_rows)
    write_csv(out / "model_predictions_4min.csv", MODEL_COLUMNS, model_rows)

    ffmpeg = ROOT / "app/bin/ffmpeg.exe"
    slices = out / "slices"
    slices.mkdir(parents=True, exist_ok=True)
    sheet = ["# 第 98 轮标注切片", "",
             "盲标：annotator_A.csv / annotator_B.csv 不含任何模型时间列。",
             "只按听到的起止填写 human_start / human_end；听不清填 undetermined=1。", "",
             "| 组 | 类型 | 起 | 止 | 字数 | 文件 |", "|---|---|---|---|---|---|"]
    slice_info = []
    for g in groups:
        safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", g["group"]).strip("_")
        dest = slices / f"{g['clip_id']}_{safe}.wav"
        if ffmpeg.exists() and WAV.exists():
            subprocess.run([str(ffmpeg), "-y", "-v", "error",
                            "-ss", f"{g['start']:.3f}",
                            "-t", f"{max(0.2, g['end'] - g['start']):.3f}",
                            "-i", str(WAV), "-ac", "1", "-ar", "16000",
                            str(dest)], check=True, timeout=300)
            ok = dest.exists()
        else:
            ok = False
        sheet.append(f"| {g['clip_id']} | {g['group']} | {g['start']:.3f} | "
                     f"{g['end']:.3f} | {len(g['chars'])} | {dest.name} |")
        slice_info.append({"clip_id": g["clip_id"], "group": g["group"],
                           "file": str(dest), "generated": ok,
                           "start": g["start"], "end": g["end"],
                           "chars": len(g["chars"])})
    (slices / "listening_sheet.md").write_text("\n".join(sheet) + "\n",
                                               encoding="utf-8")
    manifest = {
        "sourceVideo": VIDEO, "sourceAudio": str(WAV),
        "segmentsJson": str(SEGS), "limitPerGroup": LIMIT,
        "groups": [{k: g[k] for k in ("clip_id", "group", "segment_index",
                                      "start", "end", "segment_status")}
                   for g in groups],
        "slices": slice_info,
        "files": {
            "annotator_A": {"path": str(a_path), "sha256": sha256(a_path),
                            "rows": len(a_rows)},
            "annotator_B": {"path": str(b_path), "sha256": sha256(b_path),
                            "rows": len(b_rows)},
            "model": {"path": str(out / "model_predictions_4min.csv"),
                      "sha256": sha256(out / "model_predictions_4min.csv"),
                      "rows": len(model_rows)},
        },
        "blind": {"modelColumnsInPackets": [],
                  "verifiedNoModelColumns": not any(
                      k.startswith("model_") for k in PKT_COLUMNS)},
        "generatedAt": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
    }
    (out / "packet_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"groups": len(groups), "rows": len(rows),
                      "a": str(a_path), "b": str(b_path),
                      "model": str(out / "model_predictions_4min.csv")},
                     ensure_ascii=False))
    return 0


# ------------------------------------------------------------------ validate

def cmd_validate(path, audio_duration=None, out=None):
    rows = load_rows(path)
    issues = []
    seen = {}
    per_clip = {}

    def add(i, r, level, reason, **kw):
        issues.append({"row": i + 2, "clip_id": r.get("clip_id"),
                       "char_index": r.get("char_index"),
                       "text": r.get("text"), "level": level,
                       "reason": reason, **kw})

    judged = undetermined = 0
    for i, r in enumerate(rows):
        k = _key(r)
        if k in seen:
            add(i, r, "invalid", "duplicate_row", first_row=seen[k])
        else:
            seen[k] = i + 2
        if not str(r.get("text") or ""):
            add(i, r, "invalid", "empty_text")
        undet = _truthy(r.get("undetermined"))
        raw_s = str(r.get("human_start") or "").strip()
        raw_e = str(r.get("human_end") or "").strip()
        hs, he = _f(raw_s), _f(raw_e)
        if undet:
            undetermined += 1
            if raw_s or raw_e:
                add(i, r, "warning", "undetermined_with_time",
                    human_start=raw_s, human_end=raw_e)
            continue
        if not raw_s and not raw_e:
            add(i, r, "unfilled", "human_empty")
            continue
        if not raw_s or not raw_e:
            add(i, r, "invalid", "human_half_filled",
                human_start=raw_s, human_end=raw_e)
            continue
        if hs is None or he is None:
            add(i, r, "invalid", "human_not_number",
                human_start=raw_s, human_end=raw_e)
            continue
        judged += 1
        if he <= hs:
            add(i, r, "invalid", "human_end_le_start", start=hs, end=he)
        if hs < -0.05:
            add(i, r, "invalid", "human_negative", start=hs)
        if audio_duration is not None and he > float(audio_duration) + 0.05:
            add(i, r, "invalid", "human_out_of_audio",
                end=he, audio=round(float(audio_duration), 3))
        a0, a1 = _f(r.get("audio_start")), _f(r.get("audio_end"))
        if a0 is not None and a1 is not None and a1 > a0:
            if hs < a0 - 0.30 or he > a1 + 0.30:
                add(i, r, "warning", "human_outside_clip",
                    clip=[round(a0, 3), round(a1, 3)],
                    human=[round(hs, 3), round(he, 3)])
        per_clip.setdefault(k[0], []).append((int(r.get("char_index") or -1), hs))
        ms, me = _f(r.get("model_start")), _f(r.get("model_end"))
        if ms is not None and me is not None and me <= ms:
            add(i, r, "invalid", "model_end_le_start", start=ms, end=me)

    for clip, seq in per_clip.items():
        idx = [c for c, _ in seq]
        if idx != sorted(idx):
            issues.append({"row": None, "clip_id": clip, "level": "invalid",
                           "reason": "char_index_out_of_order", "order": idx})

    levels = Counter(x["level"] for x in issues)
    result = {"source": str(path), "rows": len(rows), "judged": judged,
              "undetermined": undetermined, "levels": dict(levels),
              "issues": issues}
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=1),
                             encoding="utf-8")
    print(json.dumps({k: result[k] for k in
                      ("rows", "judged", "undetermined", "levels")},
                     ensure_ascii=False))
    return 0 if not (levels.get("invalid") or levels.get("unfilled")) else 3


# ------------------------------------------------------------------ compare

def cmd_compare(a_path, b_path, out=None):
    a = {_key(r): r for r in load_rows(a_path)}
    b = {_key(r): r for r in load_rows(b_path)}
    keys = set(a) | set(b)
    paired, over, missing, text_mismatch = [], [], [], []
    und_a = und_b = und_both = 0
    for k in keys:
        ra, rb = a.get(k), b.get(k)
        if not ra or not rb:
            missing.append({"clip_id": k[0], "char_index": k[1],
                            "missing": "b" if ra else "a"})
            continue
        ua, ub = _truthy(ra.get("undetermined")), _truthy(rb.get("undetermined"))
        und_a += int(ua)
        und_b += int(ub)
        if ua and ub:
            und_both += 1
        if str(ra.get("text") or "") != str(rb.get("text") or ""):
            text_mismatch.append({"clip_id": k[0], "char_index": k[1],
                                  "text_a": ra.get("text"),
                                  "text_b": rb.get("text")})
        sa, ea = _f(ra.get("human_start")), _f(ra.get("human_end"))
        sb, eb = _f(rb.get("human_start")), _f(rb.get("human_end"))
        if ua or ub or None in (sa, ea, sb, eb):
            continue
        ds, de = round(abs(sa - sb), 6), round(abs(ea - eb), 6)
        rec = {"clip_id": k[0], "group": ra.get("group") or rb.get("group"),
               "char_index": k[1], "text": ra.get("text"),
               "audio_start": ra.get("audio_start"),
               "audio_end": ra.get("audio_end"),
               "a_start": round(sa, 3), "a_end": round(ea, 3),
               "b_start": round(sb, 3), "b_end": round(eb, 3),
               "start_diff": round(ds, 4), "end_diff": round(de, 4),
               "center_diff": round(abs((sa + ea) / 2 - (sb + eb) / 2), 4),
               "note": ra.get("note") or rb.get("note") or ""}
        paired.append(rec)
        if max(ds, de) > DISAGREE + 1e-9:
            over.append(rec)
    result = {
        "a": str(a_path), "b": str(b_path), "thresholdSeconds": DISAGREE,
        "coverage": {"union": len(keys), "paired": len(paired),
                     "undetermined_a": und_a, "undetermined_b": und_b,
                     "both_undetermined": und_both,
                     "missing": len(missing),
                     "rate": round(len(paired) / max(1, len(keys)), 4)},
        "start": _stats([x["start_diff"] for x in paired]),
        "end": _stats([x["end_diff"] for x in paired]),
        "center": _stats([x["center_diff"] for x in paired]),
        "disagree_over_80ms": len(over),
        "disagreements": sorted(over, key=lambda x: -max(x["start_diff"],
                                                        x["end_diff"]))[:500],
        "unmatched": missing,
        "text_mismatch": text_mismatch,
    }
    if not paired:
        result["status"] = "no_paired_annotations"
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(result, ensure_ascii=False, indent=1),
                             encoding="utf-8")
    print(json.dumps({k: result[k] for k in
                      ("coverage", "start", "end", "disagree_over_80ms")},
                     ensure_ascii=False, indent=1))
    if not paired:
        return 2
    return 0 if not (missing or text_mismatch or over) else 3


# ------------------------------------------------------------------ adjudicate

def cmd_adjudicate(a_path, b_path, out_dir, force=False):
    a = {_key(r): r for r in load_rows(a_path)}
    b = {_key(r): r for r in load_rows(b_path)}
    out = Path(out_dir)
    old_review = out / "review_queue.csv"
    if old_review.exists() and not force:
        try:
            filled = sum(1 for r in load_rows(old_review)
                         if str(r.get("reviewed") or "").strip())
        except OSError:
            filled = 0
        if filled:
            print(f"refuse: {old_review} 已有 {filled} 条复核记录；"
                  f"人工数据不许覆盖（用 --force 明确重建）")
            return 3
    truth, review = [], []
    counts = Counter()
    for k in sorted(set(a) | set(b), key=lambda x: (x[0], x[1])):
        ra, rb = a.get(k), b.get(k)
        base = ra or rb
        row = {"clip_id": k[0], "group": base.get("group"),
               "audio_start": base.get("audio_start"),
               "audio_end": base.get("audio_end"), "char_index": k[1],
               "text": base.get("text"), "human_start": "",
               "human_end": "", "truth_status": "", "note": ""}
        ua = _truthy(ra.get("undetermined")) if ra else False
        ub = _truthy(rb.get("undetermined")) if rb else False
        sa = _f(ra.get("human_start")) if ra and not ua else None
        ea = _f(ra.get("human_end")) if ra and not ua else None
        sb = _f(rb.get("human_start")) if rb and not ub else None
        eb = _f(rb.get("human_end")) if rb and not ub else None
        ja = sa is not None and ea is not None
        jb = sb is not None and eb is not None
        if ua and ub:
            row["truth_status"] = "undetermined"
        elif ja and jb:
            if str(ra.get("text") or "") != str(rb.get("text") or ""):
                row["truth_status"] = "needs_review"
                review.append({**row, "a_start": round(sa, 3),
                               "a_end": round(ea, 3), "b_start": round(sb, 3),
                               "b_end": round(eb, 3), "issue": "text_mismatch"})
            else:
                ds, de = round(abs(sa - sb), 6), round(abs(ea - eb), 6)
                if max(ds, de) <= DISAGREE + 1e-9:
                    row.update({"human_start": round((sa + sb) / 2, 3),
                                "human_end": round((ea + eb) / 2, 3),
                                "truth_status": "consensus"})
                else:
                    row["truth_status"] = "needs_review"
                    review.append({**row, "a_start": round(sa, 3),
                                   "a_end": round(ea, 3),
                                   "b_start": round(sb, 3),
                                   "b_end": round(eb, 3),
                                   "start_diff": round(ds, 4),
                                   "end_diff": round(de, 4),
                                   "max_diff": round(max(ds, de), 4),
                                   "issue": "over_80ms"})
        elif ja or jb:
            row["truth_status"] = "single"
            row.update({"human_start": round(sa if ja else sb, 3),
                        "human_end": round(ea if ja else eb, 3)})
        else:
            row["truth_status"] = "undetermined" if (ua or ub) else "unfilled"
        counts[row["truth_status"]] += 1
        truth.append(row)
    summary = {"a": str(a_path), "b": str(b_path),
               "thresholdSeconds": DISAGREE,
               "rows": len(truth), "counts": dict(counts),
               "consensus": counts.get("consensus", 0),
               "needsReview": counts.get("needs_review", 0)}
    write_csv(out / "truth_consensus.csv", TRUTH_COLUMNS, truth)
    write_csv(out / "review_queue.csv", REVIEW_COLUMNS, review)
    (out / "adjudication.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["consensus"] > 0 else 2


# ------------------------------------------------------------------ score

def _ranks(vals):
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = r
        i = j + 1
    return ranks


def _pearson(x, y):
    n = len(x)
    mx, my = statistics.fmean(x), statistics.fmean(y)
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = math.sqrt(sum((a - mx) ** 2 for a in x))
    dy = math.sqrt(sum((b - my) ** 2 for b in y))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def _spearman(x, y):
    if len(x) < 3:
        return None
    return _pearson(_ranks(x), _ranks(y))


def cmd_score(truth_path, model_path, out=None, include_reviewed=False):
    truth = load_rows(truth_path)
    model = {_key(r): r for r in load_rows(model_path)}
    allowed = {"consensus"}
    if include_reviewed:
        allowed.add("consensus_reviewed")

    overall = Counter()
    buckets = {"scenario": {}, "segmentStatus": {}, "charStatus": {}}
    scored = []

    def bucket(kind, key):
        return buckets[kind].setdefault(str(key or "?"), Counter())

    for r in truth:
        st = str(r.get("truth_status") or "")
        group = str(r.get("group") or "?")
        seg = ""
        m = model.get(_key(r))
        if m:
            seg = str(m.get("segment_status") or "")
        char_st = str(m.get("char_status") or "") if m else ""
        b = [bucket("scenario", group), bucket("segmentStatus", seg),
             bucket("charStatus", char_st)]
        overall["truthRows"] += 1
        for x in b:
            x["total"] += 1
        reason = ""
        if st not in allowed:
            reason = f"truth_{st or 'unknown'}"
        elif not m:
            reason = "missing_model"
        else:
            ms, me = _f(m.get("model_start")), _f(m.get("model_end"))
            hs, he = _f(r.get("human_start")), _f(r.get("human_end"))
            if ms is None or me is None or me <= ms:
                reason = "bad_model_time"
            elif hs is None or he is None or he <= hs:
                reason = "bad_truth_time"
        if reason:
            overall["excluded:" + reason] += 1
            for x in b:
                x["excluded:" + reason] += 1
            continue
        ds, de = abs(ms - hs), abs(me - he)
        rec = {
            "clip_id": r.get("clip_id"), "char_index": r.get("char_index"),
            "group": group, "segment_status": seg, "char_status": char_st,
            "text": r.get("text"), "d_start": ds, "d_end": de,
            "signed_start": ms - hs, "signed_end": me - he,
            "confidence": _f(m.get("confidence")),
            "method": m.get("method") or "",
            "estimated": bool(int(m.get("estimated_time") or 0)),
        }
        scored.append(rec)
        overall["scored"] += 1
        for x in b:
            x["scored"] += 1

    def block(rows):
        out = {"n": len(rows),
               "start": _stats([x["d_start"] for x in rows]),
               "end": _stats([x["d_end"] for x in rows])}
        if rows:
            out["signed_start_mean"] = round(
                statistics.fmean([x["signed_start"] for x in rows]), 4)
            out["signed_start_p50"] = _percentile(
                [x["signed_start"] for x in rows], 50)
            out["signed_end_mean"] = round(
                statistics.fmean([x["signed_end"] for x in rows]), 4)
        return out

    result = {
        "truth": str(truth_path), "model": str(model_path),
        "includeReviewed": include_reviewed,
        "denominator": {
            "truthRows": overall["truthRows"],
            "scored": overall["scored"],
            "excluded": {k.split(":", 1)[1]: v for k, v in overall.items()
                         if k.startswith("excluded:")},
        },
        "overall": block(scored),
    }
    for kind, data in buckets.items():
        result[kind] = {}
        for key, c in sorted(data.items()):
            rows = [x for x in scored
                    if str(x[{"scenario": "group", "segmentStatus": "segment_status",
                              "charStatus": "char_status"}[kind]]) == key]
            entry = {"total": c["total"], "scored": c["scored"],
                     "excluded": {k.split(":", 1)[1]: v for k, v in c.items()
                                  if k.startswith("excluded:")}}
            entry.update(block(rows))
            result[kind][key] = entry

    # 置信度与误差：模型自报置信度不是准确率，只做相关性检查。
    conf_rows = [x for x in scored if x["confidence"] is not None]
    bins = [("lt050", 0.0, 0.5), ("050_070", 0.5, 0.7),
            ("070_085", 0.7, 0.85), ("ge085", 0.85, 1.0001)]
    conf = {"n": len(conf_rows),
            "note": "confidence 是模型自报分数，不是准确率；只用于相关性检查"}
    if len(conf_rows) >= 8 and len({x["confidence"] for x in conf_rows}) > 1:
        errors = [(x["d_start"] + x["d_end"]) / 2 for x in conf_rows]
        # 误差全相同（例如自测时 human=model）会让秩相关无定义，返回 None；
        # 这里如实写 None，不能拿 round(None) 把整轮评分崩掉。
        rho = _spearman([x["confidence"] for x in conf_rows], errors)
        conf["spearman_conf_vs_mean_error"] = round(rho, 4) if rho is not None else None
        conf["bins"] = {}
        for name, lo, hi in bins:
            sub = [x for x in conf_rows if lo <= x["confidence"] < hi]
            if not sub:
                continue
            conf["bins"][name] = {
                "n": len(sub),
                "mae_start": round(statistics.fmean(
                    [x["d_start"] for x in sub]), 4),
                "mae_end": round(statistics.fmean(
                    [x["d_end"] for x in sub]), 4),
                "p90_mean_error": _percentile(
                    [(x["d_start"] + x["d_end"]) / 2 for x in sub], 90),
            }
        conf["high_vs_low"] = {
            "high_ge085_mae": (
                round(statistics.fmean([(x["d_start"] + x["d_end"]) / 2
                                        for x in conf_rows
                                        if x["confidence"] >= 0.85]), 4)
                if any(x["confidence"] >= 0.85 for x in conf_rows) else None),
            "low_lt070_mae": (
                round(statistics.fmean([(x["d_start"] + x["d_end"]) / 2
                                        for x in conf_rows
                                        if x["confidence"] < 0.7]), 4)
                if any(x["confidence"] < 0.7 for x in conf_rows) else None),
        }
    else:
        conf["status"] = "insufficient_samples"
    result["confidence"] = conf

    dest = Path(out) if out else Path("docs/verification/round98/score.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print(json.dumps({"denominator": result["denominator"],
                      "overall": result["overall"],
                      "confidence": {k: conf[k] for k in conf
                                     if k in ("n", "status")}},
                     ensure_ascii=False, indent=1))
    return 0 if scored else 2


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
    if cmd == "packets":
        return cmd_packets(_arg(argv, "--out", "docs/verification/round98"),
                           "--force" in argv)
    if cmd == "validate" and len(argv) > 2:
        return cmd_validate(argv[2], _f(_arg(argv, "--audio-duration")),
                            _arg(argv, "--out"))
    if cmd == "compare" and len(argv) > 3:
        return cmd_compare(argv[2], argv[3], _arg(argv, "--out"))
    if cmd == "adjudicate" and len(argv) > 3:
        return cmd_adjudicate(argv[2], argv[3],
                              _arg(argv, "--out", "docs/verification/round98"),
                              "--force" in argv)
    if cmd == "score":
        truth = _arg(argv, "--truth")
        model = _arg(argv, "--model")
        if truth and model:
            return cmd_score(truth, model, _arg(argv, "--out"),
                             "--include-reviewed" in argv)
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
