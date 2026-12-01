# -*- coding: utf-8 -*-
"""第98轮 · 生成慢放试听副本（不修改原始切片）。

用 asetrate 重采样实现减速：时长精确 x(1/speed)，没有 atempo 的时长漂移。
代价是音调降低，但字边界更清楚，适合人工标时间。

用法：
  python -X utf8 scripts/round98/make_slow.py --speed 0.5 --out <目录>
"""
import argparse
import subprocess
from pathlib import Path

SLICES = Path("docs/verification/round98/slices")
PAIRS = [("g6_CTC_failed.wav", "1_g6_CTC_failed"),
         ("g1_正常语速.wav", "2_g1_正常语速"),
         ("g3_段内长停顿.wav", "3_g3_段内长停顿"),
         ("g2_快速语速.wav", "4_g2_快速语速"),
         ("g5_CTC_partial.wav", "5_g5_CTC_partial"),
         ("g4_数字英文.wav", "6_g4_数字英文")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speed", type=float, default=0.5, help="0.5 = 半速（时长 x2）")
    ap.add_argument("--out", default="docs/verification/round98/slow")
    a = ap.parse_args()
    if not (0.2 <= a.speed <= 0.9):
        raise SystemExit("speed 需在 0.2~0.9 之间（越小越慢）")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rate = int(round(16000 * a.speed))
    for src, stem in PAIRS:
        dst = out / ("%s_%gx.wav" % (stem, a.speed))
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(SLICES / src),
                        "-af", "asetrate=%d,aresample=16000" % rate,
                        "-ar", "16000", "-ac", "1", str(dst)], check=True)
        print("wrote", dst)


if __name__ == "__main__":
    main()