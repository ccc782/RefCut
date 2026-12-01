# -*- coding: utf-8 -*-
"""第100轮：工具层证据。Agent / MCP 看到的就是这两个工具。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core.doc import Doc          # noqa: E402
import engine, toolcatalog as T   # noqa: E402

VIDEO = r"C:\RefCutTest\clip_talk_4min.mp4"
OUT = ROOT / "docs" / "verification" / "round100"


def main():
    d = Doc()
    a = d.add_asset(VIDEO, engine.probe(VIDEO))
    plan = T.call_tool("plan_edit", d, {"targetSeconds": 100, "style": "variety"})
    applied = T.call_tool("apply_plan", d, {})
    again = T.call_tool("apply_plan", d, {})
    unknown = T.call_tool("nope_tool", d, {})
    doc = {
        "asset": {k: a.get(k) for k in ("id", "name", "duration", "width", "height", "fps")},
        "tools": [t["name"] for t in T.catalog_describe()
                  if t["name"] in ("plan_edit", "apply_plan")],
        "plan_edit": plan,
        "apply_plan": applied,
        "apply_plan_again": again,
        "unknown_tool": unknown,
        "doc_after": {
            "duration": d.duration(),
            "tracks": [t["id"] for t in d.tracks],
            "clips": [{"track": c["track"], "start": c["start"],
                       "srcStart": c["srcStart"], "srcEnd": c["srcEnd"],
                       "planId": c.get("planId"), "eventId": c.get("eventId"),
                       "role": c.get("role"), "scale": c.get("scale"),
                       "text": c.get("text")}
                      for c in d.clips],
            "markers": [m["label"] for m in d.markers],
            "undo_depth": len(d._undo),
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "04-tool-evidence.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"planId": plan.get("planId"),
                      "segments": len(plan.get("segments") or []),
                      "applied": applied.get("applied"),
                      "punchIns": applied.get("punchIns"),
                      "captions": applied.get("captions"),
                      "again": again.get("alreadyApplied"),
                      "unknown": unknown.get("ok")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
