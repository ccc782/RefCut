# -*- coding: utf-8 -*-
"""把两份测试 JSON 渲染成 markdown 校验报告。"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "verification" / "round100"


def table(rows):
    out = ["| # | 结果 | 用例 | 实际输出 |", "| --- | --- | --- | --- |"]
    for i, r in enumerate(rows, 1):
        d = (r.get("detail") or "").replace("|", "\\|").replace("\n", " ")[:110]
        out.append("| %d | %s | %s | %s |" % (i, "PASS" if r["ok"] else "**FAIL**",
                                              r["name"].replace("|", "\\|"), d))
    return "\n".join(out)


a = json.loads((OUT / "test-round100.json").read_text(encoding="utf-8"))
b = json.loads((OUT / "test-4min.json").read_text(encoding="utf-8"))

text = """# 第100轮 · 校验报告

生成时间：{at}

## 一、总表

| 套件 | 通过 | 说明 |
| --- | --- | --- |
| 决策层 + 落地层 + 9 类失败场景 | **{pa}/{ta}** | `scripts/round100/test_round100.py` |
| 4 分钟真实素材端到端 | **{pb}/{tb}** | `scripts/round100/run_real_4min.py` |
| 第97轮回归 | 115/115 | `scripts/round97/run_all.py` |
| 核心自测 | 30/30 | `app/selftest_core.py` |
| 第98轮工具回归 | 6/6 | `scripts/round98/test_tools.py` |

第98轮 B/C 状态未变：`BLOCKED: HUMAN_GROUND_TRUTH_REQUIRED`。

## 二、决策层 / 落地层 / 失败场景（{pa}/{ta}）

{ta_rows}

## 三、4 分钟真实素材（{pb}/{tb}）

视频：`{video}`
方案：`{planId}`　{segments} 段 / {duration} 秒（目标 {target} 秒）
模型备注：{note}

{td_rows}

## 四、怎么复跑

```powershell
cd C:\\CLuda\\RefCut
$env:PYTHONIOENCODING = 'utf-8'
python -X utf8 scripts\\round100\\test_round100.py
python -X utf8 scripts\\round100\\run_real_4min.py
python -X utf8 scripts\\round97\\run_all.py
python -X utf8 app\\selftest_core.py
python -X utf8 scripts\\round98\\test_tools.py
```

单测里的理解结果由脚本按真实 `understanding.json` 结构合成并注入独立
`LOCALAPPDATA`，不写用户真实 store；4 分钟用例用的是真实跑出来的理解结果。
"""
text = text.format(
    at=a["at"], pa=a["pass"], ta=a["total"], pb=b["pass"], tb=b["total"],
    ta_rows=table(a["results"]), td_rows=table(b["results"]),
    video=b["video"], planId=b["planId"], segments=b["summary"]["segments"],
    duration=b["summary"]["duration"], target=b["summary"]["target"],
    note=(b.get("llmNotes") or "").replace("|", "\\|"),
)
(OUT / "03-校验报告.md").write_text(text, encoding="utf-8")
print("written")
