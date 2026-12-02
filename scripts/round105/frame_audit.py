# -*- coding: utf-8 -*-
"""第105轮 P2 · 时间线帧坐标误差审计（只读，不改工程格式）。

TIMELINE-KERNEL.md 的结论：剪映内核把任何时间强制 round 到帧号。
RefCut 内部用秒/微秒，导出草稿时写微秒；剪映加载时会自己 round。
本脚本量的是「当前方案如果交给剪映，最多会偏多少」。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def audit(plan, fps=30.0):
    rows = []
    for s in plan.get("segments") or []:
        for key in ("sourceStart", "sourceEnd", "timelineStart", "timelineEnd"):
            t = float(s.get(key) or 0)
            frame = round(t * fps)
            snapped = frame / fps
            rows.append({"segment": s.get("eventId") or s.get("segmentId"),
                         "field": key, "seconds": round(t, 6),
                         "frame": frame,
                         "snapped": round(snapped, 6),
                         "errorMs": round(abs(t - snapped) * 1000, 3)})
    errs = [r["errorMs"] for r in rows]
    return {
        "fps": fps,
        "fields": len(rows),
        "maxErrorMs": max(errs) if errs else 0,
        "meanErrorMs": round(sum(errs) / len(errs), 3) if errs else 0,
        "overHalfFrameMs": sum(1 for x in errs if x > 500.0 / fps),
        "over8ms": sum(1 for x in errs if x > 8.0),
        "rows": rows,
        "decision": ("不把内部秒坐标改成帧坐标：导出仍写微秒，剪映加载时按帧 "
                     "round；当前最大误差 <= 半帧，且预览/导出共用同一套 compose "
                     "时间，强行改会破坏旧工程和精确切点。"),
    }


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "docs" / "verification" / "round104" / "real-4min" / "after-plan.json")
    plan = json.loads(src.read_text(encoding="utf-8"))
    fps = float(plan.get("fps") or 30.0)
    out = audit(plan, fps)
    out["source"] = str(src)
    dst = ROOT / "docs" / "verification" / "round105" / "frame-audit.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("source", "fps", "fields",
                                         "maxErrorMs", "meanErrorMs",
                                         "overHalfFrameMs", "over8ms")},
                     ensure_ascii=False))
    print(out["decision"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
