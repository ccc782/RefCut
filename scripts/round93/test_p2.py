#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮 P2：解码 / OpenCL 跟踪 / 声纹的后端复核（只有实测更快才迁移）。"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import gpu, track  # noqa: E402

V60 = r"C:\RefCutTest\v60.mp4"
CLIP = r"C:\RefCutTest\clip_talk_4min.mp4"


def main():
    out = {}
    out["decode_stream"] = gpu.decode_decision(V60, "stream")
    out["decode_seek"] = gpu.decode_decision(V60, "seek")

    box = [200, 120, 360, 360]
    os.environ.pop("REFCUT_TRACK_OCL", None)
    t0 = time.perf_counter()
    a = track.track_box(CLIP, box, t0=60.0, t1=65.0, sample_fps=10)
    out["track_cpu"] = {"seconds": round(time.perf_counter() - t0, 3),
                        "frames": len(a.get("points") or []),
                        "ok": bool(a.get("ok")),
                        "device": a.get("device") or a.get("mode") or "cpu"}

    os.environ["REFCUT_TRACK_OCL"] = "1"
    t0 = time.perf_counter()
    b = track.track_box(CLIP, box, t0=60.0, t1=65.0, sample_fps=10)
    out["track_ocl"] = {"seconds": round(time.perf_counter() - t0, 3),
                        "frames": len(b.get("points") or []),
                        "ok": bool(b.get("ok")),
                        "device": b.get("device") or b.get("mode") or ""}
    os.environ.pop("REFCUT_TRACK_OCL", None)

    out["opencv"] = gpu.detect()["cuda"].get("opencv")
    out["hwaccels"] = gpu.detect()["ffmpeg"]["hwaccels"]
    (ROOT / "docs/verification/round93/p2_backend.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
