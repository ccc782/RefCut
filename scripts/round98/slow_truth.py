# -*- coding: utf-8 -*-
"""第98轮 · 慢放标注转换。

慢放文件用 asetrate 生成（时长精确 ×1/speed，无 atempo 漂移）。
标注人在慢放音频里填 slow_start / slow_end（相对该段开头的秒数），
本工具换算成原片绝对时间，输出 truth.py 能直接 validate / score 的 CSV。

  human_start = audio_start + slow_start * speed
  human_end   = audio_start + slow_end   * speed

用法：
  python -X utf8 scripts/round98/slow_truth.py convert <慢放标注.csv> --speed 0.5 [--out 标准标注.csv]
"""
import csv
import sys
from pathlib import Path

BASE = ["clip_id", "group", "audio_start", "audio_end", "char_index", "text",
        "human_start", "human_end", "undetermined", "annotator", "note",
        "truth_status", "truth_source"]
EXTRA = ["slow_start", "slow_end"]


def truthy(v) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "y")


def main(argv):
    if len(argv) < 3 or argv[1] != "convert":
        print(__doc__)
        return 2
    src = Path(argv[2])
    speed = 0.5
    if "--speed" in argv:
        speed = float(argv[argv.index("--speed") + 1])
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else src.with_name("标注完成.csv")
    rows = list(csv.DictReader(src.open(encoding="utf-8-sig", newline="")))
    written, counts, issues = [], {}, []
    for i, r in enumerate(rows, 2):
        row = {c: r.get(c, "") for c in BASE}
        a0 = float(r["audio_start"])
        a1 = float(r["audio_end"])
        ss = str(r.get("slow_start") or "").strip()
        se = str(r.get("slow_end") or "").strip()
        if truthy(r.get("undetermined")):
            status = "undetermined"
        elif not ss and not se:
            status = "unfilled"
        elif not ss or not se:
            status = "invalid"
            issues.append({"row": i, "clip": r["clip_id"], "char": r["char_index"], "reason": "half_filled"})
        else:
            try:
                xs, xe = float(ss), float(se)
            except ValueError:
                status = "invalid"
                issues.append({"row": i, "clip": r["clip_id"], "char": r["char_index"], "reason": "not_number"})
                xs = xe = None
            if xs is not None:
                limit = (a1 - a0) / speed + 0.10
                if xe <= xs:
                    status = "invalid"
                    issues.append({"row": i, "clip": r["clip_id"], "char": r["char_index"], "reason": "end_le_start"})
                elif xs < -0.05 or xe > limit:
                    status = "invalid"
                    issues.append({"row": i, "clip": r["clip_id"], "char": r["char_index"],
                                   "reason": "outside_slow_clip", "slow": [xs, xe], "limit": round(limit, 3)})
                else:
                    row["human_start"] = "%.3f" % (a0 + xs * speed)
                    row["human_end"] = "%.3f" % (a0 + xe * speed)
                    status = "ok"
        row["annotator"] = r.get("annotator", "")
        if not row["annotator"]:
            row["annotator"] = "ME"
        row["truth_status"] = {"ok": "consensus"}.get(status, status)
        row["truth_source"] = "single_slow"
        written.append(row)
        counts[status] = counts.get(status, 0) + 1
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=BASE, extrasaction="ignore")
        wr.writeheader()
        wr.writerows(written)
    print("written:", out, "speed:", speed)
    print("counts:", counts)
    if issues:
        print("issues:", issues[:10], "..." if len(issues) > 10 else "")
    return 0 if counts.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))