# -*- coding: utf-8 -*-
"""第105轮 · 同一条 4 分钟素材：第104轮 after vs 第105轮两次真实运行。

只读证据文件，不请求模型。云端模型非确定，这里如实并列三次运行结果，
不把差异归因给代码。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
R104 = ROOT / "docs" / "verification" / "round104" / "real-4min"
R105 = ROOT / "docs" / "verification" / "round105" / "real-4min"


def load(p):
    return json.loads(p.read_text(encoding="utf-8"))


def plan_of(obj):
    # build() 的返回值是 {ok, plan, record, ...}；单独落盘的计划是计划本身。
    return obj.get("plan") if isinstance(obj, dict) and "plan" in obj else obj


def brief(plan, decision=None):
    segs = plan.get("segments") or []
    contract = plan.get("contract") or {}
    out = {
        "planId": plan.get("planId"),
        "segments": len(segs),
        "seconds": plan.get("summary", {}).get("duration"),
        "deviationPct": (plan.get("budget") or {}).get("deviationPct"),
        "explicitKept": contract.get("explicitKept"),
        "explicitCut": contract.get("explicitCut"),
        "cutKinds": contract.get("cutKinds"),
        "antecedentsAdded": contract.get("antecedentsAdded"),
        "takeGroups": contract.get("takeGroups"),
        "takeCollapsed": contract.get("takeCollapsed"),
        "kept": [{"eventId": s.get("eventId"), "start": s.get("sourceStart"),
                  "end": s.get("sourceEnd"), "role": s.get("role")} for s in segs],
        "cut": [{"id": c.get("id"), "eventId": c.get("eventId"),
                 "start": c.get("start"), "end": c.get("end"),
                 "kind": c.get("kind")} for c in (plan.get("cut") or [])],
        "budgetDropped": [d.get("unitId") for d in
                          ((plan.get("budget") or {}).get("dropped") or [])],
        "warnings": plan.get("warnings") or [],
    }
    if decision:
        calls = (decision.get("llm") or {}).get("calls") or {}
        out["llmSeconds"] = round(sum(float(c.get("seconds") or 0)
                                      for c in calls.values()), 2)
        out["llmUsage"] = {k: v.get("usage") for k, v in calls.items()}
    return out


def ids(row):
    return [x["eventId"] for x in row["kept"]]


def delta(a, b):
    ka, kb = set(ids(a)), set(ids(b))
    return {
        "seconds": round((b["seconds"] or 0) - (a["seconds"] or 0), 3),
        "segments": b["segments"] - a["segments"],
        "sameKept": sorted(ka & kb),
        "onlyA": sorted(ka - kb),
        "onlyB": sorted(kb - ka),
    }


def main():
    r104 = brief(plan_of(load(R104 / "after-plan.json")),
                 load(R104 / "after-decision.json"))
    r105_1 = brief(plan_of(load(R105 / "after105-run1-plan.json")),
                   load(R105 / "after105-run1-decision.json"))
    r105_2 = brief(plan_of(load(R105 / "after105-run2-plan.json")),
                   load(R105 / "after105-run2-decision.json"))
    out = {
        "schema": "refcut.round105.real-4min/1",
        "material": "clip_talk_4min.mp4",
        "understanding": "b78cbdde15fa（15 事件 / 9 窗，未重跑）",
        "target": 120,
        "style": "variety",
        "note": ("同一素材、同一理解快照、同一目标时长。104_after 是第104轮"
                 "p_abd7dad938fe；105_run1/105_run2 是本轮改动后的两次真实运行，"
                 "中间没有改代码。云端模型 temperature=0 / seed=102 仍会返回"
                 "不同取舍，差异不能全部归因于本轮代码。"),
        "round104_after": r104,
        "round105_run1": r105_1,
        "round105_run2": r105_2,
        "delta": {
            "run1_vs_104": delta(r104, r105_1),
            "run2_vs_104": delta(r104, r105_2),
            "run2_vs_run1": delta(r105_1, r105_2),
        },
        "observed": [
            "第104轮 after：5 段 / 127.699s / 106.4% / 显式 cut 2 / 无程序强丢，保留了 e11 反转与 e3 笑点。",
            "第105轮 run1：4 段 / 109.499s / 91.2% / 显式 cut 3（e6 context_only、e11 other、e12 low_value），丢掉 e11 反转与 e12 过渡调侃。",
            "第105轮 run2：4 段 / 127.379s / 106.1% / 显式 keep 5 / cut 2，但程序因预算丢掉了 5.76s 的 e3 笑点段。",
            "两次 run 的代码完全相同，却给出不同取舍与时长：4min 素材上的差异主要来自云端模型选择，而不是本轮迁移的清理/前置/ take 组逻辑。",
            "本轮新增的 antecedents（叙事前置）与 take 组在 4min 快照上触发数为 0；它们的作用需要在有重复录制/前置依赖的长素材上验证（见 long60-rule-analysis.json）。",
        ],
        "limits": [
            "没有人工观看评审，不能宣称本轮成片质量更好或更差；只证明工程链路可用与模型输出存在波动。",
            "单次/双次运行不能代表模型分布；第102轮已有同配置 5 次重复与重放机制，本轮不重复。",
            "105_run2 的 e13 与 105_run1 的 e12 覆盖同一时间段，eventId 不同说明模型对重叠事件的选择也不同；不能按主题相似强行合并。",
        ],
    }
    (R105 / "compare.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({
        "104": [r104["segments"], r104["seconds"], ids(r104)],
        "run1": [r105_1["segments"], r105_1["seconds"], ids(r105_1)],
        "run2": [r105_2["segments"], r105_2["seconds"], ids(r105_2)],
    }, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
