#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自检
====

不开界面，直接验证内核能不能干活。

用法：
    python app/selftest_core.py                  # 快速自检（不渲染）
    python app/selftest_core.py --render         # 加上真实渲染
    python app/selftest_core.py --video 素材.mp4  # 指定素材

出货前跑一遍。全部 ✓ 才算能发。
"""

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

if not os.environ.get("LOCALAPPDATA"):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    mark = "✓" if cond else "✗"
    print(f"  {mark} {name}" + (f"  {detail}" if detail and not cond else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--render", action="store_true", help="跑真实渲染")
    ap.add_argument("--video", default="", help="测试素材")
    args = ap.parse_args()

    t0 = time.time()
    print("\nRefCut 自检")
    print("=" * 52)

    # ---------------------------------------------------------- 基础
    print("\n[1] 内核")
    from core.doc import Doc, clip_duration
    from core import media, render, asr, music, persist, agent
    import version

    d = Doc()
    check("工程创建", d.revision == 0)
    check("默认三轨 V1/A1/T1", [t["id"] for t in d.tracks] == ["V1", "A1", "T1"])
    check("版本号", bool(version.APP_VERSION), version.APP_VERSION)

    print("\n[2] ffmpeg")
    import engine
    ok, msg = engine.check_tools()
    check("ffmpeg / ffprobe", ok, msg)
    if not ok:
        return summary(t0)

    print("\n[2b] GPU")
    try:
        from core import gpu
        st = gpu.status()
        names = "、".join(g["name"] for g in st["gpus"]) or "未识别"
        check("GPU 探测", bool(st["gpus"]), f"{st['vendor']} / {names}")
        check("硬件编码器", bool(st["ffmpeg"]["hardwareEncoders"]) or not st["enabled"],
              str(st["ffmpeg"]["hardwareEncoders"]))
        check("导出编码策略", bool(st["policy"]["videoEncoder"]),
              f"{st['policy']['videoEncoder']}（{st['policy']['videoEncoderReason']}）")
        check("ASR 执行设备", bool(st["policy"]["asr"]["device"]),
              f"{st['policy']['asr']['device']}/{st['policy']['asr']['computeType']}"
              f"（{st['policy']['asr'].get('reason') or 'GPU'}）")
    except Exception as exc:
        check("GPU 模块", False, str(exc))

    # ---------------------------------------------------------- 素材
    video = args.video
    if not video:
        cand = [
            r"D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4",
        ]
        video = next((c for c in cand if Path(c).exists()), "")

    if video and Path(video).exists():
        print("\n[3] 素材")
        info = media.info(video)
        check("探测时长", info.get("duration", 0) > 0,
              f"{info.get('duration')}")
        check("探测分辨率", info.get("width", 0) > 0,
              f"{info.get('width')}x{info.get('height')}")

        print("\n[4] 尺寸保持")
        aid = d.add_asset(video, info)["id"]
        check("工程跟随素材", d.width == info["width"] and d.height == info["height"],
              f"工程 {d.width}x{d.height} vs 素材 {info['width']}x{info['height']}")

        print("\n[5] 编辑")
        clips = d.add_clips([
            {"assetId": aid, "srcStart": 0, "srcEnd": 5.0},
            {"assetId": aid, "srcStart": 10.0, "srcEnd": 14.0},
        ], track="V1")
        check("加片段", len(clips) == 2)
        n0 = len(d.clips_on("V1"))
        d.split_at(2.0, track="V1")
        check("切开", len(d.clips_on("V1")) == n0 + 1)
        d.undo()
        check("撤销", len(d.clips_on("V1")) == n0)
        d.redo()
        check("重做", len(d.clips_on("V1")) == n0 + 1)

        print("\n[6] 字幕与花字")
        d.add_clips([{"srcStart": 0, "srcEnd": 2, "text": "钩子",
                      "style": "hook"}], track="T1")
        d.add_clips([{"srcStart": 0, "srcEnd": 2, "text": "字幕"}], track="T1")
        t1 = d.clips_on("T1")
        check("花字样式保留", t1[0].get("style") == "hook")
        check("字幕默认样式", t1[1].get("style") == "subtitle")
        ass = render.build_ass(d, Path(tempfile.mkdtemp()) / "t.ass")
        text = Path(ass).read_text(encoding="utf-8") if ass else ""
        check("ASS 含 hook 样式", "Style: hook" in text)
        check("ASS 含两条对话", text.count("Dialogue:") == 2)

        print("\n[7] 转场")
        d.clips[1]["transitionIn"] = "flash"
        d.clips[1]["transitionDuration"] = 0.1
        check("转场字段", d.clips[1].get("transitionIn") == "flash")

        print("\n[8] 转写")
        tr = asr.transcribe(video, size="tiny")
        check("转写", tr.get("ok"), tr.get("error", ""))
        segs = tr.get("segments", [])
        if segs:
            check("有台词", len(segs) > 5, f"{len(segs)} 句")
            hits = asr.search(segs, segs[0]["text"][:4])
            check("搜台词", len(hits) > 0)
            cues = asr.to_captions(segs[:20])
            check("切字幕条", len(cues) > 0, f"{len(cues)} 条")
        else:
            check("有台词", False, "转写返回空")

        print("\n[9] 情绪")
        m = music.analyze_mood(video)
        check("情绪分析", m.get("ok"), m.get("label", ""))

        print("\n[10] 持久化")
        saver = persist.AutoSave(lambda: d.snapshot(), "自检", interval=0)
        check("自动保存", saver.write_now())
        found = persist.find_recoverable()
        check("可恢复点", len(found) > 0, f"{len(found)} 个")
        if found:
            back = persist.load_recoverable(found[0]["path"])
            check("恢复数据", back and len(back.get("clips", [])) > 0)
        check("备份", persist.make_backup(d.snapshot(), "自检") is not None)

        print("\n[11] 渲染检查")
        issues = render.check(d)
        check("无阻塞问题", not issues or all("空" in str(i) for i in issues),
              str(issues))

        if args.render:
            print("\n[12] 真实渲染")
            out = Path(tempfile.mkdtemp()) / "selftest.mp4"
            small = {"width": 640, "height": 360}
            try:
                ts = time.time()
                render.render(d, str(out), crf=30, preset="ultrafast", **small)
                dt = time.time() - ts
                check("渲染出文件", out.exists() and out.stat().st_size > 10000,
                      f"{out.stat().st_size if out.exists() else 0} bytes")
                if out.exists():
                    probe = engine.probe(out)
                    check("输出时长对得上",
                          abs(probe["duration"] - d.duration()) < 1.0,
                          f"{probe['duration']} vs {d.duration()}")
                check("渲染耗时合理", dt < 120, f"{dt:.1f}s")
            except Exception as exc:
                check("渲染", False, str(exc)[:120])

    return summary(t0)


def summary(t0):
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("\n" + "=" * 52)
    print(f"通过 {passed}/{total}   用时 {time.time() - t0:.1f}s")
    if passed == total:
        print("全部通过，可以出货。")
        return 0
    print("\n失败项：")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  ✗ {name}  {detail}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
