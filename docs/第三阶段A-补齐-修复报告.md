# 第三阶段 A-补齐 · 素材理解可靠性修复报告

> 仓库：`C:\CLuda\RefCut`　基线：`f6af217`
> 范围：只修素材理解。未改 UI、未改 Agent Runtime、未生成剪辑方案、未执行时间线编辑、未进入第三阶段 B。

## 一、这轮到底改了什么

改动集中在 `app/core/understanding.py`（后处理与提示词），另有 `app/toolcatalog.py` 的 `findMoments` 参数字段与两个验收脚本。

| 模块 | 位置 | 内容 |
|---|---|---|
| 版本常量 | 67–69 | `POST_VERSION=p2`、`DEEP_PROMPT_VERSION=d3`、`LINK_PROMPT_VERSION=l4`；窗口缓存仍用 `u1`，不重复花钱 |
| 类型字典 | 81–90 | `EVENT_TYPES` 增加质疑/互怼/争论/现场冲突/转述冲突/调侃/嘲讽/笑点/情绪爆发/反转/解释/回应；新增 `EVENT_FORMS`、`EMOTION_TYPES`、`ARC_LABELS`；旧缓存里的“冲突”走 `LEGACY_EVENT_TYPES` |
| 人物关联 | 813–1010 | `build_persons` + `_annotate_person`：座位优先、稳定特征弱证据、伪人物跳过、单遍关联后保守回收 |
| 声纹→人物 | 1013–1101 | `map_speakers_to_persons`：多数句 ≥60% 才映射；两簇同映射一人时保留最强、其余显式不确定 |
| 事件人物 | 1103 | `attach_event_persons`：who → personId；who 不全时从画面“左侧/右侧”补人并降置信 |
| 类型细化 | 1308 | `refine_event_type`：冲突拆现场/转述/回应/质疑；争论按双方在场与画面笑点拆互怼/质疑；情绪爆发只作强度 |
| 类型兜底 | 1280 | `enforce_type_consistency`：deep 之后用台词人称做最后一致性校验 |
| 情绪拆分 | 1180–1278 | `apply_emotion_fields` / `correct_emotion_with_visual`：类型、强度、表达方式、文字证据、画面证据、置信度分字段 |
| 归组 | 1399–1517 | `group_events` + `rebuild_groups_meta` + `thread_coverage`：同类型合并 → 跨类型 union-find → 组代表与覆盖率 |
| 事件线 | 1868 | `link_events`：只喂组代表、编号用真实 eN、arc 白名单、按时间排序、跨线去重 |
| 主流程 | 2066 | `analyze()` 串起：人物 → 声纹映射 → 类型/情绪初判 → 归组 → deep → 兜底 → 重组 → 事件线 → 台词行 |
| 工具 | `app/toolcatalog.py` | `findMoments` 增加 `includeRelated`，返回 `eventForm/emotionType/emotionIntensity/personIds/groupId/parentEventId` |

## 二、四个问题的修法

### 1. 人物身份 ≠ 声纹簇

- 每个窗口的 `people[]` 用座位（左/右/中）+ 稳定特征（发型、眼镜、帽子、胡须、耳麦、性别、年龄段、发色）跨窗关联，生成稳定 `personId`（P1、P2…）。
- 只有“性别冲突”是硬拆人条件；发型/年龄/眼镜/帽子都降为弱证据——实测模型描述不稳定，硬并会拆错人。
- 同窗同座位唯一时阈值降到 0.30，否则 0.50；不满足就新建人，标 `linkUncertain=true`。
- 描述里出现“游戏角色 / 第一人称 / 画面仅显示 / 未出镜 / 两名 / 一男一女 / 观众视角”等，统一进 `peopleSkipped`，不分配 personId，并写原因。
- 声纹簇只做“声纹簇 → 画面人物”的证据映射，`speakerPersonMap` 里写明“声纹簇不是身份”；两簇同时落到同一人时，保留映射句数最多的一簇，另一簇置 `personId=null` 并写“声纹分裂或画面说话人误判，保留不确定”。

### 2. 事件类型

新增/细化：质疑、互怼、争论、现场冲突、转述冲突、调侃、嘲讽、笑点、情绪爆发、反转、解释、回应、铺垫、误解、意外、结果、其他。

判断不再只看脏话/音量/关键词：

- `冲突` → 双方在场且画面有对峙/指责/打断 = 现场冲突；台词是第三人称转述（他说/她说/对方说/转述/陈述者）= 转述冲突；提出方案/承诺 = 回应；否则质疑。
- `争论` + 画面有笑 + 双方在场 → 互怼；单方 → 质疑。
- `情绪爆发` 设 `intensityEvent=true`，只表示强度，不等于“愤怒”，也不等于事件类型。
- deep 复核之后再用 `enforce_type_consistency` 兜底：现场冲突但台词全是第三人称转述 → 转述冲突；嘲讽但双方带笑互相追问 → 互怼，并把纠正理由追加进 `typeBasis`。
- 每个事件输出 `typeRaw` / `typeBasis` / `typeConfidence` / `typeUncertain` / `eventForm` / `typeChanged`。

### 3. 情绪

拆成四个独立概念：情绪类型、情绪强度、表达方式、事件类型。

- 事件字段：`emotionType` / `emotionIntensity` / `emotionExpression` / `emotionEvidenceText[]` / `emotionEvidenceVisual[]` / `emotionConfidence` / `emotionSource`（window/inferred/deep）。
- 台词行（utterances）同样有这套字段。
- 台词证据和画面证据必须同时存在；没有就写 `unknown`，不硬猜。
- 画面出现笑/乐/捂嘴/前仰后合时，`correct_emotion_with_visual` 会把“愤怒”改成“调侃/嘲讽”，并写 `emotionCorrected=true` + 依据。
- deep 的 `confirm` 和 `refine` 都会真正更新最终结果（原来只有 refine 更新），`refute` 置信 ≤0.3 标 rejected；旧类型是情绪爆发时写 `secondaryTypes=["情绪爆发"]` + `intensityEvent`。
- deep 返回的 `#u47` 这类编号会展开成真实台词，不再把编号直接写进证据。

### 4. 事件重复与事件线

- 先同类型合并（`_merge_events`），再跨类型 union-find 归组：同族重叠 ≥40%、跨族 ≥60%、中点差 ≤180 秒才归组。
- 每个事件有 `groupId` / `parentEventId` / `relatedEventIds`；组代表按优先级 + 置信度 + 时长选，长事件包含短事件时取长的。
- 输出 `eventGroups[]`（组代表、成员、类型、起止、摘要）；deep 改型后重算组摘要。
- 事件线只喂组代表；prompt 明确禁止“主题相似硬串”，arc 只能是六个词；解析后按事件 start 排序，长度不符自动生成 arc 并标 `timeOrderFixed`；跨线重复时保留置信高的那条。
- 输出 `threadCoverage`：组代表总数、被覆盖数、重点事件、未入线的重点事件。覆盖率是透明指标，不为了好看硬串。

## 三、真实运行记录

| 运行 | 窗口 | 调用 | prompt | completion | 耗时 | 失败 |
|---|---|---|---|---|---|---|
| 短片（首轮全量） | 7/7 | 12（7 窗 + 5 deep） | 22,913 | 11,939 | 123.2 s | 0 |
| 短片（新增 deep 复核 + 重串线） | 7/7（缓存） | 2 | 3,171 | 888 | 16.7 s | 0 |
| 短片（全缓存复跑） | 7/7 | 0 | 0 | 0 | 2.6 s | 0 |
| 长片（全量 + 3 次复跑） | 72/72 | 88（累计） | 174,325 | 74,607 | 960.0 s（模型） | 0 |

- 短片累计：15 次调用 / 28,550 prompt / 13,185 completion / 108.5 s
- 长片累计：88 次调用 / 174,325 prompt / 74,607 completion / 960.0 s
- 窗口缓存版本 `u1` 未变，复跑只花 deep / 事件线的钱；全缓存复跑 0 调用

## 四、验收脚本

| 脚本 | 作用 | 本次结果 |
|---|---|---|
| `tools/test_stage3a_fix.py <short> <long>` | 人物/类型/情绪/归组/事件线/关键窗口共 20 类断言 | PASS（0 失败） |
| `tools/verify_stage3a.py <short> <long>` | 原素材理解验收（结构、覆盖、成本、字段） | PASS / PASS |

`test_stage3a_fix.py` 的关键断言：

- persons 非空；短片两人各 ≥7 窗；长片两个主人物各 ≥40 窗
- `speakerPersonMap` 不得把 `S1/S2` 当 personId；每条映射必须有依据
- 窗口人物要么有 personId，要么明确 `skipped + skipReason`
- 事件类型/情绪/形态在字典内；`groupId` 存在；`parentEventId` 字段存在
- 事件线 ≥2 事件、arc 合法、按时间升序、不跨线重复
- 短片 56–76 秒、175–183 秒各归一组
- 短片 187–197 秒不得判愤怒，必须有台词 + 画面情绪证据
- 长片 352–396 秒只能是质疑/互怼/调侃/嘲讽
- 长片 175–183 秒必须有转述冲突且没有现场冲突
- 长片 0–36 秒不得判现场冲突
- 长片 175–200 秒（按起点）必须同组

## 五、限制与未解决

1. **声纹簇不是身份**：S1 在长片仍无法稳定映射，只能保留 null；这是诚实结果，不是缺陷掩盖。要真正区分说话人，需要更强的声纹模型或人工标注。
2. **人物关联依赖画面描述**：模型对“发型/年龄”的描述会漂移，所以只做弱证据；长片 P5 这类 3 窗人物仍标 `linkUncertain`。
3. **事件线覆盖率**：短片 7/11 组代表、长片 22/59 组代表。3 个长片重点事件（e18/e36/e51）没有明确的回应/反转关系，未强行入线，保留在事件列表里。
4. **模型输出有波动**：窗口分析重跑一次，事件数量和类型会变（短片 13 ↔ 15）。缓存固定后结果稳定；跨机器复现需固定模型和提示词版本。
5. **1 小时素材**：本轮补跑一条真实 88 分钟直播（见验收表），但只做素材理解，不生成剪辑方案。
6. **画面证据仍是文字描述**：`emotionEvidenceVisual` 是模型对拼图的描述，不是人脸表情分类器的置信分数；后续可接专门的表情/笑声检测做交叉验证。

## 六、如何复跑

```powershell
cd C:\CLuda\RefCut
$env:PYTHONIOENCODING='utf-8'

# 短片（带项目里的转写，命中缓存）
python tools\_s3\rerun_short2.py

# 长片（带 long_tr.json，命中缓存）
python tools\_s3\longrun2.py

# 验收
python tools\test_stage3a_fix.py `
  "<USERPROFILE>\AppData\Local\RefCut\understanding\f930bc06548f\understanding.json" `
  tools\_s3\longrun\df66008f3fa7\understanding.json

python tools\verify_stage3a.py `
  "<USERPROFILE>\AppData\Local\RefCut\understanding\f930bc06548f\understanding.json" `
  tools\_s3\longrun\df66008f3fa7\understanding.json
```

强制重跑模型：

```powershell
python -c "import sys; sys.path.insert(0,r'C:\CLuda\RefCut\app'); from core import understanding as U; U.analyze(r'<video>', transcript=r'<tr.json>', force=True)"
```
