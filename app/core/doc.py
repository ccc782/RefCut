#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
工程文档（内核）
================

界面、Agent、渲染都只认这一份文档。文档是纯 JSON，能存成 .refcut。

    {
      "version": 2,
      "name": "我的工程",
      "fps": 30, "width": 1920, "height": 1080,
      "assets": { "a1": {...素材信息...} },
      "tracks": [ {"id":"V1","kind":"video","name":"V1",...}, ... ],
      "clips":  [ {"id":"c1","track":"V1","assetId":"a1",
                   "start":0.0,"srcStart":2.0,"srcEnd":8.0,
                   "speed":1.0,"volume":1.0,...} ],
      "markers":[ {"id":"m1","t":3.2,"label":"转折"} ],
      "revision": 7
    }

规则：
- 片段在时间线上的长度 = (srcEnd - srcStart) / speed，永远现算，不存。
- 同一轨道不重叠；放进去发现叠了就往后推。
- 每个改动都进撤销栈，revision +1。Agent 和界面走同一套操作。
"""

from __future__ import annotations

import copy
import json
import math
import re
import uuid
from pathlib import Path

try:
    from core.alignmeta import norm_caption as _norm_caption_meta
except ImportError:  # 直接跑 app/core/doc.py 时
    from alignmeta import norm_caption as _norm_caption_meta

VERSION = 2
UNDO_LIMIT = 200

VIDEO_KINDS = ("video", "image")
TRACK_ORDER = {"video": 0, "audio": 1, "text": 2}

DEFAULT_TRACKS = [
    {"id": "V1", "kind": "video", "name": "V1"},
    {"id": "A1", "kind": "audio", "name": "A1"},
    {"id": "T1", "kind": "text", "name": "T1"},
]


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _round(x):
    return round(_f(x), 3)


_KF_PROPS = ("x", "y", "scale", "rotate", "opacity", "volume")
_KF_EASE = ("linear", "in", "out", "inout", "back", "hold")


def _norm_keyframes(raw):
    """把关键帧洗成能存能算的形状。

    {"x":[{"t":0,"v":0.5,"e":"linear"}, ...]}
    t 是片段内部秒数，v 是属性值，e 是这一段的缓动。
    坏数据直接丢，不因为一个坏关键帧整条工程读不进来。
    """
    if not isinstance(raw, dict):
        return {}
    out = {}
    for prop in _KF_PROPS:
        keys = raw.get(prop)
        if not isinstance(keys, list) or not keys:
            continue
        clean = []
        for k in keys[:240]:
            if not isinstance(k, dict):
                continue
            try:
                t = float(k.get("t"))
                v = float(k.get("v"))
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(t) and math.isfinite(v)):
                continue
            e = str(k.get("e") or "linear").lower()
            clean.append({"t": round(max(0.0, t), 3), "v": round(v, 4),
                          "e": e if e in _KF_EASE else "linear"})
        if not clean:
            continue
        clean.sort(key=lambda k: k["t"])
        out[prop] = clean
    return out


class DocError(Exception):
    """操作不合法（找不到片段、时间越界之类）。"""


class Doc:
    """一份工程。所有修改都走方法，方法里记撤销。"""

    def __init__(self, data=None):
        self.name = "未命名项目"
        self.fps = 30.0
        self.width = 1920
        self.height = 1080
        self._size_locked = False
        self.assets = {}
        self.tracks = [dict(t) for t in DEFAULT_TRACKS]
        self.clips = []
        self.markers = []
        self.revision = 0
        self.seq = 0
        self._undo = []
        self._redo = []
        # 真正干过什么：Agent 下一轮靠它知道「刚才改到哪一步」，
        # 不依赖模型自己的记忆。只留方法名和时间，不存整份快照。
        self.op_log = []
        if data:
            self.load(data)

    # ------------------------------------------------------------ 读

    @classmethod
    def from_file(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data)

    def load(self, data):
        if not isinstance(data, dict):
            raise DocError("工程文件不是对象")
        version = int(data.get("version") or 1)
        if version < 2:
            data = migrate_v1(data)
        self.name = data.get("name") or "未命名项目"
        self.fps = _f(data.get("fps"), 30.0) or 30.0
        self.width = int(_f(data.get("width"), 1920) or 1920)
        self.height = int(_f(data.get("height"), 1080) or 1080)
        # 载入的工程已经有尺寸，不再被素材覆盖
        self._size_locked = bool(data.get("clips"))
        self.assets = dict(data.get("assets") or {})
        # 老工程 / 剪映导入的素材可能没写 kind，或者把 mp3 记成了 video。
        # 这里按扩展名 + 尺寸补齐，不然音频段会被画成黑屏视频、拖不进音频轨。
        for aid, a in self.assets.items():
            if not isinstance(a, dict):
                continue
            a.setdefault("id", aid)
            self._fix_asset_kind(a)
        tracks = data.get("tracks") or DEFAULT_TRACKS
        self.tracks = [self._norm_track(t) for t in tracks]
        if not self.tracks:
            self.tracks = [dict(t) for t in DEFAULT_TRACKS]
        self.clips = [self._norm_clip(c) for c in (data.get("clips") or [])]
        self.markers = [self._norm_marker(m) for m in (data.get("markers") or [])]
        self.revision = int(_f(data.get("revision"), 0))
        self.seq = int(_f(data.get("seq"), 0))
        for c in self.clips:
            self.seq = max(self.seq, _id_num(c.get("id")))
        for m in self.markers:
            self.seq = max(self.seq, _id_num(m.get("id")))
        self._undo, self._redo = [], []
        self._ensure_tracks()
        return self

    def snapshot(self):
        """给界面 / 存档用的完整 JSON（片段带算好的 duration）。"""
        return {
            "version": VERSION,
            "name": self.name,
            # 轨道 / 帧率在存档时先归一化：不然「存一次、读一次」之后
            # tracks 里会凭空多出 muted/volume 默认字段，工程 JSON 前后不一致，
            # 撤销比较和 diff 都会误报。
            "fps": round(float(self.fps or 30.0), 3),
            "width": self.width,
            "height": self.height,
            "assets": copy.deepcopy(self.assets),
            "tracks": [self._norm_track(t) for t in self.tracks],
            "clips": [self._out_clip(c) for c in self.clips],
            "markers": copy.deepcopy(self.markers),
            "revision": self.revision,
            "seq": self.seq,
            "duration": self.duration(),
        }

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=1),
                        encoding="utf-8")
        return str(path)

    # ------------------------------------------------------------ 基本属性

    def duration(self):
        end = 0.0
        for c in self.clips:
            end = max(end, c["start"] + clip_duration(c))
        return _round(end)

    def track(self, track_id):
        for t in self.tracks:
            if t["id"] == track_id:
                return t
        return None

    def clip(self, clip_id):
        for c in self.clips:
            if c["id"] == clip_id:
                return c
        return None

    def clips_on(self, track_id):
        return sorted([c for c in self.clips if c["track"] == track_id],
                      key=lambda c: c["start"])

    def video_tracks(self):
        return [t for t in self.tracks if t["kind"] == "video"]

    def asset(self, asset_id):
        return self.assets.get(asset_id)

    # ------------------------------------------------------------ 素材

    def add_asset(self, path, info=None, asset_id=None):
        """登记一个素材。同一个路径只登记一次。"""
        path = str(path)
        for aid, a in self.assets.items():
            if a.get("path") == path:
                if info:
                    a.update({k: v for k, v in info.items() if v is not None})
                self._fix_asset_kind(a)
                return a
        info = dict(info or {})
        aid = asset_id or self._new_id("a")
        info.update({"id": aid, "path": path,
                     "name": info.get("name") or Path(path).name})
        self._fix_asset_kind(info)
        self.assets[aid] = info

        # 第一个视频素材决定工程分辨率（用户要求"不要动尺寸"）
        if not self.clips and info.get("width") and info.get("height"):
            if self.width == 1920 and self.height == 1080 and not self._size_locked:
                self.width = int(info["width"])
                self.height = int(info["height"])
                if info.get("fps"):
                    self.fps = float(info["fps"])
                self._size_locked = True

        self._touch()
        return info

    def asset_for(self, path):
        for a in self.assets.values():
            if a.get("path") == str(path):
                return a
        return None

    def asset_usage(self, asset_id):
        """这条素材在时间线上被几段引用。删素材前要先问这个。"""
        return [c for c in self.clips if c.get("assetId") == asset_id]

    def remove_assets(self, ids, drop_clips=False):
        """从媒体池移除素材。

        默认只从池子里拿掉，不动时间线；时间线上还引用它的段会变成
        「缺失素材」——这是剪映的行为（素材被删但片段还在，画面空着）。
        传 drop_clips=True 时连引用它的片段一起删。

        返回 {"removed": [aid...], "clips": [被删的片段 id...]}。
        """
        ids = [str(i) for i in (ids or []) if i]
        if not ids:
            return {"removed": [], "clips": []}
        self._push_undo()
        gone, killed = [], []
        main = self.main_track_id()
        killed_main = 0
        for aid in ids:
            if aid not in self.assets:
                continue
            gone.append(aid)
            if drop_clips:
                hit = [c["id"] for c in self.clips if c.get("assetId") == aid]
                if hit:
                    killed_main += sum(1 for c in self.clips
                                       if c["id"] in set(hit) and c["track"] == main)
                    self.clips = [c for c in self.clips
                                  if c["id"] not in set(hit)]
                    killed.extend(hit)
            self.assets.pop(aid, None)
        if not gone:
            self._undo.pop()          # 什么都没删，别留一条空撤销
            return {"removed": [], "clips": []}
        for tid in {c["track"] for c in self.clips}:
            self._resolve(tid)
        # 连画面一起删的时候，字幕 / 音效不能留在画面尽头之外自己播：
        # 用户的原话是「删除了不应该什么也没有吗」。
        # 先重排再清：主轨从 0 起无缝重排会缩短末端，得按新末端判孤儿。
        if drop_clips and killed_main:
            pruned = self._prune_outside_main()
            killed.extend(c["id"] for c in pruned)
            for tid in {c["track"] for c in pruned}:
                self._resolve(tid)
        self._touch()
        return {"removed": gone, "clips": killed}

    @staticmethod
    def _fix_asset_kind(a):
        """把素材的 kind 补对。mp3 这类没宽高的必须落成 audio。

        以前 info() 只看宽高，音频被记成 video，媒体池 0.0s、
        clipAt() 选到它就是黑屏。这里做一次幂等纠正，老工程也能救回来。
        """
        if not isinstance(a, dict):
            return
        ext = Path(str(a.get("path") or "")).suffix.lower()
        image_ext = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
        audio_ext = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma"}
        has_frame = bool(a.get("width")) and bool(a.get("height"))
        if ext in image_ext:
            a["kind"] = "image"
        elif has_frame:
            a["kind"] = "video"
        elif ext in audio_ext or a.get("hasAudio"):
            a["kind"] = "audio"
        elif a.get("kind") not in ("video", "audio", "image"):
            a["kind"] = "video"

    # ------------------------------------------------------------ 轨道

    def add_track(self, kind="video", name=None):
        kind = kind if kind in TRACK_ORDER else "video"
        same = [t for t in self.tracks if t["kind"] == kind]
        prefix = {"video": "V", "audio": "A", "text": "T"}[kind]
        tid = f"{prefix}{len(same) + 1}"
        while self.track(tid):
            tid = f"{prefix}{len(same) + 2}"
        track = {"id": tid, "kind": kind, "name": name or tid}
        self._push_undo()
        self.tracks.append(track)
        self._sort_tracks()
        self._touch()
        return track

    def set_track(self, track_id, **props):
        t = self.track(track_id)
        if not t:
            raise DocError(f"没有轨道 {track_id}")
        allowed = ("name", "muted", "hidden", "locked", "volume")
        changed = {k: v for k, v in props.items() if k in allowed}
        if not changed:
            return t
        self._push_undo()
        t.update(changed)
        self._touch()
        return t

    def set_project(self, **props):
        """工程级设置：画幅、帧率、名称（剪映的「时间线设置」）。"""
        allowed = ("name", "width", "height", "fps")
        changed = {k: v for k, v in props.items() if k in allowed}
        if not changed:
            return False
        self._push_undo()
        if "name" in changed and str(changed["name"]).strip():
            self.name = str(changed["name"]).strip()
        if "width" in changed:
            self.width = max(16, int(_f(changed["width"], self.width)) // 2 * 2)
        if "height" in changed:
            self.height = max(16, int(_f(changed["height"], self.height)) // 2 * 2)
        if "fps" in changed:
            self.fps = max(1.0, min(120.0, _f(changed["fps"], self.fps)))
        # 一旦手动定过画幅，就别再被下一个导入的素材覆盖
        self._size_locked = True
        self._touch()
        return True

    def remove_track(self, track_id):
        t = self.track(track_id)
        if not t:
            raise DocError(f"没有轨道 {track_id}")
        if any(c.get("track") == track_id for c in self.clips):
            raise DocError("轨道上还有片段，先清空再删")
        if len(self.tracks) <= 1:
            raise DocError("至少保留一条轨道")
        self._push_undo()
        self.tracks = [x for x in self.tracks if x["id"] != track_id]
        self._touch()
        return True

    # ------------------------------------------------------------ 片段增删

    def add_clips(self, items, track="V1", start=None):
        """items: [{assetId|srcStart/srcEnd|duration|...}]，返回新片段列表。"""
        if not items:
            return []
        t = self.track(track)
        if not t:
            raise DocError(f"没有轨道 {track}")
        if t.get("locked"):
            raise DocError(f"轨道 {track} 锁住了")
        self._push_undo()
        out, cursor = [], start
        for it in items:
            c = self._norm_clip(it)
            c["id"] = c.get("id") or self._new_id("c")
            c["track"] = track
            if not c.get("assetId") and c.get("path"):
                a = self.add_asset(c["path"])
                c["assetId"] = a["id"]
            if cursor is not None:
                c["start"] = _round(cursor)
                cursor += clip_duration(c)
            self.clips.append(c)
            out.append(c)
        self._resolve(track)
        self._touch()
        return out

    def _with_links(self, ids):
        """把一组片段 id 扩到同一链接组的全部成员。

        剪映的「链接」就是主轨视频和它的声音是一体：动一个另一个跟着动。
        这里用 clip["link"] 当组名，没有 link 的片段互不相干。
        """
        ids = set(_ids(ids))
        groups = {c.get("link") for c in self.clips if c["id"] in ids and c.get("link")}
        if not groups:
            return ids
        for c in self.clips:
            if c.get("link") in groups:
                ids.add(c["id"])
        return ids

    def link_clips(self, ids, group=None):
        """把选中的片段绑成一组；只给一个就是解绑（剪映的链接 / 取消链接）。"""
        picked = [c for c in self.clips if c["id"] in set(_ids(ids))]
        if not picked:
            raise DocError("没有选中片段")
        self._push_undo()
        if len(picked) < 2:
            for c in picked:
                c.pop("link", None)
            self._touch()
            return {"linked": 0, "unlinked": [c["id"] for c in picked]}
        gid = group or self._new_id("k")
        for c in picked:
            c["link"] = gid
        self._touch()
        return {"linked": len(picked), "group": gid}

    def remove_clips(self, ids, ripple=False):
        ids = self._with_links(ids)
        gone = [c for c in self.clips if c["id"] in ids]
        if not gone:
            return []
        self._push_undo()
        self.clips = [c for c in self.clips if c["id"] not in ids]
        if ripple:
            for c in gone:
                self._shift_after(c["track"], c["start"], c["start"] + clip_duration(c),
                                  -clip_duration(c))
        # 主轨删完不留洞：后面的段整体前移（剪映）
        for tid in {c["track"] for c in gone}:
            self._resolve(tid)
        self._touch()
        return gone

    def remove_clips_linked(self, ids, ripple=True, min_keep=0.08):
        """删片段时的联动（剪映的波纹删除）。

        用户看到的问题：删掉画面，字幕和声音还在。根因是只删了那一段，
        其它轨道原地不动——画面往前挤了，字幕还停在老时间点上。

        这里的规则：

        1. 删的是**主轨**片段 → 整条时间线跟着波纹：窗口 [start,end) 从
           每一条轨道上被切掉，窗口之后的段整体左移同样长度。压在窗口里的
           字幕/音效自然一起消失，跨窗口的段被切成两半，长 BGM 只是少那几秒。
        2. 删的是叠加轨（V2 / T1 / A1）→ 只删选中的那几段，不动别人。
        3. 切完剩下的碎片短于 min_keep 就整段丢掉，不留 0.03s 的毛刺。
        4. 全程只压一次 undo，一次 Ctrl+Z 全部回来。

        整轨替换（铺字幕、换素材）继续走 remove_clips，不带联动。
        """
        ids = self._with_links(ids)
        picked = [c for c in self.clips if c["id"] in ids]
        if not picked:
            return []

        main = self.main_track_id()
        windows = []
        if ripple:
            for c in picked:
                if c["track"] == main:
                    a = _f(c.get("start"))
                    windows.append((a, a + clip_duration(c)))
        windows.sort()
        merged = []
        for a, b in windows:
            if merged and a <= merged[-1][1] + 1e-6:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        windows = merged

        main_before = len(self.clips_on(main)) if main else 0
        self._push_undo()
        # 画面之外挂着的音效 / 字幕：落在主轨末端之后，正常剪辑里根本到不了。
        # 只有真的删到画面（windows 非空）才清它们——主轨一缩，这些段就永远
        # 停在画面尽头之外，拖过去只有声音没有画面，正是用户报的毛病。
        # 只删一条字幕、不动画面时不能顺手吃掉整条音效轨，那是越权删除。
        eaten = self._prune_outside_main() if windows else []
        self.clips = [c for c in self.clips if c["id"] not in ids]
        if windows:
            # 主轨由 _resolve 从 0 起无缝重排，波纹它自己会跟上；
            # 这里只处理叠加轨（字幕 / 音效 / 画中画），它们必须手动左移。
            tids = [t["id"] for t in self.tracks
                    if not t.get("locked") and t["id"] != main]
            _eaten, _ = self._cut_windows_on(tids, windows, min_keep=min_keep)
            eaten = eaten + _eaten
            # 画面被删光了，字幕 / 音效就不该还留着出声（用户：「删除了不应该
            # 什么也没有吗」）。只在「删之前有画面、删之后一段不剩」时清空，
            # 纯音频工程不受影响。
            if main and main_before and not self.clips_on(main):
                eaten += [c for c in self.clips if c["id"] not in ids]
                self.clips = []
        for tid in {c["track"] for c in self.clips} | {c["track"] for c in picked}:
            self._resolve(tid)
        # 叠加轨被左移后可能正好落在新的画面尽头（起点 == 新末端）：第一遍
        # 清理用的是删除前的末端，扫不到这种「刚落地」的孤儿，收尾按新末端再扫一次。
        if windows and self.clips_on(main):
            late = self._prune_outside_main()
            if late:
                eaten += late
                for tid in {c["track"] for c in late}:
                    self._resolve(tid)
        self._touch()
        return picked + eaten

    def _main_end(self):
        main = self.main_track_id()
        if not main:
            return 0.0
        end = 0.0
        for c in self.clips_on(main):
            end = max(end, c["start"] + clip_duration(c))
        return _round(end)

    def _prune_outside_main(self, min_keep=0.08):
        """清掉起点在主轨末端之后的孤儿段。不压 undo，由调用方收口。

        只砍「整条都在画面之外」的：起点 >= 主轨末端。跨过末端的（比如从 0
        铺到底的长 BGM）保留，少几秒不等于整条没了。
        """
        main = self.main_track_id()
        if not main:
            return []
        end = self._main_end()
        gone = []
        for c in self.clips:
            if c["track"] == main:
                continue
            t = self.track(c["track"])
            if t and t.get("locked"):
                continue
            if _f(c.get("start")) >= end - 1e-6:
                gone.append(c)
        if not gone:
            return []
        ids = {c["id"] for c in gone}
        self.clips = [c for c in self.clips if c["id"] not in ids]
        return gone

    def prune_outside_main(self):
        """界面入口「清理画面之外的片段」：一条命令清掉孤儿段，可一步撤销。"""
        # 先看有没有可清的：没有就别压 undo（否则 Ctrl+Z 白按一次）
        if not self.orphans_outside_main():
            return []
        self._push_undo()
        gone = self._prune_outside_main()
        if not gone:
            self._undo.pop()          # 竞态：查询后有变，把空撤销点收回
            return []
        for tid in {c["track"] for c in gone}:
            self._resolve(tid)
        self._touch()
        return gone

    def orphans_outside_main(self):
        """只查询不修改：画面之外还挂着几段（给界面提示用）。"""
        main = self.main_track_id()
        if not main:
            return []
        end = self._main_end()
        return [c for c in self.clips
                if c["track"] != main and _f(c.get("start")) >= end - 1e-6]

    def _cut_windows_on(self, tids, rs, min_keep=0.08):
        """把 tids 上落在 rs 区间里的部分切掉，区间之后的段整体左移。

        返回 (整段被吃掉的片段, 动过的片段数)。不压 undo、不 touch，
        由调用方统一收口——这样一次删除只留一个撤销点。
        """
        if not rs:
            return [], 0

        def removed_before(x):
            d = 0.0
            for a, b in rs:
                if x <= a + 1e-9:
                    break
                d += min(x, b) - a
            return d

        eaten, touched = [], 0
        for tid in tids:
            clips = self.clips_on(tid)
            if not clips:
                continue
            out = []
            for c in clips:
                speed = max(0.05, _f(c.get("speed"), 1.0))
                dur = clip_duration(c)
                c0, c1 = c["start"], c["start"] + dur
                src0 = _f(c.get("srcStart"))
                pieces = [(c0, c1)]
                for a, b in rs:
                    nxt = []
                    for p0, p1 in pieces:
                        if b <= p0 + 1e-6 or a >= p1 - 1e-6:
                            nxt.append((p0, p1))
                        else:
                            if a > p0 + 1e-6:
                                nxt.append((p0, a))
                            if b < p1 - 1e-6:
                                nxt.append((b, p1))
                    pieces = nxt
                    if not pieces:
                        break
                if not pieces:
                    eaten.append(c)
                    touched += 1
                    continue
                # 切完只剩一小截毛刺，就当整段被吃掉
                if all(p1 - p0 < min_keep for p0, p1 in pieces):
                    eaten.append(c)
                    touched += 1
                    continue
                pieces = [(p0, p1) for p0, p1 in pieces if p1 - p0 >= min_keep]
                cut = (len(pieces) != 1
                       or abs(pieces[0][0] - c0) > 1e-6
                       or abs(pieces[0][1] - c1) > 1e-6)
                if cut:
                    touched += 1
                for i, (p0, p1) in enumerate(pieces):
                    piece = c if i == 0 else copy.deepcopy(c)
                    if i:
                        piece["id"] = self._new_id("c")
                    if cut:
                        piece["srcStart"] = _round(src0 + (p0 - c0) * speed)
                        piece["srcEnd"] = _round(src0 + (p1 - c0) * speed)
                    piece["start"] = _round(max(0.0, p0 - removed_before(p0)))
                    out.append(piece)
            self.clips = [x for x in self.clips if x["track"] != tid] + out
            self._resolve(tid)
        return eaten, touched

    def move_clips(self, ids, delta=None, to=None, track=None):
        """delta 秒；to 绝对时间；track 换轨。"""
        picked = set(_ids(ids))
        # 链接组一起动，但主轨那一段要单独走「链内换位」逻辑
        ids = self._with_links(picked)
        moved = [c for c in self.clips if c["id"] in ids]
        if not moved:
            return []
        if track:
            t = self.track(track)
            if not t:
                raise DocError(f"没有轨道 {track}")
            if t.get("locked"):
                raise DocError(f"轨道 {track} 锁住了")
            # 视频段不许掉进字幕轨 / 音频轨：类型对不上直接拒绝，别让它凭空消失
            for c in moved:
                src_kind = (self.track(c["track"]) or {}).get("kind")
                if src_kind and t.get("kind") and src_kind != t.get("kind"):
                    raise DocError("视频和字幕不能放到同一条轨道上")
        self._push_undo()
        old_tracks = {c["track"] for c in moved}

        main_moved = [c for c in moved if self._is_main(c["track"])]

        # 主轨上没有空隙，拖一段等于在链里换位置：按落点插回去，整条重排（剪映）
        #
        # 前端拖片段时总会带上 track（= 片段现在所在的轨），以前这里要求
        # track is None，导致「在主轨上左右拖」走进换轨分支 → _resolve 又按
        # 原顺序钉回去 → 用户看到的就是「拖了没反应」。同轨拖动也算换位置。
        same_track = track is not None and len(picked) == 1 \
            and track == self.clip(list(picked)[0]).get("track")
        # 主轨是链，没有「平移 3 秒」这回事——delta 换算成落点，走链内换位
        if delta and main_moved and len(main_moved) == 1 and len(picked) == 1 \
                and (track is None or same_track):
            to = max(0.0, main_moved[0]["start"] + _f(delta))
            track = None if track is None else track
            same_track = True
        if (track is None or same_track) and to is not None and len(main_moved) == 1 \
                and len(picked) == 1:
            c = main_moved[0]
            before = c["start"]
            others = [x for x in self.clips_on(c["track"]) if x["id"] != c["id"]]
            idx = 0
            for x in others:
                if x["start"] + clip_duration(x) / 2 < to:
                    idx += 1
            cursor = 0.0
            for x in others[:idx] + [c] + others[idx:]:
                x["start"] = _round(cursor)
                cursor += clip_duration(x)
            # 链接组跟着走：主轨视频换位后，绑在它身上的声音 / 多机位一起平移
            shift = c["start"] - before
            if shift and c.get("link"):
                for x in self.clips:
                    if x["id"] != c["id"] and x.get("link") == c["link"]:
                        x["start"] = _round(max(0.0, x["start"] + shift))
                for tid in {x["track"] for x in self.clips
                            if x.get("link") == c["link"] and x["id"] != c["id"]}:
                    self._resolve(tid)
            self._touch()
            return moved

        # 链接组整体平移：主轨那一段不许直接给绝对时间（它由 _resolve 决定），
        # 只算一个共同的位移量，套到全组身上。
        shift = None
        if to is not None and main_moved:
            shift = max(0.0, _f(to)) - main_moved[0]["start"]
        elif delta:
            shift = _f(delta)
        for c in moved:
            if shift is not None:
                c["start"] = max(0.0, _round(c["start"] + shift))
            elif to is not None:
                c["start"] = max(0.0, _round(to))
            if track:
                c["track"] = track
        # 旧轨也要重排：从主轨拖走一段，主轨上的空位要补上（剪映不留洞）
        for tid in old_tracks | {c["track"] for c in moved}:
            self._resolve(tid)
        self._touch()
        return moved

    def trim_clip(self, clip_id, side, t, ripple=False):
        """side='in' 拖左边缘到时间线 t；side='out' 拖右边缘。"""
        c = self.clip(clip_id)
        if not c:
            raise DocError(f"没有片段 {clip_id}")
        track = self.track(c["track"])
        if track and track.get("locked"):
            raise DocError(f"轨道 {c['track']} 锁住了")
        a = self._asset_of(c)
        speed = max(0.05, _f(c.get("speed"), 1.0))
        dur = clip_duration(c)
        start_before = c["start"]
        if side == "in":
            new_start = max(0.0, min(_f(t), c["start"] + dur - 0.05))
            delta = new_start - c["start"]
            src_delta = delta * speed
            src_in = _f(c.get("srcStart")) + src_delta
            limit = _f(c.get("srcEnd")) - 0.05
            if src_in < 0:
                src_in = 0.0
            src_in = min(src_in, limit)
            src_delta = src_in - _f(c.get("srcStart"))
            self._push_undo()
            c["srcStart"] = _round(src_in)
            # 主轨的入点被前段末端钉死：只改素材起点（等于改时长），后面的段由 _resolve 整条前移
            if not self._is_main(c["track"]):
                c["start"] = _round(c["start"] + src_delta / speed)
        else:
            new_end = max(c["start"] + 0.05, _f(t))
            want = (new_end - c["start"]) * speed
            src_end = _f(c.get("srcStart")) + want
            if a and a.get("duration"):
                src_end = min(src_end, _f(a["duration"]))
            self._push_undo()
            c["srcEnd"] = _round(max(_f(c.get("srcStart")) + 0.05, src_end))
        self._resolve(c["track"])
        # 链接组跟着裁：主轨视频入点往后挪，绑定的声音起点也要跟着挪
        shift = c["start"] - start_before
        if shift and c.get("link"):
            for x in self.clips:
                if x["id"] != c["id"] and x.get("link") == c["link"]:
                    x["start"] = _round(max(0.0, x["start"] + shift))
                    self._resolve(x["track"])
        self._touch()
        return c

    def split_at(self, t, track=None):
        """在时间线 t 处切开。返回切出来的新片段。"""
        t = _f(t)
        targets = [c for c in self.clips
                   if c["start"] < t - 0.02 < c["start"] + clip_duration(c)
                   and (not track or c["track"] == track)
                   and not (self.track(c["track"]) or {}).get("locked")]
        if not targets:
            return []
        self._push_undo()
        made = []
        for c in targets:
            speed = max(0.05, _f(c.get("speed"), 1.0))
            cut_src = _f(c.get("srcStart")) + (t - c["start"]) * speed
            # 切点落在段首/段尾（含浮点误差）就不切，免得切出 0 长度的空段
            if cut_src - _f(c.get("srcStart")) < 0.02 or _f(c.get("srcEnd")) - cut_src < 0.02:
                continue
            right = copy.deepcopy(c)
            right["id"] = self._new_id("c")
            right["start"] = _round(t)
            right["srcStart"] = _round(cut_src)
            c["srcEnd"] = _round(cut_src)
            # 切出来的两半仍是一体（剪映切开后画面和声音还是同一条）
            if c.get("link"):
                right["link"] = c["link"]
            self.clips.append(right)
            made.append(right)
        for tid in {c["track"] for c in targets}:
            self._resolve(tid)
        self._touch()
        return made

    def duplicate_clips(self, ids, offset=None):
        ids = set(_ids(ids))
        src = [c for c in self.clips if c["id"] in ids]
        if not src:
            return []
        self._push_undo()
        out = []
        for c in src:
            d = copy.deepcopy(c)
            d["id"] = self._new_id("c")
            if offset is None:
                d["start"] = _round(c["start"] + clip_duration(c))
            else:
                d["start"] = _round(max(0.0, c["start"] + _f(offset)))
            self.clips.append(d)
            out.append(d)
        for tid in {c["track"] for c in src}:
            self._resolve(tid)
        self._touch()
        return out

    def set_props(self, ids, **props):
        ids = set(_ids(ids))
        allowed = ("speed", "volume", "opacity", "scale", "x", "y", "text",
                   "reason", "transitionIn", "transitionDuration", "muted", "style",
                   "filter", "filterAmount", "effect", "effectAmount",
                   # 旋转 / 声音进出 / 关键帧：都是数据，撤销一步就回来
                   "rotate", "fadeIn", "fadeOut", "kf",
                   # 花字：每个文字片段可以单独定字体、字号、填充、描边、发光影子、
                   # 字距、对齐、入场动效。都是数据，改完撤销一步就回来。
                   "font", "fontSize", "fill", "stroke", "strokeColor",
                   "shadow", "spacing", "align", "anim", "bold")
        changed = {k: v for k, v in props.items() if k in allowed}
        if not changed:
            return []
        out = [c for c in self.clips if c["id"] in ids]
        if not out:
            return []
        self._push_undo()
        for c in out:
            if "speed" in changed:
                c["speed"] = round(max(0.05, min(10.0, _f(changed["speed"], 1.0))), 3)
            for k in changed:
                if k == "speed":
                    continue
                if k in ("volume", "opacity", "scale"):
                    c[k] = round(max(0.0, _f(changed[k], 1.0)), 3)
                elif k in ("filterAmount", "effectAmount"):
                    c[k] = round(max(0.0, min(1.0, _f(changed[k], 1.0))), 3)
                elif k == "transitionDuration":
                    c[k] = round(max(0.0, min(2.0, _f(changed[k], 0.0))), 3)
                elif k in ("x", "y"):
                    c[k] = round(_f(changed[k], 0.5), 4)
                elif k == "fontSize":
                    c[k] = int(max(8, min(400, _f(changed[k], 48))))
                elif k == "stroke":
                    c[k] = round(max(0.0, min(40.0, _f(changed[k], 2.0))), 2)
                elif k == "shadow":
                    c[k] = round(max(0.0, min(40.0, _f(changed[k], 0.0))), 2)
                elif k == "spacing":
                    c[k] = round(max(-20.0, min(60.0, _f(changed[k], 0.0))), 2)
                elif k == "align":
                    c[k] = int(max(1, min(9, int(_f(changed[k], 2)))))
                elif k in ("fill", "strokeColor"):
                    m = re.fullmatch(r"#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})",
                                     str(changed[k] or "").strip())
                    if m:
                        h = m.group(1)
                        if len(h) == 3:
                            h = "".join(ch * 2 for ch in h)
                        c[k] = "#" + h.upper()
                elif k == "anim":
                    a = str(changed[k] or "none").strip().lower()
                    c[k] = a if a in ("none", "pop", "slide", "boom", "fade") else "none"
                elif k == "bold":
                    c[k] = bool(changed[k])
                elif k == "font":
                    c[k] = str(changed[k] or "").strip()[:100]
                elif k == "rotate":
                    c[k] = round(max(-180.0, min(180.0, _f(changed[k], 0.0))), 2)
                elif k in ("fadeIn", "fadeOut"):
                    c[k] = round(max(0.0, _f(changed[k], 0.0)), 3)
                elif k == "kf":
                    kf = _norm_keyframes(changed[k])
                    if kf:
                        c[k] = kf
                    else:
                        c.pop("kf", None)
                else:
                    c[k] = changed[k]
        for tid in {c["track"] for c in out}:
            self._resolve(tid)
        self._touch()
        return out


    def close_gaps(self, track=None):
        """把同一轨道的片段首尾相接，去掉空白。"""
        tids = [track] if track else [t["id"] for t in self.tracks]
        self._push_undo()
        for tid in tids:
            cursor = 0.0
            for c in self.clips_on(tid):
                c["start"] = _round(cursor)
                cursor += clip_duration(c)
        self._touch()

    def cut_ranges(self, ranges, tracks=None):
        """按时间区间把片段剪掉，后面的整体前移（剪映的波纹删除）。

        ranges 用时间线时间（秒）。一条片段被切中时拆成两段，
        落进区间里的那截直接扔掉，后面的补上来，不留洞。
        一次 _push_undo，撤销一步就回来。

        默认作用在**全部未锁定轨**（画面 / 声音 / 字幕 / 叠加轨）——
        剪口播剪掉一句气口，字幕必须跟着走，否则剪完字幕整条错位。
        """
        rs = []
        for a, b in (ranges or []):
            a, b = _f(a), _f(b)
            if b - a > 0.02:
                rs.append((max(0.0, a), b))
        rs.sort()
        if not rs:
            return 0

        if tracks:
            tids = [t for t in tracks if self.track(t)]
        else:
            tids = [t["id"] for t in self.tracks if not t.get("locked")]
        if not tids:
            return 0

        self._push_undo()
        # 口播剪的是语音缝隙，碎片阈值放低到 0.02——0.08 会把正常短字幕当毛刺丢掉。
        _eaten, changed = self._cut_windows_on(tids, rs, min_keep=0.02)
        for tid in tids:
            self._resolve(tid)
        self._touch()
        return changed

    # ------------------------------------------------------------ 标记

    def add_marker(self, t, label=""):
        self._push_undo()
        m = {"id": self._new_id("m"), "t": _round(max(0.0, _f(t))), "label": label}
        self.markers.append(m)
        self.markers.sort(key=lambda x: x["t"])
        self._touch()
        return m

    def remove_marker(self, marker_id):
        before = len(self.markers)
        self._push_undo()
        self.markers = [m for m in self.markers if m["id"] != marker_id]
        if len(self.markers) != before:
            self._touch()

    # ------------------------------------------------------------ 撤销

    def undo(self):
        if not self._undo:
            return False
        self._redo.append(self._state())
        self._restore(self._undo.pop())
        self.revision += 1
        return True

    def redo(self):
        if not self._redo:
            return False
        self._undo.append(self._state())
        self._restore(self._redo.pop())
        self.revision += 1
        return True

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    # ------------------------------------------------------------ 查询

    def clip_at(self, t, track=None):
        for c in self.clips_on(track) if track else self.clips:
            if c["start"] <= t < c["start"] + clip_duration(c):
                return c
        return None

    def summary(self, max_clips=80):
        """给 Agent 看的一页纸。"""
        lines = [f"工程：{self.name}  {self.width}×{self.height}  "
                 f"{self.fps:g}fps  总长 {self.duration():.2f}s  "
                 f"版本 r{self.revision}"]
        assets = list(self.assets.values())
        if assets:
            lines.append("素材：")
            for a in assets[:20]:
                lines.append(f"  {a['id']} {a.get('name')} "
                             f"{_f(a.get('duration')):.1f}s "
                             f"{a.get('width')}×{a.get('height')}")
        lines.append("轨道：")
        for t in self.tracks:
            n = len(self.clips_on(t["id"]))
            flags = []
            if t.get("muted"):
                flags.append("静音")
            if t.get("locked"):
                flags.append("锁定")
            lines.append(f"  {t['id']} {t['kind']} {n} 段"
                         + (" " + "/".join(flags) if flags else ""))
        lines.append("片段（id 轨道 起-止 时长 素材内起止）：")
        for c in sorted(self.clips, key=lambda c: (c["track"], c["start"]))[:max_clips]:
            txt = f"「{c['text']}」" if c.get("text") else ""
            lines.append(
                f"  {c['id']} {c['track']} {c['start']:.2f}-"
                f"{c['start'] + clip_duration(c):.2f} "
                f"({clip_duration(c):.2f}s) 源 {_f(c.get('srcStart')):.2f}-"
                f"{_f(c.get('srcEnd')):.2f} 速度{c.get('speed', 1):g}"
                f"{txt}")
        if len(self.clips) > max_clips:
            lines.append(f"  …还有 {len(self.clips) - max_clips} 段")
        if self.markers:
            lines.append("标记：" + "、".join(
                f"{m['t']:.2f}s {m.get('label', '')}".strip()
                for m in self.markers[:20]))
        return "\n".join(lines)

    # ------------------------------------------------------------ 内部

    def _state(self):
        return {"clips": copy.deepcopy(self.clips),
                "tracks": copy.deepcopy(self.tracks),
                "markers": copy.deepcopy(self.markers),
                "assets": copy.deepcopy(self.assets),
                "seq": self.seq}

    def _restore(self, st):
        self.clips = st["clips"]
        self.tracks = st["tracks"]
        self.markers = st["markers"]
        self.assets = st["assets"]
        self.seq = st["seq"]

    def _push_undo(self):
        self._undo.append(self._state())
        if len(self._undo) > UNDO_LIMIT:
            self._undo.pop(0)
        self._redo = []

    def _touch(self):
        self.revision += 1
        try:
            import sys as _sys
            import time as _time
            frame = _sys._getframe(1)
            name = frame.f_code.co_name
            if name.startswith("_"):
                name = frame.f_back.f_code.co_name if frame.f_back else name
            now = _time.time()
            log = self.op_log
            if log and log[-1].get("op") == name and now - log[-1].get("t", 0) < 0.25:
                log[-1]["n"] = int(log[-1].get("n", 1)) + 1
                log[-1]["revision"] = self.revision
            else:
                log.append({"op": name, "t": now, "revision": self.revision, "n": 1})
                if len(log) > 60:
                    del log[: len(log) - 60]
        except Exception:
            pass

    def _new_id(self, prefix):
        self.seq += 1
        return f"{prefix}{self.seq}"

    def _sort_tracks(self):
        self.tracks.sort(key=lambda t: TRACK_ORDER.get(t.get("kind"), 9))

    def _ensure_tracks(self):
        if not self.video_tracks():
            self.tracks.insert(0, {"id": "V1", "kind": "video", "name": "V1"})
        kinds = {t["kind"] for t in self.tracks}
        for d in DEFAULT_TRACKS:
            if d["kind"] not in kinds:
                self.tracks.append(dict(d))
        for c in self.clips:
            if not self.track(c["track"]):
                kind = "text" if c.get("text") else "video"
                same = [t for t in self.tracks if t["kind"] == kind]
                tid = f"{'T' if kind == 'text' else 'V'}{len(same) + 1}"
                self.tracks.append({"id": tid, "kind": kind, "name": tid})
                c["track"] = tid
        self._sort_tracks()

    def _norm_track(self, t):
        kind = t.get("kind") or "video"
        if kind not in TRACK_ORDER:
            kind = "video"
        tid = str(t.get("id") or t.get("name") or "V1")
        return {"id": tid, "kind": kind, "name": t.get("name") or tid,
                "muted": bool(t.get("muted")),
                "hidden": bool(t.get("hidden")),
                "locked": bool(t.get("locked")),
                "volume": round(_f(t.get("volume"), 1.0), 3)}

    def _norm_clip(self, c):
        c = dict(c or {})
        src_in = _f(c.get("srcStart", c.get("in", 0.0)))
        src_out = _f(c.get("srcEnd", c.get("out")))
        if not src_out:
            dur = _f(c.get("duration"))
            src_out = src_in + dur if dur else src_in + 1.0
        speed = round(max(0.05, _f(c.get("speed"), 1.0)), 3)
        if src_out <= src_in:
            src_out = src_in + 0.05
        out = {
            "id": c.get("id") or "",
            "track": c.get("track") or "V1",
            "assetId": c.get("assetId") or "",
            "start": round(max(0.0, _f(c.get("start"))), 3),
            "srcStart": round(src_in, 3),
            "srcEnd": round(src_out, 3),
            "speed": speed,
            "volume": round(_f(c.get("volume"), 1.0), 3),
            "opacity": round(_f(c.get("opacity"), 1.0), 3),
            "scale": round(_f(c.get("scale"), 1.0), 3),
            "x": round(_f(c.get("x"), 0.5), 4),
            "y": round(_f(c.get("y"), 0.5), 4),
            "text": c.get("text") or "",
            "page": c.get("page") or "",           # .motion 页面路径
            "pageParams": c.get("pageParams") or {},
            "style": c.get("style") or ("subtitle" if c.get("text") else ""),
            "reason": c.get("reason") or "",
            "transitionIn": c.get("transitionIn") or "cut",
            "transitionDuration": round(_f(c.get("transitionDuration"), 0.0), 3),
            # 素材库：调色 / 氛围。id 对应 core/library.py，amount 0–1
            "filter": c.get("filter") or "none",
            "filterAmount": round(_f(c.get("filterAmount"), 1.0), 3),
            "effect": c.get("effect") or "none",
            "effectAmount": round(_f(c.get("effectAmount"), 1.0), 3),
            # 画面旋转（度，顺时针）。以前只能缩放和挪位置，转不了。
            "rotate": round(max(-180.0, min(180.0, _f(c.get("rotate"), 0.0))), 2),
            # 声音进出：独立音频轨和视频自带的声音都认这两个字段。
            "fadeIn": round(max(0.0, _f(c.get("fadeIn"), 0.0)), 3),
            "fadeOut": round(max(0.0, _f(c.get("fadeOut"), 0.0)), 3),
        }
        # 关键帧：{"x":[{"t":0,"v":0.5,"e":"linear"}], ...}
        # 老工程没这个键，读进来也不会凭空多一个空对象。
        kf = _norm_keyframes(c.get("kf"))
        if kf:
            out["kf"] = kf
        for k in ("muted", "path", "name"):
            if k in c:
                out[k] = c[k]
        # 剪辑决策溯源：片段必须能指回 plan / 事件 / 源素材。
        # 这些字段以前会被 _norm_clip 丢掉，重新打开工程就查不到来源。
        for k in ("planId", "sourceId", "eventId", "role", "decision", "importance"):
            if c.get(k) not in (None, ""):
                out[k] = c[k]
        if c.get("eventIds"):
            out["eventIds"] = [str(x) for x in (c.get("eventIds") or []) if x]
        # 链接组：同一 link 的片段（画面 + 声音 / 多机位）一起移动、一起裁、
        # 一起删。剪映里叫「链接」，主轨视频和它的音轨就是这个关系。
        if c.get("link"):
            out["link"] = str(c["link"])
        # 花字精细样式：只在片段自己设过的时候才写进去，
        # 没设过的照旧吃 style 预设，存档里也不会多出一堆空字段。
        for k in ("font", "fill", "strokeColor", "anim"):
            if c.get(k):
                out[k] = str(c[k])
        for k in ("fontSize", "stroke", "shadow", "spacing", "align"):
            if c.get(k) is not None:
                out[k] = c[k]
        if c.get("bold"):
            out["bold"] = True
        # 字幕的字符级对齐来源：预览/导出只读 start/duration，
        # 但 Agent、字幕重排和验收要能追到每个字来自哪一段。
        cap = _norm_caption(c.get("caption"))
        if cap:
            out["caption"] = cap
        # 第 113 轮：字幕 / 花字与音频的强绑定。这些字段必须能存能读，
        # 否则重新打开工程就只剩 start/text，追不回是哪句 ASR。
        for k in ("subtitleId", "utteranceId", "sourceMediaId",
                  "textCorrectedFrom"):
            if c.get(k):
                out[k] = str(c[k])
        # 用户手改过的字幕要能存下来。以前这个标记只在内存里，重开工程就
        # 丢了，下一次字幕重排会把人工修改覆盖掉。
        if c.get("manual"):
            out["manual"] = True
        for k in ("sourceStart", "sourceEnd", "timelineStart", "timelineEnd",
                  "outputStart", "outputEnd"):
            if c.get(k) is not None:
                out[k] = round(_f(c.get(k)), 3)
        if c.get("captionAnchor"):
            ca = c.get("captionAnchor")
            if isinstance(ca, dict):
                out["captionAnchor"] = {
                    "status": str(ca.get("status") or ""),
                    "matchScore": ca.get("matchScore"),
                    "segmentIndex": ca.get("segmentIndex"),
                    "charStart": ca.get("charStart"),
                    "charEnd": ca.get("charEnd"),
                }
        return out

    def _norm_marker(self, m):
        out = {"id": m.get("id") or self._new_id("m"),
               "t": round(max(0.0, _f(m.get("t"))), 3),
               "label": m.get("label") or ""}
        for k in ("planId", "eventId", "kind"):
            if m.get(k):
                out[k] = str(m[k])
        return out

    def _out_clip(self, c):
        d = copy.deepcopy(c)
        d["duration"] = clip_duration(c)
        d["end"] = _round(c["start"] + clip_duration(c))
        a = self.assets.get(c.get("assetId") or "")
        if a:
            d["assetName"] = a.get("name")
            d["assetPath"] = a.get("path")
            d["assetDuration"] = a.get("duration")
        return d

    def _asset_of(self, clip):
        return self.assets.get(clip.get("assetId") or "")

    def main_track_id(self):
        """主轨：显式标了 main 的视频轨，否则第一条视频轨（剪映的 V1）。"""
        for t in self.tracks:
            if t.get("main") and t.get("kind") == "video":
                return t["id"]
        for t in self.tracks:
            if t.get("kind") == "video":
                return t["id"]
        return None

    def _is_main(self, track_id):
        return track_id is not None and track_id == self.main_track_id()

    def _resolve(self, track_id):
        """同一轨道排好、不重叠。

        主轨是无隙链（剪映）：前段末端钉住后段的入点，整条从 0 起排，
        中间不留空——改前段长度，后面整条跟着前移。
        """
        items = self.clips_on(track_id)
        if self._is_main(track_id):
            cursor = 0.0
            for c in items:
                if abs(c["start"] - cursor) > 1e-6:
                    c["start"] = _round(cursor)
                cursor = c["start"] + clip_duration(c)
            return
        prev_end = -1.0
        for c in items:
            if c["start"] < prev_end - 1e-6:
                c["start"] = _round(prev_end)
            prev_end = c["start"] + clip_duration(c)

    def _shift_after(self, track_id, a, b, delta):
        for c in self.clips_on(track_id):
            if c["start"] >= b - 1e-6:
                c["start"] = _round(max(0.0, c["start"] + delta))


# ---------------------------------------------------------------- 工具函数

def clip_duration(c):
    speed = max(0.05, _f(c.get("speed"), 1.0))
    return _round(max(0.0, (_f(c.get("srcEnd")) - _f(c.get("srcStart"))) / speed))


def _norm_caption(cap):
    """字幕条上的字符级对齐信息。旧工程没有它，读进来就是空。

    第 96 轮起统一走 alignmeta：status/method/confidence/estimatedTime/
    reason/alignmentReason 全部保留，不再在存档这一步丢字段。
    """
    return _norm_caption_meta(cap)


def _ids(ids):
    if isinstance(ids, (str, int)):
        return [str(ids)]
    return [str(i) for i in (ids or [])]


def _id_num(x):
    if not x:
        return 0
    digits = "".join(ch for ch in str(x) if ch.isdigit())
    return int(digits) if digits else 0


def migrate_v1(data):
    """老 .refcut（单轨 clips + source）升成 v2 文档。"""
    tl = data.get("timeline") if isinstance(data.get("timeline"), dict) else data
    clips = tl.get("clips") or []
    source = data.get("srcPath") or tl.get("source") or ""
    ref = data.get("refPath") or tl.get("reference") or ""
    doc = {
        "version": VERSION,
        "name": data.get("name") or "导入的工程",
        "fps": tl.get("fps") or 30,
        "width": tl.get("width") or 1920,
        "height": tl.get("height") or 1080,
        "assets": {},
        "tracks": [dict(t) for t in DEFAULT_TRACKS],
        "clips": [],
        "markers": [],
        "revision": 0,
    }
    aid = "a1"
    if source:
        doc["assets"][aid] = {
            "id": aid, "path": source, "name": Path(source).name,
            "duration": tl.get("duration"),
            "width": tl.get("width"), "height": tl.get("height"),
            "fps": tl.get("fps"), "hasAudio": tl.get("hasAudio", True),
            "role": "source",
        }
    if ref:
        doc["assets"]["a2"] = {
            "id": "a2", "path": ref, "name": Path(ref).name, "role": "reference",
        }
    for i, c in enumerate(clips, 1):
        doc["clips"].append({
            "id": f"c{i}",
            "track": "V1",
            "assetId": aid,
            "start": _f(c.get("start")),
            "srcStart": _f(c.get("srcStart", c.get("in"))),
            "srcEnd": _f(c.get("srcEnd", c.get("out"))),
            "speed": _f(c.get("speed"), 1.0),
            "reason": c.get("reason") or "",
            "transitionIn": c.get("transitionIn") or "cut",
        })
    return doc
