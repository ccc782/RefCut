# 第三阶段 A-最终验收修复报告

> 范围：只修素材理解验收漏洞。未改 UI、未改 Agent Runtime、未进入第三阶段 B。
> 代码提交：`d667069`（父提交 `aa4df10`）
> 验收对象：`app/core/understanding.py`、`tools/test_stage3a_fix.py`、`tools/verify_stage3a.py`

## 一、本轮修了什么

### 1. 一小时素材 e75–e78 没有可靠画面证据

检查了 `e75`、`e76`、`e77`、`e78` 的原始窗口与拼图。这四个窗口的拼图是直播软件界面 / 录屏，
没有可判读的人脸表情。修复前它们仍带着确定情绪（不满 / 调侃 / 平静 / 平静），但
`emotionEvidenceVisual` 是空的——等于用台词推断给情绪背书。

修复后：

- `emotionType` 全部降为 `unknown`
- 原判断保留到 `emotionCandidate`（不满 / 调侃 / 平静 / 平静），供人工核对
- `visualEvidenceInsufficient=true`
- `emotionEvidenceNote` 写明“本窗拼图无法判读表情，情绪类型降为 unknown”
- 没有补造任何画面证据

同一规则还额外抓出了 `e79`（把“手机录制的直播界面”当情绪画面证据）和
`e80`（画面证据只有一个 `unknown`），两条也一并降为 `unknown`。

### 2. 台词层画面证据收紧

窗口返回的 `basis` 只是来源大类，单条 `evidence` 仍可能是
“文本内容带有质疑语气”这种推断。修复前只要 `basis` 含“画面”，整条 evidence
就会被写进 `emotionEvidenceVisual`。

现在 `evidence_is_visual()` 同时检查三件事：

1. `basis` 是画面来源；
2. evidence 不是“文本 / 文字 / 无法判断 / 看不清 / 未出镜 / 无对应人物 / unknown”这类说明；
3. evidence 必须含看得见的表情/神态线索（表情、笑容、皱眉、嘴角、眼神、点头、口型等）。

只描述界面、字幕、动作、旁白语气的条目，不再进入 `emotionEvidenceVisual`。

### 3. 同一句跨窗口时的覆盖问题

同一句台词可能落在两个窗口。修复前后到的纯文本行会覆盖前一个窗口已经拿到的画面证据，
出现“有画面证据但 `emotionSource=text-only`”的矛盾。现在：

- 纯文本行不覆盖已有画面证据；
- 画面行到达时清掉之前的 `emotionCandidate` / `emotionEvidenceNote`，并写回
  `emotionSource="window"`。

### 4. 验收脚本支持一小时素材

`tools/test_stage3a_fix.py` 和 `tools/verify_stage3a.py` 均支持第三个参数：

```powershell
python tools\test_stage3a_fix.py  short.json long.json hour.json
python tools\verify_stage3a.py    short.json long.json hour.json
```

新增/覆盖的检查：

- 事件 ID、人物 ID、`groupId`、`parentEventId`、`relatedEventIds` 完整性
- 事件线时间排序、重复引用、引用有效性
- `emotionEvidenceText` 与 `emotionEvidenceVisual` 双证据
- 177 个窗口的分析状态（完成 / 待跑 / 失败）
- 人物 `linkUncertain` 标记
- 事件线覆盖率如实输出，低覆盖率不算程序失败

## 二、修复前后 JSON 对照

对照文件：

- 修复前：`docs/evidence/stage3a-before/hour.json`（上一轮验收包原件）
- 修复后：`docs/evidence/stage3a-after/hour.json`

### 2.1 e75–e78（本轮点名）

| 事件 | 修复前 emotionType | 修复前 画面证据 | 修复后 emotionType | 保留候选 | 视觉证据不足 |
|---|---|---|---|---|---|
| e75 | 不满 | `[]` | unknown | 不满 | true |
| e76 | 调侃 | `[]` | unknown | 调侃 | true |
| e77 | 平静 | `[]` | unknown | 平静 | true |
| e78 | 平静 | `[]` | unknown | 平静 | true |

四条都带 `emotionEvidenceNote`：

> 缺少可靠画面证据：本窗拼图无法把可判读表情对应到说话人，情绪类型降为 unknown

### 2.2 同规则额外抓出的两条

| 事件 | 修复前 emotionType | 修复前 画面证据 | 修复后 | 保留候选 |
|---|---|---|---|---|
| e79 | 平静 | `画面显示手机录制的直播界面，包含四个视频封面（抓东等）` | unknown | 平静 |
| e80 | 调侃 | `unknown` | unknown | 调侃 |

e79 是界面描述，e80 是空值占位；两者都不能给情绪背书。

### 2.3 一小时素材整体对照

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 台词总数 | 1507 | 1507 |
| 台词有 `emotionEvidenceVisual` | 1164 | 44 |
| 台词把文本推断写进画面证据 | 256 | 0 |
| 事件 `emotionType=unknown` | 29 / 296 | 272 / 296 |

这不是“情绪识别退步”，而是把字幕、界面、动作描述从画面情绪证据里清出去。
一小时素材大部分时间是软件界面 / 文档录屏，本来就没有可判读的人脸；
修复前 1164 条“画面证据”里绝大多数是字幕和界面。

## 三、一小时素材重新验收

素材：`D:\BaiduNetdiskDownload\抖音直播东东艺术家_2026-11-10_19-34-42.mp4`
5294.6 秒，1280×720，30fps。

| 项 | 结果 |
|---|---|
| 窗口 | 177 / 177，失败 0，待跑 0 |
| 事件 / 组 | 296 / 270 |
| 事件线 | 5 条 |
| 画面人物 | 13 个；P1 60 窗、P2 30 窗；11 人覆盖 ≥2 窗 |
| 声纹簇 | S1 / S2 均无法稳定对应画面人物，`personId=null` |
| 人物不确定 | 8 人 `linkUncertain=true` |
| 非画面人物 | 4 条 `peopleSkipped` |
| 事件线覆盖 | 15 / 270 组代表；重点事件 18 个，未入线 16 个 |
| 模型成本 | 累计 194 调用 / 405,763 prompt / 224,591 completion / 2,216.5 秒 |
| 本次复跑 | 0 调用 / 76.4 秒墙钟（全缓存重算后处理） |

事件类型分布：

| 类型 | 数量 |
|---|---|
| 解释 | 133 |
| 调侃 | 35 |
| 回应 | 35 |
| 其他 | 24 |
| 质疑 | 22 |
| 嘲讽 | 11 |
| 互怼 | 11 |
| 铺垫 | 8 |
| 结果 | 6 |
| 转述冲突 | 4 |
| 意外 | 3 |
| 现场冲突 | 2 |
| 误解 | 1 |
| 情绪爆发 | 1 |

情绪分布（最终验收口径）：

| 情绪 | 数量 |
|---|---|
| unknown | 272 |
| 平静 | 9 |
| 调侃 | 7 |
| 不满 | 7 |
| 嘲讽 | 1 |

## 四、三条素材统一验收

来自 `tools/verify_stage3a.py` 的真实输出：

| 项 | 短片 | 长片 | 一小时 |
|---|---|---|---|
| 时长 | 203.3 s | 2134.1 s | 5294.6 s |
| 窗口 | 7 / 7 | 72 / 72 | 177 / 177 |
| 失败窗口 | 0 | 0 | 0 |
| 台词 | 52 | 131 | 1507 |
| 说话人簇 | 2 | 2 | 2 |
| 人物记录 | 7 | 72 | 177 |
| 事件 | 15 | 91 | 296 |
| 事件线 | 2 | 3 | 5 |
| 画面人物 | 2 | 6 | 13 |
| 人物不确定 | 0 | 3 | 8 |
| 弱确认 | 2 | 1 | 4 |
| 事件线覆盖 | 7 / 11 | 22 / 59 | 15 / 270 |
| 结果 | PASS | PASS | PASS |

关键复测：

- 短片 187–197 秒：`e15` 互怼 / 调侃，不是愤怒；`emotionEvidenceVisual` 4 条。
- 长片 175–182 秒：`e10` 转述冲突，与回应 `e9` 同组 `g6`，不是现场冲突。
- 长片 383–396 秒：`e18` 互怼 / 调侃，不是争论。
- 一小时 e75–e78：全部 unknown + 视觉证据不足说明。

## 五、人物身份三指标（必须分开看）

| 指标 | 短片 | 长片 | 一小时 |
|---|---|---|---|
| 跨窗关联成功 | P1/P2 各 7 窗 | P1 66 窗、P2 63 窗 | 13 人；P1 60 窗、P2 30 窗 |
| 真实身份确认成功 | 0 | 0 | 0 |
| 声纹与画面人物匹配成功 | S1→P2 0.71；S2 无 | S2→P2 0.62；S1 无 | S1、S2 均无 |

说明：

- “跨窗关联”只说明同一套座位/衣着/发型特征被稳定串起来，不等于知道这个人是谁。
- “真实身份确认”本轮没有做：没有姓名、账号、人工标注，只有座位和外观。
- “声纹匹配”是声纹簇到画面人物的多数句映射，不等于身份确认。
- 没有为了通过测试把 `linkUncertain` 改成 false：长片 P1/P2、一小时 8 人都保留不确定。

## 六、自动化测试

命令：

```powershell
cd C:\CLuda\RefCut
$env:PYTHONIOENCODING='utf-8'
python tools\test_stage3a_fix.py docs\evidence\stage3a-after\short.json docs\evidence\stage3a-after\long.json docs\evidence\stage3a-after\hour.json
python tools\verify_stage3a.py   docs\evidence\stage3a-after\short.json docs\evidence\stage3a-after\long.json docs\evidence\stage3a-after\hour.json
```

结果：

```
检查项失败 0 个
结果: PASS

总结果: PASS
```

完整输出：

- `docs/verification/stage3a-fix-test.txt`
- `docs/verification/stage3a-fix-verify.txt`

脚本额外打印的真实覆盖率（不当失败处理）：

```
short: 事件线覆盖 7/11 组代表；重点事件 3，未入线 0
long : 事件线覆盖 22/59 组代表；重点事件 5，未入线 3：e18,e36,e51
hour : 事件线覆盖 15/270 组代表；重点事件 18，未入线 16
```

## 七、Git Diff

- 提交：`d667069 fix(understand): 情绪证据只认可见表情；无画面证据降 unknown 并保留候选`
- 父提交：`aa4df10`
- 修改文件：`app/core/understanding.py`（+97 / −4）
- 完整 diff：`docs/verification/stage3a-final-diff.patch`

`docs/` 与 `tools/` 在 `.gitignore` 中，不进 Git；验收脚本与证据随验收包 zip 交付。

## 八、未解决问题

1. **一小时素材 272/296 事件情绪 unknown**：素材大部分是软件界面/录屏，没有可判读人脸。
   当前只在有表情类画面证据时给确定情绪，其余保留 `emotionCandidate` 供人工核对。
   要提升覆盖率，需要引入语音韵律情绪模型或人工标注，不能靠字幕猜。
2. **声纹簇与画面人物仍不能稳定对应**：一小时 S1/S2 都是 null；长片 S1 也是 null。
   需要换声纹模型或人工标注，不能强行合并。
3. **真实身份确认未实现**：13 个画面人物只有座位/外观，没有姓名级身份。
4. **事件线覆盖率偏低**：一小时 15/270、长片 22/59、短片 7/11。
   规则是“没有明确回应/反转关系就不硬串”，因此低覆盖率是如实结果，不是程序失败。
5. **画面情绪证据是模型对拼图的文字描述**，不是表情分类器的置信分数；
   同一窗重跑可能出现描述差异，缓存固定后稳定。
6. **同一句跨窗口合并**采用“画面优先、后到画面覆盖”的策略；
   两个窗口都给出不同表情描述时，保留最后一个，尚未做冲突投票。

## 九、结论

第三阶段 A 的最终验收修复完成：

- e75–e78 已按真实画面证据降为 unknown，并写明原因；
- 台词层不再把文本推断写进画面证据（一小时 256 → 0）；
- 验收脚本支持一小时素材，三条素材统一 PASS；
- 人物三项指标分开报告，没有篡改 `linkUncertain`；
- 低事件线覆盖率和大量 unknown 如实披露。

本轮到此停止，不进入第三阶段 B，不改 UI，不改 Agent Runtime。
