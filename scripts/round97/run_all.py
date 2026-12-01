#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 97 轮测试总表：新测试 + 第 96 轮全量回归。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round97"
PY = [sys.executable, "-X", "utf8"]
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")


def run(name, args, timeout=3600):
    p = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV,
                       timeout=timeout)
    return {"name": name, "rc": p.returncode,
            "stdout": p.stdout[-4000:], "stderr": p.stderr[-2000:]}


def main():
    rows = []
    suites = [
        ("test_cue_status(97)", ["scripts/round97/test_cue_status.py"]),
        ("test_cache_full_sha(97)", ["scripts/round97/test_cache_full_sha.py"]),
        ("round96_regression", ["scripts/round96/run_all.py"]),
    ]
    total = {"pass": 0, "fail": 0, "skip": 0}
    for name, args in suites:
        r = run(name, PY + args)
        rec = {"suite": name, "rc": r["rc"]}
        m = re.search(r"total=(\d+) pass=(\d+) fail=(\d+)", r["stdout"])
        if m:
            rec["total"], rec["pass"], rec["fail"] = (
                int(m.group(1)), int(m.group(2)), int(m.group(3)))
        elif name == "round96_regression":
            m2 = re.search(r'\{"ok":.*?"pass": (\d+).*?"fail": (\d+)', r["stdout"])
            if m2:
                rec["pass"], rec["fail"] = int(m2.group(1)), int(m2.group(2))
                rec["total"] = rec["pass"] + rec["fail"]
            else:
                rec["pass"] = rec["fail"] = 0
        else:
            rec["pass"] = 1 if r["rc"] == 0 else 0
            rec["fail"] = 0 if r["rc"] == 0 else 1
            rec["total"] = rec["pass"] + rec["fail"]
        if rec["rc"] != 0 and rec["fail"] == 0:
            rec["fail"] = 1
        total["pass"] += rec["pass"]
        total["fail"] += rec["fail"]
        rows.append(rec)
        print(f"{'PASS' if rec['rc'] == 0 else 'FAIL'} {name} "
              f"pass={rec['pass']} fail={rec['fail']}")

    ok = total["fail"] == 0
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_total.json").write_text(
        json.dumps({"ok": ok, "total": total, "suites": rows},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": ok, **total}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
