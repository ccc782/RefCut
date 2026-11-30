#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
.motion 页面逐帧渲染
===================

这是整条流水线的最后一公里：

    模型写文件  →  渲染器把文件转成像素  →  成片

`.motion` 的页面约定是 `window.film.frame(t)`：给定 t，画出确定的那一帧。
所以我们可以**逐帧截图**，再用 ffmpeg 拼成视频。

为什么这样是对的（照 ADu 文档第 9.4 节）：
  · 每一帧由 t 决定 → 可以分段并行、断点续导
  · 改了哪一段只重画哪一段
  · 画面是纯函数，不会因为"播放时机"不同而不同

实现：Playwright（Chromium）逐帧截图。
Windows 上如果没装 Playwright，退回用 Edge/Chrome 的 --screenshot 命令行。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _find_chrome():
    """找一个能用的 Chromium/Chrome/Edge。"""
    cands = []
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES", ""),
                     os.environ.get("PROGRAMFILES(X86)", ""),
                     os.environ.get("LOCALAPPDATA", "")):
            if not base:
                continue
            cands += [
                Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
    elif sys.platform == "darwin":
        cands += [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ]
    else:
        for name in ("google-chrome", "chromium", "chromium-browser",
                     "microsoft-edge"):
            p = shutil.which(name)
            if p:
                cands.append(Path(p))

    # Playwright 自带的（如果装过）
    pw = Path.home() / ".cache" / "ms-playwright"
    if pw.exists():
        for d in sorted(pw.glob("chromium-*/chrome-linux64/chrome")):
            cands.append(d)

    for c in cands:
        if c.exists():
            return str(c)
    return None


def available():
    """能不能渲染 .motion 页面。"""
    try:
        import playwright  # noqa: F401
        return True, "playwright"
    except ImportError:
        pass
    c = _find_chrome()
    if c:
        return True, f"chrome:{c}"
    return False, "既没有 Playwright，也没找到 Chrome/Edge"


# ---------------------------------------------------------------- 逐帧

def render_page_frames(page_path, out_dir, duration, fps=30,
                       width=1920, height=1080, params=None,
                       start=0.0, end=None, progress=None):
    """把一个页面按 t 逐帧截图。

    返回帧文件列表（按时间顺序）。
    """
    ok, how = available()
    if not ok:
        raise RuntimeError(f"没法渲染页面：{how}")

    page_path = Path(page_path).resolve()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    end = float(end if end is not None else duration)
    start = float(start)
    n_frames = max(1, int(round((end - start) * fps)))

    if how == "playwright":
        return _frames_playwright(page_path, out, start, end, n_frames, fps,
                                  width, height, params, progress)
    return _frames_cli(page_path, out, start, end, n_frames, fps,
                       width, height, params, progress, how.split(":", 1)[1])


def _frames_playwright(page, out, start, end, n_frames, fps, w, h,
                       params, progress):
    from playwright.sync_api import sync_playwright

    frames = []
    # 显式指定完整的 chromium（headless_shell 有时缺库）
    exe = None
    try:
        from playwright.sync_api import sync_playwright as _sp
        pw_root = Path.home() / ".cache" / "ms-playwright"
        for cand in sorted(pw_root.glob("chromium-*/chrome-linux64/chrome")):
            if cand.exists():
                exe = str(cand)
                break
        if not exe and sys.platform == "win32":
            exe = _find_chrome()
    except Exception:
        exe = _find_chrome()

    with sync_playwright() as p:
        kwargs = {"args": ["--no-sandbox", "--disable-gpu",
                           "--force-device-scale-factor=1"]}
        if exe:
            kwargs["executable_path"] = exe
        browser = p.chromium.launch(**kwargs)
        page_obj = browser.new_page(viewport={"width": w, "height": h})
        page_obj.goto(page.as_uri())
        page_obj.wait_for_timeout(300)

        # 等 ready
        try:
            page_obj.wait_for_function(
                "() => window.film && typeof window.film.frame === 'function'",
                timeout=5000)
        except Exception:
            pass

        # 设参数
        if params:
            try:
                page_obj.evaluate(
                    "(p) => window.film.setParams && window.film.setParams(p)",
                    params)
            except Exception:
                pass

        for i in range(n_frames):
            t = start + i / fps
            try:
                page_obj.evaluate("(t) => window.film.frame(t)", t)
            except Exception as exc:
                raise RuntimeError(f"页面在第 {t:.2f} 秒出错了：{exc}")
            f = out / f"f{i:06d}.png"
            page_obj.screenshot(path=str(f))
            frames.append(f)
            if progress and i % 10 == 0:
                progress(f"渲染 {i + 1}/{n_frames} 帧")

        browser.close()
    return frames


def _frames_cli(page, out, start, end, n_frames, fps, w, h,
                params, progress, chrome):
    """没有 Playwright 时的退路：每次起一个 Chrome 截图。

    慢很多，但能出活。
    """
    frames = []
    # 用 query 传参数，页面可读 location.search
    q = ""
    if params:
        import urllib.parse
        q = "?" + urllib.parse.urlencode(
            {f"p_{k}": json.dumps(v, ensure_ascii=False)
             for k, v in params.items()})

    for i in range(n_frames):
        t = start + i / fps
        f = out / f"f{i:06d}.png"
        # 用 #t= 传时间，页面读 hash
        url = page.as_uri() + q + f"#t={t:.4f}"
        cmd = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
               f"--window-size={w},{h}",
               f"--screenshot={f}", "--hide-scrollbars", url]
        kwargs = {"capture_output": True, "timeout": 60}
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        subprocess.run(cmd, **kwargs)
        if f.exists():
            frames.append(f)
        if progress and i % 10 == 0:
            progress(f"渲染 {i + 1}/{n_frames} 帧")
    return frames


# ---------------------------------------------------------------- 合成

def frames_to_video(frames, out_path, fps=30, audio=None, crf=20,
                    preset="veryfast"):
    """把帧序列 + 可选音轨合成 mp4。"""
    import engine

    if not frames:
        raise RuntimeError("没有帧可合成")

    out_path = str(out_path)
    tmp = Path(frames[0]).parent
    pattern = str(tmp / "f%06d.png")

    try:
        from core import gpu
        vargs, codec, why = gpu.video_encode_args(
            crf, preset, quality="standard", purpose="export")
    except Exception:
        gpu, codec, why = None, "libx264", ""
        vargs = ["-c:v", "libx264", "-crf", str(crf), "-preset", preset]
    requested = codec

    cmd = [engine.FFMPEG, "-y", "-v", "error",
           "-framerate", str(fps), "-i", pattern]
    if audio and Path(audio).exists():
        cmd += ["-i", str(audio)]
    cmd += vargs + ["-pix_fmt", "yuv420p"]
    if audio and Path(audio).exists():
        cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
    cmd += ["-movflags", "+faststart", out_path]

    started = time.perf_counter()
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0 and codec != "libx264":
        why = "硬件编码失败，已退回 libx264：" + \
              (p.stderr or b"").decode("utf-8", "ignore")[-200:]
        cmd = [engine.FFMPEG, "-y", "-v", "error",
               "-framerate", str(fps), "-i", pattern]
        if audio and Path(audio).exists():
            cmd += ["-i", str(audio)]
        cmd += ["-c:v", "libx264", "-crf", str(crf), "-preset", preset,
                "-pix_fmt", "yuv420p"]
        if audio and Path(audio).exists():
            cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
        cmd += ["-movflags", "+faststart", out_path]
        p = subprocess.run(cmd, capture_output=True)
        codec = "libx264"
    if p.returncode != 0:
        raise RuntimeError((p.stderr or b"").decode("utf-8", "ignore")[-800:])
    if gpu is not None:
        try:
            gpu.record_encode(codec, time.perf_counter() - started, out_path,
                              why=why, task="motionrender.frames_to_video",
                              requested=requested)
        except Exception:
            pass
    return out_path


# ---------------------------------------------------------------- 完整流程

def render_motion_clip(page_path, duration, out_path, fps=30,
                       width=1920, height=1080, params=None, audio=None,
                       progress=None):
    """渲染一个 .motion 片段：页面 → 帧 → mp4。"""
    tmp = Path(tempfile.mkdtemp(prefix="motion-frames-"))
    try:
        frames = render_page_frames(
            page_path, tmp, duration, fps, width, height, params,
            progress=progress)
        if not frames:
            raise RuntimeError("一帧都没渲染出来")
        return frames_to_video(frames, out_path, fps, audio)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def probe_page(page_path):
    """看一个页面声明了什么（不执行代码）。"""
    try:
        from core import motion
        return motion.page_info(page_path)
    except Exception:
        return {}
