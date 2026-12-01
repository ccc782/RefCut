# 第 98 轮盲标说明（交给两名标注人）

## 你能看什么

- 你自己的 CSV：`packets/annotator_A.csv` 或 `packets/annotator_B.csv`
- 对应音频切片：`slices/g1_*.wav` … `slices/g6_*.wav`

## 你不能看什么

- 另一个人的 CSV。
- `model_predictions_4min.csv`（模型答案）。
- 第 95 轮 `template_4min.csv`（里面有模型列）。

## 怎么填

1. 用 Audacity/Audition 打开切片，按 `clip_id` 对应到组。
2. 逐字听，按发音实际起止填写 `human_start` / `human_end`（秒，3 位小数）。
3. 听不清、连读无法分开：`undetermined` 填 `1`，时间留空，`note` 写原因。
4. 不要参考任何模型时间；不要为了整齐而把每个字填成等长。
5. 保存时保持 UTF-8 CSV，不要改列名，不要删行。

## 完成后

把文件原样交给验收人，不要自行改分或对照模型修改。
