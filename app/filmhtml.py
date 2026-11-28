#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
film.html —— 工程文件就是一个网页
==================================

这是整个软件最重要的设计决定，学自 OpenFilm（MIT）。

为什么工程文件是 HTML：

  1. **浏览器能直接播** —— 不用自己写播放器。预览就是真的播放。
  2. **AI 能读能写** —— 不需要协议、不需要 MCP、不需要截图。
  3. **人也能看** —— 双击用浏览器打开就是成片。
  4. **动效是页面** —— 花字、贴图、动效都是 .html 文件，CSS 动画。
  5. **原文件不动** —— 裁剪靠 #t=，永远不重新编码。

格式：

    <section>                    ← 一条轨道（第一条在最上层）
      <video src="a.mp4#t=2,8" at="2" style="width:1600px"></video>
      <img src="logo.png#t=0,3" at="6" style="left:1640px;top:60px">
    </section>
    <section>
      <audio src="bed.mp3" volume="0.6"></audio>
    </section>

属性：
    src        文件路径（相对 film.html），#t=起点,终点
    at         在片子里第几秒开始
    style      位置、大小、旋转、动画
    speed      0.1 ~ 100
    volume     1 = 原音量
    id         唯一名字
"""

import html
import json
import os
import re
import shutil
from pathlib import Path

DEFAULT_STAGE = (1920, 1080)


# ---------------------------------------------------------------- 生成

# ---------------------------------------------------------------- 读回
#
# 代码剪辑的关键不是「导出网页」，是「网页改完还能读回来」。
# 这里只认我们自己写出去的标签：video / audio / iframe，
# 属性是 src(#t=入点,出点) / at / speed / volume / id，
# 标签上一行的 <!-- 理由 --> 也一起读回来（Agent 改片时留的话）。

_TAG_RE = re.compile(r"<(video|audio|iframe)\b([^>]*)>", re.I)
_ATTR_RE = re.compile(r'([a-zA-Z_:-]+)\s*=\s*"([^"]*)"')
_NOTE_RE = re.compile(r"<!--(.*?)-->", re.S)


def _num(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def parse_film(text):
    """把 film.html 读回片段列表。

    返回 {ok, videos, audios, pages, duration}；
    每项：src / at / srcStart / srcEnd / speed / volume / id / reason。
    """
    text = text or ""
    notes = [(m.start(), m.group(1).strip()) for m in _NOTE_RE.finditer(text)]
    out = {"videos": [], "audios": [], "pages": []}

    for m in _TAG_RE.finditer(text):
        kind = m.group(1).lower()
        attrs = {k.lower(): v for k, v in _ATTR_RE.findall(m.group(2) or "")}
        src = attrs.get("src", "").strip()
        if not src:
            continue
        path, _, frag = src.partition("#t=")
        a, b = 0.0, 0.0
        if frag:
            parts = frag.split(",")
            a = _num(parts[0], 0.0)
            b = _num(parts[1] if len(parts) > 1 else 0.0, 0.0)
        reason = ""
        for pos, note in notes:
            if pos < m.start() and m.start() - pos < 240:
                reason = note
            elif pos > m.start():
                break
        item = {"src": path, "at": _num(attrs.get("at"), 0.0),
                "srcStart": a, "srcEnd": b,
                "speed": _num(attrs.get("speed"), 1.0),
                "volume": _num(attrs.get("volume"), 1.0),
                "id": attrs.get("id", ""), "reason": reason}
        if kind == "video":
            out["videos"].append(item)
        elif kind == "audio":
            out["audios"].append(item)
        else:
            out["pages"].append(item)

    spans = [(v["at"], v["srcEnd"] - v["srcStart"]) for v in out["videos"]]
    out["duration"] = round(max([s + d for s, d in spans] or [0.0]), 3)
    out["ok"] = True
    return out


def build_html(clips, source, title="RefCut 成片", stage=DEFAULT_STAGE,
               audio_clips=None, pages=None, assets_dir="assets"):
    """把时间线转成 film.html。

    clips:       [{srcStart, srcEnd, duration, at, speed, volume, ...}]
    source:      原片路径
    audio_clips: 配乐 [{src, at, volume, in, out}]
    pages:       HTML 页面片段 [{src, at, duration, style}]
    """
    w, h = stage
    src_name = Path(source).name

    # 视频轨
    video_tags = []
    for i, c in enumerate(clips):
        at = c.get("at", c.get("start", 0))
        a = c.get("srcStart", 0)
        b = c.get("srcEnd", a + c.get("duration", 0))
        speed = c.get("speed", 1.0)

        attrs = [
            f'src="{assets_dir}/{html.escape(src_name)}#t={a:.3f},{b:.3f}"',
            f'at="{at:.3f}"',
            'style="width:100%;height:100%;object-fit:contain"',
            f'id="shot{i + 1}"',
        ]
        if abs(speed - 1.0) > 1e-6:
            attrs.append(f'speed="{speed:g}"')
        vol = c.get("volume")
        if vol is not None and vol != 1:
            attrs.append(f'volume="{vol:g}"')

        # 剪辑理由写成注释，人打开也能看懂
        reason = c.get("reason", "")
        if reason:
            video_tags.append(f"    <!-- {html.escape(reason)} -->")
        video_tags.append(f"    <video {' '.join(attrs)}></video>")

    sections = ["  <section>", *video_tags, "  </section>"]

    # 页面轨（花字/动效）
    if pages:
        page_tags = []
        for p in pages:
            attrs = [f'src="{html.escape(p["src"])}"',
                     f'at="{p.get("at", 0):.3f}"']
            if p.get("style"):
                attrs.append(f'style="{html.escape(p["style"])}"')
            if p.get("id"):
                attrs.append(f'id="{html.escape(p["id"])}"')
            page_tags.append(f"    <iframe {' '.join(attrs)}></iframe>")
        # 页面轨放最前，因为它在上层
        sections.insert(0, "  <section>\n" + "\n".join(page_tags) + "\n  </section>")

    # 音频轨
    if audio_clips:
        audio_tags = []
        for a in audio_clips:
            src = html.escape(a["src"])
            if a.get("in") is not None:
                src += f'#t={a["in"]:.3f},{a.get("out", a["in"]):.3f}'
            attrs = [f'src="{src}"']
            if a.get("at"):
                attrs.append(f'at="{a["at"]:.3f}"')
            vol = a.get("volume")
            if vol is not None and vol != 1:
                attrs.append(f'volume="{vol:g}"')
            audio_tags.append(f"    <audio {' '.join(attrs)}></audio>")
        sections.append("  <section>\n" + "\n".join(audio_tags) + "\n  </section>")

    body = "\n".join(sections)

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width={w}, height={h}">
<title>{html.escape(title)}</title>
<style>
  html, body {{ margin: 0; padding: 0; background: #000; overflow: hidden; }}
  body {{ position: relative; width: {w}px; height: {h}px; }}
  section {{ position: absolute; inset: 0; }}
  video, img, iframe {{ position: absolute; border: 0; }}
</style>
</head>
<body>
{body}
<script>
/* 预览静音闸：地址带 ?mute=1 时，页面里所有媒体一律不许出声。
   直接双击 film.html（不带参数）仍然是正常有声的成片。 */
(function () {{
  if (!/[?&]mute=1/.test(location.search)) return;
  function shut() {{
    for (const m of document.querySelectorAll('video, audio')) {{
      m.muted = true;
      m.volume = 0;
      m.setAttribute('muted', '');
    }}
  }}
  shut();
  document.addEventListener('DOMContentLoaded', shut);
  // 媒体可能是脚本后插进来的，盯一下 DOM
  try {{
    new MutationObserver(shut).observe(document.documentElement, {{ childList: true, subtree: true }});
  }} catch (e) {{}}
  // 兜底：任何一次 play 都先压静音
  document.addEventListener('play', (e) => {{
    const m = e.target;
    if (m && m.muted !== true) {{ m.muted = true; m.volume = 0; }}
  }}, true);
  setInterval(shut, 800);
}})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- 文档 ⇄ 代码

def clips_from_doc(doc):
    """Doc → build_html 要的三份东西（画面 / 声音 / 跳过的字幕条数）。"""
    clips, audio_clips, text_skipped = [], [], 0
    first_src = ""
    for c in sorted(doc.clips, key=lambda x: (x["track"], x["start"])):
        a = doc.assets.get(c.get("assetId") or "") or {}
        src = a.get("path") or ""
        if src and not first_src:
            first_src = src
        speed = c.get("speed") or 1.0
        if str(c["track"]).startswith("A"):
            audio_clips.append({
                "src": f"assets/{Path(src).name}" if src else "",
                "at": c.get("start", 0),
                "in": c.get("srcStart", 0),
                "out": c.get("srcEnd", 0),
                "volume": c.get("volume"),
            })
            continue
        if str(c["track"]).startswith("T") or c.get("text"):
            text_skipped += 1
            continue
        clips.append({
            "srcStart": c.get("srcStart", 0), "srcEnd": c.get("srcEnd", 0),
            "duration": (c.get("srcEnd", 0) - c.get("srcStart", 0)) / max(0.05, speed),
            "at": c.get("start", 0), "speed": speed,
            "volume": c.get("volume"), "reason": c.get("reason", ""),
        })
    return clips, audio_clips, text_skipped, first_src


def film_text(doc, title="RefCut 成片"):
    """不落盘，直接把当前工程写成 film.html 文本（给 Agent 读）。"""
    clips, audio_clips, skipped, src = clips_from_doc(doc)
    if not src:
        return {"ok": False, "error": "时间线上还没有素材"}
    code = build_html(clips, Path(src), title=title,
                      stage=(doc.width or 1920, doc.height or 1080),
                      audio_clips=audio_clips)
    return {"ok": True, "code": code, "clips": len(clips),
            "audio": len(audio_clips), "text_skipped": skipped}


def _resolve_src(rel, doc, base_dir=None):
    p = Path(str(rel or ""))
    if p.is_absolute() and p.exists():
        return p
    if base_dir:
        cand = Path(base_dir) / p
        if cand.exists():
            return cand
    name = p.name
    for a in doc.assets.values():
        if a.get("path") and Path(a["path"]).name == name:
            return Path(a["path"])
    return None


def apply_to_doc(doc, parsed, base_dir=None):
    """把 parse_film 的结果写回文档：只动 V1 / A1，字幕轨保留。"""
    vids = sorted(parsed.get("videos") or [], key=lambda v: v.get("at", 0))
    if not vids and not (parsed.get("audios") or []):
        return {"ok": False, "error": "这段代码里没有可用的片段"}

    drop = [c["id"] for c in doc.clips if c["track"] in ("V1", "A1")]
    if drop:
        doc.remove_clips(drop)

    added, cursor = 0, 0.0
    for v in vids:
        f = _resolve_src(v.get("src"), doc, base_dir)
        if not f or not f.exists():
            continue
        asset = doc.add_asset(str(f.resolve()))
        end = v.get("srcEnd") or (v.get("srcStart", 0) + 1.0)
        speed = v.get("speed") or 1.0
        doc.add_clips([{
            "assetId": asset["id"], "srcStart": v.get("srcStart", 0),
            "srcEnd": end, "speed": speed,
            "volume": v.get("volume", 1.0), "reason": v.get("reason", ""),
        }], track="V1", start=cursor)
        cursor += max(0.05, (end - v.get("srcStart", 0)) / max(0.05, speed))
        added += 1

    aud = 0
    for au in parsed.get("audios") or []:
        f = _resolve_src(au.get("src"), doc, base_dir)
        if not f or not f.exists():
            continue
        asset = doc.add_asset(str(f.resolve()))
        end = au.get("srcEnd") or (au.get("srcStart", 0) + 1.0)
        doc.add_clips([{
            "assetId": asset["id"], "srcStart": au.get("srcStart", 0),
            "srcEnd": end, "volume": au.get("volume", 1.0),
        }], track="A1", start=au.get("at", 0))
        aud += 1

    return {"ok": True, "imported": added, "audio": aud,
            "pages": len(parsed.get("pages") or [])}


# ---------------------------------------------------------------- 打包工程

def export_project(timeline, out_dir, source_path, ref_path=None,
                   title="RefCut 工程", stage=None):
    """把工程导出成一个文件夹，里面是 film.html + assets。

    返回 {ok, dir, film, assets}
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    assets = out / "assets"
    assets.mkdir(exist_ok=True)

    if stage is None:
        stage = (timeline.get("width") or 1920, timeline.get("height") or 1080)

    src = Path(source_path)
    if not src.exists():
        return {"ok": False, "error": f"找不到原片：{src}"}

    # 软链接会失效，复制又太大——用相对路径指回去，但先看能不能放同一个盘
    # 简单做法：复制一份（用户看到的是自包含的工程）
    dest = assets / src.name
    if not dest.exists():
        try:
            shutil.copy2(src, dest)
        except Exception as exc:
            return {"ok": False, "error": f"复制素材失败：{exc}"}

    clips, audio_clips, text_skipped = [], [], 0
    for c in timeline.get("clips", []):
        track = str(c.get("track") or "V1")
        a = c.get("srcStart", 0)
        b = c.get("srcEnd", 0)
        if track.startswith("A"):
            # 声音轨：同一份原片，带 #t= 入出点，build_html 会写成 <audio>
            audio_clips.append({
                "src": f"assets/{src.name}", "at": c.get("start", 0),
                "in": a, "out": b, "volume": c.get("volume"),
            })
            continue
        if track.startswith("T"):
            # 字幕暂时不进网页（网页里没有排版引擎），这里只统计
            text_skipped += 1
            continue
        clips.append({
            "srcStart": a, "srcEnd": b,
            "duration": c.get("duration", 0),
            "at": c.get("start", 0),
            "speed": c.get("speed", 1.0),
            "reason": c.get("reason", ""),
        })

    doc = build_html(clips, src, title=title, stage=stage,
                     audio_clips=audio_clips)
    film = out / "film.html"
    film.write_text(doc, encoding="utf-8")

    # 同一份事实给机器一份 JSON：Agent 改完 film.html 后可以对照，
    # 也可以直接改 JSON 再回写（下一步再做回写）。
    try:
        snap = dict(timeline or {})
        snap["width"], snap["height"] = stage
        (out / "timeline.json").write_text(
            json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    except (TypeError, ValueError, OSError):
        pass

    # 写一份说明给 Agent
    (out / "README.md").write_text(_readme(timeline, src, ref_path), encoding="utf-8")

    return {"ok": True, "dir": str(out), "film": str(film),
            "assets": str(assets), "clips": len(clips),
            "audio": len(audio_clips), "text_skipped": text_skipped}


def _readme(timeline, src, ref_path):
    total = timeline.get("duration", 0)
    n = len(timeline.get("clips", []))
    return f"""# 给助手：这个工程怎么改

工程文件是 `film.html`，一个网页。**浏览器双击就能播。**

## 结构

- `<section>` = 一条轨道。第一条在最上层（标题、花字放这里），最后一条是音频。
- `<video src="assets/xxx.mp4#t=2,8" at="2">`
  - `#t=2,8` = 用原片第 2 秒到第 8 秒
  - `at="2"` = 在片子里第 2 秒开始
- `<audio src="..." volume="0.6">` 配乐
- `speed="2"` 两倍速
- `style` 里写位置和动画

## 现在这条片子

- 共 {n} 段，总长 {total:.1f} 秒
- 原片：`assets/{Path(src).name}`
- 参考片：`{ref_path or "（没有）"}`

## 怎么改

1. **先读 `film.html`** —— 人可能刚手动改过
2. **只改你想改的地方** —— 别整份重写
3. 改完让用户看一眼

## 规矩

- 不要重新编码素材，裁剪靠 `#t=`
- 不要删 `assets/` 里的文件，除非确认 film.html 不引用它
- 花字/动效写成单独的 `.html` 页面，用 `window.film = {{ frame(t) {{...}} }}`
"""


# ---------------------------------------------------------------- 预览

def preview_url(film_path, muted=True):
    """film.html 的 file:// 地址，给 webview 用。

    预览默认带 `?mute=1`：AI 这边一按播放，扬声器不出声；
    用户要看带声音的成片，直接双击 film.html（不带参数）即可。
    """
    p = Path(film_path).resolve()
    uri = p.as_uri()
    return (uri + "?mute=1") if muted else uri


def html_player_page(film_path):
    """做一个包装页：film.html 放进 iframe，加上播放控制。

    这样预览区能直接播，不用 ffmpeg 一帧一帧抽。
    """
    url = preview_url(film_path)
    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
  html,body {{ margin:0; height:100%; background:#000; }}
  #wrap {{ position:relative; width:100%; height:100%; display:grid; place-items:center; }}
  iframe {{ border:0; background:#000; max-width:100%; max-height:100%; }}
  #bar {{ position:absolute; left:0; right:0; bottom:0; padding:8px 12px;
         background:linear-gradient(transparent, rgba(0,0,0,.85));
         display:flex; gap:10px; align-items:center; }}
  button {{ background:#dc7036; color:#fff; border:0; border-radius:5px;
           padding:6px 14px; font-size:12px; cursor:pointer; }}
  input[type=range] {{ flex:1; accent-color:#dc7036; }}
  span {{ color:#ccc; font-size:11px; font-variant-numeric:tabular-nums; }}
</style></head>
<body>
<div id="wrap">
  <iframe id="film" src="{url}" allow="autoplay"></iframe>
  <div id="bar">
    <button id="play">播放</button>
    <input id="seek" type="range" min="0" max="1000" value="0">
    <span id="time">0.0s</span>
  </div>
</div>
<script>
// film.html 是静态的，用媒体元素的 currentTime 同步播放
let playing = false, t = 0, raf = null, startWall = 0, startT = 0;

function media() {{
  const d = document.getElementById('film').contentDocument;
  if (!d) return [];
  return [...d.querySelectorAll('video, audio')];
}}

function duration() {{
  let max = 0;
  for (const m of media()) {{
    const at = parseFloat(m.getAttribute('at') || 0);
    const src = m.getAttribute('src') || '';
    const mt = src.match(/#t=([\\d.]+),([\\d.]+)/);
    const len = mt ? (parseFloat(mt[2]) - parseFloat(mt[1])) : (m.duration || 0);
    max = Math.max(max, at + len);
  }}
  return max || 0;
}}

function seekTo(tt) {{
  t = tt;
  for (const m of media()) {{
    const at = parseFloat(m.getAttribute('at') || 0);
    const src = m.getAttribute('src') || '';
    const mt = src.match(/#t=([\\d.]+),([\\d.]+)/);
    const inT = mt ? parseFloat(mt[1]) : 0;
    const local = tt - at;
    if (local >= 0) {{
      try {{ m.currentTime = inT + local; }} catch (e) {{}}
    }}
  }}
  document.getElementById('time').textContent = tt.toFixed(1) + 's';
  const d = duration();
  document.getElementById('seek').value = d ? (tt / d * 1000) : 0;
}}

function loop() {{
  if (!playing) return;
  const now = performance.now();
  seekTo(startT + (now - startWall) / 1000);
  raf = requestAnimationFrame(loop);
}}

document.getElementById('play').onclick = () => {{
  playing = !playing;
  document.getElementById('play').textContent = playing ? '暂停' : '播放';
  if (playing) {{
    startT = t; startWall = performance.now();
    for (const m of media()) {{ m.play().catch(()=>{{}}); }}
    loop();
  }} else {{
    cancelAnimationFrame(raf);
    for (const m of media()) {{ m.pause(); }}
  }}
}};

document.getElementById('seek').oninput = (e) => {{
  const d = duration();
  seekTo(d * e.target.value / 1000);
}};

document.getElementById('film').onload = () => setTimeout(() => seekTo(0), 300);
</script>
</body></html>
"""
