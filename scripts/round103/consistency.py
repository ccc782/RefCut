# -*- coding: utf-8 -*-
"""第103轮 · 并发顺序不变性（离线、可复现，不调模型）。

把已完成的逐窗口结果按不同顺序喂给合并/归组逻辑，要求：
  · 事件 ID 序列完全一致；
  · 起止时间、类型、groupId、parentEventId 完全一致。
这验证的是「窗口完成顺序不影响最终理解结果」，而不是模型是否确定。

用法：python -X utf8 scripts/round103/consistency.py [缓存目录] [--shuffles 8]
"""
import argparse
import copy
import glob
import json
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import understanding as U  # noqa: E402


def load_windows(cache):
    rows = []
    for f in sorted(glob.glob(os.path.join(cache, "windows", "w[0-9][0-9][0-9][0-9].json"))):
        try:
            j = json.loads(Path(f).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not j.get("ok"):
            continue
        idx = (j.get("meta") or {}).get("index")
        evs = []
        for e in j.get("events") or []:
            e = dict(e)
            e["window"] = idx
            evs.append(e)
        rows.append((idx, evs))
    return rows


def run(rows):
    events = []
    for idx, evs in rows:
        for e in evs:
            x = copy.deepcopy(e)
            x["window"] = idx
            events.append(x)
    events, groups = U.group_events(events)
    sig = [(e["id"], round(float(e["start"]), 2), round(float(e["end"]), 2),
            e.get("type"), e.get("groupId"), e.get("parentEventId"))
           for e in events]
    return sig, len(groups)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cache", nargs="?", default=os.path.join(
        os.environ.get("LOCALAPPDATA", ""), "RefCut", "understanding",
        "69f95224cf47"))
    ap.add_argument("--shuffles", type=int, default=8)
    ap.add_argument("--out", default="consistency.json")
    a = ap.parse_args()
    rows = load_windows(a.cache)
    if not rows:
        print("没有可用窗口:", a.cache)
        return 2
    base, g0 = run(rows)
    print("窗口 %d，事件 %d，组 %d" % (len(rows), len(base), g0))
    ok = True
    for i in range(a.shuffles):
        rnd = random.Random(1000 + i)
        shuffled = rows[:]
        rnd.shuffle(shuffled)
        sig, g = run(shuffled)
        same = (sig == base and g == g0)
        print("  随机序 %d：%s（事件 %d，组 %d）"
              % (i + 1, "一致" if same else "不一致", len(sig), g))
        if not same:
            ok = False
            for j, (x, y) in enumerate(zip(base, sig)):
                if x != y:
                    print("    首个差异 #%d: %s vs %s" % (j, x, y))
                    break
    out = ROOT / "docs" / "verification" / "round103" / a.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "cache": a.cache, "windows": len(rows), "events": len(base),
        "groups": g0, "shuffles": a.shuffles, "identical": ok,
        "signature": base[:40],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("RESULT:", "PASS" if ok else "FAIL", "->", out)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
