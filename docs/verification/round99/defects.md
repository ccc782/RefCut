# 第 99 轮 · 缺陷清单（P0–P3）

> 每条都指到真实源码或证据。没有实测的写 UNVERIFIED。

## P0 · 阻断完整产品工作流

### P0-1 AI 剪辑决策是断头路

- 位置：`app/webapp.py` L1113 `edit_plan()`；`app/core/edit_plan.py` L86 `build()`。
- 事实：`Bridge.edit_plan` 已暴露，但 `app/web/index.html` 与 `app/web/app.js`
  没有任何调用点；`toolcatalog` 42 个工具里也没有 `edit_plan`。
- 影响：用户在当前 UI 无法触发“AI 看完全片给剪辑方案”；产品只有规则粗剪。
- 证据：全仓检索 `editPlan|edit_plan`，JS 侧仅 L266 定义、无调用；Python 侧仅 bridge 注册。

### P0-2 多模态素材理解没有进入产品

- 位置：`app/core/understanding.py`（3048 行）；`toolcatalog.py` L2029/L2068/L2116。
- 事实：`understand_material` / `read_understanding` / `find_moments` 只注册在 MCP；
  `Bridge.understand` 走的是 `scene_table + script_table`，且 UI 无按钮。
- 影响：投入最大的理解能力只对 Agent 可见，普通用户完全用不到。
- 证据：`docs/verification/round99/dependency_graph.md` §3。

### P0-3 剪辑决策不消费理解结果

- 位置：`core/edit_plan.py` L86-160。
- 事实：只把逐字稿拼成 `"mm:ss-mm:ss 台词"` 发给 LLM；Prompt 明确写“单机位口播片，
  画面理解没用”。不读 `understanding.json` 的人物、事件、情绪、证据。
- 影响：多人直播/综艺素材的冲突、笑点、反转、人物关系全部丢失。
- 证据：`edit_plan.py` 全文；`docs/第三阶段-第一部分-素材理解审计.md` L61 已自述该限制。

### P0-4 自动结果只覆盖 V1 主轨

- 位置：`webapp.py` L1158-1190（edit_plan 应用段）。
- 事实：先 `remove_clips(V1 全部)`，再按 keep 的 tcode `add_clips(track="V1")`。
  不生成 V2 花字/贴纸、T1 重点字幕、A2 音效、转场、关键帧。
- 影响：产物是“口播粗剪”，不是综艺成片。
- 证据：源码；`stage1-final` 证明多轨能力存在，但自动链路没用它。

### P0-5 没有自主编排器（Agent 不会自己剪完一条）

- 位置：无对应模块。`agent_send` 只把用户一句话交给 Agent；无固定工作流/技能链。
- 事实：Agent 能调 42 个工具，但“理解→选题→排片→多轨包装→自检→导出”没有任何
  自动串联；`understand_material` 与时间线编辑之间没有编排代码。
- 影响：用户仍要逐步下指令；这与会话目标“AI 像剪辑师一样自主完成”差距最大。
- 证据：`app/core/skills.py` 只有提示词块；`toolcatalog` 无 `plan_edit`/`autocut` 类工具。

## P1 · 决定 AI 剪辑质量

### P1-1 无内容价值评分

- 位置：无。`edit_plan` 只让 LLM 输出 keep/cut；无评分维度、无证据引用、无置信度。
- 影响：无法解释“为什么留这段”，也无法复现。

### P1-2 无叙事重排与节奏模型

- 位置：`edit_plan` 的 `flow` 字段只写进 md，不参与时间线。
- 影响：成片顺序 = 原片顺序；不能把笑点前置、不能做反转结构。

### P1-3 说话人分离是传统声纹

- 位置：`understanding.py` L347 `voice_features`（F0 + MFCC）、L461 `cluster_speakers`（KMeans）。
- 影响：多人抢话/短句/口音场景不稳；无神经 diarization。
- 证据：`round93/coverage_audit.json` 的 `asr.gender` 仍是 CPU numpy。

### P1-4 逐字时间精度未验收（第 98 轮 BLOCKED）

- 位置：`docs/verification/round98/status.json`。
- 事实：A 工程链路 PASS；B 人工真值 BLOCKED；C 精度 BLOCKED；0 字人工标注。
- 影响：不能对外宣称字幕逐字精准；剪辑点依赖段落时间。

### P1-5 事件无法直接变成剪辑片段

- 位置：`understanding.find_moments` L2954 只返回事件行；`toolcatalog._find_moments` 只读。
- 影响：Agent 找到“冲突/笑点”后还要手工换算时间、建片段、加包装。

### P1-6 1–3 小时全流程未验证

- 位置：`core/asr.py` / `understanding.analyze` / `render.render`。
- 事实：60 min ASR/人脸有证据；60 min 全片导出、3 h 导入无证据。
- 影响：目标素材规格（1–3 h 直播）尚未端到端证明。

### P1-7 预览与导出是两套渲染器

- 位置：`app.js` DOM/CSS + `transitionVisual`；`render.build_ass` + `build_filter`。
- 事实：几何/音频同源（`compose`），文字栅格与转场合成不同源。
- 影响：字幕字形、转场中间帧存在可见差异；`docs/字幕渲染容差.md` 已承认。

## P2 · 专业包装与工程完整度

### P2-1 自动包装策略缺失

- 位置：无。`add_captions`/`add_text`/`add_music`/素材库都是手动工具。
- 影响：不会根据“冲突/笑点/人名”自动选花字、贴纸、音效、推拉。

### P2-2 无声音事件检测

- 位置：全仓无掌声/笑声/尖叫声学分类器；`understanding` 仅从文本与画面描述推断。
- 影响：笑点/爆点识别少一条最强证据。

### P2-3 转场预览为近似

- 位置：`app.js` `transitionVisual`；`render.build_filter` 用 xfade。
- 影响：转场中间帧预览与导出不完全一致。

### P2-4 剪映双向只保结构

- 位置：`core/jianying.py`；`交接文档.md` L1185。
- 事实：转场/滤镜/动画不映射；真实草稿 810 段导入通过。
- 影响：回导剪映后再回 RefCut 会丢特效。

### P2-5 长视频导入不自动建代理

- 位置：`core/proxy.py`；`Bridge.proxy_url` 只在需要时手动触发。
- 影响：1–3 h 素材拖动预览可能卡。

### P2-6 多素材生成仍走单源

- 位置：`webapp.generate()` L1279 起用 `app.src_path`。
- 影响：多素材工程走“生成时间线”会忽略其他素材。

### P2-7 场景检测只有阈值切分

- 位置：`engine.scene_cuts`；`core/scene_table.py`。
- 影响：无镜头语义（景别、切换原因、画面主体）。

## P3 · 效率与体验

### P3-1 Agent 过程信息噪声

- 位置：`app.js` `agentEvent` 步骤渲染；用户实测反馈“一堆步骤/英文”。
- 影响：用户只想要结果，不想看内部计数。

### P3-2 预览滚动/轨道居中 UX

- 位置：`app.js` 时间线滚动与播放头跟随逻辑。
- 影响：用户反馈“生成时想往上滚它往下滚”。

### P3-3 模型下载与磁盘管理

- 位置：`core/models.py`；`Bridge.asr_models/asr_ensure`。
- 影响：medium 1.5 GB、无统一模型页；首次使用门槛高。

### P3-4 文案/错误提示混杂英文

- 位置：`webapp._err` 与 `agent` 事件文本。
- 影响：非技术用户理解成本高。
