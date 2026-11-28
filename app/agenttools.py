#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
内置 Agent 工具兼容层
=====================

工具定义已经统一到 app/toolcatalog.py。这里不再维护第二份清单，只保留
原有对外函数名，避免 core/agent.py、agentpanel.py 和旧插件崩掉：

    describe()                 → catalog_describe()
    call(name, args, ctx)      → call_tool(name, doc, args)
    make_context(...)          → 旧的 ctx 构造

ctx 里如果给的是旧的 timeline 字典，会临时转成 Doc 执行，再把结果写回
同一个字典，界面仍然能立刻看到改动。
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.doc import Doc, clip_duration, DEFAULT_TRACKS  # noqa: E402
import toolcatalog  # noqa: E402


# 兼容旧代码里 `agenttools.TOOLS["edit_item"]` 这种读法
TOOLS = {t["name"]: t for t in toolcatalog.catalog_describe()}


def describe():
    """给 Agent 看的工具清单（唯一来源：toolcatalog）。"""
    return toolcatalog.catalog_describe()


def call(name, args, ctx):
    """调一个工具。ctx 里放 doc，或旧的 timeline / source / transcript。"""
    ctx = ctx or {}
    legacy = None
    doc = ctx.get("doc")
    if isinstance(doc, dict):
        doc = Doc(doc)
    if not isinstance(doc, Doc):
        legacy = ctx.get("timeline")
        if not isinstance(legacy, dict):
            legacy = {}
        doc = _doc_from_legacy(legacy, ctx.get("source"),
                               ctx.get("transcript"))

    result = toolcatalog.call_tool(name, doc, args or {}, ctx)
    if legacy is not None:
        _write_back(legacy, doc)
    return result


def make_context(timeline=None, source=None, transcript=None,
                 ref_path=None, preview_dir=None):
    return {
        "timeline": timeline,
        "source": source,
        "transcript": transcript,
        "ref_path": ref_path,
        "preview_dir": preview_dir,
    }


# ---------------------------------------------------------------- 旧时间线 ↔ Doc

def _doc_from_legacy(tl, source=None, transcript=None):
    """把老的单轨 timeline 字典转成 Doc，不落盘。"""
    tl = tl or {}
    src = str(source or tl.get("source") or "")
    clips = tl.get("clips") or []

    assets = {}
    if src or transcript:
        assets["a1"] = {
            "id": "a1",
            "path": src,
            "name": Path(src).name if src else "素材",
            "duration": tl.get("duration"),
            "width": tl.get("width"),
            "height": tl.get("height"),
            "fps": tl.get("fps"),
            "hasAudio": tl.get("hasAudio", True),
        }
        if transcript:
            assets["a1"]["transcript"] = copy.deepcopy(transcript)

    tracks = [dict(t) for t in DEFAULT_TRACKS]
    seen = {t["id"] for t in tracks}
    for c in clips:
        tid = c.get("track") or "V1"
        if tid in seen:
            continue
        kind = "text" if c.get("text") else ("audio" if tid.startswith("A") else "video")
        tracks.append({"id": tid, "kind": kind, "name": tid})
        seen.add(tid)

    out_clips = []
    for i, c in enumerate(clips, 1):
        src_start = float(c.get("srcStart", c.get("in", 0.0)) or 0)
        src_end = c.get("srcEnd", c.get("out"))
        if src_end is None:
            src_end = src_start + float(c.get("duration") or 1.0)
        out_clips.append({
            "id": c.get("id") or f"c{i}",
            "track": c.get("track") or "V1",
            "assetId": c.get("assetId") or ("a1" if assets else ""),
            "start": float(c.get("start") or 0),
            "srcStart": src_start,
            "srcEnd": float(src_end),
            "speed": float(c.get("speed") or 1),
            "volume": float(c.get("volume") or 1),
            "text": c.get("text") or "",
            "style": c.get("style") or "",
            "reason": c.get("reason") or "",
            "transitionIn": c.get("transitionIn") or "cut",
        })

    data = {
        "version": 2,
        "name": tl.get("name") or "未命名项目",
        "fps": tl.get("fps") or 30,
        "width": tl.get("width") or 1920,
        "height": tl.get("height") or 1080,
        "assets": assets,
        "tracks": tracks,
        "clips": out_clips,
        "markers": copy.deepcopy(tl.get("markers") or []),
    }
    return Doc(data)


def _write_back(tl, doc):
    """把 Doc 的结果写回老 timeline 字典（原地改，界面还拿着同一个引用）。"""
    clips = []
    for c in sorted(doc.clips, key=lambda x: (x["track"], x["start"])):
        clips.append({
            "start": c["start"],
            "srcStart": c["srcStart"],
            "srcEnd": c["srcEnd"],
            "duration": clip_duration(c),
            "speed": c.get("speed", 1),
            "score": 0,
            "reason": c.get("reason", ""),
            "transitionIn": c.get("transitionIn", "cut"),
            "track": c["track"],
            "text": c.get("text", ""),
        })
    tl["clips"] = clips
    tl["duration"] = doc.duration()
    tl["fps"] = doc.fps
    tl["width"] = doc.width
    tl["height"] = doc.height


__all__ = ["TOOLS", "describe", "call", "make_context"]
