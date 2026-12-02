# -*- coding: utf-8 -*-
"""第103轮 · 预览与导出一致性（真实工程，不合成）。

检查：
  · render.preview() 与 render.render() 是否同一套合成（抽帧 SSIM / 平均误差）；
  · 导出分辨率 / 帧率 / 时长是否正确；
  · 导出中是否有黑帧；
  · export_frame()（Agent 的 preview_frames 工具）与播放器预览是否一致
    —— 这个函数只抓最上层视频原始帧，不带字幕/花字/推拉，差异要如实记录。

用法：python -X utf8 scripts/round103/preview_export_check.py
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import engine                                  # noqa: E402
from core.doc import Doc                       # noqa: E402
from core import decide, decide_apply          # noqa: E402
from core import render                        # noqa: E402
from core import understanding as U            # noqa: E402

VIDEO = r"C:\RefCutTest\clip_talk_4min.mp4"
OUT = ROOT / "docs" / "verification" / "round103" / "preview-export"


def ssim(a, b):
    p = subprocess.run(
        [engine.FFMPEG, "-hide_banner", "-i", str(a), "-i", str(b),
         "-lavfi", "ssim", "-f", "null", "-"],
        capture_output=True, text=True)
    for line in (p.stderr or "").splitlines():
        if "SSIM" in line and "All:" in line:
            try:
                return float(line.split("All:")[1].split()[0])
            except Exception:  # noqa: BLE001
                pass
    return None


def mad(a, b):
    """平均绝对差（0-255）。用 ffmpeg 转 raw 后 numpy 算。"""
    import numpy as np
    def raw(p):
        q = subprocess.run([engine.FFMPEG, "-v", "error", "-i", str(p),
                            "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True)
        return np.frombuffer(q.stdout, dtype=np.uint8).astype("int16")
    x, y = raw(a), raw(b)
    n = min(len(x), len(y))
    if n == 0:
        return None
    return round(float(abs(x[:n] - y[:n]).mean()), 2)


def lum(p):
    import numpy as np
    q = subprocess.run([engine.FFMPEG, "-v", "error", "-i", str(p),
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                       capture_output=True)
    a = np.frombuffer(q.stdout, dtype=np.uint8)
    return round(float(a.mean()), 1) if a.size else None


def frame(src, t, dst):
    subprocess.run([engine.FFMPEG, "-y", "-v", "error", "-ss", "%.3f" % t,
                    "-i", str(src), "-frames:v", "1", str(dst)], check=False)
    return dst.exists() and dst.stat().st_size > 3000


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    res = []

    def check(name, ok, detail=""):
        res.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})
        print(("PASS " if ok else "FAIL ") + name
              + ("  | " + str(detail)[:150] if detail else ""), flush=True)

    u = U.load(VIDEO)
    check("有真实理解结果", bool(u), (u or {}).get("material", {}).get("name"))
    if not u:
        return 1
    r = decide.build(VIDEO, target=100, style="variety", use_llm=False,
                     record=False)
    check("生成方案", r.get("ok"), r.get("error"))
    if not r.get("ok"):
        return 1
    plan = r["plan"]
    d = Doc()
    d.add_asset(VIDEO, engine.probe(VIDEO))
    ap = decide_apply.apply(d, plan)
    check("方案落地到多轨工程", ap.get("ok"), ap)
    proj = OUT / "preview-export.refcut"
    d.save(proj)
    check("工程保存", proj.exists(), proj)
    check("工程有 V1/V2/字幕轨",
          len(d.clips_on("V1")) > 0 and len(d.clips_on("T1")) > 0,
          {"V1": len(d.clips_on("V1")), "V2": len(d.clips_on("V2")),
           "T1": len(d.clips_on("T1"))})

    prev = OUT / "preview.mp4"
    exp = OUT / "export.mp4"
    t0 = time.time()
    render.preview(d, str(prev), max_width=960)
    t_prev = round(time.time() - t0, 1)
    t0 = time.time()
    render.render(d, str(exp), width=960, height=540, quality="standard")
    t_exp = round(time.time() - t0, 1)
    check("预览生成", prev.exists() and prev.stat().st_size > 20000,
          "%.1fs %.1fMB" % (t_prev, prev.stat().st_size / 1048576.0))
    check("导出生成", exp.exists() and exp.stat().st_size > 20000,
          "%.1fs %.1fMB" % (t_exp, exp.stat().st_size / 1048576.0))

    ip = engine.probe(str(prev))
    ie = engine.probe(str(exp))
    check("预览/导出时长一致",
          abs(float(ip["duration"]) - float(ie["duration"])) < 0.5,
          (ip["duration"], ie["duration"]))
    check("导出分辨率=请求值",
          (ie.get("width"), ie.get("height")) == (960, 540),
          (ie.get("width"), ie.get("height")))
    check("导出帧率=工程帧率", abs(float(ie.get("fps") or 0) - float(d.fps or 30)) < 0.6,
          (ie.get("fps"), d.fps))

    dur = min(float(ie["duration"]), d.duration())
    marks = [max(0.5, dur * 0.15), dur * 0.5, max(0.5, dur - 1.0)]
    rows = []
    for i, t in enumerate(marks):
        fa = OUT / ("prev-%d.png" % i)
        fb = OUT / ("exp-%d.png" % i)
        ok1 = frame(prev, t, fa)
        ok2 = frame(exp, t, fb)
        s = ssim(fa, fb) if ok1 and ok2 else None
        m = mad(fa, fb) if ok1 and ok2 else None
        rows.append({"t": round(t, 2), "ssim": s, "mad": m,
                     "prevLum": lum(fa) if ok1 else None,
                     "expLum": lum(fb) if ok2 else None})
    check("三个时间点都能抽帧", all(r["ssim"] is not None for r in rows), rows)
    check("预览 vs 导出 SSIM ≥ 0.90（同构图，仅编码差异）",
          all((r["ssim"] or 0) >= 0.90 for r in rows),
          [(r["t"], r["ssim"]) for r in rows])
    check("预览 vs 导出平均像素差 ≤ 12",
          all((r["mad"] or 99) <= 12 for r in rows),
          [(r["t"], r["mad"]) for r in rows])

    # 黑帧：导出里等距抽 8 帧，亮度不能接近 0
    blacks = []
    for i in range(8):
        t = max(0.2, dur * (i + 0.5) / 8)
        f = OUT / ("scan-%d.png" % i)
        if frame(exp, t, f):
            L = lum(f)
            if L is not None and L < 8:
                blacks.append({"t": round(t, 2), "lum": L})
    check("导出没有黑帧", not blacks, blacks)

    # export_frame（Agent 抽帧工具）与预览是否一致
    diffs = []
    for i, t in enumerate(marks):
        ef = OUT / ("ef-%d.png" % i)
        got = render.export_frame(d, t, str(ef), width=960)
        if not got:
            diffs.append({"t": t, "error": "export_frame 返回空"})
            continue
        pf = OUT / ("prev-%d.png" % i)
        diffs.append({"t": round(t, 2), "ssim": ssim(ef, pf),
                      "mad": mad(ef, pf)})
    check("export_frame 抽到了帧（工具可用）",
          all("ssim" in x for x in diffs), diffs)
    worst = min([x.get("ssim") or 0 for x in diffs] or [0])

    doc = {
        "schema": "refcut.round103.preview-export/1",
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "project": str(proj), "duration": round(d.duration(), 2),
        "previewSeconds": t_prev, "exportSeconds": t_exp,
        "preview": {"size": prev.stat().st_size, "probe": ip},
        "export": {"size": exp.stat().st_size, "probe": ie},
        "frames": rows, "blackFrames": blacks,
        "exportFrameVsPreview": diffs,
        "exportFrameWorstSsim": worst,
        "note": ("export_frame 只取最上层视频原始帧，不含字幕/花字/推拉/转场；"
                 "它与播放器预览（整条 preview.mp4）不是同一条链路。"),
        "results": res,
    }
    (OUT / "preview-export.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for x in res if x["ok"])
    print("\n%d/%d PASS" % (ok, len(res)))
    return 0 if ok == len(res) else 1


if __name__ == "__main__":
    sys.exit(main())
