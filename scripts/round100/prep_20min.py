# -*- coding: utf-8 -*-
"""第100轮测试B准备：20 分钟真实素材 → 转写 → 素材理解。

只跑一次，结果落盘。之后 decide 直接读 understanding.json。
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr, understanding as U  # noqa: E402
import engine  # noqa: E402

VIDEO = r"C:\RefCutTest\v20.mp4"
OUT = ROOT / "docs" / "verification" / "round100"
OUT.mkdir(parents=True, exist_ok=True)


def log(msg):
    line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    with open(OUT / "prep20.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main():
    t0 = time.time()
    info = engine.probe(VIDEO)
    log("probe %s dur=%.1fs %sx%s" % (VIDEO, info.get("duration") or 0,
                                      info.get("width"), info.get("height")))
    mater = U.material_info(VIDEO)
    d = U.store_dir(mater)
    tp = d / "transcript.json"
    segs = []
    if tp.exists():
        segs = json.loads(tp.read_text(encoding="utf-8")).get("segments") or []
        log("复用转写 %d 句" % len(segs))
    if not segs:
        log("开始转写（auto 引擎）…")
        r = asr.transcribe(VIDEO, progress=lambda m: log("asr " + str(m)))
        if not r.get("ok"):
            log("ASR 失败：%s" % r.get("error"))
        segs = r.get("segments") or []
        tp.write_text(json.dumps({"segments": segs}, ensure_ascii=False),
                      encoding="utf-8")
        log("转写完成 %d 句，用时 %.1fs" % (len(segs), time.time() - t0))
    if not segs:
        log("没有台词，继续只做画面理解")

    log("开始素材理解（tier=auto, deep=True）…")
    u = U.analyze(VIDEO, transcript=segs or None, tier="auto",
                  deep=True, link=True,
                  progress=lambda m: log("und " + str(m)))
    log("理解完成：%d 事件 / %d 窗口，用时 %.1fs"
        % (len(u.get("events") or []), len(u.get("windows") or []),
           time.time() - t0))
    with open(OUT / "prep20-summary.json", "w", encoding="utf-8") as f:
        json.dump({"material": u.get("material"),
                   "events": len(u.get("events") or []),
                   "windows": len(u.get("windows") or []),
                   "utterances": len(u.get("utterances") or []),
                   "seconds": round(time.time() - t0, 1)},
                  f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
