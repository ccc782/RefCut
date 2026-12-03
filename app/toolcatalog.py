#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一工具目录（tool == command）
===============================

内置 Agent、外部 MCP、界面里的 Agent 面板都从这里取同一份工具定义。
每个工具只有一条记录：

    name        工具名
    description 给模型看的说明
    inputSchema JSON Schema
    readOnly    是否只读
    handler(doc, args) -> dict

所有读写都落到 core.doc.Doc。Doc 里还没有的能力，就在 handler 里包一层
现有实现（engine / understand / asr / tools / core.render），并在注释里写明。

这样外部 MCP 和内置 Agent 不会各维护一份参数表，也不会出现“同一件事两个
工具名、两套参数”的漂移。
"""

from __future__ import annotations

import copy
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

if __package__:
    from .core.doc import Doc, DocError, clip_duration  # noqa: E402
else:
    from core.doc import Doc, DocError, clip_duration  # noqa: E402


# ---------------------------------------------------------------- 注册表

TOOLS = {}
ALIASES = {}


def _obj(properties=None, required=None):
    schema = {"type": "object", "properties": properties or {}}
    if required:
        schema["required"] = list(required)
    return schema


def _prop(kind, desc, **extra):
    out = {"type": kind, "description": desc}
    out.update(extra)
    return out


def register(name, description, input_schema, read_only=False, aliases=(),
             required=None):
    """注册一个工具。"""
    def wrap(fn):
        schema = copy.deepcopy(input_schema or _obj())
        if required:
            schema["required"] = list(required)
        TOOLS[name] = {
            "name": name,
            "description": (description or "").strip(),
            "inputSchema": schema,
            "readOnly": bool(read_only),
            "handler": fn,
            "wants_ctx": getattr(fn, "__code__", None) is not None
                        and fn.__code__.co_argcount >= 3,
        }
        for alias in aliases:
            ALIASES[alias] = name
        return fn
    return wrap


def catalog_describe():
    """给提示词和 MCP tools/list 用的目录。"""
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "inputSchema": copy.deepcopy(t["inputSchema"]),
            "readOnly": t["readOnly"],
        }
        for t in TOOLS.values()
    ]


def resolve_name(name):
    """把旧名字解析成目录里的规范名。"""
    if not name:
        return None
    if name in TOOLS:
        return name
    return ALIASES.get(name)


def tool_names():
    """所有可接受的名字（规范名 + 旧别名）。"""
    return set(TOOLS) | set(ALIASES)


def call_tool(name, doc, args, ctx=None):
    """统一入口。未知工具返回 {ok:false, error}。"""
    resolved = resolve_name(name)
    if not resolved:
        return {"ok": False, "error": f"没有这个工具：{name}"}
    if not isinstance(doc, Doc) and not (
            hasattr(doc, "clips") and hasattr(doc, "assets")
            and hasattr(doc, "snapshot")):
        return {"ok": False, "error": "call_tool 需要一个 Doc"}
    if not isinstance(args, dict):
        args = {}
    try:
        spec = TOOLS[resolved]
        if spec.get("wants_ctx"):
            out = spec["handler"](doc, args, ctx or {})
        else:
            out = spec["handler"](doc, args)
        if not isinstance(out, dict):
            out = {"ok": True, "value": out}
        out.setdefault("ok", True)
        out.setdefault("tool", resolved)
        out.setdefault("revision", doc.revision)
        return out
    except DocError as exc:
        return {"ok": False, "error": str(exc), "tool": resolved,
                "revision": doc.revision}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "tool": resolved, "revision": doc.revision}


# ---------------------------------------------------------------- 小工具

def _mmss(t):
    m, s = divmod(max(0.0, float(t or 0)), 60)
    return f"{int(m):02d}:{s:05.2f}"


def _ordered(doc):
    return sorted(doc.clips, key=lambda c: (c.get("track", ""), c.get("start", 0)))


def _as_index(ref):
    if isinstance(ref, bool):
        return None
    if isinstance(ref, int):
        return ref
    if isinstance(ref, str) and ref.isdigit():
        return int(ref)
    return None


def _find_clip(doc, ref):
    if ref is None:
        return None
    if isinstance(ref, dict):
        ref = ref.get("id") or ref.get("itemId") or ref.get("clip")
    text = str(ref)
    c = doc.clip(text)
    if c:
        return c
    for c in doc.clips:
        if c.get("id", "").startswith(text):
            return c
    return None


def _clip_ref(doc, ref):
    """id 或 index → clip。"""
    idx = _as_index(ref)
    if idx is not None:
        ordered = _ordered(doc)
        if idx < 0 or idx >= len(ordered):
            raise DocError(f"段序号越界：{idx}（共 {len(ordered)} 段）")
        return ordered[idx]
    c = _find_clip(doc, ref)
    if not c:
        raise DocError(f"没有这个片段：{ref}")
    return c


def _transcript_asset(doc, asset_id=None):
    if asset_id:
        a = doc.asset(asset_id)
        if a and a.get("transcript"):
            return a
        return None
    for a in doc.assets.values():
        if a.get("transcript"):
            return a
    return None


def _source_path(doc, args=None):
    args = args or {}
    if args.get("source"):
        return str(args["source"])
    for a in doc.assets.values():
        if a.get("role") == "reference":
            continue
        if a.get("path"):
            return str(a["path"])
    return ""


def _asset_id_for(doc, path, extra=None):
    a = doc.asset_for(path)
    if a:
        if extra:
            a.update({k: v for k, v in extra.items() if v is not None})
        return a["id"]
    a = doc.add_asset(path, extra or {})
    return a["id"]


def _replace_track(doc, track, clips):
    old = [c["id"] for c in doc.clips_on(track)]
    if old:
        doc.remove_clips(old)
    if clips:
        doc.add_clips(clips, track=track, start=None)


# ---------------------------------------------------------------- 读工程

@register(
    "read_project",
    "看当前工程。默认 scope=overview 只给规模和轨道（长工程别一次拉全）。"
    "要看片段用 scope=timeline；只看某一段用 scope=local+from/to；"
    "没打开工程时返回明确错误。",
    _obj({
        "scope": _prop("string", "overview / timeline / assets / local / full，默认 overview",
                       enum=["overview", "timeline", "assets", "local", "full"]),
        "from": _prop("number", "scope=local 时的起始秒"),
        "to": _prop("number", "scope=local 时的结束秒"),
        "track": _prop("string", "只看这条轨道"),
        "limit": _prop("integer", "最多返回多少个片段，默认按 scope 决定"),
    }),
    read_only=True,
    aliases=("read_timeline",),
)
def _read_project(doc, args):
    ordered = _ordered(doc)
    scope = str(args.get("scope") or "overview").lower()
    if scope not in ("overview", "timeline", "assets", "local", "full"):
        scope = "overview"
    only_track = str(args.get("track") or "").strip()
    try:
        limit = int(args.get("limit") or 0)
    except Exception:
        limit = 0
    if not limit:
        limit = {"overview": 0, "timeline": 260, "assets": 0,
                 "local": 120, "full": 500}.get(scope, 80)
    t_from = args.get("from")
    t_to = args.get("to")

    def in_scope(c):
        if only_track and c.get("track") != only_track:
            return False
        if scope != "local":
            return True
        a = float(c.get("start", 0))
        b = a + clip_duration(c)
        lo = float(t_from) if t_from is not None else 0.0
        hi = float(t_to) if t_to is not None else 1e9
        return b > lo and a < hi

    clips = []
    for i, c in enumerate(ordered):
        if not in_scope(c):
            continue
        a = doc.assets.get(c.get("assetId") or "") or {}
        clips.append({
            "index": i,
            "id": c["id"],
            "track": c.get("track", ""),
            "assetId": c.get("assetId", ""),
            "assetName": a.get("name", ""),
            "start": round(c.get("start", 0), 3),
            "duration": clip_duration(c),
            "end": round(c.get("start", 0) + clip_duration(c), 3),
            "srcStart": round(c.get("srcStart", 0), 3),
            "srcEnd": round(c.get("srcEnd", 0), 3),
            "speed": c.get("speed", 1),
            "volume": c.get("volume", 1),
            "text": c.get("text", ""),
            "reason": c.get("reason", ""),
            "style": c.get("style", ""),
            "x": c.get("x", 0.5),
            "y": c.get("y", 0.5),
            "scale": c.get("scale", 1),
            "rotate": c.get("rotate", 0),
            "opacity": c.get("opacity", 1),
            "transitionIn": c.get("transitionIn", "cut"),
        })

    assets = []
    for aid, a in doc.assets.items():
        assets.append({
            "id": aid,
            "name": a.get("name", ""),
            "path": a.get("path", ""),
            "duration": a.get("duration", 0),
            "width": a.get("width", 0),
            "height": a.get("height", 0),
            "fps": a.get("fps", 0),
            "hasAudio": a.get("hasAudio"),
            "role": a.get("role", ""),
            "hasTranscript": bool(a.get("transcript")),
        })

    tracks = []
    for t in doc.tracks:
        tracks.append({
            "id": t["id"],
            "kind": t.get("kind", "video"),
            "name": t.get("name", t["id"]),
            "muted": bool(t.get("muted")),
            "hidden": bool(t.get("hidden")),
            "locked": bool(t.get("locked")),
            "volume": t.get("volume", 1),
            "clipCount": len(doc.clips_on(t["id"])),
        })

    total_clips = len(doc.clips)
    lines = [
        f"# {doc.name}",
        f"画布 {doc.width}×{doc.height} · {doc.fps:g}fps · "
        f"总长 {doc.duration():.1f} 秒 · 版本 r{doc.revision}",
        f"轨道 {len(tracks)} 条 · 片段 {total_clips} 个 · 素材 {len(assets)} 个",
        "",
    ]
    if tracks:
        lines.append("## 轨道")
        for t in tracks:
            flags = []
            if t["muted"]:
                flags.append("静音")
            if t["hidden"]:
                flags.append("隐藏")
            if t["locked"]:
                flags.append("锁定")
            lines.append(f"- {t['id']}（{t['kind']}）{t['clipCount']} 段"
                         + (" " + "/".join(flags) if flags else ""))
        lines.append("")
    if clips and scope != "assets":
        lines.append("## 片段")
        for c in clips[:limit]:
            label = f"「{c['text'][:16]}」" if c["text"] else ""
            lines.append(
                f"{c['index']}. [{c['id']}] {c['track']} {c['start']:.1f}s 起 · "
                f"长 {c['duration']:.1f}s · 原片 {c['srcStart']:.1f}s {label}")
        if len(clips) > limit:
            lines.append(f"……还有 {len(clips) - limit} 个；"
                         f"要看某一段用 scope=local + from/to，或 find_clips。")
    elif scope == "overview" and total_clips:
        lines.append("## 片段")
        lines.append("（overview 不列片段。要看整条时间线用 scope=timeline；"
                     "只看一段用 scope=local + from/to；找台词用 find_transcript。）")
    if assets:
        lines.append("")
        lines.append("## 素材")
        for a in assets[:20]:
            lines.append(f"- {a['id']}  {a['name']}  {a['duration']:.1f}s"
                         + ("  [已转写]" if a["hasTranscript"] else ""))
    if doc.markers:
        lines.append("")
        lines.append("## 标记")
        for m in doc.markers[:20]:
            lines.append(f"- {m.get('t', 0):.2f}s {m.get('label', '')}".rstrip())

    if scope in ("overview", "assets"):
        out_clips = []
    else:
        out_clips = clips[:limit]
    return {
        "ok": True,
        "text": "\n".join(lines),
        "name": doc.name,
        "fps": doc.fps,
        "width": doc.width,
        "height": doc.height,
        "duration": doc.duration(),
        "revision": doc.revision,
        "scope": scope,
        "clipCount": total_clips,
        "returnedClips": len(out_clips),
        "assetCount": len(assets),
        "trackCount": len(tracks),
        "tracks": tracks,
        "clips": out_clips,
        "assets": assets,
        "markers": copy.deepcopy(doc.markers),
        "recentOps": list(getattr(doc, "op_log", [])[-12:]),
    }


@register(
    "read_history",
    "看刚才改过什么：版本号、可撤销几步、最近的编辑动作。接手别人的半成品时先看这个。",
    _obj({"limit": _prop("integer", "最多返回几条，默认 20")}),
    read_only=True,
)
def _read_history(doc, args):
    try:
        limit = max(1, min(60, int(args.get("limit") or 20)))
    except Exception:
        limit = 20
    ops = list(getattr(doc, "op_log", []) or [])[-limit:]
    lines = [f"版本 r{doc.revision} · 可撤销 {len(getattr(doc, '_undo', []))} 步 · "
             f"可重做 {len(getattr(doc, '_redo', []))} 步"]
    for o in ops:
        n = int(o.get("n", 1))
        lines.append(f"- r{o.get('revision')} {o.get('op')}"
                     + (f" ×{n}" if n > 1 else ""))
    if not ops:
        lines.append("（这一轮还没有编辑动作）")
    return {"ok": True, "text": "\n".join(lines), "revision": doc.revision,
            "undoDepth": len(getattr(doc, "_undo", [])),
            "redoDepth": len(getattr(doc, "_redo", [])), "ops": ops}


@register(
    "lint_check",
    "检查工程有没有硬伤：素材丢失、同轨重叠、空字幕、字幕超出画布、时长非法、"
    "音频超出素材长度。只报问题，不改工程；修完再调一次确认 clean。",
    _obj({"track": _prop("string", "只查这条轨道")}),
    read_only=True,
)
def _lint_check(doc, args):
    only = str(args.get("track") or "").strip()
    issues = []
    seen_assets = {}
    for c in doc.clips:
        if only and c.get("track") != only:
            continue
        a = doc.assets.get(c.get("assetId") or "") or {}
        dur = clip_duration(c)
        start = float(c.get("start", 0) or 0)
        if start < -0.001:
            issues.append({"id": c["id"], "kind": "negative-start",
                           "detail": f"起点是 {start:.2f}s"})
        if dur <= 0.001:
            issues.append({"id": c["id"], "kind": "zero-duration",
                           "detail": "片段长度为 0"})
        if c.get("assetId") and not a:
            issues.append({"id": c["id"], "kind": "missing-asset",
                           "detail": f"引用了不存在的素材 {c.get('assetId')}"})
        elif a:
            aid = a.get("id")
            if aid not in seen_assets:
                path = a.get("path") or ""
                seen_assets[aid] = bool(path) and Path(path).exists()
            if not seen_assets[aid]:
                issues.append({"id": c["id"], "kind": "asset-file-missing",
                               "detail": f"素材文件不在：{a.get('name') or aid}"})
            adur = float(a.get("duration") or 0)
            if adur > 0 and (float(c.get("srcEnd") or 0) > adur + 0.05
                             or float(c.get("srcStart") or 0) < -0.001):
                issues.append({"id": c["id"], "kind": "src-range",
                               "detail": f"用了原片 {c.get('srcStart')}–{c.get('srcEnd')}s，"
                                         f"素材只有 {adur:.1f}s"})
        track = doc.track(c.get("track")) or {}
        if track.get("kind") == "text":
            txt = str(c.get("text") or "")
            if not txt.strip():
                issues.append({"id": c["id"], "kind": "empty-text",
                               "detail": "字幕是空的"})
            else:
                size = float(c.get("fontSize") or 0) or 42.0
                scale = float(c.get("scale") or 1) or 1.0
                wfrac = (len(txt) * size / max(1, doc.width)) * scale
                x = float(c.get("x", 0.5))
                if x - wfrac / 2 < -0.02 or x + wfrac / 2 > 1.02:
                    issues.append({"id": c["id"], "kind": "text-out-of-canvas",
                                   "detail": f"文字宽约 {wfrac:.0%} 画布，中心在 x={x:.2f}"})

    by_track = {}
    for c in doc.clips:
        if only and c.get("track") != only:
            continue
        by_track.setdefault(c.get("track"), []).append(c)
    for tid, items in by_track.items():
        items = sorted(items, key=lambda c: float(c.get("start", 0)))
        for a, b in zip(items, items[1:]):
            a_end = float(a.get("start", 0)) + clip_duration(a)
            if float(b.get("start", 0)) < a_end - 0.02:
                issues.append({"id": b["id"], "kind": "overlap",
                               "detail": f"{tid} 上 {a['id']} 到 {a_end:.2f}s，"
                                         f"{b['id']} 从 {float(b.get('start', 0)):.2f}s 开始"})
    lines = [f"检查了 {len(doc.clips)} 段，发现 {len(issues)} 个问题。"]
    for it in issues[:40]:
        lines.append(f"- [{it['kind']}] {it['id']}：{it['detail']}")
    if not issues:
        lines.append("没有问题。")
    return {"ok": True, "clean": not issues, "count": len(issues),
            "issues": issues, "text": "\n".join(lines)}


@register(
    "read_view",
    "看界面当前状态：播放头在哪一秒、是否静音、当前预览有没有画面。"
    "需要知道「用户正看着哪一帧」时用。",
    _obj(),
    read_only=True,
)
def _read_view(doc, args):
    import json as _json
    import os as _os
    path = None
    try:
        import mcp_register
        path = Path(_os.environ.get("REFCUT_STATE") or mcp_register.state_path())
    except Exception:
        env = _os.environ.get("REFCUT_STATE")
        path = Path(env) if env else None
    data = {}
    if path and path.exists():
        try:
            data = _json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    ui = data.get("ui") or {}
    view = {
        "playhead": ui.get("playhead"),
        "muted": ui.get("muted"),
        "previewReady": ui.get("previewReady"),
        "window": ui.get("window"),
    }
    if view["playhead"] is None:
        text = "界面没报播放头位置（可能没打开窗口）。工程版本 r%d。" % doc.revision
    else:
        text = (f"播放头在 {float(view['playhead']):.2f}s，"
                f"{'静音' if view['muted'] else '有声'}，"
                f"预览{'就绪' if view['previewReady'] else '未就绪'}。")
    return {"ok": True, "text": text, "view": view, "revision": doc.revision}


@register(
    "set_playhead",
    "把播放头挪到某一秒，让用户看到你在检查哪一帧。只动视图，不改工程。",
    _obj({"at": _prop("number", "秒")}),
    required=("at",),
)
def _set_playhead(doc, args):
    try:
        at = max(0.0, float(args.get("at")))
    except Exception:
        return {"ok": False, "error": "at 要是秒数"}
    dur = doc.duration()
    if dur and at > dur:
        at = dur
    return {"ok": True, "text": f"播放头挪到 {at:.2f}s", "at": at,
            "_ui": {"seek": at}}


@register(
    "read_script",
    "把台词摊成可编辑的文本，每行一句，带时间戳。删掉对应的行，再用 apply_script 传回来。",
    _obj({
        "assetId": _prop("string", "可选，指定素材"),
        "limit": _prop("integer", "最多返回几句，默认 200"),
    }),
    read_only=True,
)
def _read_script(doc, args):
    a = _transcript_asset(doc, args.get("assetId"))
    if not a:
        return {"ok": False, "error": "还没有转录。先调 transcribe。"}
    segs = a.get("transcript") or []
    limit = max(1, int(args.get("limit") or 200))
    lines = ["# 台词（删掉一行 = 删掉那句话）", ""]
    for s in segs[:limit]:
        who = s.get("gender") or ""
        tag = f"（{who}）" if who else ""
        lines.append(f"[{_mmss(s.get('start', 0))}] {tag}{s.get('text', '')}")
    lines.append("")
    lines.append("把你要删的行去掉，然后把完整内容用 apply_script 传回来。")
    return {
        "ok": True,
        "text": "\n".join(lines),
        "script": "\n".join(lines),
        "count": len(segs),
        "assetId": a["id"],
        "segments": [
            {"start": s.get("start", 0), "end": s.get("end", 0),
             "text": s.get("text", ""),
             **({"gender": s["gender"]} if s.get("gender") else {}),
             **({"f0": s.get("f0", 0)} if s.get("f0") else {}),
             **({"genderSpans": s["genderSpans"]} if s.get("genderSpans") else {})}
            for s in segs[:limit]
        ],
    }


@register(
    "read_captions",
    "读字幕/台词。有转录就返回逐句，没有就说没有。",
    _obj({
        "assetId": _prop("string", "可选，指定素材"),
        "limit": _prop("integer", "最多返回几句，默认 80"),
    }),
    read_only=True,
)
def _read_captions(doc, args):
    a = _transcript_asset(doc, args.get("assetId"))
    if not a:
        return {"ok": False, "error": "还没有转录。先调 transcribe。"}
    segs = a.get("transcript") or []
    limit = max(1, int(args.get("limit") or 80))
    return {
        "ok": True,
        "text": f"共 {len(segs)} 句",
        "count": len(segs),
        "assetId": a["id"],
        "segments": [
            {"start": s.get("start", 0), "end": s.get("end", 0),
             "text": s.get("text", ""),
             **({"gender": s["gender"]} if s.get("gender") else {})}
            for s in segs[:limit]
        ],
    }


# ---------------------------------------------------------------- 台词 → 时间线

_SCRIPT_LINE = re.compile(r"^\s*\[?(\d{1,3}):(\d{1,2}(?:\.\d+)?)\]?\s*(.*)$")


@register(
    "apply_script",
    "把改完的台词文本套回时间线。配合 read_script 用。删掉的行对应的画面会被切掉，剩下的自动接上。",
    _obj({
        "timelineMd": _prop("string", "改完的完整台词文本，格式和 read_script 返回的一样"),
        "text": _prop("string", "timelineMd 的别名"),
        "assetId": _prop("string", "可选，指定素材"),
    }),
    required=("timelineMd",),
)
def _apply_script(doc, args):
    # Doc 没有“台词 → 时间线”能力，按 read_script 的格式重建 V1。
    text = args.get("timelineMd") or args.get("text") or ""
    if not text.strip():
        return {"ok": False, "error": "没有收到改完的台词文本。"}

    kept = []
    for line in text.splitlines():
        m = _SCRIPT_LINE.match(line)
        if not m:
            continue
        mm, ss, body = m.group(1), m.group(2), (m.group(3) or "").strip()
        if not body or body.startswith("#"):
            continue
        kept.append(float(mm) * 60 + float(ss))
    if not kept:
        return {"ok": False, "error": "文本里没有找到时间戳行。"}

    a = _transcript_asset(doc, args.get("assetId"))
    if not a:
        return {"ok": False, "error": "还没有转录，无法把台词套回时间线。"}
    segs = a.get("transcript") or []

    chosen = []
    used = set()
    for t in sorted(kept):
        best_i, best_d = None, 999.0
        for i, s in enumerate(segs):
            if i in used:
                continue
            d = abs(float(s.get("start", 0)) - t)
            if d < best_d:
                best_i, best_d = i, d
        if best_i is not None and best_d <= 0.6:
            used.add(best_i)
            chosen.append(segs[best_i])
    if not chosen:
        return {"ok": False, "error": "保留的台词没有匹配到转录片段。"}
    chosen.sort(key=lambda s: float(s.get("start", 0)))

    clips = []
    cursor = 0.0
    for s in chosen:
        a0 = max(0.0, float(s.get("start", 0)) - 0.05)
        b0 = float(s.get("end", 0)) + 0.10
        if b0 - a0 < 0.2:
            continue
        dur = round(b0 - a0, 3)
        clips.append({
            "assetId": a["id"],
            "srcStart": round(a0, 3),
            "srcEnd": round(b0, 3),
            "start": round(cursor, 3),
            "duration": dur,
            "reason": (s.get("text") or "")[:20],
        })
        cursor += dur
    if not clips:
        return {"ok": False, "error": "没有生成可用的片段。"}

    _replace_track(doc, "V1", clips)
    return {
        "ok": True,
        "text": f"套回 {len(clips)} 段，总长 {doc.duration():.1f} 秒。",
        "count": len(clips),
        "duration": doc.duration(),
        "clipCount": len(doc.clips),
    }


# ---------------------------------------------------------------- 改片段

@register(
    "edit_item",
    "精确改片段：删、挪位置、裁剪、改速度、改音量、改字幕、换轨、加片段。"
    "deletes 可以给 id 或 index；updates 每项用 id 或 index 指定片段。",
    _obj({
        "deletes": _prop("array", "要删的片段 id 或 index 列表",
                         items={"type": ["string", "integer"]}),
        "updates": _prop("array", "要改的片段", items={
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "index": {"type": "integer"},
                "start": {"type": "number", "description": "时间线位置（秒）"},
                "srcStart": {"type": "number", "description": "用原片从第几秒开始"},
                "srcEnd": {"type": "number", "description": "用到原片第几秒"},
                "duration": {"type": "number", "description": "时间线上的长度（秒）"},
                "speed": {"type": "number"},
                "volume": {"type": "number"},
                "opacity": {"type": "number"},
                "text": {"type": "string"},
                "track": {"type": "string"},
                "reason": {"type": "string"},
                "style": {"type": "string"},
                "font": {"type": "string"},
                "fontSize": {"type": "number"},
                "fill": {"type": "string"},
                "stroke": {"type": "number"},
                "strokeColor": {"type": "string"},
                "shadow": {"type": "number"},
                "spacing": {"type": "number"},
                "align": {"type": "integer"},
                "anim": {"type": "string"},
                "bold": {"type": "boolean"},
            },
        }),
        "adds": _prop("array", "要加的片段", items={
            "type": "object",
            "properties": {
                "assetId": {"type": "string"},
                "srcStart": {"type": "number"},
                "srcEnd": {"type": "number"},
                "duration": {"type": "number"},
                "start": {"type": "number"},
                "track": {"type": "string"},
                "text": {"type": "string"},
                "style": {"type": "string"},
                "reason": {"type": "string"},
            },
        }),
        "ripple": _prop("boolean", "改完把空隙合上"),
    }),
)
def _edit_item(doc, args):
    deletes = args.get("deletes") or []
    updates = args.get("updates") or []
    adds = args.get("adds") or []
    if not deletes and not updates and not adds and not args.get("ripple"):
        return {"ok": False, "error": "edit_item 至少要有一个改动：deletes / updates / adds。"}

    # 先把所有引用解析成 id，避免删完以后 index 错位。
    delete_ids = []
    for ref in deletes:
        delete_ids.append(_clip_ref(doc, ref)["id"])
    resolved_updates = []
    for up in updates:
        ref = up.get("id", up.get("index"))
        c = _clip_ref(doc, ref)
        resolved_updates.append((c["id"], dict(up)))
    for a in adds:
        track = a.get("track") or ("T1" if a.get("text") else "V1")
        if not doc.track(track):
            return {"ok": False, "error": f"没有轨道 {track}"}
        if not a.get("assetId") and not a.get("path") and not a.get("text"):
            return {"ok": False, "error": "adds 每项至少要有 assetId / path / text 之一"}

    applied = []
    if delete_ids:
        gone = doc.remove_clips(delete_ids)
        applied.append(f"删了 {len(gone)} 段")

    for cid, up in resolved_updates:
        c = doc.clip(cid)
        if not c:
            applied.append(f"跳过已删除的 {cid}")
            continue
        if "start" in up or "track" in up:
            doc.move_clips([cid], to=up.get("start"), track=up.get("track"))
        c = doc.clip(cid)
        speed = max(0.05, float(c.get("speed") or 1))
        if "srcStart" in up:
            edge = c["start"] + (float(up["srcStart"]) - c["srcStart"]) / speed
            doc.trim_clip(cid, "in", edge)
        c = doc.clip(cid)
        if "srcEnd" in up:
            edge = c["start"] + (float(up["srcEnd"]) - c["srcStart"]) / speed
            doc.trim_clip(cid, "out", edge)
        elif "duration" in up:
            doc.trim_clip(cid, "out", c["start"] + float(up["duration"]))
        props = {
            k: up[k] for k in
            ("speed", "volume", "opacity", "scale", "x", "y", "text",
             "reason", "transitionIn", "style", "font", "fontSize", "fill",
             "stroke", "strokeColor", "shadow", "spacing", "align", "anim",
             "bold")
            if k in up
        }
        if props:
            doc.set_props([cid], **props)
        applied.append(f"改了 {cid}")

    new_ids = []
    for a in adds:
        track = a.get("track") or ("T1" if a.get("text") else "V1")
        item = {k: v for k, v in a.items() if k != "track"}
        made = doc.add_clips([item], track=track, start=a.get("start"))
        new_ids += [c["id"] for c in made]
    if new_ids:
        applied.append(f"加了 {len(new_ids)} 段")

    if args.get("ripple"):
        doc.close_gaps()
        applied.append("合上了空隙")

    return {
        "ok": True,
        "text": "；".join(applied) + f"。现在共 {len(doc.clips)} 段，"
                f"{doc.duration():.1f} 秒。",
        "applied": applied,
        "ids": new_ids,
        "clipCount": len(doc.clips),
        "duration": doc.duration(),
    }


@register(
    "split_item",
    "在某一秒把片段切开。给 ids/track 时 at 是时间线绝对秒数；给 index/id 时 at 默认相对这一段。",
    _obj({
        "at": _prop("number", "在第几秒切"),
        "ids": _prop("array", "要切的片段 id 列表", items={"type": "string"}),
        "id": _prop("string", "只切一个片段"),
        "index": _prop("integer", "只切一个片段（按时间线顺序）"),
        "track": _prop("string", "切这条轨道上的片段"),
        "relative": _prop("boolean", "at 是否相对片段开头；给 index/id 时默认 true"),
    }),
    required=("at",),
)
def _split_item(doc, args):
    if "at" not in args:
        return {"ok": False, "error": "要指定在第几秒切：at"}
    at = float(args.get("at") or 0)
    ids = args.get("ids") or []
    single = args.get("id") if args.get("id") is not None else args.get("index")
    relative = args.get("relative")

    if single is not None and not ids:
        c = _clip_ref(doc, single)
        if relative is None:
            relative = True
        target = c["start"] + at if relative else at
        made = doc.split_at(target, track=c["track"])
    elif ids:
        made = []
        for ref in ids:
            c = _clip_ref(doc, ref)
            target = c["start"] + at if relative else at
            made += doc.split_at(target, track=c["track"])
    else:
        made = doc.split_at(at, track=args.get("track"))

    return {
        "ok": True,
        "text": f"切出 {len(made)} 段",
        "count": len(made),
        "ids": [c["id"] for c in made],
        "clipCount": len(doc.clips),
    }


@register(
    "edit_track",
    "调整轨道或整条时间线：静音、隐藏、锁定、轨道音量、统一速度、统一音量。",
    _obj({
        "track": _prop("string", "轨道 id，例如 V1 / A1 / T1"),
        "name": _prop("string", "轨道改名"),
        "muted": _prop("boolean", "静音"),
        "hidden": _prop("boolean", "隐藏"),
        "locked": _prop("boolean", "锁定"),
        "volume": _prop("number", "轨道音量；没给 track 时是全部片段音量"),
        "speed": _prop("number", "全部片段的速度"),
        "mute": _prop("boolean", "muted 的别名"),
        "hide": _prop("boolean", "hidden 的别名"),
        "lock": _prop("boolean", "locked 的别名"),
    }),
    aliases=("set_track",),
)
def _edit_track(doc, args):
    track = args.get("track") or args.get("trackId")
    changed = 0
    notes = []

    if track:
        if not doc.track(track):
            return {"ok": False, "error": f"没有轨道 {track}"}
        props = {}
        for k in ("name", "muted", "hidden", "locked", "volume"):
            if k in args:
                props[k] = args[k]
        if "mute" in args:
            props["muted"] = bool(args["mute"])
        if "hide" in args:
            props["hidden"] = bool(args["hide"])
        if "lock" in args:
            props["locked"] = bool(args["lock"])
        if props:
            doc.set_track(track, **props)
            changed += len(props)
            notes.append(f"改了轨道 {track}")

    if args.get("speed") is not None or (args.get("volume") is not None and not track):
        ids = [c["id"] for c in doc.clips]
        props = {}
        if args.get("speed") is not None:
            props["speed"] = float(args["speed"])
        if args.get("volume") is not None:
            props["volume"] = float(args["volume"])
        if ids and props:
            doc.set_props(ids, **props)
            changed += len(ids)
            notes.append(f"改了 {len(ids)} 个片段")

    if not changed:
        return {"ok": False, "error": "edit_track 没有收到要改的属性"}
    return {"ok": True, "text": "；".join(notes), "changed": changed}


# ---------------------------------------------------------------- 清理 / 字幕 / 搜索

@register(
    "clean_script",
    "清口误、去停顿、去重复。三种模式：remove 剪掉、speed_up 快进、mark 只标记。",
    _obj({
        "mode": _prop("string", "remove | speed_up | mark，默认 remove",
                      enum=["remove", "speed_up", "mark"]),
        "minSilence": _prop("number", "多长的停顿才算，默认 0.8 秒"),
        "thresholdDb": _prop("number", "静音阈值，默认 -35 dB"),
        "source": _prop("string", "可选，指定素材路径"),
    }),
)
def _clean_script(doc, args):
    # Doc 没有静音检测，包一层 tools.plan_silence_cuts（现有实现）。
    mode = args.get("mode") or "remove"
    if mode not in ("remove", "speed_up", "mark"):
        return {"ok": False, "error": "mode 只能是 remove / speed_up / mark"}
    src = _source_path(doc, args)
    if not src or not Path(src).exists():
        return {"ok": False, "error": "没有可用的素材路径"}

    import tools as clip_tools
    r = clip_tools.plan_silence_cuts(
        src, mode=mode,
        threshold_db=float(args.get("thresholdDb") or -35.0),
        min_duration=float(args.get("minSilence") or 0.8),
    )
    if not r.get("ok"):
        return r

    aid = _asset_id_for(doc, src, {"duration": r.get("original")})
    clips = []
    for c in r.get("clips") or []:
        item = dict(c)
        item["assetId"] = aid
        clips.append(item)
    _replace_track(doc, "V1", clips)
    caps = None
    try:
        from core import subsync
        caps = subsync.rebuild_captions(doc, push_undo=False)
    except Exception:
        caps = None

    verb = {"remove": "剪掉", "speed_up": "快进", "mark": "标出"}[mode]
    return {
        "ok": True,
        "text": f"{verb} {r.get('silenceCount', 0)} 段停顿，"
                f"{r.get('original', 0):.1f}s → {r.get('duration', 0):.1f}s",
        "clipCount": len(clips),
        "duration": doc.duration(),
        "original": r.get("original", 0),
        "silenceCount": r.get("silenceCount", 0),
        "captions": caps,
    }


@register(
    "add_captions",
    "把台词自动铺成字幕条。会先清掉目标轨道上的旧字幕。",
    _obj({
        "assetId": _prop("string", "可选，指定素材"),
        "maxChars": _prop("integer", "每条最多几个字，默认 16"),
        "track": _prop("string", "字幕轨，默认 T1"),
    }),
)
def _add_captions(doc, args):
    # Doc 没有字幕排版，包一层 core.asr.to_captions。
    from core import asr

    a = _transcript_asset(doc, args.get("assetId"))
    if not a:
        return {"ok": False, "error": "还没有转录。先调 transcribe。"}
    track = args.get("track") or "T1"
    if not doc.track(track):
        return {"ok": False, "error": f"没有轨道 {track}"}

    cues = asr.to_captions(a.get("transcript") or [],
                           max_chars=int(args.get("maxChars") or 16))
    items = asr.captions_to_clips(cues)
    if not items:
        return {"ok": False, "error": "没有生成字幕"}

    old = [c["id"] for c in doc.clips_on(track) if c.get("text")]
    if old:
        doc.remove_clips(old)
    doc.add_clips(items, track=track, start=None)
    return {
        "ok": True,
        "text": f"铺了 {len(items)} 条字幕到 {track}",
        "count": len(items),
        "track": track,
    }


@register(
    "find_transcript",
    "在台词里找某句话，返回时间戳。用户说「找到他说 XX 的地方」时用这个。",
    _obj({
        "query": _prop("string", "要找的话"),
        "assetId": _prop("string", "可选，指定素材"),
    }),
    read_only=True,
    required=("query",),
    aliases=("find_speech",),
)
def _find_transcript(doc, args):
    from core import asr

    q = (args.get("query") or args.get("text") or "").strip()
    if not q:
        return {"ok": False, "error": "要指定要找的话：query"}
    assets = ([doc.asset(args.get("assetId"))] if args.get("assetId")
              else list(doc.assets.values()))
    assets = [a for a in assets if a and a.get("transcript")]
    if not assets:
        return {"ok": False, "error": "还没转写过。先调 transcribe。"}

    # 「把女声说的删掉」这类要求：直接按男女声过滤，不用去猜台词
    want = {"女": "女", "女声": "女", "女生": "女", "女的": "女",
            "男": "男", "男声": "男", "男生": "男", "男的": "男"}.get(q)
    if want:
        rows = []
        for a in assets:
            for s in (a.get("transcript") or []):
                if s.get("gender") == want:
                    rows.append({"assetId": a["id"], "start": s["start"],
                                 "end": s["end"], "text": s.get("text", ""),
                                 "gender": want})
                elif s.get("gender") == "混":
                    for sp in (s.get("genderSpans") or []):
                        if sp.get("gender") == want:
                            rows.append({"assetId": a["id"], "start": sp["start"],
                                         "end": sp["end"], "text": s.get("text", ""),
                                         "gender": want, "partial": True})
        rows.sort(key=lambda r: float(r.get("start", 0)))
        if not rows:
            return {"ok": True, "text": f"没有标成{want}声的句子", "hits": []}
        lines = [f"{_mmss(r['start'])}–{_mmss(r['end'])}  {r['text'][:30]}"
                 for r in rows[:12]]
        return {"ok": True, "count": len(rows),
                "text": f"{want}声共 {len(rows)} 处：\n" + "\n".join(lines),
                "hits": rows[:40]}

    hits = []
    for a in assets:
        for h in asr.search(a.get("transcript") or [], q):
            hits.append({"assetId": a["id"], **h})
    if not hits:
        return {"ok": True, "text": f"没找到「{q}」", "hits": []}
    hits.sort(key=lambda h: float(h.get("start", 0)))
    lines = []
    for h in hits[:10]:
        who = h.get("gender") or ""
        tag = f"（{who}）" if who else ""
        lines.append(f"{_mmss(h.get('start', 0))}  {tag}{h.get('text', '')}")
    return {
        "ok": True,
        "text": f"找到 {len(hits)} 处：\n" + "\n".join(lines),
        "count": len(hits),
        "hits": hits[:20],
    }


@register(
    "find_clips",
    "按条件找片段，返回 id 和时间点。",
    _obj({
        "text": _prop("string", "字幕或理由里包含的词"),
        "query": _prop("string", "text 的别名"),
        "track": _prop("string", "只看这条轨道"),
        "min_dur": _prop("number", "最短时长（秒）"),
    }),
    read_only=True,
)
def _find_clips(doc, args):
    word = str(args.get("text") or args.get("query") or "").strip()
    track = args.get("track")
    min_dur = float(args.get("min_dur") or 0)
    found = []
    for c in doc.clips:
        if track and c["track"] != track:
            continue
        if min_dur and clip_duration(c) < min_dur:
            continue
        blob = f"{c.get('text', '')} {c.get('reason', '')}"
        if word and word not in blob:
            continue
        found.append({
            "id": c["id"], "track": c["track"], "start": c["start"],
            "end": round(c["start"] + clip_duration(c), 3),
            "duration": clip_duration(c),
            "text": c.get("text", ""), "reason": c.get("reason", ""),
        })
    return {"ok": True, "count": len(found), "clips": found[:60],
            "text": f"找到 {len(found)} 段"}


# ---------------------------------------------------------------- 素材 / 片段检查

@register(
    "inspect_asset",
    "看一个素材：时长、分辨率、有没有声音、路径。传 analyze=true 时再算场景数和情绪高点。",
    _obj({
        "assetId": _prop("string", "素材 id"),
        "path": _prop("string", "素材路径"),
        "analyze": _prop("boolean", "是否做场景/情绪分析，默认 false"),
    }),
    read_only=True,
)
def _inspect_asset(doc, args):
    # Doc 只存素材元数据，探测包一层 engine.probe / understand。
    import engine
    import understand

    aid = args.get("assetId") or args.get("id")
    path = args.get("path")
    a = doc.asset(aid) if aid else None
    if not a and path:
        a = doc.asset_for(path)
    if not a and not path:
        return {"ok": False, "error": "要指定 assetId 或 path"}

    p = (a or {}).get("path") or path or ""
    info = {}
    if p and Path(p).exists():
        try:
            info = engine.probe(p)
        except Exception as exc:
            info = {"probeError": str(exc)}
    merged = dict(a or {})
    merged.update(info)
    merged.setdefault("name", Path(p).name if p else "")

    scene_count = None
    scenes = []
    hot = []
    if args.get("analyze") and p and Path(p).exists():
        try:
            sc = understand.scene_list(p)
            scene_count = sc.get("count", 0)
            scenes = sc.get("cuts", [])[:40]
        except Exception:
            pass
        if merged.get("hasAudio"):
            try:
                em = understand.emotion_map(p)
                hot = (em.get("hot") or [])[:15]
            except Exception:
                pass

    label = merged.get("name") or (Path(p).name if p else "素材")
    lines = [
        label,
        f"时长 {float(merged.get('duration') or 0):.1f} 秒",
        f"{merged.get('width') or 0}×{merged.get('height') or 0}",
        "有声音" if merged.get("hasAudio") else "无声音",
    ]
    if p:
        lines.append(f"路径 {p}")
    if scene_count is not None:
        lines.append(f"{scene_count} 个场景切换")
    if hot:
        lines.append(f"{len(hot)} 处情绪高点")

    return {
        "ok": True,
        "text": " · ".join(lines),
        "assetId": (a or {}).get("id", ""),
        "name": merged.get("name", ""),
        "path": p,
        "duration": float(merged.get("duration") or 0),
        "width": int(merged.get("width") or 0),
        "height": int(merged.get("height") or 0),
        "fps": float(merged.get("fps") or 0),
        "hasAudio": merged.get("hasAudio"),
        "sceneCount": scene_count,
        "scenes": scenes,
        "hot": hot,
    }


@register(
    "inspect_item",
    "看某个片段的所有属性。给 itemId 或 index；都不给就列全部片段。",
    _obj({
        "itemId": _prop("string", "片段 id"),
        "id": _prop("string", "itemId 的别名"),
        "index": _prop("integer", "按时间线顺序的段序号，从 0 开始"),
    }),
    read_only=True,
)
def _inspect_item(doc, args):
    ref = args.get("itemId")
    if ref is None:
        ref = args.get("id")
    if ref is None:
        ref = args.get("index")
    if ref is None:
        ordered = _ordered(doc)
        if not ordered:
            return {"ok": False, "error": "时间线是空的"}
        return {
            "ok": True,
            "text": f"共 {len(ordered)} 段，总长 {doc.duration():.1f} 秒",
            "clipCount": len(ordered),
            "duration": doc.duration(),
            "clips": [
                {"index": i, "id": c["id"], "track": c["track"],
                 "start": c["start"], "duration": clip_duration(c),
                 "srcStart": c["srcStart"], "srcEnd": c["srcEnd"],
                 "text": c.get("text", "")}
                for i, c in enumerate(ordered[:80])
            ],
        }

    c = _clip_ref(doc, ref)
    a = doc.assets.get(c.get("assetId") or "") or {}
    out = copy.deepcopy(c)
    out.update({
        "duration": clip_duration(c),
        "end": round(c["start"] + clip_duration(c), 3),
        "assetName": a.get("name", ""),
        "assetPath": a.get("path", ""),
    })
    fields = {k: out[k] for k in
              ("id", "track", "start", "duration", "end", "srcStart", "srcEnd",
               "speed", "volume", "reason") if k in out}
    return {
        "ok": True,
        "text": f"{c['id']}：{c['track']} {c['start']:.1f}s 起，"
                f"长 {clip_duration(c):.1f}s，取自原片 {c['srcStart']:.1f}s",
        "item": out,
        "clipText": out.get("text", ""),
        **fields,
    }


# ---------------------------------------------------------------- 预览 / 导出

@register(
    "preview_frames",
    "渲染几帧画面看效果。改完必须调这个自检。不要为了看一眼就导出成片。",
    _obj({
        "count": _prop("integer", "抽几帧，默认 4，最多 8"),
        "times": _prop("array", "指定时间点（秒）", items={"type": "number"}),
        "width": _prop("integer", "帧宽度，默认 640"),
        "outDir": _prop("string", "输出目录，不填用临时目录"),
    }),
    read_only=True,
    aliases=("preview_timeline",),
)
def _preview_frames(doc, args):
    # Doc 没有渲染能力，包一层 core.render.export_frame。
    from core import render as corerender

    if not doc.clips:
        return {"ok": False, "error": "没有可预览的时间线"}
    total = doc.duration()
    if total <= 0:
        return {"ok": False, "error": "时间线长度是 0"}

    times = args.get("times")
    if not times:
        count = max(1, min(8, int(args.get("count") or 4)))
        times = [total * (i + 0.5) / count for i in range(count)]
    else:
        count = len(times)

    out_dir = Path(args.get("outDir") or
                   (Path(tempfile.gettempdir()) / "refcut-preview" /
                    f"r{doc.revision}"))
    out_dir.mkdir(parents=True, exist_ok=True)
    width = max(160, int(args.get("width") or 640))

    frames = []
    for i, t in enumerate(times):
        out = out_dir / f"f{i}.jpg"
        try:
            made = corerender.export_frame(doc, float(t), out, width=width)
        except Exception:
            made = ""
        if made and Path(made).exists():
            frames.append({"t": round(float(t), 2), "path": made})

    return {
        "ok": True,
        "text": f"抽了 {len(frames)} 帧，目录 {out_dir}",
        "frames": frames,
        "count": len(frames),
        "duration": total,
        "outDir": str(out_dir),
    }


@register(
    "export",
    "导出成片 mp4。保持工程分辨率。用户确认后再调。默认后台渲染，立刻返回路径。",
    _obj({
        "path": _prop("string", "保存路径，不填就放到临时目录"),
        "width": _prop("integer", "可选，覆盖输出宽度"),
        "height": _prop("integer", "可选，覆盖输出高度"),
        "crf": _prop("integer", "画质，默认 20"),
        "wait": _prop("boolean", "true 时等渲染完再返回，默认 false"),
    }),
)
def _export(doc, args):
    # Doc 没有渲染能力，包一层 core.render.render；后台线程跑，避免堵住轮询。
    from core import render as corerender

    problems = corerender.check(doc)
    if problems:
        return {"ok": False, "error": "；".join(problems)}
    if not doc.clips:
        return {"ok": False, "error": "时间线是空的"}

    path = args.get("path")
    if not path:
        safe = re.sub(r"[^\w\-.]+", "_", doc.name or "RefCut")
        path = str(Path(tempfile.gettempdir()) /
                   f"{safe}-{int(time.time())}.mp4")
    path = str(path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)

    # 用快照副本渲染，后台渲染期间用户继续改时间线也不会串。
    work = Doc(doc.snapshot())
    width = int(args["width"]) if args.get("width") else None
    height = int(args["height"]) if args.get("height") else None
    crf = int(args.get("crf") or 20)

    if args.get("wait"):
        try:
            corerender.render(work, path, crf=crf, width=width, height=height)
            return {"ok": True, "text": f"导出完成：{path}", "path": path,
                    "pending": False}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                    "path": path}

    def job():
        try:
            corerender.render(work, path, crf=crf, width=width, height=height)
            print(f"[refcut-toolcatalog] export done: {path}", file=sys.stderr)
        except Exception as exc:
            print(f"[refcut-toolcatalog] export failed: {exc}", file=sys.stderr)

    threading.Thread(target=job, daemon=True).start()
    return {"ok": True, "pending": True, "path": path,
            "text": f"开始导出：{path}"}


# ---------------------------------------------------------------- 转写 / 配乐

@register(
    "transcribe",
    "把素材转成文字。转完就能用 find_transcript 找某句话。",
    _obj({
        "assetId": _prop("string", "素材 id"),
        "size": _prop("string", "模型大小：tiny | small | medium，默认 small"),
    }),
)
def _transcribe(doc, args, ctx=None):
    # Doc 没有 ASR，包一层 core.asr.transcribe。
    from core import asr

    aid = args.get("assetId")
    if aid:
        a = doc.asset(aid)
    else:
        a = next((x for x in doc.assets.values()
                  if x.get("path") and x.get("kind") != "image"
                  and x.get("hasAudio") is not False), None)
    if not a or not a.get("path"):
        return {"ok": False, "error": "没有可转写的素材"}

    progress = (ctx or {}).get("progress")
    # 不指定就用软件默认引擎（auto → SenseVoice，中文口音明显更准）；
    # 这里以前写死 small，等于把 Agent 触发的转写降级成 Whisper small
    r = asr.transcribe(a["path"], size=args.get("size") or None,
                       progress=progress)
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error", "转写失败")}
    a["transcript"] = r["segments"]
    doc._touch()
    male = sum(1 for s in r["segments"] if s.get("gender") == "男")
    female = sum(1 for s in r["segments"] if s.get("gender") == "女")
    voice_note = f"，男声 {male} 句 / 女声 {female} 句" if (male or female) else ""
    return {
        "ok": True,
        "text": f"转写完成：{len(r['segments'])} 句，共 {len(r['text'])} 字{voice_note}",
        "count": len(r["segments"]),
        "assetId": a["id"],
        "preview": [s["text"] for s in r["segments"][:5]],
    }


@register(
    "add_music",
    "给时间线铺配乐。会自动跳过前奏、淡入淡出、说话时压低。",
    _obj({
        "path": _prop("string", "音乐文件路径"),
        "volume": _prop("number", "音量，默认 0.3"),
        "start": _prop("number", "从时间线第几秒开始"),
        "end": _prop("number", "到第几秒结束"),
        "track": _prop("string", "音频轨，默认 A1"),
    }),
    required=("path",),
)
def _add_music(doc, args):
    # Doc 没有配乐规划，包一层 core.music（现有实现）。
    from core import music

    path = args.get("path")
    if not path:
        return {"ok": False, "error": "要指定音乐文件路径"}
    if not Path(path).exists():
        return {"ok": False, "error": f"找不到音乐：{path}"}

    info = music.media.info(path)
    usable = music.find_usable_start(path)
    total = doc.duration()
    start = float(args.get("start") or 0)
    end = float(args.get("end") or total)
    span = max(0.5, end - start)

    a = doc.add_asset(path, info)
    src_dur = info.get("duration") or span
    items, cursor, off = [], start, usable
    while cursor < end - 0.05:
        remain = end - cursor
        chunk = min(remain, max(0.5, src_dur - off))
        items.append({
            "assetId": a["id"],
            "srcStart": round(off, 3),
            "srcEnd": round(off + chunk, 3),
            "start": round(cursor, 3),
            "volume": float(args.get("volume") or 0.3),
            "fadeIn": 0.8 if cursor == start else 0.0,
            "fadeOut": 2.0 if cursor + chunk >= end - 0.05 else 0.0,
        })
        cursor += chunk
        off = 0.0
        if off >= src_dur - 0.5:
            break
    if not items:
        return {"ok": False, "error": "音乐太短，铺不满"}

    track = args.get("track") or "A1"
    doc.add_clips(items, track=track, start=None)
    return {
        "ok": True,
        "text": f"配乐铺好了：{len(items)} 段，从 {start:.0f}s 到 {end:.0f}s，"
                f"音量 {float(args.get('volume') or 0.3):.0%}",
        "count": len(items),
        "track": track,
    }


@register(
    "analyze_mood",
    "分析素材情绪（紧张/高能/平缓），用来决定配什么音乐。",
    _obj({"assetId": _prop("string", "可选，指定素材")}),
    read_only=True,
)
def _analyze_mood(doc, args):
    from core import music

    aid = args.get("assetId")
    a = doc.asset(aid) if aid else next(
        (x for x in doc.assets.values() if x.get("hasAudio")), None)
    if not a or not a.get("path"):
        return {"ok": False, "error": "没有带声音的素材"}
    r = music.analyze_mood(a["path"])
    if not r.get("ok"):
        return {"ok": False, "error": "分析失败"}
    return {
        "ok": True,
        "text": f"情绪：{r['label']}（强度 {r['energy']:.0%}）",
        **r,
    }


# ---------------------------------------------------------------- 时间线小操作

@register(
    "move_clips",
    "移动片段（时间或轨道）。",
    _obj({
        "ids": _prop("array", "片段 id 列表", items={"type": "string"}),
        "delta": _prop("number", "相对移动多少秒"),
        "to": _prop("number", "移动到绝对时间（秒）"),
        "track": _prop("string", "换到这条轨道"),
    }),
    required=("ids",),
)
def _move_clips(doc, args):
    moved = doc.move_clips(args.get("ids") or [],
                           delta=args.get("delta"),
                           to=args.get("to"),
                           track=args.get("track"))
    return {"ok": True, "text": f"移动 {len(moved)} 段", "count": len(moved),
            "ids": [c["id"] for c in moved]}


@register(
    "add_clips",
    "从素材里加片段。",
    _obj({
        "assetId": _prop("string", "素材 id"),
        "path": _prop("string", "素材路径；和 assetId 二选一"),
        "ranges": _prop("array", "源片段范围", items={
            "type": "object",
            "properties": {
                "srcStart": {"type": "number"},
                "srcEnd": {"type": "number"},
                "duration": {"type": "number"},
            },
        }),
        "track": _prop("string", "默认 V1"),
        "start": _prop("number", "时间线起点（秒）"),
    }),
)
def _add_clips(doc, args):
    aid = args.get("assetId")
    if not aid and args.get("path"):
        aid = doc.add_asset(args["path"])["id"]
    if not aid or not doc.asset(aid):
        return {"ok": False, "error": "没有这个素材"}
    ranges = args.get("ranges") or []
    if not ranges:
        return {"ok": False, "error": "要给 ranges"}
    items = []
    for r in ranges:
        item = {"assetId": aid,
                "srcStart": float(r.get("srcStart", 0)),
                "srcEnd": float(r.get("srcEnd", 0))}
        if r.get("duration"):
            item["duration"] = float(r["duration"])
        items.append(item)
    made = doc.add_clips(items, track=args.get("track") or "V1",
                         start=args.get("start"))
    return {"ok": True, "text": f"加了 {len(made)} 段",
            "count": len(made), "ids": [c["id"] for c in made]}


@register(
    "remove_assets",
    "从媒体池删素材。默认只删池子里的登记，时间线上引用它的片段留着（变成缺失素材）；"
    "dropClips=true 时连引用它的片段一起删。",
    _obj({
        "assetIds": _prop("array", "要删的素材 id", items={"type": "string"}),
        "dropClips": _prop("boolean", "连引用它的片段一起删，默认 false"),
    }),
    required=("assetIds",),
)
def _remove_assets(doc, args):
    ids = [str(i) for i in (args.get("assetIds") or []) if i]
    if not ids:
        return {"ok": False, "error": "要给 assetIds"}
    res = doc.remove_assets(ids, drop_clips=bool(args.get("dropClips")))
    if not res["removed"]:
        return {"ok": False, "error": "这些素材不在媒体池里", **res}
    return {"ok": True,
            "text": f"删了 {len(res['removed'])} 条素材"
                    + (f"，连带 {len(res['clips'])} 段" if res["clips"] else ""),
            **res}


@register(
    "add_text",
    "加一条字幕/花字。",
    _obj({
        "text": _prop("string", "文字内容"),
        "start": _prop("number", "开始时间（秒）"),
        "duration": _prop("number", "持续多少秒，默认 2"),
        "track": _prop("string", "默认 T1"),
        "style": _prop("string", "subtitle / hook / title / highlight / note"),
        # 花字精细样式：每个文字片段单独覆盖，不重出素材，撤销一步就回来
        "font": _prop("string", "字体名或字体文件名，比如 微软雅黑 / msyh.ttc"),
        "fontSize": _prop("number", "字号，按 1080 高度的像素算"),
        "fill": _prop("string", "字色 #RRGGBB"),
        "stroke": _prop("number", "描边粗细（像素），0 = 不描边"),
        "strokeColor": _prop("string", "描边颜色 #RRGGBB"),
        "shadow": _prop("number", "影子/发光模糊半径（像素）"),
        "spacing": _prop("number", "字距，正数拉开，负数收紧"),
        "align": _prop("integer", "锚点 1-9（小键盘方向：7 左上 / 8 上中 / 5 正中 / 2 下中）"),
        "anim": _prop("string", "入场动效 none / pop / slide / boom / fade"),
        "bold": _prop("boolean", "粗体"),
    }),
    required=("text",),
)
def _add_text(doc, args):
    text = str(args.get("text") or "").strip()
    if not text:
        return {"ok": False, "error": "文字是空的"}
    start = float(args.get("start") or 0)
    dur = max(0.2, float(args.get("duration") or 2.0))
    item = {"text": text, "srcStart": 0, "srcEnd": dur, "start": start}
    for k in ("style", "font", "fontSize", "fill", "stroke", "strokeColor",
              "shadow", "spacing", "align", "anim", "bold"):
        if args.get(k) not in (None, ""):
            item[k] = args[k]
    made = doc.add_clips([item], track=args.get("track") or "T1")
    # add_clips 只认基础字段，精细样式统一走 set_props 校验一遍
    extra = {k: item[k] for k in ("font", "fontSize", "fill", "stroke",
                                  "strokeColor", "shadow", "spacing",
                                  "align", "anim", "bold") if k in item}
    if extra:
        doc.set_props([c["id"] for c in made], **extra)
    return {"ok": True, "text": f"加了字幕「{text}」",
            "ids": [c["id"] for c in made]}


@register(
    "add_marker",
    "在某一秒打标记。",
    _obj({
        "t": _prop("number", "时间点（秒）"),
        "label": _prop("string", "标记文字"),
    }),
    required=("t",),
)
def _add_marker(doc, args):
    m = doc.add_marker(float(args.get("t") or 0), str(args.get("label") or ""))
    return {"ok": True, "text": f"标记在 {m['t']:.2f}s", "marker": m}


@register(
    "close_gaps",
    "把片段首尾接上，去掉空白。",
    _obj({"track": _prop("string", "可选，只处理这条轨道")}),
)
def _close_gaps(doc, args):
    doc.close_gaps(args.get("track"))
    return {"ok": True, "text": "接上了", "duration": doc.duration()}


@register(
    "cut_ranges",
    "按时间区间把内容剪掉（波纹删除）：画面、声音、字幕一起剪，后面自动补上，不留洞。"
    "用户给秒数说「这几段删掉 / 这几段剪掉」就用这个，不要自己拆成 split+delete，"
    "更不要回答说没有工具。ranges 里的秒数按改动前的时间线算，一次调用里的多段一起处理。",
    _obj({
        "ranges": _prop("array", "要剪掉的区间：[[开始秒, 结束秒], ...]",
                        items={"type": "array"}),
        "tracks": _prop("array", "可选，只剪这些轨道 id；默认全部未锁定轨"),
    }),
    aliases=("delete_ranges", "delete_range", "cut_out"),
    required=("ranges",),
)
def _cut_ranges(doc, args):
    raw = args.get("ranges") or args.get("items") or []
    rs = []
    for r in raw:
        if isinstance(r, (list, tuple)) and len(r) >= 2:
            rs.append([r[0], r[1]])
        elif isinstance(r, dict):
            rs.append([r.get("start"), r.get("end")])
    if not rs:
        return {"ok": False, "error": "ranges 要写成 [[开始秒, 结束秒], ...]"}
    before = doc.duration()
    n = doc.cut_ranges(rs, args.get("tracks"))
    after = doc.duration()
    if not n:
        return {"ok": False,
                "error": "这几段没落在任何片段上，确认给的是秒、且区间在时间线内"}
    caps = None
    try:
        from core import subsync
        caps = subsync.rebuild_captions(doc, push_undo=False)
    except Exception:
        caps = None
    return {"ok": True, "count": n, "ranges": rs[:20], "at": rs[0][0],
            "captions": caps,
            "text": f"剪掉 {len(rs)} 段，时长 {before:.1f}s → {after:.1f}s"}


@register(
    "sync_captions",
    "字幕跟着当前剪法重排：按词级时间戳把每句话对到剪完的时间线上。"
    "剪过口播、删过停顿之后，如果字幕看起来乱跳、和说话对不上，就调这个。",
    _obj({
        "track": _prop("string", "可选，字幕轨 id，默认第一条字幕轨"),
        "maxChars": _prop("integer", "每条最多几个字，默认 16"),
        "force": _prop("boolean", "true = 连人工改过的字幕也按转写重排（默认不动人工稿）"),
    }),
    aliases=("retime_captions", "fix_captions"),
)
def _sync_captions(doc, args):
    from core import subsync
    r = subsync.rebuild_captions(doc, track=args.get("track"),
                                 max_chars=int(args.get("maxChars") or 16),
                                 force=bool(args.get("force")))
    if not r.get("ok"):
        return r
    if r.get("skipped"):
        return {"ok": True, "text": "没有字幕条，不用重排", **r}
    return {"ok": True, "text": f"字幕重排了 {r.get('count', 0)} 条", **r}


@register("undo", "撤销上一步。", _obj())
def _undo(doc, args):
    ok = doc.undo()
    return {"ok": ok, "text": "撤销了" if ok else "没有可撤销的"}


# ---------------------------------------------------------------- 分析

@register(
    "detect_scene_cuts",
    "找出画面切换点。",
    _obj({
        "threshold": _prop("number", "灵敏度 0-1，默认 0.3"),
        "source": _prop("string", "可选，指定素材路径"),
    }),
    read_only=True,
)
def _detect_scene_cuts(doc, args):
    import engine

    src = _source_path(doc, args)
    if not src:
        return {"ok": False, "error": "没有素材"}
    cuts = engine.scene_cuts(src, float(args.get("threshold") or 0.3))
    return {"ok": True, "text": f"找到 {len(cuts)} 个画面切换",
            "cuts": [round(t, 2) for t, _ in cuts][:80],
            "count": len(cuts)}


@register(
    "detect_beats",
    "找出音乐节拍点（卡点用）。",
    _obj({"source": _prop("string", "可选，指定素材路径")}),
    read_only=True,
)
def _detect_beats(doc, args):
    import engine

    src = _source_path(doc, args)
    if not src:
        return {"ok": False, "error": "没有素材"}
    pcm = engine.decode_pcm(src, sr=4000, dur=60.0)
    env, w = engine.rms_envelope(pcm, sr=4000, win=0.1)
    bpm = engine.estimate_bpm(env, w)
    return {"ok": True, "text": f"大约 {bpm} BPM" if bpm else "估不出 BPM",
            "bpm": bpm}


# ---------------------------------------------------------------- 素材库

@register(
    "library",
    "列出素材库：55 个真转场（xfade）、18 个滤镜（含 4 个 LUT）、10 个特效。"
    "不带参数就是清单；带 transition / filter / effect 就套到 refs 指向的片段上。",
    _obj({
        "kind": _prop("string", "transition / filter / effect，不给就只列清单",
                      enum=["transition", "filter", "effect"]),
        "id": _prop("string", "素材 id，比如 wipeleft / cinema / glitch"),
        "refs": _prop("array", "片段 id 或序号；不给就用选中的",
                      items={"type": "string"}),
        "amount": _prop("number", "强度 0-1，滤镜/特效用，默认 1"),
        "duration": _prop("number", "转场时长（秒），默认用素材自带值"),
    }),
)
def _library(doc, args):
    from core import library as lib

    kind = (args.get("kind") or "").strip()
    if not kind:
        return {"ok": True, "text": f"{len(lib.TRANSITIONS)} 个转场 / "
                                    f"{len(lib.FILTERS)} 个滤镜 / "
                                    f"{len(lib.EFFECTS)} 个特效",
                **lib.catalog()}

    if kind not in ("transition", "filter", "effect"):
        return {"ok": False, "error": "kind 只能是 transition / filter / effect"}
    lid = (args.get("id") or "").strip()
    table = {"transition": lib.TRANSITIONS, "filter": lib.FILTERS,
             "effect": lib.EFFECTS}[kind]
    item = next((x for x in table if x["id"] == lid), None)
    if not item:
        return {"ok": False, "error": f"没有这个 {kind}：{lid}",
                "ids": [x["id"] for x in table]}

    refs = args.get("refs") or []
    ids = []
    for r in refs:
        c = _find_clip(doc, r)
        if c:
            ids.append(c["id"])
    if not ids:
        return {"ok": False, "error": "没给 refs（片段 id 或序号）"}

    amt = max(0.0, min(1.0, float(args.get("amount", 1.0))))
    if kind == "transition":
        dur = float(args.get("duration") or item.get("dur") or 0.5)
        props = {"transitionIn": item["id"], "transitionDuration": dur}
    elif kind == "filter":
        props = {"filter": item["id"], "filterAmount": amt}
    else:
        props = {"effect": item["id"], "effectAmount": amt}
    doc.set_props(ids, **props)
    return {"ok": True, "text": f"{item['name']} 套到 {len(ids)} 段上",
            "applied": ids, "props": props}


# ---------------------------------------------------------------- 记忆

@register(
    "manage_memory",
    "记住关于这个用户的长期事实：他是谁、做什么内容、片子怎么剪、素材放哪、常用风格。"
    "action=list 看索引；read 读一条全文；write 写一条（同名覆盖，版本+1）；delete 删掉。"
    "只记跨视频都成立的事，不记这一条片子的临时要求、不记时间线本身有的东西。"
    "name 用主题（如「口癖」「片头」「出片时长」），不要用具体值当名字；"
    "description 一句话说清是什么、什么时候用；body 先写结论，再写 Why（用户原话）和 How to apply。",
    _obj({
        "action": _prop("string", "list / read / write / delete",
                        enum=["list", "read", "write", "delete"]),
        "name": _prop("string", "记忆的名字（主题）"),
        "description": _prop("string", "一句话说明，写进索引的就是这句"),
        "body": _prop("string", "正文：结论 + Why + How to apply"),
    }, required=["action"]),
    aliases=("memory",),
)
def _manage_memory(doc, args):
    from core import memstore
    action = str(args.get("action") or "list").strip().lower()
    name = str(args.get("name") or "").strip()
    if action == "list":
        rows = memstore.visible("")
        return {"ok": True, "count": len(rows),
                "text": "\n".join("- %s — %s" % (x.get("name"), x.get("desc")) for x in rows)
                        or "还没有任何记忆"}
    if action == "read":
        it = memstore.find(name)
        if not it:
            return {"ok": False, "error": "没有这条：%s" % name}
        return {"ok": True, "text": it.get("body") or it.get("desc") or "",
                "description": it.get("desc"), "version": it.get("version")}
    if action == "write":
        if not args.get("description") and not args.get("body"):
            return {"ok": False, "error": "description 和 body 至少给一个"}
        r = memstore.put(name, args.get("description") or "", args.get("body") or "")
        return {"ok": bool(r.get("ok")), "text": ("记下了：%s" % name) if r.get("ok")
                else r.get("error", "没记成"), **r}
    if action == "delete":
        r = memstore.delete(name)
        return {"ok": bool(r.get("ok")), "text": ("删掉了：%s" % name) if r.get("ok")
                else r.get("error", "没这条")}
    return {"ok": False, "error": "不认识的 action：%s" % action}


__all__ = [
    "TOOLS", "ALIASES", "register", "catalog_describe", "resolve_name",
    "tool_names", "call_tool",
]


# ---------------------------------------------------------------- 代码剪辑

@register(
    "film_code",
    "把当前时间线读成一段 film.html 代码：画面是 <video src=\"...#t=入点,出点\" at=秒>，"
    "声音是 <audio>。要按代码改片子就先调这个，改完用 film_apply 提交。",
    _obj(),
    read_only=True,
    aliases=("read_film_code",),
)
def _film_code(doc, args):
    from filmhtml import film_text
    r = film_text(doc, title=doc.name or "RefCut 成片")
    if not r.get("ok"):
        return r
    return {"ok": True, "code": r["code"], "clips": r["clips"],
            "audio": r["audio"], "text_skipped": r["text_skipped"],
            "note": "字幕不在代码里；只改画面和声音"}


@register(
    "film_apply",
    "把改好的 film.html 代码提交回时间线：只替换画面主轨和声音轨，字幕轨保留。"
    "code 必须是完整 HTML；改顺序就改 at，改入出点就改 #t=，改速度就改 speed。",
    _obj({"code": _prop("string", "完整的 film.html 文本")}, required=["code"]),
    aliases=("apply_film_code",),
)
def _film_apply(doc, args):
    from filmhtml import parse_film, apply_to_doc
    code = str(args.get("code") or "")
    if "<video" not in code and "<audio" not in code:
        return {"ok": False, "error": "这不像 film.html：里面没有 video / audio 标签"}
    parsed = parse_film(code)
    r = apply_to_doc(doc, parsed)
    if r.get("ok"):
        r["note"] = "已按代码重排画面和声音；字幕轨没动"
    return r


@register(
    "track_object",
    "在视频里逐帧跟住一个框（模板匹配 + 平滑防抖），返回归一化轨迹点。"
    "给贴纸 / 马赛克 / 跟随裁剪用。box 是起始帧的像素框；一次最多跟 30 秒。",
    _obj({
        "path": _prop("string", "视频文件路径"),
        "x": _prop("number", "起始框左上角 x（像素）"),
        "y": _prop("number", "起始框左上角 y（像素）"),
        "w": _prop("number", "框宽（像素）"),
        "h": _prop("number", "框高（像素）"),
        "t0": _prop("number", "从第几秒开始"),
        "t1": _prop("number", "跟到第几秒"),
    }, required=["path", "x", "y", "w", "h"]),
    read_only=True,
    aliases=("track",),
)
def _track_object(doc, args):
    from core import track
    t0 = float(args.get("t0") or 0)
    t1 = args.get("t1")
    t1 = float(t1) if t1 not in (None, "") else t0 + 3.0
    if t1 - t0 > 30:
        t1 = t0 + 30
    r = track.track_box(args.get("path") or "", (
        float(args.get("x") or 0), float(args.get("y") or 0),
        float(args.get("w") or 0), float(args.get("h") or 0)),
        t0=t0, t1=t1)
    if r.get("ok"):
        r["keyframes"] = track.keyframes(r["points"], 0.0015)
        r["points"] = r["points"][::3]
    return r


# ---------------------------------------------------------------- 素材理解

def _understanding_inputs(doc, args):
    """找素材路径和已转写台词。返回 (path, segments, error)。"""
    args = args or {}
    asset = None
    aid = args.get("assetId")
    if aid:
        asset = doc.asset(aid)
    if asset is None:
        asset = _transcript_asset(doc)
    path = str(args.get("source") or "")
    if not path and asset:
        path = str(asset.get("path") or "")
    if not path:
        path = _source_path(doc, args)
    if not path:
        return "", [], "没有可用素材。先导入视频，或传 source。"
    segs = (asset or {}).get("transcript") or []
    return path, segs, ""


@register(
    "understand_material",
    "让 AI 真正理解一条素材：音视频同一根时间轴上的说话人、对话、情绪、事件、"
    "画面变化，每条判断带时间戳、证据和置信度。长视频按 30 秒窗口分层跑，"
    "再加一层 90 秒纯台词高召回扫描补漏；支持断点续跑。默认覆盖所有含语音的"
    "窗口，返回的 coverage 会明确标出未处理区间。耗时较长，所以立即返回 jobId，"
    "用 understand_status 查进度。",
    _obj({
        "source": _prop("string", "素材路径，默认取工程里已转写的素材"),
        "assetId": _prop("string", "可选，指定素材 id"),
        "tier": _prop("string", "auto=只跑重点窗口（默认）；all=每个窗口都跑"),
        "maxWindows": _prop("integer", "本次最多分析几个窗口，控制花费"),
        "deep": _prop("boolean", "是否对冲突/反转等事件做逐秒复核，默认 true"),
        "link": _prop("boolean", "是否串跨窗口的事件线，默认 true"),
        "recall": _prop("boolean", "是否做高召回补漏扫描，默认 true"),
        "force": _prop("boolean", "忽略缓存，全部重算，默认 false"),
    }),
    aliases=("understand_video", "analyze_material"),
)
def _understand_material(doc, args):
    from core import understanding as U
    path, segs, err = _understanding_inputs(doc, args)
    if err:
        return {"ok": False, "error": err}
    job = U.start_job(
        path, transcript=segs or None,
        tier=str(args.get("tier") or "auto"),
        max_windows=args.get("maxWindows"),
        deep=bool(args.get("deep", True)),
        link=bool(args.get("link", True)),
        recall=bool(args.get("recall", True)),
        force=bool(args.get("force")),
    )
    return {
        "ok": True,
        "jobId": job["id"],
        "windows": "后台分析中",
        "note": ("没有找到转写台词，这次只做画面理解；先调 transcribe 再跑会更准"
                 if not segs else "已开始，用 understand_status 查进度和覆盖率"),
    }


@register(
    "understand_status",
    "查素材理解任务的进度。不传 jobId 就查最近一个。",
    _obj({"jobId": _prop("string", "understand_material 返回的 jobId")}),
    read_only=True,
    aliases=("understanding_status",),
)
def _understand_status(doc, args):
    from core import understanding as U
    jid = str(args.get("jobId") or "")
    job = U.job_status(jid) if jid else U.latest_job()
    if not job:
        return {"ok": False, "error": "还没有理解任务"}
    return {"ok": True, **job}


@register(
    "cancel_understand",
    "取消正在跑的素材理解任务。当前窗口结束后停止，已完成的窗口全部保留，"
    "下次再跑会从断点续上。",
    _obj({"jobId": _prop("string", "understand_material 返回的 jobId")}),
)
def _cancel_understand(doc, args):
    from core import understanding as U
    return U.cancel_job(str(args.get("jobId") or ""))


@register(
    "read_understanding",
    "读素材理解结果。overview=概览与事件线；events=逐条事件带原话和画面证据；"
    "timeline=逐句台词带声纹簇和情绪。可以按时间范围截取。",
    _obj({
        "source": _prop("string", "素材路径，默认取工程素材"),
        "scope": _prop("string", "overview / events / timeline，默认 overview"),
        "from": _prop("number", "起始秒，可选"),
        "to": _prop("number", "结束秒，可选"),
        "limit": _prop("integer", "timeline 最多返回几句，默认 60"),
    }),
    read_only=True,
    aliases=("understanding",),
)
def _read_understanding(doc, args):
    from core import understanding as U
    path, _segs, err = _understanding_inputs(doc, args)
    if err:
        return {"ok": False, "error": err}
    u = U.load(path)
    if not u:
        return {"ok": False,
                "error": "这条素材还没做过理解。先调 understand_material。"}
    scope = str(args.get("scope") or "overview")
    text = U.brief(u, scope,
                   start=args.get("from"), end=args.get("to"),
                   limit=int(args.get("limit") or 60))
    return {"ok": True, "text": text, "scope": scope,
            "events": len(u.get("events") or []),
            "speakers": len(u.get("speakers") or []),
            "coverage": u.get("coverage"),
            "analysisComplete": u.get("analysisComplete"),
            "warning": ("" if u.get("analysisComplete")
                        else "理解结果不完整，事件可能偏少；先补齐未处理区间")}


@register(
    "find_moments",
    "按类型找值得剪的段落：冲突、笑点、反转、情绪爆发、调侃、质疑、回应等。"
    "只返回带证据和置信度的事件，低置信默认过滤。",
    _obj({
        "source": _prop("string", "素材路径，默认取工程素材"),
        "kinds": _prop("array", "事件类型列表，不传就全类型",
                       items={"type": "string"}),
        "minConfidence": _prop("number", "最低置信度，默认 0.5"),
        "limit": _prop("integer", "最多几条，默认 12"),
        "includeRelated": _prop(
            "boolean", "同一实际事件的重复描述是否也返回，默认 false（只返回主事件）"),
    }),
    read_only=True,
    aliases=("find_highlights",),
)
def _find_moments(doc, args):
    from core import understanding as U
    path, _segs, err = _understanding_inputs(doc, args)
    if err:
        return {"ok": False, "error": err}
    u = U.load(path)
    if not u:
        return {"ok": False, "error": "还没有理解结果"}
    kinds = args.get("kinds") or []
    if isinstance(kinds, str):
        kinds = [kinds]
    rows = U.find_moments(u, kinds=kinds,
                          min_conf=float(args.get("minConfidence") or 0.5),
                          limit=int(args.get("limit") or 12),
                          include_related=bool(args.get("includeRelated")))
    return {
        "ok": True,
        "count": len(rows),
        "items": [{
            "id": e["id"], "type": e["type"],
            "start": e["start"], "end": e["end"],
            "summary": e.get("summary"),
            "quotes": e.get("quotes") or [],
            "confidence": e.get("confidence"),
            "eventForm": e.get("eventForm"),
            "emotionType": e.get("emotionType"),
            "emotionIntensity": e.get("emotionIntensity"),
            "personIds": e.get("personIds") or [],
            "groupId": e.get("groupId"),
            "parentEventId": e.get("parentEventId"),
        } for e in rows],
        "note": "时间已对齐原片；可以直接拿 start/end 去切轨",
    }

# ---------------------------------------------------------------- 剪辑决策

@register(
    "plan_edit",
    "根据素材理解结果做剪辑决策：哪些事件留、什么顺序、每段多长、放哪条轨。"
    "只产出结构化方案（带 eventId 证据链），不落时间线。规则层负责时间与预算，"
    "模型只从候选里做取舍，所以时间戳永远来自理解结果，不会编。"
    "方案落盘到理解目录 plans/<planId>.json，之后用 apply_plan 落地。",
    _obj({
        "source": _prop("string", "素材路径，默认取工程素材"),
        "assetId": _prop("string", "可选，指定素材 id"),
        "targetSeconds": _prop("number", "目标成片时长（秒）。留空或 0 = 不预设，"
                                         "由素材里真正有分量的内容自动定"),
        "style": _prop("string", "variety / talk / punchy / calm，默认 variety"),
        "extra": _prop("string", "用户额外要求，例如「开头三秒就要有冲突」"),
        "useLlm": _prop("boolean", "是否让模型做取舍，默认 true；关掉走纯规则"),
    }),
    aliases=("decide_edit", "make_edit_plan"),
)
def _plan_edit(doc, args):
    from core import decide
    args = args or {}
    path, _segs, err = _understanding_inputs(doc, args)
    if err:
        return {"ok": False, "error": err}
    r = decide.build(
        path,
        target=args.get("targetSeconds") or 0.0,
        style=args.get("style") or "variety",
        extra=args.get("extra") or "",
        use_llm=bool(args.get("useLlm", True)),
    )
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error") or "剪辑方案生成失败",
                "invalidEvents": r.get("invalidEvents") or []}
    p = r["plan"]
    rows = [{
        "segmentId": s["segmentId"],
        "eventId": s["eventId"],
        "role": s.get("role"),
        "reason": s.get("reason"),
        "sourceStart": s["sourceStart"],
        "sourceEnd": s["sourceEnd"],
        "timelineStart": s["timelineStart"],
        "importance": s.get("importance"),
        "confidence": s.get("confidence"),
        "quotes": (s.get("evidence") or {}).get("quotes") or [],
    } for s in p["segments"]]
    return {
        "ok": True,
        "planId": p["planId"],
        "engine": p.get("engine"),
        "summary": p["summary"],
        "segments": rows,
        "warnings": p.get("warnings") or [],
        "coverageLimited": bool(p.get("coverageLimited")),
        "coverage": p.get("coverage"),
        "cut": p.get("cut") or [],
        "json": r.get("json"),
        "note": "方案只描述要剪什么；apply_plan 才动时间线。",
    }


@register(
    "apply_plan",
    "把剪辑方案落到真实多轨时间线：V1 主轨片段 + V2 AI 推拉 + 花字轨 + 每段可追溯标记。"
    "整次应用合并成一步撤销；重复应用同一方案会跳过，overwrite=true 才替换。",
    _obj({
        "source": _prop("string", "素材路径，默认取工程素材"),
        "assetId": _prop("string", "可选，指定素材 id"),
        "planId": _prop("string", "方案 id，不传就用这条素材最近一次方案"),
        "overwrite": _prop("boolean", "允许替换上一版 AI 方案，默认 false"),
    }),
    aliases=("apply_edit_plan",),
)
def _apply_plan(doc, args):
    from core import decide, decide_apply
    args = args or {}
    path, _segs, err = _understanding_inputs(doc, args)
    if err:
        return {"ok": False, "error": err}
    plan = decide.load(str(args.get("planId") or ""), path)
    if not plan:
        return {"ok": False, "error": "找不到方案，先调 plan_edit 生成"}
    r = decide_apply.apply(doc, plan, overwrite=bool(args.get("overwrite")))
    if r.get("ok"):
        r["note"] = ("已落到时间线，可直接预览/导出；撤销一次即可整回退。"
                     if not r.get("alreadyApplied") else r.get("message"))
    return r
