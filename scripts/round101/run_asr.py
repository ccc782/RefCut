# -*- coding: utf-8 -*-
"""第101轮：为长素材跑一次正式 ASR，产出 transcript JSON（不修改素材）。"""
import argparse, json, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
from core import asr  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("video")
ap.add_argument("--size", default="whisper-gpu")
ap.add_argument("--out", default=None)
ap.add_argument("--force", action="store_true")
a = ap.parse_args()
out = Path(a.out) if a.out else Path(a.video).with_suffix(".transcript.json")
t0 = time.time()
last = [0.0]
def prog(msg):
    now = time.time()
    if now - last[0] > 5:
        last[0] = now
        print("[%7.1fs] %s" % (now - t0, msg), flush=True)
r = asr.transcribe(a.video, size=a.size, progress=prog, force=a.force)
segs = r.get("segments") or []
payload = {
    "video": a.video,
    "engine": r.get("engine") or a.size,
    "device": r.get("device"),
    "model": r.get("model"),
    "elapsedSeconds": round(time.time() - t0, 1),
    "count": len(segs),
    "segments": segs,
}
out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
meta = {k: v for k, v in payload.items() if k != "segments"}
meta["out"] = str(out)
print(json.dumps(meta, ensure_ascii=False, indent=1), flush=True)
