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

import math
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
    """字符状态集合 → (字幕状态, 字幕方法)。

    第 97 轮起不再"看到 ctc 就算对齐"。只有 :func:`word_is_real`
    为真的字符才计入真实对齐：

        method == ctc
        status == aligned
        estimatedTime 为假
        start/end 均为有限数值且 end > start

    全真 → aligned；有真但不全 → partial；全假 → pseudo / failed。
    词表外字符（unsupported）单独成 partial —— 它们本来就不该被
    算进"完整对齐"，但也不能整体判成 pseudo。
    """
    chars = [w for w in (words or [])
             if isinstance(w, dict)
             and (w.get("alignmentMethod") or w.get("method") or "")
             not in (METHOD_PUNCT, METHOD_SPACE)]
    if not chars:
        return PSEUDO, METHOD_PSEUDO
    real = sum(1 for w in chars if word_is_real(w))
    if real == len(chars):
        return ALIGNED, METHOD_CTC
    if real:
        return PARTIAL, "mixed"
    failed = sum(1 for w in chars
                 if (w.get("alignmentStatus") or w.get("status"))
                 in (FAILED, UNAVAILABLE))
    if failed == len(chars):
        return FAILED, FAILED
    unsup = [w for w in chars
             if (w.get("alignmentMethod") or w.get("method"))
             == METHOD_UNSUPPORTED]
    if unsup:
        return PARTIAL, METHOD_UNSUPPORTED
    return PSEUDO, METHOD_PSEUDO


def norm_caption(cap: dict | None, *, default_status: str | None = None) -> dict | None:
    """字幕条 caption 子对象 → 规范结构；words 逐个走 norm_word。

    第 97 轮：字幕级状态必须服从字符级真实状态。只要带 words，
    顶层 status/method 一律由 :func:`cue_status` 重算；读进来的旧值
    留在 ``statusRecorded`` 里备查，不再覆盖真实结论。
    """
    if not isinstance(cap, dict) or not cap:
        return None
    words = norm_words(cap.get("words") or [])
    # 原始记录：优先保留第一次写下的值，二次规范化不会把它覆盖成降级结果。
    recorded = str(cap.get("statusRecorded") or
                   cap.get("status") or cap.get("alignmentStatus") or
                   default_status or "")
    calc_status, calc_method = cue_status(words)
    old_method = str(cap.get("method") or cap.get("alignmentMethod") or "")
    if words:
        status, method = calc_status, calc_method
    else:
        status = recorded or calc_status
        method = old_method or calc_method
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
    if words:
        # 计数以真实字符为准重算；旧存档里额外的键保留，不删。
        chars.update(_char_counts(words))
    segs = []
    for x in cap.get("sourceSegments") or []:
        try:
            segs.append(int(x))
        except (TypeError, ValueError):
            continue
    est = bool(cap.get("estimatedTime")) or any(w["estimatedTime"] for w in words)
    if est and status == ALIGNED:
        # aligned 的前提是 estimatedTime 为假；旧字幕条上残留的会在这里降级。
        status = PARTIAL
    out = {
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
    if recorded:
        out["statusRecorded"] = recorded
    return out


def word_is_real(w: dict) -> bool:
    """严格判定：只有 CTC + aligned + 非估算 + 有效时间才算真实语音时间。

    第 96 轮的旧口径把 ``partial`` 也算真，并且不检查时间本身是否
    可信；结果是"ctc 但按字数均分/时间倒挂"的字符也能撑起 aligned
    字幕。第 97 轮起这些一律不算。
    """
    if (w.get("alignmentMethod") or w.get("method")) != METHOD_CTC:
        return False
    if (w.get("alignmentStatus") or w.get("status")) != ALIGNED:
        return False
    if w.get("estimatedTime"):
        return False
    s = _num(w.get("start"))
    e = _num(w.get("end"))
    if s is None or e is None:
        return False
    if not (math.isfinite(s) and math.isfinite(e)):
        return False
    return e > s


def _char_counts(words) -> dict:
    """按真实口径统计字符分布；供字幕条 chars 字段重算。"""
    chars = [w for w in (words or [])
             if (w.get("alignmentMethod") or "") not in (METHOD_PUNCT, METHOD_SPACE)]
    ctc = sum(1 for w in chars if w.get("alignmentMethod") == METHOD_CTC)
    pseudo = sum(1 for w in chars if w.get("alignmentMethod") == METHOD_PSEUDO)
    uns = sum(1 for w in chars
              if w.get("alignmentMethod") == METHOD_UNSUPPORTED)
    failed = sum(1 for w in chars
                 if w.get("alignmentStatus") in (FAILED, UNAVAILABLE))
    return {"ctc": ctc, "pseudo": pseudo, "unsupported": uns,
            "total": len(chars), "real": sum(1 for w in chars
                                             if word_is_real(w)),
            "failed": failed}
