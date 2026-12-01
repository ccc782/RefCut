# -*- coding: utf-8 -*-
"""剪辑方案：把逐字稿交给模型，产出「留什么、删什么、怎么排」。

不是描述画面，是给剪辑决策。单机位口播片，画面理解没用，台词才是主线。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
MODEL = os.environ.get("REFCUT_PLAN_MODEL", "ag/agnes-3.0-flash")

PROMPT = """你是剪辑师。下面是一条口播视频的逐字稿，每句带起止时间（秒）。
请给出剪辑方案，只输出 JSON，不要解释，不要 markdown 代码块：

{
  "hook": {"tcode":"00:00-00:06","text":"原句","why":"为什么这句能抓人"},
  "keep": [{"tcode":"00:09-00:15","text":"原句","role":"铺垫|核心|笑点|转折|收尾"}],
  "cut":  [{"tcode":"00:06-00:08","text":"原句","why":"重复|口水|停顿|跑题"}],
  "flow": ["00:00-00:06 钩子：...","00:09-00:15 核心：..."]
}

规则（必须全部遵守）：
- tcode 必须照抄我给你的时间，不许自己算
- keep 按播放顺序排，是成片要保留的
- cut 是建议删掉的
- flow 是最终成片顺序，一句话说清这段干什么
- 【硬指标】keep 加起来的总时长，必须不少于原片的 60%，不超过 85%
- 【硬指标】cut 加起来不能超过原片的 35%
- 拿不准的一律放进 keep，宁可少删
- 输出前自己加一遍 keep 的时长，不够 60% 就把 cut 里最长的段挪回 keep

逐字稿：
"""


def _post(prompt, timeout=180):
    body = {"model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False, "max_tokens": 4000, "temperature": 0.2}
    req = urllib.request.Request(
        BASE + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


def _parse(text):
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return None
    try:
        return json.loads(s[i:j + 1])
    except Exception:
        import re
        try:
            return json.loads(re.sub(r",\s*([\]}])", r"\1", s[i:j + 1]))
        except Exception:
            return None


def _tc(t):
    t = max(0.0, float(t))
    return "%02d:%02d" % (int(t // 60), int(t % 60))


def build(asr_path, out_dir=None, on_event=None):
    ev = on_event or (lambda e: None)
    data = json.loads(Path(asr_path).read_text(encoding="utf-8"))
    segs = data.get("segments") or []

    lines = []
    for s in segs:
        t = s.get("text") or ""
        if not t.strip():
            continue
        lines.append("%s-%s  %s" % (_tc(s["start"]), _tc(s["end"]), t.strip()))
    script = "\n".join(lines)
    ev("逐字稿 %d 句，%d 字，交给模型判断…" % (len(lines), len(script)))

    raw = _post(PROMPT + script)
    plan = _parse(raw)
    if not plan:
        return {"ok": False, "error": "模型没给出可解析的 JSON", "raw": raw[-600:]}

    # 兜底：keep 太短就把 cut 按时间顺序补回来
    try:
        dur = float((data.get("meta") or {}).get("duration") or 0)
        if dur <= 0 and segs:
            dur = float(segs[-1].get("end") or 0)
        keep = plan.get("keep") or []
        cut = plan.get("cut") or []

        def _span(tc):
            try:
                a, b = (tc or "").replace("–", "-").split("-", 1)
                a = a.strip().split(":")
                b = b.strip().split(":")
                return (int(a[0]) * 60 + float(a[1]), int(b[0]) * 60 + float(b[1]))
            except Exception:
                return (0.0, 0.0)

        kept = sum(max(0.0, _span(k.get("tcode"))[1] - _span(k.get("tcode"))[0]) for k in keep)
        need = dur * 0.60
        if dur > 0 and kept < need and cut:
            cut_sorted = sorted(cut, key=lambda c: _span(c.get("tcode"))[0])
            while kept < need and cut_sorted:
                c = cut_sorted.pop(0)
                a, b = _span(c.get("tcode"))
                if b - a <= 0.2:
                    continue
                keep.append({"tcode": c.get("tcode"), "text": c.get("text"),
                             "role": "补足"})
                cut.remove(c)
                kept += b - a
            keep.sort(key=lambda k: _span(k.get("tcode"))[0])
            plan["keep"] = keep
            plan["cut"] = cut
            ev("兜底：保留段不足 60%%，补回到 %.0f%%" % (kept / dur * 100))
    except Exception:
        pass

    out = Path(out_dir) if out_dir else Path(asr_path).parent
    out.mkdir(parents=True, exist_ok=True)
    plan["meta"] = {"asr": str(asr_path), "model": MODEL,
                    "segments": len(lines), "chars": len(script)}
    (out / "edit_plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")

    L = ["# 剪辑方案", "",
         "- 原片 %d 句 · %d 字" % (len(lines), len(script)), ""]
    hook = plan.get("hook") or {}
    if hook:
        L += ["## 钩子", "",
              "**%s** %s" % (hook.get("tcode", ""), hook.get("text", "")),
              "", "> %s" % hook.get("why", ""), ""]
    keep = plan.get("keep") or []
    if keep:
        L += ["## 保留", "", "| 时间 | 作用 | 台词 |", "| --- | --- | --- |"]
        for k in keep:
            L.append("| %s | %s | %s |" % (k.get("tcode", ""), k.get("role", ""),
                                           (k.get("text", "") or "").replace("|", "｜")))
        L.append("")
    cut = plan.get("cut") or []
    if cut:
        L += ["## 建议删", "", "| 时间 | 原因 | 台词 |", "| --- | --- | --- |"]
        for c in cut:
            L.append("| %s | %s | %s |" % (c.get("tcode", ""), c.get("why", ""),
                                           (c.get("text", "") or "").replace("|", "｜")))
        L.append("")
    flow = plan.get("flow") or []
    if flow:
        L += ["## 成片顺序", ""]
        for i, f in enumerate(flow, 1):
            L.append("%d. %s" % (i, f))
    (out / "edit_plan.md").write_text("\n".join(L), encoding="utf-8")

    return {"ok": True, "plan": plan,
            "json": str(out / "edit_plan.json"),
            "md": str(out / "edit_plan.md")}


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else str(
        Path(os.environ.get("TEMP", ".")) / "refcut-sheets" / "asr.json")
    if not Path(p).exists():
        raise SystemExit("用法：python -m core.edit_plan <sheets/asr.json>")
    r = build(p, on_event=lambda m: print("[plan]", m, flush=True))
    print(json.dumps({k: r[k] for k in r if k != "plan"}, ensure_ascii=False, indent=1))
    if r.get("ok"):
        print(json.dumps(r["plan"], ensure_ascii=False, indent=1)[:2500])
