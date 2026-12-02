# -*- coding: utf-8 -*-
"""take 组 / 重复内容的确定性分组（第105轮）。

剪映 take-groups 要求 keeps/deletes 连续分块，但 RefCut 的事件单元
可以重叠（同一段对话被不同窗口描述成多条），直接套连续分块会把正常
事件判非法。这里只做 RefCut 能证明的部分：

  * 文本近似（NFKC 去空白后的 char bigram + 包含关系）
  * 时间相邻（默认 120s 内，跨太远的同话题不合并）
  * 同话题优先，但不强求；同类型族加分

分组只提供证据；只有高置信组才由调用方折叠，低置信组只标注，不删。
"""

from __future__ import annotations

import re
import unicodedata

def _norm(text):
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).strip()


def _grams(text):
    s = _norm(text)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def unit_text(unit):
    parts = list(unit.get("quotes") or [])[:3] + [unit.get("summary") or ""]
    return _norm(" ".join(str(x) for x in parts if x))


def _pair_score(a, b):
    ta, tb = unit_text(a), unit_text(b)
    if not ta or not tb:
        return 0.0, ""
    if ta == tb:
        return 1.0, "exact_text"
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(short) >= 8 and long_.startswith(short):
        return 0.92, "prefix_containment"
    if len(short) >= 10 and short in long_:
        return 0.86, "substring_containment"
    j = _jaccard(_grams(ta), _grams(tb))
    if j >= 0.72:
        return j, "bigram_overlap"
    # 同话题 + 同类型族时放宽，但只有 0.60–0.72 的弱证据，不自动折叠。
    if (a.get("thread") and a.get("thread") == b.get("thread")
            and a.get("type") == b.get("type") and j >= 0.60):
        return j, "same_thread_type"
    return j, ""


def build(units, max_gap=120.0, min_score=0.60):
    """返回 take 组；没有可靠重复时返回空表。"""
    rows = list(units or [])
    n = len(rows)
    if n < 2:
        return []
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    pair = {}
    for i in range(n):
        for j in range(i + 1, n):
            a, b = rows[i], rows[j]
            gap = max(0.0, max(float(a.get("start") or 0),
                               float(b.get("start") or 0))
                      - min(float(a.get("end") or 0),
                            float(b.get("end") or 0)))
            if gap > max_gap:
                continue
            score, why = _pair_score(a, b)
            if score < min_score:
                continue
            pair[(i, j)] = (score, why)
            union(i, j)

    buckets = {}
    for i in range(n):
        buckets.setdefault(find(i), []).append(i)
    groups = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        best = 0.0
        why = ""
        for x in range(len(members)):
            for y in range(x + 1, len(members)):
                s, w = pair.get((members[x], members[y]), (0.0, ""))
                if s > best:
                    best, why = s, w
        rep = max(members, key=lambda i: (
            float(rows[i].get("importance") or 0),
            -float(rows[i].get("start") or 0),
            str(rows[i].get("unitId") or "")))
        ordered = sorted(members, key=lambda i: (
            float(rows[i].get("start") or 0), str(rows[i].get("unitId") or "")))
        groups.append({
            "takeGroupId": "t%d" % (len(groups) + 1),
            "unitIds": [rows[i]["unitId"] for i in ordered],
            "representativeId": rows[rep]["unitId"],
            "confidence": round(best, 3),
            "basis": why,
            "autoCollapse": bool(best >= 0.86),
            "start": round(float(rows[ordered[0]].get("start") or 0), 3),
            "_members": members,
        })
    groups.sort(key=lambda g: (g["start"], g["takeGroupId"]))
    for gi, g in enumerate(groups, 1):
        g["takeGroupId"] = "t%d" % gi
        members = g.pop("_members")
        for i in members:
            rows[i]["takeGroupId"] = g["takeGroupId"]
            rows[i]["takeGroupRole"] = ("representative"
                                        if rows[i]["unitId"] == g["representativeId"]
                                        else "alternative")
    return groups


def collapse(chosen, groups, cut_rows=None, protect=None):
    """高置信组只留代表段；返回 (新的 chosen, 新增 cut 行, 折叠记录)。

    只处理 `autoCollapse=true` 的组；低置信组保持原样，只留元数据。
    """
    cut_rows = list(cut_rows or [])
    chosen = list(chosen or [])
    protect = set(protect or ())
    by_gid = {}
    for g in groups or []:
        if not g.get("autoCollapse"):
            continue
        by_gid[g["takeGroupId"]] = g
    keep_ids = {u["unitId"] for u in chosen}
    removed = []
    folded = []
    for g in by_gid.values():
        removed_in_group = []
        members = [u for u in chosen if u["unitId"] in set(g["unitIds"])]
        if len(members) < 2:
            continue
        rep_id = g["representativeId"]
        rep = next((u for u in members if u["unitId"] == rep_id), None)
        if not rep:
            rep = max(members, key=lambda u: (
                float(u.get("importance") or 0), -float(u.get("start") or 0)))
        for u in members:
            if u is rep or u["unitId"] in protect:
                continue
            removed_in_group.append(u["unitId"])
            cut_rows.append({
                "id": u["unitId"], "eventId": u.get("eventId") or "",
                "start": u.get("start"), "end": u.get("end"),
                "kind": "duplicate",
                "replaceWith": rep["unitId"],
                "reason": "take 组 %s 的替代版本（%s，置信 %.2f）"
                          % (g["takeGroupId"], g.get("basis") or "", g["confidence"]),
                "source": "take_group",
            })
            removed.append(u["unitId"])
            keep_ids.discard(u["unitId"])
        folded.append({"takeGroupId": g["takeGroupId"],
                       "kept": rep["unitId"],
                       "removed": removed_in_group,
                       "confidence": g["confidence"]})
    out = [u for u in chosen if u["unitId"] in keep_ids]
    return out, cut_rows, folded
