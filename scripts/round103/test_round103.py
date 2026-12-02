# -*- coding: utf-8 -*-
"""第103轮单元测试：坏 JSON 分级恢复 + 预算 1.08 + 单飞去重。

不联网。真实模型相关的部分（并发压测、真实素材）在 bench_60min.py /
quality_samples.py 里单独跑，本文件只保证协议层。

跑法：python -X utf8 scripts/round103/test_round103.py
"""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import llmjson as LJ       # noqa: E402
from core import decide              # noqa: E402
from core import understanding as U  # noqa: E402

RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:160] if detail else ""), flush=True)


# ---------------------------------------------------------------- parse

def test_parse():
    check("parse 空回复 → empty", LJ.parse("") == (None, "empty"))
    check("parse 纯文本 → not_json", LJ.parse("我不知道") == (None, "not_json"))
    obj, err = LJ.parse('{"a":1}')
    check("parse 正常对象", obj == {"a": 1} and err == "", (obj, err))
    obj, err = LJ.parse('好的：\n```json\n{"a": 2}\n```\n以上')
    check("parse 剥 markdown 围栏", obj == {"a": 2}, obj)
    obj, err = LJ.parse('{"a":[1,2,],"b":3,}')
    check("parse 容忍尾逗号", obj == {"a": [1, 2], "b": 3}, obj)
    obj, err = LJ.parse('{"a": 1')
    check("parse 缺右括号 → bad_json", obj is None and err == "bad_json", err)


# ---------------------------------------------------------------- validate_pick

def test_validate_pick():
    ids = ["u1", "u2", "u3"]
    roles = decide.ROLE_SET
    ok = {"keep": [{"id": "u1", "role": "笑点"}, {"id": "u2"}],
          "hook": "u1", "ending": "u2"}
    check("pick 合法 → 无错", LJ.validate_pick(ok, ids, roles) == [],
          LJ.validate_pick(ok, ids, roles))
    check("pick 非对象", LJ.validate_pick([], ids, roles) == ["not_object"])
    check("pick keep 非列表",
          LJ.validate_pick({"keep": "u1"}, ids, roles) == ["keep_not_list"])
    check("pick keep 为空", LJ.validate_pick({"keep": []}, ids, roles) == ["keep_empty"])
    e = LJ.validate_pick({"keep": [{"id": "u1"}] * 5}, ids, roles)
    check("pick 数量超候选", "keep_too_many" in e, e)
    e = LJ.validate_pick({"keep": [{"id": "u9"}]}, ids, roles)
    check("pick 非法 id 只报错不替换", e == ["invalid_id:u9"], e)
    e = LJ.validate_pick({"keep": [{"id": "u1"}, {"id": "u1"}]}, ids, roles)
    check("pick 重复 id 报错", any(x.startswith("dup_id") for x in e), e)
    e = LJ.validate_pick({"keep": [{"id": "u1", "role": "主角"}]}, ids, roles)
    check("pick 角色白名单", any(x.startswith("bad_role") for x in e), e)
    e = LJ.validate_pick({"keep": [{"id": "u1"}], "hook": "u9"}, ids, roles)
    check("pick hook 越界", "hook_invalid" in e, e)
    e = LJ.validate_pick({"keep": [{"id": "u1"}], "ending": "zzz"}, ids, roles)
    check("pick ending 越界", "ending_invalid" in e, e)


# ---------------------------------------------------------------- validate_window

def test_validate_window():
    ok = {"events": [{"type": "笑点", "t": ["00:05", "00:20"],
                      "summary": "两人互相拆台", "confidence": 0.8}]}
    check("window 合法", LJ.validate_window(ok, 0, 30) == [],
          LJ.validate_window(ok, 0, 30))
    check("window 缺 events", LJ.validate_window({}, 0, 30) == ["events_missing"])
    check("window events 非列表",
          LJ.validate_window({"events": {}}, 0, 30) == ["events_not_list"])
    e = LJ.validate_window({"events": [{"summary": "x"}] * 41}, 0, 30)
    check("window 事件数上限", "events_too_many" in e, e[:3])
    e = LJ.validate_window({"events": [{"summary": "x"}, "垃圾"]}, 0, 30)
    check("window 事件不是对象", any(x.startswith("event_not_object") for x in e), e)
    e = LJ.validate_window({"events": [{"summary": ""}, {"summary": ""},
                                       {"summary": "有"}]}, 0, 30)
    check("window 摘要大面积为空", "summary_empty_ratio" in e, e)

    # 时间 / 类型 / 置信度问题只算 warning：整窗不能因此作废（下游会夹回窗口）
    w = LJ.window_warnings({"events": [{"t": ["a", "b"], "summary": "x"}]}, 0, 30)
    check("warning 时间不可解析", "bad_t#0" in w, w)
    w = LJ.window_warnings({"events": [{"t": ["00:20", "00:10"], "summary": "x"}]}, 0, 30)
    check("warning 时间倒序", "t_order#0" in w, w)
    w = LJ.window_warnings({"events": [{"t": ["00:01", "00:99"], "summary": "x"}]}, 0, 30)
    check("warning 时间越界", "t_out#0" in w, w)
    w = LJ.window_warnings({"events": [{"summary": "x", "confidence": 1.7}]}, 0, 30)
    check("warning 置信度越界", "conf_out#0" in w, w)
    w = LJ.window_warnings({"events": [{"summary": "x", "confidence": "高"}]}, 0, 30)
    check("warning 置信度非数值", "conf_bad#0" in w, w)
    w = LJ.window_warnings({"events": [{"summary": "x", "type": "打架"}]}, 0, 30)
    check("warning 事件类型不在白名单", "type_unknown#0" in w, w)
    check("warning 不影响结构校验",
          LJ.validate_window({"events": [{"t": ["a", "b"], "summary": "x",
                                          "type": "打架"}]}, 0, 30) == [])

    # 高召回结果
    check("recall 合法", LJ.validate_recall(
        {"moments": [{"u": [1, 2], "type": "笑点"}]}, [1, 2]) == [])
    check("recall 缺 moments",
          LJ.validate_recall({}, [1]) == ["moments_missing"])
    check("recall moments 非列表",
          LJ.validate_recall({"moments": "x"}, [1]) == ["moments_not_list"])
    check("recall 块外引用不判错（由调用方过滤）",
          LJ.validate_recall({"moments": [{"u": [999]}]}, [1, 2]) == [])
    check("recall 数量上限",
          LJ.validate_recall({"moments": [{"u": [1]}] * 26}, [1]) == ["moments_too_many"])


# ---------------------------------------------------------------- ensure

def _caller(text):
    return lambda prompt, timeout=90: {"ok": True, "text": text}


def test_ensure(tmp):
    good = '{"keep":[{"id":"u1"}],"hook":"u1"}'
    r = LJ.ensure(good, _caller(""), "unit", "", lambda o: LJ.validate_pick(o, ["u1"], decide.ROLE_SET))
    check("ensure 一次成功 → ok", r["status"] == "ok" and r["repairAttempts"] == 0, r["status"])

    calls = {"n": 0}

    def one_repair(prompt, timeout=90):
        calls["n"] += 1
        return {"ok": True, "text": good}

    r = LJ.ensure('{"keep":[{"id":"u1"}],"hook":', one_repair, "unit", "",
                  lambda o: LJ.validate_pick(o, ["u1"], decide.ROLE_SET))
    check("ensure 坏 JSON → 修复成功", r["status"] == "repaired" and r["obj"], r)
    check("ensure 修复只请求一次", calls["n"] == 1, calls)

    calls["n"] = 0

    def never_ok(prompt, timeout=90):
        calls["n"] += 1
        return {"ok": True, "text": "还是不是 JSON"}

    log = Path(tmp) / "inc.jsonl"
    r = LJ.ensure('{"keep":', never_ok, "unit", "", lambda o: [], log_path=str(log), label="t1")
    check("ensure 修复仍失败 → failed", r["status"] == "failed" and r["obj"] is None, r["status"])
    check("ensure 不无限重试", calls["n"] == 1, calls)
    line = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    check("ensure 异常留档含 sha256", len(line["rawSha256"]) == 64, line["rawSha256"])
    check("ensure 异常留档含 raw/status/finalUsed",
          line["status"] == "failed" and line["finalUsed"] == "none"
          and line["rawChars"] > 0, line["rawChars"])

    r = LJ.ensure("", _caller(good), "unit", "", lambda o: [])
    check("ensure 空回复 → empty 且不修复", r["status"] == "empty", r["status"])

    n = {"n": 0}

    def must_not_call(prompt, timeout=90):
        n["n"] += 1
        return {"ok": True, "text": good}

    r = LJ.ensure('{"keep":', must_not_call, "unit", "",
                  lambda o: [], allow_repair=False)
    check("ensure allow_repair=False 不调模型", n["n"] == 0 and r["status"] == "failed", n)

    def boom(prompt, timeout=90):
        raise RuntimeError("network down")

    r = LJ.ensure('{"keep":', boom, "unit", "", lambda o: [])
    check("ensure 修复请求异常被吞", r["status"] == "failed"
          and "repair_call_failed" in r["errors"], r["errors"])

    # 结构合法但校验不过（缺字段）也要走修复，而不是当成 ok
    r = LJ.ensure('{"keep":[]}', _caller('{"keep":[{"id":"u1"}]}'), "unit", "",
                  lambda o: LJ.validate_pick(o, ["u1"], decide.ROLE_SET))
    check("ensure 结构非法触发修复", r["status"] == "repaired", r["status"])


# ---------------------------------------------------------------- budget

def unit(uid, s, e, imp=0.6):
    return {"unitId": uid, "eventId": "e-" + uid, "eventIds": ["e-" + uid],
            "groupId": "g-" + uid, "types": ["调侃"], "type": "调侃",
            "start": s, "end": e, "summary": "s" + uid, "quotes": ["q"],
            "importance": imp, "value": {}}


def test_budget():
    ch = [unit("uA", 0, 500), unit("uB", 500, 900), unit("uC", 900, 970, 0.1)]
    kept, dropped = decide._fit_budget(ch, 900)
    check("fit_budget 1.08 边界内不动", sum(x["end"] - x["start"] for x in kept) == 970
          and not dropped, (len(kept), dropped))
    ch = [unit("uH", 0, 300), unit("uX", 300, 600), unit("uE", 600, 1000)]
    kept, dropped = decide._fit_budget(ch, 900, "uH", "uE")
    total = sum(x["end"] - x["start"] for x in kept)
    check("fit_budget 超 1.08 丢弃", total <= 972 and dropped, (total, dropped))
    check("fit_budget hook/ending 不动",
          any(x["unitId"] == "uH" for x in kept) and any(x["unitId"] == "uE" for x in kept),
          [x["unitId"] for x in kept])
    ch = [unit("uH", 0, 600), unit("uE", 600, 1200)]
    kept, dropped = decide._fit_budget(ch, 900, "uH", "uE")
    check("fit_budget 只剩受保护段时不硬删", len(kept) == 2 and not dropped,
          [x["unitId"] for x in kept])
    hard = max(900 * 1.08, 900 + 4)
    check("fit_budget 1.08 计算口径", abs(hard - 972.0) < 1e-6, hard)


def test_budget_report():
    video = Path(r"C:\RefCutTest\clip_talk_4min.mp4")
    if not video.exists():
        check("budget 报告字段（无缓存，跳过）", True, "cache missing")
        return
    plan = decide.build(str(video), target=120, use_llm=False, record=False)
    check("build 返回 ok", plan.get("ok"), plan.get("error"))
    doc = plan.get("plan") or {}
    b = doc.get("budget") or {}
    need = ("target", "hardLimit", "predicted", "final", "deviationPct",
            "mustKeepSeconds", "compressibleSeconds", "dropped", "overrunReason")
    check("budget 报告字段齐全", all(k in b for k in need), sorted(b))
    check("budget hardLimit 用 1.08", abs(b["hardLimit"] - max(120 * 1.08, 124)) < 0.01,
          b["hardLimit"])
    check("budget final = 片段总时长",
          abs(b["final"] - sum(s["sourceEnd"] - s["sourceStart"]
                               for s in doc["segments"])) < 0.01,
          (b["final"], len(doc["segments"])))


# ---------------------------------------------------------------- single flight

def test_bad_shapes():
    """模型把 people/shots 写成字符串列表时不能崩（第103轮 w115 实测）。"""
    mp = U._merge_people(["x", None, {"desc": "a"}])
    check("_merge_people 忽略字符串项", len(mp) == 1 and mp[0]["desc"] == "a", mp)

def test_single_flight():
    video = r"C:\RefCutTest\clip_talk_4min.mp4"
    if not Path(video).exists():
        check("单飞锁（素材缺失，跳过）", True, "video missing")
        return
    orig = U._analyze_impl
    span = {"n": 0, "events": []}

    def fake(*a, **kw):
        span["n"] += 1
        t_in = time.time()
        time.sleep(1.2)
        span["events"].append((t_in, time.time()))
        return {"performance": {}, "windows": []}

    U._analyze_impl = fake
    out = {}
    tmp = tempfile.mkdtemp(prefix="sf-")

    def run(tag):
        t0 = time.time()
        out[tag] = U.analyze(video, out_root=tmp, max_windows=1, deep=False,
                             link=False, recall=False, force=True)
        out[tag]["_wall"] = round(time.time() - t0, 2)

    try:
        ths = [threading.Thread(target=run, args=(i,)) for i in (0, 1)]
        for th in ths:
            th.start()
        for th in ths:
            th.join(timeout=20)
    finally:
        U._analyze_impl = orig
    order = sorted(span["events"])
    serialized = (len(order) == 2 and order[1][0] >= order[0][1] - 0.05)
    check("单飞锁：同素材两次提交被串行化（不并发重复跑）", serialized, span["events"])
    vals = [out[i] for i in (0, 1)]
    check("单飞锁：第二条标记 deduped",
          sum(1 for v in vals if v["performance"].get("deduped")) == 1,
          [v["performance"].get("deduped") for v in vals])
    check("单飞锁：第二条等了第一条一整轮", max(v["_wall"] for v in vals) > 2.0,
          [v["_wall"] for v in vals])
    check("单飞锁：排队时长写进 performance",
          any((v["performance"].get("queueWaitSeconds") or 0) > 1.0 for v in vals),
          [v["performance"].get("queueWaitSeconds") for v in vals])


def test_recall_wire(tmp):
    """高召回块也要走「解析 → 修复 → 失败留档」，坏 JSON 不能让整块消失。"""
    segs = [{"start": 0, "end": 3, "text": "你什么意思"},
            {"start": 3, "end": 6, "text": "我没那个意思"}]
    fake = json.dumps({"moments": [{"u": [0, 1], "type": "冲突",
                                    "why": "互怼", "confidence": 0.7}],
                       "uncertain": []}, ensure_ascii=False)
    orig = U._post_with_fallback
    orig_text = U._text_post
    try:
        U._post_with_fallback = lambda p, i, **k: {
            "ok": True, "text": fake, "model": "fake", "usage": {}}
        ms, r = U.recall_moments({"id": "x"}, segs, Path(tmp) / "r-ok", force=True)
        check("recall 接入 llmjson（正常）", len(ms) == 1, r.get("errors"))

        U._post_with_fallback = lambda p, i, **k: {
            "ok": True, "text": "这不是 JSON", "model": "fake", "usage": {}}
        U._text_post = lambda p, timeout=90: {"ok": True, "text": "还是不是 JSON"}
        d = Path(tmp) / "r-bad"
        ms, r = U.recall_moments({"id": "x"}, segs, d, force=True)
        check("recall 坏 JSON 不崩、记错误",
              not ms and r.get("errors"), r.get("errors"))
        log = d / "llm_incidents.jsonl"
        check("recall 坏 JSON 落 llm_incidents.jsonl", log.exists(),
              str(log))
        if log.exists():
            row = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
            check("recall 留档含 kind=understand.recall",
                  row["kind"] == "understand.recall" and row["status"] == "failed",
                  row["status"])
    finally:
        U._post_with_fallback = orig
        U._text_post = orig_text


def main():
    tmp = tempfile.mkdtemp(prefix="r103-")
    test_parse()
    test_validate_pick()
    test_validate_window()
    test_ensure(tmp)
    test_budget()
    test_budget_report()
    test_single_flight()
    test_bad_shapes()
    test_recall_wire(tmp)
    ok = sum(1 for r in RES if r["ok"])
    out = ROOT / "docs" / "verification" / "round103"
    out.mkdir(parents=True, exist_ok=True)
    (out / "test-round103.json").write_text(json.dumps(
        {"total": len(RES), "pass": ok, "fail": len(RES) - ok,
         "stats": LJ.stats(), "cases": RES}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print("\n%d/%d PASS" % (ok, len(RES)))
    return 0 if ok == len(RES) else 1


if __name__ == "__main__":
    sys.exit(main())
