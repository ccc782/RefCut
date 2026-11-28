#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
下载 ffmpeg 到 app\\bin
=======================

打包前跑一次。已经有就跳过，不会重复下载。

只用标准库，不依赖任何第三方包。
"""

import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "app" / "bin"
NEED = ("ffmpeg.exe", "ffprobe.exe")

SOURCES = [
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-win64-gpl.zip",
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
]


def have():
    return all((BIN / n).exists() for n in NEED)


def extract(zip_path):
    """从发行包里翻出 bin 下的两个 exe。"""
    got = 0
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            base = name.rsplit("/", 1)[-1].lower()
            if base in NEED:
                target = BIN / base
                with z.open(name) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                mb = target.stat().st_size / 1024 / 1024
                print(f"        {base}  {mb:.0f} MB")
                got += 1
    return got


def main():
    BIN.mkdir(parents=True, exist_ok=True)

    if have():
        print("        ffmpeg already present")
        return 0

    # 系统里装了就直接复制
    for name in NEED:
        found = shutil.which(name)
        if found and not (BIN / name).exists():
            shutil.copy2(found, BIN / name)
            print(f"        Copied {name} from PATH")
    if have():
        return 0

    tmp = ROOT / "build" / "_tools"
    tmp.mkdir(parents=True, exist_ok=True)
    zpath = tmp / "ffmpeg.zip"

    for url in SOURCES:
        try:
            print(f"        {url}")
            with urllib.request.urlopen(url, timeout=180) as r, open(zpath, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        pct = done * 100 // total
                        print(f"\r        {pct:3d}%", end="", flush=True)
            print()
            if zpath.stat().st_size < 5_000_000:
                print("        File too small, trying next source")
                continue
            if extract(zpath) >= 2:
                print("        ffmpeg ready")
                try:
                    zpath.unlink()
                except Exception:
                    pass
                return 0
        except Exception as exc:
            print(f"        Failed: {exc}")

    print("        Could not download ffmpeg.")
    print("        The installer will still build, but users must install ffmpeg.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
