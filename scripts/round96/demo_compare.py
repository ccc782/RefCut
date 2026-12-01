#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双人一致性工具的**合成数据演示**（不是人工真值，不参与精度结论）。

用模板里的 model_* 造两份"标注"，只验证 compare 的匹配、覆盖率、
80 ms 分歧列表是否工作。产物目录带 SYNTHETIC 标记。
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "docs/verification/round95/ground_truth/template_4min.csv"
OUT = ROOT / "docs/verification/round96/demo_synthetic"
COLS = ["clip_id", "group", "audio_start", "audio_end", "char_index",
        "text", "model_start", "model_end", "model_status",
        "human_start", "human_end", "annotator", "note"]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(SRC.open(encoding="utf-8-sig")))[:20]
    a, b = [], []
    for i, r in enumerate(rows):
        ms, me = float(r["model_start"]), float(r["model_end"])
        off_a, off_b = 0.012 + 0.004 * (i % 3), 0.020 + 0.070 * (i % 5)
        ra = dict(r); rb = dict(r)
        ra.update(human_start=round(ms + off_a, 3), human_end=round(me + off_a, 3),
                  annotator="SYNTHETIC-A")
        rb.update(human_start=round(ms + off_b, 3), human_end=round(me + off_b, 3),
                  annotator="SYNTHETIC-B")
        a.append(ra); b.append(rb)
    for name, data in (("annotator_a.csv", a), ("annotator_b.csv", b)):
        with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
            wr = csv.DictWriter(f, fieldnames=COLS)
            wr.writeheader()
            for r in data:
                wr.writerow({k: r.get(k, "") for k in COLS})
    dest = OUT / "demo_compare.json"
    rc = subprocess.call([sys.executable, "-X", "utf8",
                          str(ROOT / "scripts/round95/ground_truth.py"),
                          "compare", str(OUT / "annotator_a.csv"),
                          str(OUT / "annotator_b.csv"),
                          "--out", str(dest)])
    data = json.loads(dest.read_text(encoding="utf-8"))
    (OUT / "README.md").write_text(
        "# 双人一致性演示（合成数据）\n\n"
        "**这里的 A/B 两份 CSV 是用模型时间加固定偏移生成的，不是人耳标注，"
        "不能当精度证据。**\n\n"
        f"- 配对字符：{data['coverage']['paired']} / {data['coverage']['union']}"
        f"（覆盖率 {data['coverage']['rate']}）\n"
        f"- >80 ms 分歧：{data['disagree_over_80ms']} 条\n"
        f"- 起点差异 MAE：{data['start'].get('mae')} s\n\n"
        "用途只有一个：证明 `ground_truth.py compare` 在真实 CSV 上能跑通。"
        "真实双人标注仍未完成，见 ../ground_truth/README.md。\n",
        encoding="utf-8")
    print(json.dumps({"rc": rc, "paired": data["coverage"]["paired"],
                      "over80": data["disagree_over_80ms"]},
                     ensure_ascii=False))
    return 0 if rc in (0, 3) else rc


if __name__ == "__main__":
    raise SystemExit(main())
