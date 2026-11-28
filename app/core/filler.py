# -*- coding: utf-8 -*-
# 智能剪口播 · 判断引擎（本地、确定性）。
#
# 规则不是拍脑袋来的，是对着剪映 studio.edit.speaker_cut 技能包抄的：
#   * 结构事实必须由脚本算，不给模型猜 —— gap >= 300ms、NFKC 去空白后逐字相等的
#     连续句段、片尾静音。(cleanup.mjs: normalizedExactRepeatText /
#     exactAdjacentRepeatRuns / addressableGaps)
#   * 候选和终审分开：这一层是高召回候选，删前还要过一遍「删掉以后原话还成不成立」。
#     (review-deletions.md / review-fillers-pauses.md)
#   * 停顿：>2000ms 是无效停顿的强证据；300–1000ms 的自然换气通常保留。
#   * 删完剩下的、贴着剪接点、没有字、短于 2000ms 的碎片自动带走；
#     没有字的静音超过 2000ms 也自动带走。(xml-short-fragments.mjs)
#
# 本模块只做「找出来」，不动工程。剪不剪由用户勾。

from __future__ import annotations

import re
import unicodedata

# ── 结构阈值（剪映原值） ──────────────────────────────────────────────
GAP_ADDRESSABLE = 0.300      # 可寻址停顿下限 300ms
GAP_STRONG = 2.000           # >2s 判无效停顿
GAP_KEEP = 1.000             # 1s 以内算自然换气
SHORT_FRAGMENT = 2.000       # 剪完剩下的无字碎片 <2s 自动带走

MAX_REPEAT_UNIT = 4          # 重复单元最长 4 个字
REPEAT_GAP_LIMIT = 1.2       # 两次重复之间超过 1.2s 就不算结巴

# 失败起句 / 口误改口（organize-semantic-units.md：试说边界优先于句子完整性）
MAX_RESTART_SPAN = 30        # 一次失败起句最多回看 30 个字
RESTART_MIN_PREFIX = 2       # 至少重说 2 个字才算「重新起句」
RESTART_BREAK = 0.15         # 两次起句之间至少 150ms 的断点
RESTART_MAX_MID = 14         # 被放弃的那半句最长 14 个字
CORRECTION_MARKERS = ("不是", "不对", "说错", "应该是", "重说", "不不", "我重说")

# ── 词表 ─────────────────────────────────────────────────────────────
# 强语气词：单独出现时基本不承担语义
STRONG_FILLERS = [
    "哎呦", "哎呀", "哎哟", "啊呀", "嗯嗯", "啊啊", "呃呃", "哦哦",
    "嗯", "啊", "呃", "额", "哦", "噢", "唉", "哎", "呀", "哈", "嘿",
    "诶", "欸", "嘛", "呢", "喔", "呦", "嚯", "唔",
]

# 弱水词：要看位置，句首或贴着停顿才算
WEAK_FILLERS = [
    "所以说", "你知道吧", "我跟你说", "怎么说呢", "这么着",
    "那个", "这个", "就是", "然后", "其实", "反正", "对吧", "是吧",
    "那什么", "你看",
]

# AA 式重叠词，是正常词，不是结巴
AA_WORDS = set(
    "看看 试试 说说 想想 走走 坐坐 聊聊 问问 谢谢 拜拜 刚刚 常常 慢慢 "
    "好好 天天 人人 家家 个个 多多 早早 久久 处处 时时 样样 件件 条条 "
    "点点 些些 白白 甜甜 苦苦 远远 近近 高高 低低 大大 小小 快快"
    .split()
)

# 单字重复两遍时，只有这些字基本可以确定是结巴；别的（东东、丁丁）可能是名字
STUTTER_CHARS = set("我你他她它您咱就都是这那要的了在有没不很太然后说对吧")


def normalize(text):
    # NFKC + 去空白。剪映 normalizedExactRepeatText 的同款处理。
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).strip()


# ── 词 / 字时间轴 ────────────────────────────────────────────────────

def build_words(segments):
    # 把 segments 摊平成词表；没有 word 时间就按字数均分（和前端一致）。
    words = []
    for si, seg in enumerate(segments or []):
        raw = seg.get("words") or []
        if raw:
            items = raw
        else:
            chars = list(seg.get("text") or "")
            n = max(1, len(chars))
            s0 = float(seg.get("start") or 0)
            e0 = float(seg.get("end") or s0)
            step = (e0 - s0) / n
            items = [{"word": c, "start": s0 + i * step, "end": s0 + (i + 1) * step}
                     for i, c in enumerate(chars)]
        for w in items:
            text = w.get("word") or ""
            if not text:
                continue
            s = float(w.get("start") or 0)
            e = float(w.get("end") or s)
            if e <= s:
                e = s + 0.05
            words.append({"i": len(words), "text": text, "norm": normalize(text),
                          "s": s, "e": e, "seg": si})
    return words


def build_chars(words):
    # 每个词摊成字，字带自己的时间；同时记它属于第几个词。
    chars = []
    for w in words:
        text = w["text"]
        n = len(text)
        span = max(0.02, w["e"] - w["s"])
        step = span / n
        for k, ch in enumerate(text):
            chars.append({"ch": ch, "s": w["s"] + k * step,
                          "e": w["s"] + (k + 1) * step, "wi": w["i"]})
    return chars


def seg_ranges(words):
    # 每个 segment 在 word 下标上的闭区间。
    out = {}
    for w in words:
        r = out.get(w["seg"])
        if r is None:
            out[w["seg"]] = [w["i"], w["i"]]
        else:
            r[1] = w["i"]
    return out


def build_units(words, gap_split=0.45):
    # 语义单元 = 一次讲法。剪映 organize_semantic_units 的核心是「先分清说了几次」：
    # 句段边界算一次断点，段内 >=450ms 的停顿也算一次断点。
    # 单元只用于判断和报告，不改变删除范围（删除仍然按字/词寻址）。
    if not words:
        return []
    starts = [0]
    for wi in range(1, len(words)):
        prev, cur = words[wi - 1], words[wi]
        if cur["seg"] != prev["seg"] or (cur["s"] - prev["e"]) >= gap_split:
            starts.append(wi)
    bounds = starts + [len(words)]
    units = []
    for k in range(len(bounds) - 1):
        i0, i1 = bounds[k], bounds[k + 1] - 1
        units.append({"i0": i0, "i1": i1,
                      "s": words[i0]["s"], "e": words[i1]["e"],
                      "seg": words[i0]["seg"],
                      "text": "".join(w["text"] for w in words[i0:i1 + 1])})
    return units


# ── 结构事实 ────────────────────────────────────────────────────────

def find_gaps(words, min_gap=GAP_ADDRESSABLE):
    # 词与词之间 >=300ms 的空隙。after = 空隙后面那个词的下标。
    gaps = []
    for i in range(1, len(words)):
        prev, cur = words[i - 1], words[i]
        dur = cur["s"] - prev["e"]
        if dur >= min_gap:
            gaps.append({"after": i, "before": i - 1, "dur": dur,
                         "s": prev["e"], "e": cur["s"]})
    return gaps


def exact_repeat_runs(segments):
    # 连续几句 NFKC 去空白后完全一样 —— 剪映的 exactRepeatRuns。
    runs = []
    texts = [normalize(s.get("text") or "") for s in (segments or [])]
    i = 0
    while i < len(texts):
        t = texts[i]
        j = i
        while t and j + 1 < len(texts) and texts[j + 1] == t:
            j += 1
        if t and j > i:
            runs.append((i, j))
        i = j + 1
    return runs


# ── 候选：语气词 ────────────────────────────────────────────────────

def _at_seg_start(chars, pos, ranges, words):
    wi = chars[pos]["wi"]
    r = ranges.get(words[wi]["seg"])
    return bool(r) and r[0] == wi


def _gap_before(chars, pos):
    if pos <= 0:
        return 99.0
    return chars[pos]["s"] - chars[pos - 1]["e"]


def _gap_after(chars, pos):
    if pos + 1 >= len(chars):
        return 99.0
    return chars[pos + 1]["s"] - chars[pos]["e"]


def find_fillers(chars, flat, ranges, words):
    # 语气词 / 口头禅。强词直接算；弱词要看句首或停顿。
    items = []
    taken = [False] * len(flat)

    def add(a, b, kind, reason, conf):
        if any(taken[a:b]):
            return
        for k in range(a, b):
            taken[k] = True
        items.append({"kind": kind, "a": a, "b": b, "reason": reason, "conf": conf})

    for pat in sorted(STRONG_FILLERS, key=len, reverse=True):
        start = 0
        while True:
            i = flat.find(pat, start)
            if i < 0:
                break
            start = i + len(pat)
            # 整句只有这一个语气词时不动它，剪完就成空的了
            wi0 = chars[i]["wi"]
            wi1 = chars[i + len(pat) - 1]["wi"]
            r = ranges.get(words[wi0]["seg"])
            if r and r[0] == wi0 and r[1] == wi1:
                continue
            # 句尾语气词（好啊 / 是吧）置信度低一点
            tail = (i + len(pat) >= len(flat)) or flat[i + len(pat)] in "，。！？、,.!?"
            add(i, i + len(pat), "filler",
                "F1_interjection" if not tail else "F1_tail_particle",
                0.85 if not tail else 0.5)

    for pat in sorted(WEAK_FILLERS, key=len, reverse=True):
        start = 0
        while True:
            i = flat.find(pat, start)
            if i < 0:
                break
            start = i + len(pat)
            head = _at_seg_start(chars, i, ranges, words) or _gap_before(chars, i) >= GAP_ADDRESSABLE
            tail = (i + len(pat) >= len(flat)) or _gap_after(chars, i + len(pat) - 1) >= GAP_ADDRESSABLE
            if not (head or tail):
                continue
            # 「就是这个」里的这个可能是宾语，句尾又很短，放过
            wi0 = chars[i]["wi"]
            wi1 = chars[i + len(pat) - 1]["wi"]
            r = ranges.get(words[wi0]["seg"])
            if r and r[1] == wi1 and (r[1] - r[0]) <= 1:
                continue
            add(i, i + len(pat), "filler", "F2_discourse_marker",
                0.7 if (head and tail) else 0.55)

    return items


# ── 候选：重复 / 结巴 ───────────────────────────────────────────────

def find_char_repeats(chars, flat):
    # 同一串字连着说了好几遍：只留最后一遍。
    out = []
    taken = [False] * len(flat)
    n = len(flat)
    for size in range(MAX_REPEAT_UNIT, 0, -1):
        i = 0
        while i + size * 2 <= n:
            unit = flat[i:i + size]
            if not unit.strip():
                i += 1
                continue
            count = 1
            j = i + size
            while j + size <= n and flat[j:j + size] == unit:
                # 两次之间隔太久就不算结巴
                if chars[j]["s"] - chars[j - 1]["e"] > REPEAT_GAP_LIMIT:
                    break
                count += 1
                j += size
            if count >= 2:
                if size == 1 and count == 2 and unit in AA_WORDS:
                    i += size * count
                    continue
                if size == 1 and count == 2 and unit not in STUTTER_CHARS:
                    i += size * count
                    continue
                a, b = i, i + size * (count - 1)
                if not any(taken[a:b]):
                    for k in range(a, b):
                        taken[k] = True
                    out.append({"kind": "dup", "a": a, "b": b,
                                "reason": "D%d_stutter_%d" % (size, count),
                                "conf": 0.9})
                i += size * count
            else:
                i += 1
    return out


def find_word_restarts(words, chars, flat, segments, ranges):
    # 句内 / 跨句的失败起句与口误改口。
    # 剪映原话（organize-semantic-units.md）：前一次说到一半又从头开始，
    # 应在新起点前结束前一片段。口误改口是「错的说法 + 不是/不对 + 正确说法」，
    # 前一次整段放弃，删除边界止于被替代的那半句。
    out = []
    if not words or not flat:
        return out
    wstart = {}
    for k, c in enumerate(chars):
        wstart.setdefault(c["wi"], k)
    starts = sorted(wstart.values())
    seg_text = {}
    for si, s in enumerate(segments or []):
        seg_text[si] = normalize(s.get("text") or "")
    n = len(flat)
    for ai in range(len(starts)):
        i = starts[ai]
        for bi in range(ai + 1, len(starts)):
            j = starts[bi]
            if j - i > MAX_RESTART_SPAN:
                break
            L = 0
            while j + L < n and flat[i + L] == flat[j + L] and L < 12:
                L += 1
            if L < RESTART_MIN_PREFIX:
                continue
            mid = flat[i:j]
            if len(mid) > RESTART_MAX_MID:
                continue
            gap = chars[j]["s"] - chars[j - 1]["e"]
            reason = None
            conf = 0.0
            # R5 口误改口：错说法 + 修正词 + 重说。后一次必须比共同前缀多出内容，
            # 否则「这个不是这个」这种正常否定会被误伤。
            if (any(mid.endswith(m) for m in CORRECTION_MARKERS) and len(mid) >= 3
                    and j + L + 2 <= n):
                reason, conf = "R5_misspeak_corrected", 0.85
            # R4 失败起句：前一次说的这几个字，后一次原样又说一遍再往下说。
            elif flat[j:j + len(mid)] == mid and len(mid) >= 3 and gap >= RESTART_BREAK:
                reason, conf = "R4_failed_start", 0.8
            # R6 停顿后整句重说：前一次已经是完整一句，隔了 1.5s 以上又重说一遍。
            elif len(mid) == L and L >= 5 and gap >= 1.5:
                reason, conf = "R6_repeat_after_pause", 0.7
            if not reason:
                continue
            # 整段原样重复交给 R1（保留较早那版），不要两边都标成可删。
            wi0, wi1 = chars[i]["wi"], chars[j - 1]["wi"]
            r = ranges.get(words[wi0]["seg"])
            if r and r[0] == wi0 and r[1] == wi1:
                si = words[wi0]["seg"]
                nxt = ranges.get(si + 1)
                if (nxt and seg_text.get(si) and seg_text.get(si) == seg_text.get(si + 1)
                        and chars[j]["wi"] == nxt[0]):
                    continue
            out.append({"a": i, "b": j, "reason": reason, "conf": conf})
    return out


def find_sentence_repeats(segments, ranges, penalty=None):
    # 整句重说：只留一套。剪映 review-repetitions 的取舍顺序是
    # 「口误/卡词更少 → 水词更少 → 完全等质才留较早那版」，不是机械留第一遍。
    out = []
    pen = penalty or {}
    for (a, b) in exact_repeat_runs(segments):
        keep = min(range(a, b + 1), key=lambda k: (pen.get(k, 0), k))
        for k in range(a, b + 1):
            if k == keep:
                continue
            if k not in ranges:
                continue
            out.append({"kind": "retake", "seg": k,
                        "reason": "R1_exact_sentence_repeat", "conf": 0.95})
    return out


def find_retakes(segments):
    # 失败重录：前一句没说完又从头起。剪映的「试说边界优先于句子完整性」。
    out = []
    segs = segments or []
    for i in range(len(segs) - 1):
        a = normalize(segs[i].get("text") or "")
        b = normalize(segs[i + 1].get("text") or "")
        if len(a) < 3 or len(b) < 3:
            continue
        gap = float(segs[i + 1].get("start") or 0) - float(segs[i].get("end") or 0)
        if gap > 3.0:
            continue
        if b.startswith(a) and len(b) > len(a):
            out.append({"kind": "retake", "seg": i,
                        "reason": "R2_failed_start_prefix", "conf": 0.9})
        elif len(a) >= 4 and len(b) >= 4 and a[:4] == b[:4] and a != b and len(a) <= len(b) + 8:
            out.append({"kind": "retake", "seg": i,
                        "reason": "R3_restart_same_prefix", "conf": 0.6})
    return out


# ── 收口 ────────────────────────────────────────────────────────────

def _span_to_item(chars, a, b):
    return chars[a]["s"], chars[b - 1]["e"], chars[a]["wi"], chars[b - 1]["wi"]


def _merge(items):
    # 同类的、挨着或重叠的合成一段；被更高置信度整段盖住的丢掉。
    items = sorted(items, key=lambda x: (x["s"], -x["conf"]))
    out = []
    for it in items:
        last = out[-1] if out else None
        if last and it["kind"] == last["kind"] and it["s"] <= last["e"] + 0.02:
            last["e"] = max(last["e"], it["e"])
            last["wis"] = sorted(set(last["wis"]) | set(it["wis"]))
            last["conf"] = max(last["conf"], it["conf"])
            continue
        out.append(dict(it))
    final = []
    for it in out:
        covered = any(o is not it and o["conf"] >= it["conf"] + 0.05
                      and o["s"] <= it["s"] + 0.01 and o["e"] >= it["e"] - 0.01
                      for o in out)
        if not covered:
            final.append(it)
    return final


def detect(segments, opts=None):
    # 主入口。返回候选清单 + 结构事实摘要。
    opts = opts or {}
    min_gap = float(opts.get("min_gap", GAP_ADDRESSABLE))
    words = build_words(segments)
    if not words:
        return {"ok": False, "items": [], "error": "没有文字稿"}
    chars = build_chars(words)
    flat = "".join(c["ch"] for c in chars)
    ranges = seg_ranges(words)
    units = build_units(words)

    raw = []
    for it in find_fillers(chars, flat, ranges, words):
        s, e, wi0, wi1 = _span_to_item(chars, it["a"], it["b"])
        raw.append({"kind": it["kind"], "s": s, "e": e,
                    "wis": list(range(wi0, wi1 + 1)),
                    "text": flat[it["a"]:it["b"]],
                    "reason": it["reason"], "conf": it["conf"]})

    dup_spans = []
    for it in find_char_repeats(chars, flat):
        dup_spans.append((it["a"], it["b"]))
        s, e, wi0, wi1 = _span_to_item(chars, it["a"], it["b"])
        raw.append({"kind": it["kind"], "s": s, "e": e,
                    "wis": list(range(wi0, wi1 + 1)),
                    "text": flat[it["a"]:it["b"]],
                    "reason": it["reason"], "conf": it["conf"]})

    for it in find_word_restarts(words, chars, flat, segments, ranges):
        if any(not (it["b"] <= x or it["a"] >= y) for (x, y) in dup_spans):
            continue
        s, e, wi0, wi1 = _span_to_item(chars, it["a"], it["b"])
        raw.append({"kind": "retake", "s": s, "e": e,
                    "wis": list(range(wi0, wi1 + 1)),
                    "text": flat[it["a"]:it["b"]],
                    "reason": it["reason"], "conf": it["conf"]})

    # 重复版本取舍用：哪一遍里面水词/卡词更少，就留哪一遍。
    pen = {}
    for it in raw:
        if it["kind"] not in ("filler", "dup"):
            continue
        for wi in it["wis"]:
            si = words[wi]["seg"]
            pen[si] = pen.get(si, 0) + 1

    for it in find_sentence_repeats(segments, ranges, pen):
        r = ranges.get(it["seg"])
        if not r:
            continue
        w0, w1 = words[r[0]], words[r[1]]
        raw.append({"kind": "retake", "s": w0["s"], "e": w1["e"],
                    "wis": list(range(r[0], r[1] + 1)),
                    "text": (segments[it["seg"]].get("text") or ""),
                    "reason": it["reason"], "conf": it["conf"]})

    for it in find_retakes(segments):
        r = ranges.get(it["seg"])
        if not r:
            continue
        w0, w1 = words[r[0]], words[r[1]]
        raw.append({"kind": "retake", "s": w0["s"], "e": w1["e"],
                    "wis": list(range(r[0], r[1] + 1)),
                    "text": (segments[it["seg"]].get("text") or ""),
                    "reason": it["reason"], "conf": it["conf"]})

    gaps = find_gaps(words, min_gap)
    for g in gaps:
        raw.append({"kind": "gap", "s": g["s"], "e": g["e"],
                    "wis": [], "gi": g["after"],
                    "text": "%.1fs" % g["dur"], "dur": g["dur"],
                    "reason": "P1_gap_" + ("strong" if g["dur"] >= GAP_STRONG else
                                           ("keep" if g["dur"] <= GAP_KEEP else "mid")),
                    "conf": 0.95 if g["dur"] >= GAP_STRONG else
                            (0.45 if g["dur"] <= GAP_KEEP else 0.7)})

    items = _merge(raw)
    for i, it in enumerate(items):
        it["id"] = i
        it["s"] = round(it["s"], 3)
        it["e"] = round(it["e"], 3)
        it.setdefault("dur", round(it["e"] - it["s"], 3))
        it.setdefault("wis", [])
        it.setdefault("gi", -1)
        it["conf"] = round(it["conf"], 2)

    counts = {"filler": 0, "dup": 0, "retake": 0, "gap": 0}
    seconds = {"filler": 0.0, "dup": 0.0, "retake": 0.0, "gap": 0.0}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
        seconds[it["kind"]] += max(0.0, it["dur"])

    return {
        "ok": True,
        "items": items,
        "counts": counts,
        "seconds": {k: round(v, 1) for k, v in seconds.items()},
        "facts": {
            "words": len(words),
            "units": len(units),
            "gaps": len(gaps),
            "strongGaps": sum(1 for g in gaps if g["dur"] >= GAP_STRONG),
            "exactRepeatRuns": exact_repeat_runs(segments),
            "duration": round(words[-1]["e"], 2) if words else 0,
        },
        "policy": {
            "gapAddressableMs": int(GAP_ADDRESSABLE * 1000),
            "gapStrongMs": int(GAP_STRONG * 1000),
            "gapKeepMs": int(GAP_KEEP * 1000),
            "shortFragmentMs": int(SHORT_FRAGMENT * 1000),
        },
    }


# ── 剪完之后：自动带走无字碎片 / 超长静音 ───────────────────────────

def auto_cleanup(items):
    # 按剪映 xml-short-fragments 的两条自动规则，补出该带走的静音。
    # items 是已经选中的删除段（秒）。返回需要追加删除的 [s, e]。
    cuts = sorted([(x["s"], x["e"]) for x in items if x.get("e", 0) > x.get("s", 0)])
    extra = []
    for it in items:
        if it.get("kind") == "gap" and it.get("dur", 0) >= SHORT_FRAGMENT:
            extra.append((it["s"], it["e"]))
    # 相邻剪接点之间剩下的无字碎片
    for i in range(len(cuts) - 1):
        a, b = cuts[i][1], cuts[i + 1][0]
        if 0 < b - a < SHORT_FRAGMENT:
            extra.append((a, b))
    return sorted(set((round(a, 3), round(b, 3)) for a, b in extra if b > a))
