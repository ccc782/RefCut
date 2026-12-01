# -*- coding: utf-8 -*-
"""Convert Whisper output to Simplified Chinese and re-run CTC alignment.

Whisper medium returns Traditional characters on one channel; the SenseVoice CTC
vocabulary is Simplified, so forced alignment collapses. This script only
post-processes the saved ASR result - no core code is modified.
"""
import copy
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE.parent.parent.parent / "app"))

from zhconv import convert  # noqa: E402

from core import align  # noqa: E402


def main():
    for ch in ("L", "R"):
        src = BASE / "asr_run" / "results" / ("whisper-gpu_%s.json" % ch)
        data = json.loads(src.read_text(encoding="utf-8"))
        segs = copy.deepcopy(data["result"]["segments"])
        converted = 0
        for s in segs:
            new = convert(s["text"], "zh-cn")
            if new != s["text"]:
                converted += 1
            s["text"] = new
            s.pop("words", None)
            s.pop("alignmentChars", None)
            s.pop("phrases", None)
        wav = BASE / "asr_run" / "audio" / ("ch%s_peaknorm.wav" % ch)
        meta = align.align_segments(str(wav), segs, source=str(wav))
        out = dict(data)
        out["result"] = dict(data["result"])
        out["result"]["segments"] = segs
        out["result"]["alignment"] = meta
        out["result"]["text"] = "".join(s["text"] for s in segs)
        out["postprocess"] = {
            "t2s": "zhconv.convert(text, 'zh-cn')",
            "segments_changed": converted,
            "realign": "core.align.align_segments on the same channel wav",
        }
        dst = BASE / "asr_run" / "results" / ("whisper-gpu_%s_t2s.json" % ch)
        dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(ch, json.dumps({
            "segments_changed": converted,
            "aligned": meta.get("aligned"),
            "partial": meta.get("partial"),
            "failed": meta.get("failed"),
            "status": meta.get("status"),
        }, ensure_ascii=True))


if __name__ == "__main__":
    main()
