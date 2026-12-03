# -*- coding: utf-8 -*-
"""剪辑决策层：把 understanding.json 变成带证据的多轨剪辑方案。

职责边界（写死在这里，避免以后又混）：
  规则层：时间合法性、边界、重叠、去重、预算、排序、轨道映射。
  LLM  ：只从候选里做取舍和命名，不输出精确时间戳，不碰工程字段。

产物是 edit_decision.json，由 core.decide_apply 落到真实时间线。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
from pathlib import Path

from core import cut_contract as CC
from core import content_function as CF
from core import take_groups as TG

APP_DIR = Path(__file__).resolve().parent.parent
BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
MODEL = os.environ.get("REFCUT_DECIDE_MODEL", "ag/agnes-3.0-flash")

SCHEMA = "refcut.edit-decision/1"
PICK_SCHEMA = ('{"keep":[{"id":"u1a2b3c4d5e","role":"开场|铺垫|冲突|笑点|反转|收尾|信息",'
               '"function":"mainline|conflict|humor|reaction|setup|broadcast_ops|'
               'gift_thanks|mixed","trim":[12.3,20.5],"reason":"为什么留"}],'
               '"cut":[{"id":"u..","kind":"low_value|duplicate|'
               'context_only|filler|repeat|retake|misspeak|abandoned|broadcast_ops|other",'
               '"reason":"为什么删","replaceWith":"u.."}],'
               '"hook":"u..","ending":"u..","notes":"整体节奏说明"}')
# 第102轮：决策确定性。云端模型不保证逐字可复现（实测同一 prompt 会返回
# 不同措辞/顺序），所以把「能固定的」全部固定下来：greedy 采样、固定种子、
# 稳定 ID、规范排序、输出归一化，并且把原始响应写进决策记录，供重放比对。
DECISION_SEED = int(os.environ.get("REFCUT_DECIDE_SEED", "102"))
DECISION_TEMPERATURE = float(os.environ.get("REFCUT_DECIDE_TEMPERATURE", "0"))
DECISION_TOP_P = float(os.environ.get("REFCUT_DECIDE_TOP_P", "1"))
ORDER_POLICY = "chronological; variety/punchy: hook-first+ending-last"

# 第114轮：目标时长不再由界面凭空预设（以前 UI 写死 90 秒，没有任何一轮
# 需求要求过）。留空 = 由素材里真正有分量的内容决定：
#   · 只取价值分不低于最高分 AUTO_TARGET_REL 的候选；
#   · 累计时长最多占素材时长的 AUTO_TARGET_SHARE；
#   · 再夹到 [AUTO_TARGET_MIN, AUTO_TARGET_MAX]。
# 这是「按素材定」而不是「按 90 秒凑」，用户显式填了数字就完全按用户的。
#
# 上限取 5 分钟：长素材按比例涨会涨出十几分钟的「合集」，那不是切片。
# 这个数只当封顶用（第106/107轮真实跑 v60 时用的就是 300 秒），不是默认值；
# 内容不够就按内容走，不补。要更长直接在界面填秒数。
# 0.60：0.70 时 4 分钟素材只取到 88 秒目标，而真正够格的内容有 122 秒，
# 目标定得比内容少，成片必然超硬上限；0.60 让目标落在内容实际长度上。
AUTO_TARGET_REL = 0.60
AUTO_TARGET_SHARE = 0.50
AUTO_TARGET_MIN = 45.0
# 单片上限。这是产品约束（一个切片不是合集），不是默认值；想更长就在界面
# 里直接填秒数。可用 REFCUT_AUTO_TARGET_MAX 改，改完界面上会写清楚。
AUTO_TARGET_MAX = float(os.environ.get("REFCUT_AUTO_TARGET_MAX", "300"))

# 第106轮：决策输入快照 + 生成缓存。
# 云端模型不保证两次请求得到同一答案；能固定的是“同一输入 → 同一候选、
# 同一提示词、同一条模型响应”。所以把生成结果按输入指纹缓存：默认复用，
# 需要新想法时显式 refresh=True。重放仍然只读记录里的原始响应，不联网。
PROMPT_VERSION = "r112.1"
SNAPSHOT_VERSION = "r112.1"
CACHE_SCHEMA = "refcut.decision-cache/2"

# 这些类型/角色是叙事核心：预算与清理都不能先动它们。
CORE_TYPES = {"冲突", "现场冲突", "互怼", "争论", "反转", "笑点",
              "情绪爆发", "质疑", "嘲讽", "高潮"}
CORE_ROLES = {"冲突", "反转", "笑点", "高潮", "开场", "收尾"}

# 事件类型的基础价值（不是情绪分，是“值不值得留”的先验）
TYPE_WEIGHT = {
    "冲突": 1.00, "现场冲突": 1.00, "互怼": 0.92, "争论": 0.90,
    "反转": 0.95, "笑点": 0.90, "情绪爆发": 0.85, "质疑": 0.80,
    # 转述冲突：讲别人的冲突，不是现场发生的。比现场低，但仍是可剪内容，
    # 不能按 unknown 处理，否则整段价值被抹平、也不出花字。
    "转述冲突": 0.66,
    "嘲讽": 0.72, "调侃": 0.68, "回应": 0.58, "解释": 0.45,
    "铺垫": 0.42, "结果": 0.40, "平静": 0.20, "unknown": 0.12,
}

# 这些类型需要前因，剪掉上一段会让观众看不懂
NEEDS_CONTEXT = {"冲突", "现场冲突", "互怼", "争论", "反转", "笑点",
                 "情绪爆发", "质疑", "嘲讽", "转述冲突"}

# 这些类型值得加字幕/推拉包装
PACK_TYPES = {"冲突", "现场冲突", "互怼", "争论", "反转", "笑点",
              "情绪爆发", "质疑", "嘲讽", "调侃", "转述冲突"}

ROLE_OF_TYPE = {
    "冲突": "冲突", "现场冲突": "冲突", "互怼": "冲突", "争论": "冲突",
    "反转": "反转", "笑点": "笑点", "情绪爆发": "高潮",
    "质疑": "提出问题", "回应": "回应", "解释": "信息",
    "铺垫": "铺垫", "结果": "收尾", "调侃": "互动", "嘲讽": "互动",
    "转述冲突": "转述",
}

# 不同剪辑目标看不同的维度。这里不做“总分排序”，而是按目标调权重：
# 综艺要冲突/趣味，访谈要信息/完整，冷静要信息/叙事，爆点要趣味/冲突。
STYLE_WEIGHTS = {
    "variety": {"conflict": 0.24, "humor": 0.24, "narrative": 0.16,
                "info": 0.08, "completeness": 0.12, "person": 0.06,
                "confidence": 0.10},
    "punchy": {"conflict": 0.30, "humor": 0.30, "narrative": 0.10,
               "info": 0.04, "completeness": 0.10, "person": 0.04,
               "confidence": 0.12},
    "talk": {"conflict": 0.14, "humor": 0.12, "narrative": 0.18,
             "info": 0.24, "completeness": 0.16, "person": 0.06,
             "confidence": 0.10},
    "calm": {"conflict": 0.08, "humor": 0.08, "narrative": 0.22,
             "info": 0.28, "completeness": 0.18, "person": 0.06,
             "confidence": 0.10},
}


def _understanding():
    try:
        from core import understanding as U
    except Exception:  # noqa: BLE001
        import understanding as U
    return U


def _llmjson():
    try:
        from core import llmjson as L
    except Exception:  # noqa: BLE001
        import llmjson as L
    return L


def resolve_source(path):
    """理解结果里的路径可能是相对路径 / 已移动。按仓库根和常见根兜底。"""
    p = Path(str(path or ""))
    if p.is_file():
        return str(p)
    cands = [APP_DIR / p, APP_DIR.parent / p, Path.cwd() / p]
    for c in cands:
        try:
            if c.is_file():
                return str(c)
        except Exception:  # noqa: BLE001
            pass
    return ""


def _num(v, default=0.0):
    try:
        return float(v)
    except Exception:  # noqa: BLE001
        return float(default)


def _clean(s):
    return re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】]+", "", str(s or ""))


def _bigrams(s):
    s = _clean(s)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def _dur(u):
    return max(0.0, _num(u.get("end")) - _num(u.get("start")))


def _type_of(e):
    t = str(e.get("type") or "unknown")
    return t if t in TYPE_WEIGHT else "unknown"


def _valid_events(u, duration):
    out, bad = [], []
    for e in (u.get("events") or []):
        s, t = _num(e.get("start"), -1), _num(e.get("end"), -1)
        if s < 0 or t <= s or s >= duration:
            bad.append({"eventId": e.get("id"), "why": "时间越界或非法", "start": s, "end": t})
            continue
        if t > duration + 0.5:
            bad.append({"eventId": e.get("id"), "why": "结束时间超出素材", "start": s, "end": t})
            t = duration
        out.append(dict(e, start=round(s, 3), end=round(t, 3)))
    return out, bad


def _thread_map(u):
    """thread.events 里放的多半是事件序号（1/3/7）或事件 id。两种都认。"""
    by_num, by_id = {}, {}
    for i, e in enumerate(u.get("events") or [], 1):
        by_num[str(i)] = e.get("id")
        by_id[str(e.get("id"))] = e.get("id")
    out = {}
    for th in (u.get("threads") or []):
        ids = []
        for x in (th.get("events") or []):
            key = str(x)
            eid = by_num.get(key) or by_id.get(key)
            if eid:
                ids.append(eid)
        for eid in ids:
            out[eid] = th.get("topic") or ""
    return out


def _thread_sequences(u):
    """把 threads[].events 解析成按叙事顺序的 eventId 列表。"""
    by_num, by_id = {}, {}
    for i, e in enumerate(u.get("events") or [], 1):
        by_num[str(i)] = str(e.get("id"))
        by_id[str(e.get("id"))] = str(e.get("id"))
    out = []
    for th in (u.get("threads") or []):
        ids = []
        for x in (th.get("events") or []):
            key = str(x)
            eid = by_num.get(key) or by_id.get(key)
            if eid and eid not in ids:
                ids.append(eid)
        if len(ids) >= 2:
            out.append({
                "topic": str(th.get("topic") or ""),
                "eventIds": ids,
                "arc": [str(x) for x in (th.get("arc") or [])],
            })
    return out


def _attach_links(units, u):
    """把事件线（threads）真正接进候选，而不是只留一个话题字符串。

    第105轮：决策层以前只拿到 `thread` 这个词，看不到“谁回应谁”。
    这里补 prev/next，并把「冲突/反转/结果」需要的铺垫段标成 requires，
    后续由 build() 做前置保护，避免只留孤立的一句话。
    """
    by_event = {}
    for unit in units:
        for eid in unit.get("eventIds") or [unit.get("eventId")]:
            by_event.setdefault(str(eid), unit)
    for seq in _thread_sequences(u):
        rows = []
        for eid in seq["eventIds"]:
            unit = by_event.get(eid)
            if unit and unit not in rows:
                rows.append(unit)
        for i, unit in enumerate(rows):
            unit["thread"] = unit.get("thread") or seq["topic"]
            unit["threadTopic"] = seq["topic"]
            unit["threadIndex"] = i
            unit["threadSize"] = len(rows)
            if i > 0:
                unit["prevUnitId"] = rows[i - 1]["unitId"]
                unit["prevType"] = rows[i - 1].get("type") or ""
            if i + 1 < len(rows):
                unit["nextUnitId"] = rows[i + 1]["unitId"]
                unit["nextType"] = rows[i + 1].get("type") or ""
        for i, unit in enumerate(rows):
            role = unit.get("arcRole") or ""
            if role not in ("冲突", "反转", "结果", "高潮"):
                continue
            setup = None
            for prev in reversed(rows[:i]):
                if prev.get("arcRole") in ("铺垫", "提出问题"):
                    setup = prev
                    break
            if not setup:
                continue
            if float(unit.get("start") or 0) - float(setup.get("end") or 0) > 180:
                continue
            unit["requires"] = [setup["unitId"]]
            unit["requiresReason"] = "叙事前置：%s" % (
                setup.get("arcRole") or "铺垫")
        # 第106轮：把“提问→回应 / 铺垫→笑点/反转 / 冲突升级”写成显式
        # 关系。只认相邻且 120 秒内的强关系，不把所有邻居都标成必须保留。
        for i in range(1, len(rows)):
            prev, cur = rows[i - 1], rows[i]
            if float(cur.get("start") or 0) - float(prev.get("end") or 0) > 120:
                continue
            ptype = str(prev.get("type") or "")
            ctype = str(cur.get("type") or "")
            prole = str(prev.get("arcRole") or "")
            crole = str(cur.get("arcRole") or "")
            relation = ""
            if ((ptype in ("质疑", "提问") or prole == "提出问题")
                    and (ctype in ("回应", "解释", "互怼", "争论", "冲突")
                         or crole in ("回应", "冲突", "结果"))):
                relation = "question_answer"
            elif (prole in ("铺垫", "提出问题")
                  and crole in ("冲突", "反转", "结果", "高潮")):
                relation = "setup_payoff"
            elif (ptype in ("冲突", "现场冲突", "互怼", "争论")
                  and ctype in ("冲突", "现场冲突", "互怼", "争论", "情绪爆发")):
                relation = "escalation"
            if not relation:
                continue
            cur.setdefault("prevRelation", relation)
            cur.setdefault("prevRelationFrom", prev["unitId"])
            prev.setdefault("setupFor", [])
            if cur["unitId"] not in prev["setupFor"]:
                prev["setupFor"].append(cur["unitId"])
            if not cur.get("requires"):
                cur["requires"] = [prev["unitId"]]
                cur["requiresReason"] = {
                    "question_answer": "叙事前置：提问/质疑",
                    "setup_payoff": "叙事前置：铺垫/笑点反转",
                    "escalation": "叙事前置：冲突升级",
                }[relation]
    return units


def _snap(s, t, utterances, duration):
    """把事件边界贴到句首/句尾，避免把一句话剪断。"""
    if not utterances:
        return max(0.0, min(s, duration)), max(0.0, min(t, duration))
    best_s, best_sd = None, 9.9
    best_e, best_ed = None, 9.9
    for w in utterances:
        ws, we = _num(w.get("start")), _num(w.get("end"))
        ds = abs(ws - s)
        de = abs(we - t)
        if ds < best_sd and ds <= 1.5:
            best_s, best_sd = ws, ds
        if de < best_ed and de <= 1.5:
            best_e, best_ed = we, de
    if best_s is not None:
        s = best_s
    if best_e is not None:
        t = best_e
    # 事件落在句中时，至少扩到完整句
    for w in utterances:
        ws, we = _num(w.get("start")), _num(w.get("end"))
        if ws <= s < we:
            s = ws
        if ws < t <= we:
            t = we
    if t - s < 1.2:
        t = min(duration, s + 1.2)
    return round(max(0.0, s), 3), round(max(0.0, min(t, duration)), 3)


def _unit_id(gid, start, end):
    """内容派生的稳定 ID：同一条事件在任何一次运行里都拿到同一个编号。"""
    raw = "%s|%.3f|%.3f" % (gid, float(start), float(end))
    return "u" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _units(u, duration):
    """按 groupId 合并同一实际事件，贴句界，再拆超长段。"""
    events, bad = _valid_events(u, duration)
    threads = _thread_map(u)
    groups = {}
    for e in events:
        gid = str(e.get("groupId") or e.get("id") or ("e%d" % len(groups)))
        groups.setdefault(gid, []).append(e)

    utterances = u.get("utterances") or []
    units, seen = [], set()
    # 同一个 group 里也可能有先后两拍（中间隔着别的对话）。
    # 以前直接取 min/max 会把中间的空档一起剪进去；这里按 2 秒间隔切簇。
    clusters = []
    for gid, evs in groups.items():
        ordered = sorted(evs, key=lambda e: (_num(e["start"]), _num(e["end"])))
        cur = []
        for e in ordered:
            if cur and _num(e["start"]) - max(_num(x["end"]) for x in cur) > 2.0:
                clusters.append((gid, cur))
                cur = []
            cur.append(e)
        if cur:
            clusters.append((gid, cur))
    for gid, evs in clusters:
        s = min(_num(e["start"]) for e in evs)
        t = max(_num(e["end"]) for e in evs)
        s, t = _snap(s, t, utterances, duration)
        if t - s < 0.8:
            continue
        primary = max(evs, key=lambda e: (
            TYPE_WEIGHT.get(_type_of(e), 0.2), _num(e.get("confidence"), 0)))
        types = []
        for e in evs:
            ty = _type_of(e)
            if ty not in types:
                types.append(ty)
        quotes, visual, persons, eids = [], [], [], []
        for e in evs:
            eids.append(str(e.get("id")))
            for q in (e.get("quotes") or []):
                q = str(q).strip()
                if q and q not in quotes:
                    quotes.append(q)
            for v in (e.get("emotionEvidenceVisual") or e.get("visual") or []):
                v = str(v).strip()
                if v and v not in visual:
                    visual.append(v)
            for p in (e.get("personIds") or []):
                if p not in persons:
                    persons.append(p)
        value = {}
        for key in ("completeness", "conflict", "humor", "info",
                    "narrative", "person", "contextDependency"):
            value[key] = round(max(
                [_num((e.get("value") or {}).get(key)) for e in evs] or [0.0]), 3)
        sources = sorted({str(s) for e in evs
                          for s in ((e.get("value") or {}).get("evidenceSources") or [])})
        value["evidenceSources"] = sources
        stage = "recall" if all(e.get("stage") == "recall" for e in evs) else "window"
        key = (round(s, 2), round(t, 2), tuple(eids))
        if key in seen:
            continue
        seen.add(key)
        row = {
            # 稳定 ID：由 (groupId, start, end) 决定，不随扫描顺序变化。
            # 以前用 "u%d" % len(units)，并发/重跑时同一条事件可能拿到不同编号，
            # 模型输出就无法和上一次对齐，重放也无从比对。
            "unitId": _unit_id(gid, s, t),
            "eventId": str(primary.get("id")),
            "eventIds": list(dict.fromkeys(eids)),
            "groupId": gid,
            "types": types,
            "type": _type_of(primary) if evs else "unknown",
            "start": s,
            "end": t,
            "summary": str(primary.get("summary") or "").strip(),
            "quotes": quotes[:4],
            "visual": visual[:2],
            "personIds": persons[:6],
            "who": [str(x) for x in (primary.get("who") or []) if x][:4],
            "confidence": round(max(_num(e.get("confidence"), 0.5) for e in evs), 2),
            "emotionType": str(primary.get("emotionType") or "unknown"),
            "emotionIntensity": round(max(_num(e.get("emotionIntensity"), 0.0) for e in evs), 2),
            "whoConfidence": round(max(_num(e.get("whoConfidence"), 0.0) for e in evs), 2),
            "needsContext": any(bool(e.get("needsContext")) for e in evs),
            "thread": next((threads.get(x, "") for x in eids if threads.get(x)), ""),
            "typeRaw": primary.get("typeRaw") or primary.get("type") or "",
            "value": value,
            "arcRole": primary.get("arcRole") or "",
            "parentEventId": str(primary.get("parentEventId") or ""),
            "threadTopic": primary.get("threadTopic") or "",
            "stage": stage,
            "recallConfirmed": any(bool(e.get("recallConfirmed")) for e in evs),
            "crossWindowMerged": any(bool(e.get("crossWindowMerged")) for e in evs),
            "lowConfidence": max(_num(e.get("confidence"), 0) for e in evs) < 0.5,
        }
        # 第112轮：内容功能（直播运营 / 主线）与候选一起生成，
        # 让模型在取舍时看得到「这段在直播里干什么」，而不是只看情绪分。
        row["ops"] = CF.classify(row, utterances)
        units.append(row)

    # 超长事件按句界拆开，保留同一 eventId（后续 segment 标 split）
    out = []
    for unit in units:
        # 60 秒以内整段保留：一个 45 秒的冲突事件被裁成两半，观众反而看不懂。
        if unit["end"] - unit["start"] <= 60 or not utterances:
            out.append(unit)
            continue
        cuts = [unit["start"]]
        for w in utterances:
            ws, we = _num(w.get("start")), _num(w.get("end"))
            if ws <= cuts[-1]:
                continue
            # 只在本事件范围内找切点。以前没这道闸，迭代会一路吃到素材末尾，
            # 把一段 48 秒的事件拆出 7 段跨到 219 秒——纯粹的越界。
            if ws >= unit["end"]:
                break
            if ws - cuts[-1] >= 25:
                cuts.append(ws)
        if unit["end"] - cuts[-1] > 0.5:
            cuts.append(unit["end"])
        cuts = sorted(set(round(x, 3) for x in cuts))
        for i in range(len(cuts) - 1):
            a, b = cuts[i], cuts[i + 1]
            if b - a < 2:
                continue
            d = dict(unit)
            d.update({"unitId": _unit_id(unit["groupId"], a, b),
                      "start": round(a, 3), "end": round(b, 3),
                      "splitIndex": i, "splitCount": len(cuts) - 1})
            # 拆分后的每一段必须按自己的区间重新统计运营占比，
            # 否则 66 秒整段的统计会被 27 秒的碎片继承。
            d["ops"] = CF.classify(d, utterances)
            out.append(d)
    # 第102轮：候选顺序不能取决于 events[] 的排列或 group 的插入顺序。
    # 一律按原片时序排，同一时刻用 unitId（内容派生）兜底，保证任何一次
    # 运行的候选表逐行一致 —— 排序不稳，模型看到的上下文就不一样。
    out.sort(key=lambda x: (round(float(x["start"]), 3),
                            round(float(x["end"]), 3),
                            x["unitId"]))
    _attach_links(out, u)
    return out, bad


def _score(unit, selected_units, style="variety"):
    """按剪辑目标给事件打分：分维度加权，不再是一个固定公式。

    事件理解层只提供 dims（冲突/趣味/信息/叙事/完整度…），
    这里才决定“这次要剪什么”。所以同一份素材换 style 会得到不同方案，
    而不是把某个总分硬套到所有目标上。
    """
    ty = unit["type"]
    val = unit.get("value") or {}
    w = STYLE_WEIGHTS.get(style) or STYLE_WEIGHTS["variety"]
    base = 0.0
    for key, weight in w.items():
        if key == "confidence":
            dim = float(unit.get("confidence") or 0)
        else:
            dim = float(val.get(key) or 0)
        base += weight * max(0.0, min(1.0, dim))
    # 类型先验只做小幅修正，不能压过真实证据
    base += (float(TYPE_WEIGHT.get(ty, 0.25)) - 0.5) * 0.12
    base += min(len(unit.get("quotes") or []), 3) * 0.012
    base += 0.02 if unit.get("thread") else 0.0
    base += 0.015 if unit.get("arcRole") in ("铺垫", "反转", "结果") else 0.0
    if unit.get("needsContext"):
        base += 0.01
    if unit.get("stage") == "recall" and not unit.get("recallConfirmed"):
        base -= 0.03
    if unit.get("lowConfidence"):
        base -= 0.02
    if unit.get("splitIndex", 0) > 0:
        base -= 0.05
    grams = _bigrams(" ".join(unit.get("quotes") or []) or unit.get("summary"))
    dup = 0.0
    for other in selected_units:
        dup = max(dup, _jaccard(grams, other.get("_grams") or set()))
    unit["_grams"] = grams
    return round(max(0.0, min(1.0, base - dup * 0.18)), 4)


def _post(prompt, timeout=180, temperature=None, seed=None):
    """一次 chat/completions 调用，返回带元信息的 dict（不再只返回字符串）。

    第102轮把采样参数固定下来（greedy + 固定 seed），并把模型名、用量、
    耗时一起返回，决策记录里要能复现“当时到底请求了什么”。
    """
    temperature = DECISION_TEMPERATURE if temperature is None else temperature
    seed = DECISION_SEED if seed is None else seed
    body = {"model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False, "max_tokens": 4000,
            "temperature": temperature, "top_p": DECISION_TOP_P, "seed": seed}
    params = {"temperature": temperature, "top_p": DECISION_TOP_P,
              "seed": seed, "max_tokens": 4000, "model": MODEL}
    t0 = time.time()
    try:
        req = urllib.request.Request(
            BASE + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "text": "",
                "error": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
                "model": MODEL, "usage": {}, "params": params,
                "seconds": round(time.time() - t0, 2)}
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return {"ok": True, "text": content, "error": "",
            "model": data.get("model") or MODEL,
            "usage": data.get("usage") or {}, "params": params,
            "seconds": round(time.time() - t0, 2)}


def _parse_json(text):
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(s[i:j + 1])
    except Exception:  # noqa: BLE001
        try:
            return json.loads(re.sub(r",\s*([\]}])", r"\1", s[i:j + 1]))
        except Exception:  # noqa: BLE001
            return None


ROLE_SET = ("开场", "铺垫", "冲突", "笑点", "反转", "收尾", "信息", "高潮",
            "结果", "其他")

# 第112轮：模型对每个保留候选必须说明的内容功能。
CONTENT_FUNCTIONS = ("mainline", "conflict", "humor", "reaction", "setup",
                     "broadcast_ops", "gift_thanks", "mixed")


def _resolve_id(raw, units):
    """把模型给的 id 归一成真实 unitId。

    实测同一 prompt 会返回三种写法：'u1a2b3c'、数字下标 [0,3]、带空格的字符串。
    这里统一解析并记录用了哪种映射，避免“同一份素材两次跑出不同方案”里有
    一半其实是解析差异。
    """
    s = str(raw or "").strip().strip('"\'')
    if not s:
        return "", ""
    known = [u["unitId"] for u in units]
    if s in known:
        return s, "exact"
    if re.fullmatch(r"\d+", s):
        i = int(s)
        if 0 <= i < len(units):
            return known[i], "index0"
        if 1 <= i <= len(units):
            return known[i - 1], "index1"
    return "", ""


def _canonicalize_pick(data, units):
    """先把模型可能给出的 index / 别名 id 解析成真实 unitId。"""
    rows = (data.get("keep") or data.get("ids") or data.get("picks")
            or data.get("selected") or [])
    keep, modes = [], set()
    for row in rows:
        if isinstance(row, dict):
            uid_raw = row.get("id") or row.get("unitId") or row.get("u")
            role = str(row.get("role") or "")[:12]
            reason = str(row.get("reason") or "")[:200]
        else:
            uid_raw, role, reason = row, "", ""
        uid, mode = _resolve_id(uid_raw, units)
        if mode:
            modes.add(mode)
        if not uid or uid in [k["id"] for k in keep]:
            continue
        keep.append({"id": uid,
                     "role": role if role in ROLE_SET else "",
                     "function": (str(row.get("function") or "").strip()[:20]
                                  if isinstance(row, dict) else ""),
                     "trim": (row.get("trim") if isinstance(row, dict) else None),
                     "reason": reason})
    cuts = []
    for row in (data.get("cut") or data.get("drop") or []):
        uid_raw = (row or {}).get("id") if isinstance(row, dict) else row
        uid, mode = _resolve_id(uid_raw, units)
        if mode:
            modes.add(mode)
        if uid:
            cuts.append({"id": uid,
                         "kind": str((row or {}).get("kind") or ""
                                     if isinstance(row, dict) else ""),
                         "replaceWith": str((row or {}).get("replaceWith") or ""
                                            if isinstance(row, dict) else ""),
                         "reason": str((row or {}).get("reason")
                                       if isinstance(row, dict) else "")[:160]})
    hook, hmode = _resolve_id(data.get("hook"), units)
    ending, emode = _resolve_id(data.get("ending"), units)
    for m in (hmode, emode):
        if m:
            modes.add(m)
    return ({"keep": keep, "cut": cuts, "hook": hook, "ending": ending,
             "notes": str(data.get("notes") or "")[:400]},
            ",".join(sorted(modes)) or "exact")


def _normalize_pick(data, units, strict=False):
    """模型输出的确定性归一化 + 第104轮全量取舍契约。

    契约来自剪映 11.8 客户端技能源码（见 core/cut_contract.py 头注）：
    每个候选必须被明确 keep/cut 一次；cut 带分类；替代版本必须指向
    同一批里已保留的候选。strict=False 用于旧决策重放。
    """
    canon, mapping = _canonicalize_pick(data, units)
    out = CC.normalize(canon, units, strict=strict)
    out["idMapping"] = mapping
    return out


def _missing_ids(picked, units):
    """候选里还没有被模型明确 keep/cut 的 unitId。

    第107轮：漏答不是取舍。必须单独识别，交给补齐请求，不能混进
    “未覆盖”后直接由补足规则代替模型判断。
    """
    have = set()
    for row in (picked or {}).get("keep") or []:
        uid = str((row or {}).get("id") or "")
        if uid:
            have.add(uid)
    for row in (picked or {}).get("cut") or []:
        uid = str((row or {}).get("id") or "")
        if uid:
            have.add(uid)
    return [u["unitId"] for u in units if u["unitId"] not in have]


def _thread_brief(units, include_ids=True):
    """给模型一条事件线，避免它只看到单段候选就做取舍。

    include_ids=False 用于分块时的「全片事件线」：只给时间和角色，
    不给 unitId。第105轮实测，事件线里夹带其他块的 id 时，模型会
    跨块引用它们，导致 keep 的 id 全部越界、整块被丢弃。
    """
    by_thread = {}
    for u in units:
        topic = str(u.get("thread") or "").strip()
        if topic:
            by_thread.setdefault(topic, []).append(u)
    lines = []
    for topic, rows in sorted(by_thread.items(),
                              key=lambda kv: min(float(x.get("start") or 0)
                                                 for x in kv[1])):
        if len(rows) < 2:
            continue
        ordered = sorted(rows, key=lambda y: float(y.get("start") or 0))
        if include_ids:
            seq = " -> ".join(
                "%s(%s/%s)" % (x["unitId"], x.get("arcRole") or "-",
                               x.get("type") or "-") for x in ordered)
        else:
            seq = " -> ".join(
                "%02d:%02d %s/%s" % (int(float(x.get("start") or 0)) // 60,
                                     int(float(x.get("start") or 0)) % 60,
                                     x.get("arcRole") or "-",
                                     x.get("type") or "-")
                for x in ordered)
        lines.append("话题：%s\n  %s" % (topic[:90], seq))
    return "\n".join(lines)


def _annotate_tiers(units, hook_id="", ending_id="", role_map=None):
    """给候选标上下文层级：core / setup / context / optional。

    这不是替代模型判断，而是给预算和清理一条“先动谁”的硬边界：
    冲突、反转、笑点、高潮以及它们明确 requires 的铺垫是 core/setup；
    只有话题相关、没有叙事依赖的才是可压缩 context。
    """
    role_map = role_map or {}
    core = set()
    for u in units:
        uid = u["unitId"]
        role = (role_map.get(u.get("baseUnitId") or uid) or {}).get("role") or ""
        if (u.get("type") in CORE_TYPES or role in CORE_ROLES
                or uid in (hook_id, ending_id)
                or str(u.get("arcRole") or "") in ("冲突", "反转", "高潮", "结果")):
            core.add(uid)
    setup = set()
    for u in units:
        if u["unitId"] in core:
            for rid in (u.get("requires") or []):
                if any(x["unitId"] == rid for x in units):
                    setup.add(rid)
    for u in units:
        uid = u["unitId"]
        if uid in setup:
            tier, why = "setup", "后文叙事前置"
        elif uid in core:
            tier, why = "core", "冲突/反转/笑点/高潮"
        elif u.get("thread") or u.get("needsContext"):
            tier, why = "context", "同话题上下文"
        else:
            tier, why = "optional", "独立候选"
        u["contextTier"] = tier
        u["contextTierReason"] = why
        u["narrativeCore"] = tier in ("core", "setup")
    return units


def _candidate_line(u):
    quotes = " / ".join((u.get("quotes") or [])[:2])[:120]
    v = u.get("value") or {}
    bits = [
        u["unitId"], u["type"], "%.1f-%.1fs" % (u["start"], u["end"]),
        "重要度%.2f" % u["importance"],
        "冲突%.2f 趣味%.2f 信息%.2f 完整%.2f" % (
            float(v.get("conflict") or 0), float(v.get("humor") or 0),
            float(v.get("info") or 0), float(v.get("completeness") or 0)),
    ]
    if u.get("who") or u.get("personIds"):
        bits.append("人物=" + ",".join(
            [str(x) for x in (u.get("who") or [])[:2]]
            + [str(x) for x in (u.get("personIds") or [])[:2]]))
    if u.get("emotionType") and u.get("emotionType") != "unknown":
        bits.append("情绪=%s%.1f" % (u["emotionType"],
                                    float(u.get("emotionIntensity") or 0)))
    if u.get("arcRole"):
        bits.append("叙事=" + str(u["arcRole"]))
    if u.get("thread"):
        bits.append("话题=" + str(u["thread"])[:36])
    if u.get("prevUnitId"):
        bits.append("前=%s(%s)" % (u["prevUnitId"], u.get("prevType") or "-"))
    if u.get("nextUnitId"):
        bits.append("后=%s(%s)" % (u["nextUnitId"], u.get("nextType") or "-"))
    if u.get("requires"):
        bits.append("需前置=" + ",".join(u["requires"]))
    if u.get("takeGroupId"):
        bits.append("take组=%s/%s" % (u["takeGroupId"],
                                      u.get("takeGroupRole") or ""))
    if u.get("contextTier"):
        bits.append("层级=" + str(u["contextTier"]))
    if u.get("prevRelation"):
        bits.append("承接=" + str(u["prevRelation"]))
    ops = u.get("ops") or {}
    if ops.get("function"):
        bits.append("功能=%s(%.0f%%)" % (
            ops["function"], 100 * float(ops.get("opsRatio") or 0)))
    if ops.get("storyLinkBasis"):
        bits.append("主线证据=" + ",".join(
            str(x) for x in (ops.get("storyLinkBasis") or [])[:2]))
    if ops.get("suggestedTrim"):
        trim = ops["suggestedTrim"]
        bits.append("可裁到=%.1f-%.1fs" % (float(trim[0]), float(trim[1])))
    bits.append((u.get("summary") or "")[:110])
    if quotes:
        bits.append(quotes)
    return " | ".join(bits)


def _pick_prompt(units, target, style, extra, label="", ctx_before="",
                 ctx_after="", global_brief=""):
    """构造一次取舍请求。抽出来是为了缓存能校验提示词指纹。"""
    lines = [_candidate_line(u) for u in units]
    prompt = (
        "你是直播/综艺切片剪辑师。目标成片 " + str(int(target))
        + " 秒，风格：" + str(style) + "。\n"
        "下面是已经理解过的事件候选（id | 类型 | 原片时间 | 重要度 | 多维分 | "
        "人物/情绪/叙事/前后文/层级 | 摘要 | 原话）。\n"
        "请只从候选里选，输出 JSON，不要解释、不要 markdown：\n"
        '{"keep":[{"id":"u1","role":"开场|铺垫|冲突|笑点|反转|收尾|信息","reason":"为什么留"}],'
        '"cut":[{"id":"u3","reason":"为什么删"}],'
        '"hook":"u1","ending":"u5","notes":"整体节奏说明"}\n'
        "规则：\n"
        "- 不许改时间，时间由程序算；你只给 id 和顺序。\n"
        "- 只负责选哪些；播放顺序由程序按原片时序 + hook/ending 排，不用你排序。\n"
        "- 必须对每个候选 id 恰好给一次决定：保留写进 keep，删除写进 cut；"
        "禁止遗漏、重复，或把同一个 id 同时写进两边。\n"
        "- 每条 cut 必须带 kind：low_value（低价值）/ duplicate（同义重复）/ "
        "context_only（只作上下文）/ filler（水词废话）/ repeat（重复录制）/ "
        "retake（重录）/ misspeak（口误）/ abandoned（说到一半放弃）/ "
        "broadcast_ops（直播运营互动）/ other。\n"
        "- 取舍前先判断这段在直播里承担什么功能，而不是只看它精不精彩：\n"
        "  推进主线 / 制造冲突 / 产生笑点 / 人物反应 / 必要铺垫 = 内容；\n"
        "  感谢礼物、念送礼昵称、重复谢谢、欢迎问候、求关注、机械互动 = 直播运营。\n"
        "- 直播运营默认不剪进成片。只有满足下面任一条才可保留，并在 reason 里"
        "写清楚它改变了什么：礼物引发冲突/笑点/反转；围绕礼物发生有内容的讨论；"
        "互动改变了主线走向。\n"
        "- 候选里的「功能=」是程序按整段话统计的运营信号（百分比），只是证据，"
        "不是判决。你可以推翻它，但必须在 reason 里给出剧情理由；"
        "没有剧情理由的「氛围好、互动自然」不算理由。\n"
        "- keep 每行必须带 function：mainline / conflict / humor / reaction / "
        "setup / broadcast_ops / gift_thanks / mixed。\n"
        "- 混合内容（前半句感谢、后半句讲正事）不要整段删：用 "
        "trim:[开始秒,结束秒] 只保留有效子区间，边界必须在候选时间范围内；"
        "没有把握给出安全边界时保留整段，并在 reason 里说明。\n"
        "- kind 为 repeat/retake/misspeak 时，cut 必须带 replaceWith，"
        "指向同一批候选中已经保留的 id；替代版本不能是另一个被删的 id。\n"
        "- 删除的理由要写具体，不能只写“不重要”。\n"
        "- 必须保留冲突/反转/笑点的前因，不许只留情绪最高的一句。\n"
        "- 先看「话题/承接/层级」：提问→回应、铺垫→笑点、铺垫→反转、"
        "冲突升级是同一件叙事；保留后文时必须保留它的前置。\n"
        "- 层级=setup 是后文的必要铺垫，不要单独删；层级=context 只在"
        "它确实帮助理解时保留，不要把所有同话题内容都当上下文塞进来。\n"
        "- 候选里的「前置」是同一话题里更早的铺垫/提问；如果保留后文，"
        "必须同时保留它需要的前置，否则观众看不懂。\n"
        "- 标了「需前置」的候选，保留它时前置必须一起保留；程序也会补，"
        "但你主动选能保证节奏。\n"
        "- 「前后」「话题」「人物」「情绪」是理解层给的上下文，不是让你改写；"
        "只在取舍时用。\n"
        "- 同一件事的重复描述只留一次。\n"
        "- 优先组织完整的小叙事：提出→升级→爆发/反转→结果；不要只留"
        "单独一句最炸的台词，也不要为了覆盖率留纯废话。\n"
        "- 候选足够时，keep 总时长必须 ≥ 目标的 85%；不够算漏选。\n"
        "- 总时长尽量接近目标，允许 ±15%。\n"
        "- keep 必须按优先级从高到低排列：越靠前越值得留。\n"
        "  预算不够时程序会从列表末尾开始裁，别把最好的内容放在最后。\n"
        "- 硬约束：keep 的时长相加不能超过 " + str(int(target * 1.15))
        + " 秒（目标的 1.15 倍）。"
        "超了必须自己写进 cut 删够——程序只会在超预算时按最小超额丢弃，"
        "它不知道哪段最精彩，可能正好丢掉你最想留的段落。\n"
        "- 拿不准的可以不选，但 keep 不能为空。\n"
    )
    # 分块时用全片事件线（global_brief）；单块时用本批事件线，保持原提示词不变。
    brief = global_brief or _thread_brief(units)
    if brief:
        prompt += "全片事件线（按叙事顺序，供理解前因后果）：\n" + brief + "\n"
    if ctx_before:
        prompt += "本段之前（只读，不要选）：\n" + ctx_before + "\n"
    if ctx_after:
        prompt += "本段之后（只读，不要选）：\n" + ctx_after + "\n"
    prompt += "候选：\n" + "\n".join(lines)
    if label:
        prompt += ("\n本次候选只是全片的一段：%s。"
                   "只从本段选，不要假设别段内容。" % label)
    if extra:
        prompt += "\n用户额外要求：" + str(extra)[:400]
    return prompt


def _llm_pick_once(units, target, style, extra, on_event, label="",
                   key="single", sink=None, replay=None, log_path="",
                   strict=False, ctx_before="", ctx_after="",
                   global_brief="", verify_prompt=False,
                   fill_note="", allow_empty_keep=False):
    """LLM 只做取舍：给它候选 id，不让它算时间。

    sink          : 收集每次调用的原始响应/参数/归一化结果（决策记录用）
    replay        : {key: call} —— 重放时直接用记录里的原始响应，不再请求模型
    verify_prompt : 缓存复用前校验提示词指纹；显式重放不校验（要复现旧响应）
    """
    prompt = _pick_prompt(units, target, style, extra, label=label,
                          ctx_before=ctx_before, ctx_after=ctx_after,
                          global_brief=global_brief)
    if fill_note:
        prompt += "\n" + fill_note
    on_event("让模型做取舍（%d 个候选，目标 %d 秒）…" % (len(units), target))
    rec = {"key": key, "label": label, "candidates": len(units),
           "target": target, "promptSha1":
               hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:16],
           "promptChars": len(prompt)}
    use_replay = replay is not None and key in replay
    item = (replay or {}).get(key) or {}
    if use_replay and verify_prompt:
        # 缓存只有在候选和提示词都完全一致时才能复用；否则会拿旧响应
        # 去解释新候选，表现为“ID 突然全越界”。显式重放不走这道闸。
        if (item.get("promptSha1") and
                item.get("promptSha1") != rec["promptSha1"]):
            use_replay = False
            rec["replayRejected"] = "prompt_sha_mismatch"
        elif int(item.get("candidates") or -1) != len(units):
            use_replay = False
            rec["replayRejected"] = "candidate_count_mismatch"
    if use_replay:
        raw = item.get("raw") or ""
        rec.update({"replayed": True, "model": item.get("model"),
                    "usage": item.get("usage") or {},
                    "params": item.get("params") or {},
                    "seconds": item.get("seconds")})
        ok = True
    else:
        if replay is not None:
            # 离线重放必须自包含：记录里没有这一块就明确失败，
            # 绝不能静默联网补一次，否则“重放不请求模型”就是假的。
            return None, "replay 缺少调用记录：%s" % key
        r = _post(prompt)
        ok = bool(r.get("ok"))
        raw = r.get("text") or ""
        rec.update({"replayed": False, "model": r.get("model"),
                    "usage": r.get("usage") or {},
                    "params": r.get("params") or {},
                    "seconds": r.get("seconds"),
                    "error": r.get("error") or ""})
    rec["raw"] = raw
    rec["rawSha1"] = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    # 第103轮：坏 JSON 不再靠人工重跑。结构化校验 → 一次只修格式的修复
    # 请求 → 仍失败就走规则降级；原始响应按 sha256 留档（llm_incidents.jsonl）。
    LJ = _llmjson()
    ids = [u["unitId"] for u in units]
    use_strict = bool(strict and replay is None)

    def _validate(o):
        # 结构校验只负责「能不能安全消费」：id 合法、keep 非空、角色白名单。
        # 第104轮的全量取舍契约是审计层，不是解析门槛：模型漏掉一个候选
        # 属于取舍质量问题，应该如实记进 contract.errors 并让未覆盖候选
        # 继续参与补足；如果把它塞进解析校验，一次漏选就会触发「只修格式」
        # 的修复请求（修不好），最后整块候选被丢弃，等于静默降级。
        # 第105轮实测：分块时模型会从「全片事件线」里挑到本块以外的 id。
        # 这些 id 对当前块只是越界引用，安全做法是丢弃后继续消费本块，
        # 不能因为 3 个越界 id 把整块 60 个候选判失败（会丢 25 分钟内容）。
        canon, _ = _canonicalize_pick(o, units)
        errs = LJ.validate_pick(canon, ids, ROLE_SET)
        if allow_empty_keep:
            # 第107轮实测：补齐请求里模型可能把缺失候选全部判 cut，
            # 返回 {"keep": [], "cut": [...]}。这是有效决定，不是格式错误；
            # 若继续按 keep_empty 判失败，会把它当成“漏答”丢掉。
            errs = [e for e in errs if e != "keep_empty"]
        return errs

    info = LJ.ensure(
        raw,
        lambda p, timeout=90: _post(p, timeout=timeout),
        kind="decide", schema=PICK_SCHEMA,
        validator=_validate,
        log_path=log_path, label=key or label or "single",
        allow_repair=(replay is None))
    # 格式修复后的文本才是可直接消费的响应；缓存/重放必须存这一版，
    # 否则重放时 allow_repair=False 会解析失败，同一响应重放出不同方案。
    if info.get("status") == "repaired" and info.get("repairedText"):
        rec["rawOriginal"] = rec.get("raw")
        rec["rawOriginalSha1"] = rec.get("rawSha1")
        rec["raw"] = info["repairedText"]
        rec["rawSha1"] = hashlib.sha1(
            rec["raw"].encode("utf-8")).hexdigest()[:16]
        rec["repairedRaw"] = True
    data = info.get("obj") if ok else None
    rec["parsed"] = bool(data)
    rec["repair"] = {"status": info.get("status"),
                     "errors": info.get("errors") or [],
                     "attempts": info.get("repairAttempts") or 0}
    picked = _normalize_pick(data, units, strict=use_strict) if data else None
    if picked is not None and use_strict:
        canon, _ = _canonicalize_pick(data, units)
        violations = CC.validate(canon, ids, strict=True)
        picked["contract"]["errors"] = violations
        picked["contract"]["violations"] = len(violations)
        rec["contractErrors"] = violations[:16]
    rec["normalized"] = picked
    if sink is not None:
        sink.append(rec)
    if not data:
        return None, ("LLM 没给出可解析 JSON（%s，已尝试一次格式修复；"
                      "原始响应见 llm_incidents.jsonl）"
                      % (info.get("status") or "parse_failed"))
    if not picked["keep"] and not allow_empty_keep:
        return None, "LLM keep 为空"
    if not picked["keep"] and not picked["cut"]:
        return None, "补齐没有给出任何决定"
    return picked, ""


def _trim_chunk_keeps(keeps, by_id, share, protect=None):
    """把单块 keep 压回本块预算：模型给优先级，程序只按顺序裁尾。

    分块时每块只分到全片目标的一部分；实测云端模型会一次 keep 掉
    780 秒（本块预算 100 秒），如果不在块内收口，最后只能由全局预算
    大量丢弃，等于程序替模型重新选片。这里保留模型自己的优先级顺序，
    只从末尾裁到本块上限；被后文 requires 的前置和本块 hook/ending 不裁。
    """
    rows, seen = [], set()
    for row in keeps or []:
        uid = row.get("id")
        if uid in seen or uid not in by_id:
            continue
        seen.add(uid)
        rows.append((row, by_id[uid]))
    limit = max(float(share) * 1.2, float(share) + 8.0)
    total = sum(_dur(u) for _r, u in rows)
    if not rows or total <= limit:
        return list(keeps or []), 0, 0.0
    protected = {p for p in (protect or ()) if p}
    for _r, u in rows:
        for rid in (u.get("requires") or []):
            protected.add(rid)
    alive = list(rows)
    removed, dropped = 0.0, 0
    i = len(alive) - 1
    while total > limit and i >= 0 and len(alive) > 1:
        _r, u = alive[i]
        if u["unitId"] in protected:
            i -= 1
            continue
        removed += _dur(u)
        total -= _dur(u)
        alive.pop(i)
        dropped += 1
        i = min(i - 1, len(alive) - 1)
    keep_ids = {row["id"] for row, _u in alive}
    return [r for r in (keeps or []) if r.get("id") in keep_ids], \
        dropped, removed


def _merge_picked(base, extra):
    """把补齐结果并回原块：只补缺，不覆盖已完成的决定。"""
    keep, seen = [], set()
    for row in (base.get("keep") or []) + (extra.get("keep") or []):
        uid = str((row or {}).get("id") or "")
        if not uid or uid in seen:
            continue
        seen.add(uid)
        keep.append(row)
    cut, cseen = [], set()
    for row in (base.get("cut") or []) + (extra.get("cut") or []):
        uid = str((row or {}).get("id") or "")
        if not uid or uid in cseen or uid in seen:
            continue
        cseen.add(uid)
        cut.append(row)
    return {
        "keep": keep,
        "cut": cut,
        "hook": base.get("hook") or "",
        "ending": base.get("ending") or extra.get("ending") or "",
        "notes": "；".join(x for x in (base.get("notes"), extra.get("notes"))
                          if x)[:400],
        "contract": base.get("contract") or {},
    }


def _fill_note(missing, total, round_no, missing_units):
    """补齐请求只给缺失候选，不重问已完成项。"""
    rows = "\n".join(
        "- %s（%s–%s，%s）" % (u["unitId"], u.get("start"), u.get("end"),
                               str(u.get("summary") or "")[:60])
        for u in missing_units[:8])
    return (
        "【补齐请求 第%d轮】上一轮只完成了 %d/%d 个候选，还有 %d 个候选"
        "没有给出 keep/cut。请只判断下面这些缺失候选，每个 id 必须且只能"
        "出现一次；已经完成的候选不要重复、不要再提。\n缺失候选预览：\n%s"
        % (round_no, total - missing, total, missing, rows))


def _llm_pick(units, target, style, extra, on_event, sink=None, replay=None,
              log_path="", strict=False, verify_prompt=False):
    """候选多时分块取舍。

    以前写死 units[:120]，60 分钟素材第 121 条以后永远进不了决策，
    表现为“素材明明有内容，方案里却没有”。现在按时间顺序切成 60 条一块，
    每块只花本块的预算，最后按时间合并；候选不再被静默截断。
    """
    if len(units) <= 90:
        r, err = _llm_pick_once(units, target, style, extra, on_event,
                                key="single", sink=sink, replay=replay,
                                log_path=log_path, strict=strict,
                                verify_prompt=verify_prompt)
        if not r and replay is None:
            on_event("模型响应不可解析，重试一次…")
            r, err = _llm_pick_once(units, target, style, extra, on_event,
                                    key="single", sink=sink, replay=replay,
                                    log_path=log_path, strict=strict,
                                    verify_prompt=verify_prompt)
        if r:
            missing = _missing_ids(r, units)
            comp = {"chunk": 1, "candidates": len(units),
                    "initialMissing": len(missing), "filled": 0,
                    "rounds": [], "finalMissing": len(missing)}
            for rnd in (1, 2):
                if not missing:
                    break
                fill_units = [u for u in units
                              if u["unitId"] in set(missing)]
                fkey = "single-fill%d" % rnd
                before = len(missing)
                fr, ferr = _llm_pick_once(
                    fill_units, max(10, int(target)), style, extra, on_event,
                    label="", key=fkey, sink=sink, replay=replay,
                    log_path=log_path, strict=strict,
                    verify_prompt=verify_prompt,
                    fill_note=_fill_note(before, len(units), rnd, fill_units),
                    allow_empty_keep=True)
                if not fr:
                    comp["rounds"].append({
                        "round": rnd, "requested": before, "filled": 0,
                        "error": ferr or "补齐没有可消费结果"})
                    break
                r = _merge_picked(r, fr)
                missing = _missing_ids(r, units)
                comp["filled"] += before - len(missing)
                comp["rounds"].append({
                    "round": rnd, "requested": before,
                    "filled": before - len(missing),
                    "remaining": len(missing), "key": fkey, "error": ""})
            comp["finalMissing"] = len(missing)
            r["contract"] = _normalize_pick(
                {"keep": r.get("keep") or [], "cut": r.get("cut") or [],
                 "hook": r.get("hook") or "", "ending": r.get("ending") or "",
                 "notes": r.get("notes") or ""}, units,
                strict=bool(strict and replay is None))["contract"]
            r["contract"].update({
                "completion": [comp],
                "initialMissing": comp["initialMissing"],
                "filledByLlm": comp["filled"],
                "modelOmitted": comp["finalMissing"],
                "fillCalls": len(comp["rounds"]),
            })
        return r, err
    chunks, cur = [], []
    for u in units:
        cur.append(u)
        if len(cur) >= 60:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    share = max(20.0, float(target) / max(1, len(chunks)))
    by_id = {u["unitId"]: u for u in units}
    keeps, cuts, notes = [], [], []
    contracts = []
    comp_stats = []
    hook = ending = ""
    # 分块取舍时每块都带上全片事件线；否则模型只看本块，跨块因果会断。
    full_brief = _thread_brief(units, include_ids=False) if len(chunks) > 1 else ""

    def _ctx(rows):
        # 只给摘要，不给 id：相邻块是只读上下文，不能拿来生成删除范围。
        return "\n".join("- " + (str(u.get("summary") or "")[:80])
                         for u in rows if u.get("summary"))

    for i, ch in enumerate(chunks, 1):
        label = "第 %d/%d 段，%s–%s" % (
            i, len(chunks),
            "%d:%02d" % (int(ch[0]["start"]) // 60, int(ch[0]["start"]) % 60),
            "%d:%02d" % (int(ch[-1]["end"]) // 60, int(ch[-1]["end"]) % 60))
        r, err = _llm_pick_once(ch, int(share), style, extra,
                                on_event, label=label,
                                key="chunk%03d" % i, sink=sink, replay=replay,
                                log_path=log_path, strict=strict,
                                verify_prompt=verify_prompt,
                                ctx_before=_ctx(chunks[i - 2][-3:]) if i > 1 else "",
                                ctx_after=_ctx(chunks[i][:3]) if i < len(chunks) else "",
                                global_brief=full_brief)
        if not r and replay is None:
            # 单块失败不能静默丢掉整段素材（60 分钟 = 20 分钟内容）。
            # 只重试一次；仍失败就如实记 note，交给其他块和补足。
            on_event("%s 响应不可解析，重试一次…" % label)
            r, err = _llm_pick_once(ch, int(share), style, extra,
                                    # 重试必须用完全相同的 label：提示词里带
                                    # label，改字会让 promptSha1 变化，缓存
                                    # 命中的就是“重试版提示词”，下次正常
                                    # 生成会对不上而整块重新请求。
                                    on_event, label=label,
                                    key="chunk%03d" % i, sink=sink,
                                    replay=replay, log_path=log_path,
                                    strict=strict,
                                    verify_prompt=verify_prompt,
                                    ctx_before=_ctx(chunks[i - 2][-3:]) if i > 1 else "",
                                    ctx_after=_ctx(chunks[i][:3]) if i < len(chunks) else "",
                                    global_brief=full_brief)
        if not r:
            notes.append("%s失败：%s" % (label, err))
            continue
        # 第107轮：模型漏答定向补齐。只对缺失 id 发问，最多两轮，
        # 每轮仍走同一套解析/契约/缓存/重放；补不齐如实记 model_omitted。
        completion = {"chunk": i, "candidates": len(ch),
                      "initialMissing": 0, "filled": 0, "rounds": [],
                      "finalMissing": 0}
        missing = _missing_ids(r, ch)
        completion["initialMissing"] = len(missing)
        if missing:
            on_event("%s 漏答 %d/%d，发起定向补齐…"
                     % (label, len(missing), len(ch)))
        for rnd in (1, 2):
            if not missing:
                break
            fill_units = [u for u in ch if u["unitId"] in set(missing)]
            fill_target = max(10.0, float(share) * len(fill_units)
                              / max(1, len(ch)))
            fkey = "chunk%03d-fill%d" % (i, rnd)
            before = len(missing)
            fr, ferr = _llm_pick_once(
                fill_units, int(fill_target), style, extra, on_event,
                # label 不变：缓存/重放靠 key 区分补齐，提示词主体保持一致。
                label=label, key=fkey, sink=sink, replay=replay,
                log_path=log_path, strict=strict,
                verify_prompt=verify_prompt,
                ctx_before=_ctx(chunks[i - 2][-3:]) if i > 1 else "",
                ctx_after=_ctx(chunks[i][:3]) if i < len(chunks) else "",
                global_brief=full_brief,
                fill_note=_fill_note(before, len(ch), rnd, fill_units),
                allow_empty_keep=True)
            if not fr:
                completion["rounds"].append({
                    "round": rnd, "requested": before, "filled": 0,
                    "error": ferr or "补齐没有可消费结果"})
                notes.append("%s 补齐第%d轮失败：%s"
                             % (label, rnd, ferr or "无结果"))
                break
            r = _merge_picked(r, fr)
            missing = _missing_ids(r, ch)
            filled = before - len(missing)
            completion["rounds"].append({
                "round": rnd, "requested": before, "filled": filled,
                "remaining": len(missing), "key": fkey,
                "error": ""})
            completion["filled"] += filled
            on_event("%s 补齐第%d轮：补上 %d，剩 %d"
                     % (label, rnd, filled, len(missing)))
        completion["finalMissing"] = len(missing)
        # 用补齐后的最终 keep/cut 重算本块契约，避免把“补齐前”的
        # uncovered 当成最终结果。
        repicked = _normalize_pick(
            {"keep": r.get("keep") or [], "cut": r.get("cut") or [],
             "hook": r.get("hook") or "", "ending": r.get("ending") or "",
             "notes": r.get("notes") or ""}, ch,
            strict=bool(strict and replay is None))
        r["contract"] = repicked["contract"]
        comp_stats.append(completion)
        chunk_keeps, trimmed, cut_seconds = _trim_chunk_keeps(
            r["keep"], by_id, share, protect={r.get("hook"), r.get("ending")})
        if trimmed:
            notes.append("%s按模型优先级裁掉 %d 段 / %.0f 秒"
                         % (label, trimmed, cut_seconds))
            on_event("第 %d/%d 段超出本块预算，按模型优先级裁掉 %d 段"
                     % (i, len(chunks), trimmed))
        keeps.extend(chunk_keeps)
        cuts.extend(r["cut"])
        if r.get("contract"):
            contracts.append(r["contract"])
        if not hook and r.get("hook"):
            hook = r["hook"]
        if r.get("ending"):
            ending = r["ending"]
        if r.get("notes"):
            notes.append(r["notes"])
    if not keeps:
        return None, "分块取舍全部失败"
    order = {u["unitId"]: i for i, u in enumerate(units)}
    seen = set()
    merged = []
    for row in keeps:
        if row["id"] in seen or row["id"] not in order:
            continue
        seen.add(row["id"])
        merged.append(row)
    merged.sort(key=lambda r: order[r["id"]])
    on_event("分 %d 块取舍，共保留 %d 段（目标 %d 秒）"
             % (len(chunks), len(merged), target))
    kinds = {}
    for c in contracts:
        for k, v in (c.get("cutKinds") or {}).items():
            kinds[k] = kinds.get(k, 0) + int(v)
    violations = []
    for i, c in enumerate(contracts, 1):
        for e in (c.get("errors") or []):
            violations.append("chunk%03d:%s" % (i, e))
    contract = {
        "version": CC.DECISION_VERSION,
        "strict": bool(strict and replay is None),
        "candidates": sum(int(c.get("candidates") or 0) for c in contracts),
        "decided": sum(int(c.get("decided") or 0) for c in contracts),
        "explicitKept": sum(int(c.get("explicitKept") or 0)
                            for c in contracts),
        "explicitCut": sum(int(c.get("explicitCut") or 0)
                           for c in contracts),
        "keepSeconds": round(sum(float(c.get("keepSeconds") or 0)
                                 for c in contracts), 3),
        "uncoveredCount": sum(int(c.get("uncoveredCount") or 0)
                              for c in contracts),
        "duplicateCount": sum(int(c.get("duplicateCount") or 0)
                              for c in contracts),
        "cutKinds": kinds,
        "replacementCuts": sum(int(c.get("replacementCuts") or 0)
                               for c in contracts),
        "chunks": len(contracts),
        "violations": len(violations),
        "errors": violations[:16],
        "uncoveredIds": [x for c in contracts
                         for x in (c.get("uncovered") or [])][:200],
        "completion": comp_stats,
        "initialMissing": sum(int(x.get("initialMissing") or 0)
                              for x in comp_stats),
        "filledByLlm": sum(int(x.get("filled") or 0) for x in comp_stats),
        "modelOmitted": sum(int(x.get("finalMissing") or 0)
                            for x in comp_stats),
        "fillCalls": sum(len(x.get("rounds") or []) for x in comp_stats),
    }
    return {"keep": merged, "cut": cuts, "hook": hook,
            "ending": ending, "notes": "；".join(notes)[:400],
            "contract": contract}, ""


def _overlap_ratio(a, b):
    inter = min(a["end"], b["end"]) - max(a["start"], b["start"])
    if inter <= 0:
        return 0.0
    base = min(a["end"] - a["start"], b["end"] - b["start"])
    return inter / base if base > 0 else 0.0


def _topup(chosen, pool, target, hook_id="", ending_id="", exclude=None):
    """模型选少了就补，但不拿低价值和重复内容凑数。

    只补 importance >= 0.35、与已选片段重叠 < 30% 的候选；补进来的段
    在方案里标 autoFilled，报告可以单独审计，不冒充模型判断。
    """
    total = sum(_dur(u) for u in chosen)
    low = target * 0.90
    if total >= low:
        return chosen, []
    used = {u["unitId"] for u in chosen}
    used_bases = {u.get("baseUnitId") or u["unitId"] for u in chosen}
    threads = {u.get("thread") for u in chosen if u.get("thread")}
    chosen_ids = {u["unitId"] for u in chosen}
    # 第104轮：模型显式 cut 的候选不再被自动补回，否则删除决定形同虚设。
    blocked = set(exclude or ())
    cands = [u for u in pool
             if u["unitId"] not in used and u["unitId"] not in used_bases
             and u["unitId"] not in blocked
             and float(u.get("importance") or 0) >= 0.35
             # 第112轮：补时长不许把感谢礼物、念昵称补回来。
             and not CF.ops_only(u)]

    def _fill_score(u):
        # 补足不是按分数随便塞：优先补“和已选段同一话题 / 是它的前置 /
        # 紧邻它”的内容，孤立的高分闲聊排在后面。
        score = float(u.get("importance") or 0)
        if u.get("thread") and u["thread"] in threads:
            score += 0.12
        if any(rid in chosen_ids for rid in (u.get("requires") or [])):
            score += 0.10
        if u.get("setupFor") and any(x in chosen_ids
                                     for x in u["setupFor"]):
            score += 0.14
        if any(abs(float(u.get("start") or 0) - float(c.get("end") or 0)) <= 15
               or abs(float(c.get("start") or 0) - float(u.get("end") or 0)) <= 15
               for c in chosen):
            score += 0.04
        return score

    cands.sort(key=lambda u: (-_fill_score(u),
                              round(float(u["start"]), 3), u["unitId"]))
    added = []
    for u in cands:
        if total >= target * 0.98:
            break
        if any(_overlap_ratio(u, x) > 0.30 for x in chosen):
            continue
        u = dict(u)
        u["autoFilled"] = True
        u["autoFillReason"] = (
            "narrative" if _fill_score(u) > float(u.get("importance") or 0) + 0.05
            else "value")
        chosen.append(u)
        added.append(u)
        total += _dur(u)
    return chosen, added


def _merge_order(chosen, added, hook_id="", ending_id=""):
    """把补进来的段插到它在原片时间上该在的位置，hook/ending 位置不动。"""
    if not added:
        return chosen
    base = list(chosen)
    existing = {u["unitId"] for u in base}
    for u in sorted(added, key=lambda x: x["start"]):
        if u["unitId"] in existing:
            continue
        existing.add(u["unitId"])
        pos = next((i for i, x in enumerate(base)
                    if x["start"] > u["start"]), len(base))
        lo = 1 if (base and base[0]["unitId"] == hook_id) else 0
        hi = len(base) - 1 if (base and base[-1]["unitId"] == ending_id) else len(base)
        base.insert(max(lo, min(pos, hi)), u)
    return base


def _ensure_antecedents(chosen, pool, cut_rows, ev=None, max_rounds=6):
    """保留后文时把叙事前置一起留下，并撤销模型对前置的误删。"""
    by_id = {u["unitId"]: u for u in pool}
    chosen = list(chosen)
    have = {u["unitId"] for u in chosen}
    added = []
    overrode = []
    for _ in range(max_rounds):
        fresh = []
        for u in list(chosen):
            for rid in (u.get("requires") or []):
                if rid not in have and rid in by_id:
                    fresh.append((u, by_id[rid]))
        if not fresh:
            break
        for child, parent in fresh:
            if parent["unitId"] in have:
                continue
            parent = dict(parent)
            parent["antecedent"] = True
            parent["antecedentFor"] = child["unitId"]
            chosen.append(parent)
            have.add(parent["unitId"])
            added.append(parent)
            hit = [r for r in cut_rows if r.get("id") == parent["unitId"]]
            if hit:
                overrode.append(parent["unitId"])
                cut_rows[:] = [r for r in cut_rows
                               if r.get("id") != parent["unitId"]]
            if ev:
                ev("补叙事前置 %s（后文 %s）" % (parent["unitId"], child["unitId"]))
    return chosen, added, overrode


def _tier_rank(u):
    return {"optional": 0, "context": 1, "setup": 2,
            "core": 3}.get(str(u.get("contextTier") or ""), 1)


HIGH_VALUE_TYPES = ("笑点", "反转", "冲突", "现场冲突", "互怼", "情绪爆发",
                    "高潮", "质疑")


def _value_score(u):
    """预算用的多维价值分：不只看 importance。

    第107轮真实问题：importance 0.853 的 25 秒笑点被“最小超额”删掉，
    而更长的低价值段留下。这里把类型、叙事核心、关系、线程长度、
    置信度叠进去，只用于**决定谁先被牺牲**，不参与模型取舍。
    """
    v = float(u.get("importance") or 0)
    if str(u.get("type") or "") in HIGH_VALUE_TYPES:
        v += 0.12
    if u.get("narrativeCore"):
        v += 0.10
    if u.get("requires") or u.get("setupFor"):
        v += 0.06
    if int(u.get("threadSize") or 0) >= 3:
        v += 0.04
    if float(u.get("confidence") or 0) >= 0.8:
        v += 0.03
    # 第112轮：纯直播运营互动在预算里先被牺牲，不靠“情绪积极”占时长。
    if CF.ops_only(u):
        v -= 0.30
    return round(v, 3)


def auto_target(kept, duration):
    """不预设时长时，按素材里真正有分量的内容算出目标秒数。

    只算「够格的内容」：价值分不低于最高分 AUTO_TARGET_REL 的候选，按
    价值从高到低累计，最多占素材时长的 AUTO_TARGET_SHARE，再夹到
    [AUTO_TARGET_MIN, AUTO_TARGET_MAX]。运营互动（ops_only）不计入。

    下限只用于「别剪得太碎」，绝不允许把目标抬到比够格内容还多——
    那等于又凭空多要时长，成片必然交不出来。所以下限本身也要被
    够格内容的总量夹住。

    返回值带来源说明，写进方案的 budgetReport，用户能看到「这个时长是
    怎么来的」，而不是被一个来路不明的 90 秒牵着走。
    """
    pool = [u for u in (kept or []) if not CF.ops_only(u)]
    if not pool:
        return {"target": 0.0, "source": "no_content",
                "poolSeconds": 0.0, "usedUnits": 0}
    ranked = sorted(pool, key=lambda u: (-_value_score(u),
                                         round(float(u["start"]), 3),
                                         u["unitId"]))
    best = _value_score(ranked[0])
    bar = best * AUTO_TARGET_REL
    cap = max(AUTO_TARGET_MIN,
              min(AUTO_TARGET_MAX, float(duration or 0) * AUTO_TARGET_SHARE))
    # 够格内容的总量：下限不能超过它，否则目标就是凭空要的
    qualifying = sum(_dur(u) for u in ranked if _value_score(u) >= bar)
    floor = min(AUTO_TARGET_MIN, qualifying)
    acc, used = 0.0, 0
    for u in ranked:
        if _value_score(u) < bar:
            break
        acc += _dur(u)
        used += 1
        if acc >= cap:
            break
    target = min(cap, max(floor, acc))
    return {"target": round(target, 3), "source": "content",
            "bestValue": round(best, 3), "valueBar": round(bar, 3),
            "capSeconds": round(cap, 3), "rankedSeconds": round(acc, 3),
            "qualifyingSeconds": round(qualifying, 3),
            "floorSeconds": round(floor, 3),
            "usedUnits": used, "poolSeconds": round(sum(_dur(x) for x in pool), 3)}


def _apply_trim(unit, trim, utterances, ev=None):
    """把模型给的 trim 贴到句界。返回新的 start/end，不合法就放弃。

    没有逐字时间戳时，句内硬切会切坏音频；所以只允许在 utterance 边界上
    裁切。边界对不上就保留整段，并在方案里记录原因。
    """
    if not isinstance(trim, (list, tuple)) or len(trim) != 2:
        return None
    a, b = _num(trim[0], -1), _num(trim[1], -1)
    if a < 0 or b <= a:
        return None
    a = max(float(unit["start"]), min(a, float(unit["end"])))
    b = min(float(unit["end"]), max(b, float(unit["start"])))

    def _snap(t, key):
        best, dist = None, 0.6
        for w in utterances or []:
            v = _num(w.get(key))
            d = abs(v - t)
            if d < dist:
                best, dist = v, d
        return best if best is not None else t

    a2, b2 = _snap(a, "start"), _snap(b, "end")
    if b2 - a2 < 1.5:
        if ev:
            ev("trim %.2f-%.2fs 贴句界后不足 1.5s，保留整段" % (a, b))
        return None
    # 模型经常把整段原样回填成 trim；没有实际收窄就不算裁切，
    # 否则审计里全是 0 秒变化的噪声。
    if (abs(a2 - float(unit["start"])) <= 0.05
            and abs(b2 - float(unit["end"])) <= 0.05):
        return None
    if ev:
        ev("按语义裁切 %s：%.2f-%.2fs（请求 %.2f-%.2fs）"
           % (unit.get("unitId"), a2, b2, a, b))
    return {"start": round(a2, 3), "end": round(b2, 3),
            "trimmedFrom": [round(float(unit["start"]), 3),
                            round(float(unit["end"]), 3)],
            "trimRequested": [round(a, 3), round(b, 3)]}


def _guard_content_function(chosen, cut_rows, hook_id, ending_id, ev=None):
    """拦下「纯直播运营 + 无主线证据」的保留段。

    只处理模型自己标成运营、或运营占比 >=75% 的候选；有 thread /
    arcRole(冲突/反转/结果/高潮) / relatedEventIds 的运营互动不受影响，
    因为那可能是礼物引发的冲突或笑点。
    """
    rows = [dict(r) for r in (cut_rows or [])]
    kept, actions = [], []
    for u in chosen:
        fn = str(u.get("modelFunction") or "")
        if not CF.should_demote(u, fn):
            kept.append(u)
            continue
        info = u.get("ops") or {}
        reason = ("直播运营互动（%s，运营占比 %.0f%%）没有推进主线的证据；"
                  "模型给出的保留理由：%s"
                  % (info.get("function") or "broadcast_ops",
                     100 * float(info.get("opsRatio") or 0),
                     (u.get("modelReason") or "未说明")[:80]))
        rows.append({
            "id": u["unitId"],
            "eventId": u.get("eventId") or "",
            "start": u.get("start"),
            "end": u.get("end"),
            "kind": "broadcast_ops",
            "replaceWith": "",
            "reason": reason,
            "contentFunction": info.get("function") or "broadcast_ops",
            "opsRatio": info.get("opsRatio") or 0.0,
            "guard": "content_function",
        })
        actions.append({
            "unitId": u["unitId"],
            "eventId": u.get("eventId") or "",
            "function": info.get("function") or "broadcast_ops",
            "opsRatio": info.get("opsRatio") or 0.0,
            "modelFunction": fn,
            "modelReason": u.get("modelReason") or "",
            "seconds": round(_dur(u), 3),
            "decision": "cut_broadcast_ops",
            "reason": reason,
        })
        if ev:
            ev("拦截直播运营互动 %s（%s %.0f%%）"
               % (u.get("eventId") or u["unitId"],
                  info.get("function") or "broadcast_ops",
                  100 * float(info.get("opsRatio") or 0)))
    if kept and hook_id and hook_id not in {x["unitId"] for x in kept}:
        hook_id = min(kept, key=lambda x: float(x["start"]))["unitId"]
    if kept and ending_id and ending_id not in {x["unitId"] for x in kept}:
        ending_id = max(kept, key=lambda x: float(x["end"]))["unitId"]
    return kept, rows, actions, hook_id, ending_id


def _snap_trim(u, desired, from_start, utterances):
    """把压缩边界贴到句界；贴不到就放弃这一段的压缩。"""
    if not utterances or desired <= 0:
        return None
    start, end = float(u["start"]), float(u["end"])
    if from_start:
        raw = end - desired
        best = None
        for w in utterances:
            ws = _num(w.get("start"))
            if abs(ws - raw) <= 2.0 and ws < end - 3.0:
                if best is None or abs(ws - raw) < abs(best - raw):
                    best = ws
        if best is None:
            return None
        return round(best, 3), round(end, 3)
    raw = start + desired
    best = None
    for w in utterances:
        we = _num(w.get("end"))
        if abs(we - raw) <= 2.0 and we > start + 3.0:
            if best is None or abs(we - raw) < abs(best - raw):
                best = we
    if best is None:
        return None
    return round(start, 3), round(best, 3)


def _compress_context(chosen, hard, protect, utterances, max_tier=1):
    """预算不足时先压上下文，不动核心事件。

    只压 optional/context（以及 autoFilled）且必须贴句界；压缩后仍保留
    同一 unitId / requires，不影响前置关系。
    """
    total = sum(_dur(u) for u in chosen)
    if total <= hard or not any(u.get("contextTier") for u in chosen):
        return chosen, []
    protected = set(protect or ())
    items = []
    for idx, u in enumerate(chosen):
        base = u.get("baseUnitId") or u["unitId"]
        if base in protected or _tier_rank(u) > int(max_tier):
            continue
        if u.get("compressed"):
            continue
        if _dur(u) < 8.0:
            continue
        items.append((_tier_rank(u), float(u.get("importance") or 0),
                      -_dur(u), float(u["start"]), u["unitId"], idx, u))
    items.sort()
    out = list(chosen)
    compressed = []
    for _rank, _imp, _neg, _st, uid, idx, u in items:
        if total <= hard + 0.01:
            break
        dur = _dur(u)
        need = total - hard
        desired = max(4.0, dur - max(1.0, need))
        if desired >= dur - 1.5:
            continue
        trimmed = _snap_trim(u, desired, bool(u.get("antecedent")), utterances)
        if not trimmed:
            trimmed = _snap_trim(u, desired, not bool(u.get("antecedent")),
                                 utterances)
        if not trimmed:
            continue
        a, b = trimmed
        if b - a < 3.0 or b - a >= dur - 0.05:
            continue
        piece = dict(u)
        piece["originalStart"] = round(float(u["start"]), 3)
        piece["originalEnd"] = round(float(u["end"]), 3)
        piece["start"] = a
        piece["end"] = b
        piece["compressed"] = True
        piece["compressedSeconds"] = round(dur - (b - a), 3)
        out[idx] = piece
        compressed.append(piece)
        total -= dur - (b - a)
    return out, compressed


def _pick_drop_options(pool, excess, durs, total=None, floor=None):
    """在可丢池里选一组要牺牲的段。

    第107轮：先按价值分从低到高，而不是先按“刚好够”的时长。
    这样 25 秒高价值笑点不会被单独拎出来牺牲；宁可多删一段更长的
    低价值内容，也不破坏笑点/反转/冲突。floor 保证不会因此掉到
    目标 85% 以下；若所有组合都会掉下去，才退回最小超额。
    """
    options = []
    for u in pool:
        if durs[u["unitId"]] >= excess:
            options.append([u])
    small = pool[:10]
    for mask in range(1, 1 << len(small)):
        picks = [small[i] for i in range(len(small)) if mask >> i & 1]
        if sum(durs[x["unitId"]] for x in picks) >= excess:
            options.append(picks)
    acc, prefix = 0.0, []
    for u in pool:
        prefix.append(u)
        acc += durs[u["unitId"]]
        if acc >= excess:
            break
    if prefix and acc >= excess:
        options.append(prefix)
    if not options:
        return list(pool), []

    def _key(ps):
        return (
        max(_tier_rank(x) for x in ps),
        sum(_tier_rank(x) for x in ps),
        round(sum(_value_score(x) for x in ps), 3),
        round(sum(durs[x["unitId"]] for x in ps), 3),
        len(ps),
        [x["unitId"] for x in ps],
        )

    options.sort(key=_key)
    audit = [{
        "tier": max(_tier_rank(x) for x in ps),
        "seconds": round(sum(durs[x["unitId"]] for x in ps), 3),
        "value": round(sum(_value_score(x) for x in ps), 3),
        "unitIds": [x["unitId"] for x in ps][:8],
    } for ps in options[:6]]
    if floor is not None and total is not None:
        safe = [ps for ps in options
                if total - sum(durs[x["unitId"]] for x in ps)
                >= float(floor) - 0.01]
        if safe:
            options = safe
    return options[0], audit


def _fit_budget(chosen, target, hook_id="", ending_id="", protect=None,
                utterances=None):
    """超预算时做「最小超额裁剪」：只丢刚好够的段，绝不为了减 2 秒砍掉 42 秒。

    第101轮的实现是一段一段往下丢，直到 total <= hard 为止。7 段共 193.5 秒、
    目标 100 秒时，它为了减掉 2.8 秒把 42.2 秒的整段砍掉，成片直接掉到 78.6 秒
    —— 这是实测复现到的真实回退，不是理论问题。

    这里改成：在可丢弃段里找一个子集，其总时长 >= 超出量且尽量小；
    平票依次比 段数 → 重要度总和 → unitId 序列，保证同一输入永远得到同一个裁剪集。
    hook / ending 不参与丢弃。
    """
    chosen = list(chosen)
    total = sum(_dur(u) for u in chosen)
    # 第103轮：预算系数从 1.18 收到 1.08（第102轮 30 分钟素材实测超 15%）。
    # 仍然不是“为了凑时长硬删”：只在可丢弃段里找最小超额子集，hook/ending 不动。
    hard = max(target * 1.08, target + 4)
    if total <= hard:
        return chosen, []
    # 第106轮：有层级信息时先压上下文，再考虑丢段；核心事件最后才动。
    has_tiers = any(u.get("contextTier") for u in chosen)
    if has_tiers:
        chosen, _compressed = _compress_context(
            chosen, hard, set(protect or ()) | {hook_id, ending_id},
            utterances or [], max_tier=1)
        total = sum(_dur(u) for u in chosen)
        if total <= hard:
            return chosen, []
        # 第一层只压 optional/context；仍超预算时再把 setup 的尾部
        # 压短（保留开头和语义锚点），而不是直接删掉必要铺垫。
        chosen, _compressed2 = _compress_context(
            chosen, hard, set(protect or ()) | {hook_id, ending_id},
            utterances or [], max_tier=2)
        total = sum(_dur(u) for u in chosen)
        if total <= hard:
            return chosen, []
    excess = total - hard
    floor = float(target) * 0.85
    keep_always = {hook_id, ending_id} | set(protect or ())
    removable = [u for u in chosen
                 if u["unitId"] not in keep_always
                 and (u.get("baseUnitId") or u["unitId"]) not in keep_always]
    if not removable:
        return chosen, []
    durs = {u["unitId"]: _dur(u) for u in chosen}
    if has_tiers:
        # 先只用 optional/context 凑；不够再动 setup；最后才允许核心段。
        for cap in (1, 2, 3):
            pool = sorted([u for u in removable if _tier_rank(u) <= cap],
                          key=lambda u: (_tier_rank(u),
                                         round(durs[u["unitId"]], 3),
                                         float(u.get("importance") or 0),
                                         round(float(u["start"]), 3),
                                         u["unitId"]))
            if not pool:
                continue
            picks, considered = _pick_drop_options(
                pool, excess, durs, total=total, floor=floor)
            if sum(durs[x["unitId"]] for x in picks) >= excess:
                drop_ids = {u["unitId"] for u in picks}
                dropped = [u for u in chosen if u["unitId"] in drop_ids]
                for x in dropped:
                    x["dropAlternatives"] = considered
                    x["dropReason"] = (
                        "超硬上限 %.2fs；按价值分牺牲最低的可丢组"
                        % excess)
                chosen = [u for u in chosen if u["unitId"] not in drop_ids]
                return chosen, dropped
    order = sorted(removable, key=lambda u: (round(durs[u["unitId"]], 3),
                                            float(u.get("importance") or 0),
                                            round(float(u["start"]), 3),
                                            u["unitId"]))
    options = []
    # 单段
    for u in order:
        if durs[u["unitId"]] >= excess:
            options.append([u])
    # 最短的 8 段做全组合（256 种），处理"两小段刚好够"的情况
    small = order[:8]
    for mask in range(1, 1 << len(small)):
        picks = [small[i] for i in range(len(small)) if mask >> i & 1]
        if sum(durs[x["unitId"]] for x in picks) >= excess:
            options.append(picks)
    # 兜底：超出量很大时按最短优先前缀，保证一定收敛
    acc, prefix = 0.0, []
    for u in order:
        prefix.append(u)
        acc += durs[u["unitId"]]
        if acc >= excess:
            break
    if prefix and acc >= excess:
        options.append(prefix)
    if not options:
        picks = list(order)
    else:
        options.sort(key=lambda ps: (
            round(sum(durs[x["unitId"]] for x in ps), 3),
            len(ps),
            round(sum(float(x.get("importance") or 0) for x in ps), 4),
            [x["unitId"] for x in ps],
        ))
        picks = options[0]
    drop_ids = {u["unitId"] for u in picks}
    dropped = [u for u in chosen if u["unitId"] in drop_ids]
    for x in dropped:
        x["dropReason"] = ("可丢弃层级不足，按最小超额裁剪"
                           if not has_tiers
                           else "无层级信息，按最小超额裁剪")
        x["dropAlternatives"] = []
    chosen = [u for u in chosen if u["unitId"] not in drop_ids]
    return chosen, dropped


def _prune_orphan_antecedents(chosen):
    """预算裁掉后文时，把它专用的前置一起撤掉。

    第105轮实测：60 分钟素材里模型选了「冲突」，程序补了它的铺垫；
    随后预算又把冲突裁掉，铺垫单独留下，成片出现没头没尾的一句。
    前置只有在「它服务的后文仍在最终选择里」时才有意义。
    """
    chosen = list(chosen or [])
    live = {u["unitId"] for u in chosen}
    live_bases = {u.get("baseUnitId") or u["unitId"] for u in chosen}
    needed = set()
    for u in chosen:
        if u.get("antecedent"):
            continue
        for rid in (u.get("requires") or []):
            if rid in live or rid in live_bases:
                needed.add(rid)
    kept, pruned = [], []
    for u in chosen:
        base = u.get("baseUnitId") or u["unitId"]
        if u.get("antecedent") and base not in needed:
            pruned.append(u["unitId"])
            continue
        kept.append(u)
    return kept, pruned


def _base_id(u):
    return str(u.get("baseUnitId") or u.get("unitId") or "")


def _restore_thread_results(chosen, pool, understanding, cut_rows,
                            ev=None, max_results=3):
    """给“有始无终”的线索补结果事件（第110轮）。

    只处理已经有 >=2 个事件进入成片、且线索里存在明确结果事件、但结果
    事件没有保留的线索。不把所有关联事件都拉进来，也不按相邻关系硬造
    因果；没有结果事件或结果没有独立价值时只记录，不恢复。
    """
    by_id = {u["unitId"]: u for u in pool}
    by_event = {}
    for u in pool:
        for eid in (u.get("eventIds") or [u.get("eventId")]):
            if eid:
                by_event.setdefault(str(eid), u)
    chosen = list(chosen)
    cut_rows = [dict(r) for r in (cut_rows or [])]
    actions = []
    chosen_events = set()
    for u in chosen:
        chosen_events.update(str(x) for x in (u.get("eventIds") or [u.get("eventId")]) if x)
    for seq in _thread_sequences(understanding):
        if len(actions) >= int(max_results):
            break
        ids = [str(x) for x in (seq.get("eventIds") or [])]
        kept = [x for x in ids if x in chosen_events]
        if len(kept) < 2:
            continue
        result_ids = []
        for eid in ids:
            e = next((x for x in (understanding.get("events") or [])
                      if str(x.get("id")) == eid), None)
            if not e:
                continue
            if (str(e.get("type")) in ("结果", "收尾")
                    or str(e.get("arcRole")) in ("结果", "收尾")):
                result_ids.append(eid)
        if not result_ids:
            continue
        if any(x in chosen_events for x in result_ids):
            continue
        cands = []
        for eid in result_ids:
            u = by_event.get(eid)
            if not u or _base_id(u) in {_base_id(x) for x in chosen}:
                continue
            info = TG.independent_value(u)
            if not info["independent"]:
                continue
            if _dur(u) > 60:
                continue
            cands.append((u, info, eid))
        if not cands:
            actions.append({
                "action": "thread_result_not_restored",
                "thread": seq.get("topic") or "",
                "eventIds": result_ids,
                "reason": "结果事件没有独立价值或时长过长，保留未收束标记",
            })
            continue
        cands.sort(key=lambda row: (
            -row[1]["score"], float(row[0].get("start") or 0),
            row[0]["unitId"]))
        unit, info, eid = cands[0]
        piece = dict(unit)
        piece["narrativeClosure"] = True
        piece["closureThread"] = seq.get("topic") or ""
        piece["closureForEvents"] = kept[:8]
        piece["closureReason"] = "线索已有 %d 个事件进入成片，补必要结果事件" % len(kept)
        chosen.append(piece)
        chosen_events.add(eid)
        cut_rows = [
            r for r in cut_rows
            if str(r.get("id") or "").split("~", 1)[0] != _base_id(unit)
        ]
        actions.append({
            "action": "restored_thread_result",
            "thread": seq.get("topic") or "",
            "unitId": _base_id(unit),
            "eventId": eid,
            "keptEvents": kept,
            "seconds": round(_dur(unit), 3),
            "importance": info["importance"],
            "reason": piece["closureReason"],
        })
        if ev:
            ev("补线索结果 %s（%s，保留 %d 个前置事件）"
               % (eid, (seq.get("topic") or "")[:24], len(kept)))
    return chosen, cut_rows, actions


def _text_similarity(a, b):
    """粗粒度文本相似度：只用于“重复转述”的替代证据，不判断语义价值。"""
    def _clean(x):
        x = str(x or "")
        x = re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】]", "", x)
        return x

    def _text(u):
        return _clean((u.get("summary") or "") + " " + " ".join(u.get("quotes") or []))

    def _grams(s):
        return {s[i:i + 2] for i in range(max(0, len(s) - 1))}

    A, B = _grams(_text(a)), _grams(_text(b))
    if not A or not B:
        return 0.0
    inter = len(A & B)
    return max(inter / len(A | B), inter / max(1, min(len(A), len(B))))


def _substitute_for(unit, chosen, reason=""):
    """找已保留的有效替代，返回 (unit, basis) 或 (None, "")。

    只认可验证的关系：同 take 组、同线程的明确结果、事件集合重叠、
    文本高度相似、删除理由点名的已保留候选，或时间上真实重叠。
    父事件本身不算替代——它只是上下文，不能证明被删掉的冲突/笑点已经保留。
    """
    if not unit:
        return None, ""
    base = _base_id(unit)
    gid = str(unit.get("takeGroupId") or "")
    event_ids = {str(x) for x in (unit.get("eventIds") or [unit.get("eventId")]) if x}
    thread = str(unit.get("thread") or "")
    start, end = float(unit.get("start") or 0), float(unit.get("end") or 0)
    best = []
    chosen_by_id = {}
    for u in chosen or []:
        chosen_by_id[_base_id(u)] = u
        chosen_by_id[str(u.get("unitId") or "")] = u
    # 删除理由里点名的已保留候选，是模型自己给出的替代证据；
    # 4 分钟 e6/e9 的 reason 明确写了“已被保留的 u528931bc8f 涵盖核心冲突”。
    for rid in TG._uid_in_text(reason):
        ru = chosen_by_id.get(str(rid)) or chosen_by_id.get(str(rid).split("~", 1)[0])
        if ru and _base_id(ru) != base:
            best.append((ru, "reason_named_substitute"))
    for u in chosen or []:
        if _base_id(u) == base:
            continue
        if gid and str(u.get("takeGroupId") or "") == gid:
            best.append((u, "same_take_group"))
            continue
        other_events = {str(x) for x in (u.get("eventIds") or [u.get("eventId")]) if x}
        if event_ids & other_events:
            best.append((u, "same_event"))
            continue
        if (thread and str(u.get("thread") or "") == thread
                and (str(u.get("arcRole") or "") in ("结果", "收尾")
                     or str(u.get("type") or "") in ("结果", "收尾"))):
            best.append((u, "same_thread_result"))
            continue
        overlap = min(end, float(u.get("end") or 0)) - max(
            start, float(u.get("start") or 0))
        if overlap >= 0.5:
            best.append((u, "time_overlap"))
            continue
        if _text_similarity(unit, u) >= 0.35:
            best.append((u, "text_similarity"))
    if not best:
        return None, ""
    best.sort(key=lambda row: (
        {"reason_named_substitute": 0, "same_take_group": 1,
         "same_event": 2, "same_thread_result": 3,
         "text_similarity": 4, "time_overlap": 5}.get(row[1], 9),
        -float(row[0].get("importance") or 0),
        float(row[0].get("start") or 0),
        row[0]["unitId"]))
    return best[0]


def _high_value_kind(u):
    # 第112轮：直播运营互动即使 humor 很高，也不是“高价值笑点”。
    # 没有主线证据的感谢/念昵称，不能走高价值恢复通道。
    if CF.ops_only(u):
        return ""
    value = u.get("value") or {}
    humor = _num(value.get("humor"))
    conflict = _num(value.get("conflict"))
    importance = _num(u.get("importance"))
    typ = str(u.get("type") or "")
    if humor >= 0.8:
        return "humor"
    if conflict >= 0.75:
        return "conflict"
    if typ in HIGH_VALUE_TYPES and importance >= 0.70:
        return "narrative"
    if importance >= 0.75:
        return "importance"
    return ""


def _protect_high_value(chosen, pool, cut_rows, ev=None, target=300.0):
    """高价值笑点/冲突/反转的删除复核（第110轮）。

    不是“高分必留”。只有同时满足以下条件才恢复：
      * 属于 humor>=0.8 / conflict>=0.75 / 高价值类型且 importance>=0.7；
      * 有有效台词或明确人物互动，不是空“嗯”声；
      * 没有同 take 组、同事件、同线程结果或真实时间重叠的已保留替代；
      * 删除原因只是 filler / low_value / context_only / not_selected 等
        单标签，没有可验证的替代证据。
    每次判断都写入 highValueAudit，包括未恢复时的替代证据和原因。
    """
    by_id = {u["unitId"]: u for u in pool}
    chosen = list(chosen)
    cut_rows = [dict(r) for r in (cut_rows or [])]
    actions = []
    protected = set()
    for r in list(cut_rows):
        uid = str(r.get("id") or "")
        unit = by_id.get(uid) or by_id.get(uid.split("~", 1)[0])
        if not unit:
            continue
        if _base_id(unit) in {_base_id(x) for x in chosen}:
            continue
        kind = _high_value_kind(unit)
        if not kind:
            continue
        info = TG.independent_value(unit)
        sub, basis = _substitute_for(unit, chosen, r.get("reason") or "")
        # 有效替代必须本身有分量；低价值邻居不能给高价值内容“陪绑”。
        sub_ok = False
        if sub is not None:
            sub_info = TG.independent_value(sub)
            sub_ok = (basis in ("same_take_group", "reason_named_substitute")
                      or sub_info["high"]
                      or sub_info["importance"] >= 0.6
                      or basis == "same_thread_result")
        row = {
            "unitId": uid,
            "eventId": unit.get("eventId") or "",
            "type": unit.get("type") or "",
            "kind": kind,
            "humor": info["humor"],
            "conflict": info["conflict"],
            "importance": info["importance"],
            "cutKind": r.get("kind") or "",
            "reason": r.get("reason") or "",
            "independent": info["independent"],
            "meaningfulChars": info["meaningfulChars"],
            "substituteUnitId": _base_id(sub) if sub else "",
            "substituteBasis": basis,
            "substituteAccepted": bool(sub_ok),
        }
        if sub_ok:
            row["decision"] = "covered_by_retained_substitute"
            r["replaceWith"] = _base_id(sub)
            r["replacementKept"] = True
            r["repairAction"] = "covered_by_retained_substitute"
            r["representativeBasis"] = basis
            r["reason"] = ((r.get("reason") or "")
                           + "；已由保留的 %s 覆盖（%s）"
                           % (_base_id(sub), basis)).strip("；")
            actions.append(row)
            continue
        if not info["independent"]:
            row["decision"] = "not_independent_value"
            actions.append(row)
            continue
        # 高价值不等于必须整段塞进成片。笑点/冲突优先保留短事件；
        # 超过 25 秒的笑点、超过 20 秒的普通高重要度事件，如果硬保会
        # 把整条 300 秒成片挤垮，就记录为预算权衡，而不是假装它低价值。
        dur = _dur(unit)
        keep_ok = ((kind in ("humor", "conflict") and dur <= 25.0)
                   or (kind in ("narrative", "importance") and dur <= 20.0))
        if not keep_ok:
            row["decision"] = "deferred_budget_tradeoff"
            row["seconds"] = round(dur, 3)
            row["reason"] = (
                "高价值%s时长 %.1fs，目标 %.0fs 无法完整保留；"
                "记录为预算权衡，不伪装成 filler/low_value 删除"
                % ({"humor": "笑点", "conflict": "冲突",
                    "narrative": "叙事事件", "importance": "重要事件"}[kind],
                   dur, target))
            # Round110: the plan cut row must carry the real deferred reason
            # instead of the old filler/low_value label.
            r["kind"] = "other"
            r["reason"] = row["reason"]
            r["repairAction"] = "deferred_budget_tradeoff"
            actions.append(row)
            continue
        piece = dict(unit)
        piece["highValueProtected"] = True
        piece["highValueKind"] = kind
        piece["highValueReason"] = (
            "高价值%s被单标签删除且没有有效替代，恢复并纳入预算保护"
            % {"humor": "笑点", "conflict": "冲突",
               "narrative": "叙事事件", "importance": "重要事件"}[kind])
        chosen.append(piece)
        protected.add(_base_id(unit))
        cut_rows = [
            x for x in cut_rows
            if str(x.get("id") or "").split("~", 1)[0] != _base_id(unit)
        ]
        row["decision"] = "restored"
        actions.append(row)
        if ev:
            ev("保护高价值事件 %s（%s，%s）"
               % (unit.get("eventId") or uid, unit.get("type") or "",
                  kind))
    return chosen, cut_rows, actions, protected


def _restore_thread_responses(chosen, pool, understanding, cut_rows,
                              ev=None, max_results=3):
    """给单方质疑/提问补一个明确的回应事件（第110轮）。

    只处理已经进入成片、且在 120 秒内存在明确回应的事件。不把相邻
    事件硬当因果，也不恢复低价值或过长的回应。
    """
    by_event = {}
    for u in pool:
        for eid in (u.get("eventIds") or [u.get("eventId")]):
            if eid:
                by_event.setdefault(str(eid), u)
    event_by_id = {str(e.get("id")): e for e in (understanding.get("events") or [])}
    chosen = list(chosen)
    cut_rows = [dict(r) for r in (cut_rows or [])]
    actions = []
    chosen_events = set()
    for u in chosen:
        chosen_events.update(str(x) for x in (u.get("eventIds") or [u.get("eventId")]) if x)
    response_types = {"回应", "解释", "否认", "反问", "澄清", "道歉", "承认"}
    question_types = {"质疑", "提问"}
    for seq in _thread_sequences(understanding):
        if len(actions) >= int(max_results):
            break
        ids = [str(x) for x in (seq.get("eventIds") or [])]
        for qidx, qid in enumerate(ids):
            if qid not in chosen_events:
                continue
            q_unit = by_event.get(qid)
            q_event = event_by_id.get(qid) or {}
            if not q_unit:
                continue
            if not (str(q_event.get("type")) in question_types
                    or str(q_event.get("arcRole")) == "提出问题"
                    or str(q_unit.get("type")) in question_types):
                continue
            later = ids[qidx + 1:]
            if not later:
                continue
            already = []
            for x in later:
                if x not in chosen_events:
                    continue
                e = event_by_id.get(x) or {}
                if (str(e.get("type")) in response_types
                        or str(e.get("arcRole")) in response_types):
                    gap = float(e.get("start") or 0) - float(
                        q_unit.get("end") or 0)
                    if -1.0 <= gap <= 120:
                        already.append(x)
            if already:
                continue
            cands = []
            for rid in later:
                e = event_by_id.get(rid) or {}
                if not (str(e.get("type")) in response_types
                        or str(e.get("arcRole")) in response_types):
                    continue
                u = by_event.get(rid)
                if not u or _base_id(u) in {_base_id(x) for x in chosen}:
                    continue
                gap = float(e.get("start") or u.get("start") or 0) - float(
                    q_unit.get("end") or 0)
                if gap < -1.0 or gap > 120:
                    continue
                info = TG.independent_value(u)
                if not info["independent"] or _dur(u) > 60:
                    continue
                cands.append((u, info, rid, gap))
            if not cands:
                continue
            cands.sort(key=lambda row: (row[3], -row[1]["score"],
                                        row[0]["unitId"]))
            unit, info, rid, gap = cands[0]
            piece = dict(unit)
            piece["narrativeResponse"] = True
            piece["responseFor"] = qid
            piece["responseReason"] = (
                "单方质疑 %s 缺少回应，补同线程明确回应（间隔 %.1fs）"
                % (qid, max(0.0, gap)))
            piece["requires"] = [q_unit["unitId"]]
            piece["requiresReason"] = "叙事前置：被回应的质疑/提问"
            chosen.append(piece)
            chosen_events.add(rid)
            cut_rows = [
                r for r in cut_rows
                if str(r.get("id") or "").split("~", 1)[0] != _base_id(unit)
            ]
            actions.append({
                "action": "restored_thread_response",
                "thread": seq.get("topic") or "",
                "unitId": _base_id(unit),
                "eventId": rid,
                "responseFor": qid,
                "gapSeconds": round(gap, 3),
                "seconds": round(_dur(unit), 3),
                "reason": piece["responseReason"],
            })
            if ev:
                ev("补质疑回应 %s（回应 %s）" % (rid, qid))
            break
    return chosen, cut_rows, actions


def _collapse_event_pieces(pieces, base):
    """把同一事件的清理碎片合成一个完整区间，避免成片只留事件的一小段。"""
    rows = sorted([u for u in pieces if u], key=lambda x: (
        float(x.get("start") or 0), float(x.get("end") or 0), x["unitId"]))
    if not rows:
        return None
    merged = dict(rows[0])
    merged["unitId"] = base
    merged["baseUnitId"] = base
    merged["start"] = round(min(float(x["start"]) for x in rows), 3)
    merged["end"] = round(max(float(x["end"]) for x in rows), 3)
    merged["cleanupApplied"] = False
    merged["cleanupRemovedSeconds"] = 0
    merged["cleanupCuts"] = []
    merged["eventCoverageRepaired"] = True
    merged["extensionReason"] = (
        "清理把同一事件切成多段，最终只保留了一部分；恢复事件完整区间，"
        "避免关键表达被截断")
    merged["eventIds"] = list(dict.fromkeys(
        [str(x) for u in rows for x in (u.get("eventIds") or [u.get("eventId")]) if x]))
    merged["quotes"] = list(dict.fromkeys(
        [str(q) for u in rows for q in (u.get("quotes") or []) if q]))[:6]
    merged["importance"] = max(float(u.get("importance") or 0) for u in rows)
    return merged


def _repair_event_coverage(chosen, dropped, pre_fit, target, hook_id="",
                           ending_id="", protect=None, utterances=None):
    """预算把同一事件的清理碎片只留一部分时，恢复完整事件（第110轮）。

    只处理 cleanup 产生的同 base 碎片、事件原长 <=60s、缺失 <=15s 且
    覆盖率 <70% 的情况。恢复后把该事件作为整体保护，再让预算去牺牲
    其他低价值内容，而不是继续截断同一个事件。
    """
    def base_of(u):
        return str(u.get("baseUnitId") or u.get("unitId") or "")

    pre_by_base = {}
    for u in pre_fit or []:
        b = base_of(u)
        if b:
            pre_by_base.setdefault(b, []).append(u)
    chosen = list(chosen or [])
    dropped = [dict(x) for x in (dropped or [])]
    actions = []
    repaired = set()
    for base, pieces in pre_by_base.items():
        if len(pieces) < 2:
            continue
        kept = [u for u in chosen if base_of(u) == base]
        if not kept:
            continue  # 整个事件都没保留，不属于“只留一部分”
        missing = [u for u in dropped if base_of(u) == base]
        if not missing:
            continue
        orig = max(float(x["end"]) for x in pieces) - min(
            float(x["start"]) for x in pieces)
        if orig > 60:
            continue
        coverage = sum(_dur(u) for u in kept) / max(0.001, sum(_dur(u) for u in pieces))
        if coverage >= 0.70:
            continue
        missing_seconds = sum(_dur(u) for u in missing)
        if missing_seconds > 15:
            continue
        merged = _collapse_event_pieces(pieces, base)
        if not merged:
            continue
        chosen = [u for u in chosen if base_of(u) != base]
        chosen.append(merged)
        dropped = [u for u in dropped if base_of(u) != base]
        repaired.add(base)
        actions.append({
            "action": "restored_event_coverage",
            "unitId": base,
            "eventId": merged.get("eventId") or "",
            "originalSpan": [round(min(float(x["start"]) for x in pieces), 3),
                             round(max(float(x["end"]) for x in pieces), 3)],
            "keptBefore": round(sum(_dur(u) for u in kept), 3),
            "coverageBefore": round(coverage, 3),
            "missingSeconds": round(missing_seconds, 3),
            "reason": merged["extensionReason"],
        })
    if not repaired:
        return chosen, dropped, actions
    chosen, dropped2 = _fit_budget(
        chosen, target, hook_id, ending_id,
        protect=set(protect or ()) | repaired, utterances=utterances or [])
    return chosen, dropped2, actions


def _order_narrative(chosen, hook_id, ending_id, style="variety"):
    """在规范排序之后修正明确的“回应先于铺垫”关系（第110轮）。

    只处理事件自带 parentEventId、且父子都已保留的情况；不按时间相邻
    或话题相似度硬造关系。hook 不移动。
    """
    ordered = _order_canonical(chosen, hook_id, ending_id, style)
    if not any(u.get("parentEventId") for u in ordered):
        return ordered
    for _ in range(6):
        index = {}
        for i, u in enumerate(ordered):
            for eid in (u.get("eventIds") or [u.get("eventId")]):
                if eid:
                    index.setdefault(str(eid), i)
        moved = False
        for i, u in enumerate(list(ordered)):
            parent = str(u.get("parentEventId") or "")
            if not parent:
                continue
            if str(u.get("unitId")) == str(hook_id) or _base_id(u) == str(hook_id):
                continue
            child_event = str(u.get("eventId") or "")
            pi = index.get(parent)
            ci = index.get(child_event)
            if pi is None or ci is None or ci > pi:
                continue
            item = ordered.pop(ci)
            pi2 = next(
                (j for j, x in enumerate(ordered)
                 if parent in [str(e) for e in (x.get("eventIds") or [x.get("eventId")])]),
                None)
            if pi2 is None:
                ordered.insert(ci, item)
                continue
            ordered.insert(pi2 + 1, item)
            moved = True
            break
        if not moved:
            break
    return ordered


def _order(chosen, hook_id, ending_id, style):
    return _order_impl(chosen, hook_id, ending_id, style, respect_order=False)


def _order_canonical(chosen, hook_id, ending_id, style="variety"):
    """确定性排序：原片时序 + 模型指定的 hook/ending 位置。

    第101轮是“模型给什么顺序就按什么顺序”，但实测同一次请求会返回
    ["A","D"] / ["D","A"] 两种排列，成片顺序因此不稳定。取舍（选哪些）
    仍然由模型决定，顺序改为确定性规则——这也是剪辑的常规叙事顺序。

    hook 置首 / ending 置尾 只对 variety / punchy 生效；talk / calm 保持
    纯时序，避免把长访谈硬拗成短视频节奏。
    """
    chosen = sorted(chosen, key=lambda u: (round(float(u["start"]), 3),
                                          round(float(u["end"]), 3),
                                          u["unitId"]))
    if not chosen:
        return chosen
    if style not in ("variety", "punchy"):
        return chosen
    if hook_id:
        hook = next((u for u in chosen if u["unitId"] == hook_id), None)
        if hook:
            chosen = [hook] + [u for u in chosen if u is not hook]
    if ending_id:
        end = next((u for u in chosen if u["unitId"] == ending_id), None)
        if end and chosen[-1] is not end:
            chosen = [u for u in chosen if u is not end] + [end]
    return chosen


def _order_impl(chosen, hook_id, ending_id, style, respect_order=False):
    chosen = list(chosen)
    if not respect_order:
        chosen = sorted(chosen, key=lambda u: (u["start"], u["end"]))
    if not chosen:
        return chosen
    if style not in ("variety", "punchy"):
        return chosen
    if hook_id:
        hook = next((u for u in chosen if u["unitId"] == hook_id), None)
        if hook:
            chosen = [hook] + [u for u in chosen if u is not hook]
    if ending_id:
        end = next((u for u in chosen if u["unitId"] == ending_id), None)
        if end and chosen[-1] is not end:
            chosen = [u for u in chosen if u is not end] + [end]
    return chosen


_FILLER = ("那我觉得", "我觉得", "就是说", "然后", "其实", "这个", "那个",
           "所以说", "就是", "反正", "你看", "对不对", "是吧", "的话",
           "那", "嗯", "啊")


def _trim_source_overlaps(chosen, utterances, ev=None, max_rounds=24):
    """同一段原片不能被两个片段重复使用。

    第112轮实测：e3/e4 与 e5、e6 与 e7 的源区间重叠 4.1s / 5.6s，
    成片会出现同一句话播两遍。这里按价值分牺牲较低的一段：
    能贴句界裁掉重叠就裁，裁完不足原长 60% 就整段放弃，并写入审计。
    """
    items = [dict(u) for u in chosen]
    # 第112轮回归：这里只负责消除源区间重叠，不能顺手把叙事顺序改成
    # 纯时间顺序。_order_narrative 可能已经把“回应”放到父事件之后，
    # 排序只用于扫描重叠，最终必须按进入函数时的顺序返回。
    for i, item in enumerate(items):
        item["_overlapOrder"] = i
    actions = []

    def _snap_up(t, lo, hi):
        best = None
        for w in utterances or []:
            s = _num(w.get("start"))
            if lo - 0.01 <= s <= hi + 0.01 and s >= t - 0.01:
                if best is None or s < best:
                    best = s
        return best

    def _snap_down(t, lo, hi):
        best = None
        for w in utterances or []:
            e = _num(w.get("end"))
            if lo - 0.01 <= e <= hi + 0.01 and e <= t + 0.01:
                if best is None or e > best:
                    best = e
        return best

    for _ in range(max_rounds):
        items.sort(key=lambda x: (float(x["start"]), float(x["end"]),
                                  x["unitId"]))
        idx = next((i for i in range(len(items) - 1)
                    if float(items[i + 1]["start"])
                    < float(items[i]["end"]) - 0.001), None)
        if idx is None:
            break
        a, b = items[idx], items[idx + 1]
        va, vb = _value_score(a), _value_score(b)
        if va < vb - 0.02:
            victim, other, side = a, b, "end"
        elif vb < va - 0.02:
            victim, other, side = b, a, "start"
        else:
            victim, other, side = b, a, "start"
        orig = _dur(victim)
        if side == "start":
            ns = _snap_up(float(other["end"]), float(victim["start"]),
                          float(victim["end"]))
            nd = (float(victim["end"]) - ns) if ns is not None else 0.0
            if ns is not None and nd >= max(2.5, 0.6 * orig):
                victim["start"] = round(ns, 3)
                victim["overlapTrimmed"] = True
                actions.append({
                    "unitId": victim["unitId"], "eventId": victim.get("eventId"),
                    "decision": "trimmed_overlap",
                    "side": "start", "from": round(float(other["end"]), 3),
                    "to": round(ns, 3),
                    "seconds": round(nd, 3),
                    "reason": "与 %s 源区间重叠，按句界收窄" % other["unitId"],
                })
            else:
                items.remove(victim)
                actions.append({
                    "unitId": victim["unitId"], "eventId": victim.get("eventId"),
                    "decision": "dropped_overlap",
                    "seconds": round(orig, 3),
                    "overlapSeconds": round(
                        float(other["end"]) - float(victim["start"]), 3),
                    "reason": "与 %s 源区间重叠，裁完不足原长 60%%，整段放弃"
                              % other["unitId"],
                })
        else:
            ne = _snap_down(float(other["start"]), float(victim["start"]),
                            float(victim["end"]))
            nd = (ne - float(victim["start"])) if ne is not None else 0.0
            if ne is not None and nd >= max(2.5, 0.6 * orig):
                victim["end"] = round(ne, 3)
                victim["overlapTrimmed"] = True
                actions.append({
                    "unitId": victim["unitId"], "eventId": victim.get("eventId"),
                    "decision": "trimmed_overlap",
                    "side": "end", "from": round(float(other["start"]), 3),
                    "to": round(ne, 3),
                    "seconds": round(nd, 3),
                    "reason": "与 %s 源区间重叠，按句界收窄" % other["unitId"],
                })
            else:
                items.remove(victim)
                actions.append({
                    "unitId": victim["unitId"], "eventId": victim.get("eventId"),
                    "decision": "dropped_overlap",
                    "seconds": round(orig, 3),
                    "overlapSeconds": round(
                        float(victim["end"]) - float(other["start"]), 3),
                    "reason": "与 %s 源区间重叠，裁完不足原长 60%%，整段放弃"
                              % other["unitId"],
                })
        if ev and actions:
            last = actions[-1]
            ev("源区间重叠：%s %s（%.2fs）"
               % (last.get("eventId") or last.get("unitId"),
                  "收窄" if last["decision"] == "trimmed_overlap" else "放弃",
                  last.get("seconds") or 0))
    items.sort(key=lambda x: x.get("_overlapOrder", 0))
    for item in items:
        item.pop("_overlapOrder", None)
    return items, actions


def _caption(unit):
    """花字取句子里最有信息量的一小段，不取开头的语气词。

    以前直接截第一句前 14 个字，结果花字经常是"那我觉得的话就是那其他店经是"。
    现在按标点切小句，去掉语气词开头的小句，留最长的那句。
    """
    q = str((unit.get("quotes") or [""])[0] or "")
    q = re.sub(r"\s+", "", q)
    parts = [p for p in re.split(r"[，。！？、,.!?;；:：]", q) if p]
    trimmed = []
    for p in parts:
        head = p
        # 语气词常常连着叠："那我觉得的话就是那…"，一次只剥一个剥不干净
        for _ in range(4):
            cut = next((f for f in _FILLER
                        if head.startswith(f) and len(head) > len(f) + 3), None)
            if not cut:
                break
            head = head[len(cut):]
        if len(head) >= 4:
            trimmed.append(head)
    pick = max(trimmed or parts or [q], key=len)
    # 中文包袱常在后半句，超长时取尾段，别从中间截断成半句
    return (pick[-14:] if len(pick) > 18 else pick)[:14]


def _anchor_captions(segments, source_path, utterances, ev=None):
    """给每条花字钉上它在素材里真正出现的时间。

    第 113 轮之前，花字只记文本，apply 时按“片段起点 + 4 秒”摆；一句话
    被挑出来以后就丢了它原本的位置。这里用已有的词级 ASR 找回位置，
    结果写进 packagingHints.captionMeta，apply 只按锚点摆，不再猜。
    """
    try:
        from core import subtitles as SUB
    except ImportError:  # 直接跑 app/core/decide.py 时
        import subtitles as SUB  # type: ignore
    real = SUB.load_transcript(source_path)
    segs = real
    if not segs and utterances:
        segs = [{"start": float(u.get("start") or 0.0),
                 "end": float(u.get("end") or 0.0),
                 "text": str(u.get("text") or ""), "words": []}
                for u in utterances]
    # 有真实词级 ASR 时严格：找不到就不显示，避免压到别人音频上。
    # 没有 ASR（老工程 / 合成测试）时退回旧行为，交给 apply 按片段起点摆，
    # 否则这些方案会一条花字都没有。
    strict = bool(real)
    audit = []
    for s in segments:
        pack = s.get("packagingHints")
        if not isinstance(pack, dict):
            continue
        cap = str(pack.get("caption") or "").strip()
        if not cap:
            continue
        meta = SUB.locate(segs, cap, s.get("sourceStart") or 0.0,
                          s.get("sourceEnd") or 0.0)
        if meta:
            pack["captionMeta"] = meta
            audit.append({"segmentId": s.get("segmentId"),
                          "eventId": s.get("eventId"),
                          "caption": cap,
                          "status": meta.get("status"),
                          "utteranceId": meta.get("utteranceId"),
                          "sourceStart": meta.get("sourceStart"),
                          "sourceEnd": meta.get("sourceEnd")})
        else:
            if strict:
                pack["captionMeta"] = {"status": "unresolved", "text": cap}
                audit.append({"segmentId": s.get("segmentId"),
                              "eventId": s.get("eventId"),
                              "caption": cap, "status": "unresolved"})
                if ev:
                    ev("花字定位失败，按规则不显示：%s（%s）"
                       % (cap, s.get("segmentId")))
            else:
                audit.append({"segmentId": s.get("segmentId"),
                              "eventId": s.get("eventId"),
                              "caption": cap, "status": "legacy"})
    ok = sum(1 for x in audit if x.get("status") in ("exact", "fuzzy"))
    if ev and audit:
        ev("花字锚定：%d/%d 条找到原句位置" % (ok, len(audit)))
    return audit


def _build_segments(units, role_map, source_id, source_path):
    rows, cursor = [], 0.0
    for u in units:
        dur = round(_dur(u), 3)
        if dur <= 0:
            continue
        base_id = u.get("baseUnitId") or u["unitId"]
        role = (role_map.get(base_id) or {}).get("role") or ROLE_OF_TYPE.get(u["type"], "信息")
        reason = (role_map.get(base_id) or {}).get("reason") or u.get("summary") or ""
        pack = {}
        # 包装按「事件类型 + 模型给的角色」双路判断：模型把一段标成冲突/反转/高潮，
        # 但底层类型是"转述冲突"时也必须给推拉和重音，否则画面跟解说对不上。
        hot = (u["type"] in ("冲突", "现场冲突", "反转", "情绪爆发")
               or role in ("冲突", "反转", "高潮"))
        if u["type"] in PACK_TYPES or hot:
            pack["caption"] = _caption(u)
            pack["zoom"] = 1.12 if hot else 1.0
            pack["sfx"] = ("hit" if hot
                           else "laugh" if (u["type"] == "笑点" or role == "笑点") else "")
        rows.append({
            "segmentId": "s%d" % (len(rows) + 1),
            "sourceId": source_id,
            "sourcePath": source_path,
            "eventId": u["eventId"],
            "eventIds": u["eventIds"],
            "linkedEvents": [x for x in u["eventIds"] if x != u["eventId"]],
            "groupId": u["groupId"],
            "sourceStart": round(u["start"], 3),
            "sourceEnd": round(u["end"], 3),
            "timelineStart": round(cursor, 3),
            "timelineEnd": round(cursor + dur, 3),
            "trackId": "V1",
            "decision": ("auto-fill" if u.get("autoFilled")
                         else "split" if u.get("splitIndex") is not None
                         else "cleanup-trim" if u.get("cleanupApplied")
                         else "keep"),
            "role": role,
            "reason": reason[:300],
            "importance": round(float(u["importance"]), 3),
            "confidence": round(float(u.get("confidence") or 0), 3),
            "evidence": {
                "quotes": (u.get("quotes") or [])[:3],
                "visual": (u.get("visual") or [])[:1],
                "persons": u.get("personIds") or [],
                "who": u.get("who") or [],
                "emotionType": u.get("emotionType") or "unknown",
                "thread": u.get("thread") or "",
                "arcRole": u.get("arcRole") or "",
                "stage": u.get("stage") or "window",
                "recallConfirmed": bool(u.get("recallConfirmed")),
                "value": u.get("value") or {},
            },
            "transition": {"in": "cut", "duration": 0.0},
            "packagingHints": pack,
            "cleanup": ({
                "applied": True,
                "removedSeconds": u.get("cleanupRemovedSeconds"),
                "cuts": u.get("cleanupCuts") or [],
            } if u.get("cleanupApplied") else {}),
        })
        cursor += dur
    return rows


def _merge_contiguous_segments(segments):
    """把真正首尾相接、同一叙事线程的片段合成一段。

    只合并 source 上 gap≈0（<=1ms）且 thread 相同的片段：不改变总时长，
    不跨话题，不引入额外画面。时间上不连续的片段只做事件级组接，
    绝不为了“段数少”把中间内容拼进来。
    """
    rows = [dict(s) for s in (segments or [])]
    if len(rows) < 2:
        return rows
    out = [rows[0]]
    for cur in rows[1:]:
        prev = out[-1]
        gap = float(cur.get("sourceStart") or 0) - float(
            prev.get("sourceEnd") or 0)
        same_thread = (str((prev.get("evidence") or {}).get("thread") or "")
                       and (prev.get("evidence") or {}).get("thread")
                       == (cur.get("evidence") or {}).get("thread"))
        same_group = (prev.get("groupId") and prev.get("groupId")
                      == cur.get("groupId"))
        if (abs(gap) <= 0.001 and (same_thread or same_group)
                and prev.get("sourceId") == cur.get("sourceId")):
            prev["sourceEnd"] = cur.get("sourceEnd")
            prev["eventIds"] = list(dict.fromkeys(
                (prev.get("eventIds") or []) + (cur.get("eventIds") or [])))
            prev["linkedEvents"] = [x for x in prev["eventIds"]
                                    if x != prev.get("eventId")]
            prev["importance"] = max(float(prev.get("importance") or 0),
                                     float(cur.get("importance") or 0))
            prev["confidence"] = max(float(prev.get("confidence") or 0),
                                     float(cur.get("confidence") or 0))
            prev["reason"] = ((str(prev.get("reason") or "") + " / "
                               + str(cur.get("reason") or ""))[:300])
            ev = prev.setdefault("evidence", {})
            cev = cur.get("evidence") or {}
            ev["quotes"] = list(dict.fromkeys(
                (ev.get("quotes") or []) + (cev.get("quotes") or [])))[:6]
            ev["persons"] = list(dict.fromkeys(
                (ev.get("persons") or []) + (cev.get("persons") or [])))
            prev["mergedFrom"] = list(dict.fromkeys(
                (prev.get("mergedFrom") or [prev.get("segmentId")])
                + [cur.get("segmentId")]))
        else:
            out.append(cur)
    # 时间线必须连续：按合并后的实际时长重排。
    cursor = 0.0
    for i, s in enumerate(out, 1):
        dur = float(s.get("sourceEnd") or 0) - float(s.get("sourceStart") or 0)
        s["segmentId"] = "s%d" % i
        s["timelineStart"] = round(cursor, 3)
        s["timelineEnd"] = round(cursor + dur, 3)
        cursor += dur
    return out


def _annotate_narrative(segments):
    """给片段挂叙事事件 id：同一 thread 的连续片段属于同一事件。

    不合并媒体，只建立事件级组接关系，供报告、审计和后续剪辑使用。
    """
    groups = []
    current = None
    for s in segments or []:
        thread = str((s.get("evidence") or {}).get("thread") or "")
        key = thread or ("seg:" + str(s.get("segmentId")))
        start = float(s.get("sourceStart") or 0)
        prev_end = (float(s.get("sourceEnd") or 0)
                    if current and current["segments"] else None)
        if (current is not None and current["key"] == key
                and prev_end is not None
                and start - current["lastEnd"] <= 120.0):
            current["segments"].append(s.get("segmentId"))
            current["lastEnd"] = float(s.get("sourceEnd") or 0)
        else:
            current = {"key": key, "thread": thread,
                       "segments": [s.get("segmentId")],
                       "start": start,
                       "lastEnd": float(s.get("sourceEnd") or 0)}
            groups.append(current)
    for i, g in enumerate(groups, 1):
        g["id"] = "nev%03d" % i
        g["start"] = round(g["start"], 3)
        g["end"] = round(g["lastEnd"], 3)
        g.pop("lastEnd", None)
        g.pop("key", None)
        for idx, sid in enumerate(g["segments"], 1):
            seg = next((x for x in segments if x.get("segmentId") == sid),
                       None)
            if seg is not None:
                seg["narrativeEventId"] = g["id"]
                seg["narrativeIndex"] = idx
    for g in groups:
        g["segments"] = [x for x in g["segments"] if x]
        g["segmentCount"] = len(g["segments"])
        g["seconds"] = round(sum(
            float(s.get("sourceEnd") or 0) - float(s.get("sourceStart") or 0)
            for s in segments if s.get("narrativeEventId") == g["id"]), 3)
    return groups


def _narrative_metrics(segments, groups):
    segs = segments or []
    groups = groups or []
    total = sum(float(s.get("timelineEnd") or 0)
                - float(s.get("timelineStart") or 0) for s in segs)
    short = sum(1 for s in segs
                if float(s.get("timelineEnd") or 0)
                - float(s.get("timelineStart") or 0) < 3.0)
    isolated = 0
    incomplete = 0
    for g in groups:
        rows = [s for s in segs
                if s.get("narrativeEventId") == g.get("id")]
        if len(rows) == 1:
            arc = str((rows[0].get("evidence") or {}).get("arcRole") or "")
            prev_thread = None
            nxt_thread = None
            idx = segs.index(rows[0])
            if idx > 0:
                prev_thread = (segs[idx - 1].get("evidence") or {}).get("thread")
            if idx + 1 < len(segs):
                nxt_thread = (segs[idx + 1].get("evidence") or {}).get("thread")
            if ((prev_thread != g.get("thread"))
                    and (nxt_thread != g.get("thread"))):
                isolated += 1
            if arc in ("提出问题", "铺垫", "冲突"):
                incomplete += 1
    return {
        "segments": len(segs),
        "narrativeEvents": len(groups),
        "avgSegmentSeconds": round(total / len(segs), 3) if segs else 0.0,
        "avgEventSeconds": round(total / len(groups), 3) if groups else 0.0,
        "shortSegments": short,
        "isolatedSegments": isolated,
        "incompleteDialogues": incomplete,
        "fragmentation": round(len(segs) / len(groups), 3) if groups else 0.0,
    }


def _plan_id(source_id, target, style, segments, extra):
    raw = "|".join([str(source_id), "%.1f" % target, style, str(extra or ""),
                    ",".join("%s:%.2f-%.2f" % (s["eventId"], s["sourceStart"], s["sourceEnd"])
                             for s in segments)])
    return "p_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def plan_fingerprint(plan):
    """成片结构指纹：只看事件、原片区间、时间线区间和总时长。"""
    segs = plan.get("segments") or []
    raw = "|".join(
        "%s:%.3f-%.3f:%.3f-%.3f" % (s.get("eventId"), float(s.get("sourceStart") or 0),
                                    float(s.get("sourceEnd") or 0),
                                    float(s.get("timelineStart") or 0),
                                    float(s.get("timelineEnd") or 0))
        for s in segs)
    raw += "|dur=%.3f|n=%d" % (
        float((plan.get("summary") or {}).get("duration") or 0), len(segs))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _cut_rows(picked, by_id):
    """把模型的 cut 归一成方案里的删除记录。

    第104轮实测：模型一旦真的返回非空 cut，旧代码用 r["id"] 取不到键
    （行里只有 eventId）会直接 KeyError，整次决策崩掉。这里统一由
    一个函数生成，保证 id / eventId 同时存在，并带上契约要求的 kind。
    """
    rows = []
    for c in picked.get("cut") or []:
        uid = c.get("id")
        u = by_id.get(uid)
        if not u:
            continue
        kind = c.get("kind") or "other"
        original = ""
        # 第112轮：模型常把「感谢礼物」写成 low_value/filler。内容功能
        # 已经证明是 gift_thanks 时统一归到 broadcast_ops，统计才可信；
        # 只改分类标签，不改删除决定。
        if (u.get("ops") or {}).get("function") == "gift_thanks" \
                and kind in ("low_value", "filler"):
            original, kind = kind, "broadcast_ops"
        row = {"id": uid,
               "eventId": next((e for e in u.get("eventIds") or []), ""),
               "start": u.get("start"),
               "end": u.get("end"),
               "kind": kind,
               "replaceWith": (c.get("replacementUnits") or [""])[0],
               "reason": c.get("reason") or ""}
        if original:
            row["kindOriginal"] = original
        rows.append(row)
    return rows


def _snapshot_row(u, i):
    """候选快照里只放会影响取舍的稳定字段。

    顺序、时间、类型、重要度、叙事关系、take 组全部进来；摘要原文不进，
    只留指纹，避免把整份转写复制多份。
    """
    return {
        "order": i + 1,
        "unitId": u["unitId"],
        "eventId": u.get("eventId"),
        "eventIds": list(u.get("eventIds") or []),
        "groupId": u.get("groupId"),
        "start": round(float(u.get("start") or 0), 3),
        "end": round(float(u.get("end") or 0), 3),
        "type": u.get("type"),
        "importance": round(float(u.get("importance") or 0), 4),
        "confidence": round(float(u.get("confidence") or 0), 3),
        "thread": u.get("thread") or "",
        "arcRole": u.get("arcRole") or "",
        "prevUnitId": u.get("prevUnitId") or "",
        "nextUnitId": u.get("nextUnitId") or "",
        "requires": list(u.get("requires") or []),
        "prevRelation": u.get("prevRelation") or "",
        "contextTier": u.get("contextTier") or "",
        "takeGroupId": u.get("takeGroupId") or "",
        "takeGroupRole": u.get("takeGroupRole") or "",
        "quotesSha1": hashlib.sha1(
            ("\n".join(str(x) for x in (u.get("quotes") or []))
             or str(u.get("summary") or "")).encode("utf-8")).hexdigest()[:16],
    }


def decision_snapshot(units, target, style, extra, understanding_sha):
    """构造可审计的决策输入快照，并返回输入指纹。"""
    snap = {
        "schema": SNAPSHOT_VERSION,
        "understandingSha256": understanding_sha or "",
        "target": round(float(target), 3),
        "style": style,
        "extra": str(extra or ""),
        "model": MODEL,
        "temperature": DECISION_TEMPERATURE,
        "topP": DECISION_TOP_P,
        "seed": DECISION_SEED,
        "promptVersion": PROMPT_VERSION,
        "candidateCount": len(units),
        "candidates": [_snapshot_row(u, i) for i, u in enumerate(units)],
    }
    raw = json.dumps(snap, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return snap, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _expected_call_keys(units):
    if len(units) <= 90:
        return ["single"]
    return ["chunk%03d" % i for i in range(1, (len(units) + 59) // 60 + 1)]


def _cache_dir(out_dir):
    p = Path(out_dir) / "decisions"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_params(target, style, extra):
    return {
        "target": round(float(target), 3),
        "style": style,
        "extra": str(extra or ""),
        "model": MODEL,
        "temperature": DECISION_TEMPERATURE,
        "topP": DECISION_TOP_P,
        "seed": DECISION_SEED,
        "promptVersion": PROMPT_VERSION,
        "snapshotVersion": SNAPSHOT_VERSION,
    }


def _load_decision_cache(out_dir, input_sha, expected_keys, target, style,
                         extra):
    p = _cache_dir(out_dir) / ("%s.json" % input_sha[:32])
    if not p.exists():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if obj.get("schema") != CACHE_SCHEMA:
        return None
    if obj.get("inputSha256") != input_sha:
        return None
    if obj.get("params") != _cache_params(target, style, extra):
        return None
    calls = obj.get("calls") or {}
    if not calls:
        return None
    # 第107轮：补齐调用是动态产生的，缓存里可能多出 *-fillN。
    # 只要基础块齐全就允许复用；补不补由本次实际漏答决定。
    for k in expected_keys:
        if not isinstance(calls.get(k), dict) or not calls[k].get("raw"):
            return None
    return obj


def _save_decision_cache(out_dir, input_sha, params, calls, plan, generation):
    """保存本次模型响应，并把每一代放进 history 供差异分析。"""
    if not calls:
        return ""
    raw_sha = hashlib.sha1(
        "".join(str((calls.get(k) or {}).get("rawSha1") or "")
                for k in sorted(calls)).encode("utf-8")).hexdigest()[:10]
    obj = {
        "schema": CACHE_SCHEMA,
        "inputSha256": input_sha,
        "params": params,
        "generation": int(generation),
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "rawSetSha1": raw_sha,
        "calls": calls,
        "planId": plan.get("planId"),
        "result": {
            "segments": (plan.get("summary") or {}).get("segments"),
            "duration": (plan.get("summary") or {}).get("duration"),
        },
    }
    root = _cache_dir(out_dir)
    cur = root / ("%s.json" % input_sha[:32])
    tmp = cur.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, cur)
    hist = root / "history"
    hist.mkdir(exist_ok=True)
    hp = hist / ("%s-g%03d-%s.json"
                 % (input_sha[:12], int(generation), raw_sha))
    hp.write_text(json.dumps(obj, ensure_ascii=False, indent=1),
                  encoding="utf-8")
    return str(hp)


def _generation_from_cache(cache):
    try:
        return int(cache.get("generation") or 0) + 1
    except Exception:  # noqa: BLE001
        return 1


def _cleanup_plan(understanding, chosen, protect_ids, ev):
    """在最终候选范围内跑九阶段清理，返回 cuts（不直接改工程）。"""
    segs = understanding.get("utterances") or []
    if not segs:
        return {"ok": False, "error": "没有文字稿，跳过清理", "cuts": []}
    try:
        from core import cleanup as C
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                "cuts": []}
    # 第106轮：不在 cleanup.build 里整段屏蔽 core/setup，否则选中的
    # 全是核心段时九阶段清理永远 0 落地（实测 60 分钟三连跑都是 0）。
    # 核心台词的保护放在 _apply_cleanup_units：core/setup 只接受
    # kind=="pause" 的删除，filler/stutter/repeat 一律跳过。
    ranges = []
    try:
        res = C.build(segs, asset_id=str(
            (understanding.get("material") or {}).get("id") or ""),
            protect_ranges=ranges, compact=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                "cuts": []}
    cuts = res.get("cuts") or []
    ev("九阶段清理：%d 条候选删除（保护 %d 段核心/前置）"
       % (len(cuts), len(ranges)))
    return {"ok": bool(res.get("ok")), "error": res.get("error") or "",
            "cuts": cuts, "stats": res.get("stats") or {},
            "protectedRanges": len(ranges)}


def _subtract_spans(start, end, cuts):
    """从 [start,end] 里扣掉 cuts，返回剩余片段和命中的 cuts。"""
    rows = []
    for c in cuts:
        a = max(start, float(c.get("start") or 0))
        b = min(end, float(c.get("end") or 0))
        if b - a > 0.02:
            rows.append((a, b, c))
    if not rows:
        return [(start, end)], []
    rows.sort(key=lambda x: (x[0], x[1]))
    merged, hits = [], []
    for a, b, c in rows:
        hits.append(c)
        if merged and a <= merged[-1][1] + 0.02:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    pieces, cur = [], start
    for a, b in merged:
        if a - cur > 0.02:
            pieces.append((cur, a))
        cur = max(cur, b)
    if end - cur > 0.02:
        pieces.append((cur, end))
    return pieces, hits


def _apply_cleanup_units(chosen, cuts, protect_ids, audit, keep_whole=None):
    """把清理建议落到最终候选上。

    核心/前置只允许删停顿（不删台词）；其余段可以删水词/口误/重复。
    任何会把一段剪成 <0.6s 碎片或整体 <1s 的清理都跳过，宁可留一句。
    """
    protect_ids = set(protect_ids or ())
    keep_whole = set(keep_whole or ())
    out, applied, skipped_core, skipped_unsafe = [], 0, 0, 0
    shrunk_pauses = 0
    removed = 0.0
    hits = []
    for u in chosen:
        if u.get("cleanupApplied") or not cuts:
            out.append(u)
            continue
        base = u.get("baseUnitId") or u["unitId"]
        if base in keep_whole:
            out.append(u)
            continue
        start, end = float(u["start"]), float(u["end"])
        relevant = [c for c in cuts
                    if float(c.get("start") or 0) < end - 0.02
                    and float(c.get("end") or 0) > start + 0.02]
        if not relevant:
            out.append(u)
            continue
        core = (base in protect_ids or u.get("contextTier") in ("core", "setup")
                or u.get("narrativeCore"))
        if core:
            # 核心/必要前置不删台词；停顿也不整段删，只缩短一半，
            # 保留人物呼吸和表演节奏（第107轮）。
            keep = []
            for c in relevant:
                if c.get("kind") != "pause":
                    skipped_core += 1
                    continue
                dur = float(c.get("end") or 0) - float(c.get("start") or 0)
                if dur < 0.4:
                    skipped_core += 1
                    continue
                c2 = dict(c)
                c2["start"] = round(float(c["start"]) + dur * 0.25, 3)
                c2["end"] = round(float(c["end"]) - dur * 0.25, 3)
                c2["shrunkPause"] = True
                keep.append(c2)
            relevant = keep
        if not relevant:
            out.append(u)
            continue
        pieces, hits = _subtract_spans(start, end, relevant)
        total_after = sum(b - a for a, b in pieces)
        if (not pieces or total_after < 1.0
                or any(b - a < 0.6 for a, b in pieces)):
            skipped_unsafe += len(relevant)
            out.append(u)
            continue
        removed_here = round((end - start) - total_after, 3)
        if removed_here < 0.08:
            out.append(u)
            continue
        applied += len(hits)
        shrunk_pauses += sum(1 for c in hits if c.get("shrunkPause"))
        removed += removed_here
        reasons = sorted({r for c in hits for r in (c.get("reasons") or
                                                    [c.get("kind") or ""]) if r})
        audit["byReason"] = audit.get("byReason") or {}
        for r in reasons:
            audit["byReason"][r] = audit["byReason"].get(r, 0) + 1
        for i, (a, b) in enumerate(pieces):
            piece = dict(u)
            piece["baseUnitId"] = base
            piece["unitId"] = base if len(pieces) == 1 else "%s~c%d" % (base, i + 1)
            piece["start"] = round(a, 3)
            piece["end"] = round(b, 3)
            piece["cleanupApplied"] = True
            piece["cleanupRemovedSeconds"] = removed_here
            piece["cleanupCuts"] = [{
                "start": round(float(c.get("start") or 0), 3),
                "end": round(float(c.get("end") or 0), 3),
                "kind": c.get("kind"),
                "reasons": (c.get("reasons") or [])[:4],
            } for c in hits[:8]]
            out.append(piece)
    audit.update({
        "appliedCuts": int(audit.get("appliedCuts") or 0) + applied,
        "removedSeconds": round(float(audit.get("removedSeconds") or 0)
                                + removed, 3),
        "skippedCoreSpeech": int(audit.get("skippedCoreSpeech") or 0)
                             + skipped_core,
        "skippedUnsafe": int(audit.get("skippedUnsafe") or 0)
                         + skipped_unsafe,
        "shrunkPauses": int(audit.get("shrunkPauses") or 0) + shrunk_pauses,
        "pieces": len(out),
    })
    return out


def _coverage_audit(kept, chosen, cut_rows, take_folded, dropped, contract):
    """给每个未入选候选一个可追溯原因，不再只给 uncovered 数字。"""
    chosen_bases = {u.get("baseUnitId") or u["unitId"] for u in chosen}
    cut_map = {str(r.get("id")): r for r in (cut_rows or [])}
    drop_ids = {u["unitId"] for u in (dropped or [])}
    take_removed = {}
    for g in (take_folded or []):
        for rid in (g.get("removed") or []):
            take_removed[rid] = g.get("takeGroupId") or ""
    omitted = set((contract or {}).get("uncoveredIds") or [])
    counts, rows = {}, []
    for u in kept:
        uid = u["unitId"]
        if uid in chosen_bases:
            continue
        if uid in take_removed:
            why, detail = "take_group_duplicate", take_removed[uid]
        elif uid in cut_map:
            row = cut_map[uid]
            why = "llm_cut:" + str(row.get("kind") or "other")
            detail = row.get("reason") or ""
        elif uid in drop_ids:
            why, detail = "budget_drop", "超出目标预算，最小超额裁剪丢弃"
        elif uid in omitted:
            why, detail = "model_omitted", "模型没有给出 keep/cut 决定"
        elif float(u.get("importance") or 0) < 0.25:
            why, detail = "low_value", "重要度低于 0.25"
        elif (u.get("requires") and not any(
                rid in chosen_bases for rid in u["requires"])):
            why, detail = "context_only", "只作为前置，后文未入选"
        else:
            why, detail = "not_selected", "模型未选，且不是预算/重复原因"
        counts[why] = counts.get(why, 0) + 1
        rows.append({
            "unitId": uid, "eventId": u.get("eventId"),
            "start": u.get("start"), "end": u.get("end"),
            "type": u.get("type"),
            "importance": round(float(u.get("importance") or 0), 3),
            "contextTier": u.get("contextTier") or "",
            "reason": why, "detail": str(detail)[:160],
        })
    tier_counts = {}
    for u in chosen:
        tier = u.get("contextTier") or "unknown"
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
    return {
        "candidates": len(kept),
        "selected": len(chosen_bases),
        "coveragePct": round(len(chosen_bases) / len(kept) * 100, 1)
                       if kept else 0.0,
        "uncoveredCount": int((contract or {}).get("uncoveredCount") or 0),
        "counts": counts,
        "chosenTiers": tier_counts,
        "rows": rows,
    }


def _final_validate(segments, chosen, cut_ids, kept, hook_id, ending_id,
                    protect, target, total, cut_rows=None, groups=None):
    """最终约束校验：结构、precedence、预算、引用合法性。"""
    errors, checks = [], {}
    ids = {u["unitId"] for u in chosen}
    bases = {u.get("baseUnitId") or u["unitId"] for u in chosen}
    checks["segmentsPositive"] = all(
        float(s["sourceEnd"]) > float(s["sourceStart"]) for s in segments)
    if not checks["segmentsPositive"]:
        errors.append("segment_non_positive_duration")
    checks["timelineContinuous"] = True
    cursor = 0.0
    for s in segments:
        if abs(float(s["timelineStart"]) - cursor) > 0.02:
            checks["timelineContinuous"] = False
            errors.append("timeline_gap:%s" % s["segmentId"])
            break
        cursor = float(s["timelineEnd"])
    checks["cutRespected"] = not (bases & set(cut_ids or ()))
    if not checks["cutRespected"]:
        errors.append("cut_id_still_selected")
    checks["hookPresent"] = (not hook_id) or hook_id in bases
    checks["endingPresent"] = (not ending_id) or ending_id in bases
    if not checks["hookPresent"]:
        errors.append("hook_missing")
    if not checks["endingPresent"]:
        errors.append("ending_missing")
    missing = []
    by_base = {}
    for u in chosen:
        by_base.setdefault(u.get("baseUnitId") or u["unitId"], u)
    for u in by_base.values():
        for rid in (u.get("requires") or []):
            if rid not in bases:
                missing.append({"unitId": u["unitId"], "requires": rid})
    checks["precedenceComplete"] = not missing
    if missing:
        errors.append("precedence_missing:%d" % len(missing))
    hard = max(target * 1.08, target + 4)
    checks["overHardLimit"] = total > hard + 0.5
    checks["underTarget85"] = total < target * 0.85
    live_protect = {rid for rid in (protect or ())
                    if any(rid in (u.get("requires") or []) for u in chosen)}
    checks["protectedIntact"] = all(rid in bases for rid in live_protect)
    if not checks["protectedIntact"]:
        errors.append("protected_antecedent_missing")
    checks["candidateIdsValid"] = all(
        (u.get("baseUnitId") or u["unitId"]) in
        {x["unitId"] for x in kept} for u in chosen)
    if not checks["candidateIdsValid"]:
        errors.append("unknown_candidate_id")
    # 第110轮硬性不变量：duplicate_removed => valid_representative_in_final_selection
    pool_bases = {u.get("baseUnitId") or u["unitId"] for u in kept}
    group_by_uid = {}
    for g in (groups or []):
        gid = str(g.get("takeGroupId") or "")
        for uid in (g.get("unitIds") or []):
            group_by_uid[str(uid).split("~", 1)[0]] = gid
    take_errors = []
    for r in (cut_rows or []):
        kind = str(r.get("kind") or "").lower()
        rep = str(r.get("replaceWith") or "")
        if not rep and kind == "duplicate":
            named = re.findall(r"(?<![0-9A-Za-z])u[0-9a-f]{8,}",
                               str(r.get("reason") or ""))
            rep = named[0] if named else ""
        if kind != "duplicate" and not rep:
            continue
        uid = str(r.get("id") or "")
        rep_base = rep.split("~", 1)[0]
        if not rep or rep_base not in pool_bases:
            take_errors.append("duplicate_representative_missing:%s" % uid)
            continue
        if rep_base not in bases:
            take_errors.append("duplicate_representative_not_chosen:%s" % uid)
            continue
        if rep_base in set(cut_ids or ()) or rep in set(cut_ids or ()):
            take_errors.append("duplicate_representative_cut:%s" % uid)
            continue
        uid_base = uid.split("~", 1)[0]
        gid_a = group_by_uid.get(uid_base)
        gid_b = group_by_uid.get(rep_base)
        if gid_a and gid_b and gid_a != gid_b:
            take_errors.append("duplicate_representative_not_same_group:%s" % uid)
    checks["takeRepresentativesValid"] = not take_errors
    if take_errors:
        errors.extend(take_errors[:10])
    return {"ok": not errors, "errors": errors[:20],
            "checks": checks, "precedenceMissing": missing[:20],
            "takeErrors": take_errors[:20],
            "hardLimit": round(hard, 3), "total": round(total, 3)}


def build(source, transcript=None, target=0.0, style="variety", extra="",
          use_llm=True, on_event=None, record=True, replay=None,
          reuse=True, refresh=False):
    """读 understanding → 产出 edit_decision。失败返回 {ok:False,error}。

    target: 目标成片秒数。<=0 或留空 = 不预设，按素材里真正有分量的内容
            自动定（见 auto_target）。显式填了数字就完全按用户的。
    replay: 决策记录里的 llm.calls（{key: call}）。给了就按记录里的原始响应
            重算，不再请求模型——用来证明“同样的模型响应 → 同样的方案”。
    record: 是否落一份 <planId>.decision.json（模型原始输出、候选顺序、
            取舍理由、时间线、指纹）。
    """
    t_begin = time.time()
    ev = on_event or (lambda m: None)
    # target<=0 表示「不预设」：等候选算完，由 auto_target() 按素材定。
    auto_t = bool(_num(target, 0) <= 0)
    target = (0.0 if auto_t else max(10.0, min(3600.0, _num(target, 180.0))))
    style = str(style or "variety").strip().lower()
    if style not in ("variety", "talk", "punchy", "calm"):
        style = "variety"
    source = str(source or "").strip()
    if not source:
        return {"ok": False, "error": "没有素材路径"}
    resolved = resolve_source(source) or source
    U = _understanding()
    if not resolve_source(resolved):
        # 素材本身不在盘上：理解结果里的路径同样不可信，别硬跑探针
        return {"ok": False, "error": "找不到素材文件：%s" % source}
    try:
        u = U.load(resolved)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "读理解结果失败：%s" % exc}
    if not u:
        return {"ok": False,
                "error": "这条素材还没有理解结果。先跑 understand_material。"}
    m = u.get("material") or {}
    duration = _num(m.get("duration")) or 0.0
    if duration <= 0:
        return {"ok": False, "error": "理解结果里没有有效时长"}
    if not resolve_source(m.get("path") or ""):
        return {"ok": False,
                "error": "原素材文件不存在：%s" % (m.get("path") or source)}

    ev("读理解结果：%d 个事件 / %d 个窗口" % (len(u.get("events") or []),
                                          len(u.get("windows") or [])))
    units, bad = _units(u, duration)
    if not units:
        return {"ok": False,
                "error": "理解结果里没有可用的时间事件",
                "invalidEvents": bad[:20]}
    # 去重 + 打分
    kept = []
    for unit in sorted(units, key=lambda x: (round(float(x["start"]), 3),
                                             round(float(x["end"]), 3),
                                             x["unitId"])):
        unit["importance"] = _score(unit, kept, style)
        # 低价值且无证据的段直接不进候选
        if unit["importance"] < 0.12 and not unit.get("quotes"):
            continue
        kept.append(unit)
    if not kept:
        return {"ok": False, "error": "事件价值都过低，无法形成方案"}
    take_groups_found = TG.build(kept)
    _annotate_tiers(kept)

    # 不预设时长：按素材里够格的内容算目标秒数（可追溯，写进 budgetReport）
    auto_target_info = {}
    if auto_t:
        auto_target_info = auto_target(kept, duration)
        target = float(auto_target_info["target"] or 0.0)
        if target <= 0:
            return {"ok": False, "error": "素材里没有可用的内容事件"}
        ev("未指定时长：按素材内容定 %.0f 秒（价值分 ≥ %.2f 的 %d 段，"
           "上限素材的 %d%%）"
           % (target, auto_target_info.get("valueBar") or 0,
              auto_target_info.get("usedUnits") or 0,
              int(AUTO_TARGET_SHARE * 100)))

    store = U.store_dir(m)
    understanding_path = store / "understanding.json"
    understanding_sha = _sha256_file(understanding_path)
    snapshot, input_sha = decision_snapshot(
        kept, target, style, extra, understanding_sha)
    expected_keys = _expected_call_keys(kept)
    cache_obj = None
    if use_llm and replay is None:
        cache_obj = _load_decision_cache(
            store, input_sha, expected_keys, target, style, extra)
    cache_hit = bool(cache_obj) and bool(reuse) and not refresh
    cache_calls = (cache_obj or {}).get("calls") if cache_hit else None
    generation = (_generation_from_cache(cache_obj) if cache_obj else 1)
    ev("决策输入指纹 %s（%d 候选，缓存%s）"
       % (input_sha[:12], len(kept),
          "命中" if cache_hit else "未命中"))

    llm_note = ""
    per = {}
    hook_id = ending_id = ""
    cut_rows = []
    llm_calls = []
    llm_used = False
    # 第104轮：综艺/高能风格启用剪映式全量取舍契约；talk/calm 保持宽松，
    # 避免口播清理场景被“每个候选都必须二选一”绑死。
    strict_contract = style in ("variety", "punchy")
    contract_audit = {}
    content_audit = []
    try:
        inc_log = str(U.store_dir(m) / "llm_incidents.jsonl")
    except Exception:  # noqa: BLE001
        inc_log = ""
    if use_llm:
        try:
            picked, why = _llm_pick(kept, int(target), style, extra, ev,
                                    sink=llm_calls,
                                    replay=cache_calls if cache_calls else replay,
                                    log_path=inc_log, strict=strict_contract,
                                    verify_prompt=cache_hit)
        except Exception as exc:  # noqa: BLE001
            picked, why = None, "%s: %s" % (type(exc).__name__, exc)
        if picked:
            llm_used = True
            by_id = {x["unitId"]: x for x in kept}
            ordered = [by_id[row["id"]] for row in picked["keep"] if row["id"] in by_id]
            per = {row["id"]: {"role": row.get("role"), "reason": row.get("reason")}
                   for row in picked["keep"]}
            # 第112轮：内容功能与语义裁切在进入排序前落到候选上，
            # 后面的预算、清理、时间线都按裁切后的真实区间走。
            for row in picked["keep"]:
                unit = by_id.get(row["id"])
                if not unit:
                    continue
                unit["modelFunction"] = str(row.get("function") or "")
                unit["modelReason"] = str(row.get("reason") or "")
                trimmed = _apply_trim(unit, row.get("trim"),
                                      u.get("utterances") or [], ev)
                if trimmed:
                    unit.update(trimmed)
                    content_audit.append({
                        "unitId": unit["unitId"],
                        "eventId": unit.get("eventId") or "",
                        "decision": "trimmed_mixed_content",
                        "requested": trimmed["trimRequested"],
                        "applied": [trimmed["start"], trimmed["end"]],
                        "from": trimmed["trimmedFrom"],
                        "reason": "模型判定为混合内容，只保留有效子区间",
                    })
                    continue
                # 模型没给 trim、但这段本来就是「大半在谢礼物、中间夹一句正事」，
                # 程序按内容句边界收窄，避免运营部分整段占时长。
                ops = unit.get("ops") or {}
                if (ops.get("function") == "mixed"
                        and float(ops.get("opsRatio") or 0) >= 0.5
                        and str(row.get("function") or "")
                        not in ("mainline", "conflict")):
                    auto = _apply_trim(unit, ops.get("suggestedTrim"),
                                       u.get("utterances") or [], ev)
                    if auto:
                        unit.update(auto)
                        content_audit.append({
                            "unitId": unit["unitId"],
                            "eventId": unit.get("eventId") or "",
                            "decision": "auto_trimmed_mixed_content",
                            "applied": [auto["start"], auto["end"]],
                            "from": auto["trimmedFrom"],
                            "opsRatio": ops.get("opsRatio"),
                            "reason": "运营占比过半且模型未给裁切，按内容句边界收窄",
                        })
            hook_id = picked.get("hook") if picked.get("hook") in by_id else ""
            ending_id = picked.get("ending") if picked.get("ending") in by_id else ""
            cut_rows = _cut_rows(picked, by_id)
            contract_audit = dict(picked.get("contract") or {})
            contract_audit["llmUsed"] = True
            llm_note = picked.get("notes") or ""
            # 第102轮：取舍归模型，顺序归规则（原片时序 + hook/ending）。
            # 模型对同一批 id 会返回不同排列，顺序若跟着模型走，成片就不稳定。
            chosen = _order_canonical(ordered, hook_id, ending_id, style)
            _annotate_tiers(chosen, hook_id, ending_id, per)
        else:
            chosen, why2 = _fallback(kept, target, style)
            llm_note = "回退规则：" + (why or why2)
            contract_audit = {"version": CC.DECISION_VERSION,
                              "strict": False, "llmUsed": False,
                              "fallbackReason": (why or why2)[:200]}
    else:
        chosen, why2 = _fallback(kept, target, style)
        llm_note = "规则模式：" + why2
        contract_audit = {"version": CC.DECISION_VERSION, "strict": False,
                          "llmUsed": False, "fallbackReason": "规则模式"}

    # 第105轮：先补叙事前置，再折叠高置信 take 组。顺序不能反：
    # 前置段不能被当成“重复内容”折掉，否则后文还是孤立一句。
    chosen, antecedents_added, antecedent_overrides = _ensure_antecedents(
        chosen, kept, cut_rows, ev)
    for x in antecedents_added:
        per.setdefault(x["unitId"], {
            "role": "铺垫",
            "reason": "叙事前置（后续 %s 需要它）" % x.get("antecedentFor"),
        })
    antecedent_ids = {x["unitId"] for x in antecedents_added}
    chosen, cut_rows, take_folded = TG.collapse(
        chosen, take_groups_found, cut_rows, protect=antecedent_ids)
    _annotate_tiers(chosen, hook_id, ending_id, per)
    # 第110轮：collapse 只处理“组内已有 >=2 个成员”的情况；整组无人保留、
    # 或代表被后续预算删掉时，必须由 reconcile 补代表或撤销重复声明。
    chosen, cut_rows, take_repair = TG.reconcile(
        chosen, take_groups_found, cut_rows, kept, protect=antecedent_ids)
    _annotate_tiers(chosen, hook_id, ending_id, per)
    chosen_bases_now = {x.get("baseUnitId") or x["unitId"] for x in chosen}
    core_required = set()
    for x in chosen:
        if x.get("contextTier") == "core":
            for rid in (x.get("requires") or []):
                if rid in chosen_bases_now:
                    core_required.add(rid)
    narrative_protect = set(antecedent_ids) | core_required
    before_cleanup_seconds = round(sum(_dur(x) for x in chosen), 3)
    cleanup_res = _cleanup_plan(u, chosen, antecedent_ids, ev)
    cleanup_audit = {
        "ok": bool(cleanup_res.get("ok")),
        "error": cleanup_res.get("error") or "",
        "stats": cleanup_res.get("stats") or {},
        "protectedRanges": int(cleanup_res.get("protectedRanges") or 0),
        "candidateCuts": len(cleanup_res.get("cuts") or []),
        "appliedCuts": 0, "removedSeconds": 0.0,
        "skippedCoreSpeech": 0, "skippedUnsafe": 0,
        "shrunkPauses": 0,
        "byReason": {}, "pieces": 0,
    }
    if cleanup_res.get("ok"):
        chosen = _apply_cleanup_units(
            chosen, cleanup_res.get("cuts") or [], narrative_protect,
            cleanup_audit, keep_whole={hook_id, ending_id})
    cleanup_after_chosen = round(sum(_dur(x) for x in chosen), 3)
    cut_ids = {r["id"] for r in cut_rows}
    base_before_topup = list(chosen)
    chosen, auto_filled = _topup(chosen, kept, target, hook_id, ending_id,
                                 exclude=cut_ids)
    if auto_filled:
        # _topup 已经把补足段 append 进 chosen；这里用补足前的基线重排，
        # 否则同一段会被插入两次（第106轮 60 分钟实测重复片段）。
        chosen = _merge_order(base_before_topup, auto_filled,
                              hook_id, ending_id)
        _annotate_tiers(chosen, hook_id, ending_id, per)
        # 补足进来的段同样可能有叙事前置；之前只在模型选择后补过一次，
        # 导致 autoFilled 的冲突段没有把提问/铺垫带上（第106轮实测
        # precedence_missing）。这里对最终集合再补一轮。
        chosen, late_ante, late_overrode = _ensure_antecedents(
            chosen, kept, cut_rows, ev)
        antecedent_overrides = list(antecedent_overrides) + list(late_overrode)
        for x in late_ante:
            per.setdefault(x["unitId"], {
                "role": "铺垫",
                "reason": "叙事前置（后续 %s 需要它）"
                          % x.get("antecedentFor"),
            })
        antecedents_added = list(antecedents_added) + late_ante
        antecedent_ids = {x["unitId"] for x in chosen
                          if x.get("antecedent")}
        chosen_bases_now = {x.get("baseUnitId") or x["unitId"]
                            for x in chosen}
        core_required = set()
        for x in chosen:
            if x.get("contextTier") == "core":
                for rid in (x.get("requires") or []):
                    if rid in chosen_bases_now:
                        core_required.add(rid)
        narrative_protect = set(antecedent_ids) | core_required
        if cleanup_res.get("ok"):
            chosen = _apply_cleanup_units(
                chosen, cleanup_res.get("cuts") or [], narrative_protect,
                cleanup_audit, keep_whole={hook_id, ending_id})
        ev("模型少选，按时长补 %d 段（autoFilled，可审计）" % len(auto_filled))
    cleanup_after_chosen = round(sum(_dur(x) for x in chosen), 3)
    # 第110轮：线索闭环、质疑回应、高价值笑点/冲突保护。顺序在预算之前，
    # 这样恢复的内容能进入预算保护，而不是被预算再次当低价值删掉。
    chosen, cut_rows, closure_actions = _restore_thread_results(
        chosen, kept, u, cut_rows, ev)
    chosen, cut_rows, response_actions = _restore_thread_responses(
        chosen, kept, u, cut_rows, ev)
    chosen, cut_rows, high_actions, high_protected = _protect_high_value(
        chosen, kept, cut_rows, ev, target=target)
    # 第112轮：高价值保护可能把「感谢礼物」按 humor=0.92 捞回来。
    # 内容功能守卫放在它后面，确保运营互动不会借高价值通道进成片。
    chosen, cut_rows, content_actions, hook_id, ending_id = (
        _guard_content_function(chosen, cut_rows, hook_id, ending_id, ev))
    content_audit.extend(content_actions)
    protected_ids = set(narrative_protect)
    for action in list(take_repair):
        if action.get("action") in ("revived_take_representative",
                                    "restored_duplicate_without_rep"):
            if action.get("unitId"):
                protected_ids.add(str(action["unitId"]))
    for action in list(closure_actions) + list(response_actions):
        if action.get("unitId"):
            protected_ids.add(str(action["unitId"]))
    protected_ids |= set(high_protected or ())
    for x in chosen:
        if x.get("narrativeResponse"):
            for rid in (x.get("requires") or []):
                protected_ids.add(str(rid))
    chosen, cut_rows, take_repair2 = TG.reconcile(
        chosen, take_groups_found, cut_rows, kept, protect=protected_ids)
    for action in list(take_repair2):
        if action.get("action") in ("revived_take_representative",
                                    "restored_duplicate_without_rep"):
            if action.get("unitId"):
                protected_ids.add(str(action["unitId"]))
    _annotate_tiers(chosen, hook_id, ending_id, per)
    # 补前置可能撤销模型的 cut（override），这里以最终 cut_rows 为准，
    # 否则校验会把“已撤销的删除”误报成 cut_id_still_selected。
    cut_ids = {r["id"] for r in cut_rows}
    pre_fit = list(chosen)
    pre_fit_seconds = round(sum(_dur(x) for x in pre_fit), 3)
    chosen, dropped = _fit_budget(chosen, target, hook_id, ending_id,
                                  protect=protected_ids,
                                  utterances=u.get("utterances") or [])
    # 第110轮：预算不能把同一事件的清理碎片只留一小段。先恢复完整事件，
    # 再让预算牺牲其他低价值内容。
    chosen, dropped, coverage_actions = _repair_event_coverage(
        chosen, dropped, pre_fit, target, hook_id, ending_id,
        protected_ids, u.get("utterances") or [])
    # Round110: budget may drop the only representative of a take group.
    # Before revoking the whole group, revive a short high-value member that
    # fits the hard limit; reconcile will repoint the duplicates to it.
    _hard = max(float(target) * 1.08, float(target) + 4.0)
    _total = sum(_dur(x) for x in chosen)
    _chosen_bases = {_base_id(x) for x in chosen}
    budget_take_actions = []
    for g in take_groups_found:
        gids = {str(x) for x in (g.get("unitIds") or []) if x}
        if not gids or (_chosen_bases & gids):
            continue
        cands = []
        for unit in kept:
            if _base_id(unit) not in gids:
                continue
            if _base_id(unit) in _chosen_bases:
                continue
            info = TG.independent_value(unit)
            if not info.get("independent"):
                continue
            kind = _high_value_kind(unit)
            if not kind:
                continue
            dur = _dur(unit)
            keep_ok = ((kind in ("humor", "conflict") and dur <= 25.0)
                       or (kind in ("narrative", "importance") and dur <= 20.0))
            if not keep_ok:
                continue
            cands.append((round(dur, 3),
                          -float(unit.get("importance") or 0),
                          str(unit.get("unitId") or ""), unit))
        if not cands:
            continue
        cands.sort()
        dur, _neg, _uid, cand = cands[0]
        if _total + dur > _hard + 1e-6:
            continue
        piece = dict(cand)
        piece["takeRevived"] = True
        piece["takeRepairReason"] = (
            "预算删除原代表后，同组仍有短高价值成员可作有效代表")
        piece.setdefault("takeGroupRole", "representative")
        chosen.append(piece)
        _total += dur
        _chosen_bases.add(_base_id(piece))
        dropped = [x for x in dropped
                   if _base_id(x) != _base_id(piece)]
        cut_rows = [r for r in cut_rows
                    if str(r.get("id") or "").split("~", 1)[0]
                    != _base_id(piece)]
        budget_take_actions.append({
            "takeGroupId": g.get("takeGroupId") or "",
            "action": "revived_take_representative_after_budget",
            "unitId": _base_id(piece),
            "eventId": piece.get("eventId") or "",
            "reason": "预算删除原代表后，同组仍有短高价值成员可作有效代表",
        })
    # Round110: budget-dropped high-value units must be auditable too, not
    # silently missing from contract.highValueAudit.
    audited_high = {str(a.get("unitId") or "") for a in high_actions}
    for x in dropped:
        uid = str(x.get("unitId") or "")
        if uid in audited_high:
            continue
        kind = _high_value_kind(x)
        if not kind:
            continue
        info = TG.independent_value(x)
        if not info.get("independent"):
            continue
        high_actions.append({
            "unitId": uid,
            "eventId": x.get("eventId") or "",
            "type": x.get("type") or "",
            "kind": kind,
            "humor": info["humor"],
            "conflict": info["conflict"],
            "importance": info["importance"],
            "cutKind": "budget",
            "reason": x.get("dropReason") or "预算裁剪",
            "independent": True,
            "seconds": round(_dur(x), 3),
            "decision": "deferred_budget_tradeoff",
        })
    # 预算丢弃的候选如果还挂着 duplicate/replaceWith，最终复核必须撤销
    # 重复声明，避免“代表未保留却仍按重复删除”的不变量破坏。
    no_revive = {str(x.get("baseUnitId") or x["unitId"]) for x in dropped}
    chosen, cut_rows, take_repair3 = TG.reconcile(
        chosen, take_groups_found, cut_rows, kept,
        protect=protected_ids, no_revive=no_revive)
    if budget_take_actions:
        take_repair3 = list(take_repair3) + budget_take_actions
    # Round110: refresh substitute evidence against the final live set so a
    # covered-by entry never points at a unit the budget later dropped.
    _live = {_base_id(x) for x in chosen}
    _rep_by_unit = {}
    for r in cut_rows:
        _rep_by_unit[str(r.get("id") or "").split("~", 1)[0]] = str(
            r.get("replaceWith") or "")
    for a in high_actions:
        if a.get("decision") != "covered_by_retained_substitute":
            continue
        uid = str(a.get("unitId") or "").split("~", 1)[0]
        if uid in _live:
            a["decision"] = "restored_after_budget"
            a["substituteUnitId"] = uid
            a["substituteBasis"] = "self_retained"
            a["substituteAccepted"] = True
            continue
        rep = _rep_by_unit.get(uid, "")
        if rep and rep in _live:
            a["substituteUnitId"] = rep
            a["substituteBasis"] = "same_take_group"
            continue
        a["decision"] = "substitute_dropped_budget"
        a["substituteAccepted"] = False
        a["reason"] = ((a.get("reason") or "")
                       + "；替代版本未进入最终集合").strip("；")
    chosen, orphan_antecedents = _prune_orphan_antecedents(chosen)
    chosen = _order_narrative(chosen, hook_id, ending_id, style)
    # 第112轮：同一段原片不能被两个片段重复使用。
    chosen, overlap_actions = _trim_source_overlaps(
        chosen, u.get("utterances") or [], ev)
    for act in overlap_actions:
        if act.get("decision") == "dropped_overlap":
            cut_rows.append({
                "id": act["unitId"],
                "eventId": act.get("eventId") or "",
                "kind": "other",
                "replaceWith": "",
                "reason": act.get("reason") or "源区间重叠",
                "overlapTrim": act,
            })
    cut_ids = {r["id"] for r in cut_rows}
    if not chosen:
        return {"ok": False, "error": "预算过滤后没有可保留片段"}
    total = round(sum(_dur(x) for x in chosen), 3)
    must_keep = sum(_dur(x) for x in chosen
                    if x["unitId"] in (hook_id, ending_id))
    budget_report = {
        "target": round(target, 3),
        "targetSource": ("content" if auto_t else "user"),
        "autoTarget": (auto_target_info if auto_t else {}),
        "hardLimit": round(max(target * 1.08, target + 4), 3),
        "predicted": pre_fit_seconds,
        "beforeCleanup": before_cleanup_seconds,
        "afterCleanup": cleanup_after_chosen,
        "cleanupRemovedSeconds": round(
            max(0.0, before_cleanup_seconds - cleanup_after_chosen), 3),
        "final": total,
        "deviationPct": (round((total - target) / target * 100, 1)
                         if target else 0.0),
        "mustKeepSeconds": round(must_keep, 3),
        "compressibleSeconds": round(max(0.0, pre_fit_seconds - must_keep), 3),
        "dropped": [{
            "unitId": x["unitId"],
            "eventId": x.get("eventId"),
            "type": x.get("type"),
            "tier": x.get("contextTier") or "unknown",
            "start": x.get("start"), "end": x.get("end"),
            "seconds": round(_dur(x), 2),
            "duration": round(_dur(x), 3),
            "importance": round(float(x.get("importance") or 0), 3),
            "valueScore": _value_score(x),
            "reason": x.get("dropReason")
            or "超出硬上限，按价值分牺牲最低的可丢组（不切碎事件）",
            "alternativesConsidered": x.get("dropAlternatives") or [],
        } for x in dropped],
        "compressed": [{
            "unitId": x["unitId"], "type": x.get("type"),
            "originalStart": x.get("originalStart"),
            "originalEnd": x.get("originalEnd"),
            "start": x.get("start"), "end": x.get("end"),
            "seconds": round(float(x.get("compressedSeconds") or 0), 2),
            "importance": round(float(x.get("importance") or 0), 3),
            "reason": "先压缩上下文，保留核心事件",
        } for x in chosen if x.get("compressed")],
        "overrunReason": "",
    }
    if total > budget_report["hardLimit"] + 0.5:
        budget_report["overrunReason"] = (
            "可丢弃段不足：hook/ending 受保护，剩余段总时长仍超硬上限")
    elif total < target * 0.85:
        budget_report["overrunReason"] = (
            "裁剪后低于目标下限：宁可短，也不拿低价值内容或切碎事件凑时长")
    segments = _build_segments(chosen, per, m.get("id") or "", resolved)
    segments = _merge_contiguous_segments(segments)
    narrative_groups = _annotate_narrative(segments)
    narrative_metrics = _narrative_metrics(segments, narrative_groups)
    # 合并只发生在 gap≈0 的连续片段上，正常不会改总时长；这里仍以
    # 实际时间线为准，避免任何边界误差让校验和导出对不上。
    seg_total = round(sum(float(s.get("timelineEnd") or 0)
                          - float(s.get("timelineStart") or 0)
                          for s in segments), 3)
    if abs(seg_total - total) > 0.01:
        total = seg_total
        budget_report["final"] = total
        budget_report["deviationPct"] = (
            round((total - target) / target * 100, 1) if target else 0.0)
    plan_id = _plan_id(m.get("id"), target, style, segments, extra)
    cache_used = bool(cache_hit and llm_calls
                      and all(c.get("replayed") for c in llm_calls))
    coverage_audit = _coverage_audit(
        kept, chosen, cut_rows, take_folded, dropped, contract_audit)
    validation = _final_validate(
        segments, chosen, cut_ids, kept, hook_id, ending_id,
        narrative_protect, target, total,
        cut_rows=cut_rows, groups=take_groups_found)

    warnings = []
    cov = u.get("coverage") or {}
    # 兼容第101轮之前写下的旧 understanding.json：那时没有 partial 字段，
    # 但 pendingWindows 已经说明没跑完，不能当成“素材内容不足”。
    partial = bool(cov.get("partial") or cov.get("pendingWindows"))
    if partial:
        _wa = int(cov.get("windowsAnalyzed") or len(cov.get("analyzedWindows") or []))
        _wt = int(cov.get("windowsTotal")
                  or (_wa + len(cov.get("pendingWindows") or [])))
        _ratio = float(cov.get("coverageRatio")
                       or ((_wa / _wt) if _wt else 0.0))
        warnings.append(
            "理解未覆盖完整素材：已分析 %d/%d 个内容窗口（%.0f%%），"
            "还有 %d 段没处理%s。当前方案只基于已分析部分，"
            "不能据此判断素材内容不够。"
            % (_wa, _wt, _ratio * 100,
               len(cov.get("unprocessedRanges") or [])
               or len(cov.get("pendingWindows") or []),
               "（本次受 maxWindows 限制）" if cov.get("budgetLimited") else ""))
    if total < target * 0.5:
        if partial:
            warnings.append("当前只剪出 %.0f 秒，目标 %.0f 秒；先补齐未分析区间再判断"
                            % (total, target))
        else:
            warnings.append("内容不足：可用片段只有 %.0f 秒，目标 %.0f 秒（素材已完整理解）"
                            % (total, target))
    elif total < target * 0.85:
        pool_sec = sum(_dur(x) for x in kept)
        if partial:
            why = "理解结果未覆盖全片"
        elif pool_sec < target * 0.85:
            why = "全片候选总时长只有 %.0f 秒" % pool_sec
        else:
            why = "候选池 %.0f 秒，取舍后只留 %.0f 秒" % (pool_sec, total)
        warnings.append("低于目标：成片 %.0f 秒，目标 %.0f 秒（%s）"
                        % (total, target, why))
    if total > target * 1.08:
        warnings.append("超出目标：%.0f 秒（目标 %.0f，硬上限 %.0f）%s"
                        % (total, target, budget_report["hardLimit"],
                           budget_report["overrunReason"] or ""))
    if bad:
        warnings.append("有 %d 个事件时间非法，已跳过" % len(bad))
    if dropped:
        warnings.append("超预算丢弃 %d 段" % len(dropped))
    if auto_filled:
        warnings.append("模型少选，按时长自动补 %d 段（autoFilled，可审计）"
                        % len(auto_filled))
    if take_folded:
        warnings.append("take 组折叠 %d 段重复内容（只留代表段，见 contract.takeGroupDetails）"
                        % sum(len(x.get("removed") or []) for x in take_folded))
    _take_repair_count = sum(
        1 for a in (list(take_repair) + list(take_repair2) + list(take_repair3))
        if str(a.get("action") or "") in (
            "revived_take_representative", "restored_duplicate_without_rep",
            "repointed_to_chosen_member", "repointed_to_revived_representative",
            "revoked_duplicate_no_rep"))
    if _take_repair_count:
        warnings.append(
            "take 代表复核修复 %d 项（恢复代表/重指/撤销无效重复，"
            "见 contract.takeRepair）" % _take_repair_count)
    if high_actions:
        restored = sum(1 for a in high_actions if a.get("decision") == "restored")
        covered = sum(1 for a in high_actions
                      if a.get("decision") == "covered_by_retained_substitute")
        warnings.append(
            "高价值事件复核 %d 项：恢复 %d、有保留替代 %d（见 contract.highValueAudit）"
            % (len(high_actions), restored, covered))
    if closure_actions or response_actions:
        warnings.append(
            "叙事闭环：补线索结果 %d、补质疑回应 %d（见 contract.narrativeClosure）"
            % (len(closure_actions), len(response_actions)))
    if coverage_actions:
        warnings.append(
            "事件完整性修复 %d 项：预算曾只保留同一事件的一部分，"
            "已恢复完整区间（见 contract.eventCoverageRepair）"
            % len(coverage_actions))
    if antecedent_overrides:
        warnings.append("模型删掉了后文需要的前置，已恢复 %d 段（%s）"
                        % (len(antecedent_overrides),
                           ",".join(antecedent_overrides[:4])))
    if orphan_antecedents:
        warnings.append("后文被预算裁掉，撤回 %d 段孤立前置（%s）"
                        % (len(orphan_antecedents),
                           ",".join(orphan_antecedents[:4])))
    if not resolve_source(m.get("path") or ""):
        warnings.append("素材路径不可直接访问，应用时会再校验")

    if not contract_audit:
        contract_audit = {"version": CC.DECISION_VERSION, "strict": False,
                          "llmUsed": False}
    contract_audit.setdefault("candidates", len(kept))
    contract_audit.setdefault("uncoveredCount", 0)
    contract_audit.setdefault("initialMissing", 0)
    contract_audit.setdefault("filledByLlm", 0)
    contract_audit.setdefault("modelOmitted", 0)
    contract_audit.setdefault("fillCalls", 0)
    contract_audit.setdefault("cutKinds", {})
    if contract_audit.get("modelOmitted"):
        warnings.append(
            "定向补齐后仍有 %d 个候选没有得到模型明确判断"
            "（model_omitted，未伪装成已决定；明细见 contract.completion）"
            % int(contract_audit.get("modelOmitted") or 0))
    if contract_audit.get("violations"):
        warnings.append(
            "取舍契约未完全满足：%d 项（按 keep 优先归一，未覆盖候选仍可被"
            "补足；明细见方案 contract.errors）"
            % int(contract_audit.get("violations") or 0))
    contract_audit["autoFilled"] = len(auto_filled)
    contract_audit["autoFilledSeconds"] = round(
        sum(_dur(x) for x in auto_filled), 1)
    contract_audit["explicitlyCut"] = len(cut_ids)
    contract_audit["antecedentsAdded"] = len(antecedents_added)
    contract_audit["orphanAntecedentsPruned"] = len(orphan_antecedents)
    contract_audit["antecedentCutOverrides"] = len(antecedent_overrides)
    contract_audit["takeGroups"] = len(take_groups_found)
    contract_audit["takeCollapsed"] = len(take_folded)
    contract_audit["takeGroupDetails"] = take_groups_found[:12]
    all_take_repair = list(take_repair) + list(take_repair2) + list(take_repair3)
    contract_audit["takeRepair"] = all_take_repair
    contract_audit["takeRepaired"] = sum(
        1 for a in all_take_repair
        if str(a.get("action") or "") in (
            "revived_take_representative", "restored_duplicate_without_rep",
            "repointed_to_chosen_member", "repointed_to_revived_representative",
            "revoked_duplicate_no_rep"))
    contract_audit["highValueAudit"] = high_actions
    contract_audit["highValueProtected"] = len(high_protected or ())
    contract_audit["narrativeClosure"] = (
        list(closure_actions) + list(response_actions))
    contract_audit["eventCoverageRepair"] = coverage_actions
    contract_audit["cutRespected"] = all(
        (x.get("baseUnitId") or x["unitId"]) not in cut_ids for x in chosen)
    contract_audit["finalSegments"] = len(segments)
    # 删除分类以最终 cut 行为准（含内容功能归一与重叠放弃），
    # 不能用模型原始输出的快照，否则报告里的 broadcast_ops 统计对不上。
    final_kinds = {}
    for r in cut_rows:
        k = str(r.get("kind") or "other")
        final_kinds[k] = final_kinds.get(k, 0) + 1
    contract_audit["cutKinds"] = final_kinds
    contract_audit["narrativeEvents"] = narrative_metrics.get("narrativeEvents")
    contract_audit["avgSegmentSeconds"] = narrative_metrics.get(
        "avgSegmentSeconds")
    contract_audit["finalSeconds"] = total
    contract_audit["cacheHit"] = cache_used
    contract_audit["cleanupAppliedCuts"] = cleanup_audit.get("appliedCuts")
    contract_audit["cleanupRemovedSeconds"] = cleanup_audit.get("removedSeconds")
    contract_audit["coveragePct"] = coverage_audit.get("coveragePct")
    contract_audit["validationOk"] = validation.get("ok")
    contract_audit["contentFunctionAudit"] = content_audit
    contract_audit["broadcastOpsCut"] = sum(
        1 for a in content_audit if a.get("decision") == "cut_broadcast_ops")
    contract_audit["mixedTrimmed"] = sum(
        1 for a in content_audit if a.get("decision") == "trimmed_mixed_content")

    caption_audit = _anchor_captions(
        segments, resolved, u.get("utterances") or [], ev)

    plan = {
        "schema": SCHEMA,
        "planId": plan_id,
        "sourceId": m.get("id") or "",
        "sourcePath": resolved,
        "sourceName": m.get("name") or "",
        "sourceDuration": round(duration, 3),
        "targetDuration": round(target, 3),
        "targetSource": ("content" if auto_t else "user"),
        "autoTarget": (auto_target_info if auto_t else {}),
        "style": style,
        "engine": ("rules+llm" if per else "rules"),
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "contentFunctionAudit": content_audit,
        "captionAudit": caption_audit,
        "overlapAudit": overlap_actions,
        "summary": {
            "segments": len(segments),
            "duration": total,
            "target": round(target, 3),
            "targetSource": ("content" if auto_t else "user"),
            "eventCount": len(u.get("events") or []),
            "candidateCount": len(kept),
            "unitsTotal": len(units),
            "lowConfidence": sum(1 for x in kept if x.get("lowConfidence")),
            "recallCandidates": sum(1 for x in kept
                                    if x.get("stage") == "recall"),
            "poolSeconds": round(sum(_dur(x) for x in kept), 1),
            "autoFilled": len(auto_filled),
            "autoFilledSeconds": round(sum(_dur(x) for x in auto_filled), 1),
            "explicitKept": contract_audit.get("explicitKept"),
            "explicitCut": contract_audit.get("explicitCut"),
            "uncovered": contract_audit.get("uncoveredCount"),
            "initialMissing": contract_audit.get("initialMissing"),
            "filledByLlm": contract_audit.get("filledByLlm"),
            "modelOmitted": contract_audit.get("modelOmitted"),
            "fillCalls": contract_audit.get("fillCalls"),
            "narrativeEvents": narrative_metrics.get("narrativeEvents"),
            "avgSegmentSeconds": narrative_metrics.get("avgSegmentSeconds"),
            "isolatedSegments": narrative_metrics.get("isolatedSegments"),
            "incompleteDialogues":
                narrative_metrics.get("incompleteDialogues"),
            "antecedentsAdded": len(antecedents_added),
            "orphanAntecedentsPruned": len(orphan_antecedents),
            "takeGroups": len(take_groups_found),
            "takeCollapsed": sum(len(x.get("removed") or [])
                                 for x in take_folded),
            "takeRepaired": contract_audit.get("takeRepaired"),
            "highValueProtected": contract_audit.get("highValueProtected"),
            "broadcastOpsCut": contract_audit.get("broadcastOpsCut"),
            "mixedTrimmed": contract_audit.get("mixedTrimmed"),
            "overlapDropped": sum(
                1 for a in overlap_actions
                if a.get("decision") == "dropped_overlap"),
            "overlapTrimmed": sum(
                1 for a in overlap_actions
                if a.get("decision") == "trimmed_overlap"),
            "narrativeClosures": len(contract_audit.get("narrativeClosure") or []),
            "eventCoverageRepairs": len(contract_audit.get("eventCoverageRepair") or []),
            "cacheHit": cache_used,
            "cleanupRemovedSeconds": cleanup_audit.get("removedSeconds"),
            "coveragePct": coverage_audit.get("coveragePct"),
            "validationOk": validation.get("ok"),
            "llmNote": llm_note[:400],
        },
        "coverage": cov,
        "analysisComplete": bool(u.get(
            "analysisComplete",
            cov.get("complete", not cov.get("pendingWindows")))),
        "coverageLimited": partial,
        "candidatePool": {
            "events": len(u.get("events") or []),
            "units": len(units),
            "scored": len(kept),
            "sentToLlm": len(kept),
            "mode": "chunked" if len(kept) > 90 else "single",
            "truncated": False,
        },
        "segments": segments,
        "narrative": dict(narrative_metrics,
                          groups=narrative_groups[:60]),
        "budget": budget_report,
        "contract": contract_audit,
        "decisionInputSha256": input_sha,
        "decision": {
            "snapshotVersion": SNAPSHOT_VERSION,
            "promptVersion": PROMPT_VERSION,
            "inputSha256": input_sha,
            "reuseEnabled": bool(reuse and not refresh),
            "cacheHit": cache_used,
            "cacheGeneration": int(generation),
            "cacheSaved": "",
            "callKeys": sorted(c.get("key") for c in llm_calls),
            "promptSha1": {c.get("key"): c.get("promptSha1")
                           for c in llm_calls},
            "rawSha1": {c.get("key"): c.get("rawSha1")
                        for c in llm_calls},
        },
        "cleanup": cleanup_audit,
        "coverageAudit": coverage_audit,
        "validation": validation,
        "takeGroups": take_groups_found,
        "cut": cut_rows,
        "invalidEvents": bad[:20],
        "warnings": warnings,
    }
    # 生成缓存：相同输入默认复用同一条模型响应；refresh=True 才重新请求。
    # 显式重放永远不写缓存，避免把旧响应冒充新生成。
    if (use_llm and llm_used and replay is None and not cache_used
            and llm_calls):
        calls_map = {c.get("key") or "single": c for c in llm_calls}
        if set(expected_keys) <= set(calls_map.keys()):
            saved = _save_decision_cache(
                store, input_sha, _cache_params(target, style, extra),
                calls_map, plan, generation)
            plan["decision"]["cacheSaved"] = saved
    out_dir = store
    (out_dir / "plans").mkdir(parents=True, exist_ok=True)
    jp = out_dir / "plans" / ("%s.json" % plan_id)
    jp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "edit_decision.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")

    # 决策记录：把「为什么剪成这样」完整留档，并支持重放比对。
    fp = plan_fingerprint(plan)
    rec_path = out_dir / "plans" / ("%s.decision.json" % plan_id)
    if record:
        rec = _decision_record(
            plan=plan, material=m, resolved=resolved, understanding=u,
            kept=kept, chosen=chosen, dropped=dropped,
            auto_filled=auto_filled, llm_calls=llm_calls, llm_used=llm_used,
            target=target, style=style, extra=extra, use_llm=use_llm,
            elapsed=round(time.time() - t_begin, 2), fingerprint=fp,
            out_dir=out_dir, snapshot=snapshot, target_auto=auto_t)
        rec_path.write_text(json.dumps(rec, ensure_ascii=False, indent=1),
                            encoding="utf-8")
    ev("方案完成：%d 段 / %.0f 秒 / %s" % (len(segments), total, plan_id))
    return {"ok": True, "plan": plan, "json": str(jp),
            "latest": str(out_dir / "edit_decision.json"),
            "dir": str(out_dir), "fingerprint": fp,
            "record": str(rec_path) if record else "",
            "elapsed": round(time.time() - t_begin, 2)}


RECORD_SCHEMA = "refcut.decision-record/1"


def _sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except Exception:  # noqa: BLE001
        return ""
    return h.hexdigest()


def _decision_record(plan, material, resolved, understanding, kept, chosen,
                     dropped, auto_filled, llm_calls, llm_used, target, style,
                     extra, use_llm, elapsed, fingerprint, out_dir,
                     snapshot=None, target_auto=False):
    """完整决策记录：输入指纹 + 候选顺序 + 原始响应 + 取舍理由 + 时间线。"""
    src = Path(resolved)
    try:
        st = src.stat()
        src_meta = {"size": st.st_size, "mtime": round(st.st_mtime, 3)}
    except Exception:  # noqa: BLE001
        src_meta = {"size": 0, "mtime": 0}
    upath = Path(out_dir) / "understanding.json"
    umeta = {
        "path": str(upath),
        "sha256": _sha256_file(upath),
        "events": len(understanding.get("events") or []),
        "windows": len(understanding.get("windows") or []),
        "analysisComplete": understanding.get("analysisComplete"),
        "coverageRatio": (understanding.get("coverage") or {}).get("coverageRatio"),
    }
    chosen_ids = {u["unitId"] for u in chosen}
    drop_ids = {u["unitId"] for u in (dropped or [])}
    cut_map = {}
    for r in (plan.get("cut") or []):
        rid = str(r.get("id") or "")
        cut_map[rid] = r
        cut_map[rid.split("~", 1)[0]] = r
    not_chosen = []
    for u in kept:
        if u["unitId"] in chosen_ids:
            continue
        cut = cut_map.get(u["unitId"]) or cut_map.get(
            str(u.get("baseUnitId") or ""))
        if cut:
            why = (cut.get("reason") or cut.get("kind") or "已删除")
            if cut.get("repairAction"):
                why = "%s（repair=%s）" % (why, cut.get("repairAction"))
        elif u["unitId"] in drop_ids:
            why = "超预算丢弃（重要度 %.3f）" % float(u.get("importance") or 0)
        elif u.get("lowConfidence"):
            why = "模型未选（低置信候选）"
        else:
            why = "模型未选"
        not_chosen.append({"unitId": u["unitId"], "eventId": u["eventId"],
                           "start": u["start"], "end": u["end"],
                           "type": u["type"],
                           "importance": round(float(u.get("importance") or 0), 4),
                           "reason": why,
                           "cutKind": (cut or {}).get("kind") or "",
                           "replaceWith": (cut or {}).get("replaceWith") or "",
                           "repairAction": (cut or {}).get("repairAction") or ""})
    calls = {}
    for c in (llm_calls or []):
        calls[c.get("key") or "single"] = c
    return {
        "schema": RECORD_SCHEMA,
        "planId": plan["planId"],
        "createdAt": plan.get("createdAt"),
        "source": {
            "id": material.get("id"), "path": resolved,
            "name": material.get("name"),
            "duration": material.get("duration"),
            "size": src_meta["size"], "mtime": src_meta["mtime"],
        },
        "understanding": umeta,
        "params": {
            # requestedTarget 保留用户原话（0 = 没指定）；target 是本次真正
            # 用上的秒数（auto 时是 auto_target 算出来的）。重放必须按
            # requestedTarget 走，否则自动方案一重放就变成固定秒数。
            "target": round(float(target), 3),
            "requestedTarget": (0.0 if target_auto else round(float(target), 3)),
            "targetSource": ("content" if target_auto else "user"),
            "style": style,
            "extra": str(extra or ""), "use_llm": bool(use_llm),
            "model": MODEL, "seed": DECISION_SEED,
            "temperature": DECISION_TEMPERATURE, "top_p": DECISION_TOP_P,
            "orderPolicy": ORDER_POLICY,
            "promptVersion": PROMPT_VERSION,
            "snapshotVersion": SNAPSHOT_VERSION,
        },
        "input": {
            "sha256": plan.get("decisionInputSha256") or "",
            "snapshot": snapshot or {},
        },
        "candidates": [{
            "order": i + 1, "unitId": u["unitId"], "eventId": u["eventId"],
            "start": u["start"], "end": u["end"], "type": u["type"],
            "importance": round(float(u.get("importance") or 0), 4),
            "stage": u.get("stage") or "window",
        } for i, u in enumerate(kept)],
        "llm": {
            "used": bool(llm_used),
            "model": MODEL,
            "params": {"temperature": DECISION_TEMPERATURE,
                       "top_p": DECISION_TOP_P, "seed": DECISION_SEED},
            "calls": calls,
        },
        "selection": {
            "chosen": [u["unitId"] for u in chosen],
            "chosenBases": sorted({u.get("baseUnitId") or u["unitId"]
                                   for u in chosen}),
            "keepRoles": {u["unitId"]: (u.get("role") or "") for u in chosen},
            "autoFilled": [u["unitId"] for u in (auto_filled or [])],
            "autoFillReason": ("模型少选时按重要度补足"
                               "（importance>=0.35、与已选重叠<30%）"
                               if auto_filled else ""),
            "dropped": [u["unitId"] for u in (dropped or [])],
            "notChosen": not_chosen,
            "cleanup": plan.get("cleanup") or {},
            "coverageAudit": plan.get("coverageAudit") or {},
            "validation": plan.get("validation") or {},
        },
        "decision": plan.get("decision") or {},
        "timeline": [{
            "segmentId": s["segmentId"], "eventId": s["eventId"],
            "sourceStart": s["sourceStart"], "sourceEnd": s["sourceEnd"],
            "timelineStart": s["timelineStart"],
            "timelineEnd": s["timelineEnd"], "role": s.get("role"),
        } for s in plan["segments"]],
        "result": {
            "fingerprint": fingerprint,
            "segments": len(plan["segments"]),
            "duration": plan["summary"]["duration"],
        },
        "elapsedSeconds": elapsed,
        "replay": {
            "how": ("replay(record) 用 llm.calls 里的原始响应重算，不请求模型；"
                    "指纹一致才算可复现。"),
            "llmKeys": sorted(calls.keys()),
        },
    }


def compare_plans(record, plan, fingerprint=None):
    """记录 vs 重放结果的逐段差异。返回 {identical, diffs[]}。"""
    old_rows = record.get("timeline") or []
    old_res = record.get("result") or {}
    new_rows = [{
        "segmentId": s["segmentId"], "eventId": s["eventId"],
        "sourceStart": s["sourceStart"], "sourceEnd": s["sourceEnd"],
        "timelineStart": s["timelineStart"], "timelineEnd": s["timelineEnd"],
        "role": s.get("role"),
    } for s in plan["segments"]]
    diffs = []
    if len(old_rows) != len(new_rows):
        diffs.append({"field": "segmentCount", "old": len(old_rows),
                      "new": len(new_rows)})
    for i in range(min(len(old_rows), len(new_rows))):
        a, b = old_rows[i], new_rows[i]
        for key in ("eventId", "sourceStart", "sourceEnd",
                    "timelineStart", "timelineEnd"):
            if a.get(key) != b.get(key):
                diffs.append({"field": "%s[%d].%s"
                              % (b.get("segmentId"), i, key),
                              "old": a.get(key), "new": b.get(key)})
    new_fp = fingerprint or plan_fingerprint(plan)
    if old_res.get("fingerprint") and old_res["fingerprint"] != new_fp:
        diffs.append({"field": "fingerprint", "old": old_res["fingerprint"],
                      "new": new_fp})
    old_input = (record.get("input") or {}).get("sha256") or ""
    new_input = plan.get("decisionInputSha256") or ""
    if old_input and new_input and old_input != new_input:
        diffs.append({"field": "decisionInputSha256",
                      "old": old_input, "new": new_input})
    return {"identical": not diffs, "diffs": diffs[:50],
            "oldFingerprint": old_res.get("fingerprint"),
            "newFingerprint": new_fp,
            "oldDuration": old_res.get("duration"),
            "newDuration": plan["summary"]["duration"],
            "oldInputSha256": old_input, "newInputSha256": new_input,
            "oldValidation": (record.get("selection") or {}).get("validation"),
            "newValidation": plan.get("validation")}


def _call_ids(call):
    norm = (call or {}).get("normalized") or {}
    keep = [r.get("id") for r in (norm.get("keep") or [])]
    cut = [r.get("id") for r in (norm.get("cut") or [])]
    return keep, cut


def compare_generations(rec_a, rec_b):
    """比较两次真实模型生成：差异来自提示词、原始响应还是归一化。"""
    calls_a = ((rec_a.get("llm") or {}).get("calls") or {})
    calls_b = ((rec_b.get("llm") or {}).get("calls") or {})
    keys = sorted(set(calls_a) | set(calls_b))
    rows, prompt_diff, raw_diff = [], [], []
    for key in keys:
        a, b = calls_a.get(key) or {}, calls_b.get(key) or {}
        prompt_same = a.get("promptSha1") == b.get("promptSha1")
        raw_same = a.get("rawSha1") == b.get("rawSha1")
        ka, ca = _call_ids(a)
        kb, cb = _call_ids(b)
        if not prompt_same:
            prompt_diff.append(key)
        if not raw_same:
            raw_diff.append(key)
        rows.append({
            "key": key,
            "promptSame": prompt_same,
            "rawSame": raw_same,
            "promptSha1": [a.get("promptSha1"), b.get("promptSha1")],
            "rawSha1": [a.get("rawSha1"), b.get("rawSha1")],
            "keepOnlyA": sorted(set(ka) - set(kb)),
            "keepOnlyB": sorted(set(kb) - set(ka)),
            "cutOnlyA": sorted(set(ca) - set(cb)),
            "cutOnlyB": sorted(set(cb) - set(ca)),
            "aReplayed": bool(a.get("replayed")),
            "bReplayed": bool(b.get("replayed")),
            "aRejected": a.get("replayRejected") or "",
            "bRejected": b.get("replayRejected") or "",
        })
    old_plan = {"segments": rec_a.get("timeline") or [],
                "summary": rec_a.get("result") or {}}
    new_plan = {"segments": rec_b.get("timeline") or [],
                "summary": rec_b.get("result") or {},
                "decisionInputSha256": rec_b.get("input", {}).get("sha256")}
    plan_diff = compare_plans(rec_a, new_plan)
    return {
        "inputSame": (rec_a.get("input") or {}).get("sha256")
                     == (rec_b.get("input") or {}).get("sha256"),
        "promptSame": not prompt_diff,
        "rawSame": not raw_diff,
        "planSame": plan_diff.get("identical"),
        "promptDiffChunks": prompt_diff,
        "rawDiffChunks": raw_diff,
        "chunks": rows,
        "planDiff": plan_diff,
        "oldPlanId": rec_a.get("planId"),
        "newPlanId": rec_b.get("planId"),
    }


def replay(record_path, on_event=None):
    """按决策记录重放：不请求模型，用记录里的原始响应重算并比对。"""
    p = Path(str(record_path))
    if not p.exists():
        return {"ok": False, "error": "找不到决策记录：%s" % p}
    rec = json.loads(p.read_text(encoding="utf-8"))
    if rec.get("schema") != RECORD_SCHEMA:
        return {"ok": False, "error": "不是决策记录：%s" % rec.get("schema")}
    params = rec.get("params") or {}
    calls = (rec.get("llm") or {}).get("calls") or {}
    # 重放要按「用户当初要的」走：requestedTarget=0 表示当时是自动时长，
    # 不能被 or 180 吃掉，否则自动方案一重放就变成 180 秒。
    # 老记录没有 requestedTarget 字段，退回 target（那时都是用户显式填的）。
    rec_target = params.get("requestedTarget")
    if rec_target is None:
        rec_target = params.get("target")
    r = build(rec["source"]["path"],
              target=(0.0 if rec_target is None else rec_target),
              style=params.get("style") or "variety",
              extra=params.get("extra") or "",
              use_llm=bool(params.get("use_llm", True)),
              on_event=on_event, record=False,
              replay=calls if calls else None)
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error")}
    cmp = compare_plans(rec, r["plan"], r.get("fingerprint"))
    return {"ok": True, "plan": r["plan"], "compare": cmp,
            "planId": r["plan"]["planId"],
            "recordPlanId": rec.get("planId"),
            "json": r.get("json")}


def _fallback(units, target, style):
    ranked = sorted(units, key=lambda u: -u["importance"])
    chosen, total = [], 0.0
    hook = ranked[0] if ranked else None
    if hook and style in ("variety", "punchy"):
        chosen.append(hook)
        total += _dur(hook)
    for u in ranked:
        if u in chosen:
            continue
        if total + _dur(u) > target * 1.12 and total >= target * 0.55:
            continue
        chosen.append(u)
        total += _dur(u)
        if total >= target * 0.95:
            break
    # 前因：needsContext 的段，尽量把它前 90 秒内的同话题段补上
    for u in list(chosen):
        if not (u.get("needsContext") or u["type"] in NEEDS_CONTEXT):
            continue
        prev = None
        for other in units:
            if other is u or other["end"] > u["start"]:
                continue
            if u["start"] - other["end"] <= 90 and (not u["thread"] or other["thread"] == u["thread"]):
                if prev is None or other["end"] > prev["end"]:
                    prev = other
        if prev and prev not in chosen and total + _dur(prev) <= target * 1.2:
            chosen.append(prev)
            total += _dur(prev)
    chosen, _ = _fit_budget(chosen, target, hook["unitId"] if hook else "",
                            chosen[-1]["unitId"] if chosen else "")
    hook_id = hook["unitId"] if hook in chosen else ""
    ending = max(chosen, key=lambda x: x["end"])["unitId"] if chosen else ""
    return _order(chosen, hook_id, ending, style), "按价值排序 + 补前因"


def load(plan_id, source):
    U = _understanding()
    u = U.load(source)
    if not u:
        return None
    d = U.store_dir(u["material"])
    if plan_id:
        p = d / "plans" / ("%s.json" % plan_id)
    else:
        p = d / "edit_decision.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
