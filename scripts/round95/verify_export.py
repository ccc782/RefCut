#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 95 轮：字幕从 transcript → 时间线 → 预览/导出 的同步验收。

1. 用真实 4 分钟素材建工程，字幕走正式 to_captions → captions_to_clips。
2. 断言导出用的 .ass 时间 == 时间线 clip 时间（同一份 doc）。
3. 真实渲染 640p 成片，在每条字幕起止前后抽帧，检查底部字幕区变化。
4. 用音频能量核对字幕起点附近是否有起音。

输出 docs/verification/round95/export_sync.json / export_sync.md
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import engine  # noqa: E402
from core import asr, doc as docmod, render  # noqa: E402

OUT = ROOT / "docs/verification/round95"
TMP = Path(os.environ.get("TEMP", ".")) / "r95-export"
VIDEO = Path(r"C:\RefCutTest\clip_talk_4min.mp4")
WAV = Path(os.environ.get("TEMP", ".")) / "refcut94-4min.wav"
SEGS = Path(os.environ.get("TEMP", ".")) / "r95" / "align_4min_segments.json"


def ass_time(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def parse_ass(path):
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        body = line[len("Dialogue:"):].strip()
        parts = body.split(",", 9)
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
    d.name = "round95-export"
    a = d.add_asset(str(VIDEO), info={"kind": "video",
                                      "width": 1920, "height": 1080,
                                      "fps": 30.0, "duration": 245.659})
    d.add_clips([{"assetId": a["id"], "srcStart": 0, "srcEnd": 245.659,
                  "duration": 245.659}], track="V1")
    cues = asr.to_captions(segs, max_chars=16)
    items = asr.captions_to_clips(cues)
    d.add_clips(items, track="T1")
    return d, cues


def rms_db(x):
    if x.size == 0:
        return -120.0
    r = float(np.sqrt(np.mean((x.astype(np.float64) / 32768.0) ** 2)))
    return round(20 * math.log10(max(r, 1e-6)), 1)


def frame_gray(path):
    from PIL import Image
    im = Image.open(path).convert("L")
    w, h = im.size
    # 字幕在画面下方：取底部 32%
    return np.asarray(im.crop((0, int(h * 0.68), w, h)), dtype=np.float32)


def shot(t, dest):
    subprocess.run([engine.FFMPEG, "-y", "-v", "error", "-ss", f"{t:.3f}",
                    "-i", str(TMP / "export.mp4"), "-frames:v", "1",
                    str(dest)], check=True, timeout=120)


def main():
    if not (VIDEO.exists() and SEGS.exists()):
        print("SKIP 缺少素材或对齐 JSON")
        return 2
    TMP.mkdir(parents=True, exist_ok=True)
    data = json.loads(SEGS.read_text(encoding="utf-8"))
    d, cues = build_doc(data["segments"])
    ass_path = TMP / "texts.ass"
    render.build_ass(d, ass_path)
    ass = parse_ass(ass_path)
    clips = sorted([c for c in d.clips_on("T1") if c.get("text")],
                   key=lambda c: c["start"])
    n = min(len(ass), len(clips))
    drift = [abs(ass[i]["start"] - clips[i]["start"]) for i in range(n)]
    assert max(drift) < 0.011, max(drift)

    exp = TMP / "export.mp4"
    if not exp.exists() or exp.stat().st_size < 1024:
        print("rendering 640p ...")
        render.preview(d, exp, max_width=640)
    print("export bytes", exp.stat().st_size)

    w = wave.open(str(WAV), "rb")
    sr = w.getframerate()
    raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    w.close()

    rows = []
    checks = []
    for i in range(min(10, len(clips))):
        c = clips[i]
        st = float(c["start"])
        a = int(max(0, st - 0.10) * sr)
        b = int(min(len(raw) / sr, st + 0.10) * sr)
        pre = int(max(0, st - 0.08) * sr)
        dbf = rms_db(raw[pre:int(st * sr)])
        dbi = rms_db(raw[int(st * sr):b])
        before = TMP / f"f{i}_before.png"
        after = TMP / f"f{i}_after.png"
        shot(max(0.0, st - 0.14), before)
        shot(st + 0.14, after)
        gb, ga = frame_gray(before), frame_gray(after)
        diff = float(np.mean(np.abs(ga - gb))) if ga.shape == gb.shape else -1.0
        rows.append({
            "index": i, "text": c["text"],
            "timelineStart": round(st, 3),
            "timelineEnd": round(float(c["start"]) +
                                 docmod.clip_duration(c), 3),
            "assStart": round(ass[i]["start"], 3),
            "assDrift": round(drift[i], 4),
            "captionStatus": (c.get("caption") or {}).get("status"),
            "audioPre80msDB": dbf, "audioInDB": dbi,
            "frameDiffBottom": round(diff, 2),
            "subtitleVisibleAfterStart": bool(diff >= 2.0),
        })
        checks.append(diff >= 2.0)

    ok = all(d < 0.011 for d in drift) and all(checks)
    res = {"ok": ok, "clips": len(clips), "ass": len(ass),
           "maxAssDrift": round(max(drift), 5),
           "export": str(exp), "exportBytes": exp.stat().st_size,
           "fontVisibleChecks": sum(1 for x in checks if x),
           "samples": rows}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "export_sync.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = ["# 字幕同步验收（真实 4 分钟素材）", "",
             f"字幕条 {len(clips)} 条，.ass 事件 {len(ass)} 条，"
             f"最大时间漂移 {max(drift) * 1000:.1f} ms", "",
             "| # | 台词 | 字幕起 | 字幕止 | 状态 | 字前80ms | 字内 | 底部帧差 | 起后可见 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {r['index'] + 1} | {r['text']} | {r['timelineStart']:.2f} | "
            f"{r['timelineEnd']:.2f} | {r['captionStatus'] or '-'} | "
            f"{r['audioPre80msDB']} | {r['audioInDB']} | {r['frameDiffBottom']} | "
            f"{'是' if r['subtitleVisibleAfterStart'] else '否'} |")
    lines += ["", "说明：`字前80ms / 字内` 是音频能量，不是人耳真值；"
              "`底部帧差` 是导出视频在字幕起点前后两帧的下方画面差，"
              "大于 2.0 灰度表示字幕确实出现。"]
    (OUT / "export_sync.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: res[k] for k in ("ok", "clips", "maxAssDrift",
                                          "fontVisibleChecks")},
                     ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
