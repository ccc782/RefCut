# 第100轮 · 证据索引

| 文件 | 内容 |
| --- | --- |
| `00-架构.md` | 三层结构、三处入口、本轮修掉的缺陷清单 |
| `01-数据流.md` | 生成方案 / 应用方案逐步数据流；时间戳来源表 |
| `02-结构定义.md` | `edit-decision/1` 全字段、Doc 溯源字段、工具入参、失败返回 |
| `03-校验报告.md` | 71 项自动化明细 + 复跑命令 |
| `04-tool-evidence.json` | `plan_edit` / `apply_plan` 的真实调用与返回 |
| `05-真实测试-4min.md` | 4 分钟素材：理解 → 方案 → 多轨 → 预览 → 导出 → 重开 |
| `06-预览与导出.md` | 同一时刻图层、ffprobe、抽帧、重开验证、导出崩溃修复 |
| `07-失败场景.md` | 9 类失败的真实返回与「是否污染工程」 |
| `08-GPU记录.md` / `08-gpu.jsonl` | 本轮 147 条执行设备记录（原始 JSONL 同目录） |
| `09-真实测试-20min.md` | 20 分钟素材全链路 |
| `git100-diff.patch` | 本轮完整 diff |
| `test-round100.json` / `test-4min.json` / `test-20min.json` | 自动化明细（机器可读） |
| `edit-decision-4min.json` / `edit-decision-20min.json` | 两条素材的真实方案 |
| `round100-4min.refcut` / `round100-4min.mp4` | 4 分钟真实工程 / 真实成片 |
| `round100-20min.refcut` / `round100-20min.mp4` | 20 分钟真实工程 / 真实成片 |
| `frame-4min-a.png` / `frame-4min-b.png` | 4 分钟成片抽帧 |
| `frame-20min-a.png` / `frame-20min-b.png` | 20 分钟成片抽帧 |
| `prep20.log` / `prep20-summary.json` / `run20.log` | 20 分钟素材的转写、理解、端到端日志 |
