#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""逐字抽查表：把对齐结果和真实音频能量放在一起，供人工核对。

这里做的是"机器对拍"：每个字的窗口内是否有语音能量、字头前面是不是静音。
它不等于人耳标注，也不据此宣称毫秒误差。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]


def rms_db(x):
    if x.size == 0:
        return -120.0
    r = float(np.sqrt(np.mean((x.astype(np.float64) / 32768.0) ** 2)))
    return round(20 * math.log10(max(r, 1e-6)), 1)


def pick(segs, n_each=40):
    speech = [s for s in segs if (s.get("words") and s.get("alignmentStatus") in ("aligned", "partial"))]
    if not speech:
        return []
    def rate(s):
        return len([w for w in s["words"] if w.get("alignmentMethod") == "ctc"]) / max(0.1, s["end"] - s["start"])
    normal = sorted(speech, key=lambda s: abs(rate(s) - 5.0))[0]
    fast = max(speech, key=rate)
    def max_gap(s):
        ws = [w for w in s["words"] if w.get("alignmentMethod") == "ctc"]
        return max([ws[i]["start"] - ws[i - 1]["end"] for i in range(1, len(ws))] or [0])
    pausy = max(speech, key=max_gap)
    out = []
    for label, s in (("正常语速", normal), ("快速语速", fast), ("段内长停顿", pausy)):
        ws = [w for w in s["words"] if w.get("alignmentMethod") == "ctc"]
        for w in ws[:n_each]:
            out.append({"group": label, "seg": [s["start"], s["end"]], "char": w["text"],
                        "start": w["start"], "end": w["end"],
                        "confidence": w.get("confidence")})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", required=True)
    ap.add_argument("--segments", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs/verification/round94"))
    ap.add_argument("--n", type=int, default=40)
    args = ap.parse_args()
    data = json.loads(Path(args.segments).read_text(encoding="utf-8"))
    segs = data["segments"]
    rows = pick(segs, args.n)
    w = wave.open(args.wav, "rb")
    sr = w.getframerate()
    raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    w.close()
    table = []
    for r in rows:
        a = int(max(0, r["start"] - 0.08) * sr)
        b = int(r["start"] * sr)
        c = int(r["start"] * sr)
        d = int(min(len(raw) / sr, r["end"]) * sr)
        pre = rms_db(raw[a:b]) if b > a else -120.0
        cur = rms_db(raw[c:d]) if d > c else -120.0
        table.append({**r, "rmsDB": cur, "preRmsDB": pre,
                      "onsetLike": bool(cur > -45 and (pre < -45 or cur - pre >= 6))})
    voiced = [t for t in table if t["rmsDB"] > -45]
    lines = ["# 第 94 轮逐字抽查（机器对拍，不是人耳标注）", "",
             f"素材：`{Path(args.segments).name}`　总字数 {len(table)}　"
             f"落在有声区间的字 {len(voiced)}（{round(100 * len(voiced) / max(1, len(table)), 1)}%）", "",
             "| # | 组 | 字 | 对齐起 | 对齐止 | 置信度 | 字内 RMS dBFS | 字前 80ms dBFS | 起音像 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for i, t in enumerate(table, 1):
        lines.append(f"| {i} | {t['group']} | {t['char']} | {t['start']:.2f} | {t['end']:.2f} | "
                     f"{'' if t['confidence'] is None else round(t['confidence'], 2)} | {t['rmsDB']} | "
                     f"{t['preRmsDB']} | {'是' if t['onsetLike'] else '否'} |")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "spotcheck_120.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "spotcheck_120.json").write_text(json.dumps(
        {"total": len(table), "voiced": len(voiced), "rows": table},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"rows={len(table)} voiced={len(voiced)} "
          f"voicedRatio={round(len(voiced) / max(1, len(table)), 3)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
