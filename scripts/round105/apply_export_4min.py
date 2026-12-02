# -*- coding: utf-8 -*-
"""第105轮 · 把已保存的 4 分钟方案落到多轨工程、重开并导出。

不重新跑理解/决策，只验证方案 JSON 能进入真实时间线、保存恢复和导出。
大文件写到 C:/RefCutTest，仓库只留探针 JSON 和一张小截图。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core.doc import Doc                        # noqa: E402
from core import decide_apply, render            # noqa: E402
import engine                                    # noqa: E402

VIDEO = r"C:\RefCutTest\clip_talk_4min.mp4"
PLAN = ROOT / "docs" / "verification" / "round105" / "real-4min" / "after105-run1-plan.json"
OUT = ROOT / "docs" / "verification" / "round105" / "real-4min"
WORK = Path(tempfile.gettempdir()) / "refcut105-export"
RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:180] if detail else ""), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=VIDEO)
    ap.add_argument("--plan", default=str(PLAN))
    ap.add_argument("--tag", default="")
    ap.add_argument("--work", default=str(WORK))
    ap.add_argument("--outdir", default="")
    a = ap.parse_args()
    video, plan_path = a.video, Path(a.plan)
    work = Path(a.work)
    out = Path(a.outdir) if a.outdir else OUT
    out.mkdir(parents=True, exist_ok=True)
    suffix = ("-" + a.tag) if a.tag else ""
    t0 = time.time()
    work.mkdir(parents=True, exist_ok=True)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if "plan" in plan:
        plan = plan["plan"]
    d = Doc()
    d.add_asset(video, engine.probe(video))
    res = decide_apply.apply(d, plan)
    segs = plan.get("segments") or []
    check("方案落地", res.get("ok"), res)
    check("V1 片段数=方案段数", len(d.clips_on("V1")) == len(segs),
          (len(d.clips_on("V1")), len(segs)))
    check("多轨结构保留", {"V1", "V2"} <= {t["id"] for t in d.tracks},
          [t["id"] for t in d.tracks])
    check("时间线时长=方案时长",
          abs(d.duration() - float(plan["summary"]["duration"])) < 0.06,
          (d.duration(), plan["summary"]["duration"]))

    proj = work / ("round105%s.refcut" % suffix)
    d.save(proj)
    d2 = Doc.from_file(proj)
    check("保存重开片段数一致", len(d2.clips_on("V1")) == len(segs),
          len(d2.clips_on("V1")))
    check("重开 planId/eventId 仍在",
          all(c.get("planId") == plan["planId"] and c.get("eventId")
              for c in d2.clips_on("V1")))
    check("重开时长一致", abs(d2.duration() - d.duration()) < 0.05,
          (d2.duration(), d.duration()))

    mp4 = work / ("round105%s.mp4" % suffix)
    err = ""
    try:
        render.render(d2, str(mp4), quality="standard")
    except Exception as exc:  # noqa: BLE001
        err = "%s: %s" % (type(exc).__name__, exc)
    check("导出成片", not err and mp4.exists() and mp4.stat().st_size > 10000,
          err or ("%.1f MB" % (mp4.stat().st_size / 1048576.0)
                  if mp4.exists() else "missing"))
    info = engine.probe(str(mp4)) if mp4.exists() else {}
    if info:
        check("成片时长=时间线",
              abs(float(info["duration"]) - d2.duration()) < 1.0,
              (info["duration"], d2.duration()))
        check("成片保持 1080p",
              (info.get("width"), info.get("height")) == (d2.width, d2.height),
              (info.get("width"), info.get("height")))
        frame = out / ("apply-export-frame%s.jpg" % suffix)
        subprocess.run([engine.FFMPEG, "-y", "-v", "error",
                        "-ss", "%.3f" % max(0.3, float(segs[0]["timelineStart"]) + 1.0),
                        "-i", str(mp4), "-frames:v", "1", "-q:v", "3",
                        str(frame)], check=False)
        check("成片画面非黑屏", frame.exists() and frame.stat().st_size > 3000,
              frame.stat().st_size if frame.exists() else 0)
    summary = {"total": len(RES), "passed": sum(1 for x in RES if x["ok"]),
               "failed": sum(1 for x in RES if not x["ok"]),
               "seconds": round(time.time() - t0, 1),
               "planId": plan.get("planId"), "checks": RES}
    (out / ("apply-export%s.json" % suffix)).write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("total", "passed", "failed",
                                             "seconds")}, ensure_ascii=False))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
