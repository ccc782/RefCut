#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 97 轮：字幕级状态必须服从字符级真实状态。"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, doc as docmod, subsync  # noqa: E402
from core.alignmeta import (cue_status, norm_caption, norm_words,  # noqa: E402
                            word_is_real)

OUT = ROOT / "docs/verification/round97"


def w(text="字", start=0.1, end=0.3, method="ctc", status="aligned",
      estimated=False, reason="", **extra):
    d = {"word": text, "text": text, "start": start, "end": end,
         "alignmentMethod": method, "alignmentStatus": status,
         "estimatedTime": estimated, "reason": reason}
    d.update(extra)
    return d


def main():
    rows = []

    def case(name, fn):
        try:
            rows.append({"case": name, "ok": True, "detail": fn()})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    # ---------------- 字符级判定 ----------------
    def c_all_real():
        words = norm_words([w("你", 0.1, 0.3), w("好", 0.3, 0.6)])
        assert all(word_is_real(x) for x in words)
        assert cue_status(words) == ("aligned", "ctc")
        return {"status": "aligned"}

    def c_estimated_ctc():
        words = norm_words([w("你", 0.1, 0.3), w("好", 0.3, 0.6,
                                                 estimated=True)])
        assert not word_is_real(words[1])
        assert cue_status(words) == ("partial", "mixed")
        return {"status": "partial", "real": 1}

    def c_ctc_status_partial():
        words = norm_words([w("你", 0.1, 0.3, status="partial")])
        assert not word_is_real(words[0])
        assert cue_status(words)[0] == "pseudo"
        return {"status": "pseudo"}

    def c_zero_duration():
        words = norm_words([w("你", 0.2, 0.2)])
        assert not word_is_real(words[0])
        return {"end_eq_start": True}

    def c_reversed_time():
        words = norm_words([w("你", 0.5, 0.2)])
        assert not word_is_real(words[0])
        return {"end_lt_start": True}

    def c_nan_time():
        words = norm_words([w("你", float("nan"), 0.3)])
        assert not word_is_real(words[0])
        return {"nan": True}

    def c_inf_time():
        words = norm_words([w("你", 0.1, float("inf"))])
        assert not word_is_real(words[0])
        return {"inf": True}

    def c_pseudo_only():
        words = norm_words([w("你", 0.1, 0.3, method="pseudo",
                              status="pseudo", estimated=True)])
        assert cue_status(words) == ("pseudo", "pseudo")
        return {"status": "pseudo"}

    def c_unsupported_only():
        words = norm_words([w("𠮷", 0.1, 0.3, method="unsupported",
                              status="unsupported", estimated=True)])
        assert cue_status(words) == ("partial", "unsupported")
        return {"status": "partial", "method": "unsupported"}

    def c_mixed_real_unsupported():
        words = norm_words([w("你", 0.1, 0.3),
                            w("𠮷", 0.3, 0.5, method="unsupported",
                              status="unsupported", estimated=True)])
        status, method = cue_status(words)
        assert (status, method) == ("partial", "mixed")
        return {"status": status}

    def c_all_failed():
        words = norm_words([w("你", 0.1, 0.3, status="failed"),
                            w("好", 0.3, 0.5, status="unavailable")])
        assert cue_status(words) == ("failed", "failed")
        return {"status": "failed"}

    # ---------------- 字幕条级判定 ----------------
    def c_norm_caption_downgrades():
        cap = {"status": "aligned", "alignmentStatus": "aligned",
               "method": "ctc", "estimatedTime": False,
               "chars": {"ctc": 99, "total": 99},
               "words": [w("你", 0.1, 0.3, method="pseudo",
                           status="pseudo", estimated=True),
                         w("好", 0.3, 0.5, method="pseudo",
                           status="pseudo", estimated=True)]}
        out = norm_caption(cap)
        assert out["status"] == "pseudo", out
        assert out["statusRecorded"] == "aligned"
        assert out["chars"]["ctc"] == 0
        assert out["chars"]["pseudo"] == 2
        assert out["chars"]["total"] == 2
        assert out["chars"]["real"] == 0
        return {"status": out["status"], "recorded": out["statusRecorded"]}

    def c_norm_caption_idempotent():
        cap = {"status": "aligned", "words": [w("你", 0.1, 0.3)]}
        a = norm_caption(cap)
        b = norm_caption(a)
        assert a["status"] == b["status"] == "aligned"
        assert b["statusRecorded"] == "aligned"
        return {"status": b["status"]}

    def c_norm_caption_est_flag():
        cap = {"status": "aligned", "estimatedTime": True,
               "words": [w("你", 0.1, 0.3)]}
        out = norm_caption(cap)
        assert out["estimatedTime"] is True
        assert out["status"] == "partial", out
        return {"status": out["status"]}

    def c_norm_caption_legacy_no_words():
        out = norm_caption({"status": "aligned", "method": "ctc"})
        assert out["status"] == "aligned"
        assert out["statusRecorded"] == "aligned"
        return {"legacy": True}

    def c_cue_estimated_not_aligned():
        seg = {"start": 0.0, "end": 1.0, "text": "你好",
               "words": [w("你", 0.1, 0.3), w("好", 0.3, 0.6,
                                              estimated=True)]}
        cue = asr.to_captions([seg])[0]
        assert cue["alignmentStatus"] == "partial", cue
        assert cue["estimatedTime"] is True
        return {"status": cue["alignmentStatus"]}

    def c_subsync_cue_status():
        buf = [{"text": "你", "s": 0.1, "e": 0.3, "seg": 0, "segIndex": 0,
                "method": "ctc", "status": "aligned", "conf": 0.9,
                "estimatedTime": False, "reason": "", "alignmentReason": ""},
               {"text": "好", "s": 0.3, "e": 0.6, "seg": 1, "segIndex": 0,
                "method": "ctc", "status": "aligned", "conf": 0.9,
                "estimatedTime": False, "reason": "", "alignmentReason": ""}]
        cue = subsync._cue_words(buf)
        assert cue["alignmentStatus"] == "aligned", cue
        return {"status": cue["alignmentStatus"]}

    def c_doc_stale_status():
        d = docmod.Doc()
        d.add_track("text")
        d.add_clips([{"start": 0.0, "duration": 0.6, "text": "你好",
                      "caption": {"status": "aligned", "method": "ctc",
                                  "chars": {"ctc": 2, "total": 2},
                                  "words": [
                                      w("你", 0.1, 0.3, method="pseudo",
                                        status="pseudo", estimated=True),
                                      w("好", 0.3, 0.5, method="pseudo",
                                        status="pseudo", estimated=True)]}}],
                    track="T1")
        path = Path(tempfile.mkdtemp(prefix="refcut97-doc-")) / "x.refcut"
        d.save(path)
        d2 = docmod.Doc.from_file(path)
        cap = d2.clips_on("T1")[0]["caption"]
        assert cap["status"] == "pseudo", cap
        assert cap["statusRecorded"] == "aligned"
        assert cap["chars"]["ctc"] == 0
        assert cap["chars"]["real"] == 0
        return {"status": cap["status"], "recorded": cap["statusRecorded"]}

    case("all_real_aligned", c_all_real)
    case("estimated_ctc_partial", c_estimated_ctc)
    case("ctc_status_partial_not_real", c_ctc_status_partial)
    case("zero_duration_not_real", c_zero_duration)
    case("reversed_time_not_real", c_reversed_time)
    case("nan_time_not_real", c_nan_time)
    case("inf_time_not_real", c_inf_time)
    case("pseudo_only", c_pseudo_only)
    case("unsupported_only", c_unsupported_only)
    case("mixed_real_unsupported", c_mixed_real_unsupported)
    case("all_failed", c_all_failed)
    case("norm_caption_downgrades", c_norm_caption_downgrades)
    case("norm_caption_idempotent", c_norm_caption_idempotent)
    case("norm_caption_est_flag", c_norm_caption_est_flag)
    case("norm_caption_legacy_no_words", c_norm_caption_legacy_no_words)
    case("cue_estimated_not_aligned", c_cue_estimated_not_aligned)
    case("subsync_cue_status", c_subsync_cue_status)
    case("doc_stale_status_corrected", c_doc_stale_status)

    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_cue_status.json").write_text(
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
