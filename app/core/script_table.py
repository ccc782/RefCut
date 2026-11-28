# -*- coding: utf-8 -*-
"""时间轴脚本：把场景表（看得见的）和逐字稿（听得见的）按秒焊在一起。

输入：
    docs/sheets/scene_table.json   每格 1 秒的画面描述
    docs/sheets/asr.json           词级时间戳的逐字稿
输出：
    docs/sheets/script_table.json  每秒一条：{sec, tcode, shot, who, what, line}
    docs/sheets/script_table.md    人看的版本
    docs/sheets/script_paragraphs.md  按说话段落聚合的版本（剪辑时更好用）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _tc(sec):
    sec = max(0.0, float(sec))
    return "%02d:%02d" % (int(sec // 60), int(sec % 60))


def _load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def build(scene_path, asr_path, out_dir=None):
    scene = _load(scene_path)
    asr = _load(asr_path)
    out = Path(out_dir) if out_dir else Path(scene_path).parent
    out.mkdir(parents=True, exist_ok=True)

    rows = scene.get("rows") or []
    segs = asr.get("segments") or []

    # 每个词摊平成 (start, end, word)
    words = []
    for s in segs:
        for w in (s.get("words") or []):
            words.append((float(w["start"]), float(w["end"]), str(w.get("word") or "")))
    words.sort(key=lambda x: x[0])

    def line_in(a, b):
        """取与 [a,b) 有交集的词，拼成一句。"""
        hits = [w for w in words if w[1] > a and w[0] < b]
        return "".join(h[2] for h in hits).strip()

    merged = []
    for r in rows:
        sec = float(r.get("sec") or 0)
        merged.append({
            "sec": round(sec, 2),
            "tcode": r.get("tcode") or _tc(sec),
            "shot": r.get("shot") or "",
            "who": r.get("who") or "",
            "what": r.get("what") or "",
            "screenText": r.get("text") or "",
            "line": line_in(sec, sec + 1.0),
        })

    # 段落版：按 ASR segment 聚合，附该段的画面变化
    paras = []
    for s in segs:
        a, b = float(s["start"]), float(s["end"])
        span = [m for m in merged if m["sec"] + 1 > a and m["sec"] < b]
        shots = []
        for m in span:
            key = m["what"]
            if not shots or shots[-1]["what"] != key:
                shots.append({"t": m["tcode"], "shot": m["shot"], "what": key})
        paras.append({
            "start": round(a, 2), "end": round(b, 2),
            "tcode": "%s-%s" % (_tc(a), _tc(b)),
            "text": (s.get("text") or "").strip(),
            "visuals": shots,
        })

    payload = {"meta": {"scene": str(scene_path), "asr": str(asr_path),
                        "rows": len(merged), "paragraphs": len(paras),
                        "words": len(words)},
               "rows": merged, "paragraphs": paras}
    jp = out / "script_table.json"
    jp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    # 逐秒表
    L = ["# 时间轴脚本 · 逐秒", "",
         "- 行数：%d · 台词词数：%d" % (len(merged), len(words)),
         "- 说明：画面来自逐秒截帧理解，台词来自本地 whisper 词级时间戳", "",
         "| 时间 | 台词 | 景别 | 画面 |", "| --- | --- | --- | --- |"]
    for m in merged:
        L.append("| %s | %s | %s | %s |" % (
            m["tcode"], (m["line"] or "").replace("|", "｜"),
            m["shot"], (m["what"] or "").replace("|", "｜")))
    (out / "script_table.md").write_text("\n".join(L), encoding="utf-8")

    # 段落版
    P = ["# 时间轴脚本 · 按段落", "", "| 时间 | 台词 | 画面变化 |", "| --- | --- | --- |"]
    for p in paras:
        vis = "；".join("%s %s" % (v["t"], v["what"]) for v in p["visuals"][:4])
        if len(p["visuals"]) > 4:
            vis += "；…共 %d 次变化" % len(p["visuals"])
        P.append("| %s | %s | %s |" % (p["tcode"], (p["text"] or "").replace("|", "｜"), vis))
    (out / "script_paragraphs.md").write_text("\n".join(P), encoding="utf-8")

    return {"ok": True, "rows": len(merged), "paragraphs": len(paras),
            "json": str(jp), "md": str(out / "script_table.md"),
            "paras": str(out / "script_paragraphs.md")}


if __name__ == "__main__":
    sp = sys.argv[1] if len(sys.argv) > 1 else r"docs\sheets\scene_table.json"
    ap = sys.argv[2] if len(sys.argv) > 2 else r"docs\sheets\asr.json"
    print(json.dumps(build(sp, ap), ensure_ascii=False, indent=1))
