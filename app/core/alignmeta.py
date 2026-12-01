#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字符级对齐元数据的唯一规范化入口（第 96 轮）。

为什么要有这个模块：
    第 95 轮里字段有四种写法 —— align 输出 ``word/text`` +
    ``alignmentMethod/Status``，asr 字幕条用 ``method/status``，
    Doc 存档又抄一遍。结果是 ``estimatedTime`` / ``reason`` 在
    ``_cue_from_words`` 和 ``_norm_caption`` 两步被丢掉，
    下游再也分不清"真 CTC"和"按字数均分"。

    从第 96 轮起，任何模块要读写字幕字符，都走这里：
    同一份输入永远得到同一份字段，旧的键名保留，新的键名补齐。

状态词表：
    aligned / partial / pseudo / failed / unavailable / unsupported
方法词表：
    ctc / pseudo / unsupported / punctuation / whitespace / none
"""

from __future__ import annotations

from typing import Any

ALIGNED = "aligned"
PARTIAL = "partial"
PSEUDO = "pseudo"
FAILED = "failed"
UNAVAILABLE = "unavailable"
UNSUPPORTED = "unsupported"

METHOD_CTC = "ctc"
METHOD_PSEUDO = "pseudo"
METHOD_UNSUPPORTED = "unsupported"
METHOD_PUNCT = "punctuation"
METHOD_SPACE = "whitespace"

CHAR_METHODS = (METHOD_CTC, METHOD_PSEUDO, METHOD_UNSUPPORTED,
                METHOD_PUNCT, METHOD_SPACE)

# 与 align._PUNCT 同一份集合；align 从这里导入，避免两处各写一遍。
PUNCT = set("，。！？、；：“”‘’（）《》…—,.!?;:\"'()[]{}<>~· \t\n\r")
SPACE = set(" \t\n\r\u3000")


def _num(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v


def _classify(text: str) -> str:
    if not text:
        return ""
    if all(ch in SPACE for ch in text):
        return METHOD_SPACE
    if all(ch in PUNCT for ch in text):
        return METHOD_PUNCT
    return ""


def norm_word(word: dict, seg_index: int | None = None,
              *, force_pseudo: bool = False) -> dict:
    """单个字符 → 规范结构。保留调用方原有键，只补齐并对齐别名。"""
    w = dict(word or {})
    text = str(w.get("word") if w.get("word") is not None else
               (w.get("text") if w.get("text") is not None else ""))
    method = str(w.get("alignmentMethod") or w.get("method") or "")
    status = str(w.get("alignmentStatus") or w.get("status") or "")
    reason = str(w.get("reason") or "")
    areason = str(w.get("alignmentReason") or "")
    conf = w.get("alignmentConfidence")
    if conf is None:
        conf = w.get("confidence")
    try:
        conf = None if conf is None else float(conf)
    except (TypeError, ValueError):
        conf = None

    legacy = not method
    if not method:
        method = _classify(text)
    if force_pseudo and method in ("", METHOD_CTC):
        method = METHOD_PSEUDO

    if method in (METHOD_PUNCT, METHOD_SPACE):
        status = method
        estimated = False
        conf = None
    elif method == METHOD_UNSUPPORTED:
        status = UNSUPPORTED
        estimated = True
        reason = reason or "char_not_in_vocab"
    else:
        method = METHOD_CTC if method == METHOD_CTC else METHOD_PSEUDO
        if not status:
            status = ALIGNED if method == METHOD_CTC else PSEUDO
        if status in (ALIGNED, PARTIAL) and method == METHOD_PSEUDO:
            # 没有 CTC 就不许标 aligned/partial。
            status = PSEUDO
        estimated = bool(w.get("estimatedTime")) or method == METHOD_PSEUDO
        if legacy:
            estimated = True
            reason = reason or "legacy_no_metadata"

    s = _num(w.get("start"))
    e = _num(w.get("end"))
    idx = w.get("segmentIndex")
    if idx is None:
        idx = seg_index
    out = {
        "word": text,
        "text": text,
        "start": None if s is None else round(s, 3),
        "end": None if e is None else round(e, 3),
        "alignmentMethod": method,
        "method": method,
        "alignmentStatus": status,
        "status": status,
        "alignmentConfidence": conf,
        "confidence": conf,
        "estimatedTime": bool(estimated),
        "reason": reason,
        "alignmentReason": areason,
        "segmentIndex": idx,
    }
    out.update({k: v for k, v in w.items() if k not in out})
    return out


def norm_words(words, seg_index: int | None = None,
               *, force_pseudo: bool = False) -> list[dict]:
    return [norm_word(w, seg_index, force_pseudo=force_pseudo)
            for w in (words or []) if isinstance(w, dict)]


def cue_status(words) -> tuple[str, str]:
    """字符状态集合 → (字幕状态, 字幕方法)。"""
    chars = [w for w in (words or [])
             if (w.get("alignmentMethod") or "") not in (METHOD_PUNCT, METHOD_SPACE)]
    if not chars:
        return PSEUDO, METHOD_PSEUDO
    ctc = [w for w in chars if w.get("alignmentMethod") == METHOD_CTC]
    unsup = [w for w in chars if w.get("alignmentMethod") == METHOD_UNSUPPORTED]
    if len(ctc) == len(chars):
        return ALIGNED, METHOD_CTC
    if ctc:
        return PARTIAL, "mixed"
    if unsup:
        return PARTIAL, METHOD_UNSUPPORTED
    return PSEUDO, METHOD_PSEUDO


def norm_caption(cap: dict | None, *, default_status: str | None = None) -> dict | None:
    """字幕条 caption 子对象 → 规范结构；words 逐个走 norm_word。"""
    if not isinstance(cap, dict) or not cap:
        return None
    words = norm_words(cap.get("words") or [])
    status = str(cap.get("status") or cap.get("alignmentStatus") or
                 default_status or "")
    method = str(cap.get("method") or cap.get("alignmentMethod") or "")
    if not status:
        status, calc = cue_status(words)
        method = method or calc
    conf = cap.get("confidence")
    if conf is None:
        conf = cap.get("alignmentConfidence")
    try:
        conf = None if conf is None else float(conf)
    except (TypeError, ValueError):
        conf = None
    chars = {}
    for k, v in (cap.get("chars") or cap.get("alignmentChars") or {}).items():
        try:
            chars[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    segs = []
    for x in cap.get("sourceSegments") or []:
        try:
            segs.append(int(x))
        except (TypeError, ValueError):
            continue
    est = bool(cap.get("estimatedTime")) or any(w["estimatedTime"] for w in words)
    return {
        "status": status,
        "alignmentStatus": status,
        "method": method,
        "alignmentMethod": method,
        "confidence": conf,
        "alignmentConfidence": conf,
        "estimatedTime": est,
        "chars": chars,
        "alignmentChars": chars,
        "sourceSegments": segs,
        "words": words,
    }


def word_is_real(w: dict) -> bool:
    """只有 CTC 且非估算才算真实语音时间。"""
    return (w.get("alignmentMethod") == METHOD_CTC
            and not w.get("estimatedTime")
            and w.get("alignmentStatus") in (ALIGNED, PARTIAL))
