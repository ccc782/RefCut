#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
素材库（转场 / 滤镜 / 特效）

剪映的素材库本质是「参数化的渲染配方」。这里不搬剪映的 GLSL 资源包，
而是把同一批效果用 ffmpeg 滤镜实现出来，导出时直接烧进画面 —— 参数口径
和剪映对得上，换机器也能跑，不依赖任何私有资产。

三类：
  * transition —— 片段之间的衔接，落在 transitionIn / transitionDuration
  * filter     —— 整段调色，落在 filter / filterAmount
  * effect     —— 整段氛围（模糊、噪点、锐化、暗角…），落在 effect / effectAmount

转场不再是自己画 alpha，而是映射到 ffmpeg xfade 的真转场：
同一轨道上首尾相接的两段，渲染时直接 xfade 交叉，观感和剪映一致。
"""

from __future__ import annotations

from pathlib import Path

LUT_DIR = Path(__file__).resolve().parent.parent / "assets" / "luts"


def _t(tid, name, group, desc, xfade, dur=0.5):
    return {"id": tid, "name": name, "group": group, "desc": desc,
            "xfade": xfade, "dur": dur}


# ---------------------------------------------------------------- 转场
#
# 55 个，全部是 ffmpeg xfade 的真转场（不是假淡入淡出）。
# 旧 id（flash / dip）保留别名，老工程照样能渲。

TRANSITIONS = [
    _t("cut", "无", "基础", "硬切，不加过渡", None, 0.0),
    _t("fade", "淡入淡出", "基础", "最稳的黑场过渡", "fade", 0.5),
    _t("dissolve", "叠化", "基础", "两段互相融一下", "dissolve", 0.5),
    _t("fadefast", "快淡", "基础", "短促一融，卡点用", "fadefast", 0.25),
    _t("fadeslow", "慢淡", "基础", "慢慢化过去，抒情段", "fadeslow", 0.9),
    _t("fadegrays", "灰场", "基础", "过一层灰再出来", "fadegrays", 0.5),

    _t("fadewhite", "闪白", "光效", "一瞬白闪，卡点用", "fadewhite", 0.3),
    _t("fadeblack", "闪黑", "光效", "一瞬黑场，转场干脆", "fadeblack", 0.3),
    _t("hblur", "模糊推", "光效", "糊一下换画面", "hblur", 0.6),
    _t("radial", "径向", "光效", "从中心向外开", "radial", 0.6),

    _t("zoomin", "推近", "推拉", "画面向前顶一下", "zoomin", 0.6),
    _t("distance", "远近", "推拉", "由远及近的错位", "distance", 0.6),
    _t("slideleft", "左滑", "推拉", "整幅往左推走", "slideleft", 0.5),
    _t("slideright", "右滑", "推拉", "整幅往右推走", "slideright", 0.5),
    _t("slideup", "上滑", "推拉", "整幅往上推走", "slideup", 0.5),
    _t("slidedown", "下滑", "推拉", "整幅往下推走", "slidedown", 0.5),
    _t("squeezeh", "横向挤压", "推拉", "横向压扁再弹开", "squeezeh", 0.5),
    _t("squeezev", "纵向挤压", "推拉", "纵向压扁再弹开", "squeezev", 0.5),

    _t("wipeleft", "左擦", "划像", "从左往右擦过去", "wipeleft", 0.5),
    _t("wiperight", "右擦", "划像", "从右往左擦过去", "wiperight", 0.5),
    _t("wipeup", "上擦", "划像", "从下往上擦过去", "wipeup", 0.5),
    _t("wipedown", "下擦", "划像", "从上往下擦过去", "wipedown", 0.5),
    _t("wipetl", "左上角擦", "划像", "从左上角斜着铺开", "wipetl", 0.5),
    _t("wipetr", "右上角擦", "划像", "从右上角斜着铺开", "wipetr", 0.5),
    _t("wipebl", "左下角擦", "划像", "从左下角斜着铺开", "wipebl", 0.5),
    _t("wipebr", "右下角擦", "划像", "从右下角斜着铺开", "wipebr", 0.5),
    _t("smoothleft", "柔左", "划像", "带柔边的左推", "smoothleft", 0.6),
    _t("smoothright", "柔右", "划像", "带柔边的右推", "smoothright", 0.6),
    _t("smoothup", "柔上", "划像", "带柔边的上推", "smoothup", 0.6),
    _t("smoothdown", "柔下", "划像", "带柔边的下推", "smoothdown", 0.6),
    _t("coverleft", "覆盖左", "划像", "新画面从左边盖住", "coverleft", 0.5),
    _t("coverright", "覆盖右", "划像", "新画面从右边盖住", "coverright", 0.5),
    _t("coverup", "覆盖上", "划像", "新画面从上面盖住", "coverup", 0.5),
    _t("coverdown", "覆盖下", "划像", "新画面从下面盖住", "coverdown", 0.5),
    _t("revealleft", "揭示左", "划像", "旧画面往左揭开", "revealleft", 0.5),
    _t("revealright", "揭示右", "划像", "旧画面往右揭开", "revealright", 0.5),
    _t("revealup", "揭示上", "划像", "旧画面往上揭开", "revealup", 0.5),
    _t("revealdown", "揭示下", "划像", "旧画面往下揭开", "revealdown", 0.5),

    _t("circleopen", "圆形展开", "图形", "圆形从中心放大", "circleopen", 0.6),
    _t("circleclose", "圆形收拢", "图形", "圆形从外向里收", "circleclose", 0.6),
    _t("circlecrop", "圆形裁切", "图形", "圆形窗口切换", "circlecrop", 0.6),
    _t("rectcrop", "矩形裁切", "图形", "矩形窗口切换", "rectcrop", 0.6),
    _t("vertopen", "竖向展开", "图形", "中间竖着裂开", "vertopen", 0.6),
    _t("vertclose", "竖向收拢", "图形", "两边向中间合", "vertclose", 0.6),
    _t("horzopen", "横向展开", "图形", "中间横着裂开", "horzopen", 0.6),
    _t("horzclose", "横向收拢", "图形", "上下向中间合", "horzclose", 0.6),
    _t("diagtl", "对角左上", "图形", "沿左上对角线切", "diagtl", 0.5),
    _t("diagtr", "对角右上", "图形", "沿右上对角线切", "diagtr", 0.5),
    _t("diagbl", "对角左下", "图形", "沿左下对角线切", "diagbl", 0.5),
    _t("diagbr", "对角右下", "图形", "沿右下对角线切", "diagbr", 0.5),

    _t("pixelize", "像素化", "故障", "碎成马赛克再拼回来", "pixelize", 0.5),
    _t("hlslice", "横条切片", "故障", "横向撕开一道", "hlslice", 0.5),
    _t("hrslice", "横条切片 2", "故障", "横向反向撕开", "hrslice", 0.5),
    _t("vuslice", "竖条切片", "故障", "纵向撕开一道", "vuslice", 0.5),
    _t("vdslice", "竖条切片 2", "故障", "纵向反向撕开", "vdslice", 0.5),
]

# 老工程里的 id → 新 id
ALIASES = {"flash": "fadewhite", "dip": "fadeblack"}


# ---------------------------------------------------------------- 滤镜

def _f(fid, name, group, desc, chain=None, lut=None):
    return {"id": fid, "name": name, "group": group, "desc": desc,
            "chain": chain, "lut": lut}


FILTERS = [
    _f("none", "原片", "基础", "不调色"),
    _f("bright", "提亮", "基础", "整体提亮，暗场景救一下",
       "eq=brightness={b}:gamma={g}"),
    _f("highcontrast", "高对比", "基础", "明暗拉开，画面更硬",
       "eq=contrast={c2}:saturation={s}"),
    _f("lowsat", "低饱和", "基础", "颜色收着，素一点",
       "eq=saturation={slo}"),

    _f("warm", "暖阳", "人像", "偏暖，肤色透亮",
       "colorbalance=rs={a}:gs={h}:bs={n}:rm={a}:bm={n}"),
    _f("cool", "冷调", "人像", "偏青蓝，干净",
       "colorbalance=rs={n}:bs={a}:rm={n}:bm={a}"),
    _f("tealorange", "青橙", "人像", "阴影青、肤色橙，电影感",
       "colorbalance=rs={a}:bs={nb}:rm={a}:gm={h}:bm={nb},eq=saturation={s}"),
    _f("jp", "日系", "人像", "低对比高亮度，通透",
       "eq=brightness={b}:contrast={clo}:saturation={slo},colorbalance=bs={a}"),

    _f("film", "胶片", "电影", "低饱和 + 轻对比，像老胶片",
       "eq=contrast={c}:saturation={slo},curves=preset=medium_contrast"),
    _f("cinema", "电影感", "电影", "ChatCut 的 Film Look LUT",
       lut="film-look-cinematic.cube"),
    _f("aces", "ACES", "电影", "ACES → Rec709 的胶片映射",
       lut="film-look-aces2-rec709-sdr.cube"),
    _f("canon", "佳能 Log", "电影", "Canon Log3 转 709",
       lut="canon-log3-709.cube"),
    _f("slog", "索尼 S-Log", "电影", "S-Log3 转 s709",
       lut="slog3-s709.cube"),

    _f("vivid", "鲜艳", "风格", "饱和度拉高，适合吃瓜现场",
       "eq=saturation={s}:contrast={c}"),
    _f("hk", "港风", "风格", "偏绿偏黄，九十年代录像厅",
       "colorbalance=gs={a}:bs={nb}:rm={a},eq=contrast={c}:saturation={slo}"),
    _f("dusk", "黄昏", "风格", "橙金色压下来",
       "colorbalance=rs={a}:gs={h}:bm={nb},eq=brightness={b}:saturation={s}"),
    _f("night", "夜景", "风格", "压暗提蓝，夜里更冷",
       "eq=brightness={nb}:contrast={c}:saturation={slo},colorbalance=bs={a}"),
    _f("mono", "黑白", "风格", "去色，只留明暗",
       "hue=s={mono}"),
]


# ---------------------------------------------------------------- 特效

EFFECTS = [
    {"id": "none", "name": "无", "group": "基础", "desc": "不加效果", "chain": None},
    {"id": "vignette", "name": "暗角", "group": "氛围",
     "desc": "四周压暗，视线收到中间",
     "chain": "vignette=angle={ang}"},
    {"id": "grain", "name": "颗粒", "group": "氛围",
     "desc": "轻微噪点，更像现场机位",
     "chain": "noise=alls={v}:allf=t+u"},
    {"id": "soft", "name": "柔焦", "group": "氛围",
     "desc": "轻微高斯模糊，柔化皮肤",
     "chain": "gblur=sigma={sig}"},
    {"id": "sharp", "name": "锐化", "group": "氛围",
     "desc": "边缘更硬，字幕更清楚",
     "chain": "unsharp=5:5:{amt}:5:5:0"},
    {"id": "bloom", "name": "泛光", "group": "光效",
     "desc": "高光外扩（近似），像加了一层光",
     "chain": "unsharp=5:5:{amt}:5:5:0,eq=brightness={b}:saturation={s}"},
    {"id": "glitch", "name": "色差", "group": "故障",
     "desc": "RGB 错位，赛博故障感",
     "chain": "rgbashift=rh={rh}:bh={nh}"},
    {"id": "edge", "name": "描边", "group": "故障",
     "desc": "只留边缘线条",
     "chain": "edgedetect=low={el}:high={eh}"},
    {"id": "mosaic", "name": "马赛克", "group": "故障",
     "desc": "像素块，遮脸遮字幕",
     "chain": "pixelize=w={px}:h={px}"},
    {"id": "lens", "name": "鱼眼", "group": "镜头",
     "desc": "镜头畸变，广角感",
     "chain": "lenscorrection=cx=0.5:cy=0.5:k1={k1}:k2={k2}"},
]

BY_ID = {}
for _lst in (TRANSITIONS, FILTERS, EFFECTS):
    for _it in _lst:
        BY_ID[_it["id"]] = _it

TRANSITION_BY_ID = {t["id"]: t for t in TRANSITIONS}


def transition_of(tid):
    """取转场定义（含旧 id 别名）。"""
    tid = (tid or "cut").lower()
    tid = ALIASES.get(tid, tid)
    return TRANSITION_BY_ID.get(tid) or TRANSITION_BY_ID["cut"]


def _esc_lut(path):
    p = str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    return p


def _fill(tpl, a, tag="x"):
    a = max(0.0, min(1.0, float(a if a is not None else 1.0)))
    return tpl.format(
        t=tag,
        a=round(a * 0.35, 3),
        h=round(1.0 - a * 0.75, 3),
        mono=round(1.0 - a, 3),              # 黑白：强度 1 = 完全去色
        n=round(-a * 0.30, 3),
        nb=round(-a * 0.30, 3),
        c=round(1.0 + a * 0.35, 3),
        c2=round(1.0 + a * 0.55, 3),
        clo=round(1.0 - a * 0.15, 3),
        s=round(1.0 + a * 0.55, 3),
        slo=round(1.0 - a * 0.55, 3),
        b=round(a * 0.10, 3),
        g=round(1.0 + a * 0.35, 3),
        v=round(max(0.5, a * 12.0), 3),      # noise alls: 0-100
        ang=round(max(0.05, a * 1.2), 3),    # vignette angle: 弧度
        sig=round(max(0.2, a * 4.0), 3),     # gblur sigma
        amt=round(max(0.1, a * 1.6), 3),     # unsharp luma_amount: -2..5
        rh=round(a * 4.0, 3),
        nh=round(-a * 4.0, 3),
        el=round(0.05 + a * 0.15, 3),
        eh=round(0.15 + a * 0.35, 3),
        px=max(2, int(2 + a * 26)),
        k1=round(-a * 0.35, 4),
        k2=round(-a * 0.12, 4),
        o=round(a, 3),
    )


def filter_chain(fid, amount=1.0, tag="f"):
    """老接口：只返回线性链（LUT 类不走这里）。"""
    it = BY_ID.get(fid or "none")
    if not it or not it.get("chain"):
        return ""
    return _fill(it["chain"], amount, tag)


def effect_chain(eid, amount=1.0, tag="e"):
    it = BY_ID.get(eid or "none")
    if not it or not it.get("chain"):
        return ""
    return _fill(it["chain"], amount, tag)


def filter_parts(fid, amount, in_lab, out_lab, tag="f"):
    """把滤镜接成图。返回 [(输入标签, 滤镜串, 输出标签), ...]。

    带 LUT 的滤镜要和原画面按强度混合，所以不能写成一条线性链 ——
    这里拆成 split / lut3d / blend 三段。
    """
    it = BY_ID.get(fid or "none")
    if not it or it["id"] == "none":
        return [(in_lab, "null", out_lab)]
    a = max(0.0, min(1.0, float(amount if amount is not None else 1.0)))
    if a <= 0.001:
        return [(in_lab, "null", out_lab)]

    lut = it.get("lut")
    if lut:
        path = LUT_DIR / lut
        if not path.exists():
            return [(in_lab, "null", out_lab)]
        p = _esc_lut(path)
        if a >= 0.99:
            return [(in_lab, f"lut3d=file='{p}':interp=tetrahedral", out_lab)]
        x, y, z = f"{tag}a", f"{tag}b", f"{tag}c"
        return [
            (in_lab, f"split=2[{x}][{y}]", None),
            (y, f"lut3d=file='{p}':interp=tetrahedral[{z}]", None),
            (f"{x}+{z}", f"blend=all_mode=normal:all_opacity={a:g}", out_lab),
        ]

    return [(in_lab, _fill(it["chain"], a, tag), out_lab)]


def effect_parts(eid, amount, in_lab, out_lab, tag="e"):
    it = BY_ID.get(eid or "none")
    if not it or it["id"] == "none" or not it.get("chain"):
        return [(in_lab, "null", out_lab)]
    a = max(0.0, min(1.0, float(amount if amount is not None else 1.0)))
    if a <= 0.001:
        return [(in_lab, "null", out_lab)]
    return [(in_lab, _fill(it["chain"], a, tag), out_lab)]


def catalog():
    return {
        "ok": True,
        "transitions": TRANSITIONS,
        "filters": FILTERS,
        "effects": EFFECTS,
    }
