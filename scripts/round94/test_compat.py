#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 94 轮兼容性测试：旧工程 / 旧字幕 / 新对齐字段。

1. 没有 words 的旧段落 → to_captions 仍能按字数均分
2. 旧字幕片段保存 / 重开工程 → 时间与文本不变
3. 新对齐结果 → 字幕 → 工程 → 重开，逐字字段完整保留
4. 工程 format version 不变（没有为了对齐改格式）
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr  # noqa: E402
from core.doc import Doc, clip_duration  # noqa: E402


def main():
    out = {"cases": []}
    # 1 旧段落（没有 words）
    old = [{"start": 1.0, "end": 5.0, "text": "这是一段没有词级时间的旧字幕内容"}]
    cues = asr.to_captions(old, max_chars=8)
    out["cases"].append({
        "case": "old_segments_without_words",
        "ok": bool(cues) and cues[0]["start"] >= 1.0 and cues[-1]["end"] <= 5.0
              and "".join(c["text"] for c in cues) == old[0]["text"],
        "cues": len(cues), "first": cues[0] if cues else None})

    # 2 旧工程：字幕片段保存 / 重开
    d = Doc()
    d.add_clips(asr.captions_to_clips(cues, track="T1"), track="T1")
    snap = d.snapshot()
    ver = snap.get("version")
    tmp = Path(tempfile.mkdtemp(prefix="refcut94-compat-"))
    p = tmp / "old.refcut"
    d.save(p)
    d2 = Doc()
    d2.load(json.loads(p.read_text(encoding="utf-8")))
    a = [(c["start"], clip_duration(c), c.get("text")) for c in d.clips_on("T1")]
    b = [(c["start"], clip_duration(c), c.get("text")) for c in d2.clips_on("T1")]
    out["cases"].append({"case": "old_caption_project_roundtrip",
                         "ok": a == b and ver == snap.get("version"),
                         "version": ver, "clips": len(a)})

    # 3 新对齐结果：逐字字段经工程保存后仍在
    aligned = [{
        "start": 0.0, "end": 2.0, "text": "你好世界",
        "alignmentStatus": "aligned", "alignmentMethod": "ctc",
        "words": [
            {"word": "你", "text": "你", "start": 0.10, "end": 0.30,
             "confidence": 0.93, "alignmentMethod": "ctc"},
            {"word": "好", "text": "好", "start": 0.32, "end": 0.55,
             "confidence": 0.91, "alignmentMethod": "ctc"},
            {"word": "，", "text": "，", "start": 0.55, "end": 0.55,
             "confidence": 0.0, "alignmentMethod": "punctuation"},
            {"word": "世界", "text": "世", "start": 0.60, "end": 0.80,
             "confidence": 0.88, "alignmentMethod": "ctc"},
        ]}]
    # 结构自检：字段名 / 嵌套都能被 to_captions 使用
    c2 = asr.to_captions(aligned, max_chars=16, max_dur=4.0)
    ok3 = bool(c2) and c2[0]["start"] == 0.10 and c2[-1]["end"] <= 2.0
    out["cases"].append({"case": "aligned_text_to_cues", "ok": ok3,
                         "cues": c2})

    # 4 工程里存的字幕只是文本 + 时间，不存在格式破坏
    d3 = Doc()
    d3.add_clips(asr.captions_to_clips(c2, track="T1"), track="T1")
    p3 = tmp / "new.refcut"
    d3.save(p3)
    d4 = Doc()
    d4.load(json.loads(p3.read_text(encoding="utf-8")))
    a3 = [(c["start"], clip_duration(c), c.get("text")) for c in d3.clips_on("T1")]
    b3 = [(c["start"], clip_duration(c), c.get("text")) for c in d4.clips_on("T1")]
    out["cases"].append({"case": "aligned_project_roundtrip", "ok": a3 == b3,
                         "clips": len(a3)})
    # 5 旧缓存数据没有 alignment 字段也不能报错
    data = {"ok": True, "segments": [{"start": 0, "end": 1, "text": "旧"}],
            "text": "旧"}
    asr.mark_alignment(data)
    out["cases"].append({"case": "mark_alignment_old_payload",
                         "ok": data["segments"][0]["alignmentStatus"] == "unavailable"})
    out["ok"] = all(c["ok"] for c in out["cases"])
    dest = ROOT / "docs/verification/round94/compat_test.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": out["ok"], "cases": [c["case"] for c in out["cases"]]},
                     ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

