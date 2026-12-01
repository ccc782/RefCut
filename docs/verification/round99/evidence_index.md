# 第 99 轮 · 真实素材与历史验收证据索引

> 只索引仓库内已有证据；原始视频 `C:\RefCutTest\*.mp4` 不入库。

## 1. 多轨合成 / 预览 / 导出

| 证据 | 内容 | 结论 |
|---|---|---|
| `docs/verification/stage1-final/results.json` | t1–t10 十项测试 | 10 项 `ok:true`：双视频轨、贴纸、动态字幕、图片、混音、裁剪、关键帧、导出一致 |
| `docs/verification/stage1-final/t10_save.refcut` | 保存/重开工程 | 重开后一致 |
| `docs/verification/stage1-final/*.mp4/*.png` | 实际渲染产物 | 可逐帧对照 |
| `docs/verification/real-20261128/report.json` | 6 轨 / 78 段 / 183.267 s | 真实工程合成通过 |
| `docs/verification/round97/export_sync96.json` | 128 clips → 128 ASS | drift 0.0 ms，docUnchanged=true |
| `docs/字幕渲染容差.md` | 浏览器 vs libass | 位置/字号/行盒可对齐；抗锯齿有容差 |

## 2. Agent

| 证据 | 内容 | 结论 |
|---|---|---|
| `docs/verification/stage2-acp/acp_run.json`（51 KB） | 外部 Codex 连续 7 项任务 | 读工程→找冲突→缩短→加字幕贴纸音效→自检修复→剪 3 秒→中途取消继续 |
| `docs/verification/stage2-acp/bridge_run.json` | 桥接记录 | MCP 工具调用闭环 |
| `docs/第二阶段-Agent架构审计.md` | 架构与证据 | ACP + MCP + 42 工具 |
| `docs/verification/round93/gpu93-tasks.jsonl` | 354 条任务 | 产品路径 GPU 记录 |

## 3. ASR / 对齐 / 字幕

| 证据 | 内容 | 结论 |
|---|---|---|
| `docs/verification/round93/asr_compare.json` | SenseVoice vs Whisper small/medium | medium 热词 70、一致率 0.8206、峰值 2323 MB |
| `docs/verification/round93/longrun_60min.json` | 60 min Whisper medium GPU | 373.7 s，RTF 0.1038，人脸 324 个 |
| `docs/verification/round93/longrun_20min.json` | 20 min | 208.9 s，RTF 0.1741 |
| `docs/verification/round94/align_60min.json` | CTC 对齐 | 640 段：486 aligned / 112 partial / 42 failed；11561 字 CTC |
| `docs/verification/round96/real_runs.json` | 4/20/60 min 冷启动 | 全链路耗时与字符状态 |
| `docs/verification/round98/status.json` | 人工真值 | A PASS；B/C BLOCKED（0 字） |
| `docs/verification/round98/slices/` + `packets/` | 盲标包 | 103 字符 / 6 组 |

## 4. GPU

| 证据 | 内容 | 结论 |
|---|---|---|
| `docs/verification/round93/coverage_audit.json` | 产品工作流覆盖 | face=DML、ASR=DirectCompute、export=AMF、decode/frame=CPU（实测更快） |
| `docs/verification/round93/concurrent_test.json` | ASR + 导出并发 | 49.39 s / 2.247 s 同时成功 |
| `docs/verification/round93/vram_test.json` | 未知显存/取消/强杀 | 保守串行；取消后进程归零；强杀 180 s 冷却 |
| `docs/verification/round93/p2_backend.json` | 跟踪/OpenCL | CPU 3.639 s < OpenCL 4.685 s，保留 CPU |
| `docs/verification/gpu91-dml-compare.txt` | DML vs CPU | 真实推理对照 |
| `docs/verification/gpu92-tasks.jsonl` 等 | 第 92 轮任务 | 长任务/稳定性 |

## 5. 素材理解

| 证据 | 内容 | 结论 |
|---|---|---|
| `dist/RefCut-第三阶段A-最终验收/02-实测结果/1小时直播/understanding.json`（2.07 MB） | 1 h 理解结果 | 窗口/事件/人物/情绪/证据 |
| `.../短片/understanding.json`（115 KB） | 4 min | 同上 |
| `.../长片/understanding.json`（586 KB） | 35.6 min | 同上 |
| `docs/第三阶段A-情绪证据真实性修复.md` | e140/e200/e213/e274 | 误判已降级 unknown |
| `docs/第三阶段A-最终验收-修复报告.md` | 三类状态 | A 通过；人物身份/说话人匹配分开统计 |

## 6. 未入库但本机存在

| 素材 | 大小 | 用途 |
|---|---|---|
| `C:\RefCutTest\clip_talk_4min.mp4` | ~58 MB | 4 min 对话 |
| `C:\RefCutTest\v20.mp4` | ~? | 20 min 直播 |
| `C:\RefCutTest\v60.mp4` | 6.8 GB | 60 min 直播 |

> 3 h 素材：本机没有，相关验收只能标 UNVERIFIED。
