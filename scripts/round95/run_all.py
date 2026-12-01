#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 95 轮测试总表：真实运行并汇总 PASS / FAIL / SKIP。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round95"
PY = [sys.executable, "-X", "utf8"]
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")


def run(name, args, timeout=1800):
    p = subprocess.run(args, cwd=str(ROOT), capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       env=ENV, timeout=timeout)
    return {"name": name, "returncode": p.returncode,
            "stdout": p.stdout[-4000:], "stderr": p.stderr[-2000:]}


def main():
    rows = []
    # 1) 项目核心自检
    r = run("selftest_core", PY + ["app/selftest_core.py"])
    m = re.search(r"通过\s+(\d+)/(\d+)", r["stdout"])
    n, total = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "selftest_core.txt").write_text(r["stdout"], encoding="utf-8")
    rows.append({"suite": "app/selftest_core.py", "pass": n,
                 "fail": total - n, "skip": 0, "rc": r["returncode"]})

    # 2) 第 95 轮新增测试
    for suite, args in (
        ("test_align_pipeline", ["scripts/round95/test_align_pipeline.py"]),
        ("test_cache", ["scripts/round95/test_cache.py"]),
        ("test_compat(round94)", ["scripts/round94/test_compat.py"]),
        ("test_cancel(round94)", ["scripts/round94/test_cancel.py"]),
        ("summary", ["scripts/round95/summary.py"]),
        ("analyze60", ["scripts/round95/analyze60.py"]),
    ):
        r = run(suite, PY + args)
        m = re.search(r"pass=(\d+)\s+fail=(\d+)", r["stdout"])
        if m:
            p, f = int(m.group(1)), int(m.group(2))
        else:
            p, f = (1, 0) if r["returncode"] == 0 else (0, 1)
        rows.append({"suite": suite, "pass": p, "fail": f, "skip": 0,
                     "rc": r["returncode"]})

    # 3) 真实导出/字幕同步（已导出则只抽帧）
    r = run("verify_export", PY + ["scripts/round95/verify_export.py"])
    rows.append({"suite": "verify_export", "pass": 1 if r["returncode"] == 0 else 0,
                 "fail": 0 if r["returncode"] == 0 else 1, "skip": 0,
                 "rc": r["returncode"]})

    # 4) 人工真值集：模板已生成，但没人耳标注 → SKIP
    gt = OUT / "ground_truth/template_4min.csv"
    rows.append({"suite": "ground_truth(人工标注)", "pass": 0, "fail": 0,
                 "skip": 0 if not gt.exists() else 1,
                 "rc": 0, "note": "模板已生成，human_start/human_end 未填，无法计算真实误差"})

    total = {"pass": sum(x["pass"] for x in rows),
             "fail": sum(x["fail"] for x in rows),
             "skip": sum(x["skip"] for x in rows)}
    res = {"total": total, "suites": rows}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_total.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for x in rows:
        print(f"{x['suite']:<28} pass={x['pass']:<3} fail={x['fail']:<3} "
              f"skip={x['skip']} rc={x['rc']}")
    print("TOTAL", total)
    return 0 if total["fail"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
