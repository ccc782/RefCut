# 第100轮 · GPU / 执行设备记录

来源：`%LOCALAPPDATA%\RefCut\logs\gpu-tasks.jsonl`，只取 2026-12-01 16:25 之后的记录。

共 147 条。

| 任务 | 实际设备 | 次数 | 累计耗时(s) | 显存(MB) | 回退原因 |
| --- | --- | --- | --- | --- | --- |
| asr.decide | gpu:directcompute | 1 | 0.00 | 未知 | — |
| gpu.heavy_slot | gpu | 1 | 200.00 | 2323 | 显存不可读，按单模型串行 + 进程占用监控执行 |
| asr.align | cpu | 30 | 8.53 | 未知 | 默认 CPU（DML 对 int8 量化模型会崩溃，未启用） |
| asr.whisper-gpu | gpu:directcompute | 1 | 207.52 | 1462 | — |
| render.export | gpu:h264_amf | 2 | 16.23 | 未知 | GPU 优先（实测编码速度约 3 倍） |
| asr.gender | cpu:numpy | 1 | 6.05 | 未知 | — |
| engine.scene_cuts | cpu | 1 | 19.90 | 未知 | 硬件解码更慢（0.35s vs CPU 0.22s），按实测走 CPU |
| understand.voice_features | cpu:numpy | 1 | 3.62 | 未知 | — |
| understand.cluster_speakers | cpu | 1 | 5.27 | 未知 | F0+MFCC 是 numpy 实现；sherpa-onnx 2.0.3 只认 cpu/cuda，本机无 torch/cupy 数值后端。实测 203 秒素材 0.48 秒，1 小 |
| frames.grab | cpu | 108 | 16.50 | 未知 | 硬件解码更慢（0.32s vs CPU 0.20s），按实测走 CPU |

## 说明

- 本轮新增的 `decide` / `decide_apply` 是纯 CPU 逻辑（JSON + 规则），
  不申请 GPU，也不该假装用了 GPU。
- 真正跑 GPU 的是三处：ASR（Whisper medium / DirectCompute）、
  人脸（YuNet / DirectML）、导出编码（h264_amf）。
- 解码按第 93 轮的实测策略走 CPU：硬件解码比 CPU 慢（0.32s vs 0.20s），
  不为了「看起来用了 GPU」而变慢。
- `gpuMemoryUsed = -1` 表示后端读不到进程显存；按第 93 轮约定标未知，不当成 0。