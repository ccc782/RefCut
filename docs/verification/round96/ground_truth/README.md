# 人工逐字真值：状态与待办（第 96 轮）

## 状态

**未完成。本轮没有任何人工听音频标注，因此不给出"模型相对真实语音"的毫秒误差。**

能做的都做完了：模板、切段音频、校验、评分、双人比较工具都已跑通并有测试；
缺的只有"人耳听一遍"这一件事，这件事不能由模型代做。

| 项 | 状态 |
|---|---|
| 标注模板（83 行 / 5 组） | 完成：`docs/verification/round95/ground_truth/template_4min.csv` |
| 每组切片音频 | 完成：`docs/verification/round96/annotation_slices/`（5 个 wav + 听音表） |
| 单人校验 / 评分工具 | 完成并测试 |
| 双人比较工具 | 完成并测试（合成数据演示见 `../demo_synthetic/`） |
| 标注员 A 原始 CSV | **未完成** |
| 标注员 B 原始 CSV | **未完成** |
| >80 ms 分歧复核记录 | **未完成** |
| A/B 一致性统计 | **未完成**（工具就绪） |
| 模型 vs 人工精度统计 | **未完成** |

## 待人工完成的具体清单

1. 两个人分别打开 `annotation_slices/g1..g5` 的 5 个 wav（耳机、原速，可 0.5×）。
2. 按 `template_4min.csv` 的 `clip_id + char_index` 逐字填 `human_start` / `human_end`，
   单位秒，精确到 0.01；每段最多 20 字，合计 83 字，约 40–60 分钟。
3. **不要看 `model_start` / `model_end`**，也不要参考已有的字幕条。
4. 连读、轻声、听不清的字写进 `note`；听不清就留空，不要猜。
5. A 存 `annotator_a.csv`，B 存 `annotator_b.csv`，`annotator` 列填人名/批次。
6. 跑校验，把非法行改干净：

   ```powershell
   python -X utf8 scripts/round95/ground_truth.py validate docs\...\annotator_a.csv --audio-duration 245.62
   ```

7. 跑双人一致性，>80 ms 的条目回听复核：

   ```powershell
   python -X utf8 scripts/round95/ground_truth.py compare docs\...\annotator_a.csv docs\...\annotator_b.csv
   ```

8. 复核后再各跑一次单文件评分：

   ```powershell
   python -X utf8 scripts/round95/ground_truth.py score docs\...\annotator_a.csv
   ```

   输出里 `denominator` 会写清 rows / judged / scored / excluded，
   阈值命中率有 le50 / le100 / le150 / le200，按组和状态分开统计。

## 规则

- 两份 CSV 必须独立完成，不允许互相抄，也不允许平均后当真值。
- 没有 `human_start/human_end` 的字符不计入分母，也不算"答对"。
- 人工标注一旦完成，模型误差只能从 `score.json` 读，不能手写。
