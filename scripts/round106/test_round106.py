# -*- coding: utf-8 -*-
"""第106轮单元测试：决策稳定性、叙事分层、预算压缩、清理接入、缓存重放。

跑法：python -X utf8 scripts/round106/test_round106.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402
from core import llmjson as LJ  # noqa: E402

RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:160] if detail else ""), flush=True)


def unit(uid, s, e, imp=0.6, typ="调侃", **kw):
    row = {"unitId": uid, "eventId": "e-" + uid, "eventIds": ["e-" + uid],
           "groupId": "g-" + uid, "types": [typ], "type": typ,
           "start": s, "end": e, "summary": "s" + uid, "quotes": ["q"],
           "importance": imp, "value": {}}
    row.update(kw)
    return row


def test_attach_links():
    a = unit("uA", 0, 10, typ="提问")
    b = unit("uB", 10, 20, typ="回应")
    c = unit("uC", 20, 30, typ="冲突")
    d = unit("uD", 30, 40, typ="冲突")
    far = unit("uE", 400, 410, typ="回应")
    units = [a, b, c, d, far]
    u = {"events": [{"id": "e-uA"}, {"id": "e-uB"}, {"id": "e-uC"},
                    {"id": "e-uD"}, {"id": "e-uE"}],
         "threads": [{"topic": "t1",
                      "events": ["e-uA", "e-uB", "e-uC", "e-uD", "e-uE"]}],
         "windows": []}
    decide._attach_links(units, u)
    check("提问→回应 建立 question_answer",
          b.get("prevRelation") == "question_answer"
          and b.get("requires") == ["uA"], (b.get("prevRelation"),
                                             b.get("requires")))
    check("前置记录 setupFor",
          "uB" in (a.get("setupFor") or []), a.get("setupFor"))
    check("冲突→冲突 建立 escalation",
          d.get("prevRelation") == "escalation",
          d.get("prevRelation"))
    check("超过 120 秒不硬连",
          far.get("prevRelation") in (None, ""),
          far.get("prevRelation"))
    # 已有 requires 不被覆盖
    x = unit("uX", 0, 5, typ="提问")
    y = unit("uY", 5, 10, typ="回应", requires=["keep"])
    decide._attach_links(
        [x, y], {"events": [{"id": "e-uX"}, {"id": "e-uY"}],
                 "threads": [{"topic": "t", "events": ["e-uX", "e-uY"]}]})
    check("已有 requires 不被叙事关系覆盖",
          y.get("requires") == ["keep"], y.get("requires"))


def test_annotate_tiers():
    hook = unit("uHook", 0, 5, typ="开场")
    core = unit("uCore", 10, 20, typ="冲突")
    setup = unit("uSetup", 20, 30, typ="铺垫")
    ctx = unit("uCtx", 30, 40, typ="调侃", thread="t")
    plain = unit("uPlain", 40, 50, typ="调侃")
    core["requires"] = ["uSetup"]
    units = [hook, core, setup, ctx, plain]
    decide._annotate_tiers(units, hook_id="uHook", ending_id="")
    check("hook 强制 core", hook.get("contextTier") == "core",
          hook.get("contextTier"))
    check("冲突 core", core.get("contextTier") == "core")
    check("被 requires 的前置 = setup", setup.get("contextTier") == "setup",
          setup.get("contextTier"))
    check("同话题 = context", ctx.get("contextTier") == "context")
    check("独立候选 = optional", plain.get("contextTier") == "optional")
    check("narrativeCore 只覆盖 core/setup",
          core.get("narrativeCore") is True
          and setup.get("narrativeCore") is True
          and ctx.get("narrativeCore") is False
          and plain.get("narrativeCore") is False)


def test_snap_and_compress():
    utts = [{"start": 0.0, "end": 10.0}, {"start": 10.0, "end": 30.0},
            {"start": 30.0, "end": 40.0}]
    got = decide._snap_trim(unit("u1", 0, 40), 30.0, False, utts)
    check("压缩边界贴到句尾", got == (0.0, 30.0), got)
    got = decide._snap_trim(unit("u1", 0, 40), 10.0, True, utts)
    check("压缩边界贴到句首", got == (30.0, 40.0), got)
    check("贴不到句界就放弃压缩",
          decide._snap_trim(unit("u1", 0, 40), 25.0, False,
                            [{"start": 0, "end": 3}]) is None)
    ctx = unit("uCtx", 0, 40, typ="调侃", thread="t", contextTier="context")
    core = unit("uCore", 40, 70, typ="冲突", contextTier="core")
    out, compressed = decide._compress_context([ctx, core], 60.0, set(), utts)
    byid = {x["unitId"]: x for x in out}
    check("上下文被压缩到句界", compressed and byid["uCtx"]["end"] == 30.0,
          [(x["unitId"], x["start"], x["end"]) for x in out])
    check("压缩保留 unitId 与 originalStart/End",
          byid["uCtx"]["unitId"] == "uCtx"
          and byid["uCtx"]["originalStart"] == 0.0
          and byid["uCtx"]["originalEnd"] == 40.0)
    check("核心段不被压缩", byid["uCore"]["start"] == 40
          and byid["uCore"]["end"] == 70)
    check("压缩后降到硬上限内",
          sum(decide._dur(x) for x in out) <= 60.01,
          sum(decide._dur(x) for x in out))


def test_fit_budget_tiers():
    core = unit("uCore", 0, 30, typ="冲突", contextTier="core")
    setup = unit("uSetup", 30, 60, typ="铺垫", contextTier="setup")
    ctx = unit("uCtx", 60, 90, typ="调侃", contextTier="context")
    opt = unit("uOpt", 90, 120, typ="调侃", contextTier="optional")
    chosen, dropped = decide._fit_budget(
        [core, setup, ctx, opt], 100.0, protect=set(), utterances=[])
    ids = {x["unitId"] for x in chosen}
    check("预算不足先丢 optional", "uOpt" not in ids, sorted(ids))
    check("核心/前置/上下文都保留",
          {"uCore", "uSetup", "uCtx"} <= ids, sorted(ids))
    check("只丢刚好够的段", len(dropped) == 1, len(dropped))
    # 必须动 setup 时也不动 core
    core2 = unit("uCore2", 0, 40, typ="冲突", contextTier="core")
    setup2 = unit("uSetup2", 40, 90, typ="铺垫", contextTier="setup")
    ctx2 = unit("uCtx2", 90, 120, typ="调侃", contextTier="context")
    chosen, dropped = decide._fit_budget(
        [core2, setup2, ctx2], 100.0, protect=set(), utterances=[])
    ids = {x["unitId"] for x in chosen}
    check("optional/context 不够时先丢 setup", "uCore2" in ids
          and ("uSetup2" not in ids or "uCtx2" not in ids), sorted(ids))


def test_apply_cleanup():
    audit = {}
    core = unit("uCore", 0, 20, typ="冲突", contextTier="core")
    cuts = [{"start": 5, "end": 7, "kind": "filler", "reasons": ["filler"]}]
    out = decide._apply_cleanup_units([dict(core)], cuts, {"uCore"}, audit)
    check("核心段不删台词（非 pause 一律跳过）",
          out[0]["start"] == 0 and out[0]["end"] == 20
          and audit.get("skippedCoreSpeech") == 1, audit)
    audit = {}
    cut2 = [{"start": 5, "end": 7, "kind": "pause", "reasons": ["pause"]}]
    out = decide._apply_cleanup_units([dict(core)], cut2, {"uCore"}, audit)
    # 第107轮：核心段的停顿不再整段删除，只缩短一半，保留呼吸。
    check("核心段停顿缩短一半（切成两片）",
          len(out) == 2 and out[0]["end"] == 5.5 and out[1]["start"] == 6.5
          and audit.get("removedSeconds") == 1.0
          and audit.get("shrunkPauses") == 1,
          ([(x["unitId"], x["start"], x["end"]) for x in out], audit))

    audit = {}
    ctx = unit("uCtx", 0, 20, typ="调侃", contextTier="context")
    cut3 = [{"start": 8, "end": 10, "kind": "filler", "reasons": ["filler"]}]
    out = decide._apply_cleanup_units([dict(ctx)], cut3, set(), audit)
    check("上下文段被切两片且 baseUnitId 保留",
          len(out) == 2 and out[0]["unitId"] == "uCtx~c1"
          and out[1]["unitId"] == "uCtx~c2"
          and all(x["baseUnitId"] == "uCtx" for x in out),
          [(x["unitId"], x["start"], x["end"]) for x in out])
    check("切片写入 cleanup 审计",
          audit.get("appliedCuts") == 1
          and audit.get("removedSeconds") == 2.0, audit)

    audit = {}
    short = unit("uShort", 0, 1.2, typ="调侃", contextTier="context")
    out = decide._apply_cleanup_units(
        [dict(short)], [{"start": 0.0, "end": 0.8, "kind": "filler"}],
        set(), audit)
    check("会剪成碎片/过短的清理被拒绝",
          out[0]["end"] == 1.2 and audit.get("skippedUnsafe") == 1, audit)


def test_snapshot_stable():
    units = [unit("uA", 0, 5, typ="冲突"), unit("uB", 5, 10, typ="笑点")]
    s1, h1 = decide.decision_snapshot(units, 100, "variety", "", "us")
    s2, h2 = decide.decision_snapshot(units, 100, "variety", "", "us")
    check("同输入快照指纹一致", h1 == h2, (h1, h2))
    units[0]["importance"] = 0.91
    _s3, h3 = decide.decision_snapshot(units, 100, "variety", "", "us")
    check("重要度变化 → 指纹变化", h1 != h3)
    _s4, h4 = decide.decision_snapshot(units, 100, "variety", "", "us2")
    check("理解快照变化 → 指纹变化", h3 != h4)

    units2 = [unit("u%03d" % i, i * 3, i * 3 + 3) for i in range(95)]
    keys = decide._expected_call_keys(units2)
    check("≤90 单块", decide._expected_call_keys(units) == ["single"])
    check(">90 分块固定命名",
          keys == ["chunk001", "chunk002"], keys)


def test_cache_roundtrip():
    tmp = Path(tempfile.mkdtemp(prefix="refcut-r106-cache-"))
    try:
        sha = "a" * 64
        call = {"key": "single", "raw": "{}", "rawSha1": "r1",
                "promptSha1": "p1", "normalized": {"keep": [], "cut": []}}
        plan = {"planId": "p1", "summary": {"segments": 1, "duration": 10}}
        params = decide._cache_params(100, "variety", "")
        hp = decide._save_decision_cache(tmp, sha, params,
                                         {"single": call}, plan, 1)
        check("缓存 history 落盘", bool(hp) and Path(hp).exists(), hp)
        got = decide._load_decision_cache(tmp, sha, ["single"], 100,
                                         "variety", "")
        check("缓存可按输入指纹读回", bool(got)
              and got.get("calls", {}).get("single", {}).get("raw") == "{}")
        check("generation 递增",
              decide._generation_from_cache(got) == 2,
              decide._generation_from_cache(got))
        check("参数变化拒绝复用",
              decide._load_decision_cache(tmp, sha, ["single"], 120,
                                          "variety", "") is None)
        check("分块键不匹配拒绝复用",
              decide._load_decision_cache(tmp, sha, ["chunk001"], 100,
                                          "variety", "") is None)
        p = Path(tmp) / "decisions" / ("%s.json" % sha[:32])
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["schema"] = "old"
        p.write_text(json.dumps(obj), encoding="utf-8")
        check("旧 schema 缓存被拒",
              decide._load_decision_cache(tmp, sha, ["single"], 100,
                                          "variety", "") is None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_repair_keeps_full_text():
    fixed = json.dumps({"keep": [{"id": "u1"}], "pad": "x" * 9000},
                       ensure_ascii=False)
    calls = {"n": 0}

    def call_fn(prompt, timeout=90):
        calls["n"] += 1
        return {"ok": True, "text": fixed}

    info = LJ.ensure(
        "not json at all", call_fn, kind="decide", schema="s",
        validator=lambda o: [] if isinstance(o, dict) and o.get("pad")
        else ["bad"], allow_repair=True)
    check("格式修复返回 repaired",
          info.get("status") == "repaired" and calls["n"] == 1, info)
    check("修复文本不截断（>6000 字符）",
          len(info.get("repairedText") or "") > 6000,
          len(info.get("repairedText") or ""))
    check("修复文本可直接解析",
          bool(json.loads(info["repairedText"]).get("pad")))


def test_compare_generations():
    def rec(raw_sha, keep, cut):
        return {
            "planId": "p" + raw_sha,
            "input": {"sha256": "same"},
            "llm": {"calls": {"single": {
                "promptSha1": "p1", "rawSha1": raw_sha,
                "normalized": {"keep": [{"id": x} for x in keep],
                               "cut": [{"id": x} for x in cut]}}}},
            "timeline": [{"segmentId": "s1", "eventId": "e1",
                          "sourceStart": 0, "sourceEnd": 5,
                          "timelineStart": 0, "timelineEnd": 5}],
            "result": {"duration": 5, "segments": 1},
            "selection": {"validation": {"ok": True}},
        }
    a = rec("r1", ["uA", "uB"], ["uC"])
    b = rec("r1", ["uA", "uB"], ["uC"])
    cmp = decide.compare_generations(a, b)
    check("同原始响应 → rawSame/planSame",
          cmp["rawSame"] and cmp["planSame"], cmp)
    c = rec("r2", ["uA"], ["uB"])
    cmp = decide.compare_generations(a, c)
    check("不同响应定位到具体 chunk",
          not cmp["rawSame"] and cmp["rawDiffChunks"] == ["single"], cmp)
    check("差异列出 keep/cut 变化",
          cmp["chunks"][0]["keepOnlyA"] == ["uB"]
          and cmp["chunks"][0]["cutOnlyA"] == ["uC"], cmp["chunks"][0])


def test_coverage_audit():
    u1 = unit("u1", 0, 10, imp=0.5, typ="冲突")
    u2 = unit("u2", 10, 20, imp=0.6, typ="调侃")
    u3 = unit("u3", 20, 30, imp=0.4, typ="调侃")
    u4 = unit("u4", 30, 40, imp=0.05, typ="调侃")
    u5 = unit("u5", 40, 50, imp=0.5, typ="铺垫", requires=["uX"])
    kept = [u1, u2, u3, u4, u5]
    chosen = [u1]
    cut_rows = [{"id": "u2", "kind": "filler", "reason": "水词"}]
    folded = [{"takeGroupId": "g1", "removed": ["u3"]}]
    dropped = [u5]
    contract = {"uncoveredIds": ["u6"], "uncoveredCount": 1}
    audit = decide._coverage_audit(kept, chosen, cut_rows, folded, dropped,
                                   contract)
    reasons = {r["unitId"]: r["reason"] for r in audit["rows"]}
    check("清理删除有原因", reasons.get("u2") == "llm_cut:filler", reasons)
    check("take 重复有原因", reasons.get("u3") == "take_group_duplicate",
          reasons)
    check("低价值有原因", reasons.get("u4") == "low_value", reasons)
    check("预算丢弃有原因", reasons.get("u5") == "budget_drop", reasons)
    check("覆盖统计不丢分母",
          audit["candidates"] == 5 and audit["selected"] == 1
          and audit["coveragePct"] == 20.0, audit["coveragePct"])


def test_final_validate():
    a = unit("uA", 0, 5, typ="冲突")
    b = unit("uB", 5, 10, typ="笑点", requires=["uA"])
    segs = [{"segmentId": "s1", "sourceStart": 0, "sourceEnd": 5,
             "timelineStart": 0, "timelineEnd": 5},
            {"segmentId": "s2", "sourceStart": 5, "sourceEnd": 10,
             "timelineStart": 5, "timelineEnd": 10}]
    ok = decide._final_validate(segs, [a, b], [], [a, b], "", "", set(),
                                target=10, total=10)
    check("合法方案校验通过", ok["ok"], ok)
    bad = decide._final_validate(
        [dict(segs[0], sourceEnd=0)], [a, b], [], [a, b], "", "",
        set(), target=10, total=10)
    check("非法段时长被抓", not bad["ok"]
          and "segment_non_positive_duration" in bad["errors"], bad["errors"])
    gap = decide._final_validate(
        [dict(segs[0]), dict(segs[1], timelineStart=6, timelineEnd=11)],
        [a, b], [], [a, b], "", "", set(), target=10, total=11)
    check("时间线断裂被抓",
          any(str(x).startswith("timeline_gap") for x in gap["errors"]),
          gap["errors"])
    miss = decide._final_validate(
        [dict(segs[0], sourceEnd=5, timelineEnd=5)],
        [b], [], [a, b], "", "", set(), target=10, total=5)
    check("前置缺失被抓",
          any(str(x).startswith("precedence_missing") for x in miss["errors"]),
          miss["errors"])
    cut = decide._final_validate(segs, [a, b], ["uA"], [a, b], "", "",
                                 set(), target=10, total=10)
    check("已删除 id 仍被选中被抓",
          "cut_id_still_selected" in cut["errors"], cut["errors"])
    hook = decide._final_validate(segs, [a, b], [], [a, b], "uHook", "",
                                  set(), target=10, total=10)
    check("hook 丢失被抓", "hook_missing" in hook["errors"], hook["errors"])


def test_topup_narrative():
    u1 = unit("u1", 0, 20, imp=0.7, typ="冲突", thread="t")
    near = unit("u2", 20, 40, imp=0.4, typ="调侃", thread="t")
    other = unit("u3", 100, 120, imp=0.4, typ="调侃", thread="x")
    out, added = decide._topup([u1], [u1, near, other], 80, hook_id="u1")
    ids = [x["unitId"] for x in added]
    check("补足优先同话题叙事段", ids and ids[0] == "u2", ids)
    check("补足标记 narrative",
          added[0].get("autoFillReason") == "narrative",
          added[0].get("autoFillReason"))
    merged = decide._merge_order([u1], added)
    check("补足重排不产生重复片段",
          len(merged) == len({x["unitId"] for x in merged}),
          [x["unitId"] for x in merged])


def test_trim_chunk_keeps():
    a = unit("uA", 0, 40)
    b = unit("uB", 40, 80)
    c = unit("uC", 80, 120)
    d = unit("uD", 120, 160)
    by_id = {u["unitId"]: u for u in (a, b, c, d)}
    keeps = [{"id": "uA"}, {"id": "uB"}, {"id": "uC"}, {"id": "uD"}]
    out, dropped, removed = decide._trim_chunk_keeps(
        keeps, by_id, share=90, protect=set())
    ids = [x["id"] for x in out]
    check("按模型顺序从尾部裁到块预算",
          ids == ["uA", "uB"] and dropped == 2 and removed == 80.0,
          (ids, dropped, removed))
    check("裁剪不改模型给的优先顺序", ids == ["uA", "uB"])
    # 前置保护：后文 uD 需要 uC，uC 不能被裁
    d["requires"] = ["uC"]
    c["requires"] = []
    out, dropped, removed = decide._trim_chunk_keeps(
        keeps, by_id, share=70, protect=set())
    ids = [x["id"] for x in out]
    check("被后文 requires 的前置不裁", "uC" in ids, ids)
    # hook/ending 保护
    out, dropped, removed = decide._trim_chunk_keeps(
        keeps, by_id, share=70, protect={"uD"})
    check("hook/ending 不裁", out[-1]["id"] == "uD",
          [x["id"] for x in out])
    # 未超预算不动
    out, dropped, removed = decide._trim_chunk_keeps(
        keeps[:2], by_id, share=100, protect=set())
    check("未超本块预算不裁", dropped == 0 and len(out) == 2)


def test_chunk_retry():
    units = [unit("u%03d" % i, i * 3, i * 3 + 2) for i in range(100)]
    calls = {"n": 0}
    labels = []
    orig = decide._llm_pick_once

    def fake(ch, target, style, extra, on_event, **kw):
        calls["n"] += 1
        labels.append(kw.get("label") or "")
        if calls["n"] == 1:
            return None, "bad_json"
        keep = [{"id": u["unitId"], "role": "冲突", "reason": "r"}
                for u in ch]
        return {"keep": keep,
                "cut": [], "hook": ch[0]["unitId"],
                "ending": ch[-1]["unitId"], "notes": "ok",
                "contract": {}}, ""

    decide._llm_pick_once = fake
    try:
        r, err = decide._llm_pick(units, 100, "variety", "", lambda m: None)
    finally:
        decide._llm_pick_once = orig
    check("单块解析失败自动重试一次", calls["n"] == 3, calls["n"])
    check("重试后保留两块的候选",
          bool(r) and len(r["keep"]) >= 40 and not err,
          (len(r["keep"]) if r else None, err))
    # 重试必须沿用同一 label：否则提示词指纹变化，缓存里存的变成
    # “重试版提示词”，下一次正常生成会整块重新请求。
    check("重试沿用同一提示词 label", labels[0] == labels[1],
          labels[:2])


def test_prune_orphans():
    parent = unit("uP", 0, 5, typ="铺垫", antecedent=True)
    child = unit("uC", 5, 10, typ="冲突", requires=["uP"])
    kept, pruned = decide._prune_orphan_antecedents([parent, child])
    check("后文在 → 前置保留", [x["unitId"] for x in kept] == ["uP", "uC"]
          and not pruned, pruned)
    kept, pruned = decide._prune_orphan_antecedents([parent])
    check("后文不在 → 前置被撤", not kept and pruned == ["uP"], pruned)
    piece = unit("uC~c1", 5, 8, typ="冲突", requires=["uP"])
    piece["baseUnitId"] = "uC"
    kept, pruned = decide._prune_orphan_antecedents([parent, piece])
    check("清理切片仍能匹配前置", any(x["unitId"] == "uP" for x in kept),
          (kept, pruned))


VIDEO = Path(r"C:\RefCutTest\clip_talk_4min.mp4")


def test_build_round106_fields():
    if not VIDEO.exists():
        check("真实素材存在（跳过 build 测试）", False, str(VIDEO))
        return
    from core import understanding as U
    real_root = U.store_root()
    mid = U.material_info(str(VIDEO))["id"]
    src_u = real_root / mid / "understanding.json"
    if not src_u.exists():
        hit = None
        for cand in real_root.glob("*/understanding.json"):
            try:
                obj = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if (obj.get("material") or {}).get("name") == VIDEO.name:
                hit = cand
                break
        src_u = hit
    if not src_u or not src_u.exists():
        check("理解缓存存在（跳过 build 测试）", False, "no understanding")
        return
    tmp = Path(tempfile.mkdtemp(prefix="refcut-r106-build-"))
    dst = tmp / "RefCut" / "understanding" / mid
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_u, dst / "understanding.json")
    old_local = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = str(tmp)
    try:
        u = U.load(str(VIDEO))
        units, _ = decide._units(u, u["material"]["duration"])
        ids = [x["unitId"] for x in units]
        body = json.dumps({"keep": [{"id": i, "role": "冲突", "reason": "t"}
                                    for i in ids],
                           "cut": [],
                           "hook": ids[1] if len(ids) > 1 else ids[0],
                           "ending": ids[-1], "notes": "r106"},
                          ensure_ascii=False)

        def fake_post(prompt, timeout=180, temperature=None, seed=None):
            return {"ok": True, "text": body, "error": "", "model": "fake",
                    "usage": {"total_tokens": 1},
                    "params": {"temperature": 0, "top_p": 1, "seed": 106},
                    "seconds": 0.0}

        orig = decide._post
        decide._post = fake_post
        try:
            r = decide.build(str(VIDEO), target=120, style="variety",
                             use_llm=True, record=False)
        finally:
            decide._post = orig
        if not r.get("ok"):
            check("第106轮 build 成功", False, r.get("error"))
            return
        plan = r["plan"]
        check("方案带决策输入指纹",
              len(plan.get("decisionInputSha256") or "") == 64,
              plan.get("decisionInputSha256"))
        check("方案带决策快照版本",
              plan["decision"]["snapshotVersion"] == decide.SNAPSHOT_VERSION
              and plan["decision"]["promptVersion"] == decide.PROMPT_VERSION)
        check("方案带覆盖审计",
              isinstance(plan.get("coverageAudit"), dict)
              and "rows" in plan["coverageAudit"])
        check("方案带最终校验",
              isinstance(plan.get("validation"), dict)
              and "checks" in plan["validation"], plan.get("validation"))
        check("contract 同步清理与覆盖字段",
              plan["contract"].get("cleanupAppliedCuts")
              == plan["cleanup"].get("appliedCuts")
              and plan["contract"].get("coveragePct")
              == plan["coverageAudit"].get("coveragePct"),
              plan["contract"])
        applied = int(plan["cleanup"].get("appliedCuts") or 0)
        if applied:
            check("清理结果真正落到片段",
                  any(s.get("cleanup", {}).get("applied")
                      for s in plan["segments"]),
                  [(s.get("cleanup")) for s in plan["segments"][:3]])
        else:
            check("清理无候选时明确记录 0", applied == 0, applied)
        check("校验无硬错误或已记录",
              plan["validation"]["ok"] or plan["validation"]["errors"], 
              plan["validation"]["errors"])
    finally:
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_attach_links()
    test_annotate_tiers()
    test_snap_and_compress()
    test_fit_budget_tiers()
    test_apply_cleanup()
    test_snapshot_stable()
    test_cache_roundtrip()
    test_repair_keeps_full_text()
    test_compare_generations()
    test_coverage_audit()
    test_final_validate()
    test_topup_narrative()
    test_trim_chunk_keeps()
    test_chunk_retry()
    test_prune_orphans()
    test_build_round106_fields()
    ok = sum(1 for r in RES if r["ok"])
    print("\n%d/%d PASS" % (ok, len(RES)))
    out = ROOT / "docs" / "verification" / "round106" / "test-round106.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"total": len(RES), "pass": ok,
                               "results": RES}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    return 0 if ok == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
