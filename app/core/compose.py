#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
合成内核（唯一口径）
====================

预览和导出都必须从这里取值：

    layers_at(doc, t)     这一刻有哪些图层、谁盖谁、各自摆在画面哪里
    text_box(doc, clip)   一条文字按锚点算出来的位置和字号
    audio_plan(doc)       每条声音从哪一秒开始、多大声、怎么淡
    kf_value(...)         关键帧插值

以前预览自己算一套（CSS padding / object-fit），导出自己算一套（pad 像素），
两边对不上：字幕高度差 20 多像素、第二层视频预览里根本不出现。
现在两边都调这里，规则只写一遍。

几何规则（和原来的 render._scale_box 完全一致，老工程导出逐像素不变）：

    缩放后的框 = (画布宽 × scale, 画布高 × scale)，取偶数
    位置       = (画布宽 - 框宽) × x, (画布高 - 框高) × y
    素材在框里按 contain 摆，多出来的地方是透明
"""

from __future__ import annotations

import math
from pathlib import Path

from core.doc import clip_duration


# 文字预设。导出（.ass）和预览（CSS）都读这一份，字号 / 边距只有一个来源。
STYLES = {
    # 字幕：贴底、白字、细描边
    "subtitle": dict(font_scale=0.048, bold=0, outline=2, margin_v=80,
                     primary="&H00FFFFFF", outline_c="&H00000000", shadow=0),
    "caption":  dict(font_scale=0.048, bold=0, outline=2, margin_v=80,
                     primary="&H00FFFFFF", outline_c="&H00000000", shadow=0),
    # 钩子：超大、粗体、厚描边，压在画面中下
    "hook":     dict(font_scale=0.145, bold=-1, outline=9, margin_v=260,
                     primary="&H00FFFFFF", outline_c="&H00000000", shadow=2),
    # 标题：大号，压在顶部
    "title":    dict(font_scale=0.085, bold=-1, outline=6, margin_v=280,
                     primary="&H00FFFFFF", outline_c="&H00000000", shadow=1),
    # 高亮：琥珀色（和界面主色一致），中等大小
    "highlight": dict(font_scale=0.085, bold=-1, outline=5, margin_v=140,
                      primary="&H003DA3E8", outline_c="&H00000000", shadow=1),
    # 说明条：小字，左上角
    "note":     dict(font_scale=0.040, bold=0, outline=2, margin_v=0,
                     primary="&H00E0E0E0", outline_c="&H00000000", shadow=0),
    # 花字：比字幕大、加粗、抬高，避免和底部逐句字幕叠在一起。
    # 以前 style=huazi 不在表里，build_ass 会退回 subtitle，等于两条一样的
    # 字压在同一位置；第 113 轮补上真正的花字样式。
    "huazi":    dict(font_scale=0.075, bold=-1, outline=5, margin_v=300,
                     primary="&H0000D7FF", outline_c="&H00000000", shadow=1),
}

KEYFRAME_PROPS = ("x", "y", "scale", "rotate", "opacity", "volume")
EASINGS = ("linear", "in", "out", "inout", "back", "hold")

# 音频增益上限。预览（WebAudio）和导出（ffmpeg volume）都按这一个数收口，
# 以前预览卡在 1.0、导出能到 4.0，同一段素材两边听感不一样。
GAIN_MAX = 4.0
# 限幅器天花板：0.97 ≈ -0.26 dBFS，留一点余量给 AAC 编码。
GAIN_LIMIT = 0.97

# 预览能真实表现的转场家族。前端按 family 做 CSS 合成；
# 不在表里的转场必须在界面上明确提示「仅导出生效」，不允许静默当硬切。
TRANSITION_FAMILIES = {
    "cut": "cut",
    # 实测 ffmpeg xfade：fade / fadefast / fadeslow 都是直接交叉淡化，
    # 不是过黑场；真正过黑 / 过白的是 fadeblack / fadewhite。
    "fade": "dissolve", "dissolve": "dissolve",
    "fadefast": "dissolve", "fadeslow": "dissolve",
    "fadegrays": "fade",
    "fadewhite": "flash", "fadeblack": "flash",
    "hblur": "blur",
    "slideleft": "slide", "slideright": "slide",
    "slideup": "slide", "slidedown": "slide",
    "squeezeh": "squeeze", "squeezev": "squeeze",
    "wipeleft": "wipe", "wiperight": "wipe", "wipeup": "wipe",
    "wipedown": "wipe", "wipetl": "wipe", "wipetr": "wipe",
    "wipebl": "wipe", "wipebr": "wipe",
    "smoothleft": "smooth", "smoothright": "smooth",
    "smoothup": "smooth", "smoothdown": "smooth",
    "coverleft": "cover", "coverright": "cover",
    "coverup": "cover", "coverdown": "cover",
    "revealleft": "reveal", "revealright": "reveal",
    "revealup": "reveal", "revealdown": "reveal",
    "circleopen": "circle", "circleclose": "circle",
    "circlecrop": "circle", "radial": "circle",
    "rectcrop": "rect",
    "vertopen": "split", "vertclose": "split",
    "horzopen": "split", "horzclose": "split",
    "diagtl": "diag", "diagtr": "diag",
    "diagbl": "diag", "diagbr": "diag",
    "zoomin": "zoom", "distance": "zoom",
}
# 这五个转场需要逐像素/逐条带合成，浏览器预览没有等价实现。
TRANSITION_PREVIEW_MISSING = {
    "pixelize", "hlslice", "hrslice", "vuslice", "vdslice",
}


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _ease(name, u):
    """0..1 的进度 → 0..1 的曲线值。back 会过冲一点再回来。"""
    u = max(0.0, min(1.0, u))
    name = str(name or "linear").lower()
    if name == "hold":
        return 0.0
    if name == "in":
        return u * u
    if name == "out":
        return 1 - (1 - u) * (1 - u)
    if name == "inout":
        return u * u * (3 - 2 * u)
    if name == "back":
        c = 1.70158
        return 1 + (c + 1) * (u - 1) ** 3 + c * (u - 1) ** 2
    return u


def kf_list(clip, prop):
    """取一条属性的关键帧，滤掉坏数据，按时间排好。"""
    raw = (clip or {}).get("kf") or {}
    items = raw.get(prop) if isinstance(raw, dict) else None
    if not items:
        return []
    out = []
    for k in items:
        if not isinstance(k, dict):
            continue
        out.append({"t": max(0.0, _f(k.get("t"))),
                    "v": _f(k.get("v"), 0.0),
                    "e": str(k.get("e") or "linear").lower()})
    out.sort(key=lambda k: k["t"])
    return out


def kf_value(clip, prop, local_t, default=None):
    """片段内部第 local_t 秒这条属性的值。没有关键帧就返回 default。"""
    keys = kf_list(clip, prop)
    if not keys:
        return _f((clip or {}).get(prop), _f(default, 0.0))
    if default is None:
        default = (clip or {}).get(prop)
    t = max(0.0, _f(local_t))
    if t <= keys[0]["t"]:
        return keys[0]["v"]
    if t >= keys[-1]["t"]:
        return keys[-1]["v"]
    for a, b in zip(keys, keys[1:]):
        if a["t"] <= t <= b["t"]:
            span = b["t"] - a["t"]
            u = 1.0 if span <= 1e-9 else (t - a["t"]) / span
            return a["v"] + (b["v"] - a["v"]) * _ease(a.get("e"), u)
    return keys[-1]["v"]


def has_kf(clip, props=KEYFRAME_PROPS):
    return any(kf_list(clip, p) for p in props)


def has_visual_kf(clip):
    """画面类关键帧（不含音量）。音量关键帧只影响声音，不需要烘画面。"""
    return any(kf_list(clip, p) for p in ("x", "y", "scale", "rotate", "opacity"))


# ---------------------------------------------------------------- 转场

def transition_meta(doc, clip):
    """一条片段入场转场的「事实」：类型、有效时长、前一条、预览能力。

    导出与预览都读这里。时长夹取规则以前只写在 render.build_filter 里，
    预览拿不到，于是同一段转场两边长度不一样。
    """
    from core import library

    cid = clip.get("id")
    tid = str(clip.get("transitionIn") or "cut").lower()
    info = library.transition_of(tid)
    xfade = info.get("xfade")
    out = {
        "active": False, "type": tid, "xfade": xfade, "name": info.get("name") or "",
        "duration": 0.0, "prevId": "", "start": float(clip.get("start") or 0.0),
        "family": TRANSITION_FAMILIES.get(xfade or "cut", "cut"),
        "preview": True, "reason": "",
    }
    if not xfade or tid == "cut":
        out["reason"] = "cut"
        return out
    if clip.get("page"):
        out["reason"] = "page"
        return out
    prev = None
    for c in doc.clips_on(clip.get("track")):
        if c.get("id") == cid:
            break
        prev = c
    if prev is None:
        out["reason"] = "first"
        return out
    gap = float(clip.get("start") or 0.0) - (
        float(prev.get("start") or 0.0) + clip_duration(prev))
    if abs(gap) > 0.02:
        out["reason"] = "gap"
        return out
    raw = _f(clip.get("transitionDuration")) or _f(info.get("dur"), 0.5)
    dur = min(raw, max(0.06, clip_duration(clip) * 0.4),
              max(0.06, clip_duration(prev) * 0.4))
    if dur <= 0.05:
        out["reason"] = "too-short"
        return out
    out.update({
        "active": True,
        "duration": round(dur, 3),
        "prevId": prev.get("id") or "",
        "start": round(float(clip.get("start") or 0.0) - dur, 3),
        "reason": "",
    })
    if (xfade in TRANSITION_PREVIEW_MISSING) or (xfade not in TRANSITION_FAMILIES):
        out["preview"] = False
        out["family"] = "unsupported"
    return out


def transition_at(doc, t):
    """第 t 秒正在进行的转场：[{track, a, b, meta, u}]，u 是 0..1 进度。"""
    out = []
    t = max(0.0, _f(t))
    for tr in doc.tracks:
        if tr.get("kind") != "video" or tr.get("hidden"):
            continue
        for c in doc.clips_on(tr["id"]):
            meta = transition_meta(doc, c)
            if not meta["active"]:
                continue
            if not (meta["start"] <= t < float(c.get("start") or 0.0)):
                continue
            a = doc.clip(meta["prevId"])
            if not a:
                continue
            u = (t - meta["start"]) / max(1e-6, meta["duration"])
            out.append({"track": tr["id"], "a": a, "b": c,
                        "meta": meta, "u": max(0.0, min(1.0, u))})
    return out


# ---------------------------------------------------------------- 几何

def frame_size(doc):
    return (int(doc.width or 1920) // 2 * 2,
            int(doc.height or 1080) // 2 * 2)


def scale_box(doc, clip, local_t=0.0):
    """缩放后的框，和 render._scale_box 同一套取整。"""
    W, H = frame_size(doc)
    s = max(0.05, kf_value(clip, "scale", local_t, 1.0))
    w = max(2, int(W * s) // 2 * 2)
    h = max(2, int(H * s) // 2 * 2)
    return w, h


def _val(clip, prop, local_t, default, allow_kf=True):
    if allow_kf:
        return kf_value(clip, prop, local_t, default)
    return _f(clip.get(prop), _f(default, 0.0))


def layer_rect(doc, clip, local_t=None, allow_kf=True):
    """片段在画布里的位置。local_t 为 None 时用片段起点（静态值）。

    allow_kf=False 时只吃静态字段。导出用的就是这一路：视频轨的几何
    在 ffmpeg 里是常量表达式，预览必须按同一套数摆，否则两边对不上。
    图片和文字才进关键帧（图片会逐帧烘成透明视频）。
    """
    if local_t is None:
        local_t = 0.0
    W, H = frame_size(doc)
    if allow_kf:
        w, h = scale_box(doc, clip, local_t)
    else:
        s = max(0.05, _f(clip.get("scale"), 1.0))
        w = max(2, int(W * s) // 2 * 2)
        h = max(2, int(H * s) // 2 * 2)
    px = max(0.0, min(1.0, _val(clip, "x", local_t, 0.5, allow_kf)))
    py = max(0.0, min(1.0, _val(clip, "y", local_t, 0.5, allow_kf)))
    return {
        "x": int((W - w) * px),
        "y": int((H - h) * py),
        "w": w,
        "h": h,
        "opacity": max(0.0, min(1.0, _val(clip, "opacity", local_t, 1.0, allow_kf))),
        "rotate": _val(clip, "rotate", local_t, 0.0, allow_kf),
    }


def track_index(doc, track_id):
    for i, t in enumerate(doc.tracks):
        if t.get("id") == track_id:
            return i
    return len(doc.tracks)


def _asset_kind(doc, clip):
    a = doc.assets.get(clip.get("assetId") or "") or {}
    return a.get("kind") or ("text" if clip.get("text") else "video")


def layers_at(doc, t):
    """时间线第 t 秒的完整图层栈（底层在前，上层在后）。

    只算「看得见」的：隐藏轨跳过；文字条只要有字就出。
    图片 / 视频的顺序按轨道在 tracks 里的顺序（V1 最底）。
    """
    out = []
    t = max(0.0, _f(t))
    for tr in doc.tracks:
        kind = tr.get("kind")
        if kind not in ("video", "text") or tr.get("hidden"):
            continue
        for c in doc.clips_on(tr["id"]):
            dur = clip_duration(c)
            meta = transition_meta(doc, c) if kind == "video" else None
            normal = c["start"] <= t + 1e-6 and t < c["start"] + dur
            # 转场提前量：B 在正式入点之前就被 xfade 拉进来，
            # 预览也要在这段窗口里显示 B，否则转场只剩硬切。
            pre = bool(meta and meta["active"]
                       and meta["start"] <= t < float(c["start"]))
            if not (normal or pre):
                continue
            local = t - c["start"]
            akind = _asset_kind(doc, c)
            if kind == "text" or c.get("text"):
                layer = {
                    "type": "text",
                    "clipId": c["id"],
                    "track": tr["id"],
                    "z": track_index(doc, tr["id"]),
                    "start": c["start"],
                    "duration": dur,
                    "local": round(local, 3),
                    "text": c.get("text") or "",
                    "box": text_box(doc, c),
                }
            elif akind == "image":
                rect = layer_rect(doc, c, local)
                layer = {
                    "type": "image",
                    "clipId": c["id"],
                    "track": tr["id"],
                    "z": track_index(doc, tr["id"]),
                    "start": c["start"],
                    "duration": dur,
                    "local": round(local, 3),
                    "assetId": c.get("assetId"),
                    "src": c.get("assetPath") or (doc.assets.get(c.get("assetId") or "") or {}).get("path"),
                    **rect,
                }
            else:
                rect = layer_rect(doc, c, local)
                speed = max(0.05, _f(c.get("speed"), 1.0))
                layer = {
                    "type": "video",
                    "clipId": c["id"],
                    "track": tr["id"],
                    "z": track_index(doc, tr["id"]),
                    "start": c["start"],
                    "duration": dur,
                    "local": round(local, 3),
                    "assetId": c.get("assetId"),
                    "srcStart": c["srcStart"],
                    "speed": speed,
                    "srcTime": round(c["srcStart"] + local * speed, 3),
                    "volume": max(0.0, _f(c.get("volume"), 1.0)) * max(0.0, _f(tr.get("volume"), 1.0)),
                    "muted": bool(tr.get("muted") or c.get("muted")),
                    "transitionIn": c.get("transitionIn") or "cut",
                    "transitionDuration": _f(c.get("transitionDuration")),
                    "filter": c.get("filter") or "none",
                    "filterAmount": _f(c.get("filterAmount"), 1.0),
                    "effect": c.get("effect") or "none",
                    "effectAmount": _f(c.get("effectAmount"), 1.0),
                    **rect,
                }
                if pre:
                    # 负的 local 表示「入点之前」；srcTime 夹回 0，
                    # 和导出 tpad 冻首帧的行为一致。
                    layer["srcTime"] = round(max(0.0, c["srcStart"] + local * speed), 3)
                    layer["pre"] = True
                    layer["transition"] = meta
            out.append(layer)
    out.sort(key=lambda x: (x["z"], 0 if x["type"] == "video" else 1))
    return out


def text_box(doc, clip):
    """文字条的位置：和 .ass 的 Alignment / MarginV 同一套数。

    预览拿它算 CSS 的 padding，导出拿它写 MarginV，两边不会差一截。
    """
    H = int(doc.height or 1080)
    W = int(doc.width or 1920)
    style = str(clip.get("style") or ("subtitle" if clip.get("text") else ""))
    base = STYLES.get(style) or STYLES["subtitle"]
    align = int(_f(clip.get("align"), 2) or 2)
    align = max(1, min(9, align))
    margin_v = int(base["margin_v"])
    size = int(_f(clip.get("fontSize"), 0) or max(20, int(H * base["font_scale"])))
    col = (align - 1) % 3
    # ASS 小键盘是 1–3 贴底、4–6 居中、7–9 贴顶；
    # 换算成行号时 2 才是底，别按 (align-1)//3 直接当行号用。
    row = 2 - (align - 1) // 3
    return {
        "style": style if style in STYLES else "subtitle",
        "align": align,
        "row": row,          # 0 上 / 1 中 / 2 下
        "col": col,          # 0 左 / 1 中 / 2 右
        "marginV": margin_v,
        "fontSize": size,
        "padTop": margin_v if row == 0 else 0,
        "padBottom": margin_v if row == 2 else 0,
        "canvas": [W, H],
    }


def anchor_xy(doc, clip):
    """给 slide 之类的位移用：文字锚点落在画布哪儿（像素）。"""
    box = text_box(doc, clip)
    W, H = box["canvas"]
    x = {0: int(W * 0.08), 1: int(W / 2), 2: int(W * 0.92)}[box["col"]]
    if box["row"] == 0:
        y = int(box["marginV"])
    elif box["row"] == 1:
        y = int(H / 2)
    else:
        y = int(H - box["marginV"])
    return x, y


# ---------------------------------------------------------------- 音频

def audio_plan(doc):
    """所有该出声的片段，按开始时间排。

    导出拿它拼 filter_complex，预览拿它分配 <audio> / 视频元素的音量。
    视频轨自带的声音和独立音频轨走同一张表，不再各算各的。
    """
    out = []
    for tr in doc.tracks:
        if tr.get("kind") not in ("video", "audio") or tr.get("muted"):
            continue
        for c in doc.clips_on(tr["id"]):
            a = doc.assets.get(c.get("assetId") or "") or {}
            if not a or not a.get("path"):
                continue
            if a.get("hasAudio") is False:
                continue
            if a.get("kind") == "image" or c.get("muted"):
                continue
            dur = clip_duration(c)
            gain = max(0.0, _f(c.get("volume"), 1.0)) * max(0.0, _f(tr.get("volume"), 1.0))
            out.append({
                "clipId": c["id"],
                "track": tr["id"],
                "trackKind": tr.get("kind"),
                "assetId": c.get("assetId"),
                "path": a.get("path"),
                "start": round(c["start"], 3),
                "duration": dur,
                "srcStart": c["srcStart"],
                "srcEnd": c["srcEnd"],
                "speed": max(0.05, _f(c.get("speed"), 1.0)),
                "gain": round(min(GAIN_MAX, gain), 4),
                # 关键帧音量要用「轨道音量」单独乘，不能复用已经乘过的 gain
                "trackVolume": round(max(0.0, _f(tr.get("volume"), 1.0)), 4),
                "kf": c.get("kf") or {},
                "fadeIn": max(0.0, _f(c.get("fadeIn"))),
                "fadeOut": max(0.0, _f(c.get("fadeOut"))),
            })
    out.sort(key=lambda x: (x["start"], x["track"]))
    return out


def gain_at(doc, clip, local_t):
    """某一刻这条声音实际的增益（含音量关键帧 + 淡入淡出）。"""
    dur = max(0.001, clip_duration(clip))
    g = max(0.0, kf_value(clip, "volume", local_t, 1.0))
    tr = doc.track(clip.get("track")) or {}
    g *= max(0.0, _f(tr.get("volume"), 1.0))
    fi = max(0.0, _f(clip.get("fadeIn")))
    fo = max(0.0, _f(clip.get("fadeOut")))
    if fi > 0 and local_t < fi:
        g *= max(0.0, local_t / min(fi, dur / 3 or fi))
    if fo > 0 and local_t > dur - fo:
        g *= max(0.0, (dur - local_t) / min(fo, dur / 3 or fo))
    return max(0.0, min(GAIN_MAX, g))


# ---------------------------------------------------------------- 给界面

def snapshot(doc, t):
    """预览要的一份 JSON：画布尺寸 + 这一刻的图层 + 音量。"""
    W, H = frame_size(doc)
    layers = layers_at(doc, t)
    for ly in layers:
        if ly["type"] == "text":
            continue
        src = doc.assets.get(ly.get("assetId") or "") or {}
        ly["name"] = src.get("name") or ""
        ly["assetKind"] = src.get("kind") or "video"
    return {"t": round(max(0.0, _f(t)), 3), "width": W, "height": H,
            "duration": doc.duration(), "layers": layers}


def plan(doc):
    """给界面的一份完整计划：每条片段的静态参数 + 关键帧 + 文字框。

    界面按这份计划做插值和摆放；数字（画布、边距、字号）全从这里来，
    所以改一个预设不会出现「预览改了导出没改」。
    """
    W, H = frame_size(doc)
    tracks = []
    for i, t in enumerate(doc.tracks):
        tracks.append({"id": t["id"], "kind": t.get("kind"), "index": i,
                       "hidden": bool(t.get("hidden")),
                       "muted": bool(t.get("muted")),
                       "volume": _f(t.get("volume"), 1.0)})
    clips = []
    for c in doc.clips:
        a = doc.assets.get(c.get("assetId") or "") or {}
        tr = doc.track(c.get("track")) or {}
        typ = "text" if (c.get("text") or tr.get("kind") == "text") else \
            ("image" if a.get("kind") == "image" else "video")
        item = {
            "id": c["id"], "track": c.get("track"), "type": typ,
            "start": c["start"], "duration": clip_duration(c),
            "assetId": c.get("assetId") or "", "assetPath": a.get("path") or "",
            "scale": _f(c.get("scale"), 1.0), "x": _f(c.get("x"), 0.5),
            "y": _f(c.get("y"), 0.5), "opacity": _f(c.get("opacity"), 1.0),
            "rotate": _f(c.get("rotate"), 0.0),
            "volume": _f(c.get("volume"), 1.0),
            "speed": max(0.05, _f(c.get("speed"), 1.0)),
            "fadeIn": _f(c.get("fadeIn")), "fadeOut": _f(c.get("fadeOut")),
            "muted": bool(c.get("muted")),
            "hasAudio": bool(a.get("path")) and a.get("hasAudio") is not False
                        and a.get("kind") != "image",
            "text": c.get("text") or "",
            "style": c.get("style") or ("subtitle" if c.get("text") else ""),
            "align": int(_f(c.get("align"), 2) or 2),
            "anim": c.get("anim") or "none",
            "kf": c.get("kf") or {},
            # 转场：有效时长、前一条、预览能不能表现，全在这里。
            "transition": transition_meta(doc, c),
            "visualKf": has_visual_kf(c),
        }
        if typ == "text":
            item["box"] = text_box(doc, c)
        clips.append(item)
    return {"ok": True, "width": W, "height": H, "fps": doc.fps,
            "duration": doc.duration(), "revision": doc.revision,
            "tracks": tracks, "clips": clips,
            "gainMax": GAIN_MAX, "gainLimit": GAIN_LIMIT,
            "transitionMissing": sorted(TRANSITION_PREVIEW_MISSING),
            "styles": {k: {"marginV": v["margin_v"], "fontScale": v["font_scale"]}
                       for k, v in STYLES.items()}}


# ---------------------------------------------------------------- 动态层烘焙

def bake_image_clip(doc, clip, out_path, fps=30, progress=None):
    """把一条有关键帧 / 旋转的图片片段烘成带透明通道的视频。

    为什么要烘：ffmpeg 的 scale 滤镜不接受时间表达式，位移和透明度能写
    表达式、缩放和旋转不行。图片本来就要逐帧画，干脆用 PIL 按关键帧画好，
    再当普通视频叠上去——预览和导出用的是同一份插值函数。
    """
    from PIL import Image

    src = doc.assets.get(clip.get("assetId") or "") or {}
    path = src.get("path")
    if not path or not Path(path).exists():
        return ""
    W, H = frame_size(doc)
    dur = max(0.04, clip_duration(clip))
    fps = max(1, int(round(fps or doc.fps or 30)))
    n = max(2, int(math.ceil(dur * fps)) + 1)
    work = Path(out_path).with_suffix("")
    work.mkdir(parents=True, exist_ok=True)
    base = Image.open(path).convert("RGBA")

    for i in range(n):
        lt = min(dur, i / fps)
        rect = layer_rect(doc, clip, lt)
        cw, ch = rect["w"], rect["h"]
        # 和导出同一个 contain：先缩进 cw×ch 的框，居中
        k = min(cw / base.width, ch / base.height)
        iw, ih = max(1, int(base.width * k)), max(1, int(base.height * k))
        img = base.resize((iw, ih), Image.LANCZOS)
        if abs(rect["rotate"]) > 0.01:
            img = img.rotate(-rect["rotate"], resample=Image.BICUBIC, expand=True)
        alpha = rect["opacity"]
        if alpha < 0.999:
            a = img.getchannel("A").point(lambda v: int(v * alpha))
            img.putalpha(a)
        frame = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        cx = rect["x"] + cw // 2
        cy = rect["y"] + ch // 2
        frame.alpha_composite(img, (cx - img.width // 2, cy - img.height // 2))
        frame.save(work / f"f{i:05d}.png")
        if progress and i % 30 == 0:
            progress(f"烘焙动效层 {i}/{n}")
    return str(work)


def frames_to_mov(frames_dir, out_path, fps=30):
    """PNG 序列 → qtrle 带 alpha 的 mov。"""
    import subprocess
    import sys

    import engine

    frames_dir = Path(frames_dir)
    cmd = [engine.FFMPEG, "-y", "-v", "error",
           "-framerate", f"{max(1, int(round(fps)))}",
           "-i", str(frames_dir / "f%05d.png"),
           "-c:v", "qtrle", "-pix_fmt", "argb", str(out_path)]
    flags = 0x08000000 if sys.platform == "win32" else 0
    subprocess.run(cmd, capture_output=True, creationflags=flags)
    return str(out_path) if Path(out_path).exists() else ""


def bake_video_clip(doc, clip, out_path, fps=30, progress=None):
    """把带关键帧 / 旋转的视频片段逐帧画成带 alpha 的透明视频。

    为什么不在 ffmpeg 滤镜里直接写表达式：
      - scale 能在 eval=frame 下变尺寸，但下游 rotate/overlay 不接受
        尺寸每帧变化，滤镜图会报 "Frame size changed"；
      - 旋转中心、位置关键帧、透明度三条曲线要同时成立，表达式拼起来
        很容易和 compose.layer_rect 走偏。
    逐帧用同一份 layer_rect 画，预览和导出才是同一条曲线。
    """
    import subprocess
    import sys

    import engine
    from PIL import Image

    src = doc.assets.get(clip.get("assetId") or "") or {}
    path = src.get("path")
    if not path or not Path(path).exists():
        return ""
    W, H = frame_size(doc)
    dur = max(0.04, clip_duration(clip))
    fps = max(1, int(round(fps or doc.fps or 30)))
    n = max(1, int(round(dur * fps)))
    speed = max(0.05, _f(clip.get("speed"), 1.0))
    work = Path(out_path).with_suffix("")
    if work.exists():
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    raw = work / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    cmd = [engine.FFMPEG, "-y", "-v", "error",
           "-ss", f"{float(clip['srcStart']):.3f}",
           "-t", f"{max(0.04, float(clip['srcEnd']) - float(clip['srcStart'])):.3f}",
           "-i", str(path),
           # 抽帧先按画布上限缩一遍：4K 原片逐帧 PNG 会把临时盘吃满，
           # 后面还要按 frame 的 w/h 再缩，这里先降一次没有画质损失。
           "-vf", (f"setpts=(PTS-STARTPTS)/{speed:g},fps={fps},"
                   f"scale=w='min(iw,{W})':h='min(ih,{H})':"
                   f"force_original_aspect_ratio=decrease"),
           "-q:v", "2", "-start_number", "0", str(raw / "f%05d.jpg")]
    flags = 0x08000000 if sys.platform == "win32" else 0
    subprocess.run(cmd, capture_output=True, creationflags=flags)
    paths = sorted(raw.glob("f*.jpg"))
    if not paths:
        return ""
    for i in range(n):
        lt = min(dur, i / fps)
        rect = layer_rect(doc, clip, lt)
        base = Image.open(paths[min(i, len(paths) - 1)]).convert("RGBA")
        cw, ch = rect["w"], rect["h"]
        k = min(cw / base.width, ch / base.height)
        iw, ih = max(1, int(base.width * k)), max(1, int(base.height * k))
        img = base.resize((iw, ih), Image.LANCZOS)
        if abs(rect["rotate"]) > 0.01:
            img = img.rotate(-rect["rotate"], resample=Image.BICUBIC, expand=True)
        alpha = rect["opacity"]
        if alpha < 0.999:
            a = img.getchannel("A").point(lambda v: int(v * alpha))
            img.putalpha(a)
        frame = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        cx = rect["x"] + cw // 2
        cy = rect["y"] + ch // 2
        frame.alpha_composite(img, (cx - img.width // 2, cy - img.height // 2))
        frame.save(work / f"f{i:05d}.png", compress_level=1)
        if progress and i and i % 60 == 0:
            progress(f"烘焙视频动效 {i}/{n}")
    return str(work)


def needs_bake(doc, clip):
    """这条片段要不要逐帧烘。

    图片和视频只要带画面关键帧或旋转就得烘：
      - 图片本来就要逐帧画；
      - 视频的 scale 在 ffmpeg 里变尺寸会打断下游滤镜，
        旋转中心 / 位置关键帧也没法用一条 overlay 表达式同时成立。
    普通图片、普通视频还走老的快路径。
    """
    a = doc.assets.get(clip.get("assetId") or "") or {}
    kind = a.get("kind")
    if kind == "image":
        return bool(has_kf(clip)) or abs(_f(clip.get("rotate"))) > 0.01
    if kind == "video":
        return bool(has_visual_kf(clip)) or abs(_f(clip.get("rotate"))) > 0.01
    return False


def bake_layers(doc, fps=None, progress=None, cache_dir=None):
    """把所有需要烘的图片片段烘好，返回 {clipId: mov 路径}。

    结果按「片段内容 + 画布 + 帧率」缓存，同一份工程反复导出不会重复烘。
    """
    import hashlib
    import json
    import tempfile

    fps = max(1, int(round(fps or doc.fps or 30)))
    W, H = frame_size(doc)
    root = Path(cache_dir or (Path(tempfile.gettempdir()) / "refcut-layers"))
    root.mkdir(parents=True, exist_ok=True)
    out = {}
    for c in doc.clips:
        if not needs_bake(doc, c):
            continue
        a = doc.assets.get(c.get("assetId") or "") or {}
        sig = json.dumps({"c": c, "a": a.get("path"), "W": W, "H": H, "fps": fps},
                         ensure_ascii=False, sort_keys=True)
        key = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
        mov = root / f"{key}.mov"
        if not mov.exists():
            a_kind = (doc.assets.get(c.get("assetId") or "") or {}).get("kind")
            if a_kind == "video":
                frames = bake_video_clip(doc, c, root / key, fps=fps,
                                         progress=progress)
            else:
                frames = bake_image_clip(doc, c, root / key, fps=fps,
                                         progress=progress)
            if not frames:
                continue
            made = frames_to_mov(frames, mov, fps=fps)
            if not made:
                continue
            # 中间帧只是烘 mov 的原料，mov 进缓存后立刻清掉，
            # 否则一条 3 分钟的动效片段能留下上千张全画布 PNG。
            import shutil
            shutil.rmtree(frames, ignore_errors=True)
        out[c["id"]] = str(mov)
    return out
