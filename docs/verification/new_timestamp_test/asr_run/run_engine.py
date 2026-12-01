# -*- coding: utf-8 -*-
"""Run one RefCut ASR engine on one channel and dump the raw result.

usage: python run_engine.py <whisper-gpu|sensevoice> <L|R> [model]
Reads asr_run/audio/ch?_peaknorm.wav, writes asr_run/results/<engine>_<ch>.json
"""
import json
import sys
import time
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE.parent.parent.parent / "app"))


def main():
    engine = sys.argv[1]
    ch = sys.argv[2]
    model = sys.argv[3] if len(sys.argv) > 3 else "medium"
    wav = BASE / "asr_run" / "audio" / ("ch%s_peaknorm.wav" % ch)
    assert wav.exists(), wav

    from core import asr_gpu, asr_sense

    t0 = time.perf_counter()
    if engine == "whisper-gpu":
        res = asr_gpu.transcribe(str(wav), size=model, language="zh",
                                 progress=lambda m: print("[prog]", m, flush=True))
    elif engine == "sensevoice":
        res = asr_sense.transcribe(str(wav))
    else:
        raise SystemExit("unknown engine " + engine)
    wall = time.perf_counter() - t0

    out = {
        "engine": engine,
        "model": model,
        "channel": ch,
        "audio": str(wav.relative_to(BASE)).replace("\\", "/"),
        "wall_seconds": round(wall, 2),
        "result": res,
    }
    dst = BASE / "asr_run" / "results" / ("%s_%s.json" % (engine, ch))
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    segs = res.get("segments") or []
    print(json.dumps({
        "ok": res.get("ok"),
        "wall_s": round(wall, 1),
        "segments": len(segs),
        "chars": sum(len(s.get("text", "")) for s in segs),
        "words": sum(len(s.get("words") or []) for s in segs),
        "error": res.get("error"),
    }, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
