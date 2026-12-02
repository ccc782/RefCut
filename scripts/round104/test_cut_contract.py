# -*- coding: utf-8 -*-
"""第104轮 · 剪映 11.8 粗剪取舍契约的单元测试。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import cut_contract as CC  # noqa: E402
from core import decide as D         # noqa: E402

rows = []


def check(name, cond, detail=""):
    rows.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:160] if detail else ""), flush=True)


IDS = ["u1", "u2", "u3", "u4", "u5"]
UNITS = [{"unitId": u, "start": i * 10.0, "end": i * 10.0 + 8.0}
         for i, u in enumerate(IDS)]


def good():
    return {
        "keep": [{"id": "u1", "role": "开场", "reason": "hook"},
                 {"id": "u3", "role": "冲突", "reason": "main"},
                 {"id": "u5", "role": "收尾", "reason": "ending"}],
        "cut": [{"id": "u2", "kind": "low_value", "reason": "no value"},
                {"id": "u4", "kind": "repeat", "replaceWith": "u3",
                 "reason": "repeat of u3"}],
        "hook": "u1", "ending": "u5", "notes": "ok",
    }


def main():
    check("合法全量决定 → 0 错误", CC.validate(good(), IDS) == [],
          CC.validate(good(), IDS))

    bad = good()
    bad["cut"] = bad["cut"][:1]
    e = CC.validate(bad, IDS)
    check("漏一个候选 → uncovered", any(x.startswith("uncovered:1") for x in e), e)

    bad = good()
    bad["cut"].append({"id": "u3", "kind": "other", "reason": "dup"})
    e = CC.validate(bad, IDS)
    check("同一 id 同时 keep/cut → dup", any(x.startswith("dup_id") for x in e), e)

    bad = good()
    bad["keep"].append({"id": "u99", "role": "冲突"})
    e = CC.validate(bad, IDS)
    check("非法 id → keep_invalid_id",
          any(x.startswith("keep_invalid_id") for x in e), e)

    bad = good()
    bad["cut"][0]["kind"] = "不重要"
    e = CC.validate(bad, IDS)
    check("未知 kind → bad_kind", any(x.startswith("bad_kind") for x in e), e)

    bad = good()
    bad["cut"][1].pop("replaceWith")
    e = CC.validate(bad, IDS)
    check("repeat 缺替代 → replacement_missing",
          any(x.startswith("replacement_missing") for x in e), e)

    bad = good()
    bad["cut"][1]["replaceWith"] = "u4"
    e = CC.validate(bad, IDS)
    check("替代指向被删 id → replacement_not_kept",
          any(x.startswith("replacement_not_kept") for x in e), e)

    bad = good()
    bad["cut"][0]["replaceWith"] = "u3"
    e = CC.validate(bad, IDS)
    check("非 repeat 带替代 → replacement_unexpected",
          any(x.startswith("replacement_unexpected") for x in e), e)

    bad = good()
    bad["ending"] = "u4"
    e = CC.validate(bad, IDS)
    check("ending 被删 → ending_not_kept",
          any(x.startswith("ending_not_kept") for x in e), e)

    bad = good()
    bad["keep"] = []
    check("keep 为空 → keep_empty", "keep_empty" in CC.validate(bad, IDS))

    bad = good()
    bad["cut"] = bad["cut"][:1]
    check("宽松模式允许漏项（旧记录重放）",
          CC.validate(bad, IDS, strict=False) == [],
          CC.validate(bad, IDS, strict=False))

    n = CC.normalize(good(), UNITS, strict=True)
    check("normalize 统计 keep/cut", n["contract"]["explicitKept"] == 3
          and n["contract"]["explicitCut"] == 2, n["contract"])
    check("normalize 统计 cutKinds",
          n["contract"]["cutKinds"] == {"low_value": 1, "repeat": 1},
          n["contract"]["cutKinds"])
    check("normalize 保留替代关系",
          n["cut"][1]["kind"] == "repeat"
          and n["cut"][1]["replacementUnits"] == ["u3"], n["cut"][1])

    downgraded = good()
    downgraded["cut"][1]["replaceWith"] = "u4"
    d = CC.normalize(downgraded, UNITS, strict=True)
    check("未验证的 repeat 降为 other（不伪造重复）",
          d["cut"][1]["kind"] == "other", d["cut"][1])

    # 集成：index id 先解析，再走严格契约
    idx = {
        "keep": [{"id": "0", "role": "开场"}, {"id": "2", "role": "冲突"},
                 {"id": "4", "role": "收尾"}],
        "cut": [{"id": "1", "kind": "low_value", "reason": "x"},
                {"id": "3", "kind": "duplicate", "reason": "y"}],
        "hook": "0", "ending": "4",
    }
    p = D._normalize_pick(idx, UNITS, strict=True)
    check("index id 解析 + 全量契约", p["contract"]["uncoveredCount"] == 0
          and p["contract"]["explicitKept"] == 3, p["contract"])
    check("index 映射留档", p["idMapping"] == "index0", p["idMapping"])

    # _topup 必须尊重显式 cut
    pool = [{"unitId": "u1", "start": 0, "end": 10, "importance": 0.9},
            {"unitId": "u2", "start": 10, "end": 20, "importance": 0.9},
            {"unitId": "u3", "start": 20, "end": 30, "importance": 0.9}]
    chosen, added = D._topup([dict(pool[0])], pool, 30, exclude={"u2"})
    check("autoFilled 不补回显式 cut",
          [x["unitId"] for x in added] == ["u3"],
          [x["unitId"] for x in added])

    # 第104轮实测崩溃点：模型真的返回 cut 时，build 用 r["id"] 取不到键会
    # KeyError（行里只有 eventId）。这里直接锁住归一函数的行为。
    by_id = {u["unitId"]: {"unitId": u["unitId"], "start": u["start"],
                           "end": u["end"], "eventIds": ["e" + u["unitId"][1:]]}
             for u in UNITS}
    rows_out = D._cut_rows(
        {"cut": [{"id": "u2", "kind": "low_value", "reason": "x"},
                 {"id": "u4", "kind": "repeat", "reason": "y",
                  "replacementUnits": ["u3"]},
                 {"id": "u99", "kind": "other"}]}, by_id)
    check("cut 归一保留 id + eventId（build 不再 KeyError）",
          [r["id"] for r in rows_out] == ["u2", "u4"]
          and rows_out[0]["eventId"] == "e2", rows_out)
    check("cut 归一保留 kind / replaceWith",
          rows_out[1]["kind"] == "repeat"
          and rows_out[1]["replaceWith"] == "u3", rows_out[1])

    # 契约是审计层，不是解析门槛：模型漏项 / 自我矛盾时不能整块丢弃。
    units = [{"unitId": u, "type": "笑点", "start": i * 10.0,
              "end": i * 10.0 + 8.0, "importance": 0.8,
              "value": {"conflict": 0.1, "humor": 0.9, "info": 0.3,
                        "completeness": 0.9},
              "summary": "s" + str(i), "quotes": ["q" + str(i)]}
             for i, u in enumerate(IDS)]
    orig_post = D._post
    seen = {"prompt": ""}

    def fake_post(obj):
        def _p(prompt, timeout=180, temperature=None, seed=None):
            if "只修复格式" in prompt:
                raise AssertionError("契约问题不应触发格式修复请求")
            seen["prompt"] = prompt
            return {"ok": True, "text": json.dumps(obj, ensure_ascii=False),
                    "model": "fake", "error": "", "usage": {}}
        return _p

    try:
        D._post = fake_post({
            "keep": [{"id": "u1", "role": "开场"},
                     {"id": "u2", "role": "冲突"}],
            "cut": [],
            "hook": "u1", "ending": "u2"})
        got, err = D._llm_pick_once(units, 30, "variety", "", lambda s: None,
                                    key="t-miss", strict=True)
        check("严格契约漏项：仍返回取舍结果（不整块丢弃）",
              bool(got) and err == "", err or (got or {}).get("keep"))
        errs = ((got or {}).get("contract") or {}).get("errors") or []
        check("严格契约漏项：uncovered 如实进 contract.errors",
              any(x.startswith("uncovered:3") for x in errs), errs)
        check("严格契约漏项：未覆盖候选没有被当成 cut",
              [c["id"] for c in (got or {}).get("cut") or []] == [],
              (got or {}).get("cut"))
        p = seen["prompt"]
        check("提示词带上真实目标时长（不是 %d 占位）",
              ("%d" not in p) and ("30 秒" in p), p[:80])
        check("提示词带上风格和预算硬上限",
              ("风格：variety" in p) and ("34 秒" in p), p[:120])

        D._post = fake_post({
            "keep": [{"id": "u1", "role": "开场"},
                     {"id": "u2", "role": "冲突"}],
            "cut": [{"id": "u2", "kind": "low_value", "reason": "conflict"},
                    {"id": "u3", "kind": "不重要", "reason": "bad kind"}],
            "hook": "u1", "ending": "u2"})
        got, err = D._llm_pick_once(units, 30, "variety", "", lambda s: None,
                                    key="t-conflict", strict=True)
        errs = ((got or {}).get("contract") or {}).get("errors") or []
        check("keep/cut 冲突：keep 优先，cut 里不留同一个 id",
              [c["id"] for c in (got or {}).get("cut") or []] == ["u3"],
              (got or {}).get("cut"))
        check("keep/cut 冲突：dup_id 如实留档",
              any(x.startswith("dup_id") for x in errs), errs)
        check("未知 kind：降级 other 并留 bad_kind",
              (got or {}).get("cut")[0]["kind"] == "other"
              and any(x.startswith("bad_kind") for x in errs),
              ((got or {}).get("cut"), errs))
    finally:
        D._post = orig_post

    doc = {"total": len(rows), "passed": sum(1 for r in rows if r["ok"]),
           "failed": sum(1 for r in rows if not r["ok"]), "rows": rows}
    out = ROOT / "docs" / "verification" / "round104"
    out.mkdir(parents=True, exist_ok=True)
    (out / "test-cut-contract.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("%d/%d PASS" % (doc["passed"], doc["total"]))
    return 0 if doc["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
