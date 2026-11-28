# -*- coding: utf-8 -*-
"""本地模型目录：谁家的、多大、装没装、缺哪个就下哪个。

只用大厂已发布的成品权重，全部走 hf-mirror 镜像，支持断点续传。
安装包自带 SenseVoice；Paraformer / 标点 / Whisper Turbo 按需下载。
"""

from __future__ import annotations

import os
import shutil
import time
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = APP_DIR / "models"
USER_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut" / "models"
MIRROR = os.environ.get("REFCUT_MODEL_MIRROR", "https://hf-mirror.com")

CATALOG = [
    {
        "id": "sensevoice",
        "name": "SenseVoice Small",
        "vendor": "阿里达摩院",
        "kind": "asr",
        "note": "随安装包，0.1 倍实时，自带标点",
        "dir": "sensevoice",
        "bundled": True,
        "files": ["model.int8.onnx", "tokens.txt"],
        "approx": 239,
    },
    {
        "id": "paraformer",
        "name": "Paraformer Large",
        "vendor": "阿里达摩院",
        "kind": "asr",
        "note": "工业界部署最广的中文离线模型，长句稳、抗口音",
        "repo": "csukuangfj/sherpa-onnx-paraformer-zh-2024-03-09",
        "dir": "paraformer",
        "files": ["model.int8.onnx", "tokens.txt"],
        "approx": 227,
    },
    {
        "id": "ct-punc",
        "name": "CT-Punc 标点",
        "vendor": "阿里达摩院",
        "kind": "punc",
        "note": "给 Paraformer / Whisper 补标点，随用随下",
        "repo": "csukuangfj/sherpa-onnx-punct-ct-transformer-zh-en-vocab272727-2024-04-12",
        "dir": "ct-punc",
        "files": ["model.onnx", "tokens.json"],
        "approx": 295,
    },
    {
        "id": "whisper-turbo",
        "name": "Whisper large-v3-turbo",
        "vendor": "OpenAI",
        "kind": "asr",
        "note": "多语 / 中英混说兜底，CPU 上比 large-v3 快 8 倍",
        "repo": "Systran/faster-whisper-large-v3-turbo",
        "dir": "faster-whisper-large-v3-turbo",
        "files": ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"],
        "approx": 1600,
    },
]


def _spec(mid):
    for m in CATALOG:
        if m["id"] == mid:
            return m
    return None


def _dir(m):
    # 随包的那份在安装目录；后下的放用户目录，重装不丢、安装包也不会越滚越大
    if m.get("bundled"):
        return MODELS_DIR / m["dir"]
    return USER_DIR / m["dir"]


def _missing(m):
    d = _dir(m)
    return [f for f in m["files"] if not (d / f).exists() or (d / f).stat().st_size < 1024]


def installed(mid):
    m = _spec(mid)
    return bool(m) and not _missing(m)


def status():
    out = []
    for m in CATALOG:
        d = _dir(m)
        size = 0
        if d.exists():
            for f in m["files"]:
                p = d / f
                if p.exists():
                    size += p.stat().st_size
        out.append({
            "id": m["id"], "name": m["name"], "vendor": m["vendor"],
            "kind": m["kind"], "note": m["note"], "approx": m["approx"],
            "installed": installed(m["id"]),
            "bytes": size,
            "dir": str(d),
        })
    return out


def _download(url, out, progress=None, label=""):
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(out.suffix + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "Mozilla/5.0"}
    if have:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        total = int(r.headers.get("Content-Length") or 0) + have
        mode = "ab" if have and r.status == 206 else "wb"
        if mode == "wb":
            have = 0
        done = have
        last = 0.0
        with open(part, mode) as f:
            while True:
                buf = r.read(1 << 20)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                if progress and total:
                    now = time.time()
                    if now - last > 0.5:
                        last = now
                        progress(f"{label} {done * 100 // total}%")
    part.replace(out)
    return out


def ensure(mid, progress=None):
    """缺什么下什么。progress(str) 只喂一句话，界面直接显示。"""
    m = _spec(mid)
    if not m:
        return {"ok": False, "error": f"没有这个模型：{mid}"}
    if not m.get("repo"):
        return {"ok": installed(mid), "error": "" if installed(mid) else "模型文件缺失，请重装"}
    miss = _missing(m)
    if not miss:
        return {"ok": True, "downloaded": 0}
    d = _dir(m)
    d.mkdir(parents=True, exist_ok=True)
    try:
        for name in miss:
            url = f"{MIRROR}/{m['repo']}/resolve/main/{name}"
            if progress:
                progress(f"下载 {m['name']} · {name}")
            _download(url, d / name, progress=progress,
                      label=f"{m['name']} · {name}")
    except Exception as exc:
        return {"ok": False, "error": f"下载失败：{type(exc).__name__}: {exc}"}
    left = _missing(m)
    return {"ok": not left, "downloaded": len(miss) - len(left),
            "error": "" if not left else "文件不完整：" + ", ".join(left)}
