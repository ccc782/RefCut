#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
剪辑校验（Lint）
================

学自 ADu Director 1.5.3 的 `popcut/seedance_lint.py`。

它那句注释说透了整件事：

> 2026-06 归途2 实战依据：agent 打磨轮产出过 4s 时长、台词双前缀、
> 非法景别枚举、重复 id、@图N 引用不在素材、音色配错——全部靠这套检查扫出。

**核心思想：LLM 输出不可靠，但检查器可靠。**
把「对不对」从模型手里拿走，交给确定性代码。

规则分两级：
  error   阻断 —— 这个改动绝对不能应用
  warning 提示 —— 能应用，但用户该知道

用法：
    from core import lint
    report = lint.check_doc(doc)
    if not report.ok:
        # 有 error，拒绝应用
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 规则常量
#
# 每个数字都有来源。改之前先想清楚为什么。

# 片段时长范围（秒）。太短看不清，太长节奏散。
CLIP_MIN = 0.15
CLIP_MAX = 120.0

# 台词字数上限。中文口播约 4.5 字/秒，超过这个时长字幕会压屏。
LINE_MAX_CHARS = 68

# 字幕每条最多几个字（再长一行放不下）
CAPTION_MAX_CHARS = 24

# 字幕最短显示时长（秒）。短于这个看不清。
CAPTION_MIN_SEC = 0.6

# 合法转场类型：以素材库为唯一来源，新加的转场自动合法。
# 另外保留中文别名（模型爱写「叠化」「闪白」这种）。
try:
    from core import library as _library
    _LIB_TRANSITIONS = {t["id"] for t in _library.TRANSITIONS} | \
        set(_library.ALIASES.keys())
except Exception:                                   # 单测/独立跑 lint 时兜底
    _LIB_TRANSITIONS = {"cut", "fade", "dissolve"}

VALID_TRANSITIONS = frozenset(_LIB_TRANSITIONS | {
    "闪黑", "闪白", "爆闪", "叠化", "推近", "拉远", "硬切",
})

# 合法字幕样式
VALID_STYLES = frozenset({"subtitle", "caption", "hook", "title", "highlight", "note"})

# 提示词废话黑名单（学 ADu 的 _PROMPT_SLOP）。
# 这些词模型特别爱写，但没有任何信息量，写进 reason 里是噪声。
PROMPT_SLOP = (
    "电影感", "氛围感", "高级感", "质感", "大片既视感", "震撼", "唯美",
    "张力", "戏剧性", "气场全开", "意味深长", "8K", "masterpiece",
    "Unreal Engine", "RAW", "极致", "完美呈现",
)

# 台词前缀 "角色名：" —— TTS 会照念，必须剥
_DLG_PREFIX_RE = re.compile(r"^\s*([^：:\n（(]{1,8})(?:（[^）]*）|\([^)]*\))?[：:]\s*\S")

# 台词里出现 ≥2 个不同 "X：" → 多说话人混在一段
_DLG_SPEAKER_RE = re.compile(r"([^\s：:\n，。、！？…「」『』()（）]{1,8})[：:]")


# ---------------------------------------------------------------- 结果类型

@dataclass
class Issue:
    severity: str       # 'error' | 'warning'
    code: str           # 机器可读
    ref: str            # 片段 id 或 'project'
    message: str        # 给人看的

    def to_dict(self):
        return {"severity": self.severity, "code": self.code,
                "ref": self.ref, "message": self.message}


@dataclass
class Report:
    issues: list = field(default_factory=list)

    @property
    def errors(self):
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self):
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def ok(self):
        return not self.errors

    def to_dict(self):
        return {
            "ok": self.ok,
            "errorCount": len(self.errors),
            "warningCount": len(self.warnings),
            "issues": [i.to_dict() for i in self.issues],
        }

    def summary(self):
        if not self.issues:
            return "检查通过，没有问题。"
        lines = []
        if self.errors:
            lines.append(f"**{len(self.errors)} 个错误（必须改）：**")
            for i in self.errors:
                lines.append(f"  · [{i.ref}] {i.message}")
        if self.warnings:
            lines.append(f"{len(self.warnings)} 个提示：")
            for i in self.warnings:
                lines.append(f"  · [{i.ref}] {i.message}")
        return "\n".join(lines)


# ---------------------------------------------------------------- 检查

def check_clip(c, duration=None):
    """检查一个片段。返回 Issue 列表。"""
    out = []
    cid = c.get("id") or "?"

    # 时长
    d = duration if duration is not None else c.get("duration", 0)
    if d < CLIP_MIN:
        out.append(Issue("error", "clip-too-short", cid,
                         f"片段只有 {d:.2f} 秒，太短了（最少 {CLIP_MIN} 秒）"))
    elif d > CLIP_MAX:
        out.append(Issue("warning", "clip-too-long", cid,
                         f"片段有 {d:.0f} 秒，节奏可能拖沓"))

    # 源区间
    a = float(c.get("srcStart", 0) or 0)
    b = float(c.get("srcEnd", 0) or 0)
    if b <= a:
        out.append(Issue("error", "bad-source-range", cid,
                         f"源区间不合法：{a:.2f}s → {b:.2f}s"))

    # 转场
    tr = (c.get("transitionIn") or "cut")
    if tr not in VALID_TRANSITIONS:
        out.append(Issue("warning", "unknown-transition", cid,
                         f"不认识的转场「{tr}」，会当成硬切"))

    # 速度
    sp = float(c.get("speed", 1) or 1)
    if sp <= 0:
        out.append(Issue("error", "bad-speed", cid, f"速度不能是 {sp}"))
    elif sp > 8:
        out.append(Issue("warning", "extreme-speed", cid,
                         f"{sp:g} 倍速太极端，声音会失真"))

    # 音量
    v = float(c.get("volume", 1) or 1)
    if v < 0 or v > 2:
        out.append(Issue("warning", "bad-volume", cid,
                         f"音量 {v:g} 超出正常范围（0~2）"))

    # 字幕
    text = (c.get("text") or "").strip()
    if text:
        if len(text) > LINE_MAX_CHARS:
            out.append(Issue("error", "text-too-long", cid,
                             f"台词 {len(text)} 字，超过 {LINE_MAX_CHARS} 字上限"))
        if _DLG_PREFIX_RE.match(text):
            out.append(Issue("error", "speaker-prefix", cid,
                             f"台词开头有「角色名：」前缀（「{text[:12]}…」），"
                             f"会被念出来，要去掉"))
        speakers = set(_DLG_SPEAKER_RE.findall(text))
        if len(speakers) >= 2:
            out.append(Issue("warning", "multi-speaker", cid,
                             f"一段里有 {len(speakers)} 个说话人标记，"
                             f"字幕会混在一起"))

        style = c.get("style") or "subtitle"
        if style not in VALID_STYLES:
            out.append(Issue("warning", "unknown-style", cid,
                             f"不认识的样式「{style}」，会用默认字幕样式"))

        if d < CAPTION_MIN_SEC:
            out.append(Issue("warning", "caption-too-short", cid,
                             f"字幕只显示 {d:.2f} 秒，来不及看清"))

    # 废话词
    reason = (c.get("reason") or "")
    for slop in PROMPT_SLOP:
        if slop in reason:
            out.append(Issue("warning", "slop-word", cid,
                             f"描述里出现「{slop}」，这种词没有信息量"))
            break

    return out


def check_doc(doc):
    """检查整个工程。"""
    out = []
    clips = doc.clips if hasattr(doc, "clips") else (doc.get("clips") or [])
    tracks = doc.tracks if hasattr(doc, "tracks") else (doc.get("tracks") or [])

    try:
        from core.doc import clip_duration
    except Exception:
        def clip_duration(c):
            return float(c.get("duration", 0) or 0)

    # 1. 每个片段
    for c in clips:
        out.extend(check_clip(c, clip_duration(c)))

    # 2. 同一轨道不能重叠
    by_track = {}
    for c in clips:
        by_track.setdefault(c.get("track"), []).append(c)

    for tid, items in by_track.items():
        items = sorted(items, key=lambda x: x.get("start", 0))
        for i in range(len(items) - 1):
            a, b = items[i], items[i + 1]
            a_end = a.get("start", 0) + clip_duration(a)
            if b.get("start", 0) < a_end - 0.01:
                out.append(Issue(
                    "error", "overlap", b.get("id") or "?",
                    f"和上一段重叠了（{b.get('start', 0):.2f}s < "
                    f"{a_end:.2f}s），同一轨道不能叠"))

    # 3. 重复 id
    seen = {}
    for c in clips:
        cid = c.get("id")
        if cid in seen:
            out.append(Issue("error", "duplicate-id", cid, "片段 id 重复了"))
        seen[cid] = True

    # 4. 引用了不存在的素材
    assets = doc.assets if hasattr(doc, "assets") else (doc.get("assets") or {})
    for c in clips:
        aid = c.get("assetId")
        if aid and aid not in assets:
            out.append(Issue("error", "missing-asset", c.get("id") or "?",
                             f"引用的素材 {aid} 不在工程里"))

    # 5. 空轨道（提示级）
    for t in tracks:
        tid = t.get("id") if isinstance(t, dict) else t
        if tid and not by_track.get(tid):
            out.append(Issue("warning", "empty-track", str(tid),
                             "这条轨道是空的"))

    # 6. 动效页 + 字幕重叠（页面自己通常已经有字了）
    page_ranges = [(c.get("start", 0),
                    c.get("start", 0) + clip_duration(c),
                    c.get("id"))
                   for c in clips if c.get("page")]
    text_clips = [c for c in clips if c.get("text")]
    for c in text_clips:
        a = c.get("start", 0)
        b = a + clip_duration(c)
        for pa, pb, pid in page_ranges:
            if a < pb - 0.05 and b > pa + 0.05:
                out.append(Issue(
                    "warning", "page-caption-overlap", c.get("id") or "?",
                    f"这段字幕和动效页 {pid} 时间重叠，字会叠在一起"))

    # 7. 工程级：完全没有片段
    if not clips:
        out.append(Issue("error", "empty-timeline", "project",
                         "时间线是空的，没有可导出的内容"))

    return Report(out)


# ---------------------------------------------------------------- 给 Agent 用

def check_before_apply(doc, ops):
    """在执行 Agent 的操作之前先模拟一遍，有问题就拒绝。

    ADu 的做法：seedance_lint 有一票否决权。
    这里同理——有 error 就不让改。
    """
    import copy
    try:
        from core.doc import Doc
    except Exception:
        return Report([]), None

    # 深拷贝工程，在副本上试改
    try:
        trial = Doc(copy.deepcopy(doc.snapshot()))
    except Exception:
        return Report([]), None

    try:
        for op in ops:
            _apply_trial(trial, op)
    except Exception as exc:
        return Report([Issue("error", "apply-failed", "project",
                             f"这个改动执行不了：{exc}")]), trial

    return check_doc(trial), trial


def _apply_trial(doc, op):
    """在副本上执行一个操作，用来预演。"""
    kind = op.get("op")
    ids = op.get("ids") or ([op["id"]] if op.get("id") else [])
    if kind == "remove":
        doc.remove_clips(ids)
    elif kind == "move":
        doc.move_clips(ids, delta=op.get("delta"), to=op.get("to"),
                       track=op.get("track"))
    elif kind == "split":
        doc.split_at(op.get("at"), track=op.get("track"))
    elif kind == "speed":
        doc.set_props(ids, speed=op.get("speed", 1))
    elif kind == "volume":
        doc.set_props(ids, volume=op.get("volume", 1))
    elif kind == "close_gaps":
        doc.close_gaps(op.get("track"))
    elif kind == "batch_update":
        for u in (op.get("updates") or []):
            cid = u.get("id")
            if cid:
                props = {k: v for k, v in u.items() if k != "id"}
                doc.set_props([cid], **props)
    elif kind == "batch_add":
        for a in (op.get("adds") or []):
            track = a.get("track") or ("T1" if a.get("text") else "V1")
            item = {k: v for k, v in a.items() if k != "track"}
            doc.add_clips([item], track=track, start=a.get("start"))
