#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 97 轮：真实对齐结果上的字幕级状态快照（改动前 / 改动后同一把尺子）。

不重新跑模型：直接读第 96 轮已产出的 ``align_*_segments.json``，用
``asr.to_captions`` 切字幕，再按第 97 轮的严格口径独立统计一次。

严格口径（本脚本内独立实现，故意不复用产品代码）：
    真实字 = method==ctc 且 status==aligned 且 estimatedTime 为假
             且 start/end 有限、end>start。
这样"改动前"和"改动后"两份快照用的是同一判定，差异只来自产品代码。
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr  # noqa: E402

OUT = ROOT / "docs/verification/round97"
SRC = ROOT / "docs/verification/round96"
ASSETS = ["4min", "20min", "60min"]


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def strict_real(w: dict) -> bool:
    if (w.get("alignmentMethod") or w.get("method")) != "ctc":
        return False
    if (w.get("alignmentStatus") or w.get("status")) != "aligned":
        return False
    if w.get("estimatedTime"):
        return False
    s, e = _num(w.get("start")), _num(w.get("end"))
    if s is None or e is None:
        return False
    if not (math.isfinite(s) and math.isfinite(e)):
        return False
    return e > s


def measure(segs):
    cues = asr.to_captions(segs)
    status = Counter(c.get("alignmentStatus") for c in cues)
    total_chars = 0
    real_chars = 0
    all_real = 0
    aligned_but_not_all_real = 0
    aligned_and_all_real = 0
    zero_real = 0
    for c in cues:
        chars = [w for w in c.get("words") or []
                 if (w.get("alignmentMethod") or w.get("method"))
                 not in ("punctuation", "whitespace")]
        if not chars:
            continue
        total_chars += len(chars)
        real = sum(1 for w in chars if strict_real(w))
        real_chars += real
        if real == len(chars):
            all_real += 1
        if real == 0:
            zero_real += 1
        if c.get("alignmentStatus") == "aligned":
            if real == len(chars):
                aligned_and_all_real += 1
            else:
                aligned_but_not_all_real += 1
    return {
        "cues": len(cues),
        "status": dict(status),
        "cueChars": total_chars,
        "realChars": real_chars,
        "realRatio": round(real_chars / total_chars, 4) if total_chars else None,
        "cuesAllReal": all_real,
        "cuesZeroReal": zero_real,
        "statusAlignedAndAllReal": aligned_and_all_real,
        "statusAlignedButNotAllReal": aligned_but_not_all_real,
    }


def main():
    label = sys.argv[1] if len(sys.argv) > 1 else "after"
    src_name = sys.argv[2] if len(sys.argv) > 2 else "round96"
    src = ROOT / f"docs/verification/{src_name}"
    out = {"label": label, "source": src_name, "assets": {}}
    for name in ASSETS:
        p = src / f"align_{name}_segments.json"
        if not p.exists():
            out["assets"][name] = {"skipped": f"{p} 不存在"}
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        out["assets"][name] = measure(data["segments"])
        print(json.dumps({"label": label, "asset": name,
                          **out["assets"][name]}, ensure_ascii=False))
    OUT.mkdir(parents=True, exist_ok=True)
    dst = OUT / f"cues_{label}.json"
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"written {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
