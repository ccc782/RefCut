# -*- coding: utf-8 -*-
"""第101轮真实素材理解 runner（不调用 ASR，不改原始素材）。"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import understanding as U  # noqa: E402

OUT = ROOT / "docs" / "verification" / "round101"


def _count(items):
    out = {}
    for x in items:
        out[str(x)] = out.get(str(x), 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--transcript", default="auto")
    ap.add_argument("--out-root", default=None)
    ap.add_argument("--tier", default="auto")
    ap.add_argument("--max-windows", type=int, default=None)
    ap.add_argument("--no-recall", action="store_true")
    ap.add_argument("--no-deep", action="store_true")
    ap.add_argument("--no-link", action="store_true")
    ap.add_argument("--tag", default="")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    segs = None
    if a.transcript == "auto":
        old = U.load(a.video, a.out_root)
        if old:
            segs = [{"start": x["start"], "end": x["end"], "text": x["text"]}
                    for x in (old.get("utterances") or [])]
            print("transcript: %d 句（来自已有理解结果）" % len(segs), flush=True)
    elif a.transcript:
        segs = U.normalize_transcript(a.transcript)

    t0 = time.time()

    def prog(msg):
        print("[%6.1fs] %s" % (time.time() - t0, msg), flush=True)

    res = U.analyze(
        a.video, transcript=segs, out_root=a.out_root, tier=a.tier,
        max_windows=a.max_windows, deep=not a.no_deep, link=not a.no_link,
        recall=not a.no_recall, force=a.force, progress=prog,
    )
    tag = a.tag or Path(a.video).stem
    OUT.mkdir(parents=True, exist_ok=True)
    src = U.store_dir(res["material"], a.out_root) / "understanding.json"
    dst = OUT / ("understanding-%s-after.json" % tag)
    shutil.copy2(src, dst)
    stats = {
        "tag": tag,
        "video": a.video,
        "duration": res["material"]["duration"],
        "wallSeconds": round(time.time() - t0, 1),
        "windows": res["coverage"]["windowsTotal"],
        "analyzedWindows": res["coverage"]["windowsAnalyzed"],
        "coverageRatio": res["coverage"]["coverageRatio"],
        "analysisComplete": res.get("analysisComplete"),
        "unprocessedRanges": res["coverage"]["unprocessedRanges"],
        "events": len(res.get("events") or []),
        "eventTypes": _count(x.get("type") for x in res.get("events") or []),
        "groups": len(res.get("eventGroups") or []),
        "persons": len(res.get("persons") or []),
        "speakers": len(res.get("speakers") or []),
        "recall": res.get("recall"),
        "valueSummary": res.get("valueSummary"),
        "cost": res.get("cost"),
        "path": str(dst),
    }
    (OUT / ("stats-%s.json" % tag)).write_text(
        json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
