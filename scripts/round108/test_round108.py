# -*- coding: utf-8 -*-
"""第108轮单元/回归测试：逐片段输入、时间基准、overlay 偏移、长图、奇尺寸。

不跑 60 分钟真实导出（那是 scripts/round108/run_export_memory.ps1 的活），
这里用真实 ffmpeg 生成的小素材验证滤镜图本身能被解析、时间不被改动。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core.doc import Doc, clip_duration  # noqa: E402
from core import render  # noqa: E402
import engine  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="refcut108-"))
RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:200] if detail else ""), flush=True)
    return bool(cond)


def run(cmd, timeout=120):
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def make_video(path, seconds=8, size="320x180", sar=None):
    vf = ["-vf", f"setsar={sar}"] if sar else []
    p = run([engine.FFMPEG, "-y", "-v", "error",
             "-f", "lavfi", "-i",
             f"testsrc2=size={size}:rate=30:duration={seconds}",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
             *vf, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(path)])
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[:500])
    return str(path)


def base_doc(video, width=320, height=180, fps=30):
    d = Doc()
    d.name = "round108"
    d.width, d.height, d.fps = width, height, fps
    d.add_asset(video, {"duration": 8.0, "width": width, "height": height,
                        "fps": fps, "hasAudio": True, "kind": "video"})
    if not d.track("V2"):
        d.tracks.append({"id": "V2", "kind": "video", "name": "V2"})
    return d


def build(doc):
    vmap, amap, inputs = render._inputs_per_clip(doc)
    graph, vlab, alab = render.build_filter(doc, vmap, amap)
    return vmap, amap, inputs, graph, vlab, alab


def ffmpeg_graph_ok(inputs, graph, vlab, alab, out_png):
    p = run([engine.FFMPEG, "-y", "-v", "error", *inputs,
             "-filter_complex", graph, "-map", f"[{vlab}]",
             "-frames:v", "1", str(out_png),
             "-map", f"[{alab}]",
             "-f", "null", "-"])
    return p.returncode, p.stderr.decode("utf-8", "replace")[:400]


def test_per_clip_inputs():
    video = make_video(TMP / "a.mp4")
    d = base_doc(video)
    d.add_clips([{"assetId": "a1", "srcStart": 0.0, "srcEnd": 2.0},
                 {"assetId": "a1", "srcStart": 2.0, "srcEnd": 4.0},
                 {"assetId": "a1", "srcStart": 4.0, "srcEnd": 6.0}], "V1")
    vmap, amap, inputs, graph, vlab, alab = build(d)
    check("V1 每段一条独立输入", len(vmap) == 3, list(vmap))
    check("每条输入都带 -ss/-t",
          inputs.count("-ss") == len(vmap) + len(amap)
          and inputs.count("-t") == len(vmap) + len(amap),
          (inputs.count("-ss"), inputs.count("-t"), len(vmap), len(amap)))
    check("V1 连续铺满时不再铺黑底", "[bg]" not in graph, graph[:120])
    check("不再用 setpts=PTS+ 推时间", "setpts=PTS+" not in graph)
    check("输入按源区间 seek", inputs[:6] ==
          ["-ss", "0.000", "-t", "2.000", "-i", video], inputs[:6])
    check("输出视频标签存在", bool(vlab) and f"[{vlab}]" in graph, vlab)
    check("音频标签存在", bool(alab) and f"[{alab}]" in graph, alab)
    check("音频归零时间基准", "asetpts=PTS-STARTPTS" in graph)
    return d, video


def test_overlay_offset():
    video = make_video(TMP / "b.mp4")
    d = base_doc(video)
    d.add_clips([{"assetId": "a1", "srcStart": 0.0, "srcEnd": 7.0}], "V1")
    d.add_clips([{"assetId": "a1", "srcStart": 1.0, "srcEnd": 3.0,
                  "start": 2.0, "scale": 1.12}], "V2")
    d.add_clips([{"assetId": "a1", "srcStart": 4.0, "srcEnd": 6.0,
                  "start": 5.0, "scale": 1.12}], "V2")
    vmap, amap, inputs, graph, vlab, alab = build(d)
    check("两段推拉各一条输入", len([k for k in vmap]) == 3, list(vmap))
    check("推拉用 tpad 补前置透明帧",
          graph.count("tpad=start_duration=") == 2
          and "tpad=start_duration=2.000" in graph
          and "tpad=start_duration=5.000" in graph,
          graph.count("tpad=start_duration="))
    check("overlay 窗口按时间线起点", "between(t,2.000,4.000)" in graph
          and "between(t,5.000,7.000)" in graph)
    check("推拉层不再推 PTS", "setpts=PTS+" not in graph)
    check("推拉居中裁切（负偏移）", "crop=320:180:19:10" in graph, graph[:0])
    return d


def test_gap_needs_bg():
    video = make_video(TMP / "c.mp4")
    d = base_doc(video)
    # V1 是主轨，_resolve 会强制从 0 铺满；用空 V1 + V2 起点 1.0 验证黑底。
    d.add_clips([{"assetId": "a1", "srcStart": 0.0, "srcEnd": 2.0,
                  "start": 1.0}], "V2")
    vmap, amap, inputs, graph, vlab, alab = build(d)
    check("V1 不从 0 开始时铺黑底", "[bg]" in graph)
    check("空隙段用 tpad 放到 1.0s", "tpad=start_duration=1.000" in graph)
    check("黑底只生成一次", graph.count("color=c=black") == 1,
          graph.count("color=c=black"))


def test_odd_size_chain():
    video = make_video(TMP / "d.mp4", seconds=2, size="1920x1080",
                       sar="1612/1611")
    d = base_doc(video, width=717, height=403)
    d.add_clips([{"assetId": "a1", "srcStart": 0.0, "srcEnd": 1.0}], "V1")
    vmap, amap, inputs, graph, vlab, alab = build(d)
    check("奇尺寸先 setsar=1 再 pad", "setsar=1,pad=" in graph)
    check("pad 目标比输入大 2px", "pad=718:404:" in graph or "pad=716:402:" in graph,
          graph[:200])
    code, err = ffmpeg_graph_ok(inputs, graph, vlab, alab, TMP / "odd.png")
    check("奇尺寸滤镜图被 ffmpeg 接受", code == 0 and (TMP / "odd.png").exists(),
          {"exit": code, "err": err})


def test_caption_time():
    video = make_video(TMP / "e.mp4")
    d = base_doc(video)
    d.add_clips([{"assetId": "a1", "srcStart": 0.0, "srcEnd": 6.0}], "V1")
    d.add_clips([{"text": "测试花字", "start": 3.0, "duration": 2.0,
                  "style": "subtitle"}], "T1")
    ass = render.build_ass(d, TMP / "cap.ass")
    text = Path(ass).read_text(encoding="utf-8")
    check("花字写入 ASS 起点 3s", "Dialogue: 0,0:00:03.00,0:00:05.00" in text,
          [ln for ln in text.splitlines() if ln.startswith("Dialogue")][:1])
    check("ASS 文字内容保留", "测试花字" in text)
    vmap, amap, inputs, graph, vlab, alab = build(d)
    graph2, v2, a2 = render.build_filter(d, vmap, amap, ass_path=ass)
    check("字幕轨进入滤镜图", "subtitles=" in graph2 and "[vsub]" in graph2)


def test_long_timeline():
    video = make_video(TMP / "f.mp4")
    d = base_doc(video)
    items = []
    for i in range(20):
        items.append({"assetId": "a1", "srcStart": i * 0.4,
                      "srcEnd": (i + 1) * 0.4})
    d.add_clips(items, "V1")
    vmap, amap, inputs, graph, vlab, alab = build(d)
    check("20 段各一条输入", len(vmap) == 20, len(vmap))
    check("长图不推 PTS", "setpts=PTS+" not in graph)
    check("长图仍从 0 铺满，不铺黑底", "[bg]" not in graph)
    code, err = ffmpeg_graph_ok(inputs, graph, vlab, alab, TMP / "long.png")
    check("20 段长图被 ffmpeg 接受", code == 0, {"exit": code, "err": err})


def test_duration_unchanged():
    video = make_video(TMP / "g.mp4")
    d = base_doc(video)
    d.add_clips([{"assetId": "a1", "srcStart": 0.0, "srcEnd": 2.0},
                 {"assetId": "a1", "srcStart": 2.0, "srcEnd": 4.0}], "V1")
    before = d.duration()
    build(d)
    check("构建滤镜图不改时间线时长", abs(d.duration() - before) < 1e-6,
          (before, d.duration()))


def test_real_projects():
    cases = [
        (r"C:\RefCutTest\refcut108-4min-final\round105-r108-4min-final.refcut",
         4, 1, 3, 109.499, 30),
        (r"C:\RefCutTest\refcut108-60min-final2\round105-r108-60min-final2.refcut",
         16, 7, 14, 323.133, 50),
    ]
    for path, v1n, v2n, t1n, dur, fps in cases:
        p = Path(path)
        if not p.exists():
            check("真实工程回归（缺失跳过）%s" % p.name, True, "SKIP missing")
            continue
        d = Doc.from_file(p)
        vmap, amap, inputs, graph, vlab, alab = build(d)
        check("真实工程 V1/V2 数量 %s" % p.name,
              (len(d.clips_on("V1")), len(d.clips_on("V2")))
              == (v1n, v2n),
              (len(d.clips_on("V1")), len(d.clips_on("V2"))))
        check("真实工程 T1 数量 %s" % p.name, len(d.clips_on("T1")) == t1n,
              len(d.clips_on("T1")))
        check("真实工程时长不变 %s" % p.name, abs(d.duration() - dur) < 0.01,
              (d.duration(), dur))
        check("真实工程帧率不变 %s" % p.name, abs(d.fps - fps) < 0.01,
              (d.fps, fps))
        check("真实工程逐段输入数 %s" % p.name,
              len(vmap) == v1n + v2n, (len(vmap), v1n + v2n))
        check("真实工程无 setpts=PTS+ %s" % p.name,
              "setpts=PTS+" not in graph)
        v2 = d.clips_on("V2")
        groups = 0
        prev_end = None
        for c in v2:
            if prev_end is None or abs(float(c["start"]) - prev_end) > 0.02:
                groups += 1
            prev_end = float(c["start"]) + clip_duration(c)
        check("真实工程 V2 全用 tpad %s" % p.name,
              graph.count("tpad=start_duration=") == groups,
              (graph.count("tpad=start_duration="), groups, v2n))
        check("真实工程 V1 铺满不铺黑底 %s" % p.name, "[bg]" not in graph)


def main():
    test_per_clip_inputs()
    test_overlay_offset()
    test_gap_needs_bg()
    test_odd_size_chain()
    test_caption_time()
    test_long_timeline()
    test_duration_unchanged()
    test_real_projects()
    ok = sum(1 for r in RES if r["ok"])
    print("\n%d/%d PASS" % (ok, len(RES)))
    out = ROOT / "docs" / "verification" / "round108" / "test-round108.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"total": len(RES), "pass": ok,
                               "results": RES}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    return 0 if ok == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
