# -*- coding: utf-8 -*-
"""HyperFrames 标题 / 动效渲染。

HyperFrames 是 HeyGen 开源的「HTML 合成 → 视频」引擎（本机已装 v0.7.x），
和 Whisper + FFmpeg 正好组成一套完整的 AI 剪辑工具链：
    Whisper 转写 → 模型写文案 → HyperFrames 出动画 → FFmpeg 合成

这里只做一件事：把一句标题 + 一句副标题渲染成一段 mp4，
直接丢到时间线 V2 上当片头/花字，不依赖任何云端服务。
"""

from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
VENDOR = APP_DIR / "assets" / "vendor" / "gsap.min.js"
WORK = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut" / "motion"
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

TEMPLATE = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8"/>
<style>
*{margin:0;padding:0;box-sizing:border-box}
html,body{width:__W__px;height:__H__px;overflow:hidden;background:#0b0b0d;
  font-family:"Microsoft YaHei","PingFang SC",sans-serif}
#root{position:relative;width:__W__px;height:__H__px}
.glow{position:absolute;inset:0;background:
  radial-gradient(900px 520px at 50% 42%, rgba(255,106,43,.22), transparent 62%)}
.leaf{position:absolute;inset:0;display:flex;align-items:center;justify-content:center}
h1{font-size:__FS__px;color:#fff;letter-spacing:6px;font-weight:800;text-align:center;
   padding:0 90px;line-height:1.22}
.bar{position:absolute;left:50%;bottom:__BARB__px;width:520px;height:10px;border-radius:6px;
  background:linear-gradient(90deg,#ff6a2b,#ffb066);transform:translateX(-50%) scaleX(0);
  transform-origin:50% 50%}
.sub{position:absolute;left:50%;bottom:__SUBB__px;transform:translateX(-50%);
  color:#c9c6be;font-size:__SUBFS__px;letter-spacing:3px;white-space:nowrap}
.tag{position:absolute;left:50%;top:__TAGB__px;transform:translateX(-50%);
  color:#ff8a4c;font-size:34px;letter-spacing:8px}
</style>
<script src="gsap.min.js"></script>
</head><body>
<div id="root" data-composition-id="main" data-start="0" data-duration="__DUR__"
     data-width="__W__" data-height="__H__">
  <div class="glow"></div>
  <div class="tag" id="tag"></div>
  <div class="leaf"><h1 id="t"></h1></div>
  <div class="bar" id="bar"></div>
  <div class="sub" id="sub"></div>
</div>
<script id="seed" type="application/json">__SEED__</script>
<script>
const seed = JSON.parse(document.getElementById('seed').textContent);
document.getElementById('t').textContent = seed.text;
const sub = document.getElementById('sub');
if (seed.sub) { sub.textContent = seed.sub; } else { sub.style.display = 'none'; }
const tag = document.getElementById('tag');
if (seed.tag) { tag.textContent = seed.tag; } else { tag.style.display = 'none'; }
window.__timelines = window.__timelines || {};
const tl = gsap.timeline({ paused: true });
tl.from('#t', { opacity: 0, y: 70, duration: 0.7, ease: 'power3.out' }, 0)
  .to('#bar', { scaleX: 1, duration: 0.85, ease: 'power2.out' }, 0.4)
  .from('#sub', { opacity: 0, y: 26, duration: 0.55, ease: 'power2.out' }, 0.85);
if (seed.tag) tl.from('#tag', { opacity: 0, letterSpacing: '22px', duration: 0.7 }, 0.1);
if (seed.still) { tl.progress(1); }
window.__timelines['main'] = tl;
</script>
</body></html>
"""


def cli():
    for name in ("hyperframes", "hyperframes.cmd"):
        p = shutil.which(name)
        if p:
            return p
    cand = Path(os.environ.get("APPDATA") or Path.home()) / "npm" / "hyperframes.cmd"
    if cand.exists():
        return str(cand)
    return ""


def available():
    if not cli():
        return False, "没找到 hyperframes（npm i -g hyperframes）"
    if not VENDOR.exists():
        return False, "缺少本地 gsap"
    chrome = Path(os.environ.get("USERPROFILE") or Path.home()) / ".cache" / "hyperframes"
    if not chrome.exists():
        return False, "还没装 Chrome Headless（hyperframes browser ensure）"
    return True, "hyperframes 就绪"


def _seed_safe(obj):
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def render_title(text, sub="", seconds=3.0, out=None, width=1920, height=1080,
                 fps=30, tag="", progress=None, still=False):
    """渲染一段标题动画，返回 {ok, path, seconds, elapsed}。"""
    ok, why = available()
    if not ok:
        return {"ok": False, "error": why}

    text = (text or "").strip() or "标题"
    seconds = max(1.0, min(20.0, float(seconds or 3.0)))
    width = int(width or 1920)
    height = int(height or 1080)
    base = min(width, height)
    fs = int(base * (0.115 if len(text) <= 12 else 0.085 if len(text) <= 22 else 0.062))
    subfs = int(base * 0.032)

    WORK.mkdir(parents=True, exist_ok=True)
    proj = WORK / ("proj-" + uuid.uuid4().hex[:8])
    proj.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(VENDOR, proj / "gsap.min.js")
        page = (TEMPLATE
                .replace("__W__", str(width)).replace("__H__", str(height))
                .replace("__FS__", str(fs)).replace("__SUBFS__", str(subfs))
                .replace("__DUR__", f"{seconds:g}")
                .replace("__BARB__", str(int(height * 0.262)))
                .replace("__SUBB__", str(int(height * 0.212)))
                .replace("__TAGB__", str(int(height * 0.15)))
                .replace("__SEED__", _seed_safe({"text": text, "sub": sub, "tag": tag,
                                                 "still": bool(still)})))
        (proj / "index.html").write_text(page, encoding="utf-8")
        (proj / "hyperframes.json").write_text(json.dumps({
            "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
            "paths": {"blocks": "compositions", "components": "compositions/components",
                      "assets": "assets"},
        }, indent=2), encoding="utf-8")

        out_path = Path(out) if out else (WORK / (f"title-{int(time.time())}.mp4"))
        out_path.parent.mkdir(parents=True, exist_ok=True)

        t0 = time.time()
        cmd = [cli(), "render", str(proj), "-o", str(out_path), "-f", str(int(fps)),
               "-q", "high", "--quiet"]
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                           timeout=900, creationflags=CREATE_NO_WINDOW)
        if not out_path.exists() or out_path.stat().st_size < 2000:
            tail = (r.stdout or "") + (r.stderr or "")
            return {"ok": False, "error": "渲染失败：" + tail.strip()[-400:]}
        return {"ok": True, "path": str(out_path), "seconds": seconds,
                "elapsed": round(time.time() - t0, 1),
                "width": width, "height": height, "fps": fps}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        shutil.rmtree(proj, ignore_errors=True)
