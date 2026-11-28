# -*- coding: utf-8 -*-
"""场景表：把理解层拼图喂给多模态模型，产出逐秒的结构化场景表。

链路：
    视频 --frames.ensure_1fps--> 逐秒帧 --contact_sheet.build_understanding--> 30格/页拼图
         --magpie /v1/chat/completions (image_url base64)--> 每页 JSON --> 合并 scene_table.json

设计原则：
- 一页一次请求，页级缓存（scene-p01.json），断了能续跑
- 时间码只准抄图上的，模型不许自己算
- 解析容错：剥 ```json 包裹、取第一个 [ 到最后一个 ]
"""
from __future__ import annotations

import base64
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

MAGPIE_BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
DEFAULT_MODEL = os.environ.get("REFCUT_VISION_MODEL", "ag/agnes-3.0-flash")
FALLBACK_MODELS = ["group/never-stuck", "ag/agnes-2.5-flash", "workbuddy/deepseek-v4.1-flash"]

PROMPT = """这是一张视频分镜拼图。每格左上角有编号，底部烧了时间码 MM:SS。
请逐格描述你真实看到的画面。看不清就写"模糊"，绝对不要编造。

严格输出 JSON 数组，不要任何解释文字，不要 markdown 代码块：
[{"cell":1,"t":"00:00","shot":"景别(远景/全景/中景/近景/特写)","who":"画面里的主体","what":"这一格画面内容，一句话","text":"画面上的字幕或文字，没有就空字符串"}]

时间码必须照抄格子底部的数字，不许自己推算。只输出 JSON。"""


def _post(model, prompt, img_b64, timeout=300, max_tokens=4000):
    body = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + img_b64}},
            ],
        }],
        "stream": False,
        "max_tokens": max_tokens,
        "temperature": 0.1,
    }
    req = urllib.request.Request(
        MAGPIE_BASE + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


def parse_rows(text):
    """从模型回复里挖出 JSON 数组。容错：剥代码块、取最外层方括号。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    i, j = s.find("["), s.rfind("]")
    if i < 0 or j <= i:
        return []
    raw = s[i:j + 1]
    try:
        rows = json.loads(raw)
    except Exception:
        # 常见毛病：尾逗号
        import re
        raw2 = re.sub(r",\s*([\]}])", r"\1", raw)
        try:
            rows = json.loads(raw2)
        except Exception:
            return []
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append({
            "cell": r.get("cell"),
            "tcode": str(r.get("t") or "").strip(),
            "shot": str(r.get("shot") or "").strip(),
            "who": str(r.get("who") or "").strip(),
            "what": str(r.get("what") or "").strip(),
            "text": str(r.get("text") or "").strip(),
        })
    return out


def tcode_to_sec(tc):
    tc = (tc or "").strip()
    if not tc:
        return None
    try:
        parts = tc.replace(".", ":").split(":")
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        return float(tc)
    except Exception:
        return None


def analyze(video, out_dir=None, model=None, pages=None, on_event=None, resume=True, timeout=300):
    """跑完整条理解链。返回 {ok, pages, rows, json_path, md_path, errors}"""
    from core.contact_sheet import build_understanding

    ev = on_event or (lambda e: None)
    out = Path(out_dir) if out_dir else (APP_DIR.parent / "docs" / "sheets")
    out.mkdir(parents=True, exist_ok=True)

    ev({"type": "stage", "text": "生成理解层拼图…"})
    built = build_understanding(video, out_dir=str(out), long_edge=480)
    all_pages = built.get("pages") or []
    if not all_pages:
        return {"ok": False, "error": "没有生成任何拼图页"}

    todo = all_pages
    if pages:
        keep = set(pages)
        todo = [p for i, p in enumerate(all_pages, 1) if i in keep or p.get("path") in keep]

    model = model or DEFAULT_MODEL
    tried = [model] + [m for m in FALLBACK_MODELS if m != model]

    rows_all = []
    errors = []
    done = 0
    for idx, page in enumerate(todo, 1):
        pno = all_pages.index(page) + 1
        cache = out / ("scene-p%02d.json" % pno)
        if resume and cache.exists():
            try:
                rows = json.loads(cache.read_text(encoding="utf-8"))
                rows_all.extend(rows)
                done += 1
                ev({"type": "page", "page": pno, "total": len(todo),
                    "text": "第 %d 页（缓存）%d 格" % (pno, len(rows))})
                continue
            except Exception:
                pass

        img = out / Path(page["path"]).name
        if not img.exists():
            img = Path(page["path"])
        if not img.exists():
            errors.append("第 %d 页图不存在: %s" % (pno, page.get("path")))
            continue

        b64 = base64.b64encode(io.open(str(img), "rb").read()).decode()
        rows = []
        last_err = ""
        for mi, m in enumerate(tried):
            t0 = time.time()
            try:
                txt = _post(m, PROMPT, b64, timeout=timeout)
                rows = parse_rows(txt)
                if rows:
                    ev({"type": "page", "page": pno, "total": len(todo),
                        "model": m, "seconds": round(time.time() - t0, 1),
                        "text": "第 %d 页 %d 格（%s %.1fs）" % (pno, len(rows), m, time.time() - t0)})
                    break
                last_err = "解析不出 JSON（%d 字）" % len(txt or "")
            except Exception as exc:
                last_err = "%s: %s" % (type(exc).__name__, str(exc)[:120])
            ev({"type": "retry", "page": pno, "model": m, "text": "%s 失败：%s" % (m, last_err)})

        if rows:
            cache.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
            rows_all.extend(rows)
            done += 1
        else:
            errors.append("第 %d 页失败：%s" % (pno, last_err))

    # 合并
    for r in rows_all:
        r["sec"] = tcode_to_sec(r.get("tcode"))
    rows_all = [r for r in rows_all if r.get("sec") is not None]
    rows_all.sort(key=lambda r: r["sec"])

    meta = {
        "source": str(video),
        "model": model,
        "fps": built.get("fps"),
        "cells": built.get("cells"),
        "pages": len(all_pages),
        "rows": len(rows_all),
        "errors": errors,
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    jp = out / "scene_table.json"
    jp.write_text(json.dumps({"meta": meta, "rows": rows_all}, ensure_ascii=False, indent=1),
                  encoding="utf-8")

    md = render_md(meta, rows_all)
    mp = out / "scene_table.md"
    mp.write_text(md, encoding="utf-8")

    return {"ok": not errors or bool(rows_all), "meta": meta, "rows": rows_all,
            "json_path": str(jp), "md_path": str(mp), "errors": errors}


def render_md(meta, rows):
    L = []
    L.append("# 场景表 · %s" % Path(meta["source"]).name)
    L.append("")
    L.append("- 时长相关：%s 秒 · %s fps · 每格 %s 秒" %
             (meta.get("seconds") or "?", meta.get("fps") or "?", meta.get("cells") and "1"))
    L.append("- 页数：%s · 行数：%s · 模型：%s" % (meta["pages"], meta["rows"], meta["model"]))
    L.append("- 生成时间：%s" % meta["generated"])
    if meta.get("errors"):
        L.append("- 失败页：%s" % "；".join(meta["errors"]))
    L.append("")
    L.append("| 时间 | 景别 | 主体 | 画面 | 文字 |")
    L.append("| --- | --- | --- | --- | --- |")
    for r in rows:
        L.append("| %s | %s | %s | %s | %s |" % (
            r.get("tcode", ""), r.get("shot", ""), r.get("who", ""),
            (r.get("what", "") or "").replace("|", "｜"),
            (r.get("text", "") or "").replace("|", "｜")))
    return "\n".join(L)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--pages", default="")
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args()
    pgs = [int(x) for x in a.pages.split(",") if x.strip().isdigit()] or None
    res = analyze(a.video, out_dir=a.out, model=a.model, pages=pgs,
                  resume=not a.fresh,
                  on_event=lambda e: print("[%s] %s" % (e.get("type"), e.get("text", ""))))
    print(json.dumps({"ok": res.get("ok"), "rows": len(res.get("rows") or []),
                      "json": res.get("json_path"), "md": res.get("md_path"),
                      "errors": res.get("errors")}, ensure_ascii=False, indent=1))
