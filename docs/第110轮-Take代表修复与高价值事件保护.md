# 第110轮 · Take 代表修复与高价值事件保护

- 基线：`master`，第109轮 HEAD `62f0898`
- 本轮性质：修复第109轮真实审计发现的决策缺陷，不扩展审计系统、不改 UI、不改渲染链路
- 真实素材：`clip_talk_4min.mp4`、`v60.mp4`
- 决策方式：离线重放第105/107轮已保存的模型响应，本轮未新增模型请求
- 测试：round100–110 共 **473/473 PASS**

---

## 一、Take 代表丢失的根因

第109轮 60 分钟成片出现 5 组“整组丢失”：

`e16/e17`、`e42`、`e173/e174`、`e187/e188`、`e200`。

根因不是 take 分组本身，而是三条链路没有闭环：

1. **代表选择发生在预算之前。** `take_groups.collapse` 选出代表后，代表仍可能被
   `_fit_budget` 整段删除。
2. **删除行只记录 `replaceWith`，不校验代表是否最终保留。**
   旧逻辑允许“duplicate 已删、代表也没留”的悬空引用。
3. **预算后没有二次代表复核。** 预算删除代表后，同组其他成员仍按 duplicate
   处理，最终整组消失。

本轮新增硬不变量：

```text
duplicate_removed => valid_representative_in_final_selection
```

实现位置：

- `app/core/take_groups.py`：`independent_value()`、`reconcile()`
- `app/core/decide.py`：`_protect_high_value()`、`_final_validate()`、
  预算后 take 代表恢复、`_decision_record()` 删除归因

`_final_validate` 新增四类错误：

`duplicate_representative_missing`、
`duplicate_representative_not_chosen`、
`duplicate_representative_cut`、
`duplicate_representative_not_same_group`。

---

## 二、5 组真实案例修复前后

| 组 | 第109轮问题 | 第110轮处理 | 结果 |
| --- | --- | --- | --- |
| t1 / e16,e17 | e17 代表未保留，e16 按重复删除 | 恢复 e17 为代表，e16 重指到 e17 | 组内容保留 |
| t2 / e42 | e42 代表未保留 | 恢复 e42 代表；e40 合并段同时覆盖 e42 | 组内容保留 |
| e173/e174 | e174 指向的代表未保留 | 代表失效后撤销替换声明；该组无独立语义价值，不强行恢复 | 不再出现悬空 duplicate |
| t5 / e187,e188 | e188 代表未保留 | 恢复 e188 为代表 | 组内容保留 |
| e200 | e200 指向的代表未保留 | 撤销 duplicate 分类；5 秒语气片段无独立价值，不强行塞回 | 不再出现悬空 duplicate |
| t3 / e114（本轮新发现） | 27.08s 代表被预算删除，整组险丢失 | 预算后恢复同组 9.6s 高价值成员作代表，其余成员重指到它 | 组内容保留 |

60 分钟方案统计：

- `takeRepaired = 11`
- `takeRepair` 动作 15 条
- `duplicate_representative_*` 校验错误 **0**
- 最终 13 段，310.36s，`validation.ok = true`

第109轮 5 个 take 类 P1 问题在本轮审计中全部消失。

---

## 三、高价值笑点与冲突保护

本轮不是“高分必留”，而是先判断独立价值、替代关系和预算空间：

- 有有效替代：记录 `covered_by_retained_substitute`，并写入替代 ID。
- 无替代但短：恢复并进入预算保护。
- 无替代且超长：记录 `deferred_budget_tradeoff`，删除行改为 `kind=other`，
  不再伪装成 `filler/low_value`。

### 4 分钟

| 事件 | 第109轮 | 第110轮 |
| --- | --- | --- |
| e11 humor=0.92 | 以 not_selected 删除 | **恢复**，进入成片 |
| e6/e9 conflict=0.88 | 以 context_only 删除 | 由保留的 `u528931bc8f` 覆盖，cut 行写入替代证据 |

### 60 分钟

| 事件 | 第109轮 | 第110轮 |
| --- | --- | --- |
| e51 humor=0.92 | 以 filler 删除 | **恢复** |
| e48 / e83 / e178 | 高价值但未保护 | **恢复**并进入预算保护 |
| e108 humor=0.92, 45.9s | 以 low_value 删除 | 记录 `deferred_budget_tradeoff`，删除行不再标 low_value |
| e114 代表 27.08s | 预算删除后整组丢失 | 恢复同组 9.6s 成员作代表 |
| e91 / e153 | 高价值超长事件被普通预算删除 | 记录 `deferred_budget_tradeoff` |

`highValueAudit` 共 13 项：恢复 4、保留替代 3、预算后恢复 1、
明确预算权衡 4、替代失效 1。

---

## 四、问答、铺垫与叙事关系

本轮接入：

- `_restore_thread_results()`：线索已有多个事件入选但结果缺失时补结果。
- `_restore_thread_responses()`：单方质疑/提问在 120s 内补明确回应。
- `_order_narrative()`：按 `parentEventId` 修正“回应先于铺垫”。
- `_repair_event_coverage()`：同一事件被预算切成碎片时恢复完整事件。

4 分钟结果：

- e3（回应）已排在 e5（e2 合并后的父事件）之后，第109轮“回应先于铺垫”消失。

60 分钟结果：

- e12 作为 e11 的明确回应被恢复。
- e33 的线索结果被恢复，并补齐 3 个必要前置。
- `narrativeClosures = 2`。

仍未解决：

- e11 仍被审计标为“单方质疑”，但 e12 已保留；这是审计关系识别限制。
- e17 只覆盖原事件 37%，e50 线索结果未保留，仍为 P2。

---

## 五、事件边界与节奏

本轮没有设置统一片段长度上下限，只做事件级完整性修复。

仍存在：

- 4 分钟 e5 46.16s 偏长；
- 4 分钟 e3 5.76s 偏短；
- 60 分钟 e17 28.64s / 原事件 78.20s（37%）；
- 60 分钟 e83 4.84s 偏短；
- e188 片段静音占比约 55%。

这些是真实节奏问题，未通过改审计阈值掩盖。

---

## 六、真实方案与导出

### 4 分钟

- 决策来源：`docs/verification/round105/real-4min/after105-run1-decision.json`
- 新方案：`docs/verification/round110/real-4min/after110-4min-plan.json`
- 新决策记录：`docs/verification/round110/real-4min/after110-4min-decision.json`
- 方案：5 段 / 127.699s / 目标 120s / 硬上限 129.6s
- 事件：`e1, e5, e3, e11, e15`
- 导出：`C:\RefCutTest\refcut110-4min\round105-r110-4min.mp4`
- 99.3 MB / 127.661s / 1920×1080 / 30fps
- 导出检查：**11/11 PASS**

证据：`docs/verification/round110/export-4min/`

### 60 分钟

- 决策来源：`docs/verification/round107/real-60min/run3-decision.json`
- 新方案：`docs/verification/round110/real-60min/after110-60min-plan.json`
- 新决策记录：`docs/verification/round110/real-60min/after110-60min-decision.json`
- 方案：13 段 / 310.36s / 目标 300s / 硬上限 324s
- 事件：`e4, e11, e12, e17, e33, e40, e48, e51, e83, e114, e178, e188, e219`
- 导出：`C:\RefCutTest\refcut110-60min\round105-r110-60min.mp4`
- 393.4 MB / 310.36s / 1920×1080 / 50fps
- FFmpeg 峰值内存 1079.7 MB / 渲染 51.78s
- 导出检查：**11/11 PASS**

证据：`docs/verification/round110/export-60min/`

---

## 六·补充：用户指定素材《1.飘柔直接宣告倒闭？》

用户指定原始素材：

```text
D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4
```

基本信息：

- 时长：220.451s
- 分辨率：3840×2160
- 帧率：50fps
- 视频：HEVC；音频：AAC 44.1kHz 双声道
- 大小：1,322,607,827 字节
- SHA256：`9F57E62E018C0EC5D80131789AD8627F22658024EF9A143EBD3EEA142BA38BFC`
- 素材 ID：`8044e44e50e0`

### 1. 先转写，再理解

第一次直接调用 `understanding.analyze()` 时没有传转写，导致
`speechSeconds=0`、事件只有画面描述，方案只有 40.82s。问题不在素材，
而在入口顺序：`understanding` 不会自动跑 ASR。

修正后的真实链路：

```text
asr.transcribe → understanding.analyze(transcript) → decide.build
```

ASR 结果：

- Whisper medium GPU
- 40 段 / 209.6s 语音 / 1048 字
- 转写耗时 45.3s
- 证据：`docs/verification/round110/real-piaorou/asr.json`

理解结果：

- 8 个窗口 / 16 个事件 / 40 条 utterance
- 15 次模型调用；期间出现 429/502 重试，最终完成
- 证据：`C:\Users\xinwang\AppData\Local\RefCut\understanding\8044e44e50e0\understanding.json`

### 2. 决策与重叠修复

模型初版方案：

- 7 段 / 120.97s / 目标 120s
- `planId = p_3464626e7520`

第109轮审计发现两处源区间重叠：

- s1/s2 重叠 1.00s
- s5/s6 重叠 5.60s

用确定性后处理修复，不改事件选择、不重新调用模型：

- 合并同一 group 的 3.02s 碎片 s4+s5
- s1 结束时间从 30.60s 收到 29.60s
- 合并后的 s4 结束时间从 92.00s 收到 86.40s

修复后：

- 6 段 / 114.92s
- 事件：`e1, e2, e3, e5, e7, e12`
- 方案：`docs/verification/round110/real-piaorou/piaorou-plan-repaired.json`
- 修复记录：`docs/verification/round110/real-piaorou/piaorou-plan-repair.json`

### 3. 真实导出

```text
C:\RefCutTest\refcut110-piaorou-repaired\round105-r110-piaorou-repaired.mp4
```

- 324,160,064 字节（309.1 MiB）
- 114.92s / 3840×2160 / 50fps / H.264 + AAC
- 工程：`C:\RefCutTest\refcut110-piaorou-repaired\round105-r110-piaorou-repaired.refcut`
- 导出检查：10/11 通过

唯一未通过项是“多轨结构保留”检查要求 V2 推拉轨，但本方案
`punchIns=0`，实际轨道为 V1/A1/T1。视频、音频、时长、分辨率和非黑屏
检查均通过；没有为了通过检查伪造 V2。

### 4. 审计结果

修复前：5 个问题（P1=2 / P2=3）

修复后：2 个问题（P1=2 / P2=0 / P3=0）

| 维度 | 修复后 |
| --- | --- |
| 叙事完整性 | PASS |
| 笑点与冲突 | PARTIAL（2 个 P1） |
| 剪辑节奏 | PASS |
| 删减合理性 | PASS |
| 画面与声音 | PASS |

剩余 2 个 P1 都是 e7 的重复录制片段：

- cut 行已写 `replaceWith = ua7741e8bfc`
- `replacementKept = true`
- 审计规则仍按“高 humor 被删除”报告，属证据识别限制

审计证据：`docs/verification/round110/audit-piaorou-repaired/report.md`

### 5. 该素材结论

| 项目 | 结论 |
| --- | --- |
| ASR 与理解 | PASS（40 段语音 / 16 事件） |
| 决策时长 | PASS（114.92s，目标 120s） |
| 源区间重叠 | 修复后 PASS |
| 真实导出 | PASS（10/11，V2 检查因无推拉不适用） |
| 观看质量 | HUMAN_REVIEW_PENDING |

---

## 七、第109轮审计前后差异

| 素材 | 第109轮 | 第110轮 |
| --- | --- | --- |
| 4 分钟 | 4 段 / 109.461s / 6 问题（P1=2,P2=3,P3=1） | 5 段 / 127.699s / 4 问题（P1=1,P2=2,P3=1） |
| 60 分钟 | 16 段 / 323.14s / 25 问题（P1=7,P2=16,P3=2） | 13 段 / 310.36s / 17 问题（P1=2,P2=13,P3=2） |

60 分钟 P1 从 7 降到 2：

- 5 个 take 代表 P1 全部消失；
- e51 笑点 P1 消失；
- 剩余 P1 为 e108（45.9s 超长笑点，预算权衡）与 e114 代表（27.08s 被预算删除，
  但同组 9.6s 成员已保留）。

4 分钟剩余 P1 为 e6/e9：替代 `u528931bc8f` 已保留，cut 行已写入
`replaceWith` / `replacementKept=true`，但第109轮审计规则仍按“高 conflict 被删”
报告。这是审计证据识别限制，不是决策回退；本轮未修改审计阈值。

报告：

- `docs/verification/round110/audit-4min/report.md`
- `docs/verification/round110/audit-60min/report.md`
- `docs/verification/round110/audit-compare.json`

---

## 八、测试与回归

| 轮次 | 结果 |
| --- | --- |
| round100 | 43/43 PASS |
| round101 | 37/37 PASS |
| round102 | 47/47 PASS |
| round103 | 63/63 PASS |
| round104 | 28/28 PASS |
| round105 | 32/32 PASS |
| round106 | 76/76 PASS |
| round107 | 29/29 PASS |
| round108 | 43/43 PASS |
| round109 | 34/34 PASS |
| round110 | 41/41 PASS |
| **合计** | **473/473 PASS** |

新增 round110 测试覆盖：

- take 组整组未选 → 恢复代表；
- 无独立价值 → 撤销 duplicate；
- 代表失效 → 高价值短候选恢复 / 低价值撤销；
- `_final_validate` 代表不变量；
- 回应顺序、事件完整性、质疑回应；
- 4/60 分钟真实离线重放；
- 60 分钟 take 代表、e12/e33、e42 合并覆盖；
- 无 duplicate 代表错误。

证据：`docs/verification/round110/tests.json`、`regression.log`

---

## 九、最终结论

说明：下表中「4 分钟 / 60 分钟」两行使用的是前几轮继承下来的
`clip_talk_4min.mp4` / `v60.mp4`，它们本身已是切好的成品片段，
只能用于回归对照，不能代表原始素材验收。「用户指定原始素材」一行
才是本轮按用户指定重新开始的结果。

| 项目 | 结论 |
| --- | --- |
| Take 代表一致性 | **PASS** |
| 高价值事件保护 | **PARTIAL** |
| 问答与叙事完整性 | **PARTIAL** |
| 事件边界与节奏 | **PARTIAL** |
| 4 分钟成品切片导出（回归对照，非用户指定素材） | **PASS** |
| 60 分钟成品切片导出（回归对照，非用户指定素材） | **PASS** |
| 用户指定原始素材 ASR + 理解（`1.飘柔直接宣告倒闭？.mp4`） | **PASS**（40 段语音 / 1048 字 / 16 事件） |
| 用户指定原始素材 决策时长 | **PASS**（114.92s，目标 120s） |
| 用户指定原始素材 源区间重叠 | **PASS**（修复后 0 重叠） |
| 用户指定原始素材 真实导出 | **PASS**（10/11；V2 推拉轨检查因 `punchIns=0` 不适用） |
| 观看质量 | **HUMAN_REVIEW_PENDING** |

尚未解决：

0. 用户指定素材的成片尚未人工观看，观看质量只能保持 `HUMAN_REVIEW_PENDING`；
   第98轮遗留的人工逐字验收仍延期，不构成本轮阻塞条件。
1. e108 45.9s 超长笑点无法在 300s 目标内完整保留，已记录预算权衡。
2. e114 27.08s 代表被预算删除，同组 9.6s 成员已保留；审计仍按代表单元报 P1。
3. e17 截断 37%、e50 线索未收束、e11 单方质疑仍为 P2。
4. 4 分钟 46.16s / 5.76s 长短片段仍未压缩。
5. 观看质量必须人工评审，工程测试通过不等于剪辑质量优秀。
6. 飘柔素材去重叠时把 s4 结束时间从 92.00s 收到 86.40s，牺牲了 5.6s
   的 e5/e6 台词；重叠消除与台词完整性的取舍尚未做人工判断。

---

## 十、Git

- 分支：`master`
- 本轮代码与证据提交：`bd6c382`（feat(round110): 修复take代表丢失并保护高价值事件）
- 用户指定素材补充提交：`03d3a75`（feat(round110): 用户指定飘柔原始素材真实理解与导出）
- 推送：`origin/master`，`a3cdb77..03d3a75`
- 本报告 SHA 回填提交：见 `git log --oneline -1`
- 工作区：提交前仅包含本轮代码、round110 证据与测试生成文件；未覆盖用户其他未提交改动
