# -*- coding: utf-8 -*-
"""OpenTimelineIO (.otio) 导出。

OTIO 是剪辑软件之间的通用时间线交换格式，达芬奇可以直接导入；
Premiere 通过 OTIO 插件 / 中间工具也能读。这里写标准 JSON，
轨道、空隙、素材区间、变速、字幕文本都带上。
"""

from __future__ import annotations

import json
from pathlib import Path

from core.doc import clip_duration


def _rt(sec, fps):
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": float(fps),
            "value": round(float(sec or 0) * float(fps), 3)}


def _range(start, dur, fps):
    return {"OTIO_SCHEMA": "TimeRange.1",
            "start_time": _rt(start, fps), "duration": _rt(dur, fps)}


def _uri(path):
    try:
        return Path(path).resolve().as_uri()
    except Exception:
        return "file:///" + str(path).replace("\\", "/")


def _gap(dur, fps, name=""):
    return {"OTIO_SCHEMA": "Gap.1", "name": name, "metadata": {},
            "source_range": _range(0, dur, fps)}


def _clip(doc, c, fps):
    aid = c.get("assetId") or ""
    a = doc.assets.get(aid) or {}
    src_in = float(c.get("srcStart") or 0)
    src_dur = max(0.0, float(c.get("srcEnd") or 0) - src_in)
    speed = max(0.05, float(c.get("speed") or 1.0))
    meta = {"refcut": {
        "track": c.get("track", ""),
        "start": float(c.get("start") or 0),
        "srcStart": src_in,
        "srcEnd": float(c.get("srcEnd") or 0),
        "speed": speed,
        "transitionIn": c.get("transitionIn") or "cut",
        "filter": c.get("filter") or "none",
        "effect": c.get("effect") or "none",
    }}
    if c.get("text"):
        return {
            "OTIO_SCHEMA": "Clip.1",
            "name": str(c.get("text") or "")[:40],
            "metadata": {**meta, "refcut": {**meta["refcut"],
                                            "text": c.get("text"),
                                            "style": c.get("style") or ""}},
            "source_range": _range(0, clip_duration(c), fps),
            "media_reference": {"OTIO_SCHEMA": "MissingReference.1",
                                "name": "subtitle", "metadata": {},
                                "available_range": None},
            "effects": [],
        }
    ref = {
        "OTIO_SCHEMA": "ExternalReference.1",
        "name": a.get("name") or Path(str(a.get("path") or "")).name,
        "metadata": {},
        "target_url": _uri(a.get("path") or ""),
        "available_range": _range(0, float(a.get("duration") or src_dur or clip_duration(c)), fps),
    }
    effects = []
    if abs(speed - 1.0) > 0.001:
        effects.append({"OTIO_SCHEMA": "LinearTimeWarp.1",
                        "name": f"速度 {speed:g}x",
                        "metadata": {}, "effect_name": "LinearTimeWarp",
                        "time_scalar": speed})
    return {
        "OTIO_SCHEMA": "Clip.1",
        "name": a.get("name") or "",
        "metadata": meta,
        "source_range": _range(src_in, src_dur, fps),
        "media_reference": ref,
        "effects": effects,
    }


def build(doc, name=None):
    fps = float(doc.fps or 30)
    children = []
    order = {"video": 0, "text": 1, "audio": 2}
    tracks = [t for t in doc.tracks if doc.clips_on(t["id"])]
    tracks.sort(key=lambda t: order.get(t.get("kind"), 9))

    for t in tracks:
        kind = t.get("kind") or "video"
        items = []
        cursor = 0.0
        for c in doc.clips_on(t["id"]):
            start = float(c.get("start") or 0)
            if start > cursor + 1e-6:
                items.append(_gap(start - cursor, fps))
            items.append(_clip(doc, c, fps))
            cursor = start + clip_duration(c)
        children.append({
            "OTIO_SCHEMA": "Track.1",
            "name": t.get("name") or t.get("id") or "",
            "kind": "Audio" if kind == "audio" else "Video",
            "metadata": {"refcut": {"id": t.get("id"), "kind": kind}},
            "source_range": None,
            "children": items,
            "effects": [],
            "markers": [],
        })

    timeline = {
        "OTIO_SCHEMA": "Timeline.1",
        "name": name or doc.name or "RefCut 工程",
        "metadata": {"refcut": {"version": 1,
                                "width": doc.width, "height": doc.height,
                                "fps": fps, "duration": doc.duration()}},
        "global_start_time": _rt(0, fps),
        "tracks": {
            "OTIO_SCHEMA": "Stack.1",
            "name": "tracks",
            "metadata": {},
            "children": children,
            "effects": [],
            "markers": [],
        },
    }
    return timeline, {"tracks": len(children), "clips": len(doc.clips),
                      "duration": doc.duration()}


def export(doc, out_path, name=None):
    data, info = build(doc, name)
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "path": str(p), "format": "otio", **info}
