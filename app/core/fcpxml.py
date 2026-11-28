# -*- coding: utf-8 -*-
"""FCPXML 1.9 导出（Final Cut Pro / 达芬奇 / Premiere 通用）。

只做工程结构：主故事线、切点、素材区间、变速、叠加轨、字幕、音频。
主轨按时间顺序排在 spine 上，叠加片段作为 anchored clip 挂在它覆盖的主片段里，
这是 FCPXML 的正式写法（lane 只出现在 anchored item 上）。
转场 / 滤镜 / 特效不硬塞，导过去由对方软件重新加。
"""

from __future__ import annotations

import html
from pathlib import Path

from core.doc import clip_duration


def _fps_parts(fps):
    fps = float(fps or 30)
    for target, num, den in ((29.97, 1001, 30000), (23.976, 1001, 24000),
                             (59.94, 1001, 60000)):
        if abs(fps - target) < 0.02:
            return num, den
    n = max(1, int(round(fps)))
    return 1, n


class _Clock:
    def __init__(self, fps):
        self.num, self.den = _fps_parts(fps)
        self.fps = self.den / self.num

    def frames(self, sec):
        return int(round(max(0.0, float(sec or 0)) * self.fps))

    def at(self, sec):
        n = self.frames(sec)
        return f"{n * self.num}/{self.den}s"

    @property
    def frame_duration(self):
        return f"{self.num}/{self.den}s"


def _uri(path):
    try:
        return Path(path).resolve().as_uri()
    except Exception:
        return "file:///" + str(path).replace("\\", "/")


def _fmt(name, w, h, clock, idx):
    return (f'    <format id="rF{idx}" name="{html.escape(str(name), quote=True)}" '
            f'frameDuration="{clock.frame_duration}" width="{int(w)}" height="{int(h)}"/>')


TITLE_EFFECT = ('    <effect id="rT1" name="Basic Title" '
                'uid=".../Titles.localized/Basic Title.moti"/>')


def build(doc, name=None):
    clock = _Clock(doc.fps)
    total = float(doc.duration())
    w, h = int(doc.width or 1920), int(doc.height or 1080)
    title = name or doc.name or "RefCut 工程"

    used = {}
    for c in doc.clips:
        aid = c.get("assetId") or ""
        used[aid] = max(used.get(aid, 0.0), float(c.get("srcEnd") or 0))

    resources = [_fmt("RefCut", w, h, clock, 1)]
    asset_id = {}
    for i, (aid, a) in enumerate((doc.assets or {}).items(), 1):
        dur = float(a.get("duration") or 0) or used.get(aid, 0) or max(total, 1.0)
        has_v = 1 if (a.get("kind") or "video") != "audio" else 0
        has_a = 0 if a.get("hasAudio") is False else 1
        if has_v:
            aw, ah = int(a.get("width") or w), int(a.get("height") or h)
            fid = "rF1" if (aw, ah) == (w, h) else f"rF{100 + i}"
            if fid != "rF1":
                resources.append(_fmt(f"素材 {i}", aw, ah, clock, 100 + i))
            fmt = f' format="{fid}"'
        else:
            fmt = ""
        rid = f"rA{i}"
        asset_id[aid] = rid
        resources.append(
            f'    <asset id="{rid}" name="{html.escape(str(a.get("name") or Path(str(a.get("path") or "")).name), quote=True)}" '
            f'start="{clock.at(0)}" duration="{clock.at(dur)}" hasVideo="{has_v}" hasAudio="{has_a}"{fmt}>')
        resources.append('      <media-rep kind="original-media" '
                         f'src="{html.escape(_uri(a.get("path") or ""), quote=True)}"/>')
        resources.append('    </asset>')

    v_tracks = [t for t in doc.tracks if t.get("kind") == "video" and doc.clips_on(t["id"])]
    t_tracks = [t for t in doc.tracks if t.get("kind") == "text" and doc.clips_on(t["id"])]
    a_tracks = [t for t in doc.tracks if t.get("kind") == "audio" and doc.clips_on(t["id"])]

    # 主故事线：第一条视频轨；没有视频就用一整段 gap 承载
    primary = []
    if v_tracks:
        primary = sorted(doc.clips_on(v_tracks[0]["id"]), key=lambda c: float(c.get("start") or 0))
    extra = []
    for ti, t in enumerate(v_tracks[1:], start=1):
        for c in doc.clips_on(t["id"]):
            extra.append(("video", ti, c))
    tbase = len(v_tracks)
    for ti, t in enumerate(t_tracks, start=1):
        for c in doc.clips_on(t["id"]):
            extra.append(("text", tbase + ti, c))
    for ti, t in enumerate(a_tracks, start=1):
        for c in doc.clips_on(t["id"]):
            extra.append(("audio", -ti, c))

    used_title = any(k == "text" for k, _l, _c in extra)

    def clip_node(c, lane, rel, dur, indent, src_off=0.0):
        pad = " " * indent
        rid = asset_id.get(c.get("assetId") or "")
        if not rid:
            return None
        speed = max(0.05, float(c.get("speed") or 1.0))
        src_start = float(c.get("srcStart") or 0) + src_off * speed
        inner = ""
        span = dur * speed
        if abs(speed - 1.0) > 0.001:
            inner = (f'{pad}  <timeMap>'
                     f'<timept time="{clock.at(0)}" value="{clock.at(0)}" interp="linear"/>'
                     f'<timept time="{clock.at(dur)}" value="{clock.at(span)}" interp="linear"/>'
                     f'</timeMap>\n')
        attrs = (f'ref="{rid}" lane="{lane}" offset="{clock.at(rel)}" '
                 f'start="{clock.at(src_start)}" duration="{clock.at(dur)}"')
        if inner:
            return f'{pad}<asset-clip {attrs}>\n{inner}{pad}</asset-clip>'
        return f'{pad}<asset-clip {attrs}/>'

    def title_node(c, lane, rel, dur, indent):
        pad = " " * indent
        txt = html.escape(str(c.get("text") or ""), quote=True)
        return (f'{pad}<title ref="rT1" lane="{lane}" offset="{clock.at(rel)}" '
                f'start="{clock.at(0)}" duration="{clock.at(dur)}">\n'
                f'{pad}  <param name="String" key="9999/999166631/999166633/1/100/101" value="{txt}"/>\n'
                f'{pad}</title>')

    def attach(p_start, p_end, indent):
        out = []
        for kind, lane, c in extra:
            cs = float(c.get("start") or 0)
            ce = cs + clip_duration(c)
            seg_s, seg_e = max(cs, p_start), min(ce, p_end)
            if seg_e - seg_s <= 1e-6:
                continue
            rel = seg_s - p_start
            dur = seg_e - seg_s
            src_off = seg_s - cs
            if kind == "text":
                out.append(title_node(c, lane if lane > 0 else 1, rel, dur, indent))
            else:
                node = clip_node(c, lane, rel, dur, indent, src_off)
                if node:
                    out.append(node)
        return out

    spine = []
    cursor = 0.0
    for p in primary:
        ps = float(p.get("start") or 0)
        pe = ps + clip_duration(p)
        if ps > cursor + 1e-6:
            spine.append(f'          <gap offset="{clock.at(cursor)}" duration="{clock.at(ps - cursor)}"/>')
        children = attach(ps, pe, 12)
        rid = asset_id.get(p.get("assetId") or "")
        if not rid:
            cursor = pe
            continue
        speed = max(0.05, float(p.get("speed") or 1.0))
        src_start = float(p.get("srcStart") or 0)
        head = (f'          <asset-clip ref="{rid}" offset="{clock.at(ps)}" '
                f'start="{clock.at(src_start)}" duration="{clock.at(pe - ps)}"')
        if children:
            spine.append(head + ">")
            if abs(speed - 1.0) > 0.001:
                spine.append('            <timeMap>'
                             f'<timept time="{clock.at(0)}" value="{clock.at(0)}" interp="linear"/>'
                             f'<timept time="{clock.at(pe - ps)}" value="{clock.at((pe - ps) * speed)}" interp="linear"/>'
                             '</timeMap>')
            spine.extend(children)
            spine.append('          </asset-clip>')
        elif abs(speed - 1.0) > 0.001:
            spine.append(head + ">")
            spine.append('            <timeMap>'
                         f'<timept time="{clock.at(0)}" value="{clock.at(0)}" interp="linear"/>'
                         f'<timept time="{clock.at(pe - ps)}" value="{clock.at((pe - ps) * speed)}" interp="linear"/>'
                         '</timeMap>')
            spine.append('          </asset-clip>')
        else:
            spine.append(head + "/>")
        cursor = max(cursor, pe)

    if not primary:
        # 没有主视频：整段 gap 承载所有 anchored 片段
        children = attach(0.0, max(total, 0.001), 12)
        if children:
            spine.append(f'          <gap offset="{clock.at(0)}" duration="{clock.at(max(total, 0.001))}">')
            spine.extend(children)
            spine.append('          </gap>')
        else:
            spine.append(f'          <gap offset="{clock.at(0)}" duration="{clock.at(max(total, 0.001))}"/>')

    if cursor < total - 1e-6:
        spine.append(f'          <gap offset="{clock.at(cursor)}" duration="{clock.at(total - cursor)}"/>')

    if not spine:
        spine.append(f'          <gap offset="{clock.at(0)}" duration="{clock.at(max(total, 1.0))}"/>')

    res = ['  <resources>', *resources]
    if used_title:
        res.append(TITLE_EFFECT)
    res.append('  </resources>')

    body = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE fcpxml>',
        '<fcpxml version="1.9">',
        *res,
        '  <library>',
        f'    <event name="{html.escape(title, quote=True)}">',
        f'      <project name="{html.escape(title, quote=True)}">',
        f'        <sequence format="rF1" duration="{clock.at(total)}" tcStart="{clock.at(0)}" tcFormat="NDF">',
        '          <spine>',
        *spine,
        '          </spine>',
        '        </sequence>',
        '      </project>',
        '    </event>',
        '  </library>',
        '</fcpxml>',
    ]
    return "\n".join(body), {"clips": len(doc.clips),
                             "tracks": len(v_tracks) + len(t_tracks) + len(a_tracks),
                             "duration": total, "titles": int(used_title)}


def export(doc, out_path, name=None):
    text, info = build(doc, name)
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return {"ok": True, "path": str(p), "format": "fcpxml", **info}
