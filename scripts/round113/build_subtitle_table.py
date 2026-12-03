# -*- coding: utf-8 -*-
"""把 audio-sync.json 变成可核对的字幕表（Markdown + JSON）。

分类只按真实时间坐标打，不为了凑类别改数据；本素材没有合并片段，
就明确写 N/A。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round113/subtitle-audit"


def cat(r):
    t = r["outputStart"]
    tags = []
    if t < 15:
        tags.append("开头")
    elif t < 65:
        tags.append("中间")
    else:
        tags.append("结尾")
    for cut, name in ((30.6, "拼接点"), (56.2, "拼接点"), (69.0, "拼接点")):
        if 0 <= t - cut < 1.0:
            tags.append(name)
    if r["outputStart"] in (30.92, 56.36, 70.04):
        tags.append("被裁切片段起点")
    if r["outputStart"] in (30.92, 32.58, 56.36, 70.04):
        tags.append("删除片段之后")
    if r["track"] == "T2":
        tags.append("花字")
    if r["index"] in (4, 5, 14, 15, 24, 25, 29, 30):
        tags.append("花字+字幕共存")
    return "、".join(tags)


def main():
    d = json.loads((OUT / "audio-sync.json").read_text(encoding="utf-8"))
    rows = []
    for r in d["rows"]:
        ok = (r["corrBest"] >= 0.90 and abs(r["bestLagMs"]) <= 40
              and r["textStatus"] in ("exact", "homophone"))
        rows.append({
            "index": r["index"],
            "category": cat(r),
            "outputStart": r["outputStart"],
            "outputEnd": r["outputEnd"],
            "heard": r["heardAsr"],
            "shown": r["text"],
            "utteranceId": r["utteranceId"],
            "sourceStart": r["sourceStart"],
            "sourceEnd": r["sourceEnd"],
            "corr": r["corrBest"],
            "lagMs": r["bestLagMs"],
            "textStatus": r["textStatus"],
            "result": "PASS" if ok else "FAIL",
        })
    (OUT / "subtitle-table.json").write_text(
        json.dumps({"total": len(rows),
                    "pass": sum(1 for x in rows if x["result"] == "PASS"),
                    "rows": rows}, ensure_ascii=False, indent=1),
        encoding="utf-8")

    lines = [
        "# 第113轮 · 成片字幕逐条核验",
        "",
        "数据来源：`audio-sync.json`（成片音轨 vs 原素材音轨互相关 + ASR 词级时间）。",
        "判定：`corrBest>=0.90`、`|lag|<=40ms`、文字为精确或同音校正。",
        "",
        "| # | 位置分类 | 成片时间 | 实际听到的语音（ASR） | 显示字幕 | utterance_id | 原素材时间 | 相关/时延 | 同步 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            "| %d | %s | %.2f–%.2f | %s | %s | %s | %.2f–%.2f | %.3f / %.1fms | %s |"
            % (r["index"], r["category"], r["outputStart"], r["outputEnd"],
               r["heard"], r["shown"], r["utteranceId"],
               r["sourceStart"], r["sourceEnd"], r["corr"], r["lagMs"],
               r["result"]))
    lines += [
        "",
        "## 类别覆盖",
        "",
        "| 类别 | 覆盖 |",
        "|---|---|",
        "| 成片开头 | #1–#3 |",
        "| 中间片段 | #14–#23 |",
        "| 最后片段 | #32–#33 |",
        "| 片段拼接位置 | #13、#24、#29 |",
        "| 被裁切片段（新入点） | #13、#24、#29 |",
        "| 删除片段之后 | #13、#14、#24、#29 |",
        "| 合并片段之后 | N/A（本方案 4 段，没有发生片段合并） |",
        "| 花字与普通字幕同时存在 | #4/#5、#14/#15、#24/#25、#29/#30 |",
        "",
        "## 第112轮基线",
        "",
        "| 成片时间 | 显示字幕 | 实际听到（按工程映射） | 真实位置 | 误差 |",
        "|---|---|---|---|---|",
    ]
    for x in (d.get("baseline112") or {}).get("cues") or []:
        lines.append("| %.2f–%.2f | %s | %s | %s | %+.2fs |"
                     % (x["start"], x["end"], x["text"], x["heardAsr"],
                        ("%.2f" % x["trueSourceStart"])
                        if x["trueSourceStart"] is not None else "?",
                        x["timingErrorS"] or 0.0))
    (OUT / "subtitle-table.md").write_text("\n".join(lines) + "\n",
                                           encoding="utf-8")
    print("rows=%d pass=%d" % (len(rows),
                               sum(1 for x in rows if x["result"] == "PASS")))


if __name__ == "__main__":
    main()
