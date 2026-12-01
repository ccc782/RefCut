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
    {
        "id": "whisper-gpu-small",
        "name": "Whisper small · GPU",
        "vendor": "OpenAI / Const-me",
        "kind": "asr",
        "note": "随包，AMD DirectCompute 转录的最小可用档",
        "dir": "whisper",
        "bundled": True,
        "files": ["ggml-small.bin"],
        "approx": 465,
        "sha256": {
            "ggml-small.bin":
                "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
        },
    },
    {
        "id": "whisper-gpu-medium",
        "name": "Whisper medium · GPU",
        "vendor": "OpenAI / Const-me",
        "kind": "asr",
        "note": "4GB 显存可单独跑；首次使用按需下载，支持断点续传",
        "repo": "ggerganov/whisper.cpp",
        "dir": "whisper",
        "files": ["ggml-medium.bin"],
        "approx": 1463,
        "sha256": {
            "ggml-medium.bin":
                "6c14d5adee5f86394037b4e4e8b59f1673b6cee10e3cf0b11bbdbee79c156208",
        },
    },
]


def _spec(mid):
    for m in CATALOG:
        if m["id"] == mid:
            return m
    return None


def _dirs(m):
    """候选目录，按优先级排。

    随包的只看安装目录；按需下载的优先用户目录（重装不丢），但也认安装
    目录里已经存在的同一份权重——开发机上仓库根 models/whisper 有 medium
    时不应该再下一遍 1.5 GB。
    """
    if m.get("bundled"):
        # PyInstaller 把 datas 放在 _MEIPASS 根下（app 的上一级），开发时则是 app/models
        return [MODELS_DIR / m["dir"], APP_DIR.parent / "models" / m["dir"]]
    return [USER_DIR / m["dir"], MODELS_DIR / m["dir"]]


def _dir(m):
    """状态/校验用：挑第一个“文件齐”的目录；都没有就返回默认下载目录。"""
    cands = _dirs(m)
    for d in cands:
        if all((d / f).exists() and (d / f).stat().st_size >= 1024
               for f in m["files"]):
            return d
    return cands[0]


def _missing(m):
    d = _dir(m)
    return [f for f in m["files"]
            if not (d / f).exists() or (d / f).stat().st_size < 1024]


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


def _sha256(path, chunk=1 << 22):
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            buf = fh.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def verify(mid):
    """校验模型文件：大小 + 目录里登记的 SHA256。读不到 / 对不上都算失败。"""
    m = _spec(mid)
    if not m:
        return {"ok": False, "error": f"没有这个模型：{mid}"}
    d = _dir(m)
    want = m.get("sha256") or {}
    rows, bad = [], []
    for name in m["files"]:
        p = d / name
        row = {"file": name, "dir": str(d)}
        if not p.exists():
            row.update({"ok": False, "error": "文件不存在"})
            bad.append(name)
            rows.append(row)
            continue
        row["bytes"] = p.stat().st_size
        if name in want:
            row["sha256"] = _sha256(p)
            row["ok"] = row["sha256"] == want[name]
            if not row["ok"]:
                row["error"] = "SHA256 不匹配（文件损坏或被替换）"
                bad.append(name)
        else:
            row["ok"] = True
        rows.append(row)
    return {"ok": not bad, "id": mid, "files": rows,
            "error": "" if not bad else "校验失败：" + ", ".join(bad)}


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
        # 随包模型：安装目录缺了，但开发机仓库根还有一份同版权重时直接复制，
        # 不因为“打包脚本没跑到”就让用户重装整个软件。
        miss = _missing(m)
        if miss:
            legacy = APP_DIR.parent / "models" / m["dir"]
            d = _dir(m)
            d.mkdir(parents=True, exist_ok=True)
            for name in list(miss):
                src = legacy / name
                if src.exists() and src.stat().st_size >= 1024:
                    shutil.copy2(src, d / name)
            miss = _missing(m)
        ok = not miss
        out = {"ok": ok, "error": "" if ok else "模型文件缺失，请重装"}
        if ok:
            v = verify(mid)
            out["verified"] = bool(v.get("ok"))
            if not v.get("ok"):
                out.update({"ok": False, "error": v.get("error")})
        return out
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
    if left:
        return {"ok": False, "downloaded": len(miss) - len(left),
                "error": "文件不完整：" + ", ".join(left)}
    v = verify(mid)
    if not v.get("ok"):
        # 校验失败的文件改名留证，下次 Range 会从头下，不拿坏权重去推理。
        for row in v.get("files") or []:
            if not row.get("ok") and row.get("error", "").startswith("SHA256"):
                p = d / row["file"]
                try:
                    p.replace(p.with_suffix(p.suffix + ".bad"))
                except OSError:
                    pass
        return {"ok": False, "downloaded": len(miss), "error": v.get("error")}
    return {"ok": True, "downloaded": len(miss), "verified": True}
