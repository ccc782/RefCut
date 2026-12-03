# -*- coding: utf-8 -*-
"""直播内容功能识别（第112轮）。

真实问题（第110轮飘柔素材）：模型把一段「感谢礼物 + 念送礼昵称」判成
「调侃 / 收尾」，humor=0.92，最终剪进成片 22.84 秒。根因不是模型粗心，
而是整条链路只问「这段精不精彩」，没问「这段在直播里干什么」。

这一层补的是**内容功能**，不是关键词黑名单：

  1. 按标点把台词切成小句，逐句判断是直播运营还是有效内容；
  2. 只有整段都以运营句为主（>=75% 字符）才判 gift_thanks / broadcast_ops；
     30%–75% 判 mixed，交给模型用 trim 只保留有效子区间；
  3. 运营句只有「礼物引发冲突/笑点/反转」或「改变了主线」时才算有叙事价值，
     这由 story_link() 用理解层已有的 thread / arcRole / relatedEventIds 判断；
  4. 词表只产生证据（命中了哪些词、占比多少），最终取舍仍由模型决定；
     程序只在模型自己也承认是运营、或运营占比极高且没有主线证据时拦截。

输出结构固定为 refcut.content-function/1，便于写进决策快照和审计。
"""

from __future__ import annotations

import re

SCHEMA = "refcut.content-function/1"

# 只做「运营信号」统计，不作为删除条件。
GRATITUDE = ("感谢", "谢谢", "谢了", "谢啦", "多谢")
GIFT = ("送的", "送了", "礼物", "打赏", "抖音号", "小心心", "嘉年华",
        "火箭", "跑车", "灯牌", "粉丝团", "办卡", "刷个")
FOLLOW = ("点点关注", "点个关注", "关注一下", "加个团", "加团", "点个赞")
ADDRESS = ("老板", "大哥", "大姐", "家人们", "老铁", "哥哥", "姐姐",
           "兄弟", "姐妹", "哥", "姐")

# 出现这些词说明小句在讲事情，即使夹着「谢谢」也不能整句当运营删掉。
CONTENT_SIGNAL = ("不同意", "不对", "凭什么", "我觉得", "因为", "所以",
                  "结果", "但是", "可是", "问题", "为什么", "怎么", "刚才",
                  "昨天", "今天", "明天", "开庭", "学员", "榜一", "直播")

CLAUSE_SPLIT = re.compile(r"[，。！？、,.!?;；:：\n]")
NICK = re.compile(r"[A-Za-z][A-Za-z0-9_\-\.]{2,}|\d{3,}")


def _num(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clauses(text):
    """按标点切小句，返回 [(text, char_start, char_end)]。"""
    out, pos = [], 0
    for part in CLAUSE_SPLIT.split(text):
        start = pos
        end = pos + len(part)
        if part.strip():
            out.append((part.strip(), start, end))
        pos = end + 1
    return out


def _clause_kind(text):
    """返回 (kind, hits)。kind: ops / mixed / content / empty。"""
    t = (text or "").strip()
    if not t:
        return "empty", []
    hits = []
    thanks = sum(t.count(x) for x in GRATITUDE)
    gift = [x for x in GIFT if x in t]
    follow = [x for x in FOLLOW if x in t]
    addr = [x for x in ADDRESS if x in t]
    nick = NICK.findall(t)
    content = [x for x in CONTENT_SIGNAL if x in t]

    if follow:
        hits.extend("follow:" + x for x in follow)
    if thanks >= 2:
        hits.append("thanks_x%d" % thanks)
    if thanks >= 1 and gift:
        hits.extend("gift:" + x for x in gift)
    if gift and nick:
        hits.append("gift_nick:" + ",".join(nick[:2]))
    if thanks >= 1 and addr:
        hits.extend("addr:" + x for x in addr)
    # 只有一句轻飘飘的「谢谢」也算运营，但只在小句很短时成立；
    # 长句里单说一次谢谢往往是在谢完继续讲事，交给 mixed 分支。
    if thanks == 1 and not (gift or addr or follow) and len(t) <= 12:
        hits.append("thanks_once")

    if not hits:
        return "content", []
    if content:
        return "mixed", hits + ["content:" + ",".join(content[:3])]
    return "ops", hits


def story_link(unit):
    """理解层已有的主线证据。没有这些证据的运营互动才算纯运营。"""
    basis = []
    if str(unit.get("thread") or "").strip():
        basis.append("thread:" + str(unit.get("thread"))[:24])
    arc = str(unit.get("arcRole") or "").strip()
    if arc in ("冲突", "反转", "结果", "高潮"):
        basis.append("arcRole:" + arc)
    if unit.get("relatedEventIds"):
        basis.append("relatedEventIds")
    if str(unit.get("parentEventId") or "").strip():
        basis.append("parentEventId")
    if str(unit.get("setupFor") or "").strip():
        basis.append("setupFor")
    return basis


def classify(unit, utterances):
    """给一个候选段打内容功能标签。

    只统计与该段时间重叠的 utterance；没有台词时返回空功能，不做猜测。
    """
    s = _num(unit.get("start"))
    e = _num(unit.get("end"))
    rows = []
    for w in utterances or []:
        ws, we = _num(w.get("start")), _num(w.get("end"))
        if we <= s + 0.001 or ws >= e - 0.001:
            continue
        rows.append(w)
    if not rows or e <= s:
        return {"schema": SCHEMA, "function": "", "opsRatio": 0.0,
                "evidence": [], "contentSpans": [], "suggestedTrim": None,
                "storyLinkBasis": story_link(unit), "reason": "没有台词"}

    total_chars = 0
    ops_chars = 0.0
    gift_seen = False
    follow_seen = False
    evidence = []
    content_rows = []
    for w in rows:
        text = str(w.get("text") or "")
        n = max(1, len(text))
        total_chars += n
        kinds = [_clause_kind(c[0]) for c in _clauses(text)] or [("content", [])]
        kinds = [k for k in kinds if k[0] != "empty"] or [("content", [])]
        if all(k == "ops" for k, _ in kinds):
            kind = "ops"
            ops_chars += n
        elif any(k == "mixed" for k, _ in kinds):
            kind = "mixed"
            ops_chars += n * 0.5
        else:
            kind = "content"
            content_rows.append(w)
        hits = [h for _, hs in kinds for h in hs]
        if any(h.startswith("gift") for h in hits):
            gift_seen = True
        if any(h.startswith("follow") for h in hits):
            follow_seen = True
        evidence.append({
            "i": w.get("i"),
            "start": round(_num(w.get("start")), 3),
            "end": round(_num(w.get("end")), 3),
            "kind": kind,
            "hits": hits[:6],
            "text": text[:80],
        })

    ratio = round(min(1.0, ops_chars / max(1, total_chars)), 3)
    if ratio >= 0.75:
        function = "gift_thanks" if gift_seen else "broadcast_ops"
    elif ratio >= 0.30:
        function = "mixed"
    else:
        function = ""

    # 混合内容里真正可保留的子区间：连续的内容句，且不短于 1.5 秒。
    spans = []
    cur = None
    for w in rows:
        ev = next((x for x in evidence if x["i"] == w.get("i")), None)
        is_content = bool(ev and ev["kind"] == "content")
        if is_content:
            if cur is None:
                cur = [_num(w.get("start")), _num(w.get("end"))]
            else:
                cur[1] = _num(w.get("end"))
        else:
            if cur and cur[1] - cur[0] >= 1.5:
                spans.append([round(cur[0], 3), round(cur[1], 3)])
            cur = None
    if cur and cur[1] - cur[0] >= 1.5:
        spans.append([round(cur[0], 3), round(cur[1], 3)])
    merged = []
    for a, b in spans:
        if merged and a - merged[-1][1] <= 0.4:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    suggested = None
    if function == "mixed" and merged:
        suggested = max(merged, key=lambda x: x[1] - x[0])

    basis = story_link(unit)
    reason = ("运营占比 %.0f%%（%s）" % (100 * ratio, function or "内容"))
    if basis:
        reason += "；主线证据：" + ",".join(basis[:2])
    return {
        "schema": SCHEMA,
        "function": function,
        "opsRatio": ratio,
        "giftSeen": gift_seen,
        "followSeen": follow_seen,
        "evidence": evidence[:40],
        "contentSpans": merged[:6],
        "suggestedTrim": suggested,
        "storyLinkBasis": basis,
        "reason": reason,
    }


def ops_only(unit):
    """纯运营、且没有主线证据。"""
    info = unit.get("ops") or {}
    return (info.get("function") in ("gift_thanks", "broadcast_ops")
            and not info.get("storyLinkBasis"))


def should_demote(unit, model_function=""):
    """程序侧的唯一拦截条件：运营占比高且没有主线证据。

    模型自己标成运营 → 直接采纳；模型标成内容但运营占比 >=75% →
    仍拦截，因为此时「精彩」只来自语气，不来自内容功能。
    """
    if not ops_only(unit):
        return False
    info = unit.get("ops") or {}
    fn = str(model_function or "")
    if fn in ("gift_thanks", "broadcast_ops"):
        return True
    return _num(info.get("opsRatio")) >= 0.75
