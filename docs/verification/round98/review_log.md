# 第 98 轮人工复核记录

状态：**未开始（没有人工标注，复核队列为空）**。

流程：

1. 两名标注人完成 `annotator_A.csv` / `annotator_B.csv`。
2. `truth.py compare` 生成 `compare.json` 与 `review_queue.csv`。
3. 第三名复核人逐条听 `review_queue.csv` 对应音频，填写：
   - `reviewed=1`
   - `human_start` / `human_end`（复核后的最终时间）
   - `review_note`（为什么取这个边界）
4. 复核完成后运行 `truth.py adjudicate`；已有复核记录时工具默认拒绝覆盖。
5. 只有 `consensus`（双人 <=80ms）与复核完成的条目进入高可信评分。

当前统计：待复核 0 条，已完成 0 条。
