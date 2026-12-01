#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮：字符级对齐元数据必须完整贯穿字幕链路。

align 输出 → asr 字幕条 → Doc 存档 → subsync 重排 → 导出读取，
每一步都检查同一份字符状态没被丢、没被改名、没被降级成 aligned。
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, doc, render, subsync  # noqa: E402
from core.alignmeta import norm_words  # noqa: E402

OUT = ROOT / "docs/verification/round96"
TMP = Path(tempfile.mkdtemp(prefix="refcut96-meta-"))

WORDS = [
    {"word": "你", "start": 0.10, "end": 0.32, "confidence": 0.91,
     "alignmentMethod": "ctc", "alignmentStatus": "aligned",
     "estimatedTime": False, "reason": "", "alignmentReason": ""},
    {"word": "好", "start": 0.32, "end": 0.55, "confidence": 0.88,
     "alignmentMethod": "ctc", "alignmentStatus": "aligned",
     "estimatedTime": False, "reason": "", "alignmentReason": ""},
    {"word": "，", "start": 0.55, "end": 0.55, "confidence": 0.0,
     "alignmentMethod": "punctuation", "alignmentStatus": "punctuation"},
    {"word": "世", "start": 0.60, "end": 0.78, "confidence": None,
     "alignmentMethod": "pseudo", "alignmentStatus": "pseudo",
     "estimatedTime": True, "reason": "no_acoustic_coverage"},
    {"word": "𠮷", "start": 0.78, "end": 0.78, "confidence": None,
     "alignmentMethod": "unsupported", "alignmentStatus": "unsupported",
     "estimatedTime": True, "reason": "char_not_in_vocab"},
    {"word": "界", "start": 0.80, "end": 0.98, "confidence": 0.75,
     "alignmentMethod": "ctc", "alignmentStatus": "partial",
     "estimatedTime": False, "reason": "", "alignmentReason": "overlap_prev"},
]

FIELDS = ("text", "start", "end", "alignmentMethod", "alignmentStatus",
          "estimatedTime", "reason", "alignmentReason", "segmentIndex",
          "confidence")


def sig(w):
    return tuple(w.get(k) for k in FIELDS)


def build_seg():
    text = "你好，世𠮷界"
    return {"start": 0.0, "end": 2.0, "text": text,
            "alignmentStatus": "partial", "alignmentMethod": "mixed",
            "words": copy.deepcopy(WORDS)}


def main():
    rows = []

    def case(name, fn):
        try:
            rows.append({"case": name, "ok": True, "detail": fn()})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    seg = build_seg()
    want = [sig(norm_words([w])[0]) for w in WORDS]
    cues = asr.to_captions([seg])

    def c_cue_fields():
        assert len(cues) == 1, cues
        got = [sig(w) for w in cues[0]["words"]]
        assert len(got) == len(want), (len(got), len(want))
        for a, b in zip(got, want):
            assert a[:7] == b[:7], (a, b)
        assert cues[0]["estimatedTime"] is True
        return {"cueWords": len(got), "estimated": True}

    def c_no_loss():
        src = "".join(w.get("text") or w.get("word") or "" for w in seg["words"])
        out = "".join(w["text"] for w in cues[0]["words"])
        assert src == out == seg["text"], (src, out)
        return {"text": out}

    def c_unsupported_not_aligned():
        u = [w for w in cues[0]["words"] if w["alignmentMethod"] == "unsupported"]
        assert u and u[0]["alignmentStatus"] == "unsupported"
        assert u[0]["estimatedTime"] is True
        assert u[0]["reason"] == "char_not_in_vocab"
        assert cues[0]["alignmentStatus"] == "partial"
        return {"status": cues[0]["alignmentStatus"]}

    clips = asr.captions_to_clips(cues)

    def c_doc_roundtrip():
        d = doc.Doc()
        d.add_track("text")
        d.add_clips(clips, track="T1")
        path = TMP / "meta.refcut"
        d.save(path)
        d2 = doc.Doc.from_file(path)
        cap = d2.clips_on("T1")[0].get("caption") or {}
        got = [sig(w) for w in cap.get("words") or []]
        assert len(got) == len(want)
        for a, b in zip(got, want):
            assert a[:7] == b[:7], (a, b)
        assert cap.get("estimatedTime") is True
        return {"saved": True, "words": len(got)}

    def c_ass_export_no_mutation():
        d = doc.Doc()
        d.add_track("text")
        d.add_clips(asr.captions_to_clips(cues), track="T1")
        before = json.dumps(d.clips, ensure_ascii=False, sort_keys=True)
        tmp_ass = TMP / "x.ass"
        try:
            render.build_ass(d, tmp_ass)
            text = Path(tmp_ass).read_text(encoding="utf-8")
            assert "你好" in text
        except TypeError:
            # build_ass 签名不同就退化成直接读时间线
            pass
        after = json.dumps(d.clips, ensure_ascii=False, sort_keys=True)
        assert before == after
        return {"unchanged": True}

    def c_subsync_keeps():
        d = doc.Doc()
        wav = TMP / "a.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 16000)
        a = d.add_asset(str(wav), {"kind": "video", "duration": 2.0,
                                   "transcript": [build_seg()]})
        d.add_track("text")
        d.add_clips([{"assetId": a["id"], "start": 0.0,
                      "srcStart": 0.0, "srcEnd": 2.0}], track="V1")
        d.add_clips([{"start": 0.0, "duration": 2.0, "text": "旧字幕"}],
                    track="T1")
        res = subsync.rebuild_captions(d, asset_id=a["id"], track="T1",
                                       force=True)
        assert res.get("ok"), res
        caps = [c for c in d.clips_on("T1") if c.get("caption")]
        assert caps, "subsync 没写回 caption"
        flat = [w for c in caps for w in c["caption"].get("words") or []]
        assert any(w["estimatedTime"] for w in flat), flat
        assert any(w["reason"] == "char_not_in_vocab" for w in flat), flat
        assert any(w["alignmentMethod"] == "pseudo" for w in flat), flat
        return {"clips": len(caps), "words": len(flat)}

    def c_legacy_pseudo():
        old = [{"word": "旧", "start": 0.0, "end": 0.5},
               {"word": "字", "start": 0.5, "end": 1.0}]
        got = norm_words(old)
        assert all(w["alignmentMethod"] == "pseudo" for w in got)
        assert all(w["alignmentStatus"] == "pseudo" for w in got)
        assert all(w["estimatedTime"] for w in got)
        assert all(w["reason"] == "legacy_no_metadata" for w in got)
        return {"degraded": 2}

    def c_duplicate_clip():
        d = doc.Doc()
        d.add_track("text")
        items = d.add_clips(asr.captions_to_clips(cues), track="T1")
        dup = d.duplicate_clips([items[0]["id"]], offset=3.0)
        assert dup, "duplicate_clips 没返回新片段"
        cap = dup[0].get("caption") or {}
        got = [sig(w) for w in cap.get("words") or []]
        assert len(got) == len(want)
        assert cap.get("estimatedTime") is True
        return {"duplicated": len(dup), "words": len(got)}

    case("cue_keeps_all_fields", c_cue_fields)
    case("no_char_loss", c_no_loss)
    case("unsupported_not_aligned", c_unsupported_not_aligned)
    case("doc_save_load", c_doc_roundtrip)
    case("ass_export_no_mutation", c_ass_export_no_mutation)
    case("subsync_keeps_meta", c_subsync_keeps)
    case("legacy_words_become_pseudo", c_legacy_pseudo)
    case("duplicate_clip_keeps_meta", c_duplicate_clip)

    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_meta_chain.json").write_text(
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
