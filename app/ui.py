#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RefCut 界面
===========

双击 RefCut.pyw 打开的就是这个。

    ┌──────────────────────────────────────────────────┐
    │ RefCut   照着参考视频剪你的素材   [①参考][②素材][③生成] │
    ├──────────────────────────────────────────────────┤
    │ 参考视频卡片  │  素材卡片  │  参考的剪法卡片          │
    ├────────────────────────┬─────────────────────────┤
    │  预览（当前播放头那一帧） │  这一段来自原片的哪一秒    │
    ├────────────────────────┴─────────────────────────┤
    │  时间线：可拖、可裁、可删、可排序                    │
    ├──────────────────────────────────────────────────┤
    │  状态                              [导出 mp4]      │
    └──────────────────────────────────────────────────┘
"""

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

import engine
import workspace
import timeline as tlc
import agentpanel

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

FONT = ("Microsoft YaHei UI", 10)
FONT_S = ("Microsoft YaHei UI", 9)
FONT_H = ("Microsoft YaHei UI", 13, "bold")
FONT_B = ("Microsoft YaHei UI", 10, "bold")
MONO = ("Consolas", 9)

BG = "#0d0f14"
PANEL = "#151821"
PANEL2 = "#1c2029"
PANEL3 = "#232833"
LINE = "#2a303c"
TEXT = "#eef1f7"
MUTED = "#7d8598"
ACCENT = "#3b82f6"
ACCENT_HI = "#60a5fa"
WARM = "#f59e0b"
GREEN = "#10b981"
CLIP = "#1e3a5f"
CLIP_SEL = "#2f6bb5"
CLIP_EDGE = "#4a9eff"


def fmt(sec):
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60)
    return f"{int(m):02d}:{s:05.2f}"


class App:
    def __init__(self, root):
        self.root = root
        self.ref = None
        self.src = None
        self.transcript = None
        self.timeline = None
        self.selected = None
        self.playhead = 0.0
        self.q = queue.Queue()
        self.busy = False
        self.drag = None
        self.preview_img = None
        self.preview_token = 0
        self._preview_job = None
        self._ffmpeg_ok = False
        self.ws = None                 # 工作区（给 Agent 剪的那个文件夹）
        self.ws_root = None
        self.tmpdir = Path(tempfile.mkdtemp(prefix="refcut-"))
        # 后台线程往这里丢进度文字，主线程 _poll 时刷到状态栏
        self._status_sink = lambda m: self.q.put(("status", m, None))

        root.title("RefCut — 照着参考视频剪")
        root.geometry("1380x920")
        root.minsize(1120, 760)
        root.configure(bg=BG)

        self._style()
        self._build()
        self.root.after(80, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        ok, msg = engine.check_tools()
        self._ffmpeg_ok = ok
        if not ok:
            self.status.configure(text="缺少 ffmpeg")
            self.root.after(300, lambda: messagebox.showerror("缺少 ffmpeg", msg))
        else:
            self.status.configure(text="就绪")
        self._sync_buttons()

    @property
    def ref_path(self):
        return (self.ref or {}).get("path", "")

    @property
    def src_path(self):
        return (self.src or {}).get("path", "")

    # ------------------------------------------------------------ 样式

    def _style(self):
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except Exception:
            pass
        s.configure(".", background=BG, foreground=TEXT, fieldbackground=PANEL2,
                    bordercolor=LINE, lightcolor=LINE, darkcolor=LINE)
        s.configure("TFrame", background=BG)
        s.configure("TLabel", background=BG, foreground=TEXT, font=FONT)
        s.configure("Muted.TLabel", background=BG, foreground=MUTED, font=FONT_S)
        s.configure("Head.TLabel", background=BG, foreground=TEXT, font=FONT_H)
        s.configure("TButton", background=PANEL3, foreground=TEXT, borderwidth=0,
                    padding=(16, 10), font=FONT, relief="flat")
        s.map("TButton",
              background=[("active", "#2f3644"), ("pressed", "#3a4252"),
                          ("disabled", "#191d25")],
              foreground=[("disabled", "#4d5566")])
        s.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    font=FONT_B)
        s.map("Accent.TButton", background=[("active", "#3f7ce8"), ("disabled", "#2b3a55")])
        s.configure("Warm.TButton", background=WARM, foreground="#1a1c22",
                    font=FONT_B)
        s.map("Warm.TButton", background=[("active", "#e8a241"), ("disabled", "#4a3d2a")])
        s.configure("TProgressbar", background=ACCENT, troughcolor=PANEL2,
                    borderwidth=0, thickness=6)

    # ------------------------------------------------------------ 布局

    def _build(self):
        top = ttk.Frame(self.root, padding=(18, 14, 18, 8))
        top.pack(fill="x")
        brand = tk.Frame(top, bg=BG)
        brand.pack(side="left")

        logo = tk.Canvas(brand, width=34, height=34, bg=BG, highlightthickness=0)
        logo.pack(side="left", padx=(0, 10))
        logo.create_rectangle(1, 1, 33, 33, fill=ACCENT, outline="")
        logo.create_polygon(13, 9, 13, 25, 26, 17, fill="#ffffff", outline="")

        names = tk.Frame(brand, bg=BG)
        names.pack(side="left")
        tk.Label(names, text="RefCut", bg=BG, fg=TEXT,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w")
        tk.Label(names, text="参考视频驱动 · 智能剪辑", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(anchor="w")

        # 顶栏右侧：打开/保存工程 + 交给 Agent
        ttk.Button(top, text="打开工程", command=self.open_project)\
            .pack(side="right", padx=(8, 0))
        ttk.Button(top, text="保存工程", command=self.save_project)\
            .pack(side="right", padx=(8, 0))
        self.btn_agent = ttk.Button(top, text="交给 Agent 剪",
                                    command=self.open_workspace)
        self.btn_agent.pack(side="right", padx=(8, 0))

        self.mode = tk.StringVar(value="edl")
        modes = tk.Frame(top, bg=BG)
        modes.pack(side="right", padx=(24, 0))
        for text, value, gap in (("一比一复原", "edl", 0), ("节奏复刻", "pace", 10)):
            tk.Radiobutton(
                modes, text=text, value=value, variable=self.mode,
                command=self._mode_changed, bg=BG, fg=TEXT, selectcolor=PANEL2,
                activebackground=BG, activeforeground=TEXT, bd=0,
                highlightthickness=0, font=FONT_S,
            ).pack(side="left", padx=(gap, 0))

        # ── ChatCut 布局：左素材 / 中预览 / 右对话 / 底时间轴 ──
        body = ttk.Frame(self.root, padding=(18, 0, 18, 8))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=0, minsize=190)
        body.columnconfigure(1, weight=1)
        body.columnconfigure(2, weight=0, minsize=330)
        body.rowconfigure(0, weight=1)

        # 左：素材区
        left = tk.Frame(body, bg=PANEL, highlightbackground=LINE,
                        highlightthickness=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        lhead = tk.Frame(left, bg=PANEL)
        lhead.pack(fill="x", padx=12, pady=(11, 0))
        tk.Label(lhead, text="素材", bg=PANEL, fg=TEXT,
                 font=("Segoe UI", 10, "bold")).pack(side="left")
        tk.Button(lhead, text="＋", command=self.pick_src, bg=PANEL2, fg=TEXT,
                  bd=0, relief="flat", font=("Segoe UI", 10),
                  activebackground="#2a3040", cursor="hand2",
                  width=2).pack(side="right")

        tk.Frame(left, bg=LINE, height=1).pack(fill="x", padx=12, pady=(8, 0))

        self.media_list = tk.Frame(left, bg=PANEL)
        self.media_list.pack(fill="both", expand=True, padx=8, pady=8)
        self.media_hint = tk.Label(
            self.media_list, text="还没有素材\n点上面的 ＋ 导入",
            bg=PANEL, fg="#3d4657", font=("Segoe UI", 9), justify="left")
        self.media_hint.pack(anchor="w", padx=6, pady=10)

        # 参考视频按钮放左栏底部
        tk.Frame(left, bg=LINE, height=1).pack(fill="x", padx=12)
        self.btn_ref = tk.Button(
            left, text="① 导入参考视频", command=self.pick_ref,
            bg=PANEL2, fg=TEXT, bd=0, relief="flat", font=("Segoe UI", 9),
            activebackground="#2a3040", cursor="hand2", pady=7)
        self.btn_ref.pack(fill="x", padx=10, pady=(8, 4))
        self.btn_plan = tk.Button(
            left, text="② 生成时间线", command=self.generate,
            bg=ACCENT, fg="#ffffff", bd=0, relief="flat",
            font=("Segoe UI", 9, "bold"), activebackground="#2563eb",
            cursor="hand2", pady=8, state="disabled")
        self.btn_plan.pack(fill="x", padx=10, pady=(0, 10))

        self.card_ref = tk.Label(left, text="", bg=PANEL, fg=MUTED,
                                 font=("Segoe UI", 7), justify="left",
                                 wraplength=165)
        self.card_ref.pack(fill="x", padx=12, pady=(0, 6))

        # 中：预览（全部用 grid，不能和 pack 混用）
        center = tk.Frame(body, bg=BG)
        center.grid(row=0, column=1, sticky="nsew", padx=(0, 10))
        center.rowconfigure(0, weight=1)
        center.columnconfigure(0, weight=1)

        self.preview = tk.Canvas(center, bg="#08090c", highlightthickness=0)
        self.preview.grid(row=0, column=0, sticky="nsew")
        self.preview.bind("<Configure>", lambda e: self._preview_later())

        pbar = tk.Frame(center, bg=BG)
        pbar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        pbar.columnconfigure(0, weight=1)

        self.lbl_pick = tk.Label(pbar, text="", bg=BG, fg=MUTED,
                                 font=("Segoe UI", 8), anchor="w")
        self.lbl_pick.grid(row=0, column=0, sticky="w")

        self.btn_export = tk.Button(
            pbar, text="导出 mp4", command=self.export, bg=WARM,
            fg="#1a1c22", bd=0, relief="flat",
            font=("Segoe UI", 8, "bold"), padx=12, pady=3,
            activebackground="#e8a241", cursor="hand2", state="disabled")
        self.btn_export.grid(row=0, column=2, padx=(6, 0))
        self.btn_preview = tk.Button(
            pbar, text="试看", command=self.preview_play, bg=PANEL2,
            fg=TEXT, bd=0, relief="flat", font=("Segoe UI", 8),
            padx=12, pady=3, activebackground="#2a3040",
            cursor="hand2", state="disabled")
        self.btn_preview.grid(row=0, column=1)

        # 右：Agent 对话
        self.agent = agentpanel.AgentPanel(body, self)
        self.agent.grid(row=0, column=2, sticky="nsew")

        # 卡片信息挪到详情区

        tl = ttk.Frame(self.root, padding=(18, 0, 18, 6))
        tl.pack(fill="x")
        ttk.Label(tl, text="时间线", style="Head.TLabel").pack(side="left")
        self.lbl_total = ttk.Label(tl, text="", style="Muted.TLabel")
        self.lbl_total.pack(side="left", padx=10)
        ttk.Label(tl, text="滚轮缩放 · Shift+滚轮平移 · 拖两边裁剪 · S 切开 · Del 删除",
                  style="Muted.TLabel").pack(side="right", padx=(0, 12))
        ttk.Button(tl, text="删除", command=self.delete_selected)\
            .pack(side="right", padx=(0, 8))
        ttk.Button(tl, text="切开", command=self.split_at_playhead)\
            .pack(side="right", padx=(0, 8))
        ttk.Button(tl, text="适配", command=lambda: self.canvas.zoom_to_fit())\
            .pack(side="right", padx=(0, 8))
        ttk.Button(tl, text="−", width=3,
                   command=lambda: self.canvas.zoom_out())\
            .pack(side="right", padx=(0, 4))
        ttk.Button(tl, text="+", width=3,
                   command=lambda: self.canvas.zoom_in())\
            .pack(side="right", padx=(0, 4))

        self.canvas = tlc.Timeline(
            self.root,
            on_change=self._timeline_changed,
            on_seek=self._timeline_seek,
            height=240)
        self.canvas.pack(fill="both", expand=True, padx=18, pady=(0, 8))
        self.root.bind("<Delete>", lambda e: self.delete_selected())
        self.root.bind("<BackSpace>", lambda e: self.delete_selected())
        self.root.bind("<s>", lambda e: self.split_at_playhead())
        self.root.bind("<S>", lambda e: self.split_at_playhead())
        self.root.bind("<Control-equal>", lambda e: self.canvas.zoom_in())
        self.root.bind("<Control-minus>", lambda e: self.canvas.zoom_out())

        bottom = ttk.Frame(self.root, padding=(18, 2, 18, 14))
        bottom.pack(fill="x")
        self.status = ttk.Label(bottom, text="就绪", style="Muted.TLabel")
        self.status.pack(side="left")
        self.progress = ttk.Progressbar(bottom, mode="determinate",
                                        length=200, maximum=100)
        self.progress.pack(side="left", padx=12)
        # 底部只放状态和进度；导出/试看按钮在预览下方
        self.lbl_hint = ttk.Label(bottom, text="", style="Muted.TLabel")
        self.lbl_hint.pack(side="right")

    # ------------------------------------------------------------ 后台任务

    def work(self, fn, done=None, text="", determinate=False):
        if self.busy:
            return
        self.busy = True
        if text:
            self.status.configure(text=text)
        if determinate:
            self.progress.configure(mode="determinate", value=0, maximum=100)
        else:
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
        self._sync_buttons()

        def run():
            try:
                self.q.put(("ok", fn(), done))
            except Exception as exc:
                self.q.put(("err", f"{type(exc).__name__}: {exc}",
                            traceback.format_exc()))

        threading.Thread(target=run, daemon=True).start()

    def report_progress(self, frac):
        """后台线程调用；投递到主线程更新进度条。"""
        self.q.put(("progress", frac, None))

    def _poll(self):
        try:
            while True:
                kind, payload, extra = self.q.get_nowait()
                if kind == "status":
                    self.status.configure(text=payload)
                    continue
                if kind == "progress":
                    self.progress.configure(mode="determinate",
                                            value=round(payload * 100))
                    self.status.configure(text=f"导出中…… {payload * 100:.0f}%")
                    continue
                self.busy = False
                self.progress.stop()
                self.progress.configure(mode="determinate", value=0)
                self._sync_buttons()
                if kind == "ok":
                    if extra:
                        extra(payload)
                else:
                    self.status.configure(text="出错")
                    messagebox.showerror("出错", payload + "\n\n" + (extra or "")[-1500:])
        except queue.Empty:
            pass
        self.root.after(80, self._poll)

    def _sync_buttons(self):
        idle = not self.busy and self._ffmpeg_ok
        has_clips = bool(self.timeline and self.timeline.get("clips"))
        self.btn_ref.configure(state="normal" if idle else "disabled")
        self.btn_plan.configure(
            state="normal" if (idle and self.ref and self.src) else "disabled")
        self.btn_export.configure(
            state="normal" if (idle and has_clips) else "disabled")
        self.btn_preview.configure(
            state="normal" if (idle and has_clips) else "disabled")

    # ------------------------------------------------------------ 选文件

    def pick_ref(self):
        path = filedialog.askopenfilename(
            title="选择参考视频",
            filetypes=[("视频", "*.mp4 *.mov *.mkv *.avi *.flv *.ts *.m4v"),
                       ("所有文件", "*.*")])
        if not path:
            return

        def done(res):
            self.ref = res
            s = res["stats"]
            self.card_ref.configure(
                text=f"{res['name']}\n{fmt(res['duration'])} · "
                     f"{res['width']}×{res['height']} · {res['fps']:g}fps\n"
                     f"{s['cutCount']} 刀 · 中位镜头 {s['medianShot']} 秒")
            self._update_info()
            self.status.configure(text="参考视频分析好了")
            self.timeline = None
            self.draw_timeline()
            self._sync_buttons()

        self.work(lambda: engine.analyze_reference(path), done, "分析参考视频……")

    def pick_src(self):
        path = filedialog.askopenfilename(
            title="选择素材（要剪的那条）",
            filetypes=[("视频", "*.mp4 *.mov *.mkv *.avi *.flv *.ts *.m4v"),
                       ("所有文件", "*.*")])
        if not path:
            return

        def done(res):
            self.src = res
            st = res["stats"]
            self._add_media_card(res)
            self.status.configure(text="素材分析好了")
            self.timeline = None
            self.draw_timeline()
            self._sync_buttons()

        self.work(lambda: engine.analyze_source(path), done, "分析素材……")

    def _add_media_card(self, res):
        """在左栏放一张素材卡片。"""
        if getattr(self, "media_hint", None) is not None:
            try:
                self.media_hint.destroy()
            except Exception:
                pass
            self.media_hint = None

        card = tk.Frame(self.media_list, bg=PANEL2,
                        highlightbackground=LINE, highlightthickness=1)
        card.pack(fill="x", pady=(0, 6))

        thumb = tk.Canvas(card, width=160, height=90, bg="#08090c",
                          highlightthickness=0)
        thumb.pack(padx=8, pady=(8, 0))

        # 抽一帧当缩略图
        def grab():
            import subprocess
            out = self.tmpdir / f"thumb_{int(time.time()*1000)}.png"
            try:
                subprocess.run(
                    [engine.FFMPEG, "-y", "-v", "error", "-ss", "1",
                     "-i", res["path"], "-frames:v", "1",
                     "-vf", "scale=160:-2", str(out)],
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0)
                if out.exists():
                    img = tk.PhotoImage(file=str(out))
                    self.root.after(0, lambda: (
                        thumb.delete("all"),
                        thumb.create_image(80, 45, image=img),
                        setattr(self, "_thumb_ref", img)))
            except Exception:
                pass
        threading.Thread(target=grab, daemon=True).start()

        tk.Label(card, text=res["name"][:22], bg=PANEL2, fg=TEXT,
                 font=("Segoe UI", 8), anchor="w").pack(fill="x", padx=8)
        tk.Label(card, text=f"{fmt(res['duration'])} · {res['width']}×{res['height']}",
                 bg=PANEL2, fg=MUTED, font=("Segoe UI", 7),
                 anchor="w").pack(fill="x", padx=8, pady=(0, 8))

    def _update_info(self):
        """把参考视频的分析结果写进左栏那张卡片。"""
        if not self.ref:
            self.card_ref.configure(text="")
            return
        s = self.ref["stats"]
        lines = [
            f"切 {s['cutCount']} 刀 · 中位 {s['medianShot']}s",
        ]
        if s.get("hardCutRatio") is not None:
            lines.append(f"硬切 {s['hardCutRatio']:.0%}")
        if self.ref.get("bpm"):
            lines.append(f"{self.ref['bpm']} BPM")
        self.card_ref.configure(text="\n".join(lines))

    # ------------------------------------------------------------ 生成

    def _mode_changed(self):
        self._update_info()

    def generate(self):
        if not (self.ref and self.src):
            return

        mode = self.mode.get()

        def job():
            if mode == "edl":
                import match
                res = match.build_edl(self.ref["path"], self.src["path"],
                                      self._status_sink)
                if res.get("ok"):
                    res["fps"] = self.src["fps"]
                    res["width"] = self.src["width"]
                    res["height"] = self.src["height"]
                    res["hasAudio"] = self.src.get("hasAudio", True)
                    res["mode"] = "edl"
                return res
            return engine.plan_timeline(self.ref, self.src)

        def done(res):
            if not res.get("ok"):
                self.status.configure(text="生成失败")
                self._sync_buttons()
                messagebox.showwarning("生成失败", res.get("error", "未知原因"))
                return
            self.timeline = res
            self.selected = None
            self.playhead = 0.0
            self.lbl_total.configure(
                text=f"{len(res['clips'])} 段 · 共 {fmt(res['duration'])}")
            self.draw_timeline()
            self.draw_preview()
            self.show_detail()
            extra = ""
            if res.get("coveredRatio") is not None:
                extra = f"（对上成片 {res['coveredRatio']:.0%}）"
            self.status.configure(text="时间线好了：可以拖、裁、删" + extra)
            self._sync_buttons()

        label = "一比一还原中……" if mode == "edl" else "生成时间线……"
        self.work(job, done, label)

    # ------------------------------------------------------------ 时间线

    def draw_timeline(self):
        if not self.timeline:
            self.canvas.set_clips([], 0)
            return
        self.canvas.set_clips(self.timeline.get("clips", []),
                              self.timeline.get("duration", 0))
        if self.timeline.get("clips"):
            self.canvas.zoom_to_fit()

    def _timeline_changed(self):
        """用户在时间轴上改完，把结果写回时间线对象。"""
        if not self.timeline:
            return
        self.timeline["clips"] = self.canvas.clips
        self.timeline["duration"] = self.canvas.duration
        self.selected = self.canvas.selected
        self._reflow()

    def _timeline_seek(self, t):
        self.playhead = t
        self.draw_preview()
        self.show_detail()

    def _clip_at(self, t):
        if not self.timeline or not self.timeline.get("clips"):
            return None
        for i, c in enumerate(self.timeline["clips"]):
            if c["start"] - 1e-6 <= t <= c["start"] + c["duration"] + 1e-6:
                return i
        return None

    def _reflow(self):
        if not self.timeline:
            return
        cursor = 0.0
        for c in self.timeline["clips"]:
            c["start"] = round(cursor, 2)
            cursor += c["duration"]
        self.timeline["duration"] = round(cursor, 2)
        self.lbl_total.configure(
            text=f"{len(self.timeline['clips'])} 段 · 共 {fmt(cursor)}")
        self._sync_buttons()

    def split_at_playhead(self):
        if not self.canvas.split_at_playhead():
            return
        self._timeline_changed()

    def delete_selected(self):
        if not self.canvas.delete_selected():
            return
        self._timeline_changed()
        self.show_detail()

    # ------------------------------------------------------------ 预览

    def _src_time_at(self, t):
        idx = self._clip_at(t)
        if idx is None:
            return None, None
        clip = self.timeline["clips"][idx]
        off = min(max(0.0, t - clip["start"]), clip["duration"] - 0.05)
        return idx, clip["srcStart"] + off

    def _preview_later(self):
        """窗口拖动时不要每像素都抽一帧。"""
        if self._preview_job:
            try:
                self.root.after_cancel(self._preview_job)
            except Exception:
                pass
        self._preview_job = self.root.after(220, self.draw_preview)

    def draw_preview(self):
        c = self.preview
        c.delete("all")
        w = c.winfo_width() or 600
        h = c.winfo_height() or 340

        if not self.timeline or not self.timeline.get("clips") or not self.src:
            c.create_text(w / 2, h / 2 - 26, text="REF CUT", fill="#1e2633",
                          font=("Segoe UI", 30, "bold"))
            c.create_text(w / 2, h / 2 + 18,
                          text="选好参考视频和素材，点「③ 生成时间线」",
                          fill="#3d4657", font=("Segoe UI", 10))
            return

        idx, st = self._src_time_at(self.playhead)
        if st is None:
            c.create_text(w / 2, h / 2, text="播放头不在任何片段上",
                          fill=MUTED, font=FONT)
            return

        self.preview_token += 1
        token = self.preview_token
        out = self.tmpdir / f"frame_{token}.png"
        src = self.src["path"]
        target_w = min(960, max(320, w))

        def job():
            cmd = [engine.FFMPEG, "-y", "-v", "error", "-ss", f"{st:.3f}",
                   "-i", src, "-frames:v", "1",
                   "-vf", f"scale={target_w}:-2", str(out)]
            kwargs = {"creationflags": CREATE_NO_WINDOW} if sys.platform == "win32" else {}
            subprocess.run(cmd, capture_output=True, **kwargs)
            if token != self.preview_token:
                return
            try:
                img = tk.PhotoImage(file=str(out))
            except Exception:
                return
            self.root.after(0, lambda: self._show_frame(img))

        threading.Thread(target=job, daemon=True).start()

    def _show_frame(self, img):
        c = self.preview
        c.delete("all")
        w = c.winfo_width() or 600
        h = c.winfo_height() or 340
        iw, ih = img.width(), img.height()
        if iw > w or ih > h:
            f = max(1, int(max(iw / w, ih / h) + 0.999))
            img = img.subsample(f)
            iw, ih = img.width(), img.height()
        self.preview_img = img
        c.create_image(w / 2, h / 2, image=img)

    def show_detail(self):
        """片段信息直接显示在预览下方那行，不另开面板。"""
        if not self.timeline or not self.timeline.get("clips"):
            self.lbl_pick.configure(text="")
            return
        idx, st = self._src_time_at(self.playhead)
        total = len(self.timeline["clips"])
        if idx is None:
            self.lbl_pick.configure(text="")
            return
        clip = self.timeline["clips"][idx]
        self.lbl_pick.configure(
            text=f"第 {idx + 1} / {total} 段 · 长 {clip['duration']:.2f}s · "
                 f"取自原片 {fmt(clip['srcStart'])}")

    # ------------------------------------------------------------ 工程

    def save_project(self):
        if not (self.timeline and self.timeline.get("clips")):
            messagebox.showinfo("还没有时间线", "先生成时间线，再保存工程。")
            return
        out = filedialog.asksaveasfilename(
            title="保存工程", defaultextension=".refcut",
            initialfile="我的工程.refcut",
            filetypes=[("RefCut 工程", "*.refcut"), ("JSON", "*.json")])
        if not out:
            return
        data = {
            "version": 1,
            "reference": self.ref,
            "source": self.src,
            "timeline": self.timeline,
        }
        Path(out).write_text(json.dumps(data, ensure_ascii=False, indent=1),
                             encoding="utf-8")
        self.status.configure(text=f"工程已保存：{Path(out).name}")

    def open_project(self):
        path = filedialog.askopenfilename(
            title="打开工程",
            filetypes=[("RefCut 工程", "*.refcut"), ("JSON", "*.json"),
                       ("所有文件", "*.*")])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception as exc:
            messagebox.showerror("打不开", f"{path}\n\n{exc}")
            return
        self.ref = data.get("reference")
        self.src = data.get("source")
        self.timeline = data.get("timeline")
        self.selected = None
        self.playhead = 0.0

        if self.ref:
            s = self.ref["stats"]
            self.card_ref.configure(
                text=f"{self.ref['name']}\n{fmt(self.ref['duration'])} · "
                     f"{self.ref['width']}×{self.ref['height']}\n"
                     f"{s['cutCount']} 刀 · 中位镜头 {s['medianShot']} 秒")
            self._update_info()
        if self.src:
            st = self.src["stats"]
            self._add_media_card(self.src)
        if self.timeline:
            self.lbl_total.configure(
                text=f"{len(self.timeline['clips'])} 段 · "
                     f"共 {fmt(self.timeline['duration'])}")
        self.draw_timeline()
        self.draw_preview()
        self.show_detail()
        self._sync_buttons()
        self.status.configure(text=f"工程已打开：{Path(path).name}")

    # ------------------------------------------------------------ Agent 工作区

    def open_workspace(self):
        """把当前工程变成一个文件夹，交给本地 Agent 剪。"""
        if not (self.timeline and self.timeline.get("clips")):
            messagebox.showinfo("还没有时间线", "先生成一条时间线，再交给 Agent。")
            return

        base = filedialog.askdirectory(title="选一个文件夹放工程（Agent 会读写它）")
        if not base:
            return

        name = "我的剪辑"
        root = workspace.default_root(base, name)
        try:
            self.ws = workspace.Workspace(root, name)
            self.ws.create(
                self.timeline.get("source", ""),
                self.timeline,
                (self.ref or {}).get("path"),
            )
            self.ws_root = root
        except Exception as exc:
            messagebox.showerror("建工作区失败", f"{exc}")
            return

        self.status.configure(text=f"工作区已建立：{root.name}")
        self._agent_running = True
        self._poll_workspace()

        messagebox.showinfo(
            "工作区已建立",
            f"文件夹：\n{root}\n\n"
            "把下面这句话发给你的 Agent（Codex / Claude Code 都行）：\n\n"
            f"  读一下 {root} 里的 README.md，然后按里面的说明剪这条视频。\n\n"
            "它改完，这边的时间线会自动跟着变。")

    def _poll_workspace(self):
        """每 1.5 秒看一眼 requests/，有单子就执行。"""
        if not self.ws or not self.timeline:
            return
        try:
            tl, handled = self.ws.poll(
                self.timeline.get("source", ""), self.timeline)
            if handled:
                self.timeline = tl
                self.selected = None
                self._reflow()
                self.draw_timeline()
                self.show_detail()
                ok = [h for h in handled if h.get("ok")]
                bad = [h for h in handled if not h.get("ok")]
                msg = f"Agent 改完了：{len(ok)} 单成功"
                if bad:
                    msg += f"，{len(bad)} 单被拒（{bad[0].get('code')}）"
                self.status.configure(text=msg)
        except Exception as exc:
            self.status.configure(text=f"Agent 轮询出错：{exc}")
        self.root.after(1500, self._poll_workspace)

    # ------------------------------------------------------------ 试看 / 导出

    def preview_play(self):
        """试看：渲染成临时文件再用系统播放器打开。"""
        if not (self.timeline and self.timeline.get("clips")):
            return
        out = self.tmpdir / "preview.mp4"
        self.status.configure(text="生成试看片段……")

        def job():
            engine.render_timeline(self.timeline, str(out), crf=26,
                                   preset="ultrafast",
                                   on_progress=self.report_progress)
            return out

        def done(path):
            self.status.configure(text="试看片段好了")
            try:
                os.startfile(str(path))
            except Exception:
                subprocess.Popen(["explorer", "/select,", str(path)])

        self.work(job, done, "生成试看片段……", determinate=True)

    def export(self):
        if not (self.timeline and self.timeline.get("clips")):
            return
        out = filedialog.asksaveasfilename(
            title="导出 mp4", defaultextension=".mp4",
            initialfile="RefCut_成片.mp4",
            filetypes=[("MP4 视频", "*.mp4")])
        if not out:
            return

        def done(path):
            self.status.configure(text="导出完成")
            self._sync_buttons()
            if messagebox.askyesno("导出完成",
                                   f"已保存：\n{path}\n\n现在打开看看？"):
                try:
                    os.startfile(path)
                except Exception:
                    subprocess.Popen(["explorer", "/select,", path])

        def job():
            engine.render_timeline(self.timeline, out,
                                   on_progress=self.report_progress)
            return out

        self.work(job, done, "导出中……", determinate=True)

    # ------------------------------------------------------------ 收尾

    def on_close(self):
        try:
            for f in self.tmpdir.glob("*.png"):
                f.unlink(missing_ok=True)
            self.tmpdir.rmdir()
        except Exception:
            pass
        self.root.destroy()


def _icon_path():
    """图标在源码目录、打包目录、单文件解包目录里的位置都不一样，都找一遍。"""
    cands = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        cands.append(Path(bundle) / "icon.ico")
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / "icon.ico")
    here = Path(__file__).resolve().parent
    cands += [here / "icon.ico", here.parent / "icon.ico"]
    for c in cands:
        if c.exists():
            return c
    return None


def main():
    root = tk.Tk()
    try:
        icon = _icon_path()
        if icon:
            root.iconbitmap(default=str(icon))
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
