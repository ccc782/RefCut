#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
时间轴（剪映风格）
=================

自己画的 Canvas 时间轴，不是列表。

能做的：
    滚轮           缩放（以鼠标位置为中心）
    Shift+滚轮     左右平移
    空格拖动       平移
    拖播放头       预览跳转
    点片段         选中
    拖片段中间     换顺序
    拖片段两边     裁长裁短
    Delete         删除选中
    S              在播放头切开
    Ctrl+滚轮      上下缩放（轨道高度）

坐标系：一个片段的 x = (时间 - 视口起点) * 每秒像素数
"""

# tkinter 在嵌入式 Python 里可能不存在（打包版就是）。
# 这个模块只在 Tkinter 备用界面用，缺了它不影响网页版。
try:
    import tkinter as tk
    from tkinter import ttk
    TK_AVAILABLE = True
except ImportError:      # pragma: no cover
    tk = None
    ttk = None
    TK_AVAILABLE = False

BG = "#0d0f14"
LANE = "#11141b"
LANE_ALT = "#151922"
GRID = "#1e242f"
GRID_MAJOR = "#2b3444"
RULER = "#0f1218"
TEXT = "#eef1f7"
MUTED = "#6b7488"
ACCENT = "#3b82f6"
ACCENT_HI = "#60a5fa"
CLIP = "#1e3a5f"
CLIP_SEL = "#2f6bb5"
CLIP_EDGE = "#4a9eff"
WARM = "#f59e0b"
HANDLE = "#7fb2e8"


# 没有 tkinter 时给个空基类，让模块能 import（只是不能用）
_Base = tk.Canvas if TK_AVAILABLE else object


class Timeline(_Base):
    """剪映风格时间轴。"""

    MIN_ZOOM = 6.0        # 每秒最少几像素
    MAX_ZOOM = 900.0      # 每秒最多几像素

    def __init__(self, master, on_change=None, on_seek=None, **kw):
        super().__init__(master, bg=BG, highlightthickness=0, **kw)
        self.on_change = on_change or (lambda: None)
        self.on_seek = on_seek or (lambda t: None)

        self.clips = []          # [{start, duration, srcStart, srcEnd}]
        self.duration = 0.0
        self.zoom = 60.0         # 每秒像素
        self.offset = 0.0        # 视口左边对应的时间
        self.playhead = 0.0
        self.selected = None
        self.track_h = 62
        self.lane_gap = 4

        self._drag = None
        self._pan = None

        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Shift-MouseWheel>", self._shift_wheel)
        self.bind("<Control-MouseWheel>", self._ctrl_wheel)
        self.bind("<Button-2>", self._pan_start)
        self.bind("<B2-Motion>", self._pan_move)

        self._redraw_job = None

    # ------------------------------------------------------------ 数据

    def set_clips(self, clips, duration=None):
        self.clips = clips or []
        self.duration = duration if duration is not None else sum(
            c.get("duration", 0) for c in self.clips)
        if self.selected is not None and self.selected >= len(self.clips):
            self.selected = None
        self.redraw()

    def set_playhead(self, t, notify=False):
        self.playhead = max(0.0, min(t, max(0.01, self.duration)))
        if notify:
            self.on_seek(self.playhead)
        self.redraw()

    def _ensure_visible(self, t):
        w = self.winfo_width() or 900
        left = self.offset
        right = self.offset + w / self.zoom
        if t < left:
            self.offset = max(0.0, t - 0.05 * (right - left))
        elif t > right:
            self.offset = t - 0.95 * (right - left)

    # ------------------------------------------------------------ 坐标

    def t2x(self, t):
        return (t - self.offset) * self.zoom

    def x2t(self, x):
        return self.offset + x / self.zoom

    def _lane_top(self, i=0):
        return 34 + i * (self.track_h + self.lane_gap)

    def _clip_at(self, t):
        for i, c in enumerate(self.clips):
            if c["start"] - 1e-6 <= t <= c["start"] + c["duration"] + 1e-6:
                return i
        return None

    # ------------------------------------------------------------ 绘制

    def redraw(self):
        """合并重绘请求，拖动时不至于卡。"""
        if self._redraw_job:
            try:
                self.after_cancel(self._redraw_job)
            except Exception:
                pass
        self._redraw_job = self.after(16, self._draw)

    def _draw(self):
        self._redraw_job = None
        c = self
        c.delete("all")
        w = c.winfo_width() or 900
        h = c.winfo_height() or 200

        # 轨道背景
        c.create_rectangle(0, 0, w, 30, fill=RULER, outline="")
        top = self._lane_top(0)
        c.create_rectangle(0, top - 6, w, h, fill=LANE, outline="")

        self._draw_ruler(w)
        self._draw_clips(w)
        self._draw_playhead(h)

        if not self.clips:
            c.create_text(w / 2, h / 2, text="时间轴为空",
                          fill="#2f3745", font=("Segoe UI", 11))

    def _draw_ruler(self, w):
        """刻度：自动选间距，缩放时不会糊成一团。"""
        span = w / self.zoom
        target_px = 90
        raw = target_px / self.zoom
        steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800]
        step = next((s for s in steps if s >= raw), steps[-1])

        t = (int(self.offset / step)) * step
        while t < self.offset + span + step:
            x = self.t2x(t)
            if -60 < x < w + 60:
                self.create_line(x, 18, x, 30, fill=GRID_MAJOR)
                label = self._fmt(t)
                self.create_text(x + 4, 9, text=label, anchor="w",
                                 fill=MUTED, font=("Consolas", 8))
                # 次刻度
                sub = step / 5
                for k in range(1, 5):
                    sx = self.t2x(t + sub * k)
                    if -10 < sx < w + 10:
                        self.create_line(sx, 24, sx, 30, fill=GRID)
            t += step

    @staticmethod
    def _fmt(t):
        t = max(0.0, t)
        if t < 60:
            return f"{t:.1f}s" if t % 1 else f"{int(t)}s"
        m = int(t // 60)
        s = t - m * 60
        return f"{m}:{s:04.1f}"

    def _draw_clips(self, w):
        top = self._lane_top(0)
        bottom = top + self.track_h

        for i, clip in enumerate(self.clips):
            x0 = self.t2x(clip["start"])
            x1 = self.t2x(clip["start"] + clip["duration"])
            if x1 < -20 or x0 > w + 20:
                continue
            x1 = max(x1, x0 + 2)
            sel = self.selected == i
            fill = CLIP_SEL if sel else CLIP

            self.create_rectangle(x0, top, x1, bottom, fill=fill,
                                  outline=CLIP_EDGE if sel else "#0b0d12",
                                  width=2 if sel else 1)

            # 顶部高光
            self.create_line(x0 + 1, top + 1, x1 - 1, top + 1,
                             fill="#6ba8f0" if sel else "#33547a")

            width_px = x1 - x0
            if width_px > 30:
                self.create_text(x0 + 6, top + 8, anchor="nw",
                                 text=str(i + 1), fill="#9fc3e8",
                                 font=("Segoe UI", 7, "bold"))
            if width_px > 52:
                self.create_text(x0 + 6, top + 22, anchor="nw",
                                 text=f"{clip['duration']:.1f}s",
                                 fill="#e6f0fc",
                                 font=("Consolas", 8, "bold"))
            if width_px > 88:
                self.create_text(x0 + 6, top + 38, anchor="nw",
                                 text=self._fmt(clip.get("srcStart", 0)),
                                 fill="#7d9bc0", font=("Consolas", 7))

            # 拖动把手
            if width_px > 18:
                for hx in (x0 + 3, x1 - 3):
                    self.create_line(hx, top + self.track_h * 0.3,
                                     hx, bottom - self.track_h * 0.3,
                                     fill=HANDLE if not sel else "#d8ecff", width=2)

    def _draw_playhead(self, h):
        x = self.t2x(self.playhead)
        if -10 < x < (self.winfo_width() or 900) + 10:
            self.create_line(x, 22, x, h, fill=WARM, width=2)
            self.create_polygon(x - 6, 22, x + 6, 22, x, 32,
                                fill=WARM, outline="")

    # ------------------------------------------------------------ 交互

    def _wheel(self, e):
        """滚轮缩放，以鼠标所在时间为锚点。"""
        anchor_t = self.x2t(e.x)
        factor = 1.18 if e.delta > 0 else 1 / 1.18
        new_zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self.zoom * factor))
        if abs(new_zoom - self.zoom) < 1e-6:
            return
        self.zoom = new_zoom
        self.offset = max(0.0, anchor_t - e.x / self.zoom)
        self.redraw()

    def _shift_wheel(self, e):
        step = (self.winfo_width() or 900) * 0.15 / self.zoom
        self.offset = max(0.0, self.offset - step * (1 if e.delta > 0 else -1))
        self.redraw()

    def _ctrl_wheel(self, e):
        self.track_h = max(34, min(160,
                                   self.track_h + (8 if e.delta > 0 else -8)))
        self.redraw()

    def _pan_start(self, e):
        self._pan = (e.x, self.offset)

    def _pan_move(self, e):
        if not self._pan:
            return
        dx = e.x - self._pan[0]
        self.offset = max(0.0, self._pan[1] - dx / self.zoom)
        self.redraw()

    def _press(self, e):
        if e.y < 30:
            # 点刻度区：跳播放头
            self.set_playhead(self.x2t(e.x), notify=True)
            self._drag = ("playhead", None)
            return

        top = self._lane_top(0)
        if e.y < top - 6:
            self.set_playhead(self.x2t(e.x), notify=True)
            self._drag = ("playhead", None)
            return

        t = self.x2t(e.x)
        idx = self._clip_at(t)
        if idx is None:
            self.selected = None
            self.set_playhead(t, notify=True)
            self.redraw()
            return

        clip = self.clips[idx]
        edge = 7 / self.zoom
        if abs(t - clip["start"]) <= edge:
            self._drag = ("left", idx)
        elif abs(t - (clip["start"] + clip["duration"])) <= edge:
            self._drag = ("right", idx)
        else:
            self._drag = ("move", idx, e.x)
        self.selected = idx
        self.redraw()

    def _motion(self, e):
        if not self._drag:
            return
        kind = self._drag[0]

        if kind == "playhead":
            self.set_playhead(self.x2t(e.x), notify=True)
            return

        idx = self._drag[1]
        if idx >= len(self.clips):
            return
        clip = self.clips[idx]
        t = self.x2t(e.x)
        MIN = 0.2

        if kind == "left":
            end = clip["start"] + clip["duration"]
            new_start = min(max(0.0, t), end - MIN)
            delta = new_start - clip["start"]
            if clip.get("srcStart", 0) + delta < 0:
                delta = -clip.get("srcStart", 0)
                new_start = clip["start"] + delta
            if end - new_start < MIN:
                return
            clip["start"] = round(new_start, 2)
            clip["duration"] = round(end - new_start, 2)
            clip["srcStart"] = round(clip.get("srcStart", 0) + delta, 2)
            self._reflow()
        elif kind == "right":
            new_end = max(clip["start"] + MIN, t)
            clip["duration"] = round(new_end - clip["start"], 2)
            clip["srcEnd"] = round(clip.get("srcStart", 0) + clip["duration"], 2)
            self._reflow()
        else:
            start_x = self._drag[2]
            px_moved = e.x - start_x
            if abs(px_moved) > 26:
                target = idx + (1 if px_moved > 0 else -1)
                if 0 <= target < len(self.clips):
                    self.clips.insert(target, self.clips.pop(idx))
                    self._drag[1] = target
                    self.selected = target
                    self._drag[2] = e.x
                    self._reflow()
        self.redraw()

    def _release(self, e):
        if self._drag:
            self.on_change()
        self._drag = None
        self._pan = None

    def _reflow(self):
        cursor = 0.0
        for c in self.clips:
            c["start"] = round(cursor, 2)
            cursor += c["duration"]
        self.duration = round(cursor, 2)

    # ------------------------------------------------------------ 操作

    def split_at_playhead(self):
        t = self.playhead
        idx = self._clip_at(t)
        if idx is None:
            return False
        clip = self.clips[idx]
        local = t - clip["start"]
        if local < 0.2 or clip["duration"] - local < 0.2:
            return False
        src0 = clip.get("srcStart", 0)
        left = dict(clip)
        left["duration"] = round(local, 2)
        left["srcStart"] = round(src0, 2)
        left["srcEnd"] = round(src0 + local, 2)
        right = dict(clip)
        right["srcStart"] = round(src0 + local, 2)
        right["duration"] = round(clip["duration"] - local, 2)
        right["srcEnd"] = round(src0 + clip["duration"], 2)
        self.clips[idx:idx + 1] = [left, right]
        self.selected = idx + 1
        self._reflow()
        self.redraw()
        self.on_change()
        return True

    def delete_selected(self):
        if self.selected is None or self.selected >= len(self.clips):
            return False
        del self.clips[self.selected]
        if not self.clips:
            self.selected = None
        else:
            self.selected = min(self.selected, len(self.clips) - 1)
        self._reflow()
        self.redraw()
        self.on_change()
        return True

    def zoom_to_fit(self):
        w = self.winfo_width() or 900
        if self.duration <= 0:
            return
        self.zoom = max(self.MIN_ZOOM,
                        min(self.MAX_ZOOM, (w - 40) / self.duration))
        self.offset = 0.0
        self.redraw()

    def zoom_in(self):
        self.zoom = min(self.MAX_ZOOM, self.zoom * 1.4)
        self.redraw()

    def zoom_out(self):
        self.zoom = max(self.MIN_ZOOM, self.zoom / 1.4)
        self.redraw()
