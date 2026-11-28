#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
剪映草稿导出
============

把 RefCut 的工程文档（core/doc.py）写成剪映 11.6 能认的草稿目录。

字段口径全部对着 `jianying-rea-package/.../draft/JSON-MAPPING.md`（实测值）：
  * 时间单位：剪映 JSON 用微秒，RefCut 用秒 → ×1e6
  * 轨道：type = video / audio / text；主轨 render_index=0，文字层 14000
  * 视频段 material_id → materials.videos[].id
  * 段额外引用 extra_material_refs[0] → materials.speeds[].id
  * 文字 material content 是一层内嵌 JSON 字符串

落盘形态（报告 §3.5 实测结论）：`Timelines/<id>/draft_content.json` 可以是明文
JSON，剪映引擎照读不误、写回还是明文。所以这里一律写明文，不碰 AES。

用法：
    from core import jianying
    r = jianying.export(doc, out_dir, cover="")   # out_dir = 草稿文件夹本身
"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path

from core import media as coremedia

US = 1_000_000

VIDEO_TRACK_RENDER = 0
TEXT_TRACK_RENDER = 14000

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
]

# 剪映 11.6 draft_info.json 实测的 45 张素材表（顺序照抄，空表也要写）
MATERIAL_TABLES = [
    "ai_translates", "audio_balances", "audio_effects", "audio_fades",
    "audio_track_indexes", "audios", "beats", "canvases", "chromas",
    "color_curves", "common_mask", "digital_humans", "drafts", "effects",
    "flowers", "green_screens", "handwrites", "hsl", "images",
    "log_color_wheels", "loudnesses", "manual_deformations",
    "material_animations", "material_colors", "multi_language_refs",
    "placeholders", "plugin_effects", "primary_color_wheels",
    "realtime_denoises", "shapes", "smart_crops", "smart_relights",
    "sound_channel_mappings", "speeds", "stickers", "tail_leaders",
    "text_templates", "texts", "time_marks", "transitions", "video_effects",
    "video_trackings", "videos", "vocal_beautifys", "vocal_separations",
]


def _font_path():
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return p
    return ""


def _us(sec):
    return int(round(max(0.0, float(sec or 0)) * US))


def _hex_rgb(color):
    """#RRGGBB → [r,g,b] 0-1（剪映 content.styles 里用的是浮点三分量）"""
    c = (color or "#FFFFFF").lstrip("#")
    if len(c) != 6:
        c = "FFFFFF"
    return [round(int(c[i:i + 2], 16) / 255.0, 4) for i in (0, 2, 4)]


def _clip_volume(c):
    return max(0.0, min(1.0, float(c.get("volume", 1.0) or 0.0)))


def _clip_span(c):
    """片段时间线时长。doc 里没有 duration 键（由 _out_clip 现算），
    所以不能读 c["duration"]——字幕段曾因此全被写成 0.4 秒。"""
    s, e = _src_range(c)
    speed = max(0.05, float(c.get("speed") or 1.0))
    return max(0.05, (e - s) / speed)


def _src_range(c):
    s = float(c.get("srcStart") or 0.0)
    e = float(c.get("srcEnd") or 0.0)
    if e <= s:
        e = s + max(0.05, float(c.get("duration") or 0.05))
    return s, e


# ---------------------------------------------------------------- 素材表

def _video_material(a, mid):
    dur = float(a.get("duration") or 0.0)
    return {
        "id": mid,
        "material_id": mid,
        "local_material_id": "",
        "material_name": a.get("name") or Path(a.get("path") or "").name,
        "path": a.get("path") or "",
        "media_path": "",
        "type": "video",
        "duration": _us(dur),
        "width": int(a.get("width") or 1920),
        "height": int(a.get("height") or 1080),
        "category_id": "",
        "category_name": "local",
        "check_flag": 63487,
        "audio_fade": None,
        "crop": {
            "upper_left_x": 0, "upper_left_y": 0,
            "upper_right_x": 1, "upper_right_y": 0,
            "lower_left_x": 0, "lower_left_y": 1,
            "lower_right_x": 1, "lower_right_y": 1,
        },
        "crop_ratio": "free",
        "crop_scale": 1,
    }


def _audio_material(a, mid):
    dur = float(a.get("duration") or 0.0)
    return {
        "id": mid,
        "material_id": mid,
        "local_material_id": "",
        "material_name": a.get("name") or Path(a.get("path") or "").name,
        "path": a.get("path") or "",
        "type": "audio",
        "duration": _us(dur),
        "name": a.get("name") or "",
        "category_name": "local",
        "check_flag": 3,
        "music_id": "",
        "sound_channel_mappings": [],
        "wave_points": [],
        "source_platform": 0,
        "audio_fade": None,
        "request_id": "",
        "team_id": "",
    }


def _text_material(text, mid, size=6.0, color="#FFFFFF"):
    font = _font_path()
    n = len(text or "")
    content = {
        "styles": [{
            "fill": {"alpha": 1,
                     "content": {"render_type": "solid",
                                 "solid": {"alpha": 1, "color": _hex_rgb(color)}}},
            "font": {"id": "", "path": font},
            "range": [0, n],
            "size": size,
        }],
        "text": text or "",
    }
    return {
        "id": mid,
        "type": "text",
        "content": json.dumps(content, ensure_ascii=False),
        "alignment": 1,
        "typesetting": 0,
        "letter_spacing": 0,
        "line_spacing": 0.02,
        "line_feed": 1,
        "line_max_width": 0.82,
        "force_apply_line_max_width": True,
        "check_flag": 7,
        "global_alpha": 1,
        "font_size": size,
        "font_path": font,
        "font_title": "none",
        "text_color": color,
        "text_alpha": 1,
        "text_size": 30,
        "layer_weight": 1,
        "initial_scale": 1,
        "inner_padding": -1,
        "fixed_width": -1,
        "fixed_height": -1,
        "background_alpha": 1,
        "background_height": 0.14,
        "background_width": 0.14,
        "border_alpha": 1,
        "border_width": 0.08,
        "multi_language_current": "none",
        "combo_info": {"text_templates": []},
        "words": {"end_time": [], "start_time": [], "text": []},
        "current_words": {"end_time": [], "start_time": [], "text": []},
    }


def _speed_material(speed, mid):
    return {"id": mid, "type": "speed", "speed": round(float(speed or 1.0), 4),
            "mode": 0, "curve_speed": None}


def _anim_material(mid):
    return {"id": mid, "type": "sticker_animation",
            "multi_language_current": "none", "animations": []}


# ---------------------------------------------------------------- 段

def _video_segment(c, mid, speed_id, seg_id):
    s, e = _src_range(c)
    speed = max(0.05, float(c.get("speed") or 1.0))
    tgt_dur = (e - s) / speed
    return {
        "id": seg_id,
        "material_id": mid,
        "extra_material_refs": [speed_id],
        "source_timerange": {"start": _us(s), "duration": _us(e - s)},
        "target_timerange": {"start": _us(c.get("start")), "duration": _us(tgt_dur)},
        "speed": round(speed, 4),
        "volume": _clip_volume(c),
        "last_nonzero_volume": _clip_volume(c),
        "visible": True,
        "reverse": False,
        "is_tone_modify": False,
        "render_index": 0,
        "track_render_index": VIDEO_TRACK_RENDER,
        "track_attribute": 0,
        "common_keyframes": [],
        "keyframe_refs": [],
        "enable_adjust": True,
        "enable_color_curves": True,
        "enable_color_wheels": True,
        "enable_lut": True,
        "enable_color_correct_adjust": False,
        "enable_color_match_adjust": False,
        "enable_smart_color_adjust": False,
        "clip": {
            "alpha": round(float(c.get("opacity", 1.0) or 1.0), 4),
            "flip": {"horizontal": False, "vertical": False},
            "rotation": 0,
            "scale": {"x": round(float(c.get("scale", 1.0) or 1.0), 4),
                      "y": round(float(c.get("scale", 1.0) or 1.0), 4)},
            "transform": {"x": round(float(c.get("x", 0.5)) - 0.5, 4),
                          "y": round(0.5 - float(c.get("y", 0.5)), 4)},
        },
        "uniform_scale": {"on": True, "value": round(float(c.get("scale", 1.0) or 1.0), 4)},
    }


def _audio_segment(c, mid, speed_id, seg_id):
    s, e = _src_range(c)
    speed = max(0.05, float(c.get("speed") or 1.0))
    tgt_dur = (e - s) / speed
    return {
        "id": seg_id,
        "material_id": mid,
        "extra_material_refs": [speed_id],
        "source_timerange": {"start": _us(s), "duration": _us(e - s)},
        "target_timerange": {"start": _us(c.get("start")), "duration": _us(tgt_dur)},
        "speed": round(speed, 4),
        "volume": _clip_volume(c),
        "last_nonzero_volume": _clip_volume(c),
        "visible": True,
        "reverse": False,
        "is_tone_modify": False,
        "render_index": 0,
        "track_render_index": 1,
        "track_attribute": 0,
        "common_keyframes": [],
        "keyframe_refs": [],
        "clip": {"alpha": 1.0, "flip": {"horizontal": False, "vertical": False},
                 "rotation": 0, "scale": {"x": 1.0, "y": 1.0},
                 "transform": {"x": 0.0, "y": 0.0}},
        "uniform_scale": {"on": True, "value": 1.0},
        "enable_adjust": False,
        "enable_lut": False,
    }


def _text_segment(c, mid, anim_id, seg_id):
    dur = _clip_span(c)
    start = float(c.get("start") or 0.0)
    return {
        "id": seg_id,
        "material_id": mid,
        "extra_material_refs": [anim_id],
        "source_timerange": None,
        "target_timerange": {"start": _us(start), "duration": _us(dur)},
        "render_timerange": {"start": 0, "duration": _us(dur)},
        "speed": 1.0,
        "volume": 1.0,
        "last_nonzero_volume": 1.0,
        "visible": True,
        "reverse": False,
        "is_tone_modify": False,
        "hdr_settings": None,
        "clip": {"alpha": 1.0, "flip": {"horizontal": False, "vertical": False},
                 "rotation": 0, "scale": {"x": 1.0, "y": 1.0},
                 "transform": {"x": 0.0, "y": -0.8}},
        "uniform_scale": {"on": True, "value": 1.0},
        "render_index": TEXT_TRACK_RENDER,
        "track_render_index": 1,
        "track_attribute": 0,
        "common_keyframes": [],
        "keyframe_refs": [],
        "source": "segmentsourcenormal",
        "template_scene": "default",
        "state": 0,
        "is_loop": False,
        "is_placeholder": False,
        "responsive_layout": {"enable": False, "horizontal_pos_layout": 0,
                              "size_layout": 0, "target_follow": "",
                              "vertical_pos_layout": 0},
        "enable_adjust": False,
        "enable_lut": False,
        "enable_color_curves": True,
        "enable_color_wheels": True,
        "enable_hsl_curves": True,
        "enable_video_mask": True,
        "enable_color_correct_adjust": False,
        "enable_color_match_adjust": False,
        "enable_smart_color_adjust": False,
    }


# ================================================================ 导入
# 剪映草稿 → RefCut Doc。字段口径全部取自真实草稿
# （jianying_rea/crypto/samples/视频切片/draft_info.json）。

def _sec(us):
    return round(max(0.0, float(us or 0)) / float(US), 4)


def _is_plain_json(f):
    """剪映 11.6 的 draft_content.json 是 base64(流密码)，
    首字节是 'A'/'B' 之类的 base64 字符；明文一定以 '{' 开头。"""
    try:
        with open(f, "rb") as fh:
            head = fh.read(64).lstrip()
        return head.startswith(b"{")
    except Exception:
        return False


def _find_draft(path):
    """用户可能选草稿目录、选 draft_info.json、选剪映 Projects 根目录。

    顺序按「能读到的明文」排：
      1. draft_info.json        旧全量格式，明文（CRYPTO.md §七）
      2. draft_content.json     新格式，可能加密；明文才认
      3. subdraft/<uuid>/draft_content.json  实测也是明文
    """
    p = Path(str(path or ""))
    if p.is_file():
        if p.suffix.lower() != ".json":
            return None
        return p if _is_plain_json(p) else None
    if not p.is_dir():
        return None

    for name in ("draft_info.json", "draft_content.json"):
        f = p / name
        if f.is_file() and _is_plain_json(f):
            return f

    for root in (p / "subdraft", p / "Timelines"):
        if not root.is_dir():
            continue
        for sub in sorted(root.iterdir(), key=lambda x: x.name, reverse=True):
            f = sub / "draft_content.json"
            if f.is_file() and _is_plain_json(f):
                return f
    return None


def _text_of(material):
    """剪映把文字塞在一层内嵌 JSON 字符串里。"""
    if not material:
        return ""
    raw = material.get("content") or ""
    if isinstance(raw, dict):
        return str(raw.get("text") or "")
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return str(data.get("text") or "")
    except Exception:
        pass
    return str(raw)


def _style_of(material):
    """按字号/颜色猜 RefCut 的样式名，让预览和导出对得上。"""
    try:
        data = json.loads(material.get("content") or "{}")
    except Exception:
        data = {}
    size = 0.0
    color = []
    try:
        st = (data.get("styles") or [{}])[0]
        size = float(st.get("size") or 0)
        color = st.get("fill", {}).get("content", {}).get("solid", {}).get("color") or []
    except Exception:
        pass
    if size >= 12:
        return "hook"
    if size >= 8:
        return "title"
    if isinstance(color, list) and len(color) == 3:
        r, g, b = color
        if r > 0.75 and g > 0.5 and b < 0.45:
            return "highlight"
    return "subtitle"


def load(path):
    """读剪映草稿，返回 {ok, name, data, path}；不写任何文件。"""
    f = _find_draft(path)
    if not f:
        p = Path(str(path or ""))
        enc = None
        if p.is_dir():
            for name in ("draft_content.json", "draft_info.json"):
                q = p / name
                if q.is_file() and not _is_plain_json(q):
                    enc = q
                    break
        if enc is not None:
            return {"ok": False, "encrypted": True,
                    "error": "这个草稿被剪映加密了（11.6 的草稿 key 走 KMS，不下发到本地）。"
                             "同目录的 subdraft 或 draft_info.json 是明文就能读；"
                             "否则先在剪映里另存一份新草稿再同步。"}
        return {"ok": False, "error": "这里没有剪映草稿（找 draft_content.json）"}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"草稿读不了：{exc}"}
    if not isinstance(data, dict) or "tracks" not in data:
        return {"ok": False, "error": "不是剪映草稿格式（缺 tracks）"}
    return {"ok": True, "data": data, "path": str(f),
            "name": (f.parent.name or "剪映草稿")}


def to_doc(data, doc=None):
    """剪映 draft_content → RefCut Doc。原片不在了就跳过那一段。"""
    from core.doc import Doc

    d = doc or Doc()
    canvas = data.get("canvas_config") or {}
    d.width = int(canvas.get("width") or d.width or 1920)
    d.height = int(canvas.get("height") or d.height or 1080)
    d.fps = float(data.get("fps") or d.fps or 30)

    mats = data.get("materials") or {}
    by_id = {}
    for table in ("videos", "audios", "images"):
        for m in (mats.get(table) or []):
            if m.get("id"):
                by_id[m["id"]] = (table, m)
    texts = {m.get("id"): m for m in (mats.get("texts") or []) if m.get("id")}
    speeds = {m.get("id"): m for m in (mats.get("speeds") or []) if m.get("id")}

    asset_of = {}
    for table, m in by_id.values():
        path = str(m.get("path") or "")
        if not path:
            continue
        key = path.lower()
        if key in asset_of:
            continue
        try:
            info = coremedia.info(path)
        except (OSError, ValueError, KeyError):
            continue
        a = d.add_asset(path, info)
        asset_of[key] = a["id"]

    slot = {"video": "V1", "audio": "A1", "text": "T1"}
    imported = skipped = 0

    for tr in (data.get("tracks") or []):
        kind = tr.get("type")
        target = slot.get(kind)
        if not target or not d.track(target):
            continue
        for seg in (tr.get("segments") or []):
            tgt = seg.get("target_timerange") or {}
            start = _sec(tgt.get("start"))
            dur = _sec(tgt.get("duration"))
            if dur <= 0:
                continue
            if kind == "text":
                m = texts.get(seg.get("material_id"))
                text = _text_of(m).strip()
                if not text:
                    skipped += 1
                    continue
                d.add_clips([{
                    "start": start, "srcStart": 0, "srcEnd": dur,
                    "duration": dur, "text": text,
                    "style": _style_of(m or {}),
                }], track="T1", start=None)
                imported += 1
                continue

            ent = by_id.get(seg.get("material_id"))
            if not ent:
                skipped += 1
                continue
            table, m = ent
            aid = asset_of.get(str(m.get("path") or "").lower())
            if not aid:
                skipped += 1
                continue
            src = seg.get("source_timerange") or {}
            s0 = _sec(src.get("start"))
            sd = _sec(src.get("duration")) or dur
            speed = 1.0
            for rid in (seg.get("extra_material_refs") or []):
                sp = speeds.get(rid)
                if sp and sp.get("speed"):
                    speed = float(sp["speed"])
                    break
            if not speed or speed <= 0:
                speed = float(seg.get("speed") or 1.0) or 1.0
            clip = seg.get("clip") or {}
            scale = clip.get("scale") or {}
            transform = clip.get("transform") or {}
            props = {
                "start": start,
                "srcStart": s0,
                "srcEnd": s0 + sd,
                "speed": speed,
                "volume": float(seg.get("volume", 1.0) or 0.0),
                "opacity": float(clip.get("alpha", 1.0) or 0.0),
                "scale": float(scale.get("x") or 1.0),
                "x": round(0.5 + float(transform.get("x") or 0.0), 4),
                "y": round(0.5 - float(transform.get("y") or 0.0), 4),
                "muted": not bool(seg.get("visible", True)),
            }
            track = "A1" if (kind == "audio" or table == "audio") else "V1"
            d.add_clips([dict(props, assetId=aid)], track=track, start=None)
            imported += 1

    d.name = str(data.get("name") or d.name or "剪映草稿")
    d._touch()
    return {"ok": True, "doc": d, "imported": imported, "skipped": skipped}


# ---------------------------------------------------------------- 总装

def _sig(clip):
    """一段的可比较签名：类型/位置/入出点/文本/素材，用来做同步 diff。"""
    c = clip or {}
    if c.get("text"):
        return ("text", round(float(c.get("start") or 0), 2),
                round(float(c.get("start") or 0) + _clip_span(c), 2),
                str(c.get("text") or "").strip())
    return ("media", c.get("track") or "", round(float(c.get("start") or 0), 2),
            round(float(c.get("srcStart") or 0), 2), round(float(c.get("srcEnd") or 0), 2),
            round(float(c.get("speed") or 1.0), 3), str(c.get("assetId") or ""))


def signatures(doc):
    return [_sig(c) for c in (doc.clips or [])]


def sync(data, doc, keep_name=True):
    """把剪映草稿的剪辑结果同步回现有工程（覆盖轨道 / 片段，保留工程名）。

    同步的是剪辑效果：切点、入出点、速度、音量、透明度、缩放位置、字幕文本。
    转场 / 特效存在 transitions / video_effects 里，RefCut 没有对应字段，跳过并报数量。
    """
    from collections import Counter

    name = doc.name if keep_name else None
    before = signatures(doc)
    tmp = to_doc(data).get("doc")
    if tmp is None:
        return {"ok": False, "error": "草稿解析失败"}
    after = signatures(tmp)
    cb, ca = Counter(before), Counter(after)

    doc.load(tmp.snapshot())
    if name:
        doc.name = name
    doc._touch()

    mats = (data.get("materials") or {})
    skipped_fx = len(mats.get("transitions") or []) + len(mats.get("video_effects") or [])
    return {"ok": True, "doc": doc,
            "stats": {"added": len(list((ca - cb).elements())),
                      "removed": len(list((cb - ca).elements())),
                      "clips": len(doc.clips),
                      "transitions_skipped": skipped_fx}}


def build(doc):
    """RefCut Doc → 剪映 draft_content 字典（明文）。"""
    # 剪映 11.6 的 45 张素材表必须全在（缺表会被引擎规范化时判成不完整）
    mats = {k: [] for k in MATERIAL_TABLES}
    tracks_out = []
    asset_mid = {}
    seq = [0]

    def nid():
        seq[0] += 1
        return uuid.uuid5(uuid.NAMESPACE_OID, f"refcut-{seq[0]}-{time.time()}").hex

    def uid():
        return str(uuid.uuid4()).upper()

    # 素材表：一个 RefCut asset → 一条剪映 material
    for aid, a in (doc.assets or {}).items():
        kind = (a.get("kind") or "video").lower()
        if kind == "audio":
            mid = nid()
            mats["audios"].append(_audio_material(a, mid))
        else:
            mid = nid()
            mats["videos"].append(_video_material(a, mid))
        asset_mid[aid] = mid

    # 轨道：RefCut 的 video/audio/text → 剪映 type
    for t in (doc.tracks or []):
        kind = t.get("kind") or "video"
        clips = [c for c in doc.clips if c.get("track") == t["id"]]
        if kind not in ("video", "audio", "text"):
            continue
        if kind != "video" and not clips:
            continue          # 空轨不写，剪映自己会补
        segs = []
        for c in sorted(clips, key=lambda x: float(x.get("start") or 0)):
            if kind == "text":
                mid = nid()
                mats["texts"].append(_text_material(c.get("text") or "", mid))
                anim = nid()
                mats["material_animations"].append(_anim_material(anim))
                segs.append(_text_segment(c, mid, anim, uid()))
                continue
            aid = c.get("assetId") or ""
            mid = asset_mid.get(aid)
            if not mid:
                continue
            sp = nid()
            mats["speeds"].append(_speed_material(c.get("speed") or 1.0, sp))
            if kind == "audio":
                segs.append(_audio_segment(c, mid, sp, uid()))
            else:
                segs.append(_video_segment(c, mid, sp, uid()))
        tracks_out.append({
            "id": nid(),
            "type": kind,
            "name": "",
            "is_default_name": True,
            "attribute": 0,
            "flag": 0,
            "segments": segs,
        })

    total = 0.0
    for c in (doc.clips or []):
        total = max(total, float(c.get("start") or 0) + _clip_span(c))

    now = int(time.time())
    return {
        "id": str(uuid.uuid4()).upper(),
        "name": "",
        "path": "",
        "source": "default",
        "version": 360000,
        "new_version": "110.0.0",
        "canvas_config": {"width": int(doc.width or 1920),
                          "height": int(doc.height or 1080),
                          "ratio": "original"},
        "fps": float(doc.fps or 30),
        "duration": _us(total),
        "color_space": 0,
        "tracks": tracks_out,
        "materials": mats,
        "config": {
            "adjust_max_index": 1, "attachment_info": [],
            "combination_max_index": 1, "export_range": None,
            "extract_audio_last_index": 1, "lyrics_recognition_id": "",
            "lyrics_sync": True, "lyrics_taskinfo": [],
            "maintrack_adsorb": False, "material_save_mode": 0,
            "multi_language_current": "none", "multi_language_list": [],
            "multi_language_main": "none", "multi_language_mode": "none",
            "original_sound_last_index": 1, "record_audio_last_index": 1,
            "sticker_max_index": 1, "subtitle_keywords_config": None,
            "subtitle_recognition_id": "", "subtitle_sync": True,
            "subtitle_taskinfo": [], "system_font_list": [],
            "video_mute": False, "zoom_info_params": None,
        },
        "platform": {"app_id": 3704, "app_source": "lv",
                     "app_version": "5.9.0", "os": "windows"},
        "last_modified_platform": {"app_id": 3704, "app_source": "lv",
                                   "app_version": "5.9.0", "os": "windows"},
        "keyframes": {"adjusts": [], "audios": [], "effects": [], "filters": [],
                      "handwrites": [], "stickers": [], "texts": [], "videos": []},
        "keyframe_graph_list": [],
        "cover": None,
        "create_time": now,
        "update_time": now,
        "extra_info": None,
        "free_render_index_mode_on": False,
        "render_index_track_mode_on": False,
        "group_container": None,
        "mutable_config": None,
        "relationships": [],
        "retouch_cover": None,
        "static_cover_image_path": "",
        "time_marks": None,
    }


def export(doc, out_dir, name=None, cover=""):
    """把 doc 写成一个剪映草稿目录。返回 {ok, path, files, draft_id}。"""
    out = Path(out_dir)
    name = name or doc.name or "RefCut草稿"
    if out.exists() and any(out.iterdir()):
        # 不覆盖用户已有的草稿：换个后缀
        out = out.with_name(out.name + "-" + time.strftime("%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)

    data = build(doc)
    draft_id = data["id"]
    blob = json.dumps(data, ensure_ascii=False)

    files = []
    root_content = out / "draft_content.json"
    root_content.write_text(blob, encoding="utf-8")
    files.append(str(root_content))

    info = out / "draft_info.json"
    info.write_text(blob, encoding="utf-8")
    files.append(str(info))

    tl_dir = out / "Timelines" / draft_id
    tl_dir.mkdir(parents=True, exist_ok=True)
    tl_content = tl_dir / "draft_content.json"
    tl_content.write_text(blob, encoding="utf-8")
    files.append(str(tl_content))

    (tl_dir / "attachment_editing.json").write_text("{}", encoding="utf-8")
    (tl_dir / "attachment_pc_common.json").write_text("{}", encoding="utf-8")
    (out / "Timelines" / "project.json").write_text(json.dumps({
        "id": draft_id, "name": name, "version": 360000,
    }, ensure_ascii=False), encoding="utf-8")

    layout = out / "timeline_layout.json"
    layout.write_text(json.dumps({
        "activeTimeline": draft_id,
        "dockItems": [{"dockIndex": 0, "ratio": 1,
                       "timelineIds": [draft_id],
                       "timelineNames": ["时间线01"]}],
        "layoutOrientation": 1,
    }, ensure_ascii=False), encoding="utf-8")
    files.append(str(layout))

    meta = {
        "draft_id": draft_id,
        "draft_name": name,
        "draft_root_path": str(out.parent),
        "draft_fold_path": str(out).replace("\\", "/"),
        "draft_cover": "",
        "draft_json_file": str(root_content).replace("\\", "/"),
        "draft_new_version": "110.0.0",
        "draft_timeline_materials_size": 0,
        "draft_type": "",
        "draft_is_invisible": False,
        "tm_draft_create": int(time.time() * 1000000),
        "tm_draft_modified": int(time.time() * 1000000),
        "tm_duration": data["duration"],
    }
    (out / "draft_meta_info.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    (out / "draft_settings").write_text(
        "[General]\r\ncloud_last_modify_platform=windows\r\n"
        f"draft_create_time={int(time.time())}\r\n"
        f"draft_last_edit_time={int(time.time())}\r\n"
        f"draft_timeline_materials_size_={0}\r\n", encoding="utf-8")

    if cover and Path(cover).exists():
        try:
            shutil.copyfile(cover, out / "draft_cover.jpg")
        except Exception:
            pass

    return {"ok": True, "path": str(out), "draft_id": draft_id,
            "files": files, "clips": len(doc.clips),
            "tracks": len(data["tracks"]), "duration": total_seconds(data)}


def make_cover(media_path, out_jpg, at=0.5):
    """从素材抽一帧当草稿封面（剪映列表要这张图）。"""
    try:
        import subprocess
        from core import media as coremedia
        Path(out_jpg).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([coremedia.engine.FFMPEG, "-y", "-v", "error",
                        "-ss", f"{max(0.0, float(at)):.3f}", "-i", str(media_path),
                        "-frames:v", "1", "-vf", "scale=480:-2", str(out_jpg)],
                       capture_output=True, timeout=30)
        return str(out_jpg) if Path(out_jpg).exists() else ""
    except Exception:
        return ""


def total_seconds(data):
    return round(data["duration"] / US, 3)


# ---------------------------------------------------------------- 登记进剪映

def jianying_root():
    p = Path.home() / "AppData" / "Local" / "JianyingPro" / "User Data" / \
        "Projects" / "com.lveditor.draft"
    return p if p.exists() else None


def register(draft_dir, name=None):
    """把草稿目录写进 root_meta_info.json（剪映的明文索引）。"""
    root = jianying_root()
    if not root:
        return {"ok": False, "error": "这台机器上没有装剪映"}
    idx = root / "root_meta_info.json"
    try:
        data = json.loads(idx.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "error": "root_meta_info.json 读不了"}
    draft_dir = Path(draft_dir)
    try:
        content = json.loads((draft_dir / "draft_content.json").read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "error": "draft_content.json 读不了"}
    did = content.get("id")
    store = data.setdefault("all_draft_store", [])
    store[:] = [x for x in store if x.get("draft_id") != did]
    store.append({
        "draft_cover": str(draft_dir / "draft_cover.jpg").replace("\\", "/"),
        "draft_fold_path": str(draft_dir).replace("\\", "/"),
        "draft_id": did,
        "draft_json_file": str(draft_dir / "draft_content.json").replace("\\", "/"),
        "draft_name": name or draft_dir.name,
        "draft_new_version": "110.0.0",
        "draft_root_path": str(root),
        "draft_timeline_materials_size": 0,
        "draft_type": "",
        "draft_is_invisible": False,
        "streaming_edit_draft_ready": True,
        "tm_draft_create": int(time.time() * 1000000),
        "tm_draft_modified": int(time.time() * 1000000),
        "tm_duration": content.get("duration", 0),
    })
    ids = data.setdefault("draft_ids", [])
    if did not in ids:
        ids.append(did)
    bak = idx.with_suffix(".json.bak-refcut")
    if not bak.exists():
        try:
            shutil.copyfile(idx, bak)
        except Exception:
            pass
    idx.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "path": str(idx), "draft_id": did}
