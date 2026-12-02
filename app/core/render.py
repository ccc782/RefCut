#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
渲染层（内核）
==============

把工程文档渲染成 mp4：多视频轨叠加、多音频轨混音、文本轨烧进画面。
保持原分辨率、原宽高比，不放大不裁切。

    render(doc, out, ...)      正式导出
    preview(doc, out, ...)     低清快速预览
    export_frame(doc, t, out)  抽某一刻的画面

视频合成：先铺一层黑底，再把每段按它的开始时间叠上去（enable 窗口），
上层的轨道盖在下层上面。音频：每段裁剪 → 调音量 → 按开始时间延迟 → 混音。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine  # noqa: E402
from core.doc import Doc, clip_duration  # noqa: E402
from core import compose  # noqa: E402

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# pad 用的透明底（拼接/交叉时黑边不参与叠加）
PAD_ALPHA = "0x00000000"
# libass Fontsize → CSS px 的换算系数（微软雅黑实测）
ASS_PX = 1.28
FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


# ---------------------------------------------------------------- 工具

def _esc_filter_path(path):
    """ffmpeg 滤镜里的路径转义（Windows 的 C:\\ 要写成 C\\:/）。"""
    p = str(path).replace("\\", "/")
    p = p.replace(":", "\\:")
    p = p.replace("'", "\\'")
    return p


def _atempo(speed):
    """0.05~10 倍速拆成若干个 0.5~2.0 的 atempo。"""
    speed = max(0.05, float(speed))
    parts = []
    while speed > 2.0:
        parts.append(2.0)
        speed /= 2.0
    while speed < 0.5:
        parts.append(0.5)
        speed /= 0.5
    parts.append(round(speed, 4))
    return ",".join(f"atempo={p:g}" for p in parts)


def _kf_ease_expr(name, u):
    """把 compose 那几条缓动写成 ffmpeg 表达式。"""
    n = str(name or "linear").lower()
    if n == "hold":
        return "0"
    if n == "in":
        return f"({u})*({u})"
    if n == "out":
        return f"(1-(1-{u})*(1-{u}))"
    if n == "inout":
        return f"({u})*({u})*(3-2*({u}))"
    if n == "back":
        return f"(1+2.70158*pow({u}-1,3)+1.70158*pow({u}-1,2))"
    return f"({u})"


def _kf_expr(keys, factor=1.0):
    """关键帧列表 → 一条按 t 取值的表达式（音量用）。

    预览的 kfAt 和这条表达式必须是同一条曲线：linear / in / out /
    inout / back / hold 六种都在这里落地，导出的音量才会跟进度条一致。
    """
    ks = []
    for k in keys or []:
        if not isinstance(k, dict):
            continue
        ks.append((max(0.0, float(k.get("t") or 0)),
                   float(k.get("v") or 0),
                   str(k.get("e") or "linear").lower()))
    if not ks:
        return ""
    ks.sort(key=lambda x: x[0])
    expr = f"{ks[-1][1]:.6f}"
    for a, b in reversed(list(zip(ks, ks[1:]))):
        span = b[0] - a[0]
        u = f"((t-{a[0]:.6f})/{span:.6f})" if span > 1e-9 else "1"
        seg = f"({a[1]:.6f}+({b[1]:.6f}-{a[1]:.6f})*{_kf_ease_expr(a[2], u)})"
        expr = f"if(lt(t,{b[0]:.6f}),{seg},{expr})"
    expr = f"if(lt(t,{ks[0][0]:.6f}),{ks[0][1]:.6f},{expr})"
    return f"({expr})*{factor:.6f}"


def _font_file():
    for f in FONT_CANDIDATES:
        if Path(f).exists():
            return f
    return ""


def _ass_time(t):
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h:d}:{m:02d}:{s:05.2f}"


# 字幕/花字样式表。花字=大字+粗体+描边+底部抬升，字幕=小字+细描边。
# 预设只在 compose 里写一份：预览和导出读同一张表，字号 / 边距不会再对不上。
STYLES = compose.STYLES


def _ass_color(value, default):
    """#RRGGBB → ASS 的 &H00BBGGRR；给的不对就退回预设色。"""
    v = str(value or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(ch * 2 for ch in v)
    if len(v) != 6:
        return default
    try:
        r, g, b = int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    except ValueError:
        return default
    return f"&H00{b:02X}{g:02X}{r:02X}"


_FONT_ALIASES = {
    "msyh": "Microsoft YaHei", "msyh.ttc": "Microsoft YaHei",
    "msyhbd": "Microsoft YaHei", "simhei": "SimHei", "simhei.ttf": "SimHei",
    "simsun": "SimSun", "simsun.ttc": "SimSun", "deng": "DengXian",
    "deng.ttf": "DengXian", "dengxian": "DengXian", "arial": "Arial",
    "arial.ttf": "Arial", "impact": "Impact", "impact.ttf": "Impact",
    "simkai": "KaiTi", "simkai.ttf": "KaiTi", "simfang": "FangSong",
    "simfang.ttf": "FangSong",
}


def _ass_font(value, fallback):
    name = str(value or "").strip()
    if not name:
        return fallback
    key = name.lower()
    if key in _FONT_ALIASES:
        return _FONT_ALIASES[key]
    if key.endswith((".ttf", ".ttc", ".otf")):
        return Path(name).stem
    return name


def _anchor_xy(align, w, h, margin_v):
    """按小键盘锚点算 ASS 坐标（口径在 compose.text_box，这里只做兼容）。"""
    col = (align - 1) % 3
    row = (align - 1) // 3
    x = {0: int(w * 0.08), 1: int(w / 2), 2: int(w * 0.92)}[col]
    if row == 0:
        y = int(margin_v)
    elif row == 1:
        y = int(h / 2)
    else:
        y = int(h - margin_v)
    return x, y


def build_ass(doc, out_path):
    """文本轨 → .ass。预设样式打底，片段自己的花字字段盖上去。

    花字是数据：换字、改字号、改描边、换入场动效都只重写这一份 .ass，
    不重出任何素材。预览层读的是同一组字段，所以预览和导出同一个样子。

    两种栅格器的可接受误差见 docs/字幕渲染容差.md：
    字号 ±2%、底边 ±1% 画高、描边 ±1px、覆盖率 ±3 个百分点；
    抗锯齿和 hinting 造成的单像素差不算失败。
    """
    lines = [c for c in doc.clips if c.get("text")]
    if not lines:
        return ""
    font = Path(_font_file()).name if _font_file() else "Microsoft YaHei"
    if font.lower().endswith(".ttc"):
        font = "Microsoft YaHei"

    H = doc.height
    W = doc.width
    style_rows = []
    # libass 的 Fontsize 不是 CSS px：同一字号实测小 ~1.28 倍（微软雅黑）。
    # 预览按 CSS px 画，导出必须乘回去，两边字号才一样大。
    for name, cfg in STYLES.items():
        size = max(20, int(H * cfg["font_scale"] * ASS_PX))
        style_rows.append(
            f"Style: {name},{font},{size},{cfg['primary']},&H000000FF,"
            f"{cfg['outline_c']},&H80000000,{cfg['bold']},0,0,0,100,100,0,0,"
            f"1,{cfg['outline']},{cfg.get('shadow', 0)},2,40,40,{cfg['margin_v']},1")

    rows = []
    for i, c in enumerate(sorted(lines, key=lambda c: c["start"])):
        raw = str(c["text"]).replace("\n", "\\N")
        raw = raw.replace("{", "(").replace("}", ")")
        style = c.get("style") or "subtitle"
        if style not in STYLES:
            style = "subtitle"
        base = STYLES[style]

        tb = compose.text_box(doc, c)
        size = int(round(tb["fontSize"] * ASS_PX))
        primary = _ass_color(c.get("fill"), base["primary"])
        outline_c = _ass_color(c.get("strokeColor"), base["outline_c"])
        outline = c.get("stroke")
        outline = base["outline"] if outline is None else outline
        outline = round(float(outline) * ASS_PX, 2)
        shadow = c.get("shadow")
        shadow = base.get("shadow", 0) if shadow is None else shadow
        shadow = round(float(shadow) * ASS_PX, 2)
        spacing = c.get("spacing") or 0
        bold = -1 if (c.get("bold") or base["bold"]) else 0
        align = int(tb["align"])
        margin_v = int(tb["marginV"])
        fname = _ass_font(c.get("font"), font)

        has_own = any(k in c for k in ("font", "fontSize", "fill", "stroke",
                                       "strokeColor", "shadow", "spacing",
                                       "align", "bold"))
        if has_own:
            style_name = f"c{i}"
            style_rows.append(
                f"Style: {style_name},{fname},{size},{primary},&H000000FF,"
                f"{outline_c},&H80000000,{bold},0,0,0,100,100,{spacing:g},0,"
                f"1,{outline:g},{shadow:g},{align},40,40,{margin_v},1")
        else:
            style_name = style

        tags = []
        anim = str(c.get("anim") or "none")
        x, y = compose.anchor_xy(doc, c)
        if align != 2:
            tags.append(f"\\an{int(align)}")
        if anim == "fade":
            tags.append("\\fad(220,220)")
        elif anim == "pop":
            tags.append("\\fad(60,120)\\fscx55\\fscy55\\t(0,180,\\fscx100\\fscy100)")
        elif anim == "boom":
            tags.append("\\fad(0,120)\\fscx135\\fscy135\\t(0,160,\\fscx100\\fscy100)")
        elif anim == "slide":
            tags.append(f"\\fad(120,120)\\move({x},{y + max(12, int(H * 0.05))},{x},{y},0,260)")
        prefix = ("{" + "".join(tags) + "}") if tags else ""
        rows.append(
            f"Dialogue: 0,{_ass_time(c['start'])},"
            f"{_ass_time(c['start'] + clip_duration(c))},{style_name},,0,0,0,,"
            f"{prefix}{raw}")
    # 每条花字自己的样式行要在拼文件之前补齐（预设 + 片段覆盖）
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{chr(10).join(style_rows)}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    Path(out_path).write_text(head + "\n".join(rows) + "\n", encoding="utf-8")
    return str(out_path)


# ---------------------------------------------------------------- 合成

def _inputs_for(doc, baked=None):
    """每个素材只输入一次。返回 ({path: 输入序号}, [输入参数...])。

    baked 是 {clipId: 烘好的透明 mov}：这些不是素材池里的文件，
    但同样要占一个输入位，所以一起登记进来。
    """
    index, args = {}, []
    for a in doc.assets.values():
        path = a.get("path")
        if not path or path in index:
            continue
        if not Path(path).exists():
            continue
        index[path] = len(index)
        if a.get("kind") == "image" or (a.get("duration") in (0, None)
                                        and a.get("width")):
            args += ["-loop", "1", "-t", "3600", "-i", path]
        else:
            args += ["-i", path]
    for path in sorted(set((baked or {}).values())):
        if not path or path in index or not Path(path).exists():
            continue
        index[path] = len(index)
        args += ["-i", path]
    return index, args


def _inputs_per_clip(doc, baked=None):
    """每个片段独立输入，按源区间 -ss/-t 精确 seek。

    旧实现每个素材只开一条输入，再用 split 把同一路流分给几十条
    trim 分支。split 的慢分支会把解码帧缓存在 link 队列里，60 分钟
    素材只选 16 段也要把整条 6.8GB 视频解码一遍，内存随素材总时长
    增长。逐片段 seek 后每个分支只解码自己那一段，ffmpeg 的背压
    能正常作用，内存不再跟素材总时长挂钩。

    返回 (vmap, amap, args):
      vmap[clipId] = {idx, ss, head, baked/image/speed, dur}
      amap[audioIndex] = idx
    """
    args, vmap, amap = [], {}, {}
    count = 0

    def add(extra):
        nonlocal count
        args.extend(extra)
        idx = count
        count += 1
        return idx

    for t in doc.tracks:
        if t.get("kind") != "video" or t.get("hidden"):
            continue
        clips = doc.clips_on(t["id"])
        for pos, c in enumerate(clips):
            path = _src_path(doc, c, baked)
            if not path or not Path(path).exists():
                continue
            is_baked = bool((baked or {}).get(c["id"]))
            asset = doc.assets.get(c.get("assetId") or "") or {}
            if is_baked:
                idx = add(["-i", path])
                vmap[c["id"]] = {"idx": idx, "ss": 0.0, "head": 0.0,
                                 "baked": True, "dur": clip_duration(c)}
                continue
            if asset.get("kind") == "image" or (
                    asset.get("duration") in (0, None) and asset.get("width")):
                dur = clip_duration(c)
                idx = add(["-loop", "1", "-t", f"{dur:.3f}", "-i", path])
                vmap[c["id"]] = {"idx": idx, "ss": 0.0, "head": 0.0,
                                 "image": True, "dur": dur}
                continue
            speed = max(0.05, float(c.get("speed") or 1.0))
            src_start = float(c["srcStart"])
            src_end = float(c["srcEnd"])
            head = 0.0
            if pos > 0:
                prev = clips[pos - 1]
                joins = abs(float(c["start"]) -
                            (float(prev["start"]) + clip_duration(prev))) <= 0.02
                trans = compose.transition_meta(doc, c)
                tsec = float(trans.get("duration") or 0.0)
                if (joins and trans.get("active") and tsec > 0.05
                        and not c.get("page")):
                    head = min(src_start, tsec * speed)
            ss = max(0.0, src_start - head)
            idx = add(["-ss", f"{ss:.3f}", "-t",
                       f"{max(0.001, src_end - ss):.3f}", "-i", path])
            vmap[c["id"]] = {"idx": idx, "ss": ss, "head": head,
                             "speed": speed}

    for k, item in enumerate(compose.audio_plan(doc)):
        path = item.get("path")
        if not path or not Path(path).exists():
            continue
        ss = float(item.get("srcStart") or 0.0)
        ee = float(item.get("srcEnd") or 0.0)
        if ee <= ss + 0.001:
            continue
        idx = add(["-ss", f"{ss:.3f}", "-t", f"{ee - ss:.3f}", "-i", path])
        amap[k] = idx
    return vmap, amap, args


def _src_path(doc, clip, baked=None):
    """这条片段该读哪个输入：优先用烘好的层，其次回到素材本身。"""
    p = (baked or {}).get(clip.get("id"))
    if p:
        return p
    return (doc.assets.get(clip.get("assetId") or "") or {}).get("path")


def _scale_box(width, height, clip):
    s = max(0.05, float(clip.get("scale") or 1.0))
    w = max(2, int(width * s) // 2 * 2)
    h = max(2, int(height * s) // 2 * 2)
    return w, h


def _place_canvas(w, h, x, y, W, H):
    """把 w×h 的层摆到 W×H 画布上：比画布小就 pad，超出去就 crop。

    scale>1 的推拉层（V2）以前直接 `pad=W:H`，但输入已经比画布大，
    ffmpeg 报 "Padded dimensions cannot be smaller than input dimensions"，
    整条导出链路就此断掉。放大层必须裁掉溢出的那部分。
    """
    if w <= W and h <= H and x >= 0 and y >= 0:
        return f"pad={W}:{H}:{x}:{y}:{PAD_ALPHA}"
    if w >= W and h >= H and x <= 0 and y <= 0:
        return f"crop={W}:{H}:{-x}:{-y}"
    # 只有一边溢出：先扩到 max(w,W)×max(h,H)，再裁到画布
    cw, ch = max(w, W), max(h, H)
    ox, oy = max(0, -x), max(0, -y)
    px, py = max(0, x), max(0, y)
    return (f"pad={cw}:{ch}:{px}:{py}:{PAD_ALPHA},"
            f"crop={W}:{H}:{ox}:{oy}")


def _split_inputs(doc, index, baked=None):
    """
    同一个素材被几段用到，就要 split 几份。
    ffmpeg 里一个输入流只能接一条滤镜链，直接复用会报错。
    """
    vcount, acount = {}, {}
    for t in doc.tracks:
        if t.get("kind") == "video" and not t.get("hidden"):
            for c in doc.clips_on(t["id"]):
                p = _src_path(doc, c, baked)
                if p in index:
                    vcount[p] = vcount.get(p, 0) + 1
    # 出声的片段以 compose.audio_plan 为准（它已经排掉静音轨、静音段、
    # 图片和无音轨素材），这里照着点数量，asplit 才不会留下没接的输出。
    for item in compose.audio_plan(doc):
        p = item.get("path")
        if p in index:
            acount[p] = acount.get(p, 0) + 1

    parts, vpool, apool = [], {}, {}
    for p, n in vcount.items():
        labs = [f"sv{index[p]}_{k}" for k in range(n)]
        base = f"[{index[p]}:v]"
        if n == 1:
            parts.append(f"{base}null[{labs[0]}]")
        else:
            parts.append(f"{base}split={n}" + "".join(f"[{x}]" for x in labs))
        vpool[p] = labs
    for p, n in acount.items():
        labs = [f"sa{index[p]}_{k}" for k in range(n)]
        base = f"[{index[p]}:a]"
        if n == 1:
            parts.append(f"{base}anull[{labs[0]}]")
        else:
            parts.append(f"{base}asplit={n}" + "".join(f"[{x}]" for x in labs))
        apool[p] = labs
    return parts, vpool, apool


def _emit_parts(parts, acc):
    """把 library 给的 (输入, 滤镜, 输出) 拼进 filter_complex。

    输入标签可能是 "a+b"（blend 两路），要拆成 [a][b]。
    """
    for ins, filt, out in parts:
        head = "".join(f"[{x}]" for x in ins.split("+"))
        acc.append(f"{head}{filt}" + (f"[{out}]" if out else ""))


def _xfade_name(tid):
    from core import library as _lib
    return _lib.transition_of(tid)


def build_filter(doc, vmap, amap, width=None, height=None, fps=None,
                 ass_path="", baked=None):
    """拼 filter_complex。返回 (graph, video_label, audio_label)。"""
    W = int(width or doc.width or 1920) // 2 * 2
    H = int(height or doc.height or 1080) // 2 * 2
    fps = float(fps or doc.fps or 30)
    dur = max(0.1, doc.duration())
    bg_part = (f"color=c=black:s={W}x{H}:r={fps:g}:d={dur:.3f},"
               f"setsar=1,format=yuva420p[bg]")
    parts = []
    vlabel = None

    def _ensure_bg():
        """只在真的需要黑底时才铺。V1 从 0 铺满全片时直接用 V1 当底：
        黑底是瞬时源，V1 拼接链要等远端素材解码，overlay 的 framesync
        会把黑底从 0 缓存到 V1 卡住的位置（60 分钟工程 17GB 的根因）。
        """
        nonlocal vlabel
        if vlabel is None:
            parts.insert(0, bg_part)
            vlabel = "bg"

    from core import library as _lib

    video_tracks = [t for t in doc.tracks if t.get("kind") == "video"
                    and not t.get("hidden")]
    # 轨道列表里 V1 在最前 = 最底层，后面的盖在上面
    for ti, t in enumerate(video_tracks):
        # 同一轨道上首尾相接的片段拼成一段：切口处用 xfade 真转场，
        # 没有转场就用 concat。有空隙就断成两段，各自带 enable 窗口叠上去。
        seg = None          # 当前段：{label, start, dur, idx}
        track_single = True  # 本轨是否从 0 开始、无空隙、无跳过片段
        clips = doc.clips_on(t["id"])
        for i, c in enumerate(clips):
            src = doc.assets.get(c.get("assetId") or "") or {}
            info = vmap.get(c.get("id"))
            if not info:
                track_single = False
                continue
            src_lab = f"{info['idx']}:v"
            is_baked = bool(info.get("baked"))
            is_image = bool(info.get("image"))
            speed = (1.0 if (is_baked or is_image)
                     else max(0.05, float(c.get("speed") or 1.0)))
            # 导出这一路只吃静态几何：视频轨在 ffmpeg 里不做逐帧变换，
            # 预览也必须按同一套常量摆（见 compose.layer_rect 的说明）。
            rect = compose.layer_rect(doc, c, 0.0, allow_kf=False)
            # compose 的几何是「工程画幅」坐标（比如 1280×720）；
            # 导出可以降分辨率（640×360），这里要按同一比例缩，
            # 否则 pad 的目标比输入还小，ffmpeg 直接报错。
            doc_w = max(1, int(doc.width or W))
            doc_h = max(1, int(doc.height or H))
            kx = W / doc_w
            ky = H / doc_h
            w, h = ((max(2, int(round(rect["w"] * kx))),
                     max(2, int(round(rect["h"] * ky))))
                    if not is_baked else (W, H))
            a = c["start"]
            clip_dur = clip_duration(c)
            # scale>1 的推拉层 rect.x/y 是负数（居中放大后溢出画布）。
            # 这里不能夹到 0：预览按 layer_rect 居中摆，导出若从左上角裁，
            # 推拉会整体偏到左上，和预览对不上。_place_canvas 会按负数
            # 偏移裁掉溢出的部分。
            x = 0 if is_baked else int(round(rect["x"] * kx))
            y = 0 if is_baked else int(round(rect["y"] * ky))
            # 烘过的层已经逐帧乘过透明度，不能再乘一次
            op = 1.0 if is_baked else rect["opacity"]
            lab = f"cv{ti}_{i}"

            # 转场类型、有效时长、能不能接，统一由 compose.transition_meta 给。
            # 以前这里自己夹一次时长，预览拿不到同一套数，两边长度会对不上。
            trans = compose.transition_meta(doc, c)
            tsec = float(trans.get("duration") or 0.0)

            # 这一段会不会和上一段交叉
            gap = None if seg is None else a - (seg["start"] + seg["dur"])
            joins = seg is not None and abs(gap) <= 0.02
            use_x = bool(joins and trans.get("active") and tsec > 0.05
                         and not (c.get("page")))
            if use_x:
                # 时长已在 compose 里按上一段 / 本段各 40% 夹过；
                # 这里只防御脏数据，不再产生第二套规则。
                tsec = max(0.06, min(tsec, clip_dur * 0.4, seg["dur"] * 0.4))

            # 有转场时 B 要先垫 tsec 秒：优先用 srcStart 之前的真实素材，
            # 不够就冻结首帧补，这样交叉发生在切口之前，时间线长度不变。
            head = 0.0 if (is_baked or is_image) else float(info.get("head") or 0.0)
            pad_head = 0.0
            if use_x:
                pad_head = max(0.0, tsec - head / speed)
            if is_baked:
                chain = (f"[{src_lab}]trim=start=0:end={clip_dur:.3f},"
                         f"setpts=PTS-STARTPTS,fps={fps:g},"
                         f"scale={W}:{H},setsar=1,format=yuva420p")
            else:
                if is_image:
                    chain = (f"[{src_lab}]trim=start=0:end={clip_dur:.3f},"
                             f"setpts=PTS-STARTPTS,fps={fps:g}")
                else:
                    src_len = float(c["srcEnd"]) - float(c["srcStart"])
                    chain = (f"[{src_lab}]trim=start={head:.3f}:"
                             f"end={head + src_len:.3f},"
                             f"setpts=(PTS-STARTPTS)/{speed:g},fps={fps:g}")
                if pad_head > 0.01:
                    chain += f",tpad=start_duration={pad_head:.3f}:start_mode=clone"
                # contain 之后素材比框小的话，要在框里居中——预览用
                # object-fit: contain 就是居中，两边必须同一个摆法。
                # 先 setsar=1 再 pad：force_original_aspect_ratio 会按像素
                # 取整（例如 717×403 的目标实际输出 716×403），如果先 pad
                # 会把 SAR 算进宽高，pad 目标反而小于输入而报
                # "Padded dimensions cannot be smaller than input dimensions"。
                # 用 (ow-iw)/2 让 pad 自己按真实帧尺寸居中，预览降分辨率
                # 和正式导出走同一条链。
                chain += (f",scale={w}:{h}:force_original_aspect_ratio=decrease,"
                          f"setsar=1,pad={w + 2}:{h + 2}:(ow-iw)/2:(oh-ih)/2:{PAD_ALPHA},"
                          f"crop={w}:{h}:(iw-{w})/2:(ih-{h})/2,"
                          + _place_canvas(w, h, x, y, W, H) + ","
                          f"setsar=1,format=yuva420p")
            parts.append(chain + f"[{lab}in]")

            # 没调色没特效就别插 null，几百段工程能省一半节点
            fid = c.get("filter") or "none"
            eid = c.get("effect") or "none"
            famt = float(c.get("filterAmount", 1.0) or 1.0)
            eamt = float(c.get("effectAmount", 1.0) or 1.0)
            cur = f"{lab}in"
            if fid != "none" and famt > 0.001:
                _emit_parts(_lib.filter_parts(fid, famt, cur, f"{lab}fx",
                                              tag=f"f{ti}_{i}"), parts)
                cur = f"{lab}fx"
            if eid != "none" and eamt > 0.001:
                _emit_parts(_lib.effect_parts(eid, eamt, cur, f"{lab}ef",
                                              tag=f"e{ti}_{i}"), parts)
                cur = f"{lab}ef"
            if op < 0.999:
                parts.append(f"[{cur}]colorchannelmixer=aa={op:g}[{lab}op]")
                cur = f"{lab}op"

            if seg is None:
                seg = {"label": cur, "start": a, "dur": clip_dur, "idx": i,
                       "n": 1}
                if a > 0.02:
                    track_single = False
                continue

            if joins and not use_x and seg.get("n", 1) >= 24:
                # 纯 cut 链太长会让 ffmpeg 单链过重：先落地，这一段另起
                _ensure_bg()
                parts.append(
                    f"[{seg['label']}]format=yuva420p,"
                    f"tpad=start_duration={seg['start']:.3f}:start_mode=add:"
                    f"color=black@0[sg{ti}_{seg['idx']}]")
                parts.append(
                    f"[{vlabel}][sg{ti}_{seg['idx']}]overlay=x=0:y=0:"
                    f"enable='between(t,{seg['start']:.3f},"
                    f"{seg['start'] + seg['dur']:.3f})':eof_action=pass:"
                    f"format=auto,format=yuva420p[ov{ti}_{seg['idx']}]")
                vlabel = f"ov{ti}_{seg['idx']}"
                seg = {"label": cur, "start": a, "dur": clip_dur, "idx": i,
                       "n": 1}
                track_single = False
                continue

            if not joins:
                # 有空隙：先把上一段叠上去，这一段另起
                _ensure_bg()
                parts.append(
                    f"[{seg['label']}]format=yuva420p,"
                    f"tpad=start_duration={seg['start']:.3f}:start_mode=add:"
                    f"color=black@0[sg{ti}_{seg['idx']}]")
                parts.append(
                    f"[{vlabel}][sg{ti}_{seg['idx']}]overlay=x=0:y=0:"
                    f"enable='between(t,{seg['start']:.3f},"
                    f"{seg['start'] + seg['dur']:.3f})':eof_action=pass:"
                    f"format=auto,format=yuva420p[ov{ti}_{seg['idx']}]")
                vlabel = f"ov{ti}_{seg['idx']}"
                seg = {"label": cur, "start": a, "dur": clip_dur, "idx": i,
                       "n": 1}
                track_single = False
                continue

            if use_x:
                xl = f"xf{ti}_{i}"
                parts.append(
                    f"[{seg['label']}][{cur}]xfade=transition={trans['xfade']}:"
                    f"duration={tsec:.3f}:offset={max(0.0, seg['dur'] - tsec):.3f}"
                    f",format=yuva420p[{xl}]")
            else:
                xl = f"cc{ti}_{i}"
                parts.append(f"[{seg['label']}][{cur}]concat=n=2:v=1:a=0[{xl}]")
            seg["label"] = xl
            seg["dur"] = seg["dur"] + clip_dur
            seg["n"] = seg.get("n", 1) + 1

        if seg is not None:
            # V1 从 0 连续铺满全片：直接拿拼接链当底，省掉一次
            # “快速黑底 × 慢速拼接链”的 framesync 缓存。
            if (ti == 0 and track_single
                    and abs(seg["start"]) <= 0.02
                    and abs(seg["start"] + seg["dur"] - dur) <= 0.06):
                vlabel = seg["label"]
                continue
            _ensure_bg()
            # 不要用 setpts=PTS+start/TB 把整条叠层推到时间线位置：
            # overlay 的 framesync 会为了等待这条流的首帧，把基础画面从
            # t=0 一直缓存到 start，偏移越大内存越大（60 分钟工程在
            # 139s/181s/272s 的推拉层上会吃满十几 GB，输出 0 字节）。
            # tpad 在叠层前面补 start 秒透明帧，输出仍从 PTS=0 开始，
            # 真正画面自然落在 start；framesync 不再需要等待远端的首帧。
            parts.append(
                f"[{seg['label']}]format=yuva420p,"
                f"tpad=start_duration={seg['start']:.3f}:start_mode=add:"
                f"color=black@0[sg{ti}_{seg['idx']}]")
            parts.append(
                f"[{vlabel}][sg{ti}_{seg['idx']}]overlay=x=0:y=0:"
                f"enable='between(t,{seg['start']:.3f},"
                f"{seg['start'] + seg['dur']:.3f})':eof_action=pass:"
                f"format=auto,format=yuva420p[ov{ti}_{seg['idx']}]")
            vlabel = f"ov{ti}_{seg['idx']}"

    if vlabel is None:
        _ensure_bg()

    # 文本轨
    if ass_path:
        parts.append(f"[{vlabel}]subtitles='{_esc_filter_path(ass_path)}'[vsub]")
        vlabel = "vsub"

    # 音频
    audio_parts, alabels = [], []
    # 每条声音从哪来、多大声，全由 compose.audio_plan 给：
    # 视频自带的声音和独立音频轨走同一张表，预览按同一份数调音量。
    for k, item in enumerate(compose.audio_plan(doc)):
        idx = amap.get(k)
        if idx is None:
            continue
        src_lab = f"{idx}:a"
        speed = float(item.get("speed") or 1.0)
        vol = float(item.get("gain") or 1.0)
        dur_c = float(item.get("duration") or 0.0)
        lab = f"a{k}"
        delay = int(round(float(item.get("start") or 0.0) * 1000))
        # 输入已经在 -ss/-t 里按源区间裁好，这里只把时间基准归零。
        chain = f"[{src_lab}]asetpts=PTS-STARTPTS"
        if abs(speed - 1.0) > 1e-3:
            chain += f",{_atempo(speed)}"

        # 淡入淡出：独立音频轨和视频自带的音都认 fadeIn / fadeOut
        fade_in = float(item.get("fadeIn") or 0.0)
        fade_out = float(item.get("fadeOut") or 0.0)
        if fade_in > 0:
            chain += f",afade=t=in:st=0:d={min(fade_in, dur_c / 3):.3f}"
        if fade_out > 0:
            st = max(0.0, dur_c - fade_out)
            chain += f",afade=t=out:st={st:.3f}:d={min(fade_out, dur_c / 3):.3f}"

        # 音量关键帧：预览按 kfAt 逐帧乘，导出就用同一条曲线，
        # 不再只认一个常量 gain。
        vkeys = (item.get("kf") or {}).get("volume") or []
        expr = _kf_expr(vkeys, float(item.get("trackVolume") or 1.0)) if vkeys else ""
        if expr:
            chain += f",volume='{expr}':eval=frame"
        else:
            chain += f",volume={vol:g}"
        if delay:
            chain += f",adelay={delay}|{delay}"
        chain += f"[{lab}]"
        audio_parts.append(chain)
        alabels.append(f"[{lab}]")

    if alabels:
        if len(alabels) == 1:
            audio_parts.append(f"{alabels[0]}anull[aout]")
        else:
            audio_parts.append(
                "".join(alabels) + f"amix=inputs={len(alabels)}:normalize=0:"
                                    "dropout_transition=0:duration=longest[aout]")
    else:
        audio_parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f}[aout]")

    # 总线上加一道限幅：音量增益允许到 4.0，混音后可能过 0 dBFS。
    # 预览的 WebAudio 总线用同一个天花板（compose.GAIN_LIMIT）。
    audio_parts.append(
        f"[aout]alimiter=limit={compose.GAIN_LIMIT}:attack=5:release=50:"
        f"level=0[aoutl]")

    return ";".join(parts + audio_parts), vlabel, "aoutl"


# ---------------------------------------------------------------- 执行

def _run_ffmpeg(cmd, total, on_progress=None, timeout=None):
    cmd = cmd[:-1] + ["-progress", "pipe:1", "-nostats", cmd[-1]]
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    proc = subprocess.Popen(cmd, **kwargs)
    last = -1.0
    for raw in proc.stdout:
        line = raw.decode("utf-8", "ignore").strip()
        if line.startswith("out_time_ms=") and total > 0 and on_progress:
            try:
                sec = float(line.split("=", 1)[1]) / 1_000_000
                frac = max(0.0, min(1.0, sec / total))
                if frac - last >= 0.01:
                    last = frac
                    on_progress(frac)
            except ValueError:
                pass
        if line == "progress=end" and on_progress:
            on_progress(1.0)
    proc.wait()
    err = (proc.stderr.read() or b"").decode("utf-8", "ignore")
    if proc.returncode != 0:
        raise RuntimeError(err[-1200:] or "ffmpeg 渲染失败")
    return True


def _bake_pages(doc, fps, width, height, progress=None):
    """把 .motion 页面片段先渲染成临时 mp4，再当普通素材参与合成。

    这就是"模型写文件 → 渲染器转像素"的落地：
    页面是代码，先按帧渲染成视频，再和拍摄素材在同一条时间线上合成。
    """
    from core import motionrender

    pages = [c for c in doc.clips if c.get("page")]
    if not pages:
        return {}

    baked = {}
    for i, c in enumerate(pages):
        page_path = c["page"]
        if not Path(page_path).exists():
            continue
        if page_path in baked:
            c["assetId"] = baked[page_path]
            continue
        if progress:
            progress(f"渲染动效页 {i + 1}/{len(pages)}……")
        out = Path(tempfile.mkdtemp(prefix="page-bake-")) / "page.mp4"
        dur = float(c.get("duration") or 3.0)
        try:
            motionrender.render_motion_clip(
                page_path, dur, str(out), fps=fps,
                width=width or doc.width, height=height or doc.height,
                params=c.get("pageParams") or {})
        except Exception:
            continue
        if out.exists():
            a = doc.add_asset(str(out), {"duration": dur,
                                         "width": width or doc.width,
                                         "height": height or doc.height,
                                         "hasAudio": False, "kind": "video"})
            baked[page_path] = a["id"]
            c["assetId"] = a["id"]
    return baked


QUALITY = {
    # 原画质：只编一次，接近源文件；慢，但尺寸/帧率/色调都不动
    "original": {"crf": 14, "preset": "slow", "abitrate": "320k"},
    # 高质量（默认）：肉眼几乎看不出，导出时间可接受
    "high": {"crf": 18, "preset": "medium", "abitrate": "256k"},
    # 标准：给预览 / 快速出片用
    "standard": {"crf": 20, "preset": "veryfast", "abitrate": "192k"},
}


def render(doc, out_path, crf=None, preset=None, width=None, height=None,
           fps=None, on_progress=None, progress=None, quality="high"):
    """正式导出。默认保持工程分辨率，按 quality 选编码档位。"""
    q = QUALITY.get(str(quality or "high").lower(), QUALITY["high"])
    crf = q["crf"] if crf is None else crf
    preset = q["preset"] if preset is None else preset
    abitrate = q["abitrate"]
    if not doc.clips:
        raise RuntimeError("时间线是空的")

    # 页面片段先渲染成视频
    _bake_pages(doc, int(fps or doc.fps or 30), width, height, progress)

    # 带关键帧 / 旋转的图片层先逐帧烘成透明视频：缩放和旋转没有时间表达式，
    # 只能按 compose 的插值画好再叠。没这类片段的工程不会走这一步。
    baked = {}
    if any(compose.needs_bake(doc, c) for c in doc.clips):
        if progress:
            progress("准备动效层……")
        baked = compose.bake_layers(doc, fps=int(fps or doc.fps or 30),
                                    progress=progress)
    vmap, amap, inputs = _inputs_per_clip(doc, baked)
    if not vmap and not amap:
        raise RuntimeError("素材文件都找不到了")
    tmp = Path(tempfile.gettempdir()) / "refcut-frames"
    tmp.mkdir(parents=True, exist_ok=True)
    ass = build_ass(doc, tmp / "texts.ass") if any(c.get("text") for c in doc.clips) else ""
    graph, vlabel, alabel = build_filter(doc, vmap, amap, width, height, fps,
                                         ass, baked)
    out_path = str(out_path)
    # 长工程（几百上千段）的 filter_complex 会超过 Windows 的 32k 命令行上限，
    # 直接 FileNotFoundError: [WinError 206]。超过 24k 就落成脚本文件走
    # -filter_complex_script。
    graph_arg = ["-filter_complex", graph]
    if len(graph) > 24000:
        # ffmpeg 7 起 filter_complex_script 改名成 -/filter_complex <文件>
        gpath = Path(tempfile.mkdtemp(prefix="refcut-graph-")) / "graph.txt"
        gpath.write_text(graph, encoding="utf-8")
        graph_arg = ["-/filter_complex", str(gpath)]
    from core import gpu
    vargs, codec, why = gpu.video_encode_args(
        crf, preset, quality=q.get("quality") or quality, purpose="export")
    requested = codec

    def _cmd(codec_args):
        return [engine.FFMPEG, "-y", "-v", "error"] + inputs + graph_arg + \
            ["-map", f"[{vlabel}]", "-map", f"[{alabel}]"] + codec_args + \
            ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", abitrate,
             "-movflags", "+faststart", out_path]

    if progress:
        progress("渲染中……")
    started = time.time()
    try:
        out = _run_ffmpeg(_cmd(vargs), doc.duration(), on_progress)
    except RuntimeError as exc:
        if codec == "libx264":
            raise
        # 硬件编码不可用：记录原因后退回软编，不把导出卡死
        why = f"硬件编码 {codec} 失败，已退回 libx264：{str(exc)[-200:]}"
        codec = "libx264"
        vargs = ["-c:v", "libx264", "-crf", str(crf), "-preset", preset]
        out = _run_ffmpeg(_cmd(vargs), doc.duration(), on_progress)
    gpu.record_encode(codec, time.time() - started, out_path, why=why,
                      task="render.export", requested=requested)
    return out


def preview(doc, out_path, on_progress=None, progress=None, max_width=1280):
    """低清预览：快，能看节奏就行。"""
    w = min(int(max_width), int(doc.width or 1920))
    h = int(w * (doc.height or 1080) / max(1, doc.width or 1920)) // 2 * 2
    return render(doc, out_path, crf=28, preset="ultrafast",
                  width=w, height=h, on_progress=on_progress, progress=progress,
                  quality="standard")


def export_frame(doc, t, out_path, width=960):
    """某一刻的画面（预览窗口拖进度时用）。"""
    index, inputs = _inputs_for(doc)
    t = float(t)
    # 找这一刻最上面的可见片段
    for tr in reversed([x for x in doc.tracks if x.get("kind") == "video"]):
        for c in doc.clips_on(tr["id"]):
            if c["start"] <= t < c["start"] + clip_duration(c):
                src = doc.assets.get(c.get("assetId") or "") or {}
                path = src.get("path")
                if not path:
                    continue
                sec = c["srcStart"] + (t - c["start"]) * float(c.get("speed") or 1.0)
                out = Path(out_path)
                subprocess.run(
                    [engine.FFMPEG, "-y", "-v", "error", "-ss", f"{sec:.3f}",
                     "-i", path, "-frames:v", "1",
                     "-vf", f"scale={int(width)}:-2", str(out)],
                    capture_output=True, creationflags=CREATE_NO_WINDOW
                    if sys.platform == "win32" else 0)
                return str(out)
    return ""


def check(doc):
    """渲染前自检，返回问题清单（空 = 可以渲）。"""
    problems = []
    if not doc.clips:
        problems.append("时间线是空的")
    missing = []
    for a in doc.assets.values():
        p = a.get("path")
        if p and not Path(p).exists():
            missing.append(a.get("name") or p)
    if missing:
        problems.append("找不到文件：" + "、".join(missing[:5]))
    return problems
