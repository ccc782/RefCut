# -*- coding: utf-8 -*-
"""第104轮 · 同一条 4 分钟素材的前后对照（真实运行记录，不是模拟）。"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "docs" / "verification" / "round104" / "real-4min"


def load(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


def importance_of(dec, ids):
    by_id = {c["unitId"]: c for c in dec.get("candidates") or []}
    return round(sum(by_id[x]["importance"] for x in ids if x in by_id), 4)


def main():
    before = load("before-plan.json")
    after = load("after-plan.json")
    bdec = load("before-decision.json")
    adec = load("after-decision.json")
    bdrop = [x["unitId"] for x in (before.get("budget") or {}).get("dropped") or []]
    adrop = [x["unitId"] for x in (after.get("budget") or {}).get("dropped") or []]
    out = {
        "schema": "refcut.round104.real-4min/1",
        "material": "clip_talk_4min.mp4",
        "target": 120,
        "style": "variety",
        "note": (
            "同一条 4 分钟素材、同一份理解快照（b78cbdde15fa，15 事件 / 9 窗）。"
            "before 是修提示词前的真实运行 p_e56ed1e4d35b，after 是修好目标时长"
            "占位符后的真实运行 p_abd7dad938fe。两次都开启 strict 契约。云端模型"
            "非确定，差异不能全部归因于代码；但 before 的提示词里目标时长是字面量"
            " %d，模型根本不知道 120 秒这个目标。"),
        "before": {
            "planId": before["planId"],
            "segments": before["summary"]["segments"],
            "seconds": before["summary"]["duration"],
            "poolSeconds": before["summary"]["poolSeconds"],
            "explicitKept": before["contract"].get("explicitKept"),
            "explicitCut": before["contract"].get("explicitCut"),
            "cutKinds": before["contract"].get("cutKinds"),
            "budgetDropped": bdrop,
            "budgetDroppedImportance": importance_of(bdec, bdrop),
            "warnings": before.get("warnings"),
        },
        "after": {
            "planId": after["planId"],
            "segments": after["summary"]["segments"],
            "seconds": after["summary"]["duration"],
            "poolSeconds": after["summary"]["poolSeconds"],
            "explicitKept": after["contract"].get("explicitKept"),
            "explicitCut": after["contract"].get("explicitCut"),
            "cutKinds": after["contract"].get("cutKinds"),
            "keepSeconds": after["contract"].get("keepSeconds"),
            "violations": after["contract"].get("violations"),
            "budgetDropped": adrop,
            "budgetDroppedImportance": importance_of(adec, adrop),
            "cut": after.get("cut"),
            "warnings": after.get("warnings"),
        },
        "observed": [
            "before 模型 keep 7/7，合计 193.5 秒，是目标的 161%；程序按最小超额"
            "丢弃 u528931bc8f（互怼 46.16s，重要度 0.932）和 ub1683a89d3"
            "（调侃 18.2s，0.681）。",
            "after 模型 keep 5、cut 2（kind=duplicate），keep 127.699 秒，是目标的"
            " 106.4%；程序没有强制丢弃，最高重要度的 46.16s 互怼被保留。",
            "两次都在硬上限 129.6 秒以内；after 的 contract.violations=0、"
            "uncovered=0、cutKinds={duplicate:2}。",
        ],
        "limits": [
            "没有人工评审，不能宣称更好看；这里只证明模型自己完成了取舍，"
            "程序不再替它丢掉最高价值段。",
            "云端模型 temperature=0 / seed=102 也不保证逐字一致，单次对照"
            "不能代表分布；第103轮的 5 次重复与乱序一致性另有证据。",
        ],
    }
    (BASE / "compare.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out["before"], ensure_ascii=False))
    print(json.dumps(out["after"], ensure_ascii=False)[:800])


if __name__ == "__main__":
    main()
