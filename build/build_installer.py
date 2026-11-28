#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一键打包成 Windows 安装包
=========================

双击 build\\打包.bat，等一会儿，dist\\ 里就会出现：

    RefCut-Setup-0.1.0.exe      ← 这个就是安装包，双击安装
    RefCut-0.1.0-portable.zip   ← 免安装版（可选）

做的事情：
  1. 检查 Python / PyInstaller，缺就自动装
  2. 画图标
  3. 把程序打成单目录（含 ffmpeg，如果 app\\bin 里有）
  4. 用 Inno Setup 生成安装包；没有就自动下载

不需要联网也能跑，除非要下载 PyInstaller 或 Inno Setup。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
BUILD = ROOT / "build"
DIST = ROOT / "dist"
WORK = ROOT / "build" / "_work"

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    from version import (APP_VERSION, APP_NAME as APP_NAME,
                         APP_PUBLISHER, APP_COPYRIGHT)
except Exception:
    APP_NAME = "RefCut"
    APP_VERSION = "1.0.0"
    APP_PUBLISHER = "RefCut"
    APP_COPYRIGHT = ""
APP_EXE = "RefCut.exe"

ISCC_URLS = [
    "https://jrsoftware.org/download.php/is.exe",
]
ISCC_ALT = "https://files.jrsoftware.org/is/6/innosetup-6.4.3.exe"


def log(msg):
    print(msg, flush=True)


def run(args, **kw):
    log("  $ " + " ".join(str(a) for a in args))
    p = subprocess.run(args, **kw)
    if p.returncode != 0:
        raise SystemExit(f"failed (exit code {p.returncode}）")
    return p


def run_live(args, cwd=None):
    """实时输出。打包要几分钟，不刷屏用户会以为死了。"""
    log("  $ " + " ".join(str(a) for a in args))
    p = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", bufsize=1)
    for line in p.stdout:
        log("    " + line.rstrip())
    p.wait()
    if p.returncode != 0:
        raise SystemExit(f"failed (exit code {p.returncode}）")
    return p


# ---------------------------------------------------------------- 环境

def ensure_pyinstaller():
    try:
        import PyInstaller  # noqa: F401
        log("  PyInstaller already installed")
        return
    except ImportError:
        pass
    log("  Installing PyInstaller...")
    run_live([sys.executable, "-m", "pip", "install", "--upgrade", "pyinstaller"])


def ensure_runtime():
    """界面外壳和转录，缺了软件打不开 / 不能转写。"""
    for pkg, note in (
        ("pywebview>=5.0", "界面会退回 Tkinter 版"),
        ("faster-whisper>=1.0", "转录不可用，其余正常"),
    ):
        try:
            log(f"  Installing {pkg} ...")
            run_live([sys.executable, "-m", "pip", "install", "--upgrade", pkg])
        except SystemExit:
            log(f"  [WARN] {pkg} failed — {note}")


def ensure_icon():
    icon = APP / "icon.ico"
    if icon.exists():
        log(f"  Icon exists: {icon.name}")
        return icon
    log("  Generating icon...")
    run([sys.executable, str(BUILD / "make_icon.py")])
    if not icon.exists():
        raise SystemExit("Icon generation failed")
    return icon


def find_ffmpeg():
    """只检查 app\\bin 里有没有 ffmpeg；下载交给 fetch_ffmpeg.py。"""
    dest = APP / "bin"
    need = ("ffmpeg.exe", "ffprobe.exe")
    ok = dest.exists() and all((dest / n).exists() for n in need)
    if ok:
        sizes = [f"{(dest / n).stat().st_size // 1024 // 1024}MB" for n in need]
        log(f"  ffmpeg ready ({' / '.join(sizes)}), will be bundled")
    else:
        log("  No ffmpeg: smaller installer, user must install it.")
    return ok


def pyinstaller():
    log("Building app (slow the first time)...")
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(exist_ok=True)

    run_live([
        sys.executable, "-m", "PyInstaller",
        str(BUILD / "refcut.spec"),
        "--noconfirm",
        "--clean",
        "--distpath", str(DIST),
        "--workpath", str(WORK),
    ])

    exe_dir = DIST / APP_NAME
    if not (exe_dir / APP_EXE).exists():
        raise SystemExit(f"Not generated: {exe_dir / APP_EXE}")
    log(f"  Done: {exe_dir}")


def make_iss(icon, iscc):
    """生成 Inno Setup 脚本。

    中文语言包不是 Inno 自带（要单独下），所以只有本机确实有
    ChineseSimplified.isl 时才启用中文，否则退回英文，保证一定能编出来。
    """
    src = DIST / APP_NAME
    iss = BUILD / "_refcut.iss"

    lang_block = ""
    isl = iscc.parent / "Languages" / "ChineseSimplified.isl"
    if isl.exists():
        lang_block = (
            '\n[Languages]\n'
            'Name: "chinesesimplified"; MessagesFile: "compiler:Languages\\ChineseSimplified.isl"\n'
        )

    src_windows = str(src).replace("/", "\\")
    icon_windows = str(icon).replace("/", "\\")

    iss.write_text(f"""#define MyAppName "{APP_NAME}"
#define MyAppVersion "{APP_VERSION}"
#define MyAppPublisher "{APP_PUBLISHER}"
#define MyAppExeName "{APP_EXE}"

[Setup]
AppId={{{{B4F1A9C2-6E3D-4B77-9E51-2C7A8D0F5E31}}}}
AppName={{#MyAppName}}
AppVersion={{#MyAppVersion}}
AppPublisher={{#MyAppPublisher}}
DefaultDirName={{localappdata}}\\Programs\\{{#MyAppName}}
DefaultGroupName={{#MyAppName}}
DisableProgramGroupPage=yes
OutputDir={str(DIST).replace('/', chr(92))}
OutputBaseFilename={APP_NAME}-Setup-{APP_VERSION}
SetupIconFile={icon_windows}
UninstallDisplayIcon={{app}}\\{{#MyAppExeName}}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=yes
RestartApplications=no
{lang_block}
[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: checkedonce

[Files]
Source: "{src_windows}\*"; DestDir: "{{app}}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{{group}}\\{{#MyAppName}}"; Filename: "{{app}}\\{{#MyAppExeName}}"
Name: "{{autodesktop}}\\{{#MyAppName}}"; Filename: "{{app}}\\{{#MyAppExeName}}"; Tasks: desktopicon

[Run]
Filename: "{{app}}\\{{#MyAppExeName}}"; Description: "立即打开 RefCut"; Flags: nowait postinstall skipifsilent
""", encoding="utf-8")
    return iss


def find_iscc():
    for cand in (
        Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        BUILD / "tools" / "innosetup" / "ISCC.exe",
    ):
        if cand.exists():
            return cand
    return None


def install_innosetup():
    """没有 Inno Setup 就下载官方安装包，静默装到用户目录。"""
    log("  No Inno Setup, downloading (~5MB)...")
    tools = BUILD / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    setup = tools / "innosetup.exe"

    errors = []
    for url in ISCC_URLS + [ISCC_ALT]:
        try:
            log(f"    Download {url}")
            with urllib.request.urlopen(url, timeout=90) as r, open(setup, "wb") as f:
                shutil.copyfileobj(r, f)
            if setup.stat().st_size > 1_000_000:
                break
            errors.append(f"{url}: file too small")
        except Exception as exc:
            errors.append(f"{url}: {exc}")
    else:
        raise SystemExit("Inno Setup download failed:\n  " + "\n  ".join(errors))

    log("    Silent install...")
    subprocess.run([
        str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
        "/CURRENTUSER", "/DIR=" + str(tools / "innosetup"),
    ], check=False)

    found = find_iscc()
    if not found:
        raise SystemExit(
            "Inno Setup install failed.\n"
            "Install it from https://jrsoftware.org/isdl.php then retry.")
    return found


def make_installer(icon):
    iscc = find_iscc() or install_innosetup()
    log(f"  Using {iscc}")
    iss = make_iss(icon, iscc)
    run([str(iscc), str(iss)])
    out = DIST / f"{APP_NAME}-Setup-{APP_VERSION}.exe"
    if not out.exists():
        raise SystemExit("Installer not created")
    return out


def make_portable():
    """顺手打一个免安装 zip，换电脑直接解压就能用。"""
    src = DIST / APP_NAME
    if not src.exists():
        return None
    out = DIST / f"{APP_NAME}-{APP_VERSION}-portable.zip"
    log("  Building portable zip...")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in src.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(src))
    return out


def smoke_test():
    """打包完先自己开一次，确认不会一启动就崩。

    起一个独立进程跑 3 秒；只要不是立刻退出，就认为入口没问题。
    这不是完整测试，但能挡住"打出来根本打不开"这种最糟的情况。
    """
    exe = DIST / APP_NAME / APP_EXE
    if not exe.exists():
        return False
    log("  Smoke test (3s)...")
    try:
        p = subprocess.Popen([str(exe)])
        time.sleep(3)
        alive = p.poll() is None
        if alive:
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()
        return alive
    except Exception as exc:
        log(f"    Smoke test failed: {exc}")
        return False


# ---------------------------------------------------------------- 主流程

def main():
    t0 = time.time()
    log("")
    log(f"  Building {APP_NAME} {APP_VERSION}")
    log("  " + "-" * 46)

    if sys.platform != "win32" and "--force" not in sys.argv:
        raise SystemExit("Windows only. (use --force to try anyway)")

    log("[1/5] Checking environment")
    ensure_pyinstaller()
    ensure_runtime()
    log("  Python " + sys.version.split()[0])

    log("[2/5] Preparing icon and ffmpeg")
    icon = ensure_icon()
    find_ffmpeg()

    log("[3/5] Building app")
    pyinstaller()

    ok = smoke_test()
    if ok:
        log("  Starts OK")
    else:
        log("  Warning: exited within 3s. Installer still built,")
        log("        if it crashes, send %TEMP%\\RefCut.log")

    log("[4/5] Building installer")
    try:
        setup = make_installer(icon)
    except SystemExit as exc:
        log(f"  Installer failed: {exc}")
        log("  App is built, you can run dist\\RefCut\\RefCut.exe")
        setup = None

    log("[5/5] Finishing")
    portable = make_portable()

    log("")
    log("  " + "-" * 46)
    if setup:
        mb = setup.stat().st_size / 1024 / 1024
        log(f"  Installer: {setup}  ({mb:.1f} MB)")
        log("  Double-click to install.")
    if portable:
        mb = portable.stat().st_size / 1024 / 1024
        log(f"  Portable: {portable}  ({mb:.1f} MB)")
    log(f"  Time: {time.time() - t0:.0f} s")
    log("")


if __name__ == "__main__":
    main()
