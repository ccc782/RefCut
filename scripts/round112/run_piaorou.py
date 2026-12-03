# -*- coding: utf-8 -*-
"""第112轮：用飘柔原始素材重跑决策，验证感谢礼物不再进成片。

理解结果复用第110轮的缓存（不做重复 ASR / 窗口分析），
只重新请求决策模型（refresh=True），因此前后差异来自决策层。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source",
                    default=r"D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4")
    ap.add_argument("--target", type=float, default=120.0)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--outdir", default="docs/verification/round112/real-piaorou")
    ap.add_argument("--refresh", action="store_true",
                    help="重新请求模型；默认复用同提示词的缓存响应")
    args = ap.parse_args()

    outdir = ROOT / args.outdir
    outdir.mkdir(parents=True, exist_ok=True)

    print("[decide] start (refresh=%s)" % bool(args.refresh), flush=True)
    r = decide.build(
        args.source, target=args.target, style=args.style,
        use_llm=True, record=True, refresh=bool(args.refresh),
        on_event=lambda m: print("[decide]", m, flush=True),
    )
    if not r.get("ok"):
        raise SystemExit("[decide] failed: %s" % r.get("error"))
    plan = r["plan"]
    (outdir / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    (outdir / "decision.json").write_text(
        Path(r["record"]).read_text(encoding="utf-8"), encoding="utf-8")

    segs = plan.get("segments") or []
    info = {
        "source": args.source,
        "target": args.target,
        "style": args.style,
        "planId": plan.get("planId"),
        "segments": len(segs),
        "durationSeconds": round(sum(
            float(s["timelineEnd"]) - float(s["timelineStart"]) for s in segs), 3),
        "eventIds": [s.get("eventId") for s in segs],
        "validationOk": (plan.get("validation") or {}).get("ok"),
        "summary": plan.get("summary"),
        "contentFunctionAudit": plan.get("contentFunctionAudit"),
        "fingerprint": r.get("fingerprint"),
    }
    (outdir / "summary.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[done]", json.dumps(
        {k: info[k] for k in ("planId", "segments", "durationSeconds",
                              "eventIds", "validationOk")},
        ensure_ascii=False), flush=True)
    print("[audit]", json.dumps(
        info["contentFunctionAudit"], ensure_ascii=False)[:1200], flush=True)


if __name__ == "__main__":
    main()
