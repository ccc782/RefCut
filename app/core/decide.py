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

APP_DIR = Path(__file__).resolve().parent.parent
BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
MODEL = os.environ.get("REFCUT_DECIDE_MODEL", "ag/agnes-3.0-flash")

SCHEMA = "refcut.edit-decision/1"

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
            "unitId": "u%d" % (len(units) + 1),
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
            d.update({"unitId": "u%d_%d" % (len(out) + 1, i + 1),
                      "start": round(a, 3), "end": round(b, 3),
                      "splitIndex": i, "splitCount": len(cuts) - 1})
            out.append(d)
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


def _post(prompt, timeout=180):
    body = {"model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False, "max_tokens": 4000, "temperature": 0.2}
    req = urllib.request.Request(
        BASE + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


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


def _llm_pick_once(units, target, style, extra, on_event, label=""):
    """LLM 只做取舍：给它候选 id，不让它算时间。"""
    lines = []
    for u in units:
        quotes = " / ".join((u.get("quotes") or [])[:2])[:120]
        v = u.get("value") or {}
        lines.append(
            "%s | %s | %.1f-%.1fs | 重要度%.2f | "
            "冲突%.2f 趣味%.2f 信息%.2f 完整%.2f | %s | %s"
            % (u["unitId"], u["type"], u["start"], u["end"],
               u["importance"],
               float(v.get("conflict") or 0), float(v.get("humor") or 0),
               float(v.get("info") or 0), float(v.get("completeness") or 0),
               (u.get("summary") or "")[:110], quotes))
    prompt = (
        "你是直播/综艺切片剪辑师。目标成片 %d 秒，风格：%s。\n"
        "下面是已经理解过的事件候选（id | 类型 | 原片时间 | 重要度 | 摘要 | 原话）。\n"
        "请只从候选里选，输出 JSON，不要解释、不要 markdown：\n"
        '{"keep":[{"id":"u1","role":"开场|铺垫|冲突|笑点|反转|收尾|信息","reason":"为什么留"}],'
        '"cut":[{"id":"u3","reason":"为什么删"}],'
        '"hook":"u1","ending":"u5","notes":"整体节奏说明"}\n'
        "规则：\n"
        "- 不许改时间，时间由程序算；你只给 id 和顺序。\n"
        "- keep 的顺序就是播放顺序。\n"
        "- 必须保留冲突/反转/笑点的前因，不许只留情绪最高的一句。\n"
        "- 同一件事的重复描述只留一次。\n"
        "- 候选足够时，keep 总时长必须 ≥ 目标的 85%；不够算漏选。\n"
        "- 总时长尽量接近目标，允许 ±15%%。\n"
        "- 拿不准的可以不选，但 keep 不能为空。\n"
        "候选：\n" + "\n".join(lines)
    )
    if label:
        prompt += ("\n本次候选只是全片的一段：%s。"
                   "只从本段选，不要假设别段内容。" % label)
    if extra:
        prompt += "\n用户额外要求：" + str(extra)[:400]
    on_event("让模型做取舍（%d 个候选，目标 %d 秒）…" % (len(units), target))
    raw = _post(prompt)
    data = _parse_json(raw)
    if not data:
        return None, "LLM 没给出可解析 JSON"
    known = {u["unitId"]: u for u in units}
    keep = []
    for row in (data.get("keep") or []):
        uid = str((row or {}).get("id") or "")
        if uid in known and uid not in [k["id"] for k in keep]:
            keep.append({"id": uid,
                         "role": str((row or {}).get("role") or "")[:12],
                         "reason": str((row or {}).get("reason") or "")[:200]})
    if not keep:
        return None, "LLM keep 为空"
    return {"keep": keep,
            "cut": [{"id": str((r or {}).get("id") or ""),
                     "reason": str((r or {}).get("reason") or "")[:160]}
                    for r in (data.get("cut") or [])],
            "hook": str(data.get("hook") or ""),
            "ending": str(data.get("ending") or ""),
            "notes": str(data.get("notes") or "")[:400]}, ""


def _llm_pick(units, target, style, extra, on_event):
    """候选多时分块取舍。

    以前写死 units[:120]，60 分钟素材第 121 条以后永远进不了决策，
    表现为“素材明明有内容，方案里却没有”。现在按时间顺序切成 60 条一块，
    每块只花本块的预算，最后按时间合并；候选不再被静默截断。
    """
    if len(units) <= 90:
        return _llm_pick_once(units, target, style, extra, on_event)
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
    hook = ending = ""
    for i, ch in enumerate(chunks, 1):
        label = "第 %d/%d 段，%s–%s" % (
            i, len(chunks),
            "%d:%02d" % (int(ch[0]["start"]) // 60, int(ch[0]["start"]) % 60),
            "%d:%02d" % (int(ch[-1]["end"]) // 60, int(ch[-1]["end"]) % 60))
        r, err = _llm_pick_once(ch, int(share), style, extra,
                                on_event, label=label)
        if not r:
            notes.append("%s失败：%s" % (label, err))
            continue
        keeps.extend(r["keep"])
        cuts.extend(r["cut"])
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
    return {"keep": merged, "cut": cuts, "hook": hook,
            "ending": ending, "notes": "；".join(notes)[:400]}, ""


def _overlap_ratio(a, b):
    inter = min(a["end"], b["end"]) - max(a["start"], b["start"])
    if inter <= 0:
        return 0.0
    base = min(a["end"] - a["start"], b["end"] - b["start"])
    return inter / base if base > 0 else 0.0


def _topup(chosen, pool, target, hook_id="", ending_id=""):
    """模型选少了就补，但不拿低价值和重复内容凑数。

    只补 importance >= 0.35、与已选片段重叠 < 30% 的候选；补进来的段
    在方案里标 autoFilled，报告可以单独审计，不冒充模型判断。
    """
    total = sum(_dur(u) for u in chosen)
    low = target * 0.90
    if total >= low:
        return chosen, []
    used = {u["unitId"] for u in chosen}
    cands = [u for u in pool
             if u["unitId"] not in used
             and float(u.get("importance") or 0) >= 0.35]
    cands.sort(key=lambda u: -float(u.get("importance") or 0))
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


def _fit_budget(chosen, target, hook_id="", ending_id=""):
    """超预算时按重要度丢；但 hook/ending 和它们的前因不动。"""
    # 注意：这里不能重排 chosen。模型给的 keep 顺序就是播放顺序，
    # 以前一进来就按时间排序，模型说的"先冲突再反转"直接被抹掉。
    chosen = list(chosen)
    total = sum(_dur(u) for u in chosen)
    hard = max(target * 1.18, target + 8)
    if total <= hard:
        return chosen, []
    protected = {hook_id, ending_id}
    drop_order = sorted(chosen, key=lambda u: (u["unitId"] in protected, u["importance"]))
    dropped = []
    for u in drop_order:
        if total <= hard:
            break
        if u["unitId"] in protected:
            continue
        dropped.append(u)
        chosen.remove(u)
        total -= _dur(u)
    return chosen, dropped


def _order(chosen, hook_id, ending_id, style):
    return _order_impl(chosen, hook_id, ending_id, style, respect_order=False)


def _order_impl(chosen, hook_id, ending_id, style, respect_order=False):
    chosen = list(chosen)
    if not respect_order:
        chosen = sorted(chosen, key=lambda u: (u["start"], u["end"]))
    if not chosen:
        return chosen
    if style in ("variety", "punchy") and hook_id:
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


def build(source, transcript=None, target=180.0, style="variety", extra="",
          use_llm=True, on_event=None):
    """读 understanding → 产出 edit_decision。失败返回 {ok:False,error}。"""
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
    for unit in sorted(units, key=lambda x: (x["start"], x["end"])):
        unit["importance"] = _score(unit, kept, style)
        # 低价值且无证据的段直接不进候选
        if unit["importance"] < 0.12 and not unit.get("quotes"):
            continue
        kept.append(unit)
    if not kept:
        return {"ok": False, "error": "事件价值都过低，无法形成方案"}

    llm_note = ""
    per = {}
    hook_id = ending_id = ""
    cut_rows = []
    if use_llm:
        try:
            picked, why = _llm_pick(kept, int(target), style, extra, ev)
        except Exception as exc:  # noqa: BLE001
            picked, why = None, "%s: %s" % (type(exc).__name__, exc)
        if picked:
            by_id = {x["unitId"]: x for x in kept}
            ordered = [by_id[row["id"]] for row in picked["keep"] if row["id"] in by_id]
            per = {row["id"]: {"role": row.get("role"), "reason": row.get("reason")}
                   for row in picked["keep"]}
            hook_id = picked.get("hook") if picked.get("hook") in by_id else ""
            ending_id = picked.get("ending") if picked.get("ending") in by_id else ""
            cut_rows = [{"eventId": next((e for e in by_id[c["id"]]["eventIds"]), ""),
                         "start": by_id[c["id"]]["start"],
                         "end": by_id[c["id"]]["end"],
                         "reason": c.get("reason") or ""}
                        for c in picked.get("cut") or [] if c.get("id") in by_id]
            llm_note = picked.get("notes") or ""
            # 模型明确给了播放顺序，就按它的来（它才是剪辑师）
            chosen = _order_impl(ordered, hook_id, ending_id, style,
                                 respect_order=True)
        else:
            chosen, why2 = _fallback(kept, target, style)
            llm_note = "回退规则：" + (why or why2)
    else:
        chosen, why2 = _fallback(kept, target, style)
        llm_note = "规则模式：" + why2

    chosen, auto_filled = _topup(chosen, kept, target, hook_id, ending_id)
    if auto_filled:
        chosen = _merge_order(chosen, auto_filled, hook_id, ending_id)
        ev("模型少选，按时长补 %d 段（autoFilled，可审计）" % len(auto_filled))
    chosen, dropped = _fit_budget(chosen, target, hook_id, ending_id)
    if not chosen:
        return {"ok": False, "error": "预算过滤后没有可保留片段"}
    total = round(sum(_dur(x) for x in chosen), 3)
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
    if total > target * 1.18:
        warnings.append("超出目标：%.0f 秒（目标 %.0f）" % (total, target))
    if bad:
        warnings.append("有 %d 个事件时间非法，已跳过" % len(bad))
    if dropped:
        warnings.append("超预算丢弃 %d 段" % len(dropped))
    if auto_filled:
        warnings.append("模型少选，按时长自动补 %d 段（autoFilled，可审计）"
                        % len(auto_filled))
    if not resolve_source(m.get("path") or ""):
        warnings.append("素材路径不可直接访问，应用时会再校验")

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
    ev("方案完成：%d 段 / %.0f 秒 / %s" % (len(segments), total, plan_id))
    return {"ok": True, "plan": plan, "json": str(jp),
            "latest": str(out_dir / "edit_decision.json"),
            "dir": str(out_dir)}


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
