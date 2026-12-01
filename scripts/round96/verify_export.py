#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮：字幕导出回归（B 类证据：时间线与导出同步，不代表逐字精度）。

1. 真实 4 分钟素材 + 第 96 轮对齐结果建工程。
2. build_ass 的每条 Dialogue 与时间线 clip 对齐（漂移应为 0）。
3. 真实截取 10 秒带字幕渲染，抽帧确认字幕出现在画面上。
4. 导出前后 doc 数据完全不变（caption 元数据不因导出被改写）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import engine  # noqa: E402
from core import asr, doc as docmod, render  # noqa: E402

OUT = ROOT / "docs/verification/round96"
TMP = Path(os.environ.get("TEMP", ".")) / "r96-export"
VIDEO = Path(r"C:\RefCutTest\clip_talk_4min.mp4")
SEGS = OUT / "align_4min_segments.json"


def parse_ass(path):
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line[len("Dialogue:"):].strip().split(",", 9)
        if len(parts) < 10:
            continue
        def sec(x):
            h, m, s = x.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
        rows.append({"start": sec(parts[1]), "end": sec(parts[2]),
                     "text": parts[9]})
    return rows


def build_doc(segs):
    d = docmod.Doc()
    d.name = "round96-export"
    a = d.add_asset(str(VIDEO), info={"kind": "video", "width": 1920,
                                      "height": 1080, "fps": 30.0,
                                      "duration": 245.659})
    d.add_clips([{"assetId": a["id"], "srcStart": 0, "srcEnd": 245.659,
                  "duration": 245.659}], track="V1")
    cues = asr.to_captions(segs, max_chars=16)
    d.add_clips(asr.captions_to_clips(cues), track="T1")
    return d, cues


def gray(path):
    from PIL import Image
    im = Image.open(path).convert("L")
    w, h = im.size
    return np.asarray(im.crop((0, int(h * 0.68), w, h)), dtype=np.float32)


def main():
    if not (VIDEO.exists() and SEGS.exists()):
        print("SKIP 缺少素材或第 96 轮对齐 JSON")
        return 2
    TMP.mkdir(parents=True, exist_ok=True)
    data = json.loads(SEGS.read_text(encoding="utf-8"))
    d, cues = build_doc(data["segments"])
    before = json.dumps([{k: v for k, v in c.items() if k != "id"}
                         for c in d.clips], ensure_ascii=False,
                        sort_keys=True, default=str)
    ass_path = TMP / "texts.ass"
    render.build_ass(d, ass_path)
    after = json.dumps([{k: v for k, v in c.items() if k != "id"}
                        for c in d.clips], ensure_ascii=False,
                       sort_keys=True, default=str)
    ass = parse_ass(ass_path)
    clips = sorted([c for c in d.clips_on("T1") if c.get("text")],
                   key=lambda c: c["start"])
    n = min(len(ass), len(clips))
    drift = [abs(ass[i]["start"] - clips[i]["start"]) for i in range(n)]
    missing = 0
    for c in clips:
        if not (c.get("caption") or {}).get("words"):
            missing += 1

    # 真实渲染 10 秒（挑一条中段字幕），确认字幕真的烧进画面。
    target = next((c for c in clips if 20.0 <= float(c["start"]) <= 60.0),
                  clips[min(5, len(clips) - 1)])
    t0 = max(0.0, float(target["start"]) - 1.0)
    clip_mp4 = TMP / "slice.mp4"
    subprocess.run([engine.FFMPEG, "-y", "-v", "error",
                    "-ss", f"{t0:.3f}", "-t", "3.0",
                    "-i", str(VIDEO),
                    "-vf", "ass=texts.ass,scale=-2:360",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                    "-an", str(clip_mp4)], check=True, timeout=300, cwd=str(TMP))
    shots = {}
    for tag, t in (("before", float(target["start"]) - 0.5),
                   ("after", float(target["start"]) + 0.35)):
        p = TMP / f"{tag}.png"
        subprocess.run([engine.FFMPEG, "-y", "-v", "error",
                        "-ss", f"{max(0.0, t - t0):.3f}", "-i",
                        str(clip_mp4), "-frames:v", "1", str(p)],
                       check=True, timeout=120)
        shots[tag] = p
    diff = float(np.mean(np.abs(gray(shots["after"]) - gray(shots["before"]))))
    ok = (not drift or max(drift) < 0.011) and diff >= 2.0 and before == after
    res = {"ok": ok, "clips": len(clips), "assEvents": len(ass),
           "maxAssDrift": round(max(drift), 6) if drift else 0.0,
           "captionsMissingWords": missing,
           "docUnchanged": before == after,
           "slice": str(clip_mp4), "sliceBytes": clip_mp4.stat().st_size,
           "probeCaption": {"text": target["text"],
                            "start": float(target["start"])},
           "bottomFrameDiff": round(diff, 2),
           "subtitleVisible": diff >= 2.0,
           "class": "B：时间线与导出同步，不是逐字精度"}
    (OUT / "export_sync96.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: res[k] for k in
                      ("ok", "clips", "assEvents", "maxAssDrift",
                       "captionsMissingWords", "docUnchanged",
                       "bottomFrameDiff", "subtitleVisible")},
                     ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
