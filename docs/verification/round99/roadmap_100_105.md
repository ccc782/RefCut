# 第 99 轮 · 第 100–105 轮路线图

> 原则：先把“理解 → 决策 → 多轨 → 导出”闭成一条真实链路，再谈包装与规模。
> 不新增默认本地 LLM，不建独立模型中心，不改第 97 轮对齐核心。

## 第 100 轮（P0）：决策层闭环 MVP

### 目标

让 `understanding.json` 第一次真正驱动时间线：产出**带证据的多轨剪辑方案**并落到工程。

### 要做的事

1. 新增 `app/core/decide.py`
   - 输入：`understanding.json` + `asr.json` + 工程参数（目标时长/画幅/风格）。
   - 输出：`edit_decision.json`
     ```json
     {
       "version": 1,
       "targetDuration": 180,
       "segments": [
         {"srcStart": 352.4, "srcEnd": 366.8, "role": "冲突升级",
          "eventIds": ["e75"], "reason": "...", "confidence": 0.78,
          "packaging": {"caption": "重点词", "zoom": 1.15, "sfx": "hit"}}
       ],
       "order": [0, 2, 1],
       "tracks": {"V2": [...], "T1": [...], "A2": [...]}
     }
     ```
   - 规则层先做确定性部分：事件时间窗 → 片段边界（句首/句尾对齐）、去重叠、
     时长预算、按事件族排序；LLM 只做“取舍与命名”，不直接算时间。
2. 新增 `app/core/decide_apply.py`（或并入 decide）
   - `apply(doc, decision)`：V1 主片段 + V2 推拉/贴纸 + T1 重点字幕 + A2 音效占位 + marker。
   - 全部走现有 `Doc.add_clips` / `add_text` / `set_props` / `kf`。
3. 产品入口
   - `toolcatalog` 加 `plan_edit`（返回 decision，不落盘）与 `apply_plan`（落盘）。
   - `Bridge` 加 `plan_edit` / `apply_plan`；`app.js` 在「智能剪口播」旁加「AI 剪辑」。
4. 证据链
   - 每个片段必须能指回 `eventId`；没有事件证据的片段标记 `confidence=0` 不入选。

### 修改文件

| 文件 | 改动 |
|---|---|
| `app/core/decide.py` | 新增 |
| `app/core/decide_apply.py` | 新增 |
| `app/toolcatalog.py` | +2 工具 |
| `app/webapp.py` | +2 Bridge 方法 |
| `app/web/app.js`、`index.html` | +1 按钮 + 结果面板 |
| `scripts/round100/` | 端到端脚本 |

### 验收

- 4 min `clip_talk_4min.mp4`：≥3 轨、≥6 片段、每段有 eventId。
- 20 min `v20.mp4`：≥10 片段，总时长 120–240 s。
- 导出 MP4，预览/导出一致性沿用 `stage1-final` 检查。
- 人工评审 10 段：留/删理由是否成立（记录在 `docs/verification/round100/`）。

### 风险与回滚

- 风险：LLM 输出不稳定 → 规则层兜底（时间/去重/预算全部本地算）。
- 风险：破坏现有 V1 粗剪 → 新入口独立，不改 `detect_fillers/cut_fillers`。
- 回滚：`decide.py` 可整目录删除；工具与按钮开关化。

## 第 101 轮（P1）：叙事重排与节奏

- 在 `decide.py` 增加 `order` 优化：钩子前置、冲突递进、结尾回收。
- 引入“段落角色”约束（铺垫/冲突/反转/收尾），禁止无因跳切。
- 目标时长/节奏曲线（前 15 s 高密度，中段留呼吸）。
- 验收：同一素材两种节奏方案 A/B，人工盲选。

## 第 102 轮（P1）：自动包装策略

- 事件类型 → 包装映射：冲突=推拉+重音效；笑点=花字+轻音效；人名=人物标签。
- 复用 `library.py`（55 转场/18 滤镜/10 特效）与 `motion.py` 模板。
- 关键词抽取（TF-IDF/TextRank 即可）→ T1 重点字幕。
- 验收：包装前后对比片；人工评分“是否加强内容而不是干扰”。

## 第 103 轮（P1）：1–3 小时长视频

- 导入即建代理；分段落盘；理解任务断点续跑。
- 成本控制：只对高事件密度窗口做 deep_dive；缓存命中率报表。
- 60 min 全片导出 + 3 h 导入稳定性。

## 第 104 轮（P1）：音频事件与说话人

- 接入轻量声音事件分类（笑声/掌声/尖叫/音乐）——优先 ONNX，CPU 可跑。
- 评估神经 diarization（如 pyannote 的 ONNX 导出）；4 GB 下按需加载。
- 与视觉证据交叉验证，降低“文本推断情绪”的误判。

## 第 105 轮（P2）：产品化收尾

- 批量项目/模板；导出预设；失败重试与任务队列。
- 人工真值闭环：第 98 轮 B/C 完成，给出 MAE/P90。
- UI 降噪：Agent 只显示“做了什么”，不显示内部步骤计数。

## 依赖关系

```text
100 决策闭环 ──► 101 叙事/节奏 ──► 102 自动包装
      │                                  │
      ├──► 103 长视频 ───────────────────┤
      └──► 104 音频事件/说话人 ──────────┘
                                          └──► 105 产品化
```

## 明确不做

- 不重写 `understanding.py` 的对齐/事件核心（只读消费）。
- 不改第 97 轮 `align/alignmeta/subsync`。
- 不把第 98 轮 B/C 改成 PASS。
- 不引入默认本地大模型；继续用 Magpie/外部 Agent。
