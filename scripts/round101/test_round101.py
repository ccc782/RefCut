# -*- coding: utf-8 -*-
"""第101轮回归：覆盖完整性、跨窗口合并、高召回保留、价值维度、决策消费。

只用真实理解结果和纯函数；不调用模型，不伪造媒体。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402
from core import understanding as U  # noqa: E402

EVD = ROOT / "docs" / "verification" / "round101"
VIDEO = r"C:\RefCutTest\clip_talk_4min.mp4"
RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:180] if detail else ""))


def load(name):
    p = EVD / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def windows(n=3, dur=30.0):
    out = []
    for i in range(n):
        out.append({"index": i, "start": i * dur, "end": (i + 1) * dur,
                    "utterances": 3, "speechSeconds": 20.0, "priority": 2})
    return out


def main():
    # 1. 覆盖率：部分分析必须显式标出未处理区间
    cov = U.coverage_report(windows(3), [0], [], budget=1)
    check("部分分析 coverage.partial", cov["partial"] is True, cov["reason"])
    check("部分分析未处理区间=后两窗",
          [(r["start"], r["end"]) for r in cov["unprocessedRanges"]]
          == [(30.0, 90.0)], cov["unprocessedRanges"])
    check("部分分析覆盖率=1/3",
          abs(cov["coverageRatio"] - 1 / 3) < 1e-3, cov["coverageRatio"])
    check("部分分析 budgetLimited", cov["budgetLimited"] is True)
    cov2 = U.coverage_report(windows(3), [0, 1, 2], [])
    check("完整分析 complete 且无缺口",
          cov2["complete"] and cov2["coverageRatio"] == 1.0
          and cov2["unprocessedRanges"] == [])
    silent = [{"index": 3, "start": 90, "end": 120, "utterances": 0,
               "speechSeconds": 0.0, "priority": 0}]
    cov3 = U.coverage_report(windows(3) + silent, [0, 1, 2], [])
    check("纯静音窗口不拉低覆盖率",
          cov3["complete"] and cov3["skippedSilentWindows"] == [3], cov3)

    # 2. 跨窗口合并：只接相邻且台词相邻的同族事件
    a = {"type": "争论", "start": 28.0, "end": 31.0, "u": [4, 5],
         "window": 0, "quotes": ["A"], "confidence": 0.7}
    b = {"type": "争论", "start": 31.5, "end": 36.0, "u": [6],
         "window": 1, "quotes": ["B"], "confidence": 0.8}
    c = {"type": "调侃", "start": 36.5, "end": 39.0, "u": [7],
         "window": 1, "quotes": ["C"], "confidence": 0.8}
    d = {"type": "争论", "start": 60.0, "end": 65.0, "u": [20],
         "window": 2, "quotes": ["D"], "confidence": 0.8}
    merged = U.merge_cross_window([a, b, c, d])
    check("相邻窗口同族事件合并", len(merged) == 3 and merged[0]["end"] == 36.0,
          [(x["type"], x["start"], x["end"]) for x in merged])
    check("跨窗口合并保留来源",
          merged[0].get("crossWindowMerged") and merged[0].get("mergedFrom"))
    check("不同族不合并", all(x["type"] != "调侃" or x["start"] == 36.5
                          for x in merged))
    check("远距离同族不合并", any(x["start"] == 60.0 for x in merged))

    # 3. 高召回：重叠只补证据，不重复计数；不重叠的候选必须保留
    evs = [{"id": "e1", "type": "调侃", "start": 10.0, "end": 14.0,
            "quotes": ["原话"], "confidence": 0.6}]
    recalls = [{"type": "调侃", "start": 10.5, "end": 13.5, "u": [2],
                "quotes": ["补一句"], "confidence": 0.5,
                "recallWhy": "笑点", "stage": "recall"},
               {"type": "质疑", "start": 40.0, "end": 43.0, "u": [9],
                "quotes": ["你确定"], "confidence": 0.3,
                "recallWhy": "追问", "stage": "recall", "candidate": True}]
    out, info = U.merge_recall_events([dict(evs[0])], recalls)
    check("重叠召回不新增事件", info["confirmed"] == 1 and info["added"] == 1, info)
    check("重叠召回补证据",
          out[0].get("recallConfirmed") and "补一句" in out[0]["quotes"])
    low = [e for e in out if e.get("stage") == "recall"]
    check("低置信候选被保留", len(low) == 1 and low[0]["confidence"] == 0.3, low)

    # 4. 价值维度
    e = {"id": "e9", "type": "现场冲突", "start": 10, "end": 20,
         "quotes": ["你到底想说什么"], "summary": "两人现场争执起来",
         "context": "前面在问售后", "u": [1, 2], "confidence": 0.9,
         "emotionIntensity": 0.8, "eventForm": "现场",
         "personIds": ["p1", "p2"], "arcRole": "冲突"}
    v = U.evaluate_event(e)
    check("价值维度齐全且在 0~1",
          all(0.0 <= float(v[k]) <= 1.0 for k in
              ("completeness", "conflict", "humor", "info",
               "narrative", "person", "contextDependency")))
    check("现场冲突分高", v["conflict"] >= 0.8, v["conflict"])
    check("无画面证据时不假装有视觉来源",
          "visual" not in v["evidenceSources"], v["evidenceSources"])

    # 5. deep 改时间后重新归组：重叠事件不能留在两个组
    evs = [
        {"id": "e1", "type": "争论", "start": 0, "end": 20, "groupId": "g1",
         "parentEventId": None, "confidence": 0.8},
        {"id": "e2", "type": "互怼", "start": 10, "end": 30, "groupId": "g2",
         "parentEventId": None, "confidence": 0.9},
        {"id": "e3", "type": "解释", "start": 80, "end": 90, "groupId": "g3",
         "parentEventId": None, "confidence": 0.7},
    ]
    reg, groups = U.regroup_events(evs)
    check("重叠旧组被合并", len(groups) == 2,
          [(g["groupId"], g["eventIds"]) for g in groups])
    check("归组不改事件 id", {x["id"] for x in reg} == {"e1", "e2", "e3"})
    check("同组只有一个主事件",
          sum(1 for x in reg if not x.get("parentEventId")) == len(groups))

    # 6. 决策层消费完整事件集合，且不把组内空档一起剪进去
    u = load("understanding-4min-after.json")
    check("4min 真实理解结果存在", bool(u))
    if u:
        check("4min 覆盖率 100%", u["coverage"]["complete"]
              and u["coverage"]["coverageRatio"] == 1.0, u["coverage"])
        check("4min 事件跨过 75 秒", max(x["end"] for x in u["events"]) > 200,
              round(max(x["end"] for x in u["events"]), 1))
        units, bad = decide._units(u, u["material"]["duration"])
        check("决策层拿到多个候选", len(units) >= 5, len(units))
        check("候选时间都合法", not bad, bad)
        by_id = {x["id"]: x for x in u["events"]}
        gap_ok = True
        for unit in units:
            spans = [(by_id[e]["start"], by_id[e]["end"])
                     for e in unit["eventIds"] if e in by_id]
            if not spans:
                continue
            union = sum(b - a for a, b in spans)
            if (unit["end"] - unit["start"]) - union > 3.0:
                gap_ok = False
        check("同一组内空档不被剪进单元", gap_ok)
        overlap = []
        for i, x in enumerate(units):
            for y in units[i + 1:]:
                inter = min(x["end"], y["end"]) - max(x["start"], y["start"])
                base = min(x["end"] - x["start"], y["end"] - y["start"])
                if base > 0 and inter / base > 0.6:
                    overlap.append((x["unitId"], y["unitId"],
                                    round(inter / base, 2)))
        check("候选之间不再大面积重复", not overlap, overlap)

        r = decide.build(VIDEO, target=100, style="variety", use_llm=False)
        check("规则模式能出方案", r.get("ok"), r.get("error"))
        if r.get("ok"):
            p = r["plan"]
            check("方案每段能指回真实事件",
                  all(s["eventId"] in by_id for s in p["segments"]),
                  [s["eventId"] for s in p["segments"]])
            check("完整理解时不报 coverageLimited",
                  p.get("coverageLimited") is False)
            check("候选池不截断",
                  p["candidatePool"]["truncated"] is False
                  and p["candidatePool"]["sentToLlm"] == len(units),
                  p["candidatePool"])
            check("风格会影响打分",
                  decide._score(dict(units[0], value=units[0]["value"]),
                                [], "variety")
                  != decide._score(dict(units[0], value=units[0]["value"]),
                                   [], "calm"))

    # 7. 部分理解时不能宣称“素材内容不足”（真实旧结果 + 隔离的存储根）
    before = load("understanding-4min-before.json")
    before_cov = (before or {}).get("coverage") or {}
    check("旧 4min 结果是部分理解",
          bool(before) and bool(before_cov.get("pendingWindows")),
          before_cov.get("pendingWindows"))
    if before:
        tmp = tempfile.mkdtemp(prefix="refcut-r101-")
        try:
            mid = before["material"]["id"]
            d = Path(tmp) / "RefCut" / "understanding" / mid
            d.mkdir(parents=True, exist_ok=True)
            (d / "understanding.json").write_text(
                json.dumps(before, ensure_ascii=False), encoding="utf-8")
            prev = os.environ.get("LOCALAPPDATA")
            os.environ["LOCALAPPDATA"] = tmp
            try:
                r = decide.build(VIDEO, target=100, style="variety",
                                 use_llm=False)
            finally:
                if prev is None:
                    os.environ.pop("LOCALAPPDATA", None)
                else:
                    os.environ["LOCALAPPDATA"] = prev
            plan = r.get("plan") or {}
            got = {"ok": r.get("ok"), "limited": plan.get("coverageLimited"),
                   "warnings": plan.get("warnings")}
            check("部分理解被标记 coverageLimited", got.get("limited") is True, got)
            check("部分理解时提示补覆盖",
                  any("未覆盖" in w or "未分析" in w
                      for w in (got.get("warnings") or [])), got.get("warnings"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # 8. 分块取舍：>90 个候选不能静默截断
    calls = []

    # 第102轮把 _llm_pick_once 的签名扩了 key/sink/replay（决策记录用），
    # 第103轮又加了 log_path（坏 JSON 留档），第107轮加了漏答补齐的
    # fill_note / allow_empty_keep；这里同步补上，断言本身不动。
    # fake 必须对本块全部候选给出 keep/cut，否则会被当成漏答而触发补齐，
    # 那时 calls 就不止 4 次——这与“分块不截断”的断言无关，属于测试夹具。
    def fake_once(units, target, style, extra, on_event, label="",
                  key="single", sink=None, replay=None, log_path="",
                  strict=False, ctx_before="", ctx_after="",
                  global_brief="", verify_prompt=False, fill_note="",
                  allow_empty_keep=False):
        calls.append((len(units), label))
        return {"keep": [{"id": u["unitId"], "role": "冲突",
                          "reason": "t"} for u in units], "cut": [], "hook": "",
                "ending": "", "notes": ""}, ""

    old = decide._llm_pick_once
    decide._llm_pick_once = fake_once
    try:
        many = [{"unitId": "u%d" % i, "type": "争论", "start": i * 3.0,
                 "end": i * 3.0 + 2.5, "importance": 0.5,
                 "summary": "", "quotes": [], "value": {}}
                for i in range(200)]
        got, err = decide._llm_pick(many, 300, "variety", "", lambda s: None)
        check("200 候选分块取舍", len(calls) == 4
              and sum(c[0] for c in calls) == 200 and not err, calls)
        check("分块结果非空", bool(got and got["keep"]))
    finally:
        decide._llm_pick_once = old

    # 9. brief 里能看到覆盖率
    if u:
        text = U.brief(u, "overview")
        check("brief 显示覆盖率", "覆盖 100.0%" in text, text[:80])

    ok = sum(1 for r in RES if r["ok"])
    summary = {"total": len(RES), "passed": ok, "failed": len(RES) - ok}
    (EVD / "test-round101.json").write_text(
        json.dumps({"summary": summary, "checks": RES},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if ok == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
