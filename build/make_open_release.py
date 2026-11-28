# -*- coding: utf-8 -*-
"""打一个「干净发行包」：只含软件本身，参考 / 逆向 / 对标资料一律不进。

产出：
    dist/RefCut-<ver>-open/            免安装目录（双击 RefCut.bat 就能用）
    dist/RefCut-<ver>-open-portable.zip

会做三件事：
 1. 拿 build/_winwork/python 里的 Windows 嵌入式 Python 运行时（已装好依赖）
 2. 把 app/ 拷成 app_src/，跳过 .bak、__pycache__、测试脚本、临时目录
 3. 跑一次 import 自检，确认这个包能加载界面和核心模块（不开窗口）

参考资料（docs/reference、out、dist_old_2、engine_trash_2、build）一个都不碰、
不复制。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
BUILD = ROOT / "build"
DIST = ROOT / "dist"
RUNTIME = BUILD / "_winwork" / "python"


def read_version() -> str:
    text = (APP / "version.py").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("APP_VERSION"):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return "0.0.0"


SKIP_APP = {"__pycache__", ".git", "bin_trash_2", "dist", "build", "docs"}
SKIP_APP_SUFFIX = (".pyc", ".bak", ".log")
SKIP_APP_PREFIX = ("_t_",)


def ignore_app(_dir, names):
    out = []
    for n in names:
        if n in SKIP_APP:
            out.append(n)
        elif n.endswith(SKIP_APP_SUFFIX):
            out.append(n)
        elif n.startswith(SKIP_APP_PREFIX):
            out.append(n)
        elif ".bak-" in n:
            out.append(n)
    return out


SKIP_RUNTIME = {"app_src", "__pycache__", "installer.nsi", "RefCut.bat",
                "close_refcut.ps1"}


def ignore_runtime(_dir, names):
    return [n for n in names
            if n in SKIP_RUNTIME or n.startswith("RefCut-Setup")]


def human(n: int) -> str:
    return f"{n / 1048576:.1f} MB"


def tree_size(p: Path) -> int:
    total = 0
    for r, _d, fs in os.walk(p):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return total


def main() -> None:
    ver = read_version()
    out = DIST / f"RefCut-{ver}-open"
    if out.parent != DIST:
        raise SystemExit("输出目录不合法")
    print(f"版本 {ver}")
    if out.exists():
        print(f"清掉旧目录 {out}")
        shutil.rmtree(out)
    out.mkdir(parents=True)

    print("拷贝运行时 ...")
    for item in RUNTIME.iterdir():
        if item.name in SKIP_RUNTIME or item.name.startswith("RefCut-Setup"):
            continue
        dst = out / item.name
        if item.is_dir():
            shutil.copytree(item, dst, ignore=ignore_runtime)
        else:
            shutil.copy2(item, dst)

    print("拷贝程序 ...")
    shutil.copytree(APP, out / "app_src", ignore=ignore_app)

    launcher = out / "RefCut.bat"
    launcher.write_bytes(
        b"@echo off\r\n"
        b"chcp 65001 >nul\r\n"
        b'cd /d "%~dp0"\r\n'
        b'start "" "pythonw.exe" "app_src\\main.py"\r\n'
    )

    guide = ROOT / "使用说明.md"
    if guide.exists():
        shutil.copy2(guide, out / "使用说明.md")

    (out / "发布说明.txt").write_text(
        f"RefCut {ver}\n"
        "================\n\n"
        "这个包只包含软件本身：程序、网页界面、本地模型、ffmpeg、技能模板。\n"
        "不含任何参考 / 逆向 / 对标资料，也不含构建中间产物。\n\n"
        "启动：双击 RefCut.bat（或把 RefCut.bat 发快捷方式到桌面）。\n"
        "第一次启动会在本机建配置目录，不会联网下载模型。\n\n"
        "目录：\n"
        "  python.exe / pythonw.exe   自带 Python 运行时\n"
        "  app_src\\                  程序本体（界面、核心、模型、ffmpeg）\n\n"
        "卸载：直接删掉整个文件夹。\n",
        encoding="utf-8",
    )

    print("自检（import，不开窗口）...")
    py = out / "python.exe"
    code = (
        "import sys; sys.path.insert(0, r'%s');"
        "import webapp, core.subsync, core.silence, toolcatalog;"
        "print('IMPORT_OK')" % (out / "app_src")
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([str(py), "-c", code], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env)
    print("  rc", r.returncode, (r.stdout or "").strip()[-200:])
    if "IMPORT_OK" not in (r.stdout or ""):
        print("  stderr:", (r.stderr or "")[-800:])
        raise SystemExit("自检失败：这个包不能正常加载")

    # 自检若写过字节码缓存，清掉，包里不留机器相关垃圾
    for r_, dnames, _f in os.walk(out):
        for d in list(dnames):
            if d == "__pycache__":
                shutil.rmtree(Path(r_) / d, ignore_errors=True)
                dnames.remove(d)

    size = tree_size(out)
    print(f"目录好了：{out}  {human(size)}")

    zip_path = DIST / f"RefCut-{ver}-open-portable.zip"
    if zip_path.exists():
        zip_path.unlink()
    print(f"压缩 -> {zip_path.name} ...")
    t0 = time.time()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=1) as z:
        for r_, dnames, fnames in os.walk(out):
            dnames[:] = [d for d in dnames if d != "__pycache__"]
            for f in fnames:
                p = Path(r_) / f
                z.write(p, p.relative_to(out.parent))
    print(f"压缩完成 {human(zip_path.stat().st_size)}  用时 {time.time()-t0:.0f}s")
    print(zip_path)


if __name__ == "__main__":
    main()
