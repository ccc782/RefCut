# -*- coding: utf-8 -*-
"""FCP7 XML (xmeml v4) 导出 —— Premiere / 达芬奇 / Vegas 通用。

只写工程结构：素材、切点、多视频轨、字幕（Text generator）、音频轨。
Premiere 打开后可以直接在时间线上接着改。
"""

from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import quote

from core.doc import clip_duration


def _fps_parts(fps):
    fps = float(fps or 30)
    for target, tb, ntsc in ((29.97, 30, True), (23.976, 24, True), (59.94, 60, True)):
        if abs(fps - target) < 0.02:
            return tb, ntsc, fps
    return max(1, int(round(fps))), False, fps


def _rate(tb, ntsc, indent="      "):
    return (f"{indent}<rate>\n{indent}  <timebase>{tb}</timebase>\n"
            f"{indent}  <ntsc>{'TRUE' if ntsc else 'FALSE'}</ntsc>\n{indent}</rate>")


def _sample(width, height, tb, ntsc, indent="        "):
    return "\n".join([
        f"{indent}<samplecharacteristics>",
        f"{indent}  <width>{int(width)}</width>",
        f"{indent}  <height>{int(height)}</height>",
        f"{indent}  <anamorphic>FALSE</anamorphic>",
        f"{indent}  <pixelaspectratio>square</pixelaspectratio>",
        f"{indent}  <fielddominance>none</fielddominance>",
        _rate(tb, ntsc, indent + "  "),
        f"{indent}</samplecharacteristics>",
    ])


def _pathurl(path):
    try:
        return Path(path).resolve().as_uri()
    except Exception:
        return "file://localhost/" + quote(str(path).replace("\\", "/"))


def _esc(s):
    return html.escape(str(s or ""), quote=True)


def build(doc, name=None):
    tb, ntsc, eff = _fps_parts(doc.fps)
    total = float(doc.duration())
    w, h = int(doc.width or 1920), int(doc.height or 1080)
    title = name or doc.name or "RefCut 工程"

    def fr(sec):
        return int(round(max(0.0, float(sec or 0)) * eff))

    used = {}
    for c in doc.clips:
        aid = c.get("assetId") or ""
        used[aid] = max(used.get(aid, 0.0), float(c.get("srcEnd") or 0))

    defs, file_id = {}, {}
    for i, (aid, a) in enumerate((doc.assets or {}).items(), 1):
        dur = float(a.get("duration") or 0) or used.get(aid, 0) or max(total, 1.0)
        fid = f"file-{i}"
        file_id[aid] = fid
        aw, ah = int(a.get("width") or w), int(a.get("height") or h)
        has_v = (a.get("kind") or "video") != "audio"
        has_a = a.get("hasAudio") is not False
        rows = [f'<file id="{fid}">',
                f"  <name>{_esc(a.get('name') or Path(str(a.get('path') or '')).name)}</name>",
                f"  <pathurl>{_esc(_pathurl(a.get('path') or ''))}</pathurl>",
                _rate(tb, ntsc, "  "),
                f"  <duration>{fr(dur)}</duration>"]
        if has_v:
            rows.append("  <media>\n    <video>\n" + _sample(aw, ah, tb, ntsc, "      ") + "\n    </video>\n  </media>")
        if has_a:
            rows.append("  <media>\n    <audio>\n      <samplecharacteristics>"
                        "<depth>16</depth><samplerate>48000</samplerate></samplecharacteristics>"
                        "<channelcount>2</channelcount>\n    </audio>\n  </media>")
        rows.append("</file>")
        defs[fid] = "\n".join(rows)

    def clip_name(c):
        a = doc.assets.get(c.get("assetId") or "") or {}
        return a.get("name") or Path(str(a.get("path") or "")).name or "片段"

    emitted = set()

    def file_node(fid, indent):
        pad = " " * indent
        if fid not in emitted:
            emitted.add(fid)
            return "\n".join(pad + ln for ln in defs[fid].splitlines())
        return f'{pad}<file id="{fid}"/>'

    def clipitem(kind, c, idx, fid, start, end, indent=10):
        pad = " " * indent
        rows = [f'{pad}<clipitem id="clipitem-{kind}-{idx}">',
                f"{pad}  <name>{_esc(c.get('name') or doc.assets.get(c.get('assetId') or '', {}).get('name') or clip_name(c))}</name>",
                f"{pad}  <duration>{fr(clip_duration(c))}</duration>",
                _rate(tb, ntsc, pad + "  "),
                f"{pad}  <start>{start}</start>",
                f"{pad}  <end>{end}</end>",
                f"{pad}  <in>{fr(c.get('srcStart', 0))}</in>",
                f"{pad}  <out>{fr(c.get('srcStart', 0)) + fr(clip_duration(c))}</out>"]
        if fid:
            rows.append(file_node(fid, indent + 2))
        rows.append(f"{pad}  <sourcetrack><mediatype>{kind}</mediatype>"
                    f"<trackindex>1</trackindex></sourcetrack>")
        rows.append(f"{pad}</clipitem>")
        return "\n".join(rows)

    def subtitle(c, idx, start, end, indent=10):
        pad = " " * indent
        txt = _esc(c.get("text") or "")
        return "\n".join([
            f'{pad}<generatoritem id="clipitem-text-{idx}">',
            f"{pad}  <name>{txt[:20] or '字幕'}</name>",
            f"{pad}  <duration>{fr(clip_duration(c))}</duration>",
            _rate(tb, ntsc, pad + "  "),
            f"{pad}  <start>{start}</start>",
            f"{pad}  <end>{end}</end>",
            f"{pad}  <in>0</in>",
            f"{pad}  <out>{fr(clip_duration(c))}</out>",
            f"{pad}  <effect>",
            f"{pad}    <name>Text</name>",
            f"{pad}    <effectid>Text</effectid>",
            f"{pad}    <effectcategory>Text</effectcategory>",
            f"{pad}    <effecttype>generator</effecttype>",
            f"{pad}    <mediatype>video</mediatype>",
            f"{pad}    <parameter><parameterid>str</parameterid>"
            f"<name>Text</name><value>{txt}</value></parameter>",
            f"{pad}  </effect>",
            f"{pad}</generatoritem>",
        ])

    v_tracks = [t for t in doc.tracks if t.get("kind") == "video" and doc.clips_on(t["id"])]
    t_tracks = [t for t in doc.tracks if t.get("kind") == "text" and doc.clips_on(t["id"])]
    a_tracks = [t for t in doc.tracks if t.get("kind") == "audio" and doc.clips_on(t["id"])]

    v_xml, a_xml, n = [], [], 0
    for t in v_tracks + t_tracks:
        kind = t.get("kind")
        rows = [f'        <track><name>{_esc(t.get("name") or t.get("id"))}</name>']
        for c in doc.clips_on(t["id"]):
            n += 1
            start = fr(c.get("start", 0))
            end = start + fr(clip_duration(c))
            if kind == "text":
                rows.append(subtitle(c, n, start, end))
                continue
            fid = file_id.get(c.get("assetId") or "")
            if not fid:
                continue
            rows.append(clipitem("video", c, n, fid, start, end))
        rows.append("        </track>")
        v_xml.append("\n".join(rows))

    n = 0
    for t in a_tracks:
        rows = [f'        <track><name>{_esc(t.get("name") or t.get("id"))}</name>']
        for c in doc.clips_on(t["id"]):
            n += 1
            fid = file_id.get(c.get("assetId") or "")
            if not fid:
                continue
            start = fr(c.get("start", 0))
            end = start + fr(clip_duration(c))
            rows.append(clipitem("audio", c, n, fid, start, end))
        rows.append("        </track>")
        a_xml.append("\n".join(rows))

    duration = fr(total) or 1
    body = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE xmeml>',
        '<xmeml version="4">',
        '  <sequence id="sequence-1">',
        f"    <name>{_esc(title)}</name>",
        f"    <duration>{duration}</duration>",
        _rate(tb, ntsc, "    "),
        "    <timecode>",
        _rate(tb, ntsc, "      "),
        "      <string>00:00:00:00</string>",
        "      <frame>0</frame>",
        "      <displayformat>NDF</displayformat>",
        "    </timecode>",
        "    <media>",
        "      <video>",
        "        <format>",
        _sample(w, h, tb, ntsc, "          "),
        "        </format>",
        *(v_xml or []),
        "      </video>",
        "      <audio>",
        "        <format><samplecharacteristics><depth>16</depth>"
        "<samplerate>48000</samplerate></samplecharacteristics></format>",
        *(a_xml or []),
        "      </audio>",
        "    </media>",
        "  </sequence>",
        "</xmeml>",
    ]
    return "\n".join(body), {"tracks": len([t for t in doc.tracks if doc.clips_on(t["id"])]),
                             "clips": len(doc.clips), "duration": total}


def export(doc, out_path, name=None):
    text, info = build(doc, name)
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return {"ok": True, "path": str(p), "format": "xmeml", **info}
