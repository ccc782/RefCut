#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 98 轮总控：跑完盲标包、校验、一致性、裁决、评分与第 97 轮回归。

所有步骤的真实 stdout/rc 落到 docs/verification/round98/logs/。
没有人工标注时，B/C 一律 BLOCKED，不生成任何精度数字。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round98"
PY = [sys.executable, "-X", "utf8"]
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")


def run(name, args, timeout=3600):
    p = subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV,
                       timeout=timeout)
    logs = OUT / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / f"{name}.log").write_text(
        f"$ {' '.join(args)}\n\n[stdout]\n{p.stdout}\n[stderr]\n{p.stderr}\n"
        f"[rc] {p.returncode}\n", encoding="utf-8")
    return {"name": name, "rc": p.returncode,
            "stdout": p.stdout.strip(), "stderr": p.stderr.strip()}


def git(*args):
    p = subprocess.run(["git"] + list(args), cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    return p.stdout.strip()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    head = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain"))
    steps = {}

    if (OUT / "packet_manifest.json").exists() and \
            (OUT / "packets/annotator_A.csv").exists():
        steps["packets"] = {"name": "packets", "rc": 0,
                            "stdout": "existing packets kept", "stderr": ""}
    else:
        steps["packets"] = run("packets", PY + [
            "scripts/round98/truth.py", "packets", "--out", str(OUT)])
    steps["tool_selftest"] = run("tool_selftest", PY + [
        "scripts/round98/test_tools.py"])
    for who in ("A", "B"):
        steps[f"validate_{who}"] = run(f"validate_{who}", PY + [
            "scripts/round98/truth.py", "validate",
            str(OUT / f"packets/annotator_{who}.csv"),
            "--audio-duration", "245.659",
            "--out", str(OUT / f"validate_{who}.json")])
    steps["compare"] = run("compare", PY + [
        "scripts/round98/truth.py", "compare",
        str(OUT / "packets/annotator_A.csv"),
        str(OUT / "packets/annotator_B.csv"),
        "--out", str(OUT / "compare.json")])
    steps["adjudicate"] = run("adjudicate", PY + [
        "scripts/round98/truth.py", "adjudicate",
        str(OUT / "packets/annotator_A.csv"),
        str(OUT / "packets/annotator_B.csv"),
        "--out", str(OUT)])
    steps["score"] = run("score", PY + [
        "scripts/round98/truth.py", "score",
        "--truth", str(OUT / "truth_consensus.csv"),
        "--model", str(OUT / "model_predictions_4min.csv"),
        "--out", str(OUT / "score.json")])
    steps["round97_regression"] = run("round97_regression", PY + [
        "scripts/round97/run_all.py"])

    val_a = json.loads((OUT / "validate_A.json").read_text(encoding="utf-8"))
    val_b = json.loads((OUT / "validate_B.json").read_text(encoding="utf-8"))
    adj = json.loads((OUT / "adjudication.json").read_text(encoding="utf-8"))
    score = json.loads((OUT / "score.json").read_text(encoding="utf-8"))
    man = json.loads((OUT / "packet_manifest.json").read_text(encoding="utf-8"))
    selftest = json.loads((OUT / "tool_selftest/test_tools.json")
                          .read_text(encoding="utf-8"))
    reg_text = steps["round97_regression"]["stdout"]
    reg_ok = '"ok": true' in reg_text and '"fail": 0' in reg_text

    judged = min(val_a.get("judged", 0), val_b.get("judged", 0))
    paired = json.loads((OUT / "compare.json").read_text(encoding="utf-8"))[
        "coverage"]["paired"]
    consensus = adj.get("consensus", 0)
    scored = score["denominator"]["scored"]
    human_done = judged > 0 and paired > 0

    a_ok = (steps["packets"]["rc"] == 0
            and selftest.get("ok")
            and man.get("blind", {}).get("verifiedNoModelColumns")
            and len(man.get("slices", [])) == len(man.get("groups", []))
            and reg_ok)
    status = {
        "round": 98,
        "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "head": head, "worktreeDirtyAtStart": dirty,
        "A_engineering": {
            "status": "PASS" if a_ok else "FAIL",
            "packets": {"rows": man["files"]["annotator_A"]["rows"],
                        "groups": man["groups"],
                        "blind": man["blind"],
                        "slices": len(man["slices"])},
            "toolSelftest": {"ok": selftest.get("ok"),
                             "cases": len(selftest.get("cases", []))},
            "round97Regression": {"ok": reg_ok,
                                  "stdoutTail": reg_text[-200:]},
            "steps": {k: v["rc"] for k, v in steps.items()},
        },
        "B_human_ground_truth": {
            "status": "BLOCKED" if not human_done else "READY_FOR_REVIEW",
            "code": "HUMAN_GROUND_TRUTH_REQUIRED" if not human_done else "",
            "annotatorsCompleted": 2 if human_done else 0,
            "judgedPerAnnotator": {"A": val_a.get("judged", 0),
                                   "B": val_b.get("judged", 0)},
            "undetermined": {"A": val_a.get("undetermined", 0),
                             "B": val_b.get("undetermined", 0)},
            "paired": paired, "consensus": consensus,
            "needsReview": adj.get("needsReview", 0),
            "reason": ("两份盲标 CSV 的 human_start/human_end 仍为空，"
                       "没有可复核的人工真值" if not human_done else ""),
        },
        "C_time_accuracy": {
            "status": "BLOCKED" if scored == 0 else "MEASURED",
            "code": "NO_HUMAN_GROUND_TRUTH" if scored == 0 else "",
            "scoredChars": scored,
            "note": ("不存在人工真值，禁止报告 MAE/P90/命中率" if scored == 0
                     else "见 score.json"),
        },
        "nextActions": [
            "标注人 A 只打开 docs/verification/round98/slices/ 与 packets/annotator_A.csv，"
            "逐字填写 human_start/human_end；听不清填 undetermined=1。",
            "标注人 B 独立完成 annotator_B.csv，不得查看 A 的文件或 model_predictions。",
            "运行 truth.py validate 两份文件，修正 invalid/unfilled。",
            "运行 truth.py compare，>80ms 条目进入 review_queue.csv，由第三人复核。",
            "复核完成后把 review_queue.csv 的 reviewed/human_start/human_end 填好，"
            "再运行 adjudicate + score。",
        ],
    }
    (OUT / "status.json").write_text(
        json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"A": status["A_engineering"]["status"],
                      "B": status["B_human_ground_truth"]["status"],
                      "C": status["C_time_accuracy"]["status"],
                      "judged": status["B_human_ground_truth"]["judgedPerAnnotator"],
                      "scored": scored}, ensure_ascii=False))
    return 0 if status["A_engineering"]["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
