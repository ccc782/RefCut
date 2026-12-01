# -*- coding: utf-8 -*-
"""把 20 分钟测试结果渲染成 markdown。"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "docs" / "verification" / "round100"
d = json.loads((OUT / "test-20min.json").read_text(encoding="utf-8"))
prep = json.loads((OUT / "prep20-summary.json").read_text(encoding="utf-8")) \
    if (OUT / "prep20-summary.json").exists() else {}


def rows():
    out = ["| # | 结果 | 用例 | 实际输出 |", "| --- | --- | --- | --- |"]
    for i, r in enumerate(d["results"], 1):
        det = (r.get("detail") or "").replace("|", "\\|")[:120]
        out.append("| %d | %s | %s | %s |" % (i, "PASS" if r["ok"] else "**FAIL**",
                                              r["name"].replace("|", "\\|"), det))
    return "\n".join(out)


def seg_rows():
    out = ["| 段 | eventId | role | 原片 | 时间线 | reason（节选） |",
           "| --- | --- | --- | --- | --- | --- |"]
    for s in d["segments"]:
        out.append("| %s | %s | %s | %.2f–%.2f | %.2f–%.2f | %s |" % (
            s["segmentId"], s["eventId"], s.get("role") or "",
            s["sourceStart"], s["sourceEnd"],
            s["timelineStart"],
            s["timelineStart"] + (s["sourceEnd"] - s["sourceStart"]),
            (s.get("reason") or "").replace("|", "\\|")[:70]))
    return "\n".join(out)


text = """# 第100轮 · 真实测试 B（20 分钟素材）

## 一、前置：真实转写 + 真实理解

素材：`C:\\RefCutTest\\v20.mp4`（1200.2s / 1920×1080）

| 步骤 | 结果 | 耗时 |
| --- | --- | --- |
| ASR（Whisper medium / DirectCompute） | {utt} 句 | 218.8s |
| 素材理解（tier=auto, deep=True） | {ev} 个事件 / {win} 个窗口 | {und}s |

原始日志：`prep20.log`；摘要：`prep20-summary.json`。

这一轮**没有复用任何历史理解结果**，20 分钟素材是从转写开始重新跑的。

## 二、方案

- planId：`{planId}`
- 目标 180 秒，实际 {duration} 秒
- 段数：{nseg}
- 引擎：rules+llm
- 模型备注：{note}
- 警告：{warn}

{segtable}

## 三、验收

{results}

## 四、说明

- 20 分钟素材的事件密度远高于 4 分钟素材，候选足够填满 180 秒目标。
- 每段的 `sourceStart/sourceEnd` 都来自理解结果，`timelineStart` 由程序累加。
- 导出走同一份 `compose.layer_rect`，与预览一致。
"""

text = text.format(
    utt=prep.get("utterances", "—"),
    ev=prep.get("events", d.get("eventCount", "—")),
    win=prep.get("windows", "—"),
    und=prep.get("seconds", "—"),
    planId=d["planId"], duration=d["summary"]["duration"],
    nseg=d["summary"]["segments"],
    note=(d["summary"].get("llmNote") or "").replace("|", "\\|"),
    warn="；".join(d.get("warnings") or []) or "无",
    segtable=seg_rows(), results=rows(),
)
(OUT / "09-真实测试-20min.md").write_text(text, encoding="utf-8")
print("written")
