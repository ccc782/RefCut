#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自检
====

不打开界面，直接跑引擎，验证三件事：

1. ffmpeg 能不能用
2. 参考视频能不能分析出节奏
3. 能不能生成时间线、导出 mp4

用法：
    python selftest.py --ref "D:/参考.mp4" --src "D:/素材.mp4"
    python selftest.py --ref ... --src ... --out "D:/试一下.mp4"
"""

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import engine


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--mode", default="pace", choices=["pace", "edl"])
    args = ap.parse_args()

    t0 = time.time()

    def step(msg):
        print(f"[{time.time() - t0:6.1f}s] {msg}", flush=True)

    ok, msg = engine.check_tools()
    step(f"ffmpeg: {'OK' if ok else 'MISSING'}")
    if not ok:
        print(msg)
        return 1

    step("分析参考视频……")
    ref = engine.analyze_reference(args.ref)
    s = ref["stats"]
    step(f"  {ref['duration']:.1f}s  {ref['width']}x{ref['height']}  "
         f"{s['cutCount']} 刀  中位 {s['medianShot']}s  硬切 {s['hardCutRatio']}")
    print(json.dumps(s, ensure_ascii=False, indent=1))

    step("分析素材……")
    src = engine.analyze_source(args.src)
    st = src["stats"]
    step(f"  {src['duration']:.1f}s  {src['width']}x{src['height']}  "
         f"{st['regionCount']} 段人声  说话 {st['speechSeconds']}s")

    if args.mode == "edl":
        step("一比一还原（成片→原片对齐）……")
        import match
        tl = match.build_edl(args.ref, args.src, step)
        if tl.get("ok"):
            tl.update({"fps": src["fps"], "width": src["width"],
                       "height": src["height"], "hasAudio": src.get("hasAudio", True)})
    else:
        step("生成时间线……")
        tl = engine.plan_timeline(ref, src)

    if not tl.get("ok"):
        print("失败：" + tl.get("error", "未知"))
        return 1

    step(f"  时间线 {len(tl['clips'])} 段，共 {tl['duration']:.1f}s")
    for c in tl["clips"][:12]:
        print(f"    {c['start']:7.2f} +{c['duration']:5.2f}  ← 原片 {c['srcStart']:7.2f}")

    if args.out:
        step("导出……")
        engine.render_timeline(tl, args.out)
        size = Path(args.out).stat().st_size / 1024 / 1024
        step(f"  完成 {args.out}  {size:.1f} MB")

    step("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
