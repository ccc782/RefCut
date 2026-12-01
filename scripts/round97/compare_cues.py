#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 97 轮：改动前后字幕状态分布对照。"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs/verification/round97"


def main():
    before = json.loads((OUT / "cues_before.json").read_text(encoding="utf-8"))
    after = json.loads((OUT / "cues_after.json").read_text(encoding="utf-8"))
    rows = []
    for name in before.get("assets", {}):
        b, a = before["assets"][name], after["assets"].get(name, {})
        rows.append({"asset": name, "before": b, "after": a,
                     "statusDelta": {
                         k: a.get("status", {}).get(k, 0) -
                         b.get("status", {}).get(k, 0)
                         for k in sorted(set(b.get("status", {})) |
                                         set(a.get("status", {})))
                         if (a.get("status", {}).get(k, 0) -
                             b.get("status", {}).get(k, 0)) != 0}})
    payload = {"beforeFile": "cues_before.json",
               "afterFile": "cues_after.json", "assets": rows}
    (OUT / "cues_compare.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(f"{r['asset']}: before={r['before'].get('status')} "
              f"after={r['after'].get('status')} delta={r['statusDelta']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
