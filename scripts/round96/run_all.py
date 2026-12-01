#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮测试总表：新测试 + 第 95 轮回归，真实子进程跑，不吞失败。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round96"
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
        ("selftest_core", ["app/selftest_core.py"], r"通过\s+(\d+)/(\d+)"),
        ("test_cache_fp(96)", ["scripts/round96/test_cache_fp.py"],
         r"total=(\d+) pass=(\d+) fail=(\d+)"),
        ("test_meta_chain(96)", ["scripts/round96/test_meta_chain.py"],
         r"total=(\d+) pass=(\d+) fail=(\d+)"),
        ("test_validate_time(96)", ["scripts/round96/test_validate_time.py"],
         r"total=(\d+) pass=(\d+) fail=(\d+)"),
        ("test_groundtruth(96)", ["scripts/round96/test_groundtruth.py"],
         r"total=(\d+) pass=(\d+) fail=(\d+)"),
        ("verify_export(96)", ["scripts/round96/verify_export.py"], None),
        ("test_align_pipeline(95)", ["scripts/round95/test_align_pipeline.py"],
         r"total=(\d+) pass=(\d+) fail=(\d+)"),
        ("test_cache(95)", ["scripts/round95/test_cache.py"],
         r"total=(\d+) pass=(\d+) fail=(\d+)"),
        ("test_compat(94)", ["scripts/round94/test_compat.py"], None),
        ("test_cancel(94)", ["scripts/round94/test_cancel.py"], None),
    ]
    total = {"pass": 0, "fail": 0, "skip": 0}
    for name, args, rx in suites:
        r = run(name, PY + args)
        rec = {"suite": name, "rc": r["rc"]}
        if rx:
            m = re.search(rx, r["stdout"])
            if m and "通过" in rx:
                rec["pass"], rec["total"] = int(m.group(1)), int(m.group(2))
                rec["fail"] = rec["total"] - rec["pass"]
            elif m:
                rec["total"], rec["pass"], rec["fail"] = (
                    int(m.group(1)), int(m.group(2)), int(m.group(3)))
            else:
                rec["pass"] = rec["fail"] = 0
        else:
            rec["pass"] = 1 if r["rc"] == 0 else 0
            rec["fail"] = 0 if r["rc"] == 0 else 1
        if rec["rc"] != 0 and rec["fail"] == 0:
            rec["fail"] = 1
        total["pass"] += rec["pass"]
        total["fail"] += rec["fail"]
        rows.append(rec)
        print(f"{'PASS' if rec['rc'] == 0 else 'FAIL'} {name} "
              f"pass={rec['pass']} fail={rec['fail']}")

    gt = run("ground_truth_validate", PY + [
        "scripts/round95/ground_truth.py", "validate",
        "docs/verification/round95/ground_truth/template_4min.csv",
        "--out", "docs/verification/round96/gt_validate.json"])
    gt_data = json.loads((OUT / "gt_validate.json").read_text(encoding="utf-8"))
    rows.append({"suite": "ground_truth(人工标注)", "rc": gt["rc"],
                 "pass": 0, "fail": 0, "skip": 1,
                 "note": f"template judged={gt_data['judged']}, "
                         f"levels={gt_data['levels']}；人工未标注，不计分"})
    total["skip"] += 1

    ok = total["fail"] == 0
    (OUT / "test_total.json").write_text(
        json.dumps({"ok": ok, "total": total, "suites": rows},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": ok, **total}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
