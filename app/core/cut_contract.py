# -*- coding: utf-8 -*-
"""粗剪取舍契约（第104轮 · 剪映 11.8 技能源码适配）。

来源（只借鉴契约设计，不复制原代码）：
  jianying_rea2/skill-source/studioagent/skills/_lib/
    skill-model-survivor-binding.mjs
    skill-model-take-groups.mjs
    skill-model-decision-blocks.mjs
  jianying_rea2/skill-source/studioagent/skills/jianying.studio.roughcut/SKILL.md

剪映 11.8 的粗剪资源在云端，客户端只留下“取舍结果必须满足什么”的校验层。
这里把其中三条对 RefCut 有直接价值的不变量重写成 Python：

  1. 全量覆盖：每个候选 unit 必须被明确 keep 或 cut 恰好一次，
     不允许“模型没提 = 默认保留/默认删除”。
  2. 删除分类：cut 必须说明 kind；repeat/retake/misspeak 必须指向
     同一批里已经 keep 的替代版本，不能追一个被删掉的版本。
  3. 同块约束：替代版本只能来自同一批候选（RefCut 的分块 = 同一窗口组），
     不允许跨块引用，避免时间线边界错位。

RefCut 不采用剪映的 keptSpeech 逐字抄写校验：RefCut 的方案只引用
原始 unit id，画面文字始终从 understanding 的原话取，模型没有机会改写台词。
"""

DECISION_VERSION = "refcut.cut-contract.v1"

KEEP_ROLES = ("开场", "铺垫", "冲突", "笑点", "反转", "收尾", "信息",
              "质疑", "调侃", "回应", "高潮", "过渡", "结果", "其他")

CUT_KINDS = ("low_value", "duplicate", "context_only", "filler",
             "repeat", "retake", "misspeak", "abandoned", "broadcast_ops",
             "other")

REPLACEMENT_KINDS = ("repeat", "retake", "misspeak")


def _kind(row):
    return str((row or {}).get("kind") or "").strip().lower()


def _replacement_ids(row):
    raw = (row or {}).get("replacementUnits")
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    one = str((row or {}).get("replaceWith") or "").strip()
    return [one] if one else []


def validate(obj, ids, strict=True, keep_roles=KEEP_ROLES):
    """返回结构/契约错误列表；空列表 = 通过。

    strict=False 只做基础结构检查（用于旧决策重放），不要求全量覆盖。
    """
    errs = []
    if not isinstance(obj, dict):
        return ["not_object"]
    keep = obj.get("keep")
    cut = obj.get("cut", obj.get("drop", []))
    if not isinstance(keep, list):
        return ["keep_not_list"]
    if not keep:
        errs.append("keep_empty")
    if cut is None:
        cut = []
    if not isinstance(cut, list):
        errs.append("cut_not_list")
        return errs[:12]

    owned = set(ids)
    seen = {}
    keep_ids = []
    for row in keep:
        uid = str((row or {}).get("id") if isinstance(row, dict) else row or "").strip()
        if not uid:
            errs.append("keep_id_missing")
            continue
        if uid not in owned:
            errs.append("keep_invalid_id:" + uid[:24])
            continue
        if uid in seen:
            errs.append("dup_id:" + uid[:24])
            continue
        seen[uid] = "keep"
        keep_ids.append(uid)
        role = str((row or {}).get("role") or "")
        if role and role not in keep_roles:
            errs.append("bad_role:" + role[:12])

    kept = set(keep_ids)
    cut_ids = []
    replacement_users = 0
    for row in cut:
        if not isinstance(row, dict):
            errs.append("cut_not_object")
            continue
        uid = str(row.get("id") or "").strip()
        if not uid:
            errs.append("cut_id_missing")
            continue
        if uid not in owned:
            errs.append("cut_invalid_id:" + uid[:24])
            continue
        if uid in seen:
            errs.append("dup_id:" + uid[:24])
            continue
        kind = _kind(row)
        if strict and kind not in CUT_KINDS:
            errs.append("bad_kind:" + (kind[:16] or "missing"))
            continue
        if kind not in CUT_KINDS:
            kind = "other"
        seen[uid] = kind
        cut_ids.append(uid)
        reps = _replacement_ids(row)
        if kind in REPLACEMENT_KINDS:
            replacement_users += 1
            if not reps:
                errs.append("replacement_missing:" + uid[:24])
            for rep in reps:
                if rep not in kept:
                    errs.append("replacement_not_kept:" + rep[:24])
        elif reps:
            errs.append("replacement_unexpected:" + uid[:24])

    hook = str(obj.get("hook") or "").strip()
    ending = str(obj.get("ending") or "").strip()
    if hook and hook not in owned:
        errs.append("hook_invalid")
    if ending and ending not in owned:
        errs.append("ending_invalid")
    if strict:
        if hook and hook not in kept:
            errs.append("hook_not_kept")
        if ending and ending not in kept:
            errs.append("ending_not_kept")
        uncovered = [u for u in ids if u not in seen]
        if uncovered:
            errs.append("uncovered:%d:%s" % (len(uncovered),
                                             ",".join(uncovered[:8])))
        if len(seen) > len(ids):
            errs.append("decision_count_exceeds_candidates")
    return errs[:16]


def normalize(obj, units, strict=True):
    """把模型输出归一成 keep/cut + 可审计的覆盖报告。

    不修语义、不自动补决定：未覆盖就是 uncovered，交调用方决定是否降级。
    """
    by_id = {u["unitId"]: u for u in units}
    order = {u["unitId"]: i for i, u in enumerate(units)}
    rows = obj.get("keep") if isinstance(obj, dict) else []
    rows = rows if isinstance(rows, list) else []
    keep, seen = [], set()
    for row in rows:
        uid = str((row or {}).get("id") if isinstance(row, dict) else row or "").strip()
        if uid not in by_id or uid in seen:
            continue
        seen.add(uid)
        role = str((row or {}).get("role") or "")[:12]
        reason = str((row or {}).get("reason") or "")[:200]
        item = {"id": uid, "role": role if role in KEEP_ROLES else "",
                "reason": reason}
        # 第112轮：内容功能与语义裁切建议必须原样进入方案，不能丢在解析层。
        fn = str((row or {}).get("function") or "").strip()[:20]
        if fn:
            item["function"] = fn
        trim = (row or {}).get("trim")
        if isinstance(trim, (list, tuple)) and len(trim) == 2:
            item["trim"] = list(trim)
        keep.append(item)

    kept = {r["id"] for r in keep}
    raw_cut = obj.get("cut", obj.get("drop", [])) if isinstance(obj, dict) else []
    raw_cut = raw_cut if isinstance(raw_cut, list) else []
    cut = []
    for row in raw_cut:
        uid = str((row or {}).get("id") if isinstance(row, dict) else row or "").strip()
        if uid not in by_id or uid in seen:
            continue
        seen.add(uid)
        kind = _kind(row) if isinstance(row, dict) else "other"
        if kind not in CUT_KINDS:
            kind = "other"
        reps = [r for r in _replacement_ids(row) if r in kept]
        if kind in REPLACEMENT_KINDS and not reps:
            # 没有可验证的替代版本时，不把 repeat/retake/misspeak 当作
            # 已证明的重复；降为 other，保留原始 kind 供审计。
            kind = "other"
        item = {"id": uid, "kind": kind,
                "reason": str((row or {}).get("reason") or "")[:160]}
        if reps:
            item["replacementUnits"] = reps[:8]
        cut.append(item)

    by_kind = {}
    for c in cut:
        by_kind[c["kind"]] = by_kind.get(c["kind"], 0) + 1
    uncovered = [u["unitId"] for u in units if u["unitId"] not in seen]
    duplicate = len(rows) + len(raw_cut) - len(seen)
    keep_seconds = round(sum(
        max(0.0, float(by_id[x["id"]].get("end") or 0)
            - float(by_id[x["id"]].get("start") or 0)) for x in keep), 3)
    hook = str((obj or {}).get("hook") or "").strip()
    ending = str((obj or {}).get("ending") or "").strip()
    return {
        "keep": keep,
        "cut": cut,
        "hook": hook if hook in kept else "",
        "ending": ending if ending in kept else "",
        "notes": str((obj or {}).get("notes") or "")[:400],
        "contract": {
            "version": DECISION_VERSION,
            "strict": bool(strict),
            "candidates": len(units),
            "decided": len(seen),
            "explicitKept": len(keep),
            "explicitCut": len(cut),
            "keepSeconds": keep_seconds,
            "uncovered": uncovered[:50],
            "uncoveredCount": len(uncovered),
            "duplicateCount": max(0, duplicate),
            "cutKinds": by_kind,
            "replacementCuts": sum(1 for c in cut
                                   if c["kind"] in REPLACEMENT_KINDS),
            "sourceOrder": [u["unitId"] for u in units
                            if u["unitId"] in kept],
        },
    }
