#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 98 轮工具自检：用**合成夹具**验证 compare / adjudicate / score 的计算。

警告：这里的 human_* 是人工构造的测试数，不是听音真值，也不是模型输出，
只用于验证工具公式，绝不能进入精度报告。
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TMP = ROOT / "docs/verification/round98/tool_selftest"
spec = importlib.util.spec_from_file_location("truth98", ROOT / "scripts/round98/truth.py")
truth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(truth)


def write(path, cols, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=cols)
        wr.writeheader()
        wr.writerows({k: r.get(k, "") for k in cols} for r in rows)
    return path


def pkt(clip, group, idx, text, hs, he, undet="", annotator="A"):
    return {"clip_id": clip, "group": group, "audio_start": 0.0,
            "audio_end": 2.0, "char_index": idx, "text": text,
            "human_start": hs, "human_end": he, "undetermined": undet,
            "annotator": annotator, "note": ""}


def model(clip, group, idx, text, ms, me, conf=0.9, seg="aligned",
          status="aligned"):
    return {"clip_id": clip, "group": group, "audio_start": 0.0,
            "audio_end": 2.0, "char_index": idx, "text": text,
            "model_start": ms, "model_end": me, "method": "ctc",
            "char_status": status, "segment_status": seg,
            "confidence": conf, "estimated_time": 0, "reason": ""}


def main():
    TMP.mkdir(parents=True, exist_ok=True)
    rows = []

    def case(name, fn):
        try:
            rows.append({"case": name, "ok": True, "detail": fn()})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    # A/B 四字：30 / 40 / 80 / 120 ms 分歧；第 5 字只有 A 标，第 6 字两人都判无法判定
    a_rows = [
        pkt("g1", "正常语速", 0, "一", 0.10, 0.30),
        pkt("g1", "正常语速", 1, "二", 0.30, 0.50),
        pkt("g1", "正常语速", 2, "三", 0.50, 0.70),
        pkt("g1", "正常语速", 3, "四", 0.70, 0.90),
        pkt("g1", "正常语速", 4, "五", 0.90, 1.10),
        pkt("g1", "正常语速", 5, "六", "", "", undet="1"),
    ]
    b_rows = [
        pkt("g1", "正常语速", 0, "一", 0.13, 0.33, annotator="B"),
        pkt("g1", "正常语速", 1, "二", 0.34, 0.54, annotator="B"),
        pkt("g1", "正常语速", 2, "三", 0.58, 0.78, annotator="B"),
        pkt("g1", "正常语速", 3, "四", 0.82, 1.02, annotator="B"),
        pkt("g1", "正常语速", 4, "五", "", "", annotator="B"),
        pkt("g1", "正常语速", 5, "六", "", "", undet="1", annotator="B"),
    ]
    a = write(TMP / "a.csv", truth.PKT_COLUMNS, a_rows)
    b = write(TMP / "b.csv", truth.PKT_COLUMNS, b_rows)

    def c_validate():
        assert truth.cmd_validate(a, out=TMP / "v.json") == 0
        good = json.loads((TMP / "v.json").read_text(encoding="utf-8"))
        assert good["judged"] == 5 and good["undetermined"] == 1, good
        bad = write(TMP / "bad.csv", truth.PKT_COLUMNS, [
            pkt("x", "组", 0, "甲", "nan", 0.3),
            pkt("x", "组", 1, "乙", 0.6, 0.4),
            pkt("x", "组", 2, "", 0.5, 0.7),
            pkt("x", "组", 3, "丁", 1.0, ""),
            pkt("x", "组", 0, "甲", 0.1, 0.3),
            pkt("x", "组", 4, "戊", 9.9, 10.9),
        ])
        assert truth.cmd_validate(bad, audio_duration=2.0,
                                  out=TMP / "vb.json") == 3
        reasons = {i["reason"] for i in
                   json.loads((TMP / "vb.json").read_text(encoding="utf-8"))["issues"]}
        need = {"human_not_number", "human_end_le_start", "empty_text",
                "human_half_filled", "duplicate_row", "human_out_of_audio"}
        assert need <= reasons, (need - reasons)
        return {"judged": good["judged"], "reasons": sorted(reasons)}

    def c_compare():
        rc = truth.cmd_compare(a, b, out=TMP / "c.json")
        assert rc == 3, rc
        d = json.loads((TMP / "c.json").read_text(encoding="utf-8"))
        assert d["coverage"]["paired"] == 4, d["coverage"]
        assert d["coverage"]["both_undetermined"] == 1
        assert d["start"]["mae"] == 0.0675, d["start"]
        assert d["start"]["p50"] == 0.06, d["start"]
        assert d["start"]["p90"] == 0.12, d["start"]
        assert d["disagree_over_80ms"] == 1, d["disagree_over_80ms"]
        return {"start": d["start"], "over80": 1}

    def c_adjudicate():
        rc = truth.cmd_adjudicate(a, b, TMP / "adj")
        assert rc == 0, rc
        s = json.loads((TMP / "adj/adjudication.json").read_text(encoding="utf-8"))
        assert s["counts"]["consensus"] == 3, s
        assert s["counts"]["needs_review"] == 1, s
        assert s["counts"]["single"] == 1, s
        rev = list(csv.DictReader((TMP / "adj/review_queue.csv").open(encoding="utf-8-sig")))
        assert len(rev) == 1 and rev[0]["max_diff"] == "0.12", rev
        return s["counts"]

    # 模型：与 consensus 三字比较，误差 5 / 40 / 80 ms
    m_rows = [
        model("g1", "正常语速", 0, "一", 0.12, 0.32, conf=0.95),
        model("g1", "正常语速", 1, "二", 0.36, 0.56, conf=0.80),
        model("g1", "正常语速", 2, "三", 0.62, 0.82, conf=0.60),
        model("g1", "正常语速", 3, "四", 0.76, 0.96, conf=0.40),
    ]
    m = write(TMP / "m.csv", truth.MODEL_COLUMNS, m_rows)

    def c_score():
        rc = truth.cmd_score(TMP / "adj/truth_consensus.csv", m,
                             out=TMP / "s.json")
        assert rc == 0, rc
        d = json.loads((TMP / "s.json").read_text(encoding="utf-8"))
        den = d["denominator"]
        assert den["truthRows"] == 6 and den["scored"] == 3, den
        assert den["excluded"].get("truth_needs_review") == 1, den
        assert den["excluded"].get("truth_single") == 1, den
        assert den["excluded"].get("truth_undetermined") == 1, den
        st = d["overall"]["start"]
        assert abs(st["mae"] - 0.0417) < 1e-4, st
        assert st["p50"] == 0.04 and st["p90"] == 0.08, st
        assert st["max"] == 0.08, st
        assert st["le50"] == 0.6667 and st["le100"] == 1.0, st
        assert st["le150"] == 1.0 and st["le200"] == 1.0, st
        en = d["overall"]["end"]
        assert abs(en["mae"] - 0.0417) < 1e-4, en
        assert d["scenario"]["正常语速"]["scored"] == 3
        assert d["segmentStatus"]["aligned"]["scored"] == 3
        assert d["charStatus"]["aligned"]["scored"] == 3
        assert d["confidence"]["status"] == "insufficient_samples", d["confidence"]
        return {"start": st, "denominator": den}

    def c_score_empty():
        empty = write(TMP / "empty.csv", truth.TRUTH_COLUMNS, [
            {"clip_id": "g1", "group": "正常语速", "char_index": 0,
             "text": "一", "truth_status": "unfilled"}])
        assert truth.cmd_score(empty, m, out=TMP / "s0.json") == 2
        return {"rc": 2}

    def c_packet_blind():
        man = json.loads((ROOT / "docs/verification/round98/packet_manifest.json")
                         .read_text(encoding="utf-8"))
        assert man["blind"]["verifiedNoModelColumns"]
        assert man["files"]["annotator_A"]["rows"] == man["files"]["annotator_B"]["rows"]
        assert man["files"]["annotator_A"]["sha256"] != man["files"]["annotator_B"]["sha256"]
        assert man["files"]["model"]["rows"] == man["files"]["annotator_A"]["rows"]
        with (ROOT / "docs/verification/round98/packets/annotator_A.csv").open(
                encoding="utf-8-sig") as f:
            cols = next(csv.reader(f))
        assert not any(c.startswith("model_") for c in cols), cols
        return {"rows": man["files"]["annotator_A"]["rows"]}

    case("validate_good_and_bad", c_validate)
    case("compare_metrics_and_over80", c_compare)
    case("adjudicate_consensus_review_single", c_adjudicate)
    case("score_exact_metrics_and_exclusions", c_score)
    case("score_no_scored_exit2", c_score_empty)
    case("packet_is_blind", c_packet_blind)

    ok = all(r["ok"] for r in rows)
    payload = {"synthetic": True,
               "note": "合成夹具只用于验证工具公式，不是人工真值，不参与精度结论",
               "ok": ok, "cases": rows}
    (TMP / "test_tools.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(("PASS " if r["ok"] else "FAIL ") + r["case"] +
              ("" if r["ok"] else " :: " + r.get("error", "")))
    print(f"total={len(rows)} pass={sum(1 for r in rows if r['ok'])} "
          f"fail={sum(1 for r in rows if not r['ok'])}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
