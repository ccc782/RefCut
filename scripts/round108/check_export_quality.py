# -*- coding: utf-8 -*-
"""第108轮导出质量检查：元数据、完整解码、首末帧、花字、推拉、接触表。

只读导出成片和工程文件，不重新渲染、不修改工程。
用法:
  python scripts/round108/check_export_quality.py \
    --video C:/RefCutTest/refcut108-60min-perclip/round105-r108-60min-perclip.mp4 \
    --project C:/RefCutTest/refcut108-60min-perclip/round105-r108-60min-perclip.refcut \
    --outdir docs/verification/round108/quality-60min
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import engine  # noqa: E402
from core.doc import clip_duration  # noqa: E402


def run(cmd, timeout=900):
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def ffprobe_json(path):
    p = run([engine.FFPROBE, "-v", "error", "-show_entries",
             "format=duration,size,bit_rate:stream=index,codec_type,"
             "codec_name,width,height,r_frame_rate,avg_frame_rate,"
             "duration,sample_rate,channels,nb_frames",
             "-of", "json", str(path)])
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[:500])
    return json.loads(p.stdout.decode("utf-8", "replace"))


def rate(value):
    try:
        num, den = str(value).split("/")
        return float(num) / float(den or 1)
    except Exception:
        return float(value or 0)


def frame_at(video, t, out_path):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    p = run([engine.FFMPEG, "-y", "-v", "error", "-ss", f"{max(0.0, t):.3f}",
             "-i", str(video), "-frames:v", "1", "-q:v", "2", str(out_path)])
    if p.returncode != 0 or not out_path.exists():
        raise RuntimeError("抽帧失败 t=%.3f: %s"
                           % (t, p.stderr.decode("utf-8", "replace")[:300]))
    img = cv2.imread(str(out_path), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError("读图失败: %s" % out_path)
    return img


def caption_score(img, frac=0.20):
    """底部白字强度：白色小连通块数量 + 白色像素数。

    背景里的白墙/白纸是大块连通域，花字是一串独立的小笔画块，
    所以只统计 2~90px 宽、8~70px 高的小块，避免被亮背景带偏。
    """
    h = img.shape[0]
    roi = img[int(h * (1.0 - frac)):]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    mask = (gray >= 195).astype(np.uint8) * 255
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
    small = px = 0
    for i in range(1, n):
        x, y, w, hh, area = stats[i]
        if 8 <= hh <= 70 and 2 <= w <= 90 and 15 <= area <= 3000:
            small += 1
            px += int(area)
    return {"small": small, "whitePx": px,
            "ratio": round(float((gray >= 195).mean()), 5)}


def mean_abs_diff(a, b):
    if a.shape != b.shape:
        b = cv2.resize(b, (a.shape[1], a.shape[0]))
    return float(cv2.absdiff(a, b).mean())


def zoom_fit(plain, scale):
    """把普通 1080p 帧按 center-crop + 放大还原成 1.12 推拉后的画面。"""
    h, w = plain.shape[:2]
    cw, ch = int(round(w / scale)), int(round(h / scale))
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    crop = plain[y0:y0 + ch, x0:x0 + cw]
    return cv2.resize(crop, (w, h), interpolation=cv2.INTER_LINEAR)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--label", default="")
    a = ap.parse_args()
    video = Path(a.video)
    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    doc = json.loads(Path(a.project).read_text(encoding="utf-8"))
    clips = doc.get("clips") or []
    W, H, fps = int(doc["width"]), int(doc["height"]), float(doc["fps"])
    total = float(doc.get("duration") or 0.0)
    checks = []

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:500]})
        print(("PASS " if ok else "FAIL ") + name
              + ("  | " + str(detail)[:220] if detail else ""), flush=True)

    t0 = time.time()
    check("成片存在且非0字节", video.exists() and video.stat().st_size > 10000,
          video.stat().st_size if video.exists() else "missing")

    info = ffprobe_json(video)
    streams = info.get("streams") or []
    vs = next((s for s in streams if s.get("codec_type") == "video"), {})
    aus = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fmt = info.get("format") or {}
    dur = float(fmt.get("duration") or 0)
    vdur = float(vs.get("duration") or 0)
    adur = float(aus.get("duration") or 0)
    vfps = rate(vs.get("avg_frame_rate") or vs.get("r_frame_rate"))
    check("视频流存在", bool(vs), vs.get("codec_name"))
    check("音频流存在", bool(aus), aus.get("codec_name"))
    check("分辨率=工程设置", (vs.get("width"), vs.get("height")) == (W, H),
          (vs.get("width"), vs.get("height"), W, H))
    check("帧率=工程设置", abs(vfps - fps) <= 0.05, (vfps, fps))
    check("成片时长=时间线", abs(dur - total) <= 0.5, (dur, total))
    check("音画时长一致", (not aus) or abs(adur - vdur) <= 0.3, (adur, vdur))

    # 完整解码：任何解码错误都会写到 stderr。
    err_path = out / "decode.stderr.txt"
    td = time.time()
    p = run([engine.FFMPEG, "-v", "error", "-i", str(video), "-f", "null", "-"],
            timeout=1800)
    decode_seconds = round(time.time() - td, 2)
    err_path.write_bytes(p.stderr or b"")
    check("FFmpeg 完整解码", p.returncode == 0 and len(p.stderr or b"") == 0,
          {"exit": p.returncode, "stderrBytes": len(p.stderr or b"")})

    # 首末帧
    first = frame_at(video, 0.3, out / "frame-first.jpg")
    last = frame_at(video, max(0.0, dur - 0.35), out / "frame-last.jpg")
    f_gray = cv2.cvtColor(first, cv2.COLOR_BGR2GRAY)
    l_gray = cv2.cvtColor(last, cv2.COLOR_BGR2GRAY)
    check("首帧非黑屏", float(f_gray.mean()) > 10 and float(f_gray.std()) > 8,
          {"mean": round(float(f_gray.mean()), 2),
           "std": round(float(f_gray.std()), 2)})
    check("末帧非黑屏/未截断", float(l_gray.mean()) > 10 and float(l_gray.std()) > 8,
          {"mean": round(float(l_gray.mean()), 2),
           "std": round(float(l_gray.std()), 2)})

    # 花字：每条字幕窗口内底部白字比例应显著高于窗口外对照帧。
    caps = [c for c in clips if c.get("track") == "T1" and c.get("text")]
    cap_rows = []
    for c in caps:
        start = float(c["start"])
        d = clip_duration(c)
        during_t = start + min(0.6, max(0.2, d * 0.35))
        if start + d + 0.6 <= dur:
            control_t = start + d + 0.6
        else:
            control_t = max(0.0, start - 0.6)
        img_d = frame_at(video, during_t, out / ("cap-%s-during.jpg" % c["id"]))
        img_c = frame_at(video, control_t, out / ("cap-%s-control.jpg" % c["id"]))
        sd = caption_score(img_d)
        sc = caption_score(img_c)
        ok = (sd["whitePx"] >= 1200
              and (sd["small"] - sc["small"] >= 8
                   or sd["whitePx"] - sc["whitePx"] >= 2500))
        cap_rows.append({"id": c["id"], "text": c.get("text"),
                         "during": round(during_t, 3),
                         "control": round(control_t, 3),
                         "duringScore": sd, "controlScore": sc, "ok": ok})
        check("花字显示 %s" % c["id"], ok,
              {"during": sd, "control": sc})

    # 推拉：V2 帧应与“源帧 center-crop 放大”高度一致，而不是与普通帧一致。
    punch_rows = []
    for c in [x for x in clips if x.get("track") == "V2"]:
        start = float(c["start"])
        scale = float(c.get("scale") or 1.0)
        t = start + min(1.0, max(0.3, clip_duration(c) * 0.2))
        src_t = float(c["srcStart"]) + (t - start) * float(c.get("speed") or 1.0)
        img = frame_at(video, t, out / ("punch-%s.jpg" % c["id"]))
        plain = frame_at(doc["assets"][c["assetId"]]["path"], src_t,
                         out / ("punch-%s-plain.jpg" % c["id"]))
        plain = cv2.resize(plain, (W, H))
        mae_plain = mean_abs_diff(img, plain)
        mae_zoom = mean_abs_diff(img, zoom_fit(plain, scale))
        ok = mae_zoom < mae_plain * 0.75 and mae_zoom < 12.0
        punch_rows.append({"id": c["id"], "t": round(t, 3),
                           "scale": scale, "maePlain": round(mae_plain, 2),
                           "maeZoomFit": round(mae_zoom, 2), "ok": ok})
        check("推拉生效 %s" % c["id"], ok,
              {"maePlain": round(mae_plain, 2), "maeZoomFit": round(mae_zoom, 2)})

    # 接触表：首末 + 字幕 + 推拉，便于人工复核。
    picks = [("first", out / "frame-first.jpg"), ("last", out / "frame-last.jpg")]
    for row in cap_rows[:6]:
        picks.append(("cap " + row["id"], out / ("cap-%s-during.jpg" % row["id"])))
    for row in punch_rows[:4]:
        picks.append(("punch " + row["id"], out / ("punch-%s.jpg" % row["id"])))
    thumbs = []
    for label, path in picks:
        im = cv2.imread(str(path))
        if im is None:
            continue
        im = cv2.resize(im, (480, 270))
        cv2.putText(im, label, (10, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                    (0, 255, 255), 2, cv2.LINE_AA)
        thumbs.append(im)
    if thumbs:
        cols = 4
        rows = int(math.ceil(len(thumbs) / cols))
        sheet = np.zeros((rows * 270, cols * 480, 3), np.uint8)
        for i, im in enumerate(thumbs):
            r, c = divmod(i, cols)
            sheet[r * 270:(r + 1) * 270, c * 480:(c + 1) * 480] = im
        cv2.imwrite(str(out / "contact-sheet.jpg"), sheet,
                    [cv2.IMWRITE_JPEG_QUALITY, 88])

    failed = [c for c in checks if not c["ok"]]
    summary = {
        "label": a.label,
        "video": str(video),
        "project": str(Path(a.project)),
        "sizeBytes": video.stat().st_size if video.exists() else 0,
        "duration": dur,
        "timelineDuration": total,
        "width": vs.get("width"),
        "height": vs.get("height"),
        "fps": vfps,
        "videoDuration": vdur,
        "audioDuration": adur,
        "decodeSeconds": decode_seconds,
        "captions": cap_rows,
        "punchIns": punch_rows,
        "total": len(checks),
        "passed": len(checks) - len(failed),
        "failed": len(failed),
        "checks": checks,
        "elapsedSeconds": round(time.time() - t0, 1),
    }
    (out / "quality.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in
                      ("total", "passed", "failed", "elapsedSeconds")},
                     ensure_ascii=False))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
