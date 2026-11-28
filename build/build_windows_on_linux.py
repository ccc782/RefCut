#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在 Linux 上直接生成 Windows 安装包
=================================

不需要 Wine，不需要 Windows 机器。做法：

  1. 下载 Python 的 **Windows 嵌入式版**（python-3.11.9-embed-amd64.zip）
     —— 这是官方的免安装 Windows Python，解压就能用
  2. 下载依赖的 **Windows wheel**（pywebview / pythonnet / cffi …）
     —— pip 支持跨平台下载：--platform win_amd64
  3. 解压 wheel 到 site-packages
  4. 拷我们的代码 + ffmpeg.exe
  5. 用 **NSIS 的 Linux 版**（makensis）打安装包

产出的 exe 是标准 Windows 安装程序：
  - 双击运行，选安装位置
  - 桌面快捷方式
  - 开始菜单
  - 控制面板能卸载

用法（在 Linux / WSL 里）：
    python3 build/build_windows_on_linux.py

依赖：curl、unzip、ar、tar（zstd）、makensis
"""

import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
BUILD = ROOT / "build"
WORK = (ROOT / "build" / "_winwork") if os.name == "nt" else Path("/tmp/refcut-winbuild")
DIST = ROOT / "dist"

PY_VERSION = "3.11.9"
PY_TAG = "311"
NSIS_VER = "3.08"

PY_URL = (f"https://www.python.org/ftp/python/{PY_VERSION}/"
          f"python-{PY_VERSION}-embed-amd64.zip")

PYWEBVIEW_PIN = "pywebview==6.2.1"

# 第一批：界面与桥接（pywebview 单独钉版本，见 install_wheels 注释）
WHEELS_UI = [
    "pythonnet",
    "clr-loader",
    "cffi",
    "pycparser",
    "bottle",
    "typing-extensions",
    "pillow",
]
WHEELS_ASR = [
    "faster-whisper>=1.0",
    "ctranslate2",
    "sherpa-onnx",
    "onnxruntime",
    "av",
    "tokenizers",
    "huggingface-hub",
    "numpy",
    "tqdm",
]

# 这几个只有源码包（没有 wheel），要单独下 tar.gz 解压
SDISTS = [
    "proxy_tools",      # pywebview 硬依赖，少了它 import 就炸
]

NSIS_DEB = (f"http://archive.ubuntu.com/ubuntu/pool/universe/n/nsis/"
            f"nsis_{NSIS_VER}-2_amd64.deb")
NSIS_COMMON_DEB = (f"http://archive.ubuntu.com/ubuntu/pool/universe/n/nsis/"
                   f"nsis-common_{NSIS_VER}-2_all.deb")


def log(msg):
    print(msg, flush=True)


def app_version():
    """从 app/version.py 读版本号，安装包和程序永远同一个版本。"""
    try:
        text = (APP / "version.py").read_text(encoding="utf-8")
        m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', text)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "0.0.0"


def sh(args, cwd=None, check=True):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(str(a) for a in args)}\n{r.stderr[-800:]}")
    return r


def curl(url, out):
    log(f"  下载 {url}")
    r = subprocess.run(["curl", "-sL", "-o", str(out), url],
                       capture_output=True)
    if r.returncode != 0 or not Path(out).exists():
        raise RuntimeError(f"下载失败：{url}")
    return Path(out)


# ---------------------------------------------------------------- 步骤

def prepare_python():
    """Windows 嵌入式 Python。"""
    log("[1/5] 准备 Windows Python")
    py_dir = WORK / "python"
    if (py_dir / "python.exe").exists():
        log("  已存在，跳过")
        return py_dir

    py_dir.mkdir(parents=True, exist_ok=True)
    z = curl(PY_URL, WORK / "py.zip")
    with zipfile.ZipFile(z) as zf:
        zf.extractall(py_dir)

    # 嵌入式版默认不加载 site-packages，要改 _pth
    pth = py_dir / f"python{PY_TAG}._pth"
    if pth.exists():
        text = pth.read_text(encoding="utf-8")
        text = text.replace("#import site", "import site")
        pth.write_text(text, encoding="utf-8")

    log(f"  Python {PY_VERSION} 就绪")
    return py_dir


def install_wheels(py_dir):
    """跨平台下载 Windows wheel 并解压。"""
    log("[2/5] 安装 Windows 依赖")
    site = py_dir / "Lib" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    whl_dir = WORK / "wheels"
    # 每次重建：上一轮留下的旧版本 wheel 会把新版本盖回去
    if whl_dir.exists():
        shutil.rmtree(whl_dir)
    whl_dir.mkdir(exist_ok=True)

    def download(*pkgs, nodeps=False):
        return sh([sys.executable, "-m", "pip", "download",
                   "--only-binary=:all:", "--platform", "win_amd64",
                   "--python-version", PY_TAG, "--implementation", "cp",
                   "--abi", f"cp{PY_TAG}",
                   *(["--no-deps"] if nodeps else []),
                   "-d", str(whl_dir), *pkgs])

    # pywebview 6.x 依赖 proxy_tools（只有源码包），--only-binary 解析不到就会
    # 回退成 3.4，所以这里钉死 6.2.1 并跳过依赖，proxy_tools 由 SDISTS 补。
    try:
        download(PYWEBVIEW_PIN, nodeps=True)
        log(f"  界面桥就绪：{PYWEBVIEW_PIN}")
    except RuntimeError as exc:
        log(f"  {PYWEBVIEW_PIN} 下载失败：{str(exc).strip().splitlines()[-1][:100]}")

    # 其余整组解析（带传递依赖）；失败再逐个试，别让一个包拖垮整包
    for group in (WHEELS_UI, WHEELS_ASR):
        try:
            download(*group)
            log("  依赖就绪：" + "、".join(group))
        except RuntimeError as exc:
            log(f"  整组解析失败，逐个重试：{str(exc).strip().splitlines()[-1][:120]}")
            for pkg in group:
                try:
                    download(pkg)
                except RuntimeError as exc2:
                    log(f"  跳过 {pkg}：{str(exc2).strip().splitlines()[-1][:100]}")

    for w in sorted(whl_dir.glob("*.whl")):
        with zipfile.ZipFile(w) as zf:
            zf.extractall(site)
        log(f"  {w.name}")

    # 源码包
    import tarfile
    for pkg in SDISTS:
        try:
            sh([sys.executable, "-m", "pip", "download", "--no-deps",
                "--no-binary", ":all:", "-d", str(whl_dir), pkg])
        except RuntimeError as exc:
            log(f"  下载 {pkg} 失败：{str(exc)[:80]}")
            continue
        for t in whl_dir.glob(f"{pkg}-*.tar.gz"):
            extract = whl_dir / f"x_{pkg}"
            extract.mkdir(exist_ok=True)
            with tarfile.open(t) as tf:
                tf.extractall(extract)
            # 把里面的包目录拷进 site-packages
            for inner in extract.iterdir():
                if inner.is_dir():
                    cand = inner / pkg
                    if cand.is_dir():
                        shutil.copytree(cand, site / pkg, dirs_exist_ok=True)
                        log(f"  {pkg}（源码包）")
                        break
            break

    return site


def copy_app(py_dir):
    """拷应用代码和 ffmpeg。"""
    log("[3/5] 拷贝程序文件")
    dst = py_dir / "app_src"
    if dst.exists():
        shutil.rmtree(dst)

    def ignore(d, names):
        skip = {"__pycache__", ".git", "bin_trash_2", "dist", "build",
                "_work", "docs"}
        return [n for n in names if n in skip or n.endswith(".pyc")]

    shutil.copytree(APP, dst, ignore=ignore)

    # 确保 ffmpeg 在
    for exe in ("ffmpeg.exe", "ffprobe.exe"):
        src = APP / "bin" / exe
        if src.exists():
            (dst / "bin").mkdir(exist_ok=True)
            shutil.copy2(src, dst / "bin" / exe)
            log(f"  {exe} ({src.stat().st_size // 1024 // 1024} MB)")
        else:
            log(f"  [警告] 缺 {exe}")

    # 启动脚本（CRLF）
    bat = py_dir / "RefCut.bat"
    bat.write_bytes(
        b"@echo off\r\n"
        b"chcp 65001 >nul\r\n"
        b'cd /d "%~dp0"\r\n'
        b'start "" "pythonw.exe" "app_src\\main.py"\r\n'
    )
    return dst


def prepare_nsis():
    """下载 NSIS 的 Linux 版。"""
    log("[4/5] 准备 NSIS")
    if os.name == "nt":
        for cand in (os.environ.get("NSISDIR"),
                     r"C:\Program Files (x86)\NSIS",
                     r"C:\Program Files\NSIS"):
            if cand and (Path(cand) / "makensis.exe").exists():
                log(f"  用本机 NSIS：{cand}")
                return Path(cand) / "makensis.exe", Path(cand)
        which = shutil.which("makensis")
        if which:
            log(f"  用本机 NSIS：{which}")
            return Path(which), Path(which).parent
        raise RuntimeError("没找到 NSIS（makensis.exe），先装 NSIS 3.x")

    nsis_dir = WORK / "nsis"
    exe = nsis_dir / "usr" / "bin" / "makensis"
    if exe.exists():
        log("  已存在")
        return exe, nsis_dir / "usr" / "share" / "nsis"

    nsis_dir.mkdir(parents=True, exist_ok=True)
    for url, name in ((NSIS_DEB, "nsis.deb"),
                      (NSIS_COMMON_DEB, "common.deb")):
        d = curl(url, WORK / name)
        sub = WORK / f"x_{name}"
        sub.mkdir(exist_ok=True)
        sh(["ar", "x", str(d)], cwd=sub)
        for tarball in sub.glob("data.tar.*"):
            sh(["tar", "xf", str(tarball)], cwd=sub)
        # 合并到 nsis_dir
        for part in (sub / "usr" / "bin", sub / "usr" / "share"):
            if part.exists():
                target = nsis_dir / "usr" / part.name
                target.mkdir(parents=True, exist_ok=True)
                shutil.copytree(part, target, dirs_exist_ok=True)

    log("  NSIS 就绪")
    return exe, nsis_dir / "usr" / "share" / "nsis"


def write_nsi(py_dir):
    """生成 NSIS 脚本。"""
    nsi = py_dir / "installer.nsi"
    nsi.write_text(r'''Unicode true
!include "MUI2.nsh"

!define APP_NAME "RefCut"
!define APP_VERSION "1.0.0"
!define APP_EXE "RefCut.bat"

Name "${APP_NAME}"
OutFile "RefCut-Setup-${APP_VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\RefCut"
InstallDirRegKey HKCU "Software\RefCut" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma

!define MUI_ABORTWARNING
!define MUI_ICON "app_src\icon.ico"
!define MUI_UNICON "app_src\icon.ico"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "立即打开 RefCut"
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

Section "Install"
  SetOutPath "$INSTDIR"
  File /r /x "RefCut-Setup-*.exe" /x "*.nsi" "*.*"

  CreateDirectory "$SMPROGRAMS\RefCut"
  ; 快捷方式直接拉 pythonw，别走 .bat —— 走 bat 每次启动都会闪一个黑框
  CreateShortcut "$SMPROGRAMS\RefCut\RefCut.lnk" "$INSTDIR\pythonw.exe" '"$INSTDIR\app_src\main.py"' "$INSTDIR\app_src\icon.ico"
  CreateShortcut "$DESKTOP\RefCut.lnk" "$INSTDIR\pythonw.exe" '"$INSTDIR\app_src\main.py"' "$INSTDIR\app_src\icon.ico"

  WriteRegStr HKCU "Software\RefCut" "InstallDir" "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\RefCut\卸载 RefCut.lnk" "$INSTDIR\Uninstall.exe"

  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RefCut" "DisplayName" "RefCut"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RefCut" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RefCut" "Publisher" "RefCut"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RefCut" "UninstallString" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RefCut" "DisplayIcon" "$INSTDIR\app_src\icon.ico"
SectionEnd

Section "Uninstall"
  Delete "$DESKTOP\RefCut.lnk"
  RMDir /r "$SMPROGRAMS\RefCut"
  RMDir /r "$INSTDIR"
  DeleteRegKey HKCU "Software\RefCut"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RefCut"
SectionEnd
''', encoding="utf-8-sig")   # NSIS 3 只有带 BOM 才按 UTF-8 读，否则中文按 ACP 解析直接 abort
    # 版本号只认 app/version.py，别再手改两处
    txt = nsi.read_text(encoding="utf-8-sig").replace(
        '!define APP_VERSION "1.0.0"',
        '!define APP_VERSION "%s"' % app_version())
    nsi.write_text(txt, encoding="utf-8-sig")
    return nsi


def build_installer(py_dir, nsi, makensis, nsis_share):
    log("[5/5] 打包安装包")
    env = dict(os.environ)
    env["NSISDIR"] = str(nsis_share)
    r = subprocess.run([str(makensis), str(nsi)], cwd=str(py_dir),
                       capture_output=True, text=True, env=env)
    out = py_dir / f"RefCut-Setup-{app_version()}.exe"
    if not out.exists():
        raise RuntimeError((r.stdout + r.stderr)[-1200:])

    DIST.mkdir(exist_ok=True)
    target = DIST / out.name
    shutil.copy2(out, target)
    return target


def main():
    log("")
    log("  RefCut — 在 Linux 上打 Windows 安装包")
    log("  " + "=" * 46)

    WORK.mkdir(parents=True, exist_ok=True)
    py_dir = prepare_python()
    install_wheels(py_dir)
    copy_app(py_dir)
    makensis, nsis_share = prepare_nsis()
    nsi = write_nsi(py_dir)
    target = build_installer(py_dir, nsi, makensis, nsis_share)

    mb = target.stat().st_size / 1024 / 1024
    log("")
    log("  " + "=" * 46)
    log(f"  安装包：{target}  ({mb:.1f} MB)")
    log("  双击安装，可选路径，装完桌面有图标。")
    log("")


if __name__ == "__main__":
    main()
