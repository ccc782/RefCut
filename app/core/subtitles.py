# -*- coding: utf-8 -*-
"""字幕与语音的强绑定。

第 113 轮修的毛病：花字只按“片段起点 + 4 秒”摆，完全不看这句话在素材里
真正出现在哪。于是「已经乐不思蜀了」被钉在 0 秒，压在了「兄弟们」的音频上。

这里只做两件事，都是纯函数，方便测试和重放：

    load_transcript(path)        读这条素材已经跑过的词级 ASR（sheets/<指纹>/asr.json）
    locate(segments, text, a, b) 在 [a, b] 里找到这句话真正的时间，并给出稳定 ID

找不到就返回 status="unresolved"，绝不把花字硬塞到片段起点。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


def _norm(text):
    """只留字和数字，用来做包含匹配。返回 (normalized, 原串下标表)。"""
    chars, idx = [], []
    for i, ch in enumerate(str(text or "")):
        if ch.isalnum() or "\u4e00" <= ch <= "\u9fff":
            chars.append(ch)
            idx.append(i)
    return "".join(chars), idx


def sheet_dir(path):
    """和 webapp._asset_sheet_dir 完全同一个指纹，避免两套缓存。"""
    from core import persist
    p = Path(str(path or ""))
    try:
        st = p.stat()
        key = "%s|%s|%s" % (str(p).lower(), st.st_size, int(st.st_mtime))
    except OSError:
        key = str(p).lower()
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return Path(persist.data_root()) / "sheets" / h


def load_transcript(path):
    """读这条素材已经存在的词级 ASR。没有就返回 []，不重新识别。"""
    try:
        f = sheet_dir(path) / "asr.json"
        if not f.exists():
            return []
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    if isinstance(data, dict):
        segs = data.get("segments") or data.get("transcript") or []
    else:
        segs = data or []
    out = []
    for s in segs:
        try:
            a = float(s.get("start"))
            b = float(s.get("end"))
        except (TypeError, ValueError):
            continue
        if b <= a:
            continue
        out.append({"start": a, "end": b,
                    "text": str(s.get("text") or ""),
                    "words": s.get("words") or []})
    out.sort(key=lambda x: (x["start"], x["end"]))
    return out


def _char_times(seg):
    """把一句 ASR 拆成“每个原字符的时间”。没有词级时间就按字数均分。"""
    text = str(seg.get("text") or "")
    n = len(text)
    if not n:
        return [], 0.0, 0.0
    a = float(seg.get("start") or 0.0)
    b = float(seg.get("end") or a)
    words = seg.get("words") or []
    times = [None] * n
    if words:
        cursor = 0
        for w in words:
            wt = str(w.get("word") or w.get("text") or "")
            if not wt:
                continue
            pos = text.find(wt, cursor)
            if pos < 0:
                pos = cursor
            if pos >= n:
                break
            try:
                ws = float(w.get("start"))
                we = float(w.get("end"))
            except (TypeError, ValueError):
                ws, we = a, b
            if we <= ws:
                we = ws + 0.05
            for k in range(pos, min(n, pos + len(wt))):
                times[k] = (ws, we)
            cursor = pos + len(wt)
    # 词之间的标点 / 没覆盖到的字：用前后已知时间线性补
    known = [i for i, t in enumerate(times) if t]
    if not known:
        step = (b - a) / max(1, n)
        times = [(a + i * step, a + (i + 1) * step) for i in range(n)]
    else:
        for i in range(n):
            if times[i]:
                continue
            prev = max((k for k in known if k < i), default=None)
            nxt = min((k for k in known if k > i), default=None)
            if prev is not None and nxt is not None:
                ps, _ = times[prev]
                _, ne = times[nxt]
                span = max(1, nxt - prev)
                t0 = ps + (ne - ps) * (i - prev) / span
                t1 = ps + (ne - ps) * (i - prev + 1) / span
            elif prev is not None:
                t0 = times[prev][1]
                t1 = t0 + 0.05
            else:
                t1 = times[nxt][0]
                t0 = max(a, t1 - 0.05)
            times[i] = (t0, max(t0 + 0.02, t1))
    return times, a, b


def _anchor_from_chars(seg, si, ci, cj, status, score):
    text = str(seg.get("text") or "")
    times, a, b = _char_times(seg)
    if not times:
        return None
    ci = max(0, min(len(times) - 1, ci))
    cj = max(ci + 1, min(len(times), cj))
    s0 = times[ci][0]
    s1 = times[cj - 1][1]
    if s1 <= s0:
        s1 = s0 + 0.08
    return {
        "status": status,
        "matchScore": round(float(score), 3),
        "utteranceId": "asr:%d" % si,
        "segmentIndex": si,
        "segmentStart": round(a, 3),
        "segmentEnd": round(b, 3),
        "sourceStart": round(s0, 3),
        "sourceEnd": round(s1, 3),
        "charStart": ci,
        "charEnd": cj,
        "text": text,
    }


def locate(segments, text, start=0.0, end=None, min_score=0.7):
    """在 [start, end] 的 ASR 句子里找 text，返回真实时间锚点。

    先做规范化后的精确包含；找不到再用 difflib 找最长公共块。都没有就
    status="unresolved" —— 调用方必须显式处理，不许退回片段起点。
    """
    target, _ = _norm(text)
    if not target:
        return None
    end = float("inf") if end is None else float(end)
    best = None
    for si, seg in enumerate(segments or []):
        a = float(seg.get("start") or 0.0)
        b = float(seg.get("end") or a)
        if b <= start - 1e-6 or a >= end + 1e-6:
            continue
        body, idx = _norm(seg.get("text"))
        if not body:
            continue
        pos = body.find(target)
        if pos >= 0:
            hit = _anchor_from_chars(seg, si, idx[pos], idx[pos + len(target) - 1] + 1,
                                     "exact", 1.0)
            if hit:
                # 同一句重复出现时取最早一次；跨句时优先取与区间重叠更大的
                if best is None or hit["sourceStart"] < best["sourceStart"]:
                    best = hit
            continue
        # 模糊：滑窗比对。ASR 常有同音字（思/私、蜀/属、淮/怀），
        # 单纯找最长公共块会卡在第一个错字上，必须按整窗相似度算。
        try:
            from difflib import SequenceMatcher
        except Exception:  # noqa: BLE001
            continue
        L = len(target)
        best_local = None
        for wl in range(max(4, L - 2), min(len(body), L + 2) + 1):
            for k in range(0, len(body) - wl + 1):
                r = SequenceMatcher(None, target, body[k:k + wl],
                                    autojunk=False).ratio()
                if best_local is None or r > best_local[0]:
                    best_local = (r, k, k + wl)
        if best_local is None:
            r = SequenceMatcher(None, target, body, autojunk=False).ratio()
            best_local = (r, 0, len(body))
        score, k0, k1 = best_local
        if score < min_score or (k1 - k0) < 4:
            continue
        hit = _anchor_from_chars(seg, si, idx[k0], idx[k1 - 1] + 1,
                                 "fuzzy", score)
        if hit and (best is None or hit["matchScore"] > best["matchScore"]):
            best = hit
    if best:
        best["text"] = str(text or "")
    return best


def caption_timing(segment, meta, min_dur=0.8, max_dur=4.0):
    """把源时间锚点换算成时间线上的 (start, duration)。

    只做 clamp，不做整体平移：锚点落在片段外就说明这段花字不该出现。
    """
    if not meta or meta.get("status") == "unresolved":
        return None
    try:
        s0 = float(segment["sourceStart"])
        s1 = float(segment["sourceEnd"])
        t0 = float(segment["timelineStart"])
        speed = max(0.05, float(segment.get("speed") or 1.0))
        a = max(s0, float(meta["sourceStart"]))
        b = min(s1, float(meta["sourceEnd"]))
    except (KeyError, TypeError, ValueError):
        return None
    if b <= a:
        return None
    start = t0 + (a - s0) / speed
    dur = (b - a) / speed
    seg_end = t0 + (s1 - s0) / speed
    dur = max(min_dur, min(max_dur, dur))
    if start + dur > seg_end:
        dur = max(0.3, seg_end - start)
    if dur <= 0.05:
        return None
    return round(start, 3), round(dur, 3)


def subtitle_id(media_id, source_start, source_end, text):
    raw = "%s|%.3f|%.3f|%s" % (media_id or "", float(source_start or 0),
                               float(source_end or 0), str(text or ""))
    return "sub_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]

