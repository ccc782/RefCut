#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮并发验收：Whisper medium GPU 转写 + AMF 导出同时执行。"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, gpu  # noqa: E402

CLIP = r"C:\RefCutTest\clip_talk_4min.mp4"
OUT = Path(r"C:\RefCutTest\concurrent_export.mp4")


def main():
    res = {}
    def run_asr():
        t0 = time.perf_counter()
        res["asr"] = asr.transcribe(CLIP, force=True)
        res["asrWall"] = round(time.perf_counter() - t0, 2)
    th = threading.Thread(target=run_asr)
    th.start()
    time.sleep(8)  # 让模型先加载并开始推理

    args, codec, why = gpu.video_encode_args(crf=23, preset="speed")
    cmd = [str(ROOT / "app/bin/ffmpeg.exe"), "-y", "-v", "error",
           "-ss", "0", "-t", "20", "-i", CLIP,
           "-an"] + args + [str(OUT)]
    t0 = time.perf_counter()
    p = subprocess.run(cmd, capture_output=True)
    enc_s = time.perf_counter() - t0
    th.join(timeout=300)

    row = {
        "ok": bool(res.get("asr", {}).get("ok")) and p.returncode == 0,
        "asrOk": bool(res.get("asr", {}).get("ok")),
        "asrSeconds": res.get("asrWall"),
        "asrSegments": len(res.get("asr", {}).get("segments") or []),
        "asrVramPeakMB": res.get("asr", {}).get("vramPeakMB"),
        "encodeCodec": codec,
        "encodeSeconds": round(enc_s, 3),
        "encodeReturn": p.returncode,
        "encodeBytes": OUT.stat().st_size if OUT.exists() else 0,
        "encodeReason": why,
        "encoderError": (p.stderr or b"").decode("utf-8", "replace")[-300:],
    }
    print(json.dumps(row, ensure_ascii=False, indent=1))
    (ROOT / "docs/verification/round93/concurrent_test.json").write_text(
        json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if row["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
