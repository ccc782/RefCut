#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮：时间戳合法性校验（NaN / Inf / 越界 / 乱序 / 重复 / 文本错位）。"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align  # noqa: E402

OUT = ROOT / "docs/verification/round96"


def w(ch, s, e, method="ctc", status="aligned", **kw):
    d = {"text": ch, "word": ch, "start": s, "end": e,
         "alignmentMethod": method, "alignmentStatus": status}
    d.update(kw)
    return d


def seg(words, text=None):
    return {"start": 0.0, "end": 2.0,
            "text": text if text is not None else "".join(
                x["text"] for x in words),
            "words": words, "alignmentStatus": "aligned"}


def reasons(issues):
    return {i["reason"] for i in issues}


def main():
    rows = []

    def case(name, fn, want, must_absent=()):
        try:
            issues = fn()
            got = reasons(issues)
            assert want in got, (want, sorted(got))
            for x in must_absent:
                assert x not in got, (x, sorted(got))
            rows.append({"case": name, "ok": True,
                         "issues": sorted(got)[:6]})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    case("nan_start",
         lambda: align.check_words(seg([w("你", float("nan"), 0.5)])),
         "non_finite_time")
    case("inf_end",
         lambda: align.check_words(seg([w("你", 0.1, float("inf"))])),
         "non_finite_time")
    case("end_before_start",
         lambda: align.check_words(seg([w("你", 0.8, 0.6)])),
         "end_before_start")
    case("zero_duration",
         lambda: align.check_words(seg([w("你", 0.5, 0.5)])),
         "non_positive_duration")
    case("negative_start",
         lambda: align.check_words(seg([w("你", -0.2, 0.4)])),
         "negative_start")
    case("out_of_audio",
         lambda: align.check_words(seg([w("你", 1.8, 2.4)]), audio_duration=2.0),
         "out_of_audio")
    case("out_of_segment",
         lambda: align.check_words(seg([w("你", 1.9, 2.4)])),
         "out_of_segment")
    case("start_regress",
         lambda: align.check_words(seg([w("你", 0.6, 0.9),
                                        w("好", 0.4, 0.8)])),
         "start_regress")
    case("duplicate_span",
         lambda: align.check_words(seg([w("你", 0.2, 0.5),
                                        w("你", 0.2, 0.5)])),
         "duplicate_span")
    case("count_mismatch",
         lambda: align.check_words(seg([w("你", 0.1, 0.4)], text="你好")),
         "word_count_mismatch")
    case("text_mismatch",
         lambda: align.check_words(seg([w("你", 0.1, 0.4),
                                        w("好", 0.4, 0.7)], text="你世")),
         "text_mismatch")
    case("punct_has_duration",
         lambda: align.check_words(seg([w("你", 0.1, 0.4),
                                        w("，", 0.4, 0.5, "punctuation", "punctuation")])),
         "punct_has_duration")
    case("unsupported_not_marked",
         lambda: align.check_words(seg([w("𠮷", 0.1, 0.1, "unsupported", "aligned")])),
         "unsupported_not_marked")
    case("aligned_with_pseudo",
         lambda: align.check_words(seg([w("你", 0.1, 0.4),
                                        w("好", 0.4, 0.7, "pseudo", "pseudo",
                                          estimatedTime=True)])),
         "aligned_with_non_ctc")

    def ok_case():
        issues = align.check_words(seg([w("你", 0.1, 0.4),
                                        w("好", 0.4, 0.7)]))
        assert not [i for i in issues if i["level"] == "invalid"], issues
        return issues

    try:
        ok_case()
        rows.append({"case": "valid_segment_clean", "ok": True, "issues": []})
    except Exception as exc:  # noqa: BLE001
        rows.append({"case": "valid_segment_clean", "ok": False,
                     "error": f"{type(exc).__name__}: {exc}"})

    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_validate_time.json").write_text(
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
