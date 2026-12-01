# -*- coding: utf-8 -*-
"""Run RefCut's CTC aligner on the SenseVoice transcript.

The product only aligns the whisper-gpu path today. SenseVoice already returns
Simplified text from the same acoustic model family, so aligning it should give
both the better transcript and real per-character times.
"""
import copy
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE.parent.parent.parent / "app"))

from core import align  # noqa: E402


def main():
    for ch in ("L", "R"):
        src = BASE / "asr_run" / "results" / ("sensevoice_%s.json" % ch)
        data = json.loads(src.read_text(encoding="utf-8"))
        segs = copy.deepcopy(data["result"]["segments"])
        for s in segs:
            s.pop("words", None)
        wav = BASE / "asr_run" / "audio" / ("ch%s_peaknorm.wav" % ch)
        meta = align.align_segments(str(wav), segs, source=str(wav))
        out = dict(data)
        out["result"] = dict(data["result"])
        out["result"]["segments"] = segs
        out["result"]["alignment"] = meta
        out["postprocess"] = {"realign": "core.align.align_segments on SenseVoice text"}
        dst = BASE / "asr_run" / "results" / ("sensevoice_%s_aligned.json" % ch)
        dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(ch, json.dumps({"aligned": meta.get("aligned"), "partial": meta.get("partial"),
                              "failed": meta.get("failed"), "status": meta.get("status"),
                              "seconds": meta.get("seconds")}, ensure_ascii=True))


if __name__ == "__main__":
    main()
