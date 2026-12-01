# -*- coding: utf-8 -*-
"""第98轮单人人工真值：把填好的 annotator CSV 转成 truth.py score 可读的格式。

truth.py 的 score 只接受 truth_status=consensus 的行（原本为双人流程设计）。
本轮是「单人标注 + 自动对比」，所以把单人结果显式标成 consensus，
并在 truth_source 里写 single，便于与旧的双人 consensus 区分。

不会修改输入文件，也不会读写 model_predictions。

用法：
  python -X utf8 scripts/round98/single_truth.py make <annotator.csv> [--out truth_single.csv]
"""
import csv
import sys
from pathlib import Path

COLS = ["clip_id", "group", "audio_start", "audio_end", "char_index", "text",
        "human_start", "human_end", "undetermined", "annotator", "note",
        "truth_status", "truth_source"]


def truthy(v) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "y")


def main(argv):
    if len(argv) < 3 or argv[1] != "make":
        print(__doc__)
        return 2
    src = Path(argv[2])
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else src.with_name("truth_single.csv")
    rows = list(csv.DictReader(src.open(encoding="utf-8-sig", newline="")))
    written, counts = [], {}
    for r in rows:
        row = {c: r.get(c, "") for c in COLS}
        hs = str(r.get("human_start") or "").strip()
        he = str(r.get("human_end") or "").strip()
        if truthy(r.get("undetermined")):
            status = "undetermined"
        elif not hs and not he:
            status = "unfilled"
        elif not hs or not he:
            status = "invalid"
        else:
            try:
                status = "consensus" if float(he) > float(hs) else "invalid"
            except ValueError:
                status = "invalid"
        row["truth_status"] = status
        row["truth_source"] = "single"
        counts[status] = counts.get(status, 0) + 1
        written.append(row)
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = COLS + [c for c in rows[0] if c not in COLS] if rows else COLS
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        wr.writeheader()
        wr.writerows(written)
    print("written:", out)
    print("counts:", counts)
    return 0 if counts.get("consensus") else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))