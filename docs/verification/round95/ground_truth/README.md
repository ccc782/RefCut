# 人工逐字真值集（第 95 轮）

## 状态

**未完成人耳标注。**

- 标注模板：`template_4min.csv`（83 行，5 组，已生成）
- 评分器：`scripts/round95/ground_truth.py score <csv>`
- `human_start` / `human_end` 目前全部为空，`score` 返回 2 并打印
  `no annotations`；本轮不计算任何真实误差，也不拿机器对拍冒充真值。

## 素材

| 项 | 值 |
|---|---|
| 视频 | `clip_talk_4min.mp4`（245.66 s） |
| 音频 | `%TEMP%\refcut94-4min.wav`（16 kHz 单声道，对齐输入同一份） |
| 字幕来源 | `docs/verification/round94/align_4min_segments.json` |
| 标注批次 | 待填（`annotator` 列） |

## 5 组样本

| 组 | 段起点 | 段终点 | 用途 |
|---|---|---|---|
| 正常语速 | 87.92 | 96.16 | 常规连续对话 |
| 快速语速 | 41.20 | 48.92 | 语速最高段 |
| 段内长停顿 | 189.52 | 201.92 | 停顿/换气 |
| 数字英文 | 由脚本挑选 | — | 数字/英文混合 |
| 低置信/失败 | 181.96 | 184.68 | CTC 失败段（`不必的`） |

每组最多 20 个字，共 83 行。

## CSV 列

| 列 | 说明 |
|---|---|
| `clip_id` / `group` | 组编号与类型 |
| `audio_start` / `audio_end` | 原始音频中的段落范围 |
| `char_index` | 段内第几个字（0 起） |
| `text` | 原文 |
| `model_start` / `model_end` | **模型输出，仅供参考，不是真值** |
| `model_status` | `aligned` / `partial` / `failed` |
| `human_start` / `human_end` | **人工听音频填写的起止（必填）** |
| `annotator` | 标注人 / 批次 |
| `note` | 有争议的边界、听不清、连读等 |

## 标注流程

1. 用 Audacity / Adobe Audition 打开 `refcut94-4min.wav`。
2. 按 `audio_start` 定位，放大波形，逐字标记起止（字头起音到字尾能量结束）。
3. 只填 `human_start` / `human_end`，不要参考 `model_start` 反推。
4. 连读、轻声、重叠处记到 `note`；听不清的字保留空值并在 `note` 说明。
5. 至少两人独立标注同一批，分歧 > 80 ms 的条目复核。

## 评分

```powershell
python -X utf8 scripts/round95/ground_truth.py score docs/verification/round95/ground_truth/template_4min.csv
```

输出：

- 起点 / 终点 / 中心点的绝对误差：mean、median、P90、P95
- ≤100 / 200 / 300 ms 的字符占比
- 按 `aligned` / `partial` / `pseudo` 分组
- 按 5 个素材类型分组

## 约束

- 没有填 `human_start` / `human_end` 之前，报告里不得出现"平均误差 N ms"。
- `model_start` 不能复制到 `human_start`，否则等于拿模型给自己打分。
- 本目录只放标注数据，不放原始视频/音频。
