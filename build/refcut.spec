# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包配置。由 build_installer.py 调用，不用手动改。

import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
APP = ROOT / "app"
if not APP.exists():
    APP = Path.cwd() / "app"

datas = []
binaries = []

# 图标（窗口图标也要能读到，所以一起打进包里）
# PyInstaller 的 icon= 只认 exe 图标，窗口图标要靠 datas 带上
icon = APP / "icon.ico"
if not icon.exists():
    icon = None
else:
    datas.append((str(icon), "."))
    datas.append((str(icon), "app"))

# 网页界面（HTML/CSS/JS）必须一起打包
web_dir = APP / "web"
if web_dir.exists():
    datas.append((str(web_dir), "web"))

# ffmpeg / ffprobe：如果 app\bin 里放了，就一起打进安装包，
# 用户就不用自己装。
for name in ("ffmpeg.exe", "ffprobe.exe"):
    f = APP / "bin" / name
    if f.exists():
        datas.append((str(f), "bin"))

# 模型：人脸（YuNet，232KB）和随包的 whisper small（约 465MB）。
# 不打包就会变成“开发机上有、装完没有”，GPU 能力等于没发出去。
models_dir = APP / "models"
if models_dir.exists():
    datas.append((str(models_dir), "models"))

# whisper DirectCompute 可执行文件（Const-me CLI）
whisper_bin = APP / "bin" / "whisper"
if whisper_bin.exists():
    datas.append((str(whisper_bin), "bin/whisper"))

hiddenimports = ["engine", "match", "ui", "workspace", "timeline", "agentpanel",
                 "tools", "understand", "filmhtml", "agenttools",
                 "core", "core.doc", "core.media", "core.render", "core.agent",
                 "core.asr", "core.music", "core.persist",
                 "core.asr_gpu", "core.face", "core.gpu", "core.track",
                 "core.lint", "core.motion", "core.motionrender",
                 "core.httpserver", "dialogs", "cli_agent",
                 "mcp_server", "mcp_register", "version"]

# audioop 在部分 Python 版本里是可选模块，显式声明，打包时才不会漏
try:
    import audioop  # noqa: F401
    hiddenimports.append("audioop")
except ImportError:
    pass

a = Analysis(
    [str(APP / "main.py")],
    pathex=[str(APP)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "numpy", "scipy", "pandas", "matplotlib", "PyQt5", "PySide2",
        "PySide6", "IPython", "pytest",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RefCut",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(icon) if icon else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="RefCut",
)
