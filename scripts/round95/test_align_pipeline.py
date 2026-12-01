#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 95 轮：字符分类 / 状态贯穿 / 字符级异常检测。

用法：
    python scripts/round95/test_align_pipeline.py
输出 docs/verification/round95/test_align_pipeline.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align, asr, doc as docmod, subsync  # noqa: E402

OUT = ROOT / "docs/verification/round95"


def case(name, fn):
    try:
        detail = fn()
        return {"case": name, "ok": True, "detail": detail}
    except Exception as exc:  # noqa: BLE001
        return {"case": name, "ok": False,
                "error": f"{type(exc).__name__}: {exc}"}


def t_classify():
    got = align._targets("中A1，。,. 㐀😀")
    kinds = [(ch, kind) for ch, _, kind in got]
    assert ("中", "supported") in kinds
    assert ("A", "supported") in kinds
    assert ("1", "supported") in kinds
    assert ("，", "punctuation") in kinds
    assert (".", "punctuation") in kinds
    assert (" ", "whitespace") in kinds
    # 词表外的字必须 unsupported，不能是 punctuation
    assert ("㐀", "unsupported") in kinds
    assert ("😀", "unsupported") in kinds
    assert all(k != "punctuation" for ch, k in kinds if ch in "㐀😀")
    return {"pairs": kinds}


def t_unsupported_words():
    seg = {"start": 0.0, "end": 3.0,
           "text": "好㐀的",
           "words": [
               {"word": "好", "text": "好", "start": 0.2, "end": 0.6,
                "confidence": 0.9, "alignmentMethod": "ctc",
                "alignmentStatus": "aligned"},
               {"word": "㐀", "text": "㐀", "start": 0.6, "end": 0.6,
                "confidence": None, "alignmentMethod": "unsupported",
                "alignmentStatus": "unsupported", "estimatedTime": True},
               {"word": "的", "text": "的", "start": 0.7, "end": 1.0,
                "confidence": 0.9, "alignmentMethod": "ctc",
                "alignmentStatus": "aligned"},
           ]}
    seg["alignmentStatus"] = "aligned"  # 故意制造不一致，检查降级
    seg["alignmentMethod"] = "ctc"
    issues = align.check_words(seg, audio_duration=3.0)
    reasons = {x["reason"] for x in issues}
    assert "aligned_with_non_ctc" in reasons, reasons
    assert "unsupported_has_duration" not in reasons
    # 走字幕链路：文本必须保留，状态 partial
    c = asr.to_captions([seg])[0]
    assert "㐀" in c["text"], c["text"]
    assert c["alignmentStatus"] == "partial", c["alignmentStatus"]
    assert c["alignmentChars"]["unsupported"] == 1
    return {"issues": issues, "cue": {k: c[k] for k in
                                      ("text", "alignmentStatus", "alignmentChars")}}


def t_pipeline_roundtrip():
    segs = [
        {"start": 0.0, "end": 2.0, "text": "你好世界",
         "alignmentStatus": "aligned", "alignmentMethod": "ctc",
         "words": [{"word": ch, "text": ch, "start": 0.1 + i * 0.3,
                    "end": 0.35 + i * 0.3, "confidence": 0.9,
                    "alignmentMethod": "ctc", "alignmentStatus": "aligned"}
                   for i, ch in enumerate("你好世界")]},
        {"start": 2.0, "end": 4.0, "text": "这是估算",
         "alignmentStatus": "partial", "alignmentMethod": "ctc",
         "words": [
             {"word": "这", "text": "这", "start": 2.1, "end": 2.4,
              "confidence": 0.9, "alignmentMethod": "ctc",
              "alignmentStatus": "aligned"},
             {"word": "是", "text": "是", "start": 2.4, "end": 2.7,
              "confidence": 0.9, "alignmentMethod": "ctc",
              "alignmentStatus": "aligned"},
             {"word": "估", "text": "估", "start": 2.7, "end": 3.2,
              "confidence": None, "alignmentMethod": "pseudo",
              "alignmentStatus": "pseudo", "estimatedTime": True},
             {"word": "算", "text": "算", "start": 3.2, "end": 3.7,
              "confidence": None, "alignmentMethod": "pseudo",
              "alignmentStatus": "pseudo", "estimatedTime": True},
         ]},
    ]
    cues = asr.to_captions(segs, max_chars=4)
    assert cues[0]["alignmentStatus"] == "aligned"
    assert cues[1]["alignmentStatus"] == "partial"
    clips = asr.captions_to_clips(cues)
    d = docmod.Doc()
    kept = [d._norm_clip(c) for c in clips]
    assert all("caption" in k for k in kept), [list(k) for k in kept]
    assert kept[1]["caption"]["status"] == "partial"
    assert kept[1]["caption"]["chars"]["pseudo"] == 2
    assert kept[0]["caption"]["sourceSegments"] == [0]
    # 序列化再读回，状态不能丢
    raw = json.dumps(kept, ensure_ascii=False)
    back = [d._norm_clip(x) for x in json.loads(raw)]
    assert back[1]["caption"]["chars"]["pseudo"] == 2
    return {"cues": len(cues),
            "statuses": [c["alignmentStatus"] for c in cues],
            "caption_roundtrip": back[1]["caption"]["chars"]}


def t_split_keeps_words():
    text = "一二三四五六七八九十"
    seg = {"start": 0.0, "end": 5.0, "text": text,
           "alignmentStatus": "aligned", "alignmentMethod": "ctc",
           "words": [{"word": ch, "text": ch, "start": i * 0.5,
                      "end": (i + 1) * 0.5 - 0.05, "confidence": 0.9,
                      "alignmentMethod": "ctc", "alignmentStatus": "aligned"}
                     for i, ch in enumerate(text)]}
    cues = asr.to_captions([seg], max_chars=5)
    assert len(cues) == 2, [c["text"] for c in cues]
    assert cues[0]["text"] == "一二三四五"
    assert cues[1]["text"] == "六七八九十"
    assert len(cues[0]["words"]) == 5
    assert len(cues[1]["words"]) == 5
    # 最后一条 end 必须是最后一个字的 end，不是整段 end
    assert cues[1]["end"] == 4.95, cues[1]["end"]
    return {"texts": [c["text"] for c in cues],
            "ends": [c["end"] for c in cues]}


def t_check_rules():
    seg = {"start": 0.0, "end": 3.0, "alignmentStatus": "aligned",
           "words": [
               {"text": "a", "start": 0.5, "end": 0.4,
                "alignmentMethod": "ctc", "alignmentStatus": "aligned"},
               {"text": "b", "start": 0.6, "end": 0.7,
                "alignmentMethod": "ctc", "alignmentStatus": "aligned",
                "confidence": 0.9},
               {"text": "c", "start": 0.7, "end": 0.7,
                "alignmentMethod": "punctuation", "alignmentStatus": "punctuation"},
               {"text": "d", "start": 3.5, "end": 3.6,
                "alignmentMethod": "ctc", "alignmentStatus": "aligned"},
               {"text": "e", "start": 0.8, "end": 0.82,
                "alignmentMethod": "pseudo", "alignmentStatus": "pseudo",
                "confidence": 0.8},
           ]}
    issues = align.check_words(seg, audio_duration=3.0)
    reasons = {x["reason"] for x in issues}
    for r in ("end_before_start", "out_of_segment", "out_of_audio",
              "pseudo_has_confidence", "aligned_with_non_ctc"):
        assert r in reasons, (r, reasons)
    # 标点零时长不报 punct_has_duration
    assert "punct_has_duration" not in reasons
    levels = {x["level"] for x in issues}
    assert "invalid" in levels
    return {"reasons": sorted(reasons)}


def t_threshold_config():
    seg = {"start": 0.0, "end": 2.0, "alignmentStatus": "partial",
           "words": [{"text": "a", "start": 0.1, "end": 0.105,
                      "alignmentMethod": "ctc", "alignmentStatus": "aligned"}]}
    default = align.check_words(seg, 2.0)
    assert any(x["reason"] == "too_short" for x in default)
    relaxed = align.check_words(seg, 2.0, {"min_ctc": 0.001})
    assert not any(x["reason"] == "too_short" for x in relaxed)
    return {"default": [x["reason"] for x in default],
            "relaxed": [x["reason"] for x in relaxed]}


def t_subsync_keeps_caption():
    d = docmod.Doc()
    asset = {"id": "a1", "path": "x.mp4", "name": "x.mp4",
             "transcript": [
                 {"start": 0.0, "end": 2.0, "text": "你好",
                  "alignmentStatus": "aligned", "alignmentMethod": "ctc",
                  "words": [{"word": "你", "text": "你", "start": 0.1,
                             "end": 0.5, "confidence": 0.9,
                             "alignmentMethod": "ctc",
                             "alignmentStatus": "aligned"},
                            {"word": "好", "text": "好", "start": 0.6,
                             "end": 1.0, "confidence": 0.9,
                             "alignmentMethod": "ctc",
                             "alignmentStatus": "aligned"}]},
             ]}
    d.assets[asset["id"]] = asset
    # 主轨：一个 3 秒片段
    d.add_clips([{"assetId": "a1", "srcStart": 0, "srcEnd": 3,
                  "duration": 3}], track=d.main_track_id() or "V1")
    d.add_clips([{"start": 0, "duration": 1.2, "srcStart": 0, "srcEnd": 1.2,
                  "text": "你好", "style": "subtitle"}], track="T1")
    r = subsync.rebuild_captions(d, force=True)
    assert r.get("ok"), r
    texts = [c for c in d.clips_on("T1") if c.get("text")]
    assert texts, "重建后没有字幕"
    cap = texts[0].get("caption")
    assert cap and cap.get("status") == "aligned", cap
    assert cap["words"][0]["segmentIndex"] == 0
    return {"count": r.get("count"), "status": cap.get("status"),
            "caption_words": len(cap.get("words") or [])}


def main():
    tests = [
        ("char_classify", t_classify),
        ("unsupported_words", t_unsupported_words),
        ("pipeline_roundtrip", t_pipeline_roundtrip),
        ("split_keeps_words", t_split_keeps_words),
        ("check_rules", t_check_rules),
        ("threshold_config", t_threshold_config),
        ("subsync_keeps_caption", t_subsync_keeps_caption),
    ]
    rows = [case(n, f) for n, f in tests]
    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_align_pipeline.json").write_text(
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
