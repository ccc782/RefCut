#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 97 轮：真实素材复跑，产物写到 round97，不覆盖第 96 轮证据。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "scripts/round96/run_real.py"
OUT = ROOT / "docs/verification/round97"


def main():
    spec = importlib.util.spec_from_file_location("round96_run_real", BASE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.OUT = OUT
    OUT.mkdir(parents=True, exist_ok=True)
    return mod.main()


if __name__ == "__main__":
    raise SystemExit(main())
