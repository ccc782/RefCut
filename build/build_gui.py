#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RefCut 打包窗口
===============

双击 打包.bat 打开的就是这个。一个正经的窗口，有进度条、有日志，
不是黑漆漆的命令行。

它做四件事：装工具 → 下 ffmpeg → 打包 → 生成安装包。
"""

import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

BG = "#0d0f14"
PANEL = "#151821"
PANEL2 = "#1c2029"
LINE = "#2a303c"
TEXT = "#eef1f7"
MUTED = "#7d8598"
ACCENT = "#3b82f6"
GREEN = "#10b981"
RED = "#ef4444"
WARN = "#f59e0b"


class BuildWindow:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.running = False
        self.done_ok = False
        self.installer = None
        self.t0 = time.time()

        root.title("RefCut · 生成安装包")
        root.geometry("760x560")
        root.minsize(680, 480)
        root.configure(bg=BG)
        self._center()

        self._build()
        root.after(60, self._poll)
        root.after(400, self.start)

    def _center(self):
        self.root.update_idletasks()
        w, h = 760, 560
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{(sw - w)//2}+{(sh - h)//2}")

    def _build(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=26, pady=(22, 0))

        logo = tk.Canvas(head, width=40, height=40, bg=BG, highlightthickness=0)
        logo.pack(side="left", padx=(0, 14))
        logo.create_rectangle(1, 1, 39, 39, fill=ACCENT, outline="")
        logo.create_polygon(15, 11, 15, 29, 30, 20, fill="#ffffff", outline="")

        box = tk.Frame(head, bg=BG)
        box.pack(side="left")
        tk.Label(box, text="正在生成安装包", bg=BG, fg=TEXT,
                 font=("Segoe UI", 16, "bold")).pack(anchor="w")
        tk.Label(box, text="RefCut Setup · 完成后会自动问你要不要安装",
                 bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w")

        self.step = tk.Label(self.root, text="准备中……", bg=BG, fg=ACCENT,
                             font=("Segoe UI", 10))
        self.step.pack(anchor="w", padx=26, pady=(18, 6))

        self.bar = ttk.Progressbar(self.root, mode="determinate",
                                   maximum=100, length=700)
        self.bar.pack(fill="x", padx=26)

        self.pct = tk.Label(self.root, text="0%", bg=BG, fg=MUTED,
                            font=("Consolas", 9))
        self.pct.pack(anchor="e", padx=26, pady=(4, 10))

        wrap = tk.Frame(self.root, bg=PANEL, highlightbackground=LINE,
                        highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=26, pady=(0, 14))

        self.log = tk.Text(wrap, bg=PANEL, fg="#a9b4c8", bd=0,
                           highlightthickness=0, font=("Consolas", 8),
                           wrap="none", padx=12, pady=10, state="disabled")
        self.log.pack(side="left", fill="both", expand=True)

        sb = tk.Scrollbar(wrap, command=self.log.yview, width=10,
                          bg=PANEL, troughcolor=PANEL, bd=0,
                          highlightthickness=0)
        sb.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=sb.set)

        self.log.tag_configure("ok", foreground=GREEN)
        self.log.tag_configure("err", foreground=RED)
        self.log.tag_configure("warn", foreground=WARN)
        self.log.tag_configure("dim", foreground="#5b6478")

        foot = tk.Frame(self.root, bg=BG)
        foot.pack(fill="x", padx=26, pady=(0, 20))

        self.btn_install = tk.Button(
            foot, text="安装 RefCut", command=self.install,
            bg=ACCENT, fg="#ffffff", bd=0, relief="flat",
            font=("Segoe UI", 10, "bold"), padx=22, pady=9,
            activebackground="#2563eb", activeforeground="#ffffff",
            state="disabled", cursor="hand2")
        self.btn_install.pack(side="right")

        self.btn_folder = tk.Button(
            foot, text="打开文件夹", command=self.open_folder,
            bg=PANEL2, fg=TEXT, bd=0, relief="flat",
            font=("Segoe UI", 10), padx=18, pady=9,
            activebackground="#2a3040", activeforeground=TEXT,
            state="disabled", cursor="hand2")
        self.btn_folder.pack(side="right", padx=(0, 10))

        self.hint = tk.Label(foot, text="", bg=BG, fg=MUTED,
                             font=("Segoe UI", 9))
        self.hint.pack(side="left")

    # ------------------------------------------------------------ 日志

    def say(self, text, tag=None):
        self.q.put(("log", text, tag))

    def set_step(self, text, pct=None):
        self.q.put(("step", text, pct))

    def _write(self, text, tag=None):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", tag or ())
        self.log.see("end")
        self.log.configure(state="disabled")

    def _poll(self):
        try:
            while True:
                kind, payload, extra = self.q.get_nowait()
                if kind == "log":
                    self._write(payload, extra)
                elif kind == "step":
                    self.step.configure(text=payload)
                    if extra is not None:
                        self.bar.configure(value=extra)
                        self.pct.configure(text=f"{extra:.0f}%")
                elif kind == "done":
                    self._finish(payload, extra)
        except queue.Empty:
            pass
        self.root.after(60, self._poll)

    # ------------------------------------------------------------ 流程

    def start(self):
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self._step1_tools()
            self._step2_ffmpeg()
            self._step3_build()
            self._step4_installer()
            self.q.put(("done", True, self.installer))
        except Exception as exc:
            self.say("", None)
            self.say(f"[失败] {exc}", "err")
            self.say("", None)
            self.say("把上面的红字截图发给 Claude。", "warn")
            self.q.put(("done", False, None))

    def _step1_tools(self):
        self.set_step("第 1 步 / 共 4 步 · 检查打包工具", 5)
        self.say("检查 PyInstaller……", "dim")

        probe = subprocess.run(
            [sys.executable, "-c", "import PyInstaller;print(PyInstaller.__version__)"],
            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if probe.returncode == 0:
            self.say(f"  已安装 {probe.stdout.strip()}", "ok")
            self.set_step("第 1 步 / 共 4 步 · 检查打包工具", 25)
            return

        self.say("  没装，正在安装（第一次要几分钟）……", "warn")
        self._stream([sys.executable, "-m", "pip", "install",
                      "--upgrade", "pyinstaller"], start_pct=5, end_pct=25)
        self.set_step("第 1 步 / 共 4 步 · 检查打包工具", 25)

    def _step2_ffmpeg(self):
        self.set_step("第 2 步 / 共 4 步 · 准备 ffmpeg", 28)
        bin_dir = ROOT / "app" / "bin"
        have = bin_dir.exists() and all(
            (bin_dir / n).exists() for n in ("ffmpeg.exe", "ffprobe.exe"))
        if have:
            mb = sum((bin_dir / n).stat().st_size for n in
                     ("ffmpeg.exe", "ffprobe.exe")) // 1024 // 1024
            self.say(f"ffmpeg 已就位（{mb} MB），会打进安装包", "ok")
            self.set_step("第 2 步 / 共 4 步 · 准备 ffmpeg", 40)
            return

        self.say("下载 ffmpeg（约 100 MB，只需一次）……", "warn")
        self._stream([sys.executable, str(BUILD / "fetch_ffmpeg.py")],
                     start_pct=28, end_pct=40)
        self.set_step("第 2 步 / 共 4 步 · 准备 ffmpeg", 40)

    def _step3_build(self):
        self.set_step("第 3 步 / 共 4 步 · 打包程序（最慢的一步）", 42)
        self.say("", None)
        self.say("PyInstaller 开始工作……", "dim")
        self._stream([sys.executable, str(BUILD / "build_installer.py")],
                     start_pct=42, end_pct=88)
        self.set_step("第 3 步 / 共 4 步 · 打包程序（最慢的一步）", 88)

    def _step4_installer(self):
        self.set_step("第 4 步 / 共 4 步 · 生成安装包", 92)
        exe = ROOT / "dist" / "RefCut-Setup-0.1.0.exe"
        for _ in range(60):
            if exe.exists():
                self.installer = exe
                mb = exe.stat().st_size / 1024 / 1024
                self.say("", None)
                self.say(f"安装包生成好了：{exe.name}（{mb:.1f} MB）", "ok")
                self.set_step("完成", 100)
                return
            time.sleep(0.5)
        self.set_step("完成（但没找到安装包）", 100)
        self.say("程序打好了，但安装包没生成。", "warn")
        self.say("可以直接运行 dist\\RefCut\\RefCut.exe", "warn")

    def _stream(self, cmd, start_pct, end_pct):
        """跑一个子进程，把输出刷到日志里。"""
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=CREATE_NO_WINDOW)
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            self.say("  " + line, None)
            # pip 和 PyInstaller 会输出百分比，顺手推进度条
            for tok in line.replace("%", " % ").split():
                if tok.isdigit() and 0 <= int(tok) <= 100:
                    span = end_pct - start_pct
                    self.set_step(self.step.cget("text"),
                                  start_pct + span * int(tok) / 100)
                    break
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(f"命令失败（退出码 {proc.returncode}）")

    def _finish(self, ok, installer):
        self.running = False
        self.done_ok = ok
        if ok and installer:
            self.btn_install.configure(state="normal")
            self.btn_folder.configure(state="normal")
            self.hint.configure(
                text=f"用时 {(time.time() - self.t0) / 60:.1f} 分钟",
                fg=GREEN)
        elif ok:
            self.btn_folder.configure(state="normal")
            self.hint.configure(text="没生成安装包", fg=WARN)
        else:
            self.hint.configure(text="打包失败", fg=RED)
            self.set_step("打包失败", 0)

    # ------------------------------------------------------------ 动作

    def install(self):
        if not self.installer:
            return
        try:
            os.startfile(str(self.installer))
            self.say("安装程序已启动。", "ok")
        except Exception as exc:
            messagebox.showerror("打不开安装程序", str(exc))

    def open_folder(self):
        target = ROOT / "dist"
        try:
            os.startfile(str(target))
        except Exception:
            subprocess.Popen(["explorer", str(target)])


def main():
    root = tk.Tk()
    try:
        icon = ROOT / "app" / "icon.ico"
        if icon.exists():
            root.iconbitmap(default=str(icon))
    except Exception:
        pass
    BuildWindow(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        from tkinter import messagebox
        messagebox.showerror("打包窗口打不开",
                             traceback.format_exc()[-1500:])
        sys.exit(1)
