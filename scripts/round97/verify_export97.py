#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 97 轮：字幕导出回归（用 round97 的对齐结果，产物写 round97）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "scripts/round96/verify_export.py"
OUT = ROOT / "docs/verification/round97"


def main():
    spec = importlib.util.spec_from_file_location("round96_export", BASE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.OUT = OUT
    mod.SEGS = OUT / "align_4min_segments.json"
    OUT.mkdir(parents=True, exist_ok=True)
    return mod.main()


if __name__ == "__main__":
    raise SystemExit(main())
