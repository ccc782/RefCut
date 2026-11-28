#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent 面板（ChatCut 那种）
==========================

右边这一栏就是和 Agent 对话的地方。

三种接法，从省事到省钱：

1. **本地 CLI**（推荐）—— 你电脑上装了 Codex 或 Claude Code，
   并且已经登录过订阅。软件直接调用它，**用的是你的订阅额度**，
   不另外买 API key。
2. **云端免费** —— 比如某些免费额度的模型，走 HTTP。
3. **本地模型** —— 装在你自己电脑上的小模型，免费、不联网。

面板只负责：显示消息、发消息、把 Agent 的回复变成时间线操作。
真正"怎么剪"是 Agent 想的，软件只执行它写出来的单子。
"""

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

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
BUBBLE_USER = "#1e3a5f"
BUBBLE_AI = "#191d26"


# ---------------------------------------------------------------- 后端

# 调用逻辑在 cli_agent 里（不依赖 tkinter），这里只做界面
from cli_agent import find_cli, run_cli, probe_cli  # noqa: E402,F401


# ---------------------------------------------------------------- 面板

# 没有 tkinter 时给个空基类，让模块能 import（只是不能用）
_Base = tk.Frame if TK_AVAILABLE else object


class AgentPanel(_Base):
    """右边的对话栏。"""

    def __init__(self, master, app, **kw):
        super().__init__(master, bg=PANEL, **kw)
        self.app = app
        self.q = queue.Queue()
        self.clis = find_cli()
        self.backend = tk.StringVar(value=next(iter(self.clis), "none"))
        self.busy = False
        self.history = []

        self._build()
        self.after(80, self._poll)
        self._greet()

    # ------------------------------------------------------------ 布局

    def _build(self):
        head = tk.Frame(self, bg=PANEL)
        head.pack(fill="x", padx=14, pady=(12, 0))

        tk.Label(head, text="AI 剪辑师", bg=PANEL, fg=TEXT,
                 font=("Segoe UI", 11, "bold")).pack(side="left")

        self.lbl_state = tk.Label(head, text="", bg=PANEL, fg=MUTED,
                                  font=("Segoe UI", 8))
        self.lbl_state.pack(side="right")

        pick = tk.Frame(self, bg=PANEL)
        pick.pack(fill="x", padx=14, pady=(8, 0))

        options = list(self.clis.keys()) or ["未检测到 Agent"]
        self.combo = ttk.Combobox(pick, values=options, state="readonly",
                                  font=("Segoe UI", 9), width=18)
        self.combo.pack(side="left")
        if options:
            self.combo.set(options[0])

        tk.Label(pick, text="用你的订阅额度", bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side="left", padx=(8, 0))

        tk.Frame(self, bg=LINE, height=1).pack(fill="x", padx=14, pady=(10, 0))

        # 对话区
        wrap = tk.Frame(self, bg=PANEL)
        wrap.pack(fill="both", expand=True, padx=14, pady=(10, 0))

        self.chat = tk.Text(wrap, bg=PANEL, fg=TEXT, bd=0, highlightthickness=0,
                            wrap="word", font=("Segoe UI", 9),
                            padx=0, pady=0, spacing1=2, spacing3=8,
                            state="disabled", cursor="arrow")
        self.chat.pack(side="left", fill="both", expand=True)

        sb = tk.Scrollbar(wrap, command=self.chat.yview, width=9, bd=0,
                          bg=PANEL, troughcolor=PANEL, highlightthickness=0)
        sb.pack(side="right", fill="y")
        self.chat.configure(yscrollcommand=sb.set)

        self.chat.tag_configure("who_ai", foreground=ACCENT,
                                font=("Segoe UI", 8, "bold"), spacing1=10)
        self.chat.tag_configure("who_me", foreground=GREEN,
                                font=("Segoe UI", 8, "bold"), spacing1=10)
        self.chat.tag_configure("body", foreground="#d6dce8",
                                font=("Segoe UI", 9), lmargin1=0, lmargin2=0)
        self.chat.tag_configure("dim", foreground=MUTED,
                                font=("Segoe UI", 8))
        self.chat.tag_configure("err", foreground=RED, font=("Segoe UI", 8))

        # 输入区
        box = tk.Frame(self, bg=PANEL2, highlightbackground=LINE,
                       highlightthickness=1)
        box.pack(fill="x", padx=14, pady=(10, 12))

        self.entry = tk.Text(box, bg=PANEL2, fg=TEXT, bd=0, highlightthickness=0,
                             font=("Segoe UI", 9), height=3, wrap="word",
                             padx=10, pady=8, insertbackground=TEXT)
        self.entry.pack(fill="x")
        self.entry.bind("<Return>", self._on_return)
        self.entry.bind("<Shift-Return>", lambda e: None)

        foot = tk.Frame(box, bg=PANEL2)
        foot.pack(fill="x", padx=8, pady=(0, 7))

        tk.Label(foot, text="Enter 发送 · Shift+Enter 换行", bg=PANEL2,
                 fg=MUTED, font=("Segoe UI", 7)).pack(side="left")

        self.btn = tk.Button(foot, text="发送", command=self.send,
                             bg=ACCENT, fg="#ffffff", bd=0, relief="flat",
                             font=("Segoe UI", 9, "bold"), padx=16, pady=4,
                             activebackground="#2563eb", activeforeground="#fff",
                             cursor="hand2")
        self.btn.pack(side="right")

    # ------------------------------------------------------------ 消息

    def _append(self, who, text, tag="body"):
        self.chat.configure(state="normal")
        if who:
            label = "你" if who == "me" else "AI"
            t = "who_me" if who == "me" else "who_ai"
            self.chat.insert("end", f"{label}\n", t)
        self.chat.insert("end", text.strip() + "\n", tag)
        self.chat.see("end")
        self.chat.configure(state="disabled")

    def _greet(self):
        if self.clis:
            names = "、".join(self.clis.keys())
            self._append("ai",
                         f"检测到本机有 {names}。\n"
                         "我用它来想，用的是你已有的订阅额度，不额外花钱。\n\n"
                         "你可以直接说：\n"
                         "  · 把精彩的部分挑出来放前面\n"
                         "  · 删掉中间拖沓的十秒\n"
                         "  · 这段再紧凑一点")
            self.lbl_state.configure(text="已就绪", fg=GREEN)
        else:
            self._append("ai",
                         "没检测到本机的 Codex 或 Claude Code。\n\n"
                         "装一个就能用你自己的订阅额度：\n"
                         "  Codex:        npm i -g @openai/codex\n"
                         "  Claude Code:  npm i -g @anthropic-ai/claude-code\n\n"
                         "装完重启这个软件。")
            self.lbl_state.configure(text="未连接", fg=WARN)

    def _on_return(self, e):
        if e.state & 0x1:      # Shift 按下
            return None
        self.send()
        return "break"

    def send(self):
        if self.busy:
            return
        text = self.entry.get("1.0", "end").strip()
        if not text:
            return
        self.entry.delete("1.0", "end")
        self._append("me", text)

        cli_name = self.combo.get()
        cli_path = self.clis.get(cli_name)
        if not cli_path:
            self._append("ai", "没有可用的 Agent。先装 Codex 或 Claude Code。", "err")
            return

        self.busy = True
        self.btn.configure(state="disabled", text="思考中")
        self.lbl_state.configure(text="思考中……", fg=WARN)

        threading.Thread(target=self._ask, args=(cli_path, text), daemon=True).start()

    def _ask(self, cli_path, text):
        """把问题和当前时间线状态一起交给 Agent。"""
        ctx = self._context()
        tools_help = self._tools_help()
        prompt = (
            "你是这个视频剪辑软件里的剪辑师。用户会用大白话提要求，"
            "你要给出具体的剪辑决定。\n\n"
            f"{ctx}\n"
            f"{tools_help}\n\n"
            f"用户说：{text}\n\n"
            "请用中文回答，直接说你要怎么改。能动手就直接动手——"
            "写 TOOL 行调用工具，别只是描述。改完调 preview_timeline 检查。"
        )
        ok, out = run_cli(cli_path, prompt, cwd=Path(__file__).resolve().parent)
        self.q.put(("reply", ok, out))

    def _tools_help(self):
        """把可用的剪辑工具写成一段说明，给 Agent 看。"""
        try:
            import agenttools
            lines = ["", "## 你能调用的剪辑工具", ""]
            for t in agenttools.describe():
                lines.append(f"- `{t['name']}` — {t['description']}")
            lines.append("")
            lines.append("用法：在回复里写一行 `TOOL: 工具名 {JSON参数}`，")
            lines.append("软件会执行并把结果贴回来。改完记得调 `preview_timeline` 自己看。")
            return "\n".join(lines)
        except Exception:
            return ""

    def _run_tools_in_reply(self, text):
        """从 Agent 的回复里抽出 TOOL 调用，执行，返回 (纯文字, 执行结果)。"""
        import re, json
        import agenttools
        from pathlib import Path

        results = []
        clean = text

        for m in re.finditer(r"^\s*TOOL:\s*(\w+)\s*(\{.*?\})\s*$", text,
                             re.M | re.S):
            name, raw = m.group(1), m.group(2)
            try:
                args = json.loads(raw)
            except Exception:
                results.append({"tool": name, "ok": False, "error": "参数不是合法 JSON"})
                clean = clean.replace(m.group(0), f"[{name}：参数错误]")
                continue

            ctx = agenttools.make_context(
                timeline=self.app.timeline,
                source=getattr(self.app, "src_path", None),
                transcript=getattr(self.app, "transcript", None),
                ref_path=getattr(self.app, "ref_path", None),
                preview_dir=Path(self.app.tmpdir) / "preview",
            )
            r = agenttools.call(name, args, ctx)
            results.append({"tool": name, **r})
            summary = r.get("text") or r.get("error") or "完成"
            clean = clean.replace(m.group(0), f"[{name}：{summary}]")

        if results and self.app.timeline:
            self.app.root.after(0, self.app.draw_timeline)

        return clean, results

    def _context(self):
        tl = self.app.timeline
        if not tl or not tl.get("clips"):
            return "现在时间线是空的。"
        lines = [f"当前时间线：{len(tl['clips'])} 段，共 {tl['duration']:.1f} 秒。",
                 "每一段："]
        for i, c in enumerate(tl["clips"][:60]):
            lines.append(f"  {i+1}. {c['start']:.1f}s 起，长 {c['duration']:.1f}s，"
                         f"取自原片 {c.get('srcStart',0):.1f}s")
        if len(tl["clips"]) > 60:
            lines.append(f"  ……还有 {len(tl['clips'])-60} 段")
        return "\n".join(lines)

    def _poll(self):
        try:
            while True:
                kind, ok, payload = self.q.get_nowait()
                if kind == "reply":
                    self.busy = False
                    self.btn.configure(state="normal", text="发送")
                    if ok:
                        clean, results = self._run_tools_in_reply(payload or "")
                        self._append("ai", clean or "（没有输出）")
                        if results:
                            done = [r for r in results if r.get("ok")]
                            fail = [r for r in results if not r.get("ok")]
                            msg = f"执行了 {len(done)} 个工具"
                            if fail:
                                msg += f"，{len(fail)} 个失败"
                            self._append("ai", msg, "dim")
                        self.lbl_state.configure(text="已就绪", fg=GREEN)
                        self.history.append({"role": "ai", "text": clean})
                    else:
                        self._append("ai", f"出错了：{payload}", "err")
                        self.lbl_state.configure(text="出错", fg=RED)
        except queue.Empty:
            pass
        self.after(80, self._poll)
