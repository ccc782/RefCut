# -*- coding: utf-8 -*-
"""第101轮端到端（可换素材/目标）：理解 → 决策 → 多轨 → 预览 → 导出 → 重开。"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core.doc import Doc                    # noqa: E402
from core import compose, decide, decide_apply, render  # noqa: E402
from core import understanding as U         # noqa: E402
import engine                               # noqa: E402

OUT = ROOT / "docs" / "verification" / "round101"
RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:160] if detail else ""), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=r"C:\RefCutTest\clip_talk_4min.mp4")
    ap.add_argument("--target", type=int, default=100)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--tag", default="4min")
    ap.add_argument("--render", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    u = U.load(a.video)
    check("有完整理解结果", bool(u) and u.get("analysisComplete") is True,
          (u or {}).get("coverage", {}).get("coverageRatio"))
    check("理解覆盖全片", (u or {}).get("coverage", {}).get("complete") is True,
          (u or {}).get("coverage", {}).get("windowsAnalyzed"))
    ev_end = max([e["end"] for e in (u or {}).get("events") or []] or [0])
    check("事件覆盖到片尾", ev_end > (u or {}).get("material", {}).get("duration", 0) * 0.8,
          round(ev_end, 1))

    r = decide.build(a.video, target=a.target, style=a.style, use_llm=True,
                     on_event=lambda s: print("  " + s, flush=True))
    check("生成剪辑方案", r.get("ok"), r.get("error"))
    if not r.get("ok"):
        return 1
    plan = r["plan"]
    segs = plan["segments"]
    pool = plan.get("candidatePool") or {}
    check("方案段数 >= 2", len(segs) >= 2, len(segs))
    check("达成目标时长（>=85%）", plan["summary"]["duration"] >= a.target * 0.85,
          plan["summary"]["duration"])
    check("每段可追溯事件", all(s.get("eventId") for s in segs))
    check("每段带来源/叙事/价值证据",
          all((s.get("evidence") or {}).get("stage") for s in segs))
    check("候选池未静默截断", pool.get("truncated") is False, pool)
    check("理解未覆盖时不误报素材不足",
          not (plan.get("coverageLimited") and any("素材不足" in w for w in plan.get("warnings") or [])),
          plan.get("warnings"))
    check("方案落盘", Path(r["json"]).exists(), r["json"])

    d = Doc()
    d.add_asset(a.video, engine.probe(a.video))
    res = decide_apply.apply(d, plan)
    check("落成多轨工程", res.get("ok"), res)
    check("V1 片段数一致", len(d.clips_on("V1")) == len(segs),
          len(d.clips_on("V1")))
    check("V2 推拉层存在", res.get("punchIns", 0) > 0, res.get("punchIns"))
    check("花字写入", res.get("captions", 0) > 0, res.get("captions"))
    check("每段 marker 可追溯",
          sum(1 for x in d.markers if str(x.get("label") or "").startswith("plan:"))
          >= len(segs))

    t_mid = min(segs[0]["timelineEnd"] + 1.0, d.duration() - 1)
    snap = compose.snapshot(d, t_mid)
    kinds = [ly["type"] for ly in snap["layers"]]
    check("预览有视频层", kinds.count("video") >= 1, kinds)
    check("预览画布与工程一致",
          (snap["width"], snap["height"]) == (d.width, d.height))

    proj = OUT / ("round101-%s.refcut" % a.tag)
    d.save(proj)
    d2 = Doc.from_file(proj)
    check("重开片段仍在", len(d2.clips_on("V1")) == len(segs),
          len(d2.clips_on("V1")))
    check("重开 planId/eventId 仍在",
          all(c.get("planId") == plan["planId"] and c.get("eventId")
              for c in d2.clips_on("V1")))
    check("重开时长一致", abs(d2.duration() - d.duration()) < 0.05,
          (d.duration(), d2.duration()))

    if a.render:
        mp4 = OUT / ("round101-%s.mp4" % a.tag)
        try:
            render.render(d2, str(mp4), quality="standard")
            err = ""
        except Exception as exc:  # noqa: BLE001
            err = "%s: %s" % (type(exc).__name__, exc)
        check("导出成片", not err and mp4.exists() and mp4.stat().st_size > 10000,
              err or ("%.1f MB" % (mp4.stat().st_size / 1048576.0)
                      if mp4.exists() else "missing"))
        if mp4.exists():
            info = engine.probe(str(mp4))
            check("成片时长=时间线", abs(float(info["duration"]) - d2.duration()) < 1.0,
                  (info["duration"], d2.duration()))
            check("成片保持 1080p",
                  (info.get("width"), info.get("height")) == (d2.width, d2.height),
                  (info.get("width"), info.get("height")))
            f1 = OUT / ("round101-%s-frame-a.png" % a.tag)
            subprocess.run([engine.FFMPEG, "-y", "-v", "error",
                            "-ss", "%.3f" % max(0.3, segs[0]["timelineStart"] + 1.0),
                            "-i", str(mp4), "-frames:v", "1", str(f1)], check=False)
            check("成片画面非黑屏", f1.exists() and f1.stat().st_size > 8000,
                  f1.stat().st_size if f1.exists() else 0)

    summary = {"tag": a.tag, "target": a.target, "total": len(RES),
               "passed": sum(1 for x in RES if x["ok"]),
               "failed": sum(1 for x in RES if not x["ok"]),
               "seconds": round(time.time() - t0, 1), "checks": RES}
    (OUT / ("test-round101-e2e-%s.json" % a.tag)).write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.copy2(r["json"], OUT / ("edit-decision-%s.json" % a.tag))
    print(json.dumps({k: summary[k] for k in ("total", "passed", "failed",
                                             "seconds")}, ensure_ascii=False))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
