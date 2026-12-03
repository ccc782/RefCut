# -*- coding: utf-8 -*-
"""第109轮 · 对已有方案/工程/成片执行剪辑质量审计。

只读输入，不重新跑理解、不重新决策、不重新导出。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import quality_audit as qa  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--decision", required=True)
    ap.add_argument("--project")
    ap.add_argument("--understanding")
    ap.add_argument("--video")
    ap.add_argument("--source")
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--label", default="audit")
    ap.add_argument("--max-review", type=int, default=24)
    ap.add_argument("--no-replay-check", action="store_true")
    args = ap.parse_args(argv)

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    result = qa.audit(
        args.plan, args.decision, args.project, args.understanding,
        args.video, args.source,
        options={"maxReview": args.max_review, "label": args.label},
    )
    (outdir / "audit.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / "snapshot.json").write_text(
        json.dumps(result["snapshot"], ensure_ascii=False, indent=2), encoding="utf-8")
    mapping = {
        "stats": result["mapping"]["stats"],
        "segments": result["mapping"]["segments"],
        "cuts": result["mapping"]["cuts"],
        "bySourceEvent": result["mapping"]["bySourceEvent"],
        "byOutput": result["mapping"]["byOutput"],
        "byUnit": result["mapping"]["byUnit"],
        "sourcePath": result["mapping"].get("sourcePath", ""),
    }
    (outdir / "mapping.json").write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    qa.write_report(result, outdir / "report.md", title="%s · 剪辑质量审计" % args.label)
    qa.write_review_html(result, outdir / "review.html", title="%s · 人工重点观看" % args.label)
    summary = {
        "label": args.label,
        "fingerprint": result["resultFingerprint"],
        "counts": result["summary"]["counts"],
        "total": result["summary"]["total"],
        "dimensions": result["summary"]["byDimension"],
        "mapping": result["summary"]["mapping"],
        "av": result["summary"]["av"],
        "modelCalls": result["modelCalls"],
        "semanticEngine": result["semanticEngine"],
        "outdir": str(outdir),
    }
    (outdir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not args.no_replay_check:
        replay = qa.replay(outdir / "snapshot.json")
        (outdir / "replay.json").write_text(
            json.dumps(replay, ensure_ascii=False, indent=2), encoding="utf-8")
        summary["replay"] = replay
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if (summary.get("replay") or {}).get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
