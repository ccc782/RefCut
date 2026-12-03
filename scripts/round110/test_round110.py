# -*- coding: utf-8 -*-
"""第110轮测试：Take 代表一致性、高价值保护、叙事闭环与事件完整性。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide as D  # noqa: E402
from core import take_groups as TG  # noqa: E402

RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:220] if detail else ""), flush=True)
    return bool(cond)


def unit(uid, eid, start, end, typ="冲突", imp=0.7, quotes=None,
         arc="", thread="", value=None, base="", parent=""):
    return {
        "unitId": uid, "eventId": eid, "eventIds": [eid],
        "baseUnitId": base or "", "groupId": eid,
        "start": float(start), "end": float(end), "type": typ,
        "arcRole": arc, "thread": thread, "parentEventId": parent,
        "importance": float(imp), "confidence": 0.8,
        "quotes": quotes if quotes is not None else ["这是一段有明确内容的台词"],
        "summary": "测试事件 %s，包含可理解的对话内容" % eid,
        "value": value or {"humor": 0.1, "conflict": 0.6,
                           "narrative": 0.6, "info": 0.5},
        "personIds": ["P1"], "who": ["甲"],
    }


def cut(uid, eid, kind="duplicate", rep="", reason=""):
    return {"id": uid, "eventId": eid, "kind": kind, "replaceWith": rep,
            "reason": reason, "start": 0, "end": 10}


def group(gid, ids, rep):
    return {"takeGroupId": gid, "unitIds": list(ids),
            "representativeId": rep, "confidence": 0.9}


# ---------------------------------------------------------------- take 组
def test_take_group_revives_representative():
    a = unit("u1", "e1", 0, 20, imp=0.8, quotes=["你这话说得完全不对"])
    b = unit("u2", "e1", 20, 40, imp=0.6, quotes=["同一段话的重复版本"])
    chosen, cuts, actions = TG.reconcile(
        [], [group("t1", ["u1", "u2"], "u1")],
        [cut("u2", "e1", "duplicate", "u1")], [a, b])
    bases = {TG._base(x) for x in chosen}
    check("take: 整组无人保留时恢复代表", "u1" in bases, bases)
    check("take: 代表不再留在 cut 表",
          all(str(r.get("id")).split("~")[0] != "u1" for r in cuts))
    check("take: 重复成员指向恢复代表",
          any(r.get("id") == "u2" and r.get("replaceWith") == "u1"
              for r in cuts))
    check("take: 记录恢复动作",
          any(x.get("action") == "revived_take_representative"
              for x in actions))


def test_take_group_no_independent_rep_revokes():
    a = unit("u1", "e1", 0, 8, imp=0.2, quotes=["嗯"])
    b = unit("u2", "e1", 8, 16, imp=0.2, quotes=["嗯"])
    chosen, cuts, actions = TG.reconcile(
        [], [group("t1", ["u1", "u2"], "u1")],
        [cut("u2", "e1", "duplicate", "u1")], [a, b])
    check("take: 没有独立价值代表时不强行恢复", not chosen, chosen)
    row = next((r for r in cuts if r.get("id") == "u2"), {})
    check("take: 撤销无效 duplicate 分类",
          row.get("kind") == "low_value" and not row.get("replaceWith"),
          row)
    check("take: 记录撤销原因",
          any(x.get("action") == "revoked_duplicate_no_rep"
              for x in actions))


def test_duplicate_invalid_rep_restores_high_value():
    a = unit("u2", "e2", 0, 20, imp=0.82,
             quotes=["这段冲突有完整的来回和结果"])
    chosen, cuts, actions = TG.reconcile(
        [], [], [cut("u2", "e2", "duplicate", "uX")], [a])
    check("duplicate: 高价值短候选在代表失效时恢复",
          any(TG._base(x) == "u2" for x in chosen), chosen)
    check("duplicate: 恢复后撤销 cut 行",
          all(r.get("id") != "u2" for r in cuts), cuts)


def test_duplicate_low_value_revoked_not_restored():
    a = unit("u2", "e2", 0, 20, imp=0.2, quotes=["嗯嗯"])
    chosen, cuts, actions = TG.reconcile(
        [], [], [cut("u2", "e2", "duplicate", "uX")], [a])
    check("duplicate: 低价值候选不因修代表而保留", not chosen, chosen)
    row = next((r for r in cuts if r.get("id") == "u2"), {})
    check("duplicate: 低价值候选撤销 duplicate 分类",
          row.get("kind") == "low_value" and not row.get("replaceWith"), row)


def test_valid_replacement_is_kept():
    a = unit("u1", "e1", 0, 10, imp=0.7)
    b = unit("u2", "e1", 10, 20, imp=0.6)
    chosen, cuts, actions = TG.reconcile(
        [a], [], [cut("u2", "e1", "duplicate", "u1")], [a, b])
    row = next((r for r in cuts if r.get("id") == "u2"), {})
    check("duplicate: 代表已在最终集合时保留删除",
          row.get("replaceWith") == "u1" and row.get("repairAction") == "validated",
          row)


# ---------------------------------------------------------------- 校验不变量
def _seg(sid, start, end, tl_start=0.0):
    return {"segmentId": sid, "sourceStart": start, "sourceEnd": end,
            "timelineStart": tl_start, "timelineEnd": tl_start + (end - start)}


def test_final_validate_duplicate_invariant():
    a = unit("u1", "e1", 0, 10)
    b = unit("u2", "e1", 10, 20)
    segs = [_seg("s1", 0, 10)]
    bad = D._final_validate(
        segs, [a], {"u2"}, [a, b], "", "", set(), 100, 10,
        cut_rows=[cut("u2", "e1", "duplicate", "uX")],
        groups=[group("t1", ["u1", "u2"], "u1")])
    check("validate: 代表未进入最终集合时报错",
          not bad["ok"] and any("duplicate_representative" in e
                                for e in bad["errors"]),
          bad["errors"])
    good = D._final_validate(
        segs, [a, b], set(), [a, b], "", "", set(), 100, 20,
        cut_rows=[cut("u2", "e1", "duplicate", "u1")],
        groups=[group("t1", ["u1", "u2"], "u1")])
    check("validate: 代表已保留时通过",
          good["ok"] and good["checks"].get("takeRepresentativesValid"),
          good)


# ---------------------------------------------------------------- 叙事顺序
def test_narrative_order_moves_response_after_parent():
    parent = unit("u1", "e2", 50, 60, arc="冲突")
    child = unit("u2", "e3", 20, 30, arc="回应", parent="e2")
    ordered = D._order_narrative([child, parent], "", "", "variety")
    check("order: 回应被移到父事件之后",
          [x["unitId"] for x in ordered] == ["u1", "u2"],
          [x["unitId"] for x in ordered])


# ---------------------------------------------------------------- 事件完整性
def test_event_coverage_repair_merges_pieces():
    b = "ubase"
    p1 = unit(b + "~c1", "e1", 0, 7.49, base=b)
    p2 = unit(b + "~c2", "e1", 7.7, 10.5, base=b)
    p3 = unit(b + "~c3", "e1", 12.7, 19.9, base=b)
    chosen, dropped, actions = D._repair_event_coverage(
        [p1], [p2, p3], [p1, p2, p3], 100, "", "", set(), [])
    check("coverage: 恢复同一事件的完整区间",
          len(chosen) == 1 and chosen[0]["start"] == 0
          and chosen[0]["end"] == 19.9, chosen)
    check("coverage: 不再留下被截断的碎片", not dropped, dropped)
    check("coverage: 记录事件完整性修复",
          any(a.get("action") == "restored_event_coverage" for a in actions))


# ---------------------------------------------------------------- 高价值保护
def test_high_value_protection_and_defer():
    other = unit("u00000000", "e0", 0, 10, imp=0.6, typ="解释")
    other["summary"] = "售后流程解释，说明不需要刷礼物"
    other["quotes"] = ["售后流程是这样的，不需要刷礼物"]
    hum = unit("u1", "e1", 100, 118, imp=0.65, typ="调侃",
               value={"humor": 0.92, "conflict": 0.0,
                      "narrative": 0.5, "info": 0.3})
    hum["summary"] = "APP 名字谐音调侃，两人笑场"
    hum["quotes"] = ["你这名字看着有点像剧本"]
    long = unit("u2", "e2", 200, 245, imp=0.88, typ="笑点",
                value={"humor": 0.92, "conflict": 0.6,
                       "narrative": 0.6, "info": 0.3})
    long["summary"] = "寻找录屏时误发照片的喜剧误会"
    long["quotes"] = ["我让你发视频，你怎么发了一张照片"]
    dup = unit("u3", "e3", 300, 320, imp=0.7, typ="冲突",
               value={"humor": 0.1, "conflict": 0.9,
                      "narrative": 0.6, "info": 0.3})
    dup["summary"] = "围绕剧本问题的重复质疑"
    dup["quotes"] = ["你到底是不是剧本，你正面回答我"]
    cuts = [
        cut("u1", "e1", "filler", "", "APP 名称调侃，与主线无关"),
        cut("u2", "e2", "low_value", "", "寻找录屏的过程性内容"),
        cut("u3", "e3", "context_only", "",
            "重复质疑，已被保留的 u00000000 涵盖核心冲突"),
    ]
    chosen, cuts2, actions, protected = D._protect_high_value(
        [other], [other, hum, long, dup], cuts, target=300)
    bases = {D._base_id(x) for x in chosen}
    check("high: 短笑点无替代时恢复", "u1" in bases, bases)
    check("high: 超长笑点记录预算权衡而不是硬塞",
          "u2" not in bases
          and any(a.get("unitId") == "u2"
                  and a.get("decision") == "deferred_budget_tradeoff"
                  for a in actions), actions)
    check("high: 删除理由点名的保留替代被认可",
          "u3" not in bases
          and any(a.get("unitId") == "u3"
                  and a.get("decision") == "covered_by_retained_substitute"
                  for a in actions), actions)
    check("high: 恢复项进入预算保护", "u1" in protected, protected)


# ---------------------------------------------------------------- 质疑回应
def test_thread_response_restores_explicit_reply():
    q = unit("uq", "e11", 0, 10, typ="质疑", arc="提出问题",
             imp=0.6, quotes=["我就觉得这个借口比较扯"])
    r = unit("ur", "e12", 11, 25, typ="解释", arc="回应",
             imp=0.55, quotes=["确确实实是骗我了而且还把我拉黑了"])
    res = unit("uz", "e33", 100, 120, typ="结果", arc="结果",
               imp=0.5, quotes=["客服最后给了赔偿"])
    understanding = {
        "events": [
            {"id": "e11", "start": 0, "end": 10, "type": "质疑",
             "arcRole": "提出问题"},
            {"id": "e12", "start": 11, "end": 25, "type": "解释",
             "arcRole": "回应"},
            {"id": "e33", "start": 100, "end": 120, "type": "结果",
             "arcRole": "结果"},
        ],
        "threads": [{"topic": "售后争议", "events": ["e11", "e12", "e33"]}],
    }
    chosen, cuts, actions = D._restore_thread_responses(
        [q], [q, r, res], understanding, [])
    bases = {D._base_id(x) for x in chosen}
    check("response: 单方质疑补明确回应", "ur" in bases, bases)
    check("response: 结果事件不被误当成直接回应", "uz" not in bases, bases)
    check("response: 记录回应来源",
          any(a.get("action") == "restored_thread_response"
              and a.get("responseFor") == "e11" for a in actions), actions)


# ---------------------------------------------------------------- 真实重放
def _replay(path):
    p = ROOT / path
    if not p.exists():
        return None
    return D.replay(str(p))


def test_real_replay_4min():
    r = _replay("docs/verification/round105/real-4min/after105-run1-decision.json")
    if not r:
        check("replay 4min: 决策记录存在", False, "记录不存在")
        return
    check("replay 4min: 成功", r.get("ok"), r.get("error"))
    if not r.get("ok"):
        return
    p = r["plan"]
    ids = [s.get("eventId") for s in p["segments"]]
    check("replay 4min: 时长在硬上限内",
          p["summary"]["duration"] <= p["validation"]["hardLimit"] + 0.5,
          p["summary"]["duration"])
    check("replay 4min: e11 高价值笑点恢复", "e11" in ids, ids)
    check("replay 4min: e3 回应排在 e2/e5 父事件之后",
          ids.index("e3") > ids.index("e5"), ids)
    check("replay 4min: take 代表不变量通过",
          p["validation"]["checks"].get("takeRepresentativesValid"))
    r2 = _replay("docs/verification/round105/real-4min/after105-run1-decision.json")
    check("replay 4min: 同一记录重放指纹一致",
          r2 and r2["plan"]["planId"] == p["planId"], r2 and r2["plan"]["planId"])


def test_real_replay_60min():
    r = _replay("docs/verification/round107/real-60min/run3-decision.json")
    if not r:
        check("replay 60min: 决策记录存在", False, "记录不存在")
        return
    check("replay 60min: 成功", r.get("ok"), r.get("error"))
    if not r.get("ok"):
        return
    p = r["plan"]
    ids = [s.get("eventId") for s in p["segments"]]
    c = p["contract"]
    check("replay 60min: 时长在硬上限内",
          p["summary"]["duration"] <= p["validation"]["hardLimit"] + 0.5,
          p["summary"]["duration"])
    check("replay 60min: take 代表不变量通过",
          p["validation"]["checks"].get("takeRepresentativesValid"))
    check("replay 60min: t1 代表 e17 保留", "e17" in ids, ids)
    check("replay 60min: t5 代表 e188 保留", "e188" in ids, ids)
    check("replay 60min: e12 质疑回应保留", "e12" in ids, ids)
    check("replay 60min: e33 线索结果保留", "e33" in ids, ids)
    check("replay 60min: e42 由合并片段覆盖",
          any("e42" in (s.get("eventIds") or []) for s in p["segments"]),
          [s.get("eventIds") for s in p["segments"]])
    check("replay 60min: 高价值审计记录完整",
          len(c.get("highValueAudit") or []) >= 5,
          len(c.get("highValueAudit") or []))
    check("replay 60min: 无 duplicate 代表缺失错误",
          not any("duplicate_representative" in e
                  for e in p["validation"].get("errors") or []),
          p["validation"].get("errors"))


def main():
    test_take_group_revives_representative()
    test_take_group_no_independent_rep_revokes()
    test_duplicate_invalid_rep_restores_high_value()
    test_duplicate_low_value_revoked_not_restored()
    test_valid_replacement_is_kept()
    test_final_validate_duplicate_invariant()
    test_narrative_order_moves_response_after_parent()
    test_event_coverage_repair_merges_pieces()
    test_high_value_protection_and_defer()
    test_thread_response_restores_explicit_reply()
    test_real_replay_4min()
    test_real_replay_60min()
    passed = sum(1 for x in RES if x["ok"])
    print("\n%d/%d PASS" % (passed, len(RES)), flush=True)
    return 0 if passed == len(RES) else 1


if __name__ == "__main__":
    sys.exit(main())
