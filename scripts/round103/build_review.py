# -*- coding: utf-8 -*-
"""第103轮 · 把 quality-samples.json 套进 review_template.html。

用法：python -X utf8 scripts/round103/build_review.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "verification" / "round103"
HERE = Path(__file__).resolve().parent

DIMS = [
    ("understand", "内容理解", "AI 是否理解了人物在说什么"),
    ("relations", "人物关系", "是否识别正确的人物与互动关系"),
    ("value", "事件价值", "这一段是否真的值得剪"),
    ("conflict", "冲突识别", "是否抓住矛盾与争议"),
    ("humor", "笑点识别", "是否识别到真正有趣的内容"),
    ("turn", "反转识别", "是否保留关键转折"),
    ("context", "上下文", "剪切后是否还能看懂"),
    ("inpoint", "入点", "是否切得太早或太晚"),
    ("outpoint", "出点", "是否破坏笑点或事件完整性"),
    ("pace", "节奏", "是否拖沓或过快"),
    ("packaging", "包装", "字幕/花字/音效/贴纸是否恰当"),
    ("watchable", "成片价值", "是否愿意继续看"),
]


def main():
    src = OUT / "quality-samples.json"
    if not src.exists():
        print("先跑 quality_samples.py")
        return 2
    doc = json.loads(src.read_text(encoding="utf-8"))
    data = doc.get("samples") or []
    tpl = (HERE / "review_template.html").read_text(encoding="utf-8")
    html = (tpl.replace("__DATA__", json.dumps(data, ensure_ascii=False))
               .replace("__DIMS__", json.dumps([list(d) for d in DIMS],
                                               ensure_ascii=False)))
    dst = OUT / "review.html"
    dst.write_text(html, encoding="utf-8")
    print("wrote %s (%d bytes, %d samples)" % (dst, len(html), len(data)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
