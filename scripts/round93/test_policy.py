#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮默认策略 / 用户偏好 / 模型校验缓存验收。"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, models  # noqa: E402

CLIP = r"C:\RefCutTest\clip_talk_4min.mp4"
USER = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut"
SETTING = USER / "AsrModel.txt"


def main():
    out = {}
    t0 = time.perf_counter()
    out["medium_ensure"] = models.ensure("whisper-gpu-medium")
    out["medium_ensure_seconds"] = round(time.perf_counter() - t0, 3)
    t0 = time.perf_counter()
    v = models.verify_cached("whisper-gpu-medium")
    out["medium_verify_cached"] = {k: v.get(k) for k in ("ok", "cached", "error")}
    out["medium_verify_seconds"] = round(time.perf_counter() - t0, 4)
    out["small_ensure"] = models.ensure("whisper-gpu-small")

    out["plan"] = asr.auto_gpu_plan()
    r_auto = asr.transcribe(CLIP)
    out["auto_default"] = {"engine": r_auto.get("engine"),
                           "size": r_auto.get("size"),
                           "cached": r_auto.get("cached")}

    # 用户明确选 SenseVoice：auto 策略不得覆盖
    USER.mkdir(parents=True, exist_ok=True)
    old = SETTING.read_text(encoding="utf-8") if SETTING.exists() else None
    try:
        SETTING.write_text("sensevoice", encoding="utf-8")
        r_user = asr.transcribe(CLIP)
        out["user_sensevoice"] = {"engine": r_user.get("engine"),
                                  "size": r_user.get("size"),
                                  "cached": r_user.get("cached")}
    finally:
        if old is None:
            SETTING.unlink(missing_ok=True)
        else:
            SETTING.write_text(old, encoding="utf-8")

    # 关掉 auto GPU 策略
    os.environ["REFCUT_ASR_AUTO_GPU"] = "0"
    try:
        r_off = asr.transcribe(CLIP)
        out["auto_gpu_off"] = {"engine": r_off.get("engine"),
                               "size": r_off.get("size"),
                               "cached": r_off.get("cached")}
    finally:
        os.environ.pop("REFCUT_ASR_AUTO_GPU", None)

    (ROOT / "docs/verification/round93/policy_test.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
