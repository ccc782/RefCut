#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把标注模板里的每组语音切成小段，方便两个人戴耳机逐字标。

不生成任何"真值"，只把现有音频裁成组片段 + 打印每组的模型时间供对照
（对照时禁止照抄模型时间，模型列只是事后核对用）。

用法：
    python scripts/round96/slice_for_annotation.py \
        docs/verification/round95/ground_truth/template_4min.csv \
        %TEMP%\refcut94-4min.wav \
        docs/verification/round96/annotation_slices
"""

from __future__ import annotations

import csv
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FFMPEG = ROOT / "app" / "bin" / "ffmpeg.exe"


def main(argv):
    if len(argv) < 4:
        print(__doc__)
        return 2
    csv_path, wav, out_dir = Path(argv[1]), Path(argv[2]), Path(argv[3])
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8-sig")))
    groups = {}
    for r in rows:
        g = (r["clip_id"], r["group"], float(r["audio_start"]),
             float(r["audio_end"]))
        groups.setdefault(g, 0)
        groups[g] += 1
    lines = ["# 标注用音频切片", "",
             "每组一个 wav，时间范围来自模板。标注时以听觉/波形为准，",
             "`model_*` 列只在标完后对照，不许反推。", "",
             "| 组 | 类型 | 起 | 止 | 字数 | 文件 |", "|---|---|---|---|---|---|"]
    for (cid, group, a, b), n in sorted(groups.items(), key=lambda x: x[0][2]):
        safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", group).strip("_")
        dest = out_dir / f"{cid}_{safe}.wav"
        subprocess.run([str(FFMPEG), "-y", "-v", "error",
                        "-ss", f"{a:.3f}", "-t", f"{max(0.2, b - a):.3f}",
                        "-i", str(wav), "-ac", "1", "-ar", "16000",
                        str(dest)], check=True, timeout=300)
        lines.append(f"| {cid} | {group} | {a:.3f} | {b:.3f} | {n} | {dest.name} |")
    (out_dir / "listening_sheet.md").write_text("\n".join(lines) + "\n",
                                                encoding="utf-8")
    print(f"groups={len(groups)} -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
