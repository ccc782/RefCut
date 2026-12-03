# 用户指定素材 · 飘柔

## 源

```text
D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4
```

- 220.451s / 3840×2160 / 50fps / HEVC + AAC
- SHA256 `9F57E62E018C0EC5D80131789AD8627F22658024EF9A143EBD3EEA142BA38BFC`
- 素材 ID `8044e44e50e0`

## 链路

```text
asr.transcribe
  → understanding.analyze(transcript)
  → decide.build(target=120, style=variety)
  → repair_plan (源区间重叠)
  → apply_export
```

## 结果

- ASR：40 段 / 209.6s 语音 / 1048 字
- 理解：8 窗口 / 16 事件
- 初版方案：7 段 / 120.97s / `p_3464626e7520`
- 修复后方案：6 段 / 114.92s
- 成片：`C:\RefCutTest\refcut110-piaorou-repaired\round105-r110-piaorou-repaired.mp4`
- 成片：324,160,064 字节 / 114.92s / 3840×2160 / 50fps

## 证据

- `asr.json`：ASR 原始分段
- `piaorou-plan.json`：模型初版方案
- `piaorou-plan-repaired.json`：重叠修复后的最终方案
- `piaorou-plan-repair.json`：修复记录
- `piaorou-decision.json`：决策记录
- `summary.json`：初版摘要
- `../audit-piaorou-repaired/report.md`：修复后审计
- `../export-piaorou-repaired/apply-export-r110-piaorou-repaired.json`：导出检查

## 复现

```powershell
python scripts\round110\run_new_material.py `
  --source "D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4" `
  --target 120 --style variety

python scripts\round110\repair_plan.py `
  --plan docs\verification\round110\real-piaorou\piaorou-plan.json `
  --out docs\verification\round110\real-piaorou\piaorou-plan-repaired.json `
  --report docs\verification\round110\real-piaorou\piaorou-plan-repair.json

python scripts\round105\apply_export_4min.py `
  --video "D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4" `
  --plan docs\verification\round110\real-piaorou\piaorou-plan-repaired.json `
  --tag r110-piaorou-repaired `
  --work C:\RefCutTest\refcut110-piaorou-repaired `
  --outdir docs\verification\round110\export-piaorou-repaired
```
