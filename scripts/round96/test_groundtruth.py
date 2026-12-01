#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮：人工真值工具的校验 / 评分 / 双人一致性（合成边界数据）。"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round96"
TMP = Path(tempfile.mkdtemp(prefix="refcut96-gt-"))

spec = importlib.util.spec_from_file_location(
    "ground_truth", ROOT / "scripts/round95/ground_truth.py")
gt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gt)


def write(path, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=gt.COLUMNS)
        wr.writeheader()
        for r in rows:
            wr.writerow({k: r.get(k, "") for k in gt.COLUMNS})
    return path


def row(clip, idx, text, ms, me, hs, he, group="正常语速", status="aligned"):
    return {"clip_id": clip, "group": group, "audio_start": 0.0,
            "audio_end": 10.0, "char_index": idx, "text": text,
            "model_start": ms, "model_end": me, "model_status": status,
            "human_start": hs, "human_end": he, "annotator": "test", "note": ""}


def main():
    rows = []

    def case(name, fn):
        try:
            rows.append({"case": name, "ok": True, "detail": fn()})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    good = [
        row("g1", 0, "你", 0.10, 0.30, 0.08, 0.28),
        row("g1", 1, "好", 0.30, 0.50, 0.24, 0.44),
        row("g1", 2, "世", 0.50, 0.70, 0.38, 0.58),
        row("g1", 3, "界", 0.70, 0.90, 0.52, 0.72),
    ]
    a = write(TMP / "a.csv", good)
    b = write(TMP / "b.csv", [
        row("g1", 0, "你", 0.10, 0.30, 0.13, 0.33),
        row("g1", 1, "好", 0.30, 0.50, 0.34, 0.54),
        row("g1", 2, "世", 0.50, 0.70, 0.58, 0.78),
        row("g1", 3, "界", 0.70, 0.90, 0.82, 1.02),
    ])
    bad = write(TMP / "bad.csv", [
        row("g2", 0, "甲", 0.1, 0.3, "nan", 0.3),
        row("g2", 1, "乙", 0.3, 0.5, 0.6, 0.4),
        row("g2", 2, "", 0.5, 0.7, 0.5, 0.7),
        row("g2", 3, "丁", "", "", 0.7, 0.9),
        row("g2", 0, "甲", 0.1, 0.3, 0.1, 0.3),
        row("g2", 4, "戊", 0.9, 1.1, 9.9, 10.9),
        row("g2", 5, "己", 1.1, 1.3, 1.1, ""),
    ])

    def c_validate_good():
        rc = gt.validate(a, out=TMP / "v_good.json")
        assert rc == 0, rc
        return {"rc": rc}

    def c_validate_bad():
        rc = gt.validate(bad, audio_duration=10.0, out=TMP / "v_bad.json")
        assert rc == 3, rc
        data = json.loads((TMP / "v_bad.json").read_text(encoding="utf-8"))
        got = {i["reason"] for i in data["issues"]}
        need = {"human_not_number", "human_end_le_start", "empty_text",
                "model_missing", "duplicate_row", "human_out_of_audio",
                "human_half_filled"}
        assert need <= got, (need - got)
        return {"reasons": sorted(got)}

    def c_score():
        rc = gt.score(a, out=TMP / "s.json")
        assert rc == 0
        d = json.loads((TMP / "s.json").read_text(encoding="utf-8"))
        assert d["denominator"] == {"rows": 4, "judged": 4, "scored": 4,
                                    "excluded": {}}
        assert abs(d["start"]["mae"] - 0.095) < 1e-6, d["start"]
        assert d["start"]["le50"] == 0.25 and d["start"]["le100"] == 0.5
        assert d["start"]["le150"] == 0.75 and d["start"]["le200"] == 1.0
        assert d["start"]["p90"] <= d["start"]["max"]
        return d["start"]

    def c_score_empty():
        rc = gt.score(ROOT / "docs/verification/round95/ground_truth/template_4min.csv",
                      out=TMP / "s0.json")
        assert rc == 2, rc
        return {"rc": 2}

    def c_compare():
        rc = gt.compare(a, b, out=TMP / "c.json")
        assert rc == 3, rc
        d = json.loads((TMP / "c.json").read_text(encoding="utf-8"))
        assert d["coverage"]["paired"] == 4
        assert d["disagree_over_80ms"] == 3, d["disagree_over_80ms"]
        return {"paired": 4, "over80": 3}

    def c_compare_self():
        rc = gt.compare(a, a, out=TMP / "c2.json")
        assert rc == 0, rc
        d = json.loads((TMP / "c2.json").read_text(encoding="utf-8"))
        assert d["disagree_over_80ms"] == 0
        assert d["start"]["mae"] == 0
        return {"over80": 0}

    case("validate_good_zero", c_validate_good)
    case("validate_bad_reports_all", c_validate_bad)
    case("score_mae_and_thresholds", c_score)
    case("score_no_annotation_exit2", c_score_empty)
    case("compare_two_annotators", c_compare)
    case("compare_self_identical", c_compare_self)

    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_groundtruth.json").write_text(
        json.dumps({"ok": ok, "cases": rows}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    for r in rows:
        print(("PASS " if r["ok"] else "FAIL ") + r["case"] +
              ("" if r["ok"] else " :: " + r.get("error", "")))
    print(f"total={len(rows)} pass={sum(1 for r in rows if r['ok'])} "
          f"fail={sum(1 for r in rows if not r['ok'])}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
