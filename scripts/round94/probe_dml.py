#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 DirectML 跑在一个独立子进程里试一次，记录它到底能不能用。

int8 量化 + DML 在 onnxruntime 1.24 / AMD 7650 GRE 上会直接触发访问冲突
（0xC0000005），进程内 try/except 拦不住，必须用子进程探测。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

CHILD = r'''
import os, sys, json
os.environ["REFCUT_ALIGN_DEVICE"] = "dml"
sys.path.insert(0, r"%s\app")
import wave, numpy as np
from core import align
w = wave.open(r"%s", "rb")
sr = w.getframerate()
raw = np.frombuffer(w.readframes(int(sr * 3.0)), np.int16).astype(np.float32) * 32768.0
lp, dev = align._emissions(raw)
print(json.dumps({"device": dev, "frames": None if lp is None else int(lp.shape[0])}))
'''


def main():
    wav = str(Path(__import__("os").environ.get("TEMP", ".")) / "refcut94-4min.wav")
    code = CHILD % (str(ROOT), wav)
    p = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                       capture_output=True, text=True, timeout=300)
    out = {"returncode": p.returncode,
           "stdout": (p.stdout or "").strip()[-500:],
           "stderr": (p.stderr or "").strip()[-800:],
           "device": "gpu:dml" if p.returncode == 0 else "cpu",
           "crash": p.returncode != 0,
           "note": ("DML 子进程崩溃（0xC0000005），对齐默认走 CPU"
                    if p.returncode != 0 else "DML 可用")}
    if p.returncode != 0 and p.returncode & 0xFFFFFFFF == 0xC0000005:
        out["exitAsHex"] = "0xC0000005"
    dest = ROOT / "docs/verification/round94/dml_probe.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
