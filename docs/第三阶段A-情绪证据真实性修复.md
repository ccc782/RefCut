# 第三阶段 A · 情绪视觉证据真实性修复（第 89 轮）

范围：只修情绪证据判读，不重构素材理解，不改 UI / Agent Runtime，不重跑模型（全部命中缓存），不进入第三阶段 B。

## 一、问题

一小时素材把下列非表情内容当成情绪视觉证据：

| 事件 | 原判 | 冒充证据的内容 |
|---|---|---|
| e140 | 嘲讽 | 录屏文档界面 |
| e200 | 调侃 | 字幕 + 上下文推断 |
| e213 | 平静 | 终端软件界面 |
| e274 | 不满 | 视频封面标题 |

同类问题在短片段落：e10 用“嘴巴张大似在惊讶，实为表演”、台词层用“正在说话/表情严肃/表情自然”也能拿到视觉证据。

## 二、规则（写进代码，不靠提示词）

`app/core/understanding.py`

- `_NONVISUAL_EVIDENCE_RE` 扩充：`字幕|界面|封面|标题|主页|列表页|游戏画面|终端|文档|录屏|台词|上下文|语气|推断|未见|无具体|无夸张|无明显|没有明显|仅通过|画面保持|账号|网页|后台|口型|似乎在说话|说话状态|正在说话|继续说话|讲述状态|陈述状态|文本`
- `_EXPRESSION_CUE_RE` 收紧为可判读表情/情绪性肢体：`微笑|浅笑|大笑|笑容|笑意|含笑|笑着|笑了笑|笑了|笑起来|笑出声|笑称|咧嘴|咧开|龇牙|憋笑|笑场|笑到|开怀大笑|嘴角上扬|皱眉|眉头|怒视|瞪|惊讶|吃惊|哭|流泪|抹泪|捂脸|捂嘴|抱头|扶额|摊手|拍桌|前仰后合|后仰|微张`
- `_match_positive()`：表情词前 6 字出现 `没有|没|无|未|毫无|缺乏|不带` 视为否定，不计数
- `_visual_supports_emotion()`：平静一律不支持；开心/调侃/嘲讽必须有笑类线索；不满/愤怒必须有皱眉/怒视/瞪；惊讶/委屈/尴尬/紧张各自映射
- `_demote_emotion()`：`emotionType=unknown`、`emotionCandidate=原判`、强度 0、confidence ≤0.2、`emotionSource=text-only`、写 `emotionEvidenceNote`
- `finalize_emotion_evidence()`：无合格画面证据 → 降 unknown；有画面证据但不支持该情绪 → 证据移到 `emotionEvidenceVisualUnsupported`、清空 `emotionEvidenceVisual`、降 unknown
- 台词层每行也走 `finalize_emotion_evidence()`；纯文本行不覆盖已有画面证据

事件类型、groupId、parentEventId、relatedEventIds、threads 一律不动。

## 三、修复前后（真实素材，0 模型调用，缓存复算）

| 素材 | 事件 typed 前→后 | 台词有画面证据 前→后 | 台词 typed 前→后 |
|---|---|---|---|
| 短片（203s，15 事件） | 14 → 10 | 30 → 2 | 30 → 2 |
| 长片（2134s，91 事件） | 51 → 11 | 69 → 6 | 68 → 6 |
| 一小时（5295s，296 事件） | 24 → 9 | 44 → 7 | 37 → 6 |

情绪分布：

- 短片：前 `调侃11 开心2 平静1 unknown1` → 后 `调侃8 开心2 unknown5`
- 长片：前 `平静26 调侃12 不满10 紧张1 开心1 其他1 unknown40` → 后 `调侃7 不满3 开心1 unknown80`
- 一小时：前 `平静9 调侃7 不满7 嘲讽1 unknown272` → 后 `调侃5 不满4 unknown287`

## 四、指定事件

降 unknown（全部保留 candidate，无 visual）：

- e140 转述冲突，cand=嘲讽
- e200 互怼，cand=调侃
- e213 解释，cand=平静
- e274 嘲讽，cand=不满
- e75–e80：cand 依次 不满/调侃/平静/平静/平静/调侃

保留：

- e15（187–197s 互怼）仍是 `调侃`，证据：左侧男子全程面带笑容、多次捂嘴/托下巴、笑场；右侧男子眉头微皱但眼神带笑意
- 一小时保留 9 条：e24 调侃、e32 不满、e71 调侃、e72 调侃、e203 不满、e204 不满、e206 不满、e245 调侃、e281 调侃，均为可判读表情（微笑/皱眉/龇牙/笑到合不拢嘴）

## 五、自动化验收

```
python tools\test_stage3a_fix.py docs\evidence\stage3a-after\{short,long,hour}.json docs\evidence\stage3a-emotion-baseline
→ 检查项失败 0 个，结果 PASS
python tools\verify_stage3a.py docs\evidence\stage3a-after\{short,long,hour}.json
→ 总结果 PASS（窗口 7/7、72/72、177/177，失败 0）
```

测试覆盖：事件与台词双层面；非 unknown 必须有合格且能支持该情绪的画面证据；`text-only` 不得为非 unknown；e15 不退化；e75–e80 不回归；e140/e200/e213/e274 强制 unknown+candidate；结构基线与 events/groupId/parentEventId/relatedEventIds/threads 逐项对比。

事件线覆盖（如实）：短片 7/11、长片 22/59、一小时 15/270；重点事件未入线 0 / 3 / 16。

## 六、限制

- 画面情绪仍是模型对拼图的文字描述，不是表情分类器分数；误判只能靠收紧词表继续压。
- 一小时 287/296 为 unknown，主因素材多为软件界面/录屏，人脸不可判读。
- 要提升覆盖率需要语音韵律情绪模型或人工标注，本轮不做。

## 七、交付

- 代码：`app/core/understanding.py`
- 测试：`tools/test_stage3a_fix.py`
- 结果：`docs/evidence/stage3a-after/{short,long,hour}.json`
- 基线：`docs/evidence/stage3a-emotion-baseline/{short,long,hour}.json`
- 统计：`docs/verification/stage3a-emotion-after.txt`
- 差异：`docs/verification/stage3a-emotion-diff.patch`
