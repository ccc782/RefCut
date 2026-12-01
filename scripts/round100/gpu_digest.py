# -*- coding: utf-8 -*-
"""把本轮（16:30 之后）的 GPU 任务记录单独抽出来。"""
import collections
import io
import json
from pathlib import Path

SRC = Path(r"C:\Users\xinwang\AppData\Local\RefCut\logs\gpu-tasks.jsonl")
OUT = Path(__file__).resolve().parents[2] / "docs" / "verification" / "round100"
import datetime
CUT = datetime.datetime(2026, 12, 1, 16, 25).timestamp()   # 本轮开始前的界

rows = []
for line in io.open(SRC, encoding="utf-8"):
    line = line.strip()
    if not line:
        continue
    try:
        r = json.loads(line)
    except Exception:
        continue
    if float(r.get("ts") or 0) >= CUT and r.get("taskName"):
        rows.append(r)

with io.open(OUT / "08-gpu.jsonl", "w", encoding="utf-8") as f:
    for r in rows:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")

agg = collections.OrderedDict()
for r in rows:
    key = (r.get("taskName"), r.get("actualDevice"))
    a = agg.setdefault(key, {"n": 0, "sec": 0.0, "mem": set(), "why": set()})
    a["n"] += 1
    a["sec"] += float(r.get("executionTime") or 0)
    if float(r.get("gpuMemoryUsed") or -1) >= 0:
        a["mem"].add(int(r["gpuMemoryUsed"]))
    if r.get("fallbackReason"):
        a["why"].add(str(r["fallbackReason"])[:90])

lines = ["# 第100轮 · GPU / 执行设备记录", "",
         "来源：`%%LOCALAPPDATA%%\\RefCut\\logs\\gpu-tasks.jsonl`，只取 %s 之后的记录。"
         % datetime.datetime.fromtimestamp(CUT).strftime("%Y-%m-%d %H:%M"),
         "", "共 %d 条。" % len(rows), "",
         "| 任务 | 实际设备 | 次数 | 累计耗时(s) | 显存(MB) | 回退原因 |",
         "| --- | --- | --- | --- | --- | --- |"]
for (name, dev), a in agg.items():
    mem = ",".join(str(x) for x in sorted(a["mem"])) if a["mem"] else "未知"
    why = "；".join(sorted(a["why"]))[:120] or "—"
    lines.append("| %s | %s | %d | %.2f | %s | %s |"
                 % (name, dev, a["n"], a["sec"], mem, why))

lines += ["", "## 说明", "",
          "- 本轮新增的 `decide` / `decide_apply` 是纯 CPU 逻辑（JSON + 规则），",
          "  不申请 GPU，也不该假装用了 GPU。",
          "- 真正跑 GPU 的是三处：ASR（Whisper medium / DirectCompute）、",
          "  人脸（YuNet / DirectML）、导出编码（h264_amf）。",
          "- 解码按第 93 轮的实测策略走 CPU：硬件解码比 CPU 慢（0.32s vs 0.20s），",
          "  不为了「看起来用了 GPU」而变慢。",
          "- `gpuMemoryUsed = -1` 表示后端读不到进程显存；按第 93 轮约定标未知，不当成 0。"]
(OUT / "08-GPU记录.md").write_text("\n".join(lines), encoding="utf-8")
print("rows", len(rows), "groups", len(agg))
for k, a in agg.items():
    print(k, a["n"], round(a["sec"], 2))
