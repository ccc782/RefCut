# 第109轮 · 剪辑质量审计证据

本目录保存对第107轮决策快照 / 第108轮真实成片的只读审计结果。
审计过程不重新跑素材理解、不重新调用模型、不重新生成方案、不重新导出。

## 目录

| 路径 | 内容 |
| --- | --- |
| `audit-4min/` | 4 分钟素材：`audit.json`、`snapshot.json`、`mapping.json`、`report.md`、`review.html`、`summary.json`、`replay.json` |
| `audit-60min/` | 60 分钟素材：同上 |
| `regression/` | round100–109 历史回归日志与 `summary.json` |
| `test-round109.json` | 本轮新增单元测试结果（34/34） |
| `run-audit-4min.log` | 4 分钟审计完整控制台输出 |
| `run-audit-60min.log` | 60 分钟审计完整控制台输出 |

## 输入（只读）

### 4 分钟

- 方案：`docs/verification/round105/real-4min/after105-run1-plan.json`
- 决策：`docs/verification/round105/real-4min/after105-run1-decision.json`
- 工程：`C:\RefCutTest\refcut108-4min-final\round105-r108-4min-final.refcut`
- 成片：`C:\RefCutTest\refcut108-4min-final\round105-r108-4min-final.mp4`
- 原素材：`C:\RefCutTest\clip_talk_4min.mp4`

### 60 分钟

- 方案：`docs/verification/round107/real-60min/run3-plan.json`
- 决策：`docs/verification/round107/real-60min/run3-decision.json`
- 工程：`C:\RefCutTest\refcut108-60min-final2\round105-r108-60min-final2.refcut`
- 成片：`C:\RefCutTest\refcut108-60min-final2\round105-r108-60min-final2.mp4`
- 原素材：`C:\RefCutTest\v60.mp4`

## 复现命令

在仓库根目录执行：

```powershell
$env:PYTHONIOENCODING='utf-8'

python scripts\round109\run_audit.py `
  --plan docs\verification\round105\real-4min\after105-run1-plan.json `
  --decision docs\verification\round105\real-4min\after105-run1-decision.json `
  --project C:\RefCutTest\refcut108-4min-final\round105-r108-4min-final.refcut `
  --video C:\RefCutTest\refcut108-4min-final\round105-r108-4min-final.mp4 `
  --source C:\RefCutTest\clip_talk_4min.mp4 `
  --outdir docs\verification\round109\audit-4min --label 4min

python scripts\round109\run_audit.py `
  --plan docs\verification\round107\real-60min\run3-plan.json `
  --decision docs\verification\round107\real-60min\run3-decision.json `
  --project C:\RefCutTest\refcut108-60min-final2\round105-r108-60min-final2.refcut `
  --video C:\RefCutTest\refcut108-60min-final2\round105-r108-60min-final2.mp4 `
  --source C:\RefCutTest\v60.mp4 `
  --outdir docs\verification\round109\audit-60min --label 60min
```

只重放已有快照、不重新扫描视频：

```powershell
python -m core.quality_audit --replay docs\verification\round109\audit-4min\snapshot.json
```

（`python -m core.quality_audit` 需在 `app` 目录或已把 `app` 加入 `PYTHONPATH`。）

## 确定性

两次独立运行的审计指纹一致：

- 4min：`7b0f20f1a12ddef6eb15f6fa770a0bebf8719f392e089b8870ccb649ef3b560b`
- 60min：`4d3990a5e3df705803a1489e2ceb9280996ec66b5f3951c78caeaad1bb7c099f`

`replay.json` 中 `ok=true`；篡改任一输入文件后重放会返回
`reason=input_changed`，不覆盖原审计结果。

## 测试

```powershell
python scripts\round109\test_round109.py
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\round109\run_regression.ps1
```

本轮新增 34/34 PASS；round100–109 历史回归 432/432 PASS。

## 边界

- 本轮没有新增 AI 语义调用（`modelCalls=0`）。笑点/冲突/叙事关系判断复用
  第101轮 understanding 已有的事件字段，属于“规则检查 AI 语义产物”。
- 画面与声音只做自动抽帧/音轨/花字/推拉层检查；人物反应镜头、
  背景音乐干扰、音量变化等主观项仍需人工观看。
- `review.html` 可直接跳转原素材/成片时间，供人工重点复核。
