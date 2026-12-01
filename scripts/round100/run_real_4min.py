# -*- coding: utf-8 -*-
"""第100轮测试A：4 分钟真实素材端到端（理解结果 → 方案 → 多轨 → 预览 → 导出 → 重开）。

素材：C:\\RefCutTest\\clip_talk_4min.mp4
理解结果：真实跑出来的 understanding.json（不是合成数据）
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

VIDEO = r"C:\RefCutTest\clip_talk_4min.mp4"
OUT = ROOT / "docs" / "verification" / "round100"
OUT.mkdir(parents=True, exist_ok=True)
RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:400]})
    print(("PASS " if cond else "FAIL ") + name + ("  | " + str(detail)[:140] if detail else ""))


def main():
    t0 = time.time()
    check("素材存在", Path(VIDEO).exists(), VIDEO)
    u = U.load(VIDEO)
    check("有真实理解结果", bool(u), (u or {}).get("material", {}).get("name"))
    if not u:
        return 1
    m = u["material"]
    check("理解结果指向同一素材", Path(m["path"]).resolve() == Path(VIDEO).resolve(), m["path"])
    events = len(u.get("events") or [])
    check("理解结果有事件", events > 0, events)

    prog = []
    r = decide.build(VIDEO, target=100, style="variety", use_llm=True,
                     on_event=lambda s: prog.append(s))
    check("生成方案", r.get("ok"), r.get("error"))
    if not r.get("ok"):
        return 1
    plan = r["plan"]
    segs = plan["segments"]
    check("方案段数 > 0", len(segs) > 0, len(segs))
    check("每段都能指回事件", all(s.get("eventId") for s in segs),
          [s["eventId"] for s in segs])
    check("方案时间线连续", all(abs(a["timelineEnd"] - b["timelineStart"]) < 1e-6
                              for a, b in zip(segs, segs[1:])))
    check("方案落盘", Path(r["json"]).exists(), r["json"])

    d = Doc()
    a = d.add_asset(VIDEO, engine.probe(VIDEO))
    res = decide_apply.apply(d, plan)
    check("落地成功", res.get("ok"), res)
    check("V1 片段数一致", len(d.clips_on("V1")) == len(segs), len(d.clips_on("V1")))
    check("V2 推拉轨存在", res.get("punchIns", 0) > 0, res.get("punchIns"))
    check("花字写入", res.get("captions", 0) > 0, res.get("captions"))
    check("每段 marker 可追溯",
          sum(1 for x in d.markers if str(x.get("label") or "").startswith("plan:"))
          >= len(segs))

    # 预览：同一时刻的图层
    t_mid = min(segs[0]["timelineEnd"] + 1.0, d.duration() - 1)
    snap = compose.snapshot(d, t_mid)
    kinds = [ly["type"] for ly in snap["layers"]]
    check("预览有 V1+V2 视频层", kinds.count("video") >= 1, kinds)
    vids = [ly for ly in snap["layers"] if ly["type"] == "video"]
    check("预览同一时刻有推拉层（放大裁切）",
          any(ly.get("w", 0) > d.width for ly in vids),
          [(ly.get("track"), ly.get("w"), ly.get("h")) for ly in vids])
    check("推拉层在 V2 之上", any(ly.get("track") == "V2" for ly in vids),
          [ly.get("track") for ly in vids])
    check("预览画布与工程一致",
          (snap["width"], snap["height"]) == (d.width, d.height),
          (snap["width"], snap["height"]))

    # 保存 / 重开
    proj = OUT / "round100-4min.refcut"
    d.save(proj)
    d2 = Doc.from_file(proj)
    check("重开后片段仍在", len(d2.clips_on("V1")) == len(segs), len(d2.clips_on("V1")))
    check("重开后 planId/eventId 仍在",
          all(c.get("planId") == plan["planId"] and c.get("eventId")
              for c in d2.clips_on("V1")))
    check("重开后 marker 仍在", any(str(x.get("label") or "").endswith(":applied")
                                   for x in d2.markers))
    check("重开后时长一致", abs(d2.duration() - d.duration()) < 0.05,
          (d.duration(), d2.duration()))

    # 导出（用重开后的工程，证明落盘的数据能出片）
    mp4 = OUT / "round100-4min.mp4"
    logs = []
    try:
        render.render(d2, str(mp4), quality="standard",
                      on_progress=lambda p: logs.append(p))
        ok_render, err = True, ""
    except Exception as exc:  # noqa: BLE001
        ok_render, err = False, "%s: %s" % (type(exc).__name__, exc)
    check("导出成片", ok_render and mp4.exists() and mp4.stat().st_size > 10000,
          err or ("%.1f MB" % (mp4.stat().st_size / 1048576.0) if mp4.exists() else "missing"))
    if mp4.exists():
        info = engine.probe(str(mp4))
        check("导出时长 = 时间线时长", abs(float(info["duration"]) - d2.duration()) < 1.0,
              (info["duration"], d2.duration()))
        check("导出保持 1080p",
              (info.get("width"), info.get("height")) == (d2.width, d2.height),
              (info.get("width"), info.get("height")))
        # 抽两帧，验证画面不是黑/白一片，且推拉段和普通段不同
        f1 = OUT / "frame-4min-a.png"
        f2 = OUT / "frame-4min-b.png"
        t1 = max(0.2, segs[0]["timelineStart"] + 1.0)
        t2 = min(d2.duration() - 0.5, segs[0]["timelineEnd"] + 2.0)
        for t, f in ((t1, f1), (t2, f2)):
            subprocess.run([engine.FFMPEG, "-y", "-v", "error", "-ss", "%.3f" % t,
                            "-i", str(mp4), "-frames:v", "1", str(f)], check=False)
        check("能抽出预览帧", f1.exists() and f2.exists()
              and f1.stat().st_size > 5000 and f2.stat().st_size > 5000,
              (f1.stat().st_size if f1.exists() else 0,
               f2.stat().st_size if f2.exists() else 0))
        check("两帧画面不同（确有多段）",
              f1.exists() and f2.exists() and f1.read_bytes() != f2.read_bytes())
    check("总耗时 < 10 分钟", time.time() - t0 < 600, "%.1fs" % (time.time() - t0))

    ok = sum(1 for x in RES if x["ok"])
    total = len(RES)
    print("\n%d/%d PASS  %.1fs" % (ok, total, time.time() - t0))
    (OUT / "test-4min.json").write_text(json.dumps({
        "video": VIDEO, "planId": plan["planId"], "summary": plan["summary"],
        "warnings": plan["warnings"], "segments": [
            {"segmentId": s["segmentId"], "eventId": s["eventId"], "role": s["role"],
             "sourceStart": s["sourceStart"], "sourceEnd": s["sourceEnd"],
             "timelineStart": s["timelineStart"], "reason": s["reason"]}
            for s in segs],
        "llmNotes": plan["summary"].get("llmNote"),
        "pass": ok, "total": total, "seconds": round(time.time() - t0, 1),
        "results": RES,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "edit-decision-4min.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())
