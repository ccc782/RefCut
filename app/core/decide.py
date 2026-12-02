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
from core import take_groups as TG

APP_DIR = Path(__file__).resolve().parent.parent
BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
MODEL = os.environ.get("REFCUT_DECIDE_MODEL", "ag/agnes-3.0-flash")

SCHEMA = "refcut.edit-decision/1"
PICK_SCHEMA = ('{"keep":[{"id":"u1a2b3c4d5e","role":"开场|铺垫|冲突|笑点|反转|收尾|信息",'
               '"reason":"为什么留"}],"cut":[{"id":"u..","kind":"low_value|duplicate|'
               'context_only|filler|repeat|retake|misspeak|abandoned|other",'
               '"reason":"为什么删","replaceWith":"u.."}],'
               '"hook":"u..","ending":"u..","notes":"整体节奏说明"}')
# 第102轮：决策确定性。云端模型不保证逐字可复现（实测同一 prompt 会返回
# 不同措辞/顺序），所以把「能固定的」全部固定下来：greedy 采样、固定种子、
# 稳定 ID、规范排序、输出归一化，并且把原始响应写进决策记录，供重放比对。
DECISION_SEED = int(os.environ.get("REFCUT_DECIDE_SEED", "102"))
DECISION_TEMPERATURE = float(os.environ.get("REFCUT_DECIDE_TEMPERATURE", "0"))
DECISION_TOP_P = float(os.environ.get("REFCUT_DECIDE_TOP_P", "1"))
ORDER_POLICY = "chronological; variety/punchy: hook-first+ending-last"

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
        units.append({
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
            "threadTopic": primary.get("threadTopic") or "",
            "stage": stage,
            "recallConfirmed": any(bool(e.get("recallConfirmed")) for e in evs),
            "crossWindowMerged": any(bool(e.get("crossWindowMerged")) for e in evs),
            "lowConfidence": max(_num(e.get("confidence"), 0) for e in evs) < 0.5,
        })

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
    bits.append((u.get("summary") or "")[:110])
    if quotes:
        bits.append(quotes)
    return " | ".join(bits)


def _llm_pick_once(units, target, style, extra, on_event, label="",
                   key="single", sink=None, replay=None, log_path="",
                   strict=False, ctx_before="", ctx_after="",
                   global_brief=""):
    """LLM 只做取舍：给它候选 id，不让它算时间。

    sink    : 收集每次调用的原始响应/参数/归一化结果（决策记录用）
    replay  : {key: call} —— 重放时直接用记录里的原始响应，不再请求模型
    """
    lines = [_candidate_line(u) for u in units]
    prompt = (
        "你是直播/综艺切片剪辑师。目标成片 " + str(int(target))
        + " 秒，风格：" + str(style) + "。\n"
        "下面是已经理解过的事件候选（id | 类型 | 原片时间 | 重要度 | 多维分 | "
        "人物/情绪/叙事/前后文 | 摘要 | 原话）。\n"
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
        "retake（重录）/ misspeak（口误）/ abandoned（说到一半放弃）/ other。\n"
        "- kind 为 repeat/retake/misspeak 时，cut 必须带 replaceWith，"
        "指向同一批候选中已经保留的 id；替代版本不能是另一个被删的 id。\n"
        "- 删除的理由要写具体，不能只写“不重要”。\n"
        "- 必须保留冲突/反转/笑点的前因，不许只留情绪最高的一句。\n"
        "- 候选里的「前置」是同一话题里更早的铺垫/提问；如果保留后文，"
        "必须同时保留它需要的前置，否则观众看不懂。\n"
        "- 标了「需前置」的候选，保留它时前置必须一起保留；程序也会补，"
        "但你主动选能保证节奏。\n"
        "- 「前后」「话题」「人物」「情绪」是理解层给的上下文，不是让你改写；"
        "只在取舍时用。\n"
        "- 同一件事的重复描述只留一次。\n"
        "- 候选足够时，keep 总时长必须 ≥ 目标的 85%；不够算漏选。\n"
        "- 总时长尽量接近目标，允许 ±15%。\n"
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
    on_event("让模型做取舍（%d 个候选，目标 %d 秒）…" % (len(units), target))
    rec = {"key": key, "label": label, "candidates": len(units),
           "target": target, "promptSha1":
               hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:16],
           "promptChars": len(prompt)}
    if replay is not None and key in replay:
        item = replay[key] or {}
        raw = item.get("raw") or ""
        rec.update({"replayed": True, "model": item.get("model"),
                    "usage": item.get("usage") or {},
                    "params": item.get("params") or {},
                    "seconds": item.get("seconds")})
        ok = True
    else:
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
        return LJ.validate_pick(canon, ids, ROLE_SET)

    info = LJ.ensure(
        raw,
        lambda p, timeout=90: _post(p, timeout=timeout),
        kind="decide", schema=PICK_SCHEMA,
        validator=_validate,
        log_path=log_path, label=key or label or "single",
        allow_repair=(replay is None))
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
    if not picked["keep"]:
        return None, "LLM keep 为空"
    return picked, ""


def _llm_pick(units, target, style, extra, on_event, sink=None, replay=None,
              log_path="", strict=False):
    """候选多时分块取舍。

    以前写死 units[:120]，60 分钟素材第 121 条以后永远进不了决策，
    表现为“素材明明有内容，方案里却没有”。现在按时间顺序切成 60 条一块，
    每块只花本块的预算，最后按时间合并；候选不再被静默截断。
    """
    if len(units) <= 90:
        return _llm_pick_once(units, target, style, extra, on_event,
                              key="single", sink=sink, replay=replay,
                              log_path=log_path, strict=strict)
    chunks, cur = [], []
    for u in units:
        cur.append(u)
        if len(cur) >= 60:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    share = max(20.0, float(target) / max(1, len(chunks)))
    keeps, cuts, notes = [], [], []
    contracts = []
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
                                ctx_before=_ctx(chunks[i - 2][-3:]) if i > 1 else "",
                                ctx_after=_ctx(chunks[i][:3]) if i < len(chunks) else "",
                                global_brief=full_brief)
        if not r:
            notes.append("%s失败：%s" % (label, err))
            continue
        keeps.extend(r["keep"])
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
    # 第104轮：模型显式 cut 的候选不再被自动补回，否则删除决定形同虚设。
    blocked = set(exclude or ())
    cands = [u for u in pool
             if u["unitId"] not in used and u["unitId"] not in blocked
             and float(u.get("importance") or 0) >= 0.35]
    # 同重要度时必须按原片时序 + 稳定 ID 兜底，否则补进来的段会随池子顺序漂移
    cands.sort(key=lambda u: (-float(u.get("importance") or 0),
                              round(float(u["start"]), 3), u["unitId"]))
    added = []
    for u in cands:
        if total >= target * 0.98:
            break
        if any(_overlap_ratio(u, x) > 0.30 for x in chosen):
            continue
        u = dict(u)
        u["autoFilled"] = True
        chosen.append(u)
        added.append(u)
        total += _dur(u)
    return chosen, added


def _merge_order(chosen, added, hook_id="", ending_id=""):
    """把补进来的段插到它在原片时间上该在的位置，hook/ending 位置不动。"""
    if not added:
        return chosen
    base = list(chosen)
    for u in sorted(added, key=lambda x: x["start"]):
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


def _fit_budget(chosen, target, hook_id="", ending_id="", protect=None):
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
    excess = total - hard
    keep_always = {hook_id, ending_id} | set(protect or ())
    removable = [u for u in chosen if u["unitId"] not in keep_always]
    if not removable:
        return chosen, []
    durs = {u["unitId"]: _dur(u) for u in chosen}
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
    needed = set()
    for u in chosen:
        if u.get("antecedent"):
            continue
        for rid in (u.get("requires") or []):
            if rid in live:
                needed.add(rid)
    kept, pruned = [], []
    for u in chosen:
        if u.get("antecedent") and u["unitId"] not in needed:
            pruned.append(u["unitId"])
            continue
        kept.append(u)
    return kept, pruned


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


def _build_segments(units, role_map, source_id, source_path):
    rows, cursor = [], 0.0
    for u in units:
        dur = round(_dur(u), 3)
        if dur <= 0:
            continue
        role = (role_map.get(u["unitId"]) or {}).get("role") or ROLE_OF_TYPE.get(u["type"], "信息")
        reason = (role_map.get(u["unitId"]) or {}).get("reason") or u.get("summary") or ""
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
        })
        cursor += dur
    return rows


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
        rows.append({"id": uid,
                     "eventId": next((e for e in u.get("eventIds") or []), ""),
                     "start": u.get("start"),
                     "end": u.get("end"),
                     "kind": c.get("kind") or "other",
                     "replaceWith": (c.get("replacementUnits") or [""])[0],
                     "reason": c.get("reason") or ""})
    return rows


def build(source, transcript=None, target=180.0, style="variety", extra="",
          use_llm=True, on_event=None, record=True, replay=None):
    """读 understanding → 产出 edit_decision。失败返回 {ok:False,error}。

    replay: 决策记录里的 llm.calls（{key: call}）。给了就按记录里的原始响应
            重算，不再请求模型——用来证明“同样的模型响应 → 同样的方案”。
    record: 是否落一份 <planId>.decision.json（模型原始输出、候选顺序、
            取舍理由、时间线、指纹）。
    """
    t_begin = time.time()
    ev = on_event or (lambda m: None)
    target = max(10.0, min(3600.0, _num(target, 180.0)))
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
    try:
        inc_log = str(U.store_dir(m) / "llm_incidents.jsonl")
    except Exception:  # noqa: BLE001
        inc_log = ""
    if use_llm:
        try:
            picked, why = _llm_pick(kept, int(target), style, extra, ev,
                                    sink=llm_calls, replay=replay,
                                    log_path=inc_log, strict=strict_contract)
        except Exception as exc:  # noqa: BLE001
            picked, why = None, "%s: %s" % (type(exc).__name__, exc)
        if picked:
            llm_used = True
            by_id = {x["unitId"]: x for x in kept}
            ordered = [by_id[row["id"]] for row in picked["keep"] if row["id"] in by_id]
            per = {row["id"]: {"role": row.get("role"), "reason": row.get("reason")}
                   for row in picked["keep"]}
            hook_id = picked.get("hook") if picked.get("hook") in by_id else ""
            ending_id = picked.get("ending") if picked.get("ending") in by_id else ""
            cut_rows = _cut_rows(picked, by_id)
            contract_audit = dict(picked.get("contract") or {})
            contract_audit["llmUsed"] = True
            llm_note = picked.get("notes") or ""
            # 第102轮：取舍归模型，顺序归规则（原片时序 + hook/ending）。
            # 模型对同一批 id 会返回不同排列，顺序若跟着模型走，成片就不稳定。
            chosen = _order_canonical(ordered, hook_id, ending_id, style)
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
    cut_ids = {r["id"] for r in cut_rows}
    chosen, auto_filled = _topup(chosen, kept, target, hook_id, ending_id,
                                 exclude=cut_ids)
    if auto_filled:
        chosen = _merge_order(chosen, auto_filled, hook_id, ending_id)
        ev("模型少选，按时长补 %d 段（autoFilled，可审计）" % len(auto_filled))
    pre_fit = list(chosen)
    pre_fit_seconds = round(sum(_dur(x) for x in pre_fit), 3)
    chosen, dropped = _fit_budget(chosen, target, hook_id, ending_id,
                                  protect=antecedent_ids)
    chosen, orphan_antecedents = _prune_orphan_antecedents(chosen)
    chosen = _order_canonical(chosen, hook_id, ending_id, style)
    if not chosen:
        return {"ok": False, "error": "预算过滤后没有可保留片段"}
    total = round(sum(_dur(x) for x in chosen), 3)
    must_keep = sum(_dur(x) for x in chosen
                    if x["unitId"] in (hook_id, ending_id))
    budget_report = {
        "target": round(target, 3),
        "hardLimit": round(max(target * 1.08, target + 4), 3),
        "predicted": pre_fit_seconds,
        "final": total,
        "deviationPct": (round((total - target) / target * 100, 1)
                         if target else 0.0),
        "mustKeepSeconds": round(must_keep, 3),
        "compressibleSeconds": round(max(0.0, pre_fit_seconds - must_keep), 3),
        "dropped": [{
            "unitId": x["unitId"], "type": x.get("type"),
            "start": x.get("start"), "end": x.get("end"),
            "seconds": round(_dur(x), 2),
            "importance": round(float(x.get("importance") or 0), 3),
            "reason": "超出目标预算，按最小超额裁剪丢弃（不切碎事件）",
        } for x in dropped],
        "overrunReason": "",
    }
    if total > budget_report["hardLimit"] + 0.5:
        budget_report["overrunReason"] = (
            "可丢弃段不足：hook/ending 受保护，剩余段总时长仍超硬上限")
    elif total < target * 0.85:
        budget_report["overrunReason"] = (
            "裁剪后低于目标下限：宁可短，也不拿低价值内容或切碎事件凑时长")
    segments = _build_segments(chosen, per, m.get("id") or "", resolved)
    plan_id = _plan_id(m.get("id"), target, style, segments, extra)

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
    contract_audit.setdefault("cutKinds", {})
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
    contract_audit["cutRespected"] = all(x["unitId"] not in cut_ids
                                         for x in chosen)
    contract_audit["finalSegments"] = len(segments)
    contract_audit["finalSeconds"] = total

    plan = {
        "schema": SCHEMA,
        "planId": plan_id,
        "sourceId": m.get("id") or "",
        "sourcePath": resolved,
        "sourceName": m.get("name") or "",
        "sourceDuration": round(duration, 3),
        "targetDuration": round(target, 3),
        "style": style,
        "engine": ("rules+llm" if per else "rules"),
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": {
            "segments": len(segments),
            "duration": total,
            "target": round(target, 3),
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
            "antecedentsAdded": len(antecedents_added),
            "orphanAntecedentsPruned": len(orphan_antecedents),
            "takeGroups": len(take_groups_found),
            "takeCollapsed": sum(len(x.get("removed") or [])
                                 for x in take_folded),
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
        "budget": budget_report,
        "contract": contract_audit,
        "takeGroups": take_groups_found,
        "cut": cut_rows,
        "invalidEvents": bad[:20],
        "warnings": warnings,
    }
    out_dir = U.store_dir(m)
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
            out_dir=out_dir)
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
                     extra, use_llm, elapsed, fingerprint, out_dir):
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
    not_chosen = []
    for u in kept:
        if u["unitId"] in chosen_ids:
            continue
        if u["unitId"] in drop_ids:
            why = "超预算丢弃（重要度 %.3f）" % float(u.get("importance") or 0)
        elif u.get("lowConfidence"):
            why = "模型未选（低置信候选）"
        else:
            why = "模型未选"
        not_chosen.append({"unitId": u["unitId"], "eventId": u["eventId"],
                           "start": u["start"], "end": u["end"],
                           "type": u["type"],
                           "importance": round(float(u.get("importance") or 0), 4),
                           "reason": why})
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
            "target": round(float(target), 3), "style": style,
            "extra": str(extra or ""), "use_llm": bool(use_llm),
            "model": MODEL, "seed": DECISION_SEED,
            "temperature": DECISION_TEMPERATURE, "top_p": DECISION_TOP_P,
            "orderPolicy": ORDER_POLICY,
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
            "keepRoles": {u["unitId"]: (u.get("role") or "") for u in chosen},
            "autoFilled": [u["unitId"] for u in (auto_filled or [])],
            "autoFillReason": ("模型少选时按重要度补足"
                               "（importance>=0.35、与已选重叠<30%）"
                               if auto_filled else ""),
            "dropped": [u["unitId"] for u in (dropped or [])],
            "notChosen": not_chosen,
        },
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
    return {"identical": not diffs, "diffs": diffs[:50],
            "oldFingerprint": old_res.get("fingerprint"),
            "newFingerprint": new_fp,
            "oldDuration": old_res.get("duration"),
            "newDuration": plan["summary"]["duration"]}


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
    r = build(rec["source"]["path"],
              target=params.get("target") or 180,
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
