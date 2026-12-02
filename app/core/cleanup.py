# -*- coding: utf-8 -*-
"""剪口播九阶段清理管线（第105轮 · 按 SPEAKER-CUT.md 重写）。

剪映 11.8 的 speaker_cut 技能包源码没有随逆向包发布，只有
`jianying_rea2/SPEAKER-CUT.md` 记录的规则和数据结构。这里按文档重写，
不复制闭源代码，也不把规则藏在模型提示词里：

  1. 归一化    utterance / word / gap 三层，word 用 wN 短 ID 寻址
  2. 分页      token / 时长 / 单元数三维切页，每页带前后只读上下文
  3. 结构事实  gap>=300ms、NFKC 去空白逐字相等、片尾 terminal
  4. 语义单元  句界 / >=450ms 停顿切分，试说边界优先
  5. 候选召回  复用 core.filler 的高召回候选（不重复造检测器）
  6. 终审      停顿 300–2000ms 默认保留；失败重录最多 3 句；保护表演停顿
  7. 预算守卫  删除范围不跨素材、不吞末句、不超长
  8. 产出      [(start,end,reason)]，供时间线波纹删除

输出是「建议」，不直接改工程。真正落时间线仍走 webapp.cut_fillers。
"""

from __future__ import annotations

import re

from . import filler

SCHEMA = "refcut.cleanup-plan/1"

GAP_ADDRESSABLE_MS = 300
GAP_STRONG_MS = 2000
GAP_NATURAL_MS = 1000
MAX_PAGE_UNITS = 60
MAX_PAGE_SECONDS = 180.0
MAX_PAGE_CHARS = 8000
MAX_BOUNDARY_CONTEXT = 6
MAX_RETAKE_UTTERANCES = 3
MIN_DISCOURSE_CONF = 0.70


def _num(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _ms(sec):
    return int(round(max(0.0, _num(sec)) * 1000))


def _sec(msec):
    return round(max(0, int(msec)) / 1000.0, 3)


def _speaker(seg):
    return str((seg or {}).get("speaker") or "")


def _reason_code(item):
    raw = str((item or {}).get("reason") or "")
    if raw.startswith("A1"):
        return "audio_pad"
    if raw.startswith("F1"):
        return "filler"
    if raw.startswith("F2"):
        return "discourse_marker"
    if raw.startswith("D"):
        return "stutter"
    if raw.startswith("R"):
        return "retake"
    if raw.startswith("P"):
        return "pause"
    return "other"


def analysis_asset(segments, asset_id=""):
    """归一化出 utterance / word / gap 三层事实。

    word 的 startOffsetMs 相对所属 utterance，和剪映 analysis.v14 一致；
    绝对时间仍保留在 startMs / endMs，方便核对。
    """
    segs = list(segments or [])
    words = filler.build_words(segs)
    if not words:
        return {"ok": False, "error": "没有文字稿"}

    by_seg = {}
    for w in words:
        by_seg.setdefault(w["seg"], []).append(w)

    utter_rows = []
    word_rows = []
    for si, seg in enumerate(segs):
        ws = by_seg.get(si) or []
        start_ms = _ms(seg.get("start"))
        end_ms = _ms(seg.get("end"))
        if ws:
            start_ms = min(start_ms, _ms(ws[0]["s"]))
            end_ms = max(end_ms, _ms(ws[-1]["e"]))
        ids = []
        for w in ws:
            uid = "w%d" % (w["i"] + 1)
            ids.append(uid)
            abs_start = _ms(w["s"])
            word_rows.append({
                "unitId": uid,
                "text": w["text"],
                "utteranceOrdinal": si,
                "startOffsetMs": max(0, abs_start - start_ms),
                "durationMs": max(1, _ms(w["e"]) - abs_start),
                "startMs": abs_start,
                "endMs": _ms(w["e"]),
            })
        utter_rows.append({
            "utteranceOrdinal": si,
            "startMs": start_ms,
            "endMs": end_ms,
            "speaker": _speaker(seg),
            "text": str(seg.get("text") or ""),
            "wordIds": ids,
        })

    gaps = []
    raw_gaps = filler.find_gaps(words, GAP_ADDRESSABLE_MS / 1000.0)
    for gi, g in enumerate(raw_gaps, 1):
        before = words[g["before"]]
        after = words[g["after"]]
        gaps.append({
            "unitId": "gap%d" % gi,
            "startMs": _ms(g["s"]),
            "durationMs": _ms(g["dur"]),
            "beforeUnitId": "w%d" % (before["i"] + 1),
            "afterUnitId": "w%d" % (after["i"] + 1),
        })

    duration_ms = max([_ms(s.get("end")) for s in segs] or [0])
    duration_ms = max(duration_ms, _ms(words[-1]["e"]))
    tail_gap = None
    if duration_ms - _ms(words[-1]["e"]) >= GAP_ADDRESSABLE_MS:
        tail_gap = {
            "unitId": "gap%d" % (len(gaps) + 1),
            "startMs": _ms(words[-1]["e"]),
            "durationMs": duration_ms - _ms(words[-1]["e"]),
            "beforeUnitId": "w%d" % (words[-1]["i"] + 1),
            "afterUnitId": None,
        }
        gaps.append(tail_gap)

    repeats = []
    for a, b in filler.exact_repeat_runs(segs):
        repeats.append({
            "startUtteranceOrdinal": a,
            "endUtteranceOrdinal": b,
            "text": str(segs[a].get("text") or ""),
        })

    terminal = {
        "utteranceOrdinal": len(segs) - 1,
        "trailingGapId": tail_gap["unitId"] if tail_gap else "",
        "trailingGapDurationMs": tail_gap["durationMs"] if tail_gap else 0,
    }
    return {
        "ok": True,
        "assetId": str(asset_id or ""),
        "durationMs": duration_ms,
        "utterances": utter_rows,
        "words": word_rows,
        "gaps": gaps,
        "exactRepeats": repeats,
        "terminal": terminal,
        "facts": {
            "utterances": len(utter_rows),
            "words": len(word_rows),
            "gaps": len(gaps),
            "strongGaps": sum(1 for g in gaps
                              if g["durationMs"] >= GAP_STRONG_MS),
            "exactRepeatRuns": len(repeats),
        },
    }


def split_pages(asset, max_units=MAX_PAGE_UNITS,
                max_seconds=MAX_PAGE_SECONDS, max_chars=MAX_PAGE_CHARS):
    """按单元数 / 时长 / 字符数切页，并附前后 ≤6 条只读上下文。"""
    utts = asset.get("utterances") or []
    if not utts:
        return []
    pages = []
    cur = []
    chars = 0
    for u in utts:
        span = (u["endMs"] - cur[0]["startMs"]) / 1000.0 if cur else 0.0
        add_chars = len(u.get("text") or "")
        if cur and (len(cur) >= max_units or span > max_seconds
                    or chars + add_chars > max_chars):
            pages.append(cur)
            cur, chars = [], 0
        cur.append(u)
        chars += add_chars
    if cur:
        pages.append(cur)

    out = []
    total = len(pages)
    for pi, page in enumerate(pages):
        first = page[0]["utteranceOrdinal"]
        last = page[-1]["utteranceOrdinal"]
        before = utts[max(0, first - MAX_BOUNDARY_CONTEXT):first]
        after = utts[last + 1:last + 1 + MAX_BOUNDARY_CONTEXT]
        out.append({
            "pageIndex": pi,
            "pageCount": total,
            "startMs": page[0]["startMs"],
            "endMs": page[-1]["endMs"],
            "utteranceOrdinals": [u["utteranceOrdinal"] for u in page],
            "boundaryContext": {
                "previous": [{"side": "previous", "text": u["text"][:200],
                              "speaker": u["speaker"]} for u in before],
                "next": [{"side": "next", "text": u["text"][:200],
                          "speaker": u["speaker"]} for u in after],
            },
            "terminal": (asset.get("terminal") or {}
                         if last == len(utts) - 1 else None),
        })
    return out


def semantic_units(asset, gap_split_ms=450):
    """句界 / 长停顿切语义单元，只输出末词 ID（起点自动衔接）。"""
    words = asset.get("words") or []
    if not words:
        return {"unitEnds": [], "units": []}
    starts = [0]
    for i in range(1, len(words)):
        a, b = words[i - 1], words[i]
        if (a["utteranceOrdinal"] != b["utteranceOrdinal"]
                or b["startMs"] - a["endMs"] >= gap_split_ms):
            starts.append(i)
    bounds = starts + [len(words)]
    units = []
    for k in range(len(bounds) - 1):
        i0, i1 = bounds[k], bounds[k + 1] - 1
        units.append({
            "index": k,
            "startWordId": words[i0]["unitId"],
            "endWordId": words[i1]["unitId"],
            "startMs": words[i0]["startMs"],
            "endMs": words[i1]["endMs"],
            "text": "".join(w["text"] for w in words[i0:i1 + 1]),
            "utteranceOrdinals": sorted({w["utteranceOrdinal"]
                                         for w in words[i0:i1 + 1]}),
        })
    return {"unitEnds": [u["endWordId"] for u in units], "units": units}


def _overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0))


def candidates(asset, segments, detect=None):
    """复用 filler 的高召回候选，映射成 wN / gapN 寻址。"""
    det = detect if detect is not None else filler.detect(segments)
    words = asset.get("words") or []
    gaps = asset.get("gaps") or []
    rows = []
    for it in det.get("items") or []:
        start_ms, end_ms = _ms(it.get("s")), _ms(it.get("e"))
        kind = str(it.get("kind") or "")
        code = _reason_code(it)
        if kind == "gap":
            hit = None
            for g in gaps:
                if _overlap(start_ms, end_ms,
                            g["startMs"], g["startMs"] + g["durationMs"]) >= 0.6 * max(
                                1, end_ms - start_ms):
                    hit = g
                    break
            rows.append({
                "kind": "pause",
                "gapUnitId": hit["unitId"] if hit else "",
                "startMs": start_ms,
                "endMs": end_ms,
                "reasonCode": code if code != "other" else "pause",
                "confidence": round(_num(it.get("conf")), 2),
                "text": str(it.get("text") or ""),
            })
            continue
        hit_words = [w for w in words
                     if _overlap(w["startMs"], w["endMs"],
                                 start_ms, end_ms) > 0
                     or (w["startMs"] >= start_ms and w["endMs"] <= end_ms)]
        if not hit_words:
            continue
        rows.append({
            "kind": "spoken",
            "startUnitId": hit_words[0]["unitId"],
            "endUnitId": hit_words[-1]["unitId"],
            "startMs": hit_words[0]["startMs"],
            "endMs": hit_words[-1]["endMs"],
            "reasonCode": code,
            "confidence": round(_num(it.get("conf")), 2),
            "text": str(it.get("text") or ""),
        })
    rows.sort(key=lambda r: (r["startMs"], r["endMs"], r["kind"]))
    return rows


def review(asset, cands, protect_ranges=None, allow_natural_pause=False):
    """终审：只留证据足够的删除，其余给明确原因。

    规则来自 review-deletions.md / review-fillers-pauses.md：
    - 300–2000ms 自然换气默认保留；>2000ms 才是强证据
    - 失败重录最多 3 句，不能跨 asset
    - 末句不能整句删掉，否则成片没有收尾
    - 表演停顿（笑点/冲突/情绪爆发）由上层传 protect_ranges
    """
    words = asset.get("words") or []
    utts = asset.get("utterances") or []
    by_id = {w["unitId"]: w for w in words}
    accepted, rejected = [], []

    def reject(row, why):
        item = dict(row)
        item["rejectedReason"] = why
        rejected.append(item)

    protect = [(float(a), float(b)) for a, b in (protect_ranges or [])
               if _num(b) > _num(a)]
    for row in cands or []:
        dur = row["endMs"] - row["startMs"]
        if dur <= 0:
            reject(row, "empty_range")
            continue
        if row["kind"] == "pause":
            if dur < GAP_ADDRESSABLE_MS:
                reject(row, "shorter_than_addressable")
                continue
            if dur < GAP_STRONG_MS and not allow_natural_pause:
                reject(row, "natural_pause_kept")
                continue
        else:
            a = by_id.get(row.get("startUnitId"))
            b = by_id.get(row.get("endUnitId"))
            if not a or not b or b["startMs"] < a["startMs"]:
                reject(row, "word_not_found")
                continue
            ua = a["utteranceOrdinal"]
            ub = b["utteranceOrdinal"]
            if ub < ua:
                reject(row, "bad_utterance_order")
                continue
            span = [u for u in utts if ua <= u["utteranceOrdinal"] <= ub]
            if row["reasonCode"] in ("retake", "stutter", "filler") and len(span) > MAX_RETAKE_UTTERANCES:
                reject(row, "retake_spans_more_than_3_utterances")
                continue
            if dur > 30000:
                reject(row, "deletion_too_long")
                continue
            if (row["reasonCode"] in ("filler", "discourse_marker")
                    and _num(row.get("confidence")) < MIN_DISCOURSE_CONF):
                # 弱水词在句首/停顿边上也可能承担语义。证据不够就留，
                # 不能为了删除数量把所有“然后/就是”机械清掉。
                reject(row, "weak_filler_kept")
                continue
            last = utts[-1] if utts else None
            if (last and ub >= last["utteranceOrdinal"]
                    and a["startMs"] <= last["startMs"] + 20
                    and b["endMs"] >= last["endMs"] - 20):
                reject(row, "terminal_utterance_kept")
                continue
        hit = any(_overlap(row["startMs"], row["endMs"],
                           _ms(p0), _ms(p1)) > 0.5 * max(1, dur)
                  for p0, p1 in protect)
        if hit:
            reject(row, "protected_performance")
            continue
        accepted.append(dict(row))

    # 同一个位置只留证据更强的一条；置信度相同则保留更短的那条（少删）。
    accepted.sort(key=lambda r: (r["startMs"], r["endMs"],
                                 -_num(r.get("confidence"))))
    uniq = []
    for row in accepted:
        if uniq and _overlap(row["startMs"], row["endMs"],
                             uniq[-1]["startMs"], uniq[-1]["endMs"]) > 0.6 * max(
                                 1, row["endMs"] - row["startMs"]):
            prev = uniq[-1]
            better = (_num(row.get("confidence")), -(row["endMs"] - row["startMs"]))
            old = (_num(prev.get("confidence")), -(prev["endMs"] - prev["startMs"]))
            if better > old:
                uniq[-1] = row
            continue
        uniq.append(row)
    return {
        "accepted": uniq,
        "rejected": rejected,
        "stats": {
            "candidates": len(cands or []),
            "accepted": len(uniq),
            "rejected": len(rejected),
            "naturalPausesKept": sum(
                1 for r in rejected if r["rejectedReason"] == "natural_pause_kept"),
            "protected": sum(1 for r in rejected
                             if r["rejectedReason"] == "protected_performance"),
        },
    }


def compile_cuts(accepted, pad_ms=40, min_ms=200):
    """把终审结果变成源时间线上的 [start, end]（秒），重叠合并。"""
    spans = []
    for row in accepted or []:
        a, b = row["startMs"], row["endMs"]
        if row["kind"] == "pause":
            a += pad_ms
            b -= pad_ms
        if b - a < min_ms:
            continue
        spans.append({"start": a, "end": b,
                      "kind": row["kind"],
                      "reason": row.get("reasonCode") or "",
                      "confidence": row.get("confidence")})
    spans.sort(key=lambda x: (x["start"], x["end"]))
    merged = []
    for s in spans:
        if merged and s["start"] <= merged[-1]["end"] + 80:
            merged[-1]["end"] = max(merged[-1]["end"], s["end"])
            merged[-1]["reasons"] = sorted(set(merged[-1].get("reasons") or
                                               [merged[-1].get("reason") or ""])
                                           | {s.get("reason") or ""})
            merged[-1]["confidence"] = max(_num(merged[-1].get("confidence")),
                                           _num(s.get("confidence")))
        else:
            item = dict(s)
            item["reasons"] = [s.get("reason") or ""]
            merged.append(item)
    out = []
    for m in merged:
        out.append({
            "start": _sec(m["start"]),
            "end": _sec(m["end"]),
            "duration": _sec(m["end"] - m["start"]),
            "kind": m.get("kind") or "",
            "reasons": [x for x in (m.get("reasons") or []) if x],
            "confidence": round(_num(m.get("confidence")), 2),
        })
    return out


def build(segments, asset_id="", protect_ranges=None,
          allow_natural_pause=False, detect=None, compact=False):
    """九阶段管线的公开入口。返回可审计计划，不改工程。"""
    asset = analysis_asset(segments, asset_id)
    if not asset.get("ok"):
        return {"ok": False, "schema": SCHEMA,
                "error": asset.get("error") or "分析失败"}
    pages = split_pages(asset)
    sem = semantic_units(asset)
    cands = candidates(asset, segments, detect)
    rev = review(asset, cands, protect_ranges=protect_ranges,
                 allow_natural_pause=allow_natural_pause)
    cuts = compile_cuts(rev["accepted"])
    by_reason = {}
    for row in rev["accepted"]:
        key = row.get("reasonCode") or "other"
        by_reason[key] = by_reason.get(key, 0) + 1
    out = {
        "ok": True,
        "schema": SCHEMA,
        "assetId": asset_id,
        "duration": _sec(asset["durationMs"]),
        "facts": asset["facts"],
        "pages": pages,
        "semanticUnits": sem,
        "candidates": cands,
        "review": {
            "accepted": rev["accepted"],
            "rejected": rev["rejected"],
            "stats": rev["stats"],
        },
        "cuts": cuts,
        "stats": {
            "pages": len(pages),
            "semanticUnits": len(sem["units"]),
            "candidates": len(cands),
            "accepted": len(rev["accepted"]),
            "rejected": len(rev["rejected"]),
            "cuts": len(cuts),
            "cutSeconds": round(sum(c["duration"] for c in cuts), 3),
            "byReason": by_reason,
        },
        "policy": {
            "gapAddressableMs": GAP_ADDRESSABLE_MS,
            "gapStrongMs": GAP_STRONG_MS,
            "gapNaturalMs": GAP_NATURAL_MS,
            "maxRetakeUtterances": MAX_RETAKE_UTTERANCES,
            "boundaryContext": MAX_BOUNDARY_CONTEXT,
        },
    }
    if compact:
        out["pages"] = [{
            "pageIndex": p["pageIndex"], "pageCount": p["pageCount"],
            "startMs": p["startMs"], "endMs": p["endMs"],
            "utterances": len(p["utteranceOrdinals"]),
            "boundaryContext": {
                "previous": len(p["boundaryContext"]["previous"]),
                "next": len(p["boundaryContext"]["next"]),
            },
        } for p in pages]
        out["candidates"] = cands[:120]
        out["candidateCount"] = len(cands)
        out["review"]["rejected"] = rev["rejected"][:120]
        out["review"]["rejectedCount"] = len(rev["rejected"])
        out["semanticUnits"] = {
            "unitEnds": sem["unitEnds"][:120],
            "units": sem["units"][:120],
            "unitCount": len(sem["units"]),
        }
    return out
