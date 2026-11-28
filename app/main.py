#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RefCut 启动器
=============

不管是安装版还是源码版，都从这里进。

**最重要的一条**：出任何错都要留下痕迹。
用户看到的是"窗口闪一下就没了"——那是 pythonw 没有控制台，
错误被吞掉了。所以这里做三件事：

  1. 所有异常写进日志文件
  2. 弹一个 Windows 原生错误框（不依赖 tkinter）
  3. 日志路径直接显示在弹窗里，用户能发给我们
"""

import os
import sys
import traceback
from pathlib import Path

# ---------------------------------------------------------------- 路径

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent

# 打包后代码在 app_src/ 下
for cand in (APP_DIR, APP_DIR / "app_src"):
    if (cand / "webapp.py").exists():
        APP_DIR = cand
        break

if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def log_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or "."
        d = Path(base) / "RefCut" / "logs"
    else:
        d = Path(os.environ.get("XDG_DATA_HOME",
                                str(Path.home() / ".local" / "share"))) / "RefCut" / "logs"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        d = Path(os.environ.get("TEMP", "/tmp"))
    return d


LOG_FILE = log_dir() / "startup.log"


# ---------------------------------------------------------------- 记录

def write_log(text):
    try:
        import time
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n{'=' * 60}\n{stamp}\n{'=' * 60}\n")
            f.write(text)
            f.write("\n")
        return True
    except Exception:
        return False


def show_error(title, message):
    """弹错误框。不依赖 tkinter。"""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, str(message)[:3000], str(title), 0x10)
            return
        except Exception:
            pass
    try:
        from tkinter import Tk, messagebox
        r = Tk()
        r.withdraw()
        messagebox.showerror(title, message)
        r.destroy()
    except Exception:
        sys.stderr.write(f"\n{title}\n{message}\n")


def fail(exc, extra=""):
    """统一处理启动失败。"""
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    write_log(tb + ("\n" + extra if extra else ""))

    hint = ""
    msg = str(exc)
    low = msg.lower()
    if "tkinter" in low:
        hint = "\n\n程序缺少界面组件。请重新安装 RefCut。"
    elif "webview" in low:
        hint = ("\n\n缺少网页组件。Windows 10/11 一般自带 WebView2，"
                "如果没有，去微软官网装一下：\n"
                "https://developer.microsoft.com/microsoft-edge/webview2/")
    elif "no module named" in low:
        missing = msg.split("No module named")[-1].strip().strip("'\"")
        hint = f"\n\n缺少组件：{missing}\n请重新安装 RefCut。"

    show_error(
        "RefCut 打不开",
        f"{type(exc).__name__}: {exc}\n"
        f"{hint}\n\n"
        f"详细信息已保存到：\n{LOG_FILE}\n\n"
        f"把这个文件发给开发者，就能定位问题。"
    )


# ---------------------------------------------------------------- 启动

def check_python():
    if sys.version_info < (3, 9):
        raise RuntimeError(
            f"Python 版本太低（当前 {sys.version.split()[0]}），需要 3.9 以上。")


def check_deps():
    """启动前检查关键依赖，缺哪个就说清楚。

    这一步能挡住 90% 的"打不开"——用户看到的是具体缺什么，
    不是一句模糊的 ImportError。
    """
    missing = []

    # 1. pywebview（界面外壳）
    try:
        import webview  # noqa: F401
    except Exception as exc:
        missing.append(("pywebview", str(exc)))

    # 2. proxy_tools（pywebview 的依赖，容易漏）
    if missing:
        try:
            import proxy_tools  # noqa: F401
        except Exception:
            missing.append(("proxy_tools", "pywebview 需要它"))

    # 3. pythonnet（Windows 上 pywebview 靠它调 WebView2）
    if sys.platform == "win32":
        try:
            import clr  # noqa: F401
        except Exception as exc:
            missing.append(("pythonnet", str(exc)))

    if missing:
        names = "、".join(n for n, _ in missing)
        detail = "\n".join(f"  {n}: {e}" for n, e in missing)
        raise RuntimeError(
            f"缺少运行组件：{names}\n\n{detail}\n\n"
            f"这是安装包不完整导致的，请重新安装 RefCut。")


def check_web():
    """界面文件在不在。"""
    web = APP_DIR / "web"
    if not (web / "index.html").exists():
        raise RuntimeError(
            f"界面文件缺失：{web / 'index.html'}\n请重新安装 RefCut。")


def check_optional():
    """可选依赖只记日志，不拦启动。

    缺 faster-whisper 就只是不能转录，缺 Pillow 就只是拼不出缩略图拼图 ——
    这些都不该让整个软件打不开。

    动效渲染不能只看 playwright：core/motionrender.py 的 available() 会
    在没装 playwright 时退回 Edge/Chrome 的命令行逐帧截图，本机实际能渲染。
    以前这里硬试 import playwright，缺了就写「动效渲染不可用」，日志撒谎，
    用户和我们都以为这条路没通。现在直接问渲染器本人。
    """
    notes = []
    for mod, use in (("faster_whisper", "本地转录"),
                     ("PIL", "缩略图拼图")):
        try:
            __import__(mod)
        except Exception:
            notes.append(f"{mod} 缺失 → {use}不可用")

    # 动效渲染：问真实能力，不猜
    try:
        from core import motionrender
        ok, how = motionrender.available()
    except Exception as exc:
        ok, how = False, f"探测失败：{exc}"
    if ok:
        how_txt = "Playwright 逐帧" if how == "playwright" else "Edge/Chrome 逐帧"
        write_log(f"动效渲染：{how_txt}")
    else:
        notes.append(f"动效渲染不可用 → {how}")

    if notes:
        write_log("可选组件缺失：\n" + "\n".join("  " + n for n in notes))
    return notes


_MUTEX_HANDLE = None


def single_instance():
    """同一个用户只允许开一个 RefCut。

    用户报过「怎么两个啊」——双击两次就开两个窗口，两个窗口写同一份
    自动存档会互相覆盖。这里用命名互斥量挡住第二个实例，并把已经开着
    的窗口提到前面。
    """
    global _MUTEX_HANDLE
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL,
                                          wintypes.LPCWSTR)
        handle = kernel32.CreateMutexW(None, False, "Local\\RefCut_SingleInstance")
        if not handle:
            return True
        already = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
        _MUTEX_HANDLE = handle
        if not already:
            return True

        # 已经有一个在跑：把它的窗口翻到前面，然后自己退出
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = user32.FindWindowW(None, "RefCut — 参考驱动剪辑")
        if hwnd:
            user32.ShowWindow(hwnd, 9)      # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
        return False
    except Exception:
        return True


def main():
    write_log(f"启动 RefCut\nPython {sys.version}\n"
              f"可执行文件 {sys.executable}\n代码目录 {APP_DIR}\n"
              f"工作目录 {os.getcwd()}")

    if not single_instance():
        write_log("已经有一个 RefCut 在跑，本次启动退出。")
        return

    check_python()
    write_log("检查依赖……")
    check_deps()
    check_web()
    check_optional()
    write_log("依赖检查通过")

    import webapp
    write_log("导入 webapp 成功")
    webapp.main()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:
        fail(exc)
        sys.exit(1)
