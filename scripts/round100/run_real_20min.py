# -*- coding: utf-8 -*-
"""第100轮测试B：20 分钟真实素材端到端。

前置：scripts/round100/prep_20min.py 已经跑完（转写 + 素材理解）。
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core.doc import Doc                  # noqa: E402
from core import decide, decide_apply     # noqa: E402
from core import compose, render          # noqa: E402
from core import understanding as U       # noqa: E402
import engine                             # noqa: E402

VIDEO = r"C:\RefCutTest\v20.mp4"
OUT = ROOT / "docs" / "verification" / "round100"
RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name + ("  | " + str(detail)[:140] if detail else ""))


def main():
    t0 = time.time()
    u = U.load(VIDEO)
    check("20min 有理解结果", bool(u), (u or {}).get("material", {}).get("name"))
    if not u:
        return 1
    m = u["material"]
    check("时长约 20 分钟", abs(float(m["duration"]) - 1200) < 30, m["duration"])
    ne = len(u.get("events") or [])
    check("事件数 > 0", ne > 0, ne)
    check("台词数 > 0", len(u.get("utterances") or []) > 0,
          len(u.get("utterances") or []))

    prog = []
    r = decide.build(VIDEO, target=180, style="variety", use_llm=True,
                     on_event=lambda s: prog.append(s))
    check("生成方案", r.get("ok"), r.get("error"))
    if not r.get("ok"):
        return 1
    plan = r["plan"]
    segs = plan["segments"]
    check("每段带 eventId", all(s.get("eventId") for s in segs),
          [s["eventId"] for s in segs][:8])
    check("时间线连续", all(abs(a["timelineEnd"] - b["timelineStart"]) < 1e-6
                           for a, b in zip(segs, segs[1:])))
    check("时长接近 180 秒（±30%）", abs(plan["summary"]["duration"] - 180) <= 54,
          plan["summary"]["duration"])

    d = Doc()
    d.add_asset(VIDEO, engine.probe(VIDEO))
    res = decide_apply.apply(d, plan)
    check("落地成功", res.get("ok"), res)
    check("V1 段数一致", len(d.clips_on("V1")) == len(segs), len(d.clips_on("V1")))
    check("有推拉", res.get("punchIns", 0) > 0, res.get("punchIns"))
    check("有花字", res.get("captions", 0) > 0, res.get("captions"))

    t_mid = min(segs[-1]["timelineStart"] + 1.0, d.duration() - 1)
    snap = compose.snapshot(d, t_mid)
    check("预览有图层", len(snap["layers"]) >= 1,
          [(x["type"], x.get("track")) for x in snap["layers"]])

    proj = OUT / "round100-20min.refcut"
    d.save(proj)
    d2 = Doc.from_file(proj)
    check("重开后片段/planId 保留",
          len(d2.clips_on("V1")) == len(segs)
          and all(c.get("planId") == plan["planId"] for c in d2.clips_on("V1")))

    mp4 = OUT / "round100-20min.mp4"
    ok_render, err = True, ""
    try:
        render.render(d2, str(mp4), quality="standard")
    except Exception as exc:  # noqa: BLE001
        ok_render, err = False, "%s: %s" % (type(exc).__name__, exc)
    check("导出成片", ok_render and mp4.exists() and mp4.stat().st_size > 10000,
          err or ("%.1f MB" % (mp4.stat().st_size / 1048576.0) if mp4.exists() else "missing"))
    if mp4.exists():
        info = engine.probe(str(mp4))
        check("导出时长 = 时间线", abs(float(info["duration"]) - d2.duration()) < 1.0,
              (info["duration"], d2.duration()))
        check("保持 1080p", (info.get("width"), info.get("height")) == (d2.width, d2.height),
              (info.get("width"), info.get("height")))

    ok = sum(1 for x in RES if x["ok"])
    total = len(RES)
    print("\n%d/%d PASS  %.1fs" % (ok, total, time.time() - t0))
    (OUT / "test-20min.json").write_text(json.dumps({
        "video": VIDEO, "planId": plan["planId"], "summary": plan["summary"],
        "warnings": plan["warnings"], "eventCount": ne,
        "segments": [{"segmentId": s["segmentId"], "eventId": s["eventId"],
                      "role": s["role"], "sourceStart": s["sourceStart"],
                      "sourceEnd": s["sourceEnd"], "timelineStart": s["timelineStart"],
                      "reason": s["reason"]} for s in segs],
        "pass": ok, "total": total, "seconds": round(time.time() - t0, 1),
        "results": RES,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "edit-decision-20min.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
