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

HIGH_VALUE_TYPES = ("笑点", "反转", "冲突", "现场冲突", "互怼",
                    "情绪爆发", "高潮", "质疑")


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


def _uid_in_text(text):
    return re.findall(r"(?<![0-9A-Za-z])u[0-9a-f]{8,}", str(text or ""))


def _base(unit):
    return str((unit or {}).get("baseUnitId") or (unit or {}).get("unitId") or "")


def independent_value(unit):
    """判断一个候选是否值得在缺少有效代表时被恢复。

    第110轮真实问题：t1/t2/t5 的代表没有进入最终选择，整组内容丢失；
    t4 的代表只是“嗯”声，恢复它只会给成片加噪声。这里不按单一分数
    决定，而是同时看有效台词、笑点/冲突价值和重要度。
    """
    unit = unit or {}
    quotes = " ".join(str(q) for q in (unit.get("quotes") or []))
    cleaned = re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】]", "",
                     quotes)
    cleaned = re.sub(r"[嗯啊哦噢呀吧呢哈对是的了嘛呃]+", "", cleaned)
    value = unit.get("value") or {}
    humor = float(value.get("humor") or 0)
    conflict = float(value.get("conflict") or 0)
    importance = float(unit.get("importance") or 0)
    typ = str(unit.get("type") or "")
    high = (humor >= 0.8 or conflict >= 0.75
            or (typ in HIGH_VALUE_TYPES and importance >= 0.65))
    meaningful = len(cleaned)
    return {
        "meaningfulChars": meaningful,
        "humor": round(humor, 3),
        "conflict": round(conflict, 3),
        "importance": round(importance, 4),
        "high": bool(high),
        "independent": bool(meaningful >= 8 and (importance >= 0.35 or high)),
        "score": round(importance + (0.15 if high else 0.0)
                       + min(0.10, meaningful / 200.0), 4),
    }


def _pick_candidate(units, preferred_id=""):
    """从组内候选里选代表：优先原代表，其次独立价值最高的成员。"""
    rows = [u for u in units if u]
    if not rows:
        return None, None
    by_id = {u["unitId"]: u for u in rows}
    preferred = by_id.get(preferred_id)
    scored = sorted(
        rows,
        key=lambda u: (-independent_value(u)["score"],
                       -float(u.get("importance") or 0),
                       float(u.get("start") or 0),
                       u["unitId"]),
    )
    if preferred and independent_value(preferred)["independent"]:
        return preferred, "group_representative"
    for u in scored:
        if independent_value(u)["independent"]:
            return u, "highest_independent_value"
    return scored[0], "highest_fallback_value"


def reconcile(chosen, groups, cut_rows, pool, protect=None, no_revive=None):
    """修复 take 代表与最终保留集合脱节（第110轮）。

    不变量：``duplicate_removed => valid_representative_in_final_selection``。

    * 组内已有保留成员：选一个有效代表，其他重复行指向它；
    * 组内无人保留：恢复原代表/最高价值成员，撤销它的 cut 行；
    * 找不到独立价值代表：撤销 duplicate 声明，按低价值/上下文删除；
    * 非 take 组的 duplicate：先找同线程已保留结果做替代，再找 reason
      里点名的已保留候选，最后才恢复候选本身。

    返回 ``(chosen, cut_rows, actions)``；所有代表选择、重指、撤销和恢复
    都写入 actions，供方案 contract 审计。
    """
    chosen = list(chosen or [])
    cut_rows = [dict(r) for r in (cut_rows or [])]
    pool = list(pool or [])
    protect = {str(x) for x in (protect or ()) if x}
    no_revive = {str(x) for x in (no_revive or ()) if x}
    by_id = {}
    for u in pool:
        by_id[str(u.get("unitId"))] = u
    for u in chosen:
        by_id.setdefault(str(u.get("unitId")), u)

    def unit_for(uid):
        uid = str(uid or "")
        if uid in by_id:
            return by_id[uid]
        base = uid.split("~", 1)[0]
        return by_id.get(base)

    def chosen_bases():
        return {_base(u) for u in chosen if _base(u)}

    groups = list(groups or [])
    gid_by_uid = {}
    group_by_id = {}
    for g in groups:
        group_by_id[str(g.get("takeGroupId") or "")] = g
        for uid in g.get("unitIds") or []:
            gid_by_uid[str(uid)] = g

    actions = []

    def _remove_cut_for(base_id):
        nonlocal cut_rows
        before = len(cut_rows)
        cut_rows = [
            r for r in cut_rows
            if str(r.get("id") or "").split("~", 1)[0] != base_id
        ]
        return before - len(cut_rows)

    def _add(unit, reason, action, **extra):
        nonlocal chosen
        base_id = _base(unit)
        if not base_id or base_id in chosen_bases():
            return False
        piece = dict(unit)
        piece["takeRevived"] = True
        piece["takeRepairReason"] = reason
        piece.setdefault("takeGroupRole", "representative")
        chosen.append(piece)
        removed = _remove_cut_for(base_id)
        row = {
            "takeGroupId": piece.get("takeGroupId") or "",
            "action": action,
            "unitId": base_id,
            "eventId": piece.get("eventId") or "",
            "reason": reason,
            "removedCutRows": removed,
            "beforeChosen": sorted(chosen_bases() - {base_id}),
            "afterChosen": sorted(chosen_bases()),
        }
        row.update(extra)
        actions.append(row)
        return True

    def _set_rep(row, rep_id, action, original, basis=""):
        original = str(original or "")
        if str(row.get("replaceWith") or "") == rep_id:
            if row.get("repairAction"):
                return
            row["repairAction"] = "validated"
            row["representativeBasis"] = basis or "existing_replace_with"
            return
        row["originalReplaceWith"] = original
        row["replaceWith"] = rep_id
        row["repairAction"] = action
        row["representativeBasis"] = basis or action
        actions.append({
            "takeGroupId": row.get("takeGroupId") or "",
            "action": action,
            "unitId": str(row.get("id") or ""),
            "eventId": row.get("eventId") or "",
            "originalReplaceWith": original,
            "effectiveRepresentative": rep_id,
            "reason": basis or action,
        })

    # ---- 1) take 组：保证组内有且只有一个最终代表 ----
    for g in groups:
        gid = str(g.get("takeGroupId") or "")
        gids = {str(x) for x in (g.get("unitIds") or []) if x}
        rows = [
            r for r in cut_rows
            if str(r.get("id") or "").split("~", 1)[0] in gids
        ]
        dup_rows = [r for r in rows
                    if str(r.get("kind") or "").lower() == "duplicate"]
        replacement_rows = [r for r in rows if r.get("replaceWith")]
        if not dup_rows and not replacement_rows:
            continue
        members = [u for u in chosen if _base(u) in gids]
        if len(members) > 1:
            preferred = by_id.get(str(g.get("representativeId") or ""))
            rep = next(
                (u for u in members if _base(u) == _base(preferred)),
                None,
            )
            if rep is None:
                rep = max(members, key=lambda u: (
                    independent_value(u)["score"],
                    float(u.get("importance") or 0),
                    -float(u.get("start") or 0),
                    u["unitId"],
                ))
            keep_members = []
            for u in members:
                if u is rep or _base(u) in protect:
                    keep_members.append(u)
                    continue
                chosen = [x for x in chosen if x is not u]
                cut_rows.append({
                    "id": u["unitId"],
                    "eventId": u.get("eventId") or "",
                    "start": u.get("start"),
                    "end": u.get("end"),
                    "kind": "duplicate",
                    "replaceWith": _base(rep),
                    "originalReplaceWith": "",
                    "repairAction": "collapsed_extra_member",
                    "representativeBasis": "same_take_group",
                    "reason": "take 组 %s 只保留一个代表；该成员为重复候选"
                              % gid,
                    "source": "take_group_reconcile",
                })
                actions.append({
                    "takeGroupId": gid, "action": "collapsed_extra_member",
                    "unitId": _base(u), "eventId": u.get("eventId") or "",
                    "effectiveRepresentative": _base(rep),
                    "reason": "同一 take 组只保留一个最终代表",
                })
            members = keep_members
        if members:
            rep = members[0]
            rep_id = _base(rep)
            _remove_cut_for(rep_id)
            for r in cut_rows:
                if str(r.get("id") or "").split("~", 1)[0] not in gids:
                    continue
                if str(r.get("kind") or "").lower() == "duplicate":
                    _set_rep(r, rep_id, "repointed_to_chosen_member",
                             r.get("replaceWith"),
                             "same_take_group_chosen_member")
                elif r.get("replaceWith"):
                    _set_rep(r, rep_id, "repointed_to_chosen_member",
                             r.get("replaceWith"),
                             "same_take_group_chosen_member")
            continue
        # 组内没有任何保留成员：选一个独立价值代表恢复
        cands = [by_id[x] for x in gids if x in by_id]
        cand, why = _pick_candidate(
            cands, str(g.get("representativeId") or ""))
        if (cand and independent_value(cand)["independent"]
                and _base(cand) not in no_revive):
            _add(cand, "take 组 %s 的代表未进入最终选择，恢复代表（%s）"
                 % (gid, why), "revived_take_representative",
                 takeGroupId=gid, effectiveRepresentative=_base(cand),
                 representativeBasis=why)
            rep_id = _base(cand)
            for r in cut_rows:
                if str(r.get("id") or "").split("~", 1)[0] not in gids:
                    continue
                if str(r.get("kind") or "").lower() == "duplicate":
                    _set_rep(r, rep_id, "repointed_to_revived_representative",
                             r.get("replaceWith"), why)
                elif r.get("replaceWith"):
                    _set_rep(r, rep_id, "repointed_to_revived_representative",
                             r.get("replaceWith"), why)
        else:
            # 代表本身没有独立价值：撤销 duplicate 声明，保留低价值删除。
            for r in list(cut_rows):
                if str(r.get("id") or "").split("~", 1)[0] not in gids:
                    continue
                if str(r.get("kind") or "").lower() == "duplicate":
                    r["originalKind"] = r.get("kind")
                    r["originalReplaceWith"] = r.get("replaceWith") or ""
                    r["kind"] = "low_value"
                    r["replaceWith"] = ""
                    r["repairAction"] = "revoked_duplicate_no_rep"
                    r["representativeBasis"] = "no_independent_representative"
                    r["reason"] = ((r.get("reason") or "")
                                   + "；重复声明缺少有独立价值的代表，"
                                     "撤销 duplicate 分类，按低价值删除").strip("；")
                    actions.append({
                        "takeGroupId": gid,
                        "action": "revoked_duplicate_no_rep",
                        "unitId": str(r.get("id") or ""),
                        "eventId": r.get("eventId") or "",
                        "originalReplaceWith": r.get("originalReplaceWith"),
                        "reason": "组内没有值得恢复的独立代表；不伪造替代版本",
                    })
                elif r.get("replaceWith"):
                    r["originalReplaceWith"] = r.get("replaceWith") or ""
                    r["replaceWith"] = ""
                    r["repairAction"] = "replacement_revoked_no_rep"
                    r["reason"] = ((r.get("reason") or "")
                                   + "；原替代引用没有进入最终选择，已撤销"
                                   ).strip("；")
                    actions.append({
                        "takeGroupId": gid,
                        "action": "replacement_revoked_no_rep",
                        "unitId": str(r.get("id") or ""),
                        "eventId": r.get("eventId") or "",
                        "originalReplaceWith": r.get("originalReplaceWith"),
                        "reason": "替代引用失效，且组内没有值得恢复的代表",
                    })

    # ---- 2) 非 take 组的 duplicate / replaceWith ----
    for r in list(cut_rows):
        if r not in cut_rows:
            continue
        uid = str(r.get("id") or "")
        if not uid:
            continue
        unit = unit_for(uid)
        if not unit:
            continue
        base_id = _base(unit)
        if gid_by_uid.get(base_id):
            continue  # 已在 take 组处理
        kind = str(r.get("kind") or "").lower()
        original_rep = str(r.get("replaceWith") or "")
        rep_unit = unit_for(original_rep) if original_rep else None
        if rep_unit and _base(rep_unit) in chosen_bases():
            _remove_cut_for(_base(rep_unit))
            _set_rep(r, _base(rep_unit), "validated", original_rep,
                     "replacement_in_final_selection")
            continue
        # 同线程已保留的结果/收尾，可作为“重复转述”的替代证据。
        thread = str(unit.get("thread") or "")
        thread_rep = None
        if thread:
            candidates = [
                u for u in chosen
                if str(u.get("thread") or "") == thread
                and (str(u.get("arcRole") or "") in ("结果", "收尾")
                     or str(u.get("type") or "") in ("结果", "收尾"))
            ]
            if candidates:
                thread_rep = max(candidates, key=lambda u: (
                    float(u.get("importance") or 0),
                    -float(u.get("start") or 0),
                    u["unitId"],
                ))
        if thread_rep and kind == "duplicate":
            _set_rep(r, _base(thread_rep), "substituted_by_thread_result",
                     original_rep, "same_thread_result")
            continue
        # reason 里点名的已保留候选
        chosen_mention = ""
        for rid in _uid_in_text(r.get("reason")):
            ru = unit_for(rid)
            if ru and _base(ru) in chosen_bases():
                chosen_mention = _base(ru)
                break
        if chosen_mention and kind == "duplicate":
            _set_rep(r, chosen_mention, "repointed_from_reason",
                     original_rep, "reason_named_candidate")
            continue
        if kind != "duplicate":
            # filler/low_value 上的 replaceWith 只是“被谁覆盖”的说明；
            # 目标没保留时撤销引用，不强行恢复低价值目标。
            if original_rep:
                r["originalReplaceWith"] = original_rep
                r["replaceWith"] = ""
                r["repairAction"] = "replacement_revoked_not_kept"
                r["reason"] = ((r.get("reason") or "")
                               + "；原替代引用未进入最终选择，已撤销"
                               ).strip("；")
                actions.append({
                    "takeGroupId": "",
                    "action": "replacement_revoked_not_kept",
                    "unitId": uid,
                    "eventId": r.get("eventId") or "",
                    "originalReplaceWith": original_rep,
                    "reason": "非重复删除不强制要求替代版本；失效引用不保留",
                })
            continue
        # duplicate 但没有任何有效替代：只恢复“高价值且时长可控”的候选。
        # 普通重复片段即使台词完整，也不应为了修代表而把整条成片撑爆；
        # 撤销 duplicate 分类、按低价值删除，比伪造替代更诚实。
        info = independent_value(unit)
        restore_ok = (info["independent"]
                      and (info["high"] or info["importance"] >= 0.75)
                      and (float(unit.get("end") or 0)
                           - float(unit.get("start") or 0)) <= 30.0)
        if restore_ok and base_id not in no_revive:
            if _add(unit, "重复声明缺少有效代表，恢复有独立价值的候选",
                    "restored_duplicate_without_rep",
                    takeGroupId="", effectiveRepresentative=base_id,
                    representativeBasis="self_restored"):
                continue
        # 没有独立价值：撤销 duplicate 分类，按低价值删除。
        r["originalKind"] = r.get("kind")
        r["originalReplaceWith"] = original_rep
        r["kind"] = "low_value"
        r["replaceWith"] = ""
        r["repairAction"] = "revoked_duplicate_no_rep"
        r["representativeBasis"] = "no_independent_representative"
        r["reason"] = ((r.get("reason") or "")
                       + "；重复声明缺少可验证代表，撤销 duplicate 分类，"
                         "按低价值删除").strip("；")
        actions.append({
            "takeGroupId": "",
            "action": "revoked_duplicate_no_rep",
            "unitId": uid,
            "eventId": r.get("eventId") or "",
            "originalReplaceWith": original_rep,
            "reason": "没有有效替代，且候选本身没有独立价值",
        })

    # ---- 3) 最终一致性：任何已保留单元都不能再留在 cut 表 ----
    live = chosen_bases()
    kept_rows = []
    for r in cut_rows:
        rid = str(r.get("id") or "")
        base_id = rid.split("~", 1)[0]
        if base_id in live:
            actions.append({
                "takeGroupId": r.get("takeGroupId") or "",
                "action": "cut_row_removed_for_chosen_unit",
                "unitId": rid,
                "eventId": r.get("eventId") or "",
                "reason": "该单元已进入最终保留集合，删除记录必须撤销",
            })
            continue
        # 第110轮硬性不变量：duplicate_removed => 有效代表在最终集合。
        # 走到这里说明该行没有进入 chosen；如果它还声称自己是重复删除，
        # 必须能指向一个最终保留的代表，否则撤销 duplicate 分类。
        kind = str(r.get("kind") or "").lower()
        rep = str(r.get("replaceWith") or "")
        if not rep and kind == "duplicate":
            for rid2 in _uid_in_text(r.get("reason")):
                if str(rid2).split("~", 1)[0] in live:
                    rep = str(rid2)
                    break
            if rep:
                r["originalReplaceWith"] = r.get("originalReplaceWith") or ""
                r["replaceWith"] = rep
                r["repairAction"] = "repointed_from_reason"
                r["representativeBasis"] = "reason_named_candidate"
        if kind == "duplicate" or rep:
            rep_base = rep.split("~", 1)[0]
            if not rep or rep_base not in live:
                if kind == "duplicate":
                    r["originalKind"] = r.get("kind")
                    r["originalReplaceWith"] = rep
                    r["kind"] = "low_value"
                    r["replaceWith"] = ""
                    r["repairAction"] = "revoked_duplicate_no_rep"
                    r["representativeBasis"] = "no_valid_final_representative"
                    r["reason"] = ((r.get("reason") or "")
                                   + "；最终集合中没有有效代表，撤销 duplicate 分类"
                                   ).strip("；")
                    actions.append({
                        "takeGroupId": r.get("takeGroupId") or "",
                        "action": "revoked_duplicate_no_rep",
                        "unitId": rid,
                        "eventId": r.get("eventId") or "",
                        "originalReplaceWith": rep,
                        "reason": "最终集合中没有有效代表，不能保留重复删除声明",
                    })
                else:
                    r["originalReplaceWith"] = rep
                    r["replaceWith"] = ""
                    r["repairAction"] = "replacement_revoked_not_kept"
                    r["reason"] = ((r.get("reason") or "")
                                   + "；原替代引用未进入最终集合，已撤销"
                                   ).strip("；")
                    actions.append({
                        "takeGroupId": r.get("takeGroupId") or "",
                        "action": "replacement_revoked_not_kept",
                        "unitId": rid,
                        "eventId": r.get("eventId") or "",
                        "originalReplaceWith": rep,
                        "reason": "替代引用未进入最终集合",
                    })
        kept_rows.append(r)
    return chosen, kept_rows, actions
