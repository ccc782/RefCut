# -*- coding: utf-8 -*-
"""第112轮测试：直播运营互动识别、混合内容裁切与主线保护。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import content_function as CF  # noqa: E402
from core import cut_contract as CC  # noqa: E402
from core import decide as D  # noqa: E402

RES = []
SKIP = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:220] if detail else ""), flush=True)
    return bool(cond)


def skip(name, why):
    SKIP.append({"name": name, "reason": why})
    print("SKIP " + name + "  | " + why, flush=True)


def utts(start, end, lines):
    n = max(1, len(lines))
    step = (end - start) / n
    return [{"i": i, "start": round(start + i * step, 3),
             "end": round(start + (i + 1) * step, 3), "text": t}
            for i, t in enumerate(lines)]


def mk(uid, eid, start, end, lines, thread="", arc="", value=None,
       model_fn="", imp=0.7):
    u = {
        "unitId": uid, "eventId": eid, "eventIds": [eid],
        "groupId": eid, "start": float(start), "end": float(end),
        "type": "调侃", "arcRole": arc, "thread": thread,
        "parentEventId": "", "relatedEventIds": [],
        "importance": imp, "confidence": 0.8,
        "quotes": [x for x in lines if x][:3],
        "summary": "测试事件 " + eid,
        "value": value or {"humor": 0.1, "conflict": 0.5,
                           "narrative": 0.5, "info": 0.4,
                           "completeness": 0.9},
        "personIds": ["P1"], "who": ["甲"],
        "modelFunction": model_fn,
        "modelReason": "测试用保留理由",
    }
    u["ops"] = CF.classify(u, utts(start, end, lines))
    return u


# ------------------------------------------------------------ 内容功能识别
def test_pure_gift_thanks():
    u = mk("u1", "e1", 0, 20, [
        "感谢感谢感谢老板送的礼物",
        "谢谢谢谢悠悠xii送的抖音号",
    ])
    info = u["ops"]
    check("功能: 纯感谢礼物判 gift_thanks",
          info["function"] == "gift_thanks", info)
    check("功能: 运营占比 >=0.9", info["opsRatio"] >= 0.9, info["opsRatio"])
    check("功能: 纯运营被判 ops_only", CF.ops_only(u))


def test_normal_conflict_not_flagged():
    u = mk("u2", "e2", 0, 20, [
        "你这话说得完全不对",
        "我凭什么要听你的",
    ], thread="争吵")
    check("功能: 正常冲突不误判", u["ops"]["function"] == "",
          u["ops"])


def test_mixed_clause_keeps_content():
    u = mk("u3", "e3", 0, 20, [
        "谢谢老板送的礼物",
        "不过你刚才说的那个事情我不同意",
    ])
    info = u["ops"]
    check("混合: 感谢+正事判 mixed", info["function"] == "mixed", info)
    check("混合: 给出可保留的内容子区间",
          bool(info.get("suggestedTrim")), info.get("suggestedTrim"))
    check("混合: 不按纯运营删除", not CF.ops_only(u))


def test_single_sentence_mixed_not_deleted():
    u = mk("u4", "e4", 0, 10, [
        "谢谢老板送的礼物不过你这话我不同意",
    ])
    check("混合: 单句夹感谢+反驳判 mixed",
          u["ops"]["function"] == "mixed", u["ops"])
    check("混合: 单句不会整段当运营删", not CF.ops_only(u))


def test_gift_with_story_link_not_ops_only():
    u = mk("u5", "e5", 0, 15, [
        "感谢感谢老板送的火箭",
        "就因为他刷了这个火箭两个人吵起来了",
    ], thread="礼物引发的冲突", arc="冲突")
    check("主线: 礼物引发冲突不算纯运营", not CF.ops_only(u),
          u["ops"].get("storyLinkBasis"))


# ------------------------------------------------------------ 决策保护
def test_high_value_kind_ignores_ops():
    u = mk("u6", "e6", 0, 20, [
        "感谢感谢感谢悠悠xii送的抖音号",
    ], value={"humor": 0.92, "conflict": 0.0, "narrative": 0.7,
              "info": 0.2, "completeness": 1.0})
    check("高价值: 运营互动 humor 0.92 不算高价值笑点",
          D._high_value_kind(u) == "", D._high_value_kind(u))


def test_protect_high_value_does_not_resurrect_gift():
    u = mk("u7", "e7", 0, 20, [
        "感谢感谢感谢悠悠xii送的抖音号",
    ], value={"humor": 0.92, "conflict": 0.0, "narrative": 0.7,
              "info": 0.2, "completeness": 1.0})
    chosen, cuts, actions, protected = D._protect_high_value(
        [], [u], [{"id": "u7", "kind": "filler", "reason": "感谢礼物"}],
        target=120)
    check("高价值: 不把感谢礼物恢复进成片", not chosen, chosen)
    check("高价值: 不进入预算保护", "u7" not in protected, protected)


def test_topup_never_refills_gift():
    gift = mk("g1", "e1", 0, 20, ["感谢感谢感谢老板送的礼物"],
              imp=0.9)
    normal = mk("n1", "e2", 30, 40, ["我跟你说这个事没完"], imp=0.5)
    chosen, added = D._topup([], [gift, normal], target=15)
    ids = {x["unitId"] for x in chosen}
    check("补足: 不拿感谢礼物凑时长", "g1" not in ids, ids)
    check("补足: 正常内容仍可补", "n1" in ids, ids)


def test_guard_demotes_model_kept_gift():
    u = mk("u8", "e8", 0, 20, ["感谢感谢感谢老板送的礼物"],
           model_fn="humor")
    chosen, cuts, actions, hook, ending = D._guard_content_function(
        [u], [], "", "")
    check("守卫: 模型保留的感谢礼物被拦下", not chosen, chosen)
    check("守卫: 生成 broadcast_ops 删除记录",
          cuts and cuts[0]["kind"] == "broadcast_ops", cuts)
    check("守卫: 审计记录模型理由",
          actions and actions[0]["modelFunction"] == "humor", actions)


def test_guard_keeps_linked_gift():
    u = mk("u9", "e9", 0, 15, [
        "感谢感谢老板送的火箭",
        "就因为他刷了这个火箭两个人吵起来了",
    ], thread="礼物引发的冲突", arc="冲突", model_fn="conflict")
    chosen, cuts, actions, hook, ending = D._guard_content_function(
        [u], [], "u9", "u9")
    check("守卫: 有主线证据的礼物互动保留", chosen and chosen[0]["unitId"] == "u9")
    check("守卫: 保留时不写删除记录", not cuts, cuts)


def test_value_score_penalises_ops():
    gift = mk("g2", "e1", 0, 20, ["感谢感谢感谢老板送的礼物"], imp=0.7)
    normal = mk("n2", "e2", 30, 50, ["你这话说得不对"], imp=0.7)
    check("预算: 运营互动价值分更低",
          D._value_score(gift) < D._value_score(normal),
          (D._value_score(gift), D._value_score(normal)))


def test_trim_snaps_to_utterance():
    u = mk("u10", "e10", 0, 20, ["一", "二", "三", "四"])
    us = utts(0, 20, ["一", "二", "三", "四"])
    got = D._apply_trim(u, [5.2, 14.8], us)
    check("裁切: 贴到句界", got and abs(got["start"] - 5.0) < 0.01
          and abs(got["end"] - 15.0) < 0.01, got)


def test_trim_rejects_too_short():
    u = mk("u11", "e11", 0, 20, ["一", "二"])
    us = utts(0, 20, ["一", "二"])
    check("裁切: 不足 1.5s 拒绝", D._apply_trim(u, [0, 1], us) is None)


def test_contract_accepts_broadcast_ops():
    units = [mk("u12", "e12", 0, 20, ["感谢感谢感谢老板送的礼物"]),
             mk("u13", "e13", 30, 40, ["你这话说得不对"])]
    obj = {"keep": [{"id": "u13", "role": "冲突", "reason": "有效冲突"}],
           "cut": [{"id": "u12", "kind": "broadcast_ops",
                    "reason": "直播运营"}]}
    errs = CC.validate(obj, ["u12", "u13"], strict=True)
    check("契约: broadcast_ops 是合法删除类型", not errs, errs)
    out = CC.normalize({"keep": [{"id": "u12", "role": "收尾",
                                  "function": "gift_thanks",
                                  "trim": [1, 5], "reason": "x"}],
                        "cut": []}, units)
    keep = out["keep"][0]
    check("契约: keep 保留 function", keep.get("function") == "gift_thanks", keep)
    check("契约: keep 保留 trim", keep.get("trim") == [1, 5], keep)


# ------------------------------------------------------------ 真实素材
def _load(sid):
    p = Path.home() / "AppData/Local/RefCut/understanding" / sid / "understanding.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def test_real_piaorou_e2():
    u = _load("8044e44e50e0")
    if not u:
        skip("真实: 飘柔 e2 判 gift_thanks", "理解缓存不存在")
        return
    units, _ = D._units(u, float(u["material"]["duration"]))
    e2 = next((x for x in units if x["eventId"] == "e2"), None)
    check("真实: 飘柔 e2 判 gift_thanks",
          bool(e2) and e2["ops"]["function"] == "gift_thanks",
          e2 and e2["ops"])
    check("真实: 飘柔 e2 运营占比 >=0.9",
          bool(e2) and e2["ops"]["opsRatio"] >= 0.9,
          e2 and e2["ops"]["opsRatio"])
    check("真实: 飘柔 e2 无主线证据",
          bool(e2) and not e2["ops"]["storyLinkBasis"],
          e2 and e2["ops"]["storyLinkBasis"])


def test_real_piaorou_guard():
    u = _load("8044e44e50e0")
    if not u:
        skip("真实: 飘柔 e2 被守卫拦下", "理解缓存不存在")
        return
    units, _ = D._units(u, float(u["material"]["duration"]))
    e2 = next((x for x in units if x["eventId"] == "e2"), None)
    e2 = dict(e2)
    e2["modelFunction"] = "humor"   # 模拟第110轮模型把它当笑点保留
    e2["modelReason"] = "互动环节：感谢礼物并调侃人气，平衡直播氛围"
    chosen, cuts, actions, hook, ending = D._guard_content_function(
        [e2], [], e2["unitId"], "")
    check("真实: 第110轮保留的感谢段被拦下", not chosen, chosen)
    check("真实: 删除记录带原模型理由",
          cuts and "感谢礼物" in cuts[0]["reason"], cuts)


def test_real_regression_no_false_positive():
    for sid, name in (("b78cbdde15fa", "4分钟"),
                      ("69f95224cf47", "60分钟")):
        u = _load(sid)
        if not u:
            skip("回归: %s 无运营误判" % name, "理解缓存不存在")
            continue
        units, _ = D._units(u, float(u["material"]["duration"]))
        flagged = [x for x in units if CF.ops_only(x)]
        check("回归: %s 无运营误判（%d 候选）" % (name, len(units)),
              not flagged,
              [(x["eventId"], x["ops"]["function"]) for x in flagged][:5])


def main():
    for fn in [
        test_pure_gift_thanks, test_normal_conflict_not_flagged,
        test_mixed_clause_keeps_content, test_single_sentence_mixed_not_deleted,
        test_gift_with_story_link_not_ops_only, test_high_value_kind_ignores_ops,
        test_protect_high_value_does_not_resurrect_gift,
        test_topup_never_refills_gift, test_guard_demotes_model_kept_gift,
        test_guard_keeps_linked_gift, test_value_score_penalises_ops,
        test_trim_snaps_to_utterance, test_trim_rejects_too_short,
        test_contract_accepts_broadcast_ops, test_real_piaorou_e2,
        test_real_piaorou_guard, test_real_regression_no_false_positive,
    ]:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            check(fn.__name__ + " 未抛异常", False, "%s: %s" % (type(exc).__name__, exc))
    passed = sum(1 for r in RES if r["ok"])
    out = {"total": len(RES), "passed": passed,
           "failed": len(RES) - passed, "skipped": len(SKIP),
           "results": RES, "skips": SKIP}
    p = ROOT / "docs/verification/round112"
    p.mkdir(parents=True, exist_ok=True)
    (p / "tests.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n%d/%d PASS, %d SKIP" % (passed, len(RES), len(SKIP)))
    return 0 if passed == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
