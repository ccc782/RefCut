#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
技能库
======

三层，从下往上：

1. engines.json —— 把 145 条外部目录按「做什么」归并成 8 个引擎。
   只有 event-cut（事件剪辑）会动时间线，其余 7 个是归档。

2. catalog.json —— 145 条目录，每条补上 engine / maps_to / runnable。
   只有名字和一句话用途，没有它们的提示词（在人家服务器里）。

3. refcut/*.md —— 我们自己写的 6 条 skill，能吃、能动时间线。
   按「吃瓜切片」这个业务重写，不是把 145 条抄一遍。
   原来的 00-core（底层规则）已经搬到 base_rules.md，单独封印，不再当 skill；
   40-caption（添加字幕）按用户要求下线，都在 refcut/_disabled/ 里留档。

Agent 每一轮只带相关的几条进提示词，不是全塞。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
SKILL_DIR = APP_DIR / "skills"
CATALOG = SKILL_DIR / "catalog.json"
ENGINES = SKILL_DIR / "engines.json"
REF_DIR = SKILL_DIR / "refcut"

# 关键词 → 技能 id。命中即带进这一轮的提示词。
RULES = [
    (("吃瓜", "切片", "直播", "事件", "瓜", "回放"), ["gossip-slice"]),
    (("口癖", "口误", "啰嗦", "紧凑", "口水", "重复", "停顿", "废话"), ["speech-clean"]),
    (("钩子", "开头", "前三秒", "抓人", "第一句"), ["hook"]),
    (("包装", "标题", "花字", "太素", "重点"), ["packaging"]),
    (("切几条", "系列", "批量", "多条", "分成几"), ["long-to-shorts"]),
]

_cache = {"ref": None, "catalog": None, "engines": None}


def _front(text):
    """解析 --- 包起来的头部。"""
    meta = {}
    body = text
    m = re.match(r"^---\s*\n([\s\S]*?)\n---\s*\n?", text)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        body = text[m.end():]
    return meta, body.strip()


def ref_skills():
    """我们自己写的底层 skill。"""
    if _cache["ref"] is not None:
        return _cache["ref"]
    out = []
    if REF_DIR.exists():
        for f in sorted(REF_DIR.glob("*.md")):
            try:
                meta, body = _front(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            out.append({
                "id": meta.get("id") or f.stem,
                "name": meta.get("name") or f.stem,
                "when": meta.get("when", ""),
                "tools": [t.strip() for t in (meta.get("tools") or "").split(",") if t.strip()],
                "body": body,
                "file": str(f),
            })
    _cache["ref"] = out
    return out


def catalog():
    """145 条外部目录。"""
    if _cache["catalog"] is not None:
        return _cache["catalog"]
    items = []
    if CATALOG.exists():
        try:
            data = json.loads(CATALOG.read_text(encoding="utf-8"))
            items = data.get("items") or []
        except Exception:
            items = []
    _cache["catalog"] = items
    return items


def engines():
    """8 个引擎。"""
    if _cache["engines"] is not None:
        return _cache["engines"]
    out = []
    if ENGINES.exists():
        try:
            data = json.loads(ENGINES.read_text(encoding="utf-8"))
            out = data.get("engines") or []
        except Exception:
            out = []
    _cache["engines"] = out
    return out


def engine_of(skill_id):
    """某条外部技能归在哪个引擎。"""
    for it in catalog():
        if it.get("id") == skill_id:
            eid = it.get("engine")
            for e in engines():
                if e.get("id") == eid:
                    return e
            return {"id": eid or "", "name": it.get("engine_cn") or ""}
    return None


def resolve(skill_id):
    """技能 id → 目录条目 + 引擎 + 对应的自研 skill。"""
    item = next((x for x in catalog() if x.get("id") == skill_id), None)
    if not item:
        return {"ok": False, "error": "没有这个技能：%s" % skill_id}
    eng = engine_of(skill_id) or {}
    ref = next((s for s in ref_skills() if s["id"] == item.get("maps_to")), None)
    return {"ok": True, "item": item, "engine": eng, "ref": ref}


def plan_for(skill_id, params=None):
    """点「直接执行」时走这里。

    能本地做的 → mode=local + op；做不了的 → mode=agent + 一段精确提示词。
    这样界面永远有反馈，不会点了没动静。
    """
    params = params or {}
    r = resolve(skill_id)
    if not r.get("ok"):
        return r
    item, eng = r["item"], r["engine"]
    op = item.get("local_op") or ""
    if op:
        return {"ok": True, "mode": "local", "op": op,
                "name": item["name"], "params": params}

    pairs = "、".join("%s=%s" % (k, v) for k, v in params.items()) or "默认"
    target = item.get("maps_to") or ""
    ref = next((s for s in ref_skills() if s["id"] == target), None)
    if ref:
        landing = "落到我们的「%s」：%s" % (ref["name"], ref["when"])
    elif target:
        landing = "落到我们的「%s」" % target
    else:
        landing = "这个能力我们还没做，别硬编，先说明缺什么"

    prompt = (
        "用「%s」这个技能（%s引擎）。\n"
        "参数：%s。\n"
        "%s。\n"
        "要求：直接改时间线，不要先给方案；改完一句话说清改了哪几段、为什么。"
        % (item["name"], eng.get("name") or "", pairs, landing)
    )
    return {"ok": True, "mode": "agent", "prompt": prompt,
            "name": item["name"], "engine": eng.get("name") or "",
            "maps_to": target, "note": item.get("note") or ""}


def match(text):
    """这一句话该带哪几条 skill。core 和 fact-guard 永远在。"""
    t = text or ""
    ids = ["core", "fact-guard"]
    for words, skills in RULES:
        if any(w in t for w in words):
            for s in skills:
                if s not in ids:
                    ids.append(s)
    # 说话里带了"删/剪/改"，默认按吃瓜切片走
    if len(ids) == 2 and any(w in t for w in ("删", "剪", "改", "留", "去掉", "缩短")):
        ids.append("gossip-slice")
    return ids


def prompt_for(ids=None, limit=7000):
    """把选中的 skill 拼成一段给模型的说明。"""
    ids = ids or ["core", "fact-guard"]
    by_id = {s["id"]: s for s in ref_skills()}
    parts = []
    used = 0
    for sid in ids:
        s = by_id.get(sid)
        if not s:
            continue
        block = "【技能 · %s】\n%s\n" % (s["name"], s["body"])
        if used + len(block) > limit:
            break
        parts.append(block)
        used += len(block)
    if not parts:
        return ""
    head = ("这个项目是「吃瓜切片」业务：几个小时的直播回放，"
            "剪成 1-3 分钟、把事情讲清楚的短切片。"
            "下面是你这一轮要遵守的技能：\n\n")
    return head + "\n".join(parts)


def list_all():
    """给界面用的完整清单。"""
    cat = catalog()
    ref = ref_skills()
    items = [{
        "id": it["id"], "name": it["name"],
        "purpose": it.get("purpose", ""), "action": it.get("action", False),
        "family_cn": it.get("family_cn", ""),
        "engine": it.get("engine", ""), "engine_cn": it.get("engine_cn", ""),
        "maps_to": it.get("maps_to", ""), "local_op": it.get("local_op", ""),
        "runnable": bool(it.get("runnable")),
        "note": it.get("note", ""), "params": it.get("params", []),
    } for it in cat]
    return {
        "refcut": [{"id": s["id"], "name": s["name"], "when": s["when"],
                    "tools": s["tools"], "body": s["body"]} for s in ref],
        "engines": engines(),
        "catalog": {"count": len(cat), "items": items},
    }


def reload():
    _cache["ref"] = None
    _cache["catalog"] = None
    _cache["engines"] = None
