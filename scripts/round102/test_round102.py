# -*- coding: utf-8 -*-
"""第102轮单元测试：决策确定性 + 记录/重放。不联网。

跑法：python -X utf8 scripts/round102/test_round102.py
"""
import itertools
import json
import os
import shutil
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


def unit(uid, s, e, imp=0.6, typ="调侃"):
    return {"unitId": uid, "eventId": "e-" + uid, "eventIds": ["e-" + uid],
            "groupId": "g-" + uid, "types": [typ], "type": typ,
            "start": s, "end": e, "summary": "s" + uid, "quotes": ["q"],
            "importance": imp, "value": {}}


def test_unit_id():
    a = decide._unit_id("g1", 12.5, 30.0)
    b = decide._unit_id("g1", 12.5, 30.0)
    c = decide._unit_id("g1", 12.5, 30.5)
    check("unitId 同输入稳定", a == b, a)
    check("unitId 内容派生（改时间即变）", a != c)
    check("unitId 形如 u+10hex", len(a) == 11 and a[0] == "u"
          and all(ch in "0123456789abcdef" for ch in a[1:]), a)


def test_resolve_id():
    units = [unit("uAAA", 0, 5), unit("uBBB", 6, 9), unit("uCCC", 10, 20)]
    check("exact 解析", decide._resolve_id("uBBB", units) == ("uBBB", "exact"))
    check("index0 解析", decide._resolve_id("0", units) == ("uAAA", "index0"))
    check("index1 解析", decide._resolve_id("3", units) == ("uCCC", "index1"))
    check("越界下标返回空", decide._resolve_id("99", units) == ("", ""))
    check("垃圾输入返回空", decide._resolve_id('  "?"  ', units) == ("", ""))
    check("空值返回空", decide._resolve_id(None, units) == ("", ""))


def test_normalize():
    units = [unit("uAAA", 0, 5), unit("uBBB", 6, 9), unit("uCCC", 10, 20),
             unit("uDDD", 21, 25)]
    data = {"keep": [{"id": "uBBB", "role": "冲突", "reason": "r1"},
                     {"id": "uBBB", "role": "笑点", "reason": "dup"},
                     {"id": "0"},
                     {"id": "不存在", "role": "冲突"},
                     {"id": "uCCC", "role": "不存在的角色"}],
            # 第104轮契约：keep 与 cut 互斥，同一 id 同时出现时 keep 优先；
            # 这里保留 uCCC/uAAA 的冲突样例，用 uDDD 验证 cut 的归一化。
            "cut": [{"id": "uCCC"}, "uAAA", {"id": "uDDD"}, "uDDD"],
            "hook": "uBBB", "ending": "99", "notes": "n"}
    p = decide._normalize_pick(data, units)
    check("keep 去重保序", [r["id"] for r in p["keep"]] == ["uBBB", "uAAA", "uCCC"],
          [r["id"] for r in p["keep"]])
    check("角色白名单过滤", p["keep"][2]["role"] == "", p["keep"][2]["role"])
    check("cut 归一（互斥 keep 优先，去重去非法）",
          [c["id"] for c in p["cut"]] == ["uDDD"],
          [c["id"] for c in p["cut"]])
    check("hook 归一", p["hook"] == "uBBB", p["hook"])
    check("非法 ending 置空", p["ending"] == "", p["ending"])
    check("记录 id 映射方式", bool(p["idMapping"]), p["idMapping"])
    p2 = decide._normalize_pick({"keep": []}, units)
    check("keep 为空时不报错", p2["keep"] == [])


def test_order_canonical():
    units = [unit("u2", 30, 40), unit("u1", 10, 20), unit("u3", 50, 60)]
    outs = set()
    for perm in itertools.permutations(units):
        o = decide._order_canonical(list(perm), "", "", "variety")
        outs.add(tuple(x["unitId"] for x in o))
    check("排序对输入排列不变", len(outs) == 1, outs)
    check("排序为原片时序", list(outs)[0] == ("u1", "u2", "u3"), list(outs)[0])
    o = decide._order_canonical(list(units), "u3", "u1", "variety")
    check("hook 置首 / ending 置尾",
          [x["unitId"] for x in o] == ["u3", "u2", "u1"],
          [x["unitId"] for x in o])
    o2 = decide._order_canonical(list(units), "u3", "u1", "calm")
    check("calm 风格不抢 hook 位置",
          [x["unitId"] for x in o2] == ["u1", "u2", "u3"],
          [x["unitId"] for x in o2])
    same_span = [unit("uB", 10, 20), unit("uA", 10, 20)]
    o3 = [x["unitId"] for x in decide._order_canonical(same_span, "", "")]
    check("同起止时间用 unitId 兜底", o3 == ["uA", "uB"], o3)


def test_fit_budget():
    segs = [unit("uA", 0, 25.08, 0.50), unit("uB", 25.36, 31.12, 0.64),
            unit("uC", 50.0, 96.16, 0.932), unit("uD", 119.68, 161.84, 0.764),
            unit("uE", 170.56, 188.76, 0.681), unit("uF", 189.52, 213.16, 0.669),
            unit("uG", 213.16, 245.66, 0.698)]
    chosen, dropped = decide._fit_budget(list(segs), 100, "uC", "uG")
    total = round(sum(decide._dur(x) for x in chosen), 3)
    check("裁剪后不低于目标 85%", total >= 85, total)
    check("裁剪不超过硬上限", total <= 118, total)
    check("hook/ending 不被丢", {"uC", "uG"} <= {x["unitId"] for x in chosen},
          [x["unitId"] for x in chosen])
    check("丢掉的段不是空集", len(dropped) > 0, len(dropped))
    outs = set()
    for perm in itertools.permutations(segs):
        c, d = decide._fit_budget(list(perm), 100, "uC", "uG")
        outs.add((tuple(sorted(x["unitId"] for x in c)),
                  tuple(sorted(x["unitId"] for x in d))))
    check("裁剪对输入顺序不敏感", len(outs) == 1, len(outs))
    tight = [unit("u1", 0, 50), unit("u2", 51, 101), unit("u3", 102, 122)]
    c2, d2 = decide._fit_budget(list(tight), 100)
    check("只超 2 秒时丢最小段", [x["unitId"] for x in d2] == ["u3"],
          [x["unitId"] for x in d2])
    c3, d3 = decide._fit_budget([unit("u1", 0, 50), unit("u2", 51, 101)], 100)
    check("未超预算不改动", len(c3) == 2 and not d3)


def test_fingerprint():
    plan = {"segments": [
        {"eventId": "e1", "sourceStart": 0.0, "sourceEnd": 10.0,
         "timelineStart": 0.0, "timelineEnd": 10.0},
        {"eventId": "e2", "sourceStart": 30.0, "sourceEnd": 40.0,
         "timelineStart": 10.0, "timelineEnd": 20.0}],
        "summary": {"duration": 20.0}}
    p2 = json.loads(json.dumps(plan))
    check("指纹对同结构稳定",
          decide.plan_fingerprint(plan) == decide.plan_fingerprint(p2))
    p2["segments"][0]["sourceEnd"] = 10.5
    check("指纹对时间敏感",
          decide.plan_fingerprint(plan) != decide.plan_fingerprint(p2))
    p2 = json.loads(json.dumps(plan))
    p2["segments"] = list(reversed(p2["segments"]))
    check("指纹对顺序敏感",
          decide.plan_fingerprint(plan) != decide.plan_fingerprint(p2))


VIDEO = Path(r"C:\RefCutTest\clip_talk_4min.mp4")


def test_build_without_network():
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
            mm = obj.get("material") or {}
            if mm.get("name") == VIDEO.name:
                hit = cand
                break
        src_u = hit
    if not src_u or not src_u.exists():
        check("理解缓存存在（跳过 build 测试）", False, "no understanding")
        return
    # 隔离决策缓存：绝不读写真实 RefCut 存储目录，避免历史缓存污染断言。
    tmp = Path(tempfile.mkdtemp(prefix="refcut-r102-"))
    dst = tmp / "RefCut" / "understanding" / mid
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_u, dst / "understanding.json")
    old_local = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = str(tmp)
    try:
        _build_without_network_body(U)
    finally:
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local
        shutil.rmtree(tmp, ignore_errors=True)


def _build_without_network_body(U):
    u = U.load(str(VIDEO))
    if not u:
        check("理解缓存存在（跳过 build 测试）", False, "no understanding")
        return
    units, _ = decide._units(u, u["material"]["duration"])
    ids = [x["unitId"] for x in units]
    body = json.dumps({"keep": [{"id": i, "role": "冲突", "reason": "t"}
                                for i in ids],
                       "cut": [],
                       "hook": ids[1] if len(ids) > 1 else ids[0],
                       "ending": ids[-1], "notes": "fixed"},
                      ensure_ascii=False)
    calls = {"n": 0}

    def fake_post(prompt, timeout=180, temperature=None, seed=None):
        calls["n"] += 1
        return {"ok": True, "text": body, "error": "", "model": "fake",
                "usage": {"total_tokens": 1},
                "params": {"temperature": 0, "top_p": 1, "seed": 102},
                "seconds": 0.0}

    orig = decide._post
    decide._post = fake_post
    try:
        plans, fps = [], []
        for _ in range(3):
            r = decide.build(str(VIDEO), target=100, style="variety",
                             use_llm=True, record=False)
            if not r.get("ok"):
                check("build 成功", False, r.get("error"))
                return
            plans.append(r["plan"])
            fps.append(r["fingerprint"])
        check("同一模型响应 → 3 次方案指纹一致", len(set(fps)) == 1, fps)
        check("同一模型响应 → 3 次时间线逐段一致",
              all([(s["eventId"], s["sourceStart"], s["timelineStart"])
                   for s in p["segments"]]
                  == [(s["eventId"], s["sourceStart"], s["timelineStart"])
                      for s in plans[0]["segments"]]
                  for p in plans))
        check("同输入默认复用决策缓存（只请求一次模型）",
              calls["n"] == 1, calls["n"])
        check("复用命中写进方案 decision.cacheHit",
              plans[-1].get("decision", {}).get("cacheHit") is True,
              plans[-1].get("decision"))
        check("成片时长不低于目标 85%",
              plans[0]["summary"]["duration"] >= 85,
              plans[0]["summary"]["duration"])
        r = decide.build(str(VIDEO), target=100, style="variety",
                         use_llm=True, record=True)
        rec_path = r["record"]
        rec = json.loads(Path(rec_path).read_text(encoding="utf-8"))
        need = ("schema", "source", "understanding", "params", "candidates",
                "llm", "selection", "timeline", "result", "elapsedSeconds")
        check("决策记录字段齐全", all(k in rec for k in need),
              [k for k in need if k not in rec])
        check("记录含候选顺序", len(rec["candidates"]) > 0
              and [c["order"] for c in rec["candidates"]]
              == list(range(1, len(rec["candidates"]) + 1)))
        check("记录含模型原始输出", all(
            c.get("raw") for c in (rec["llm"]["calls"] or {}).values()))
        check("记录含舍弃原因",
              all(x.get("reason") for x in rec["selection"]["notChosen"]))
        rep = decide.replay(rec_path)
        check("重放可执行", rep.get("ok"), rep.get("error"))
        check("重放与记录完全一致",
              bool(rep.get("ok")) and rep["compare"]["identical"],
              (rep.get("compare") or {}).get("diffs"))
        check("记录构建也复用缓存，未重复请求模型",
              calls["n"] == 1, calls["n"])
        r_new = decide.build(str(VIDEO), target=100, style="variety",
                             use_llm=True, record=False, reuse=False)
        check("reuse=False 显式重新生成", r_new.get("ok")
              and calls["n"] == 2, calls["n"])
        check("重新生成不覆盖输入指纹",
              r_new["plan"].get("decisionInputSha256")
              == plans[0].get("decisionInputSha256"),
              (r_new["plan"].get("decisionInputSha256"),
               plans[0].get("decisionInputSha256")))
        bad = dict(rec)
        bad["timeline"] = [dict(t, sourceStart=round(t["sourceStart"] + 1, 3))
                           for t in bad["timeline"]]
        cmp2 = decide.compare_plans(bad, rep["plan"])
        check("对照能识别时间线差异", not cmp2["identical"],
              cmp2["diffs"][:1])
    finally:
        decide._post = orig


def test_workers_env():
    import os
    from core import understanding as U
    cases = {"0": 1, "-3": 1, "2": 2, "4": 4, "99": 8, "abc": 4, "": 4}
    got = {}
    orig = os.environ.get("REFCUT_UNDERSTAND_WORKERS")
    for k, want in cases.items():
        os.environ["REFCUT_UNDERSTAND_WORKERS"] = k
        got[k] = U._workers()
    if orig is None:
        os.environ.pop("REFCUT_UNDERSTAND_WORKERS", None)
    else:
        os.environ["REFCUT_UNDERSTAND_WORKERS"] = orig
    check("并发数按环境变量收敛到 1..8", got == cases, got)


def main():
    test_unit_id()
    test_workers_env()
    test_resolve_id()
    test_normalize()
    test_order_canonical()
    test_fit_budget()
    test_fingerprint()
    test_build_without_network()
    ok = sum(1 for r in RES if r["ok"])
    print("\n%d/%d PASS" % (ok, len(RES)))
    dst = ROOT / "docs" / "verification" / "round102" / "test-round102.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps({"total": len(RES), "passed": ok, "cases": RES},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if ok == len(RES) else 1


if __name__ == "__main__":
    sys.exit(main())
