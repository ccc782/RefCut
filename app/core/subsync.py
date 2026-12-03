# -*- coding: utf-8 -*-
"""字幕跟剪 · 按词级时间戳重排字幕。

用户看到的毛病：剪完口播/停顿以后，字幕条还是原来那些字，时长却被压短了，
12 个字挤进 2 秒，播放时字幕乱跳。根因是剪动的是主轨，字幕条只是被整体
前移，条里的字没跟着时间重算。

这里的做法和 Edigent 的 pywork 一个路子：
    主轨每段给出 素材时间 → 时间线时间 的映射
    转写的每个词按这层映射落到新时间线
    落不进任何一段的词直接丢（那截声音已经被剪掉）
    剩下的词重新断句，铺回字幕轨

一次调用只压一个 undo，撤销一步回到剪之前。
"""

from __future__ import annotations

from core.doc import clip_duration

try:
    from core.alignmeta import (norm_words as _norm_words, cue_status,
                                PUNCT as _PUNCT)
except ImportError:
    from alignmeta import (norm_words as _norm_words, cue_status,
                           PUNCT as _PUNCT)

MAX_GAP = 0.55        # 两行字幕之间超过这个停顿就断行
MAX_CHARS = 16        # 一行最多几个字（和剪映默认一致）
MAX_DUR = 3.6         # 一行最长几秒
MIN_DUR = 0.30        # 短于这个的碎片不出字幕


def _num(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def main_segments(doc):
    """主轨的 (素材起, 素材止, 时间线起, 速度) 映射，按时间线顺序。"""
    mid = doc.main_track_id()
    if not mid:
        return []
    out = []
    for c in doc.clips_on(mid):
        speed = max(0.05, _num(c.get("speed"), 1.0))
        out.append({
            "clip": c,
            "src0": _num(c.get("srcStart")),
            "src1": _num(c.get("srcEnd")),
            "tl0": _num(c.get("start")),
            "speed": speed,
            "asset": c.get("assetId") or "",
        })
    return out


def _map_time(segments, t, bias="in"):
    """素材时间 → (时间线时间, 第几段)。落不进任何一段返回 (None, -1)。"""
    for i, seg in enumerate(segments):
        if bias == "in":
            if seg["src0"] - 1e-6 <= t < seg["src1"] - 1e-6:
                return seg["tl0"] + (t - seg["src0"]) / seg["speed"], i
        else:
            if seg["src0"] + 1e-6 < t <= seg["src1"] + 1e-6:
                return seg["tl0"] + (t - seg["src0"]) / seg["speed"], i
    # 词尾正好压在两段接缝上：算到前一段的末尾
    for i, seg in enumerate(segments):
        if abs(t - seg["src1"]) <= 1e-3:
            return seg["tl0"] + clip_duration(seg["clip"]), i
    return None, -1


def _words_of(doc, asset_id=None):
    """把素材转写摊平成词表（素材时间）。没有词级时间就按字数均分。"""
    assets = list(doc.assets.values())
    if asset_id:
        assets = [a for a in assets if a.get("id") == asset_id] or assets
    a = next((x for x in assets if x.get("transcript")), None)
    if not a:
        return "", []
    segs = a.get("transcript") or []
    words = []
    for si, seg in enumerate(segs):
        raw = seg.get("words") or []
        if raw:
            items = raw
        else:
            text = seg.get("text") or ""
            chars = list(text)
            n = max(1, len(chars))
            s0 = _num(seg.get("start"))
            e0 = _num(seg.get("end"), s0)
            step = max(0.01, (e0 - s0) / n)
            items = [{"word": ch, "start": s0 + i * step, "end": s0 + (i + 1) * step}
                     for i, ch in enumerate(chars)]
        for w in items:
            nw = _norm_words([w], si)[0]
            text = nw["text"]
            if not text.strip():
                continue
            s = _num(nw.get("start"))
            e = _num(nw.get("end"), s)
            if e <= s:
                e = s + 0.05
            words.append({"text": text, "s": s, "e": e, "seg": len(words),
                          "segIndex": si,
                          "method": nw["alignmentMethod"],
                          "status": nw["alignmentStatus"],
                          "conf": nw["alignmentConfidence"],
                          "estimatedTime": nw["estimatedTime"],
                          "reason": nw["reason"],
                          "alignmentReason": nw["alignmentReason"]})
    words.sort(key=lambda w: w["s"])
    return a.get("id") or "", words


def _cue_words(buf):
    """一组词 → 带字符级状态的字幕条。"""
    text = "".join(w["text"] for w in buf).strip()
    chars = [w for w in buf if w.get("method") not in ("punctuation", "whitespace")]
    ctc = [w for w in chars if w.get("method") == "ctc"]
    pseudo = [w for w in chars if w.get("method") == "pseudo"]
    unsupported = [w for w in chars if w.get("method") == "unsupported"]
    # 第 97 轮：状态由真实字符判定，必须把时间与估算标记一起交给
    # cue_status，否则只凭 method 会把"ctc 但时间不可信"算成 aligned。
    status, method = cue_status([{"alignmentMethod": w.get("method"),
                                  "alignmentStatus": w.get("status"),
                                  "start": w.get("s"), "end": w.get("e"),
                                  "estimatedTime": w.get("estimatedTime")}
                                 for w in buf])
    if unsupported:
        status = "partial"
    confs = [w.get("conf") for w in ctc if w.get("conf") is not None]
    return {
        "text": text,
        "alignmentStatus": status,
        "alignmentMethod": method,
        "alignmentConfidence": round(sum(confs) / len(confs), 4) if confs else None,
        "estimatedTime": any(w.get("estimatedTime") for w in chars),
        "reason": ",".join(sorted({w.get("reason") for w in chars if w.get("reason")})),
        "alignmentReason": ",".join(sorted({w.get("alignmentReason")
                                            for w in chars if w.get("alignmentReason")})),
        "alignmentChars": {"ctc": len(ctc), "pseudo": len(pseudo),
                           "unsupported": len(unsupported), "total": len(chars)},
        "sourceSegments": sorted({w.get("segIndex") for w in buf
                                  if w.get("segIndex") is not None}),
        "words": [{"text": w["text"], "start": round(w["s"], 3),
                   "end": round(w["e"], 3), "method": w.get("method") or "",
                   "status": w.get("status") or "", "confidence": w.get("conf"),
                   "estimatedTime": bool(w.get("estimatedTime")),
                   "reason": w.get("reason") or "",
                   "alignmentReason": w.get("alignmentReason") or "",
                   "segmentIndex": w.get("segIndex")} for w in buf],
    }


def _cues(mapped, max_chars=MAX_CHARS):
    """映射后的词 → 字幕行。"""
    def _pack(start, end, buf):
        srcs = [w.get("src_s") for w in buf if w.get("src_s") is not None]
        srce = [w.get("src_e") for w in buf if w.get("src_e") is not None]
        speeds = [w.get("speed") for w in buf if w.get("speed")]
        return {"start": start, "end": end,
                "text": "".join(x["text"] for x in buf).strip(),
                "sourceStart": round(min(srcs), 3) if srcs else None,
                "sourceEnd": round(max(srce), 3) if srce else None,
                "speed": round(float(speeds[0]), 3) if speeds else 1.0,
                **_cue_words(buf)}

    cues = []
    buf, t0, prev_e = [], None, None
    prev_clip = None
    for w in mapped:
        if t0 is None:
            t0, buf = w["s"], []
        gap = (w["s"] - prev_e) if prev_e is not None else 0.0
        text = "".join(x["text"] for x in buf)
        # 跨剪接点必须断行：切过一刀，字幕也跟着分成两条，像剪映那样
        splice = prev_clip is not None and w.get("clip") != prev_clip
        if buf and (splice or gap > MAX_GAP or len(text) >= max_chars
                    or (w["e"] - t0) > MAX_DUR):
            cues.append(_pack(t0, prev_e, buf))
            t0, buf = w["s"], []
        prev_clip = w.get("clip")
        buf.append(w)
        prev_e = w["e"]
    if buf:
        cues.append(_pack(t0, prev_e, buf))
    out = []
    for c in cues:
        text = c["text"].strip()
        if not text:
            continue
        if c["end"] - c["start"] < MIN_DUR:
            c["end"] = c["start"] + MIN_DUR
        out.append(c)
    return out


def _plain(text):
    """只留字和数字：字幕里加了标点/空格也能和转写对上。"""
    return "".join(ch for ch in (text or "")
                   if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _looks_manual(old, words):
    """字幕里有人手打的内容就返回 True（别把人家改的字冲掉）。"""
    flat = _plain("".join(w["text"] for w in words))
    for c in old:
        t = _plain(c.get("text"))
        if t and t not in flat:
            return True
    return False


def rebuild_captions(doc, asset_id=None, track=None, max_chars=MAX_CHARS,
                     push_undo=True, force=False, create=False):
    """按主轨当前剪法重排字幕。返回 {"ok", "count", "track"}。

    push_undo=False 用在「刚刚那刀已经压过 undo」的调用点：字幕重排跟那一刀
    共用同一个撤销点，用户按一次 Ctrl+Z 就全回去。

    create=True 用在「第一次给 AI 粗剪铺字幕」：轨上还没有字幕条也照样生成。
    花字 / 标题 / 贴纸（style 不是 subtitle）不会被删，字幕重排只替换普通字幕。
    """
    tid = track
    if not tid:
        for t in doc.tracks:
            if t.get("kind") == "text":
                tid = t["id"]
                break
        tid = tid or "T1"
    t = doc.track(tid)
    if not t:
        return {"ok": False, "count": 0, "error": f"没有字幕轨 {tid}"}
    if t.get("locked"):
        return {"ok": False, "count": 0, "error": "字幕轨锁住了"}

    text_clips = [c for c in doc.clips_on(tid) if (c.get("text") or "").strip()]
    # 只认普通字幕。花字（style=huazi）和标题属于包装层，不能被重排冲掉。
    old = [c for c in text_clips
           if not c.get("manual")
           and (c.get("style") or "subtitle") in ("", "subtitle")]
    manual = [c for c in text_clips
              if c.get("manual")
              and (c.get("style") or "subtitle") in ("", "subtitle")]
    if not old and not create:
        return {"ok": True, "count": 0, "track": tid, "skipped": "没有字幕条"}

    aid, words = _words_of(doc, asset_id)
    if not words:
        return {"ok": False, "count": 0, "error": "没有文字稿，无法对齐"}

    if old and not force and _looks_manual(old, words):
        return {"ok": True, "count": 0, "track": tid,
                "skipped": "字幕里有人工改过的字，没动"}

    segs = [s for s in main_segments(doc)
            if (not aid) or (not s["asset"]) or s["asset"] == aid]
    if not segs:
        segs = main_segments(doc)
    if not segs:
        return {"ok": False, "count": 0, "error": "主轨没有画面"}

    mapped = []
    for w in words:
        s, slot = _map_time(segs, w["s"], "in")
        if s is None:
            continue
        e, slot2 = _map_time(segs, w["e"], "out")
        if e is None or e <= s:
            # 词尾落在被剪掉的缝里：保留半个字宽，别让整词消失
            e = s + max(0.08, min(0.30, w["e"] - w["s"]))
        # 词尾不能越过本段主轨的末端：字幕比画面长会把工程时长撑出去。
        if 0 <= slot < len(segs):
            seg_end = segs[slot]["tl0"] + clip_duration(segs[slot]["clip"])
            if e > seg_end:
                e = seg_end
            if s >= seg_end - 1e-6:
                continue
        mapped.append({"text": w["text"], "s": s, "e": e,
                       "src_s": w["s"], "src_e": w["e"],
                       "speed": segs[slot]["speed"] if 0 <= slot < len(segs) else 1.0,
                       "seg": w["seg"], "clip": slot,
                       "segIndex": w.get("segIndex"),
                       "method": w.get("method") or "",
                       "status": w.get("status") or "",
                       "conf": w.get("conf"),
                       "estimatedTime": bool(w.get("estimatedTime")),
                       "reason": w.get("reason") or "",
                       "alignmentReason": w.get("alignmentReason") or ""})

    cues = _cues(mapped, max_chars=max_chars)
    if manual:
        # 手动那一块不许被自动生成的字幕压住：时间上有交集的自动字幕丢掉
        def _clash(cue):
            for m in manual:
                m0 = _num(m.get("start"))
                m1 = m0 + clip_duration(m)
                if cue["start"] < m1 - 0.02 and cue["end"] > m0 + 0.02:
                    return True
            return False
        manual_texts = {_plain(m.get("text")) for m in manual if _plain(m.get("text"))}
        cues = [c for c in cues
                if not _clash(c) and _plain(c["text"]) not in manual_texts]
    if not cues:
        return {"ok": True, "count": 0, "track": tid, "skipped": "没有可对齐的字"}

    if push_undo:
        doc._push_undo()
    # 只换掉自动生成的那些；手动摆的那几条原样留在轨上
    drop = {id(c) for c in old}
    keep = [c for c in doc.clips if id(c) not in drop]
    doc.clips = keep
    added = []
    for cue in cues:
        dur = max(0.10, round(cue["end"] - cue["start"], 3))
        src0 = cue.get("sourceStart")
        src1 = cue.get("sourceEnd")
        src_segs = cue.get("sourceSegments") or []
        try:
            from core import subtitles as SUB
        except ImportError:  # 直接跑 app/core/subsync.py 时
            import subtitles as SUB  # type: ignore
        payload = {
            "start": round(cue["start"], 3),
            "srcStart": 0.0,
            "srcEnd": dur,
            "duration": dur,
            "text": cue["text"],
            "style": "subtitle",
            "subtitleId": SUB.subtitle_id(aid, src0 or cue["start"],
                                          src1 or cue["end"], cue["text"]),
            "utteranceId": ("asr:%d" % src_segs[0]) if src_segs else "",
            "sourceMediaId": aid,
            "sourceStart": round(float(src0), 3) if src0 is not None else None,
            "sourceEnd": round(float(src1), 3) if src1 is not None else None,
            "timelineStart": round(cue["start"], 3),
            "timelineEnd": round(cue["end"], 3),
            "speed": cue.get("speed") or 1.0,
            "outputStart": round(cue["start"], 3),
            "outputEnd": round(cue["end"], 3),
        }
        if cue.get("alignmentStatus"):
            payload["caption"] = {
                "status": cue.get("alignmentStatus"),
                "method": cue.get("alignmentMethod"),
                "confidence": cue.get("alignmentConfidence"),
                "estimatedTime": bool(cue.get("estimatedTime")),
                "reason": cue.get("reason") or "",
                "alignmentReason": cue.get("alignmentReason") or "",
                "chars": cue.get("alignmentChars") or {},
                "sourceSegments": cue.get("sourceSegments") or [],
                "words": cue.get("words") or [],
            }
        item = doc._norm_clip(payload)
        item["id"] = doc._new_id("c")
        item["track"] = tid
        doc.clips.append(item)
        added.append(item)
    doc._resolve(tid)
    doc._touch()
    return {"ok": True, "count": len(added), "track": tid}


def caption_text_at(doc, timeline_t):
    """当前时间点上的字幕文字（给自检 / 报告用）。"""
    for t in doc.tracks:
        if t.get("kind") != "text":
            continue
        for c in doc.clips_on(t["id"]):
            if c["start"] <= timeline_t < c["start"] + clip_duration(c):
                return c.get("text") or ""
    return ""
