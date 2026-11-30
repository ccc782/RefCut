# -*- coding: utf-8 -*-
"""代理媒体（proxy）。

4K 素材直接播，每过一个剪接点都要 seek 一次；4K 的 seek 要几百毫秒，
解码器还没起来播放头又跑前面去了，于是不停重 seek —— 剪得越碎越卡。

剪映/ChatCut 的做法都是「预览用代理，导出用原片」：
导入时后台转一份 720p、1 秒一个关键帧的 mp4，预览只播这一份。
文件按「路径 + 大小 + 修改时间」缓存，同一素材只转一次。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine  # noqa: E402

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
MAX_H = 720
_jobs = {}
_lock = threading.Lock()
_sem = threading.Semaphore(2)      # 最多同时转两个，别把机器拖死


def proxy_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    d = Path(base) / "RefCut" / "proxy"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _key(path: str) -> str:
    st = os.stat(path)
    raw = f"{path}|{st.st_size}|{int(st.st_mtime)}|{MAX_H}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def path_for(asset: dict) -> Path | None:
    p = Path(str((asset or {}).get("path") or ""))
    if not p.exists():
        return None
    try:
        return proxy_dir() / f"{p.stem[:24]}_{_key(str(p))}.mp4"
    except OSError:
        return None


def ready(asset: dict) -> Path | None:
    out = path_for(asset)
    if out and out.exists() and out.stat().st_size > 1024:
        return out
    return None


def ensure(asset: dict, on_done=None):
    """有就返回；没有就后台转，转完回调 on_done(path|None)。"""
    out = ready(asset)
    if out:
        return out
    src = Path(str((asset or {}).get("path") or ""))
    if not src.exists():
        return None
    out = path_for(asset)
    if not out:
        return None
    key = str(out)
    with _lock:
        if key in _jobs:
            if on_done:
                _jobs[key].append(on_done)
            return None
        _jobs[key] = [on_done] if on_done else []

    def job():
        tmp = out.with_suffix(".part.mp4")
        ok = False
        codec, why = "libx264", ""
        started = time.perf_counter()
        try:
            try:
                from core import gpu
                vargs, codec, why = gpu.video_encode_args(
                    26, "ultrafast", quality="standard", purpose="proxy")
            except Exception:
                gpu = None
                vargs = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "26"]
            requested = codec

            def _cmd(codec_args):
                return [
                    engine.FFMPEG, "-y", "-v", "error",
                    "-i", str(src),
                    "-vf", f"scale=-2:{MAX_H}:flags=fast_bilinear",
                ] + codec_args + [
                    "-g", "30", "-keyint_min", "30", "-sc_threshold", "0",
                    "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                    "-movflags", "+faststart",
                    str(tmp),
                ]

            with _sem:
                p = subprocess.run(_cmd(vargs), capture_output=True, timeout=3600,
                                   creationflags=CREATE_NO_WINDOW)
                if p.returncode != 0 and codec != "libx264":
                    why = ("硬件编码失败，已退回 libx264：" +
                           (p.stderr or b"").decode("utf-8", "ignore")[-200:])
                    codec = "libx264"
                    vargs = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "26"]
                    p = subprocess.run(_cmd(vargs), capture_output=True, timeout=3600,
                                       creationflags=CREATE_NO_WINDOW)
            ok = tmp.exists() and tmp.stat().st_size > 1024
            if ok:
                tmp.replace(out)
                if gpu is not None:
                    try:
                        gpu.record_encode(codec, time.perf_counter() - started,
                                          out, why=why, task="proxy.ensure",
                                          requested=requested)
                    except Exception:
                        pass
        except Exception:
            ok = False
        finally:
            try:
                if not ok and tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
        with _lock:
            cbs = _jobs.pop(key, [])
        for cb in cbs:
            try:
                cb(out if ok else None)
            except Exception:
                pass

    threading.Thread(target=job, daemon=True).start()
    return None
