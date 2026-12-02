# -*- coding: utf-8 -*-
"""第105轮 · 九阶段清理、take 组、叙事前置与决策上下文。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import cleanup as C      # noqa: E402
from core import decide as D       # noqa: E402
from core import take_groups as T  # noqa: E402

rows = []


def check(name, cond, detail=""):
    rows.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:180] if detail else ""), flush=True)


def mk_seg(start, text, step=0.12):
    words = []
    t = start
    for ch in text:
        if ch.strip():
            words.append({"word": ch, "start": round(t, 3),
                          "end": round(t + step * 0.8, 3)})
        t += step
    return {"start": start, "end": round(t, 3), "text": text,
            "speaker": "S1", "words": words}


def main():
    segs = [
        mk_seg(0.0, "嗯我们准备在"),
        mk_seg(2.6, "我们准备下周上线"),
        mk_seg(5.0, "这个真的不行"),
        mk_seg(9.2, "这个真的不行"),
    ]
    asset = C.analysis_asset(segs, "a1")
    check("归一化：utterance / word 两层", asset["ok"]
          and asset["facts"]["utterances"] == 4
          and asset["facts"]["words"] >= 20, asset.get("facts"))
    check("归一化：word 用 wN 短 ID",
          all(w["unitId"].startswith("w") for w in asset["words"]),
          asset["words"][0])
    check("结构事实：>=300ms gap 可寻址", asset["facts"]["gaps"] >= 2,
          asset["gaps"][:3])
    check("结构事实：NFKC 整句重复 run", asset["facts"]["exactRepeatRuns"] >= 1,
          asset["exactRepeats"])
    check("结构事实：片尾 terminal", asset["terminal"]["utteranceOrdinal"] == 3,
          asset["terminal"])

    pages = C.split_pages(asset, max_units=2)
    check("分页：按单元数切开", len(pages) == 2, len(pages))
    check("分页：每页带前后只读上下文",
          "boundaryContext" in pages[0]
          and len(pages[0]["boundaryContext"]["next"]) <= 6,
          pages[0]["boundaryContext"])
    check("分页：上下文不含可执行 unit ID",
          all("unitId" not in x for x in pages[0]["boundaryContext"]["next"]),
          pages[0]["boundaryContext"]["next"])

    sem = C.semantic_units(asset)
    check("语义单元：只给末词 ID 且覆盖全量",
          sem["unitEnds"] and sem["unitEnds"][-1] == asset["words"][-1]["unitId"],
          sem["unitEnds"][:4])

    cands = C.candidates(asset, segs)
    check("候选：从 filler 召回并映射到 gap/wN",
          cands and all((c.get("gapUnitId") or c.get("startUnitId"))
                        for c in cands), cands[:2])
    rev = C.review(asset, cands)
    check("终审：300–2000ms 自然换气默认保留",
          any(r["rejectedReason"] == "natural_pause_kept"
              for r in rev["rejected"]), rev["stats"])
    check("终审：>2000ms 停顿可删",
          any(c["kind"] == "pause" and c["endMs"] - c["startMs"] >= 2000
              for c in rev["accepted"]), rev["accepted"])
    protected = C.review(asset, cands, protect_ranges=[(5.0, 11.0)])
    check("终审：表演/情绪区间受保护",
          any(r["rejectedReason"] == "protected_performance"
              for r in protected["rejected"]), protected["stats"])

    cuts = C.compile_cuts(rev["accepted"])
    check("产出：cuts 按时间排序且不重叠",
          all(cuts[i]["end"] <= cuts[i + 1]["start"] + 0.001
              for i in range(len(cuts) - 1)), cuts[:3])
    check("产出：每个 cut 带 reason",
          all(c["reasons"] for c in cuts), cuts[:2])

    plan = C.build(segs, asset_id="a1", compact=True)
    check("管线：九阶段一次跑通", plan["ok"]
          and plan["stats"]["pages"] >= 1
          and plan["stats"]["semanticUnits"] >= 1
          and plan["stats"]["cuts"] >= 1, plan["stats"])
    check("管线：compact 不丢统计", plan["candidateCount"] == len(plan["candidates"])
          or plan["candidateCount"] >= len(plan["candidates"]), plan["candidateCount"])

    units = [
        {"unitId": "u1", "start": 0.0, "end": 5.0, "importance": 0.6,
         "quotes": ["我觉得这个真的不行 我们准备下周上线"], "summary": "",
         "thread": "t", "type": "冲突"},
        {"unitId": "u2", "start": 20.0, "end": 25.0, "importance": 0.9,
         "quotes": ["我觉得这个真的不行 我们准备下周上线"], "summary": "",
         "thread": "t", "type": "冲突"},
        {"unitId": "u3", "start": 40.0, "end": 45.0, "importance": 0.5,
         "quotes": ["今天天气很好 我们去吃饭"], "summary": "",
         "thread": "t", "type": "解释"},
    ]
    groups = T.build(units)
    check("take 组：整句重复被归组", len(groups) == 1
          and groups[0]["unitIds"] == ["u1", "u2"], groups)
    check("take 组：代表段按价值选，不机械留第一遍",
          groups[0]["representativeId"] == "u2", groups[0])
    chosen, cut_rows, folded = T.collapse(units, groups, [])
    check("take 组：高置信只留代表段",
          [u["unitId"] for u in chosen] == ["u2", "u3"], chosen)
    check("take 组：替代关系写入 cut",
          cut_rows and cut_rows[0]["kind"] == "duplicate"
          and cut_rows[0]["replaceWith"] == "u2", cut_rows)
    chosen2, _, _ = T.collapse(units, groups, [], protect={"u1"})
    check("take 组：被前置保护的段不被折叠",
          {u["unitId"] for u in chosen2} == {"u1", "u2", "u3"}, chosen2)

    pool = [
        {"unitId": "a", "start": 0.0, "end": 10.0, "importance": 0.8,
         "requires": ["b"], "eventId": "e1"},
        {"unitId": "b", "start": 10.0, "end": 18.0, "importance": 0.5,
         "eventId": "e0"},
        {"unitId": "c", "start": 20.0, "end": 30.0, "importance": 0.7,
         "eventId": "e2"},
    ]
    cut_rows = [{"id": "b", "kind": "low_value", "reason": "model cut"}]
    chosen, added, overrode = D._ensure_antecedents([pool[0], pool[2]], pool, cut_rows)
    check("叙事前置：保留后文时补前置", [u["unitId"] for u in added] == ["b"],
          added)
    check("叙事前置：撤销模型对前置的误删", overrode == ["b"] and not cut_rows,
          overrode)
    check("叙事前置：不产生重复片段",
          len({u["unitId"] for u in chosen}) == len(chosen), chosen)
    orphan, pruned = D._prune_orphan_antecedents([
        {"unitId": "p", "antecedent": True},
        {"unitId": "c"},
    ])
    check("孤立前置：后文不在就撤掉",
          [u["unitId"] for u in orphan] == ["c"] and pruned == ["p"],
          (orphan, pruned))
    live, pruned2 = D._prune_orphan_antecedents([
        {"unitId": "p", "antecedent": True},
        {"unitId": "c", "requires": ["p"]},
    ])
    check("前置：后文还在就保留",
          {u["unitId"] for u in live} == {"p", "c"} and not pruned2,
          (live, pruned2))
    fit, dropped = D._fit_budget(
        [dict(pool[0]), dict(pool[1]), dict(pool[2])], 1.0, protect={"b"})
    check("预算：受保护的前置不被丢弃",
          "b" in {u["unitId"] for u in fit}, [u["unitId"] for u in fit])

    line = D._candidate_line({
        "unitId": "u9", "type": "冲突", "start": 1.0, "end": 2.0,
        "importance": 0.8, "value": {"conflict": 0.9},
        "who": ["左侧男子"], "personIds": ["P1"], "emotionType": "愤怒",
        "emotionIntensity": 0.7, "arcRole": "冲突", "thread": "剧本争议",
        "prevUnitId": "u8", "prevType": "铺垫", "nextUnitId": "u10",
        "nextType": "回应", "requires": ["u8"], "summary": "两人争执",
        "quotes": ["你到底是不是剧本"],
    })
    check("决策上下文：候选行带人物/情绪/叙事/前置",
          all(x in line for x in ("人物=", "情绪=愤怒", "叙事=冲突",
                                  "前=u8", "需前置=u8")), line)
    brief = D._thread_brief([
        {"unitId": "u1", "thread": "剧本争议", "arcRole": "铺垫", "type": "解释",
         "start": 0}, {"unitId": "u2", "thread": "剧本争议", "arcRole": "冲突",
                       "type": "互怼", "start": 10}])
    check("决策上下文：全片事件线进入提示词", "u1(铺垫/解释)" in brief
          and "u2(冲突/互怼)" in brief, brief)
    brief2 = D._thread_brief([
        {"unitId": "u1", "thread": "剧本争议", "arcRole": "铺垫", "type": "解释",
         "start": 0}, {"unitId": "u2", "thread": "剧本争议", "arcRole": "冲突",
                       "type": "互怼", "start": 10}], include_ids=False)
    check("分块事件线不带可误选的 id",
          "u1" not in brief2 and "u2" not in brief2 and "00:00" in brief2, brief2)

    units2 = [
        {"unitId": "u1", "type": "冲突", "start": 0.0, "end": 2.0,
         "importance": 0.8, "value": {}, "summary": "a", "quotes": []},
        {"unitId": "u2", "type": "解释", "start": 2.0, "end": 4.0,
         "importance": 0.4, "value": {}, "summary": "b", "quotes": []},
    ]
    raw = ('{"keep":[{"id":"u1"},{"id":"u999"}],"cut":[],'
           '"hook":"u999","ending":"u1","notes":"x"}')
    old_post = D._post
    D._post = lambda prompt, timeout=180: {
        "ok": True, "text": raw, "model": "test", "usage": {},
        "params": {}, "seconds": 0}
    try:
        picked, perr = D._llm_pick_once(
            units2, 10, "variety", "", lambda m: None, strict=True)
    finally:
        D._post = old_post
    check("分块越界 id：丢掉越界引用但不丢整块",
          picked and not perr and [x["id"] for x in picked["keep"]] == ["u1"],
          (picked and picked.get("keep"), perr))

    out = ROOT / "docs" / "verification" / "round105"
    out.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in rows if r["ok"])
    payload = {"schema": "refcut.round105.test/1", "total": len(rows),
               "passed": passed, "failed": len(rows) - passed, "rows": rows}
    (out / "test-round105.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n%d/%d PASS" % (passed, len(rows)))
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
