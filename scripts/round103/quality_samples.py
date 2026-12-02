# -*- coding: utf-8 -*-
"""第103轮 · 从 4/20/30/60 分钟真实素材里抽 10 段做人工评审材料。

原则：
  · 不按 AI 打分排名取样（否则等于只让评审看 AI 最满意的 10 段）；
    按「时间位置分散 + 事件类型分散 + 部分取 AI 丢弃的候选」选；
  · 原片与 RefCut 保留范围各出一份，评审能对比入点/出点；
  · 剪辑结果只做等比缩放转码，不加滤镜、不改时间。

用法：
  python -X utf8 scripts/round103/quality_samples.py --dry     # 只看选中了哪些
  python -X utf8 scripts/round103/quality_samples.py --cut     # 生成音视频
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import understanding as U  # noqa: E402
from core import decide as D         # noqa: E402

OUT = ROOT / "docs" / "verification" / "round103"
MEDIA = OUT / "media"
FFMPEG = ROOT / "app" / "bin" / "ffmpeg.exe"

MATERIALS = [
    {"key": "4min", "video": r"C:\RefCutTest\clip_talk_4min.mp4", "n": 2},
    {"key": "20min", "video": r"C:\RefCutTest\v20.mp4", "n": 2},
    {"key": "30min", "video": r"C:\RefCutTest\v30.mp4", "n": 3},
    {"key": "60min", "video": r"C:\RefCutTest\v60.mp4", "n": 3},
]

CATS = {
    "conflict": {"争论", "现场冲突", "质疑", "互怼", "转述冲突", "情绪爆发"},
    "humor": {"笑点", "调侃", "嘲讽"},
    "turn": {"反转", "意外"},
    "info": {"铺垫", "解释", "回应", "结果", "其他", "信息"},
}


def cat_of(unit):
    for k, s in CATS.items():
        if unit.get("type") in s:
            return k
    return "info"


def latest_plan(cache_dir):
    plans = [p for p in (cache_dir / "plans").glob("p_*.json")
             if not p.name.endswith(".decision.json")]
    best = None
    for p in plans:
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        n = len(j.get("segments") or [])
        if n >= 4 and (best is None or n > best[2]):
            best = (p, j, n)
    return (best[0], best[1]) if best else (None, {})


def pick(units, n, kept, seen):
    """类型分散 + 时间分散；kept / dropped 各占一半，至少 1 段是 AI 丢弃的候选。"""
    usable = [u for u in units
              if (u["end"] - u["start"]) >= 8 and u.get("quotes")
              and str(u.get("type") or "") not in ("unknown", "其他", "")
              and str(u.get("summary") or "")[:10] not in seen]
    if not usable:
        return []
    dur = max(u["end"] for u in usable)
    want_kept = max(1, (n + 1) // 2)
    quota = [True] * want_kept + [False] * (n - want_kept)
    out, used_cat = [], set()
    for want in quota:
        pool = [u for u in usable
                if ((u.get("eventIds") or []) and
                    any(e in kept for e in u["eventIds"])) == want]
        if not pool:
            pool = [u for u in usable
                    if ((u.get("eventIds") or []) and
                        any(e in kept for e in u["eventIds"])) != want]
        if not pool:
            continue
        fresh = [u for u in pool if cat_of(u) not in used_cat] or pool
        # 时间分散：离已选段越远越好
        def score(u):
            d = min([abs(u["start"] - o["start"]) for o in out] or [dur])
            return (cat_of(u) in used_cat, -min(d, 600))
        u = sorted(fresh, key=score)[0]
        out.append(u)
        used_cat.add(cat_of(u))
    return out


def cut(src, a, b, dst):
    if dst.exists():
        return True
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
           "-ss", "%.2f" % a, "-to", "%.2f" % b, "-i", str(src),
           "-vf", "scale=-2:540", "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "28", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
           str(dst)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        print("  ffmpeg 失败:", p.stderr[-300:])
        return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--cut", action="store_true")
    a = ap.parse_args()
    rows = []
    seen_summ = set()
    for m in MATERIALS:
        u = U.load(m["video"])
        if not u:
            print("!! 没有理解结果:", m["video"])
            continue
        units, _ = D._units(u, u["material"]["duration"])
        cache = U.store_dir(u["material"])
        plan_path, plan = latest_plan(cache)
        kept = set()
        seg_by_event = {}
        for s in plan.get("segments") or []:
            for eid in ([s.get("eventId")] + list(s.get("eventIds") or [])):
                if eid:
                    kept.add(eid)
                    seg_by_event[eid] = s
        picks = pick(units, m["n"], kept, seen_summ)
        for p in picks:
            seen_summ.add(str(p.get("summary") or "")[:10])
            eids = p.get("eventIds") or [p.get("eventId")]
            ks = [e for e in eids if e in kept]
            ai_kept = bool(ks)
            seg = seg_by_event.get(ks[0]) if ks else None
            rows.append({
                "id": "%s-%02d" % (m["key"], len([r for r in rows
                                                  if r["material"] == m["key"]]) + 1),
                "material": m["key"],
                "sourcePath": m["video"],
                "unitId": p["unitId"],
                "eventIds": eids,
                "start": round(p["start"], 2),
                "end": round(p["end"], 2),
                "seconds": round(p["end"] - p["start"], 2),
                "type": p.get("type"),
                "types": p.get("types"),
                "category": cat_of(p),
                "summary": p.get("summary"),
                "quotes": (p.get("quotes") or [])[:3],
                "people": p.get("who") or [],
                "personIds": p.get("personIds") or [],
                "emotion": p.get("emotionType"),
                "thread": p.get("thread"),
                "arcRole": p.get("arcRole"),
                "needsContext": bool(p.get("needsContext")),
                "confidence": p.get("confidence"),
                "aiKept": ai_kept,
                "planId": plan_path.stem if plan_path else "",
                "planRole": (seg or {}).get("role") or "",
                "aiReason": (seg or {}).get("reason") or "",
                "cutStart": round(seg["sourceStart"], 2) if seg else None,
                "cutEnd": round(seg["sourceEnd"], 2) if seg else None,
                "cutSeconds": round(seg["sourceEnd"] - seg["sourceStart"], 2) if seg else None,
            })
    # 相邻被删内容：同一素材里、紧邻该段前后、但没有被任何保留段覆盖的区间
    for r in rows:
        before, after = [], []
        for o in rows:
            if o is r or o["material"] != r["material"]:
                continue
            if o["end"] <= r["start"] and r["start"] - o["end"] < 180:
                before.append({"start": o["start"], "end": o["end"],
                               "type": o["type"], "kept": o["aiKept"],
                               "summary": (o["summary"] or "")[:40]})
            if o["start"] >= r["end"] and o["start"] - r["end"] < 180:
                after.append({"start": o["start"], "end": o["end"],
                              "type": o["type"], "kept": o["aiKept"],
                              "summary": (o["summary"] or "")[:40]})
        r["adjacent"] = {"before": sorted(before, key=lambda x: -x["start"])[:2],
                         "after": sorted(after, key=lambda x: x["start"])[:2]}
    OUT.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": "refcut.round103.quality-samples/1",
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "按类型与时间分散抽取；含 AI 未保留的候选（aiKept=false），"
                "用于检查召回而不是只评 AI 最满意的片段。",
        "total": len(rows),
        "samples": rows,
    }
    (OUT / "quality-samples.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print("%-9s %7.1f-%7.1f  %-6s kept=%-5s %s  %s"
              % (r["id"], r["start"], r["end"], r["type"], r["aiKept"],
                 (r["summary"] or "")[:34], r["thread"] or ""))
    if a.cut:
        for r in rows:
            ok1 = cut(r["sourcePath"], r["start"], r["end"],
                      MEDIA / ("orig-%s.mp4" % r["id"]))
            if r["aiKept"]:
                ok2 = cut(r["sourcePath"], r["cutStart"], r["cutEnd"],
                          MEDIA / ("cut-%s.mp4" % r["id"]))
            else:
                ok2 = True
            r["files"] = {"orig": "media/orig-%s.mp4" % r["id"],
                          "cut": ("media/cut-%s.mp4" % r["id"]) if r["aiKept"] else None}
            print("  cut", r["id"], ok1, ok2, flush=True)
        (OUT / "quality-samples.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
