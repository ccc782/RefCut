# -*- coding: utf-8 -*-
"""第107轮单元测试：漏答补齐、价值预算、片段组接、停顿缩短。"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402

RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:160] if detail else ""), flush=True)


def unit(uid, s, e, imp=0.6, typ="调侃", **kw):
    row = {"unitId": uid, "eventId": "e-" + uid, "eventIds": ["e-" + uid],
           "groupId": "g-" + uid, "types": [typ], "type": typ,
           "start": s, "end": e, "summary": "s" + uid, "quotes": ["q"],
           "importance": imp, "confidence": 0.9, "value": {}}
    row.update(kw)
    return row


def test_missing_ids():
    units = [unit("u1", 0, 5), unit("u2", 5, 10), unit("u3", 10, 15)]
    picked = {"keep": [{"id": "u1"}], "cut": [{"id": "u3"}]}
    check("漏答识别只报未决 id", decide._missing_ids(picked, units) == ["u2"],
          decide._missing_ids(picked, units))
    picked["cut"].append({"id": "u2"})
    check("keep+cut 覆盖后无漏答", decide._missing_ids(picked, units) == [],
          decide._missing_ids(picked, units))


def test_merge_picked():
    base = {"keep": [{"id": "u1"}, {"id": "u2"}],
            "cut": [{"id": "u3"}], "hook": "u1", "ending": "",
            "notes": "a"}
    extra = {"keep": [{"id": "u2"}, {"id": "u4"}],
             "cut": [{"id": "u3"}, {"id": "u5"}], "hook": "u4",
             "ending": "u4", "notes": "b"}
    merged = decide._merge_picked(base, extra)
    ids = [r["id"] for r in merged["keep"]]
    cuts = [r["id"] for r in merged["cut"]]
    check("补齐只追加新 keep，不重复", ids == ["u1", "u2", "u4"], ids)
    check("补齐 cut 去重且不与 keep 冲突", cuts == ["u3", "u5"], cuts)
    check("补齐不覆盖原 hook", merged["hook"] == "u1", merged["hook"])


def _fake_fill(ch, target, style, extra, on_event, **kw):
    key = kw.get("key") or ""
    if key.endswith("-fill1") or key == "single-fill1":
        return {"keep": [{"id": u["unitId"], "role": "冲突", "reason": "f"}
                         for u in ch],
                "cut": [], "hook": ch[0]["unitId"],
                "ending": ch[-1]["unitId"], "notes": "fill",
                "contract": {}}, ""
    # 第一次只决定前 10 个
    return {"keep": [{"id": u["unitId"], "role": "冲突", "reason": "first"}
                     for u in ch[:10]],
            "cut": [], "hook": ch[0]["unitId"], "ending": ch[0]["unitId"],
            "notes": "partial", "contract": {}}, ""


def test_fill_loop():
    units = [unit("u%03d" % i, i * 2, i * 2 + 1) for i in range(100)]
    calls = []
    orig = decide._llm_pick_once

    def fake(ch, target, style, extra, on_event, **kw):
        calls.append(kw.get("key"))
        return _fake_fill(ch, target, style, extra, on_event, **kw)

    decide._llm_pick_once = fake
    try:
        r, err = decide._llm_pick(units, 100, "variety", "",
                                  lambda m: None)
    finally:
        decide._llm_pick_once = orig
    check("首块漏答触发 fill1 且只补一次", calls.count("chunk001") == 1
          and calls.count("chunk001-fill1") == 1, calls)
    check("补齐后本块不再漏答", (r["contract"]["modelOmitted"] == 0),
          r["contract"])
    check("补齐不重复请求已完成块", calls.count("chunk002") == 1, calls)
    check("补齐轮次和数量入账",
          r["contract"]["initialMissing"] > 0
          and r["contract"]["filledByLlm"] > 0, r["contract"]["completion"])


def test_fill_failure_marks_omitted():
    units = [unit("u%03d" % i, i * 2, i * 2 + 1) for i in range(100)]
    orig = decide._llm_pick_once

    def fake(ch, target, style, extra, on_event, **kw):
        if kw.get("key", "").endswith("-fill1"):
            return None, "bad_json"
        return _fake_fill(ch, target, style, extra, on_event, **kw)

    decide._llm_pick_once = fake
    try:
        r, _err = decide._llm_pick(units, 100, "variety", "",
                                   lambda m: None)
    finally:
        decide._llm_pick_once = orig
    check("补齐失败如实记 model_omitted",
          r["contract"]["modelOmitted"] > 0,
          r["contract"].get("modelOmitted"))


def test_allcut_fill_is_valid():
    """补齐返回“全 cut”是有效决定，不能按 keep_empty 当成格式失败。

    第107轮真实运行（60min run1 chunk001-fill1）模型返回
    {"keep": [], "cut": [...]}，旧逻辑判 keep_empty → 整块补齐失败，
    模型已经做出的删除判断被记成 model_omitted。这里直接打这个路径。
    """
    units = [unit("u1", 0, 5), unit("u2", 5, 10)]
    raw = json.dumps({"keep": [], "cut": [
        {"id": "u1", "kind": "low_value", "reason": "r1"},
        {"id": "u2", "kind": "context_only", "reason": "r2"}]},
        ensure_ascii=False)
    orig_post = decide._post

    def fake_post(prompt, timeout=180, temperature=None, seed=None):
        return {"ok": True, "text": raw, "error": "", "model": "fake",
                "usage": {}, "params": {}, "seconds": 0}

    with tempfile.TemporaryDirectory() as td:
        decide._post = fake_post
        try:
            picked, err = decide._llm_pick_once(
                units, 10, "variety", "", lambda m: None, key="single",
                log_path=str(Path(td) / "incidents.jsonl"),
                allow_empty_keep=True)
        finally:
            decide._post = orig_post
    cuts = [r["id"] for r in (picked or {}).get("cut") or []]
    check("全 cut 补齐不被 keep_empty 丢弃", picked is not None and not err,
          err)
    check("全 cut 的删除决定完整保留", cuts == ["u1", "u2"], cuts)


def test_replay_never_requests():
    units = [unit("u%03d" % i, i * 2, i * 2 + 1) for i in range(60)]
    raw = json.dumps({"keep": [{"id": "u000", "role": "冲突",
                                "reason": "r"}],
                      "cut": [], "hook": "u000", "ending": "u000",
                      "notes": ""}, ensure_ascii=False)
    partial = {"keep": [{"id": "u000", "role": "冲突", "reason": "r"}],
               "cut": [], "hook": "u000", "ending": "u000", "notes": "",
               "raw": raw, "promptSha1": "", "candidates": 60,
               "replayed": True}
    orig_post = decide._post

    def boom(*a, **kw):
        raise RuntimeError("replay 不应请求模型")

    decide._post = boom
    try:
        r, err = decide._llm_pick(units, 100, "variety", "",
                                  lambda m: None, replay={"single": partial})
    finally:
        decide._post = orig_post
    check("离线重放缺 fill 记录也不联网", r is not None and not err, err)
    check("重放缺补齐记录标记 omitted",
          r["contract"]["modelOmitted"] > 0,
          r["contract"].get("modelOmitted"))


def test_cache_accepts_fill_keys():
    with tempfile.TemporaryDirectory() as td:
        calls = {"chunk001": {"raw": "{}", "promptSha1": "a"},
                 "chunk001-fill1": {"raw": "{}", "promptSha1": "b"}}
        params = decide._cache_params(100, "variety", "")
        decide._save_decision_cache(Path(td), "f" * 64, params, calls,
                                    {"planId": "p_x"}, 1)
        obj = decide._load_decision_cache(Path(td), "f" * 64,
                                          ["chunk001"], 100, "variety", "")
        check("缓存允许额外 fill 调用", bool(obj), obj and list(obj))
        check("缓存仍要求基础块齐全",
              decide._load_decision_cache(Path(td), "f" * 64,
                                          ["chunk001", "chunk002"],
                                          100, "variety", "") is None)


def test_budget_value_protection():
    hook = unit("uHook", 0, 5, typ="开场", contextTier="core")
    ending = unit("uEnd", 195, 200, typ="收尾", contextTier="core")
    laugh = unit("uLaugh", 5, 30, imp=0.85, typ="笑点",
                 contextTier="core", narrativeCore=True)
    low = unit("uLow", 30, 60, imp=0.30, typ="解释",
               contextTier="core")
    ctx = unit("uCtx", 60, 100, imp=0.30, typ="解释",
               contextTier="context")
    setup = unit("uSetup", 100, 120, imp=0.40, typ="铺垫",
                 contextTier="setup")
    opt = unit("uOpt", 120, 150, imp=0.20, typ="调侃",
               contextTier="optional")
    chosen = [hook, ending, laugh, low, ctx, setup, opt]
    out, dropped = decide._fit_budget(
        chosen, 100, hook["unitId"], ending["unitId"],
        protect=set(), utterances=[])
    ids = [u["unitId"] for u in out]
    check("高价值笑点优先于低价值上下文保留",
          "uLaugh" in ids and ("uCtx" not in ids or "uOpt" not in ids), ids)
    check("删除项带价值分与备选记录",
          bool(dropped) and "valueScore" in dropped[0]
          or any(u.get("dropAlternatives") is not None for u in dropped),
          [u.get("dropReason") for u in dropped])


def test_budget_floor_protection():
    hook = unit("h", 0, 5, typ="开场", contextTier="core")
    ending = unit("e", 125, 130, typ="收尾", contextTier="core")
    laugh = unit("L", 5, 30, imp=0.85, typ="笑点", contextTier="core",
                 narrativeCore=True)
    big = unit("B", 30, 90, imp=0.20, typ="解释", contextTier="core")
    small = unit("S", 90, 110, imp=0.25, typ="解释", contextTier="context")
    ctx = unit("C", 110, 125, imp=0.20, typ="调侃", contextTier="context")
    out, dropped = decide._fit_budget(
        [hook, ending, laugh, big, small, ctx], 100,
        hook["unitId"], ending["unitId"], protect={laugh["unitId"]},
        utterances=[])
    ids = [u["unitId"] for u in out]
    total = round(sum(decide._dur(u) for u in out), 3)
    check("预算不低于目标 85%", total >= 85.0, total)
    check("为守住下限不牺牲高价值笑点", "L" in ids, ids)
    check("优先牺牲两段低价值上下文",
          "S" not in ids and "C" not in ids, ids)


def test_value_score_multidim():
    plain = unit("a", 0, 10, imp=0.6, typ="解释")
    laugh = unit("b", 0, 10, imp=0.6, typ="笑点", narrativeCore=True,
                 requires=["x"], threadSize=4)
    check("价值分不只看 importance",
          decide._value_score(laugh) > decide._value_score(plain) + 0.2,
          (decide._value_score(plain), decide._value_score(laugh)))


def test_merge_contiguous():
    def seg(sid, s, e, thread):
        return {"segmentId": sid, "sourceId": "m", "groupId": "g" + sid,
                "sourceStart": s, "sourceEnd": e, "timelineStart": s,
                "timelineEnd": e, "eventId": "e" + sid,
                "eventIds": ["e" + sid], "importance": 0.5,
                "confidence": 0.9, "reason": "",
                "evidence": {"thread": thread, "quotes": []},
                "packagingHints": {}}
    rows = [seg("s1", 0, 5, "t"), seg("s2", 5, 10, "t"),
            seg("s3", 10, 15, "other"), seg("s4", 15.2, 20, "t")]
    out = decide._merge_contiguous_segments(rows)
    check("同线程首尾相接合并", len(out) == 3 and out[0]["sourceEnd"] == 10,
          [(x["segmentId"], x["sourceStart"], x["sourceEnd"]) for x in out])
    check("不同线程即使相接也不合并",
          out[1]["sourceStart"] == 10 and out[1]["sourceEnd"] == 15,
          (out[1]["sourceStart"], out[1]["sourceEnd"]))
    check("有间隔的片段不合并", out[2]["sourceStart"] == 15.2,
          out[2]["sourceStart"])


def test_narrative_metrics():
    def seg(sid, s, e, thread, arc="回应"):
        return {"segmentId": sid, "sourceId": "m",
                "sourceStart": s, "sourceEnd": e,
                "timelineStart": s, "timelineEnd": e,
                "evidence": {"thread": thread, "arcRole": arc}}
    rows = [seg("s1", 0, 10, "t1"), seg("s2", 10, 20, "t1"),
            seg("s3", 20, 30, "t2", arc="提出问题")]
    groups = decide._annotate_narrative(rows)
    m = decide._narrative_metrics(rows, groups)
    check("同一线程归为一个叙事事件", len(groups) == 2, len(groups))
    check("叙事指标输出段数/事件数/均值",
          m["segments"] == 3 and m["narrativeEvents"] == 2
          and m["avgSegmentSeconds"] == 10.0, m)
    check("孤立提问计入不完整对话",
          m["isolatedSegments"] >= 1 and m["incompleteDialogues"] >= 1, m)


def test_pause_shrink():
    u = unit("uC", 0, 20, typ="冲突", contextTier="core")
    cuts = [{"start": 5, "end": 7, "kind": "pause", "reasons": ["pause"]}]
    audit = {}
    out = decide._apply_cleanup_units([dict(u)], cuts, {"uC"}, audit)
    check("核心停顿只缩短一半",
          out[0]["end"] == 5.5 and out[1]["start"] == 6.5
          and audit.get("removedSeconds") == 1.0
          and audit.get("shrunkPauses") == 1, audit)


def main():
    test_missing_ids()
    test_merge_picked()
    test_fill_loop()
    test_fill_failure_marks_omitted()
    test_allcut_fill_is_valid()
    test_replay_never_requests()
    test_cache_accepts_fill_keys()
    test_budget_value_protection()
    test_budget_floor_protection()
    test_value_score_multidim()
    test_merge_contiguous()
    test_narrative_metrics()
    test_pause_shrink()
    ok = sum(1 for r in RES if r["ok"])
    print("\n%d/%d PASS" % (ok, len(RES)))
    out = ROOT / "docs" / "verification" / "round107" / "test-round107.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"total": len(RES), "pass": ok,
                               "results": RES}, ensure_ascii=False,
                              indent=1), encoding="utf-8")
    return 0 if ok == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
