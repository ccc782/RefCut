# 第 99 轮 · 能力矩阵

状态定义：`DONE` 已实现且有可靠验证证据；`PARTIAL` 部分实现或存在明显缺口；
`UNVERIFIED` 代码存在但缺少有效验证；`PROTOTYPE` 只有原型/实验；
`MISSING` 尚未实现。

> 原则：文件存在 ≠ DONE；接口存在 ≠ 产品接入；配置了 Provider ≠ GPU 实际执行。

| # | 能力模块 | 当前状态 | 代码位置 | 产品接入 | 验证方式 | 验证结果 | 缺陷 | 依赖 | 优先级 |
|---|---|---|---|---|---|---|---|---|---|
| 1.1 | 单文件导入 / 媒体池 / 元数据 | DONE | `webapp.py` L584/L641；`core/media.py` info/thumb/filmstrip | 是（导入按钮/拖拽） | 实际导入 + `selftest_core` 媒体用例 | 通过 | 无 | ffmpeg/ffprobe | P3 |
| 1.2 | 多素材管理 | PARTIAL | `Doc.assets`；`media.py`；`webapp._add_assets` | 是 | 手工多素材工程 | 可加入多个素材 | `generate()` 仍只吃 `app.src_path` 单源 | Doc | P2 |
| 1.3 | 1–3 小时长视频导入 | PARTIAL | `media.info`；`asr.transcribe`；`understanding.analyze` | 部分 | 60 min `v60.mp4` ASR + 人脸 | 60 min 通过；1–3 h 全流程未测 | 超长导入/预览/导出未验收 | GPU/缓存 | P1 |
| 1.4 | 代理素材（proxy） | PARTIAL | `core/proxy.py` ensure/ready；`Bridge.proxy_url` L1473 | 手动（前端按需） | 代码路径 + 实际代理生成 | 可用但非自动 | 导入时不自动生成；长视频拖动仍可能卡 | ffmpeg | P2 |
| 1.5 | 断点恢复 / 自动保存 / 崩溃日志 | DONE | `core/persist.py` L94-104；`Bridge.recoverable` L2534 | 是 | `selftest_core` 持久化 4 项 + 恢复点 | 30/30 通过 | 无 | — | P2 |
| 1.6 | GPU 解码 | PARTIAL | `core/gpu.py` decode_decision/decode_args L647/L691 | 自动策略 | `round93/p2_backend.json`、`coverage_audit.json` | d3d11va 可用；帧抓取实测 CPU 更快，按实测走 CPU | 不是“全链路 GPU” | GPU | P3 |
| 2.1 | 场景检测（镜头切分） | PARTIAL | `engine.scene_cuts`；`core/scene_table.py` | UI 弱接入（`Bridge.scene`） | 代码 + 实际切分 | 仅 CPU，阈值型 | 无镜头语义 | media | P2 |
| 2.2 | 人脸检测（YuNet + DirectML） | DONE | `core/face.py` L62/L144/L315 | 是（`asset.face` 进入工作流） | `round93/longrun_60min.json`：324 faces / 209 s，provider=DML | 真实 GPU 执行 | 4 GB 下需与 ASR 互斥 | onnxruntime-directml | P1 |
| 2.3 | 人物跟踪 | PARTIAL | `core/track.py`（模板匹配 + 平滑） | 工具 `track_object` | `round93/p2_backend.json`：CPU 3.639 s vs OpenCL 4.685 s | CPU 更快，保留 CPU | 长时漂移未量化 | OpenCV | P3 |
| 2.4 | 人物跨窗口身份关联 | PARTIAL | `understanding.py` build_persons L908 / map_speakers L1108 | 仅 MCP 工具 | 4 min / 35.6 min / 60 min `understanding.json` | 有真实产物 | 无人工核验；linkUncertain 存在 | understanding | P1 |
| 2.5 | 说话人分离（声纹） | PARTIAL | `understanding.voice_features` L347 / cluster_speakers L461 | 仅 MCP 工具 | 同上 | F0 + MFCC + KMeans | 无神经 diarization；重叠说话弱 | numpy | P1 |
| 2.6 | 多模态窗口理解 | PARTIAL | `understanding.analyze_window` L1789 / deep_dive L1959 | 仅 MCP 工具 | 4 min/35.6 min/60 min JSON（1 h 2.07 MB） | 能产出时间戳/证据/置信度 | UI 不可达；成本/覆盖率未量化 | Magpie + 拼图 | P0 |
| 2.7 | 情绪 / 事件识别 | PARTIAL | `understanding.py` L1240-1639（情绪、事件族、归组） | 仅 MCP 工具 | `第三阶段A-*` 报告 + 真实素材 | 已修视觉证据误判 | 未人工评分；事件→剪辑无映射 | 多模态模型 | P1 |
| 2.8 | 长视频分层与断点续跑 | PARTIAL | `understanding.scan` L545；job_status L3006 | 仅 MCP 工具 | 60 min 运行 + 缓存 | 可跑 | 1–3 h 未验收；tier=auto 覆盖不透明 | 缓存 | P1 |
| 3.1 | ASR（SenseVoice / Whisper GPU） | DONE | `core/asr.py` L306-531；`asr_gpu.py` | 是（转写按钮，auto 默认 medium GPU） | `round93` 三引擎对照 + 60 min | 60 min 373.7 s，RTF 0.104 | 强 BGM 下 SenseVoice 退化（已改默认） | DirectCompute | P1 |
| 3.2 | 逐字时间戳（CTC 强制对齐） | PARTIAL | `core/align.py`；`alignmeta.py` | 是（字幕同步） | 4/20/60 min `align_*.json`；97 轮 115 项测试 | 60 min：486/640 段 aligned，11561 字 CTC | 精度 B/C 仍 BLOCKED（无人工真值） | SenseVoice CTC | P1 |
| 3.3 | 说话人性别识别 | PARTIAL | `core/gender.py` | 是（`asr.gender` 任务行） | `round93/coverage_audit.json`：CPU numpy 1.222 s | 能跑 | 未做准确率验收 | numpy | P3 |
| 3.4 | 静音 / 口癖 / 重复 / 重录检测 | DONE | `core/silence.py`；`core/filler.py` | 是（智能剪口播弹窗） | `selftest_core` 30/30；真实素材 UI | 通过 | 规则型，不理解语义 | transcript | P2 |
| 3.5 | 声音事件（笑声/掌声/尖叫） | MISSING | 无独立声学检测；`understanding` 仅从文本/画面描述推断 | 否 | 全仓检索 `笑声/掌声/applause/laugh` | 只有文本/视觉线索 | 无音频事件分类器 | — | P1 |
| 3.6 | 背景音乐识别 | MISSING | 无 BGM 检测；`core/music.py` 只负责加配乐 | 否 | 全仓检索 | 未实现 | 无法判断原片 BGM/版权/强度 | — | P2 |
| 3.7 | 响度 / 波形 / 音量 | DONE | `core/media.py` loudness/waveform；`compose.gain_at` | 是 | `stage1-final` t5 混音 + 限幅 | 通过 | 无 | ffmpeg | P3 |
| 4.1 | LLM 文本剪辑方案 | PROTOTYPE | `core/edit_plan.py` L86；`webapp.py` L1113 | **否（UI 无调用、工具未注册）** | 代码审计 + 全仓调用点检索 | 只有 bridge 暴露 | 只看文本；只套 V1；无真实验收 | Magpie | **P0** |
| 4.2 | 规则智能剪 / 口癖剪辑 | DONE | `webapp.detect_fillers` L2718 / `cut_fillers` L2789；`core/filler.py` | 是（智能剪口播） | `selftest_core` + 真实素材 | 通过 | 只做删水词/停顿，不做价值判断 | transcript | P2 |
| 4.3 | 内容价值判断（留/删） | MISSING | 无独立模块（`edit_plan` 仅 LLM 粗判） | 否 | 源码审计 | — | 无评分模型/无证据链 | 理解层 | **P0** |
| 4.4 | 多片段叙事重排 | MISSING | `edit_plan` 只按 keep 时间顺序 | 否 | 源码审计 | — | `flow` 字段不落地 | — | P1 |
| 4.5 | 节奏控制 / 时长目标 | MISSING | 无 | 否 | 源码审计 | — | 只有 60–85% keep 硬指标 | — | P1 |
| 4.6 | 事件 → 剪辑片段映射 | MISSING | `find_moments` 只读事件 | 否 | 源码审计 | — | 无 `moment → clip` 生成器 | understanding | **P0** |
| 5.1 | 外部 Agent ACP 接入 | DONE | `core/acp_agent.py` L106-360；`npx @zed-industries/codex-acp` L141 | 是（Agent 面板） | `stage2-acp/acp_run.json`：6 轨/78 段/183.267 s，7 项任务 | 真实通过 | 依赖 Node/npx | Node | P1 |
| 5.2 | 本机 Agent 发现 | DONE | `core/agent_registry.py` L31；`resolve` L295 | 是 | 实机扫描 Codex/Claude/DSH/Hermes/Antigravity/Pi/Kimi/MiniMax | 可用 | 仅列已装 CLI | — | P2 |
| 5.3 | 内置兜底 Agent | PARTIAL | `core/agent.py`（`TOOL: name {json}` 文本协议） | 是（无 CLI 时） | 代码 + 实际对话 | 可用但弱 | 非原生工具调用 | CLI | P3 |
| 5.4 | 工具集（42 个） | DONE | `app/toolcatalog.py`；`mcp_server.py` | 是（MCP） | 实测 `catalog_describe()` = 42 | 通过 | 能力语义两套入口 | Doc | P1 |
| 5.5 | 多步执行 / 自修复 / 取消 | DONE | `acp_agent` cancel L335；`webapp.agent_cancel` L2918 | 是 | `stage2-acp` 中途取消后继续 | 通过 | 无自动重试编排 | ACP | P2 |
| 5.6 | Agent 自主发起完整剪辑 | MISSING | 无 orchestrator（无“理解→决策→多轨→导出”技能） | 否 | 源码审计 | — | 需要用户逐步指令 | 全部 | **P0** |
| 5.7 | 执行后自动保存 | DONE | `webapp._autosave_now` L2396 | 是 | 代码 + stage2 | 通过 | 无 | persist | P3 |
| 6.1 | 多轨时间线（V/A/T） | DONE | `core/doc.py` L45-51；`add_clips` L403 | 是 | `stage1-final` t1–t10 | 10 项通过 | 无 | — | P1 |
| 6.2 | 片段编辑（裁剪/移动/切分/链接） | DONE | `doc.py` trim/move/split/link；`webapp.op` L850 | 是（所有 UI 操作） | `selftest_core` + 手工 | 通过 | 无 | — | P1 |
| 6.3 | 关键帧（x/y/scale/rotate/opacity/volume） | DONE | `doc.py` L66-97；`compose.kf_value` L143 | 是 | `stage1-final` t7（0.2 s vs 3.4 s 框变化） | 通过 | 曲线类型有限 | — | P2 |
| 6.4 | 多轨合成（图片/贴纸/字幕/音频） | DONE | `compose.layers_at` L314；`audio_plan` L446 | 是 | `stage1-final` t2/t3/t4/t5 | 通过 | 无 | — | P1 |
| 6.5 | 转场 | PARTIAL | `compose.transition_meta` L174；`render.build_filter` L388 | 是 | 导出 xfade；预览 CSS 近似 | 导出可靠；预览近似 | 预览/导出非同一渲染器 | ffmpeg | P2 |
| 6.6 | 撤销 / 重做 | DONE | `doc.py` L999-1003；`op` undo/redo | 是 | `selftest_core` | 通过 | 深栈内存占用未测 | — | P3 |
| 6.7 | 工程保存 / 迁移 / 备份 | DONE | `doc.migrate_v1`；`persist` | 是 | `stage1-final` t10 保存重开 | 通过 | 无 | — | P1 |
| 6.8 | 剪映草稿双向 | PARTIAL | `core/jianying.py` load L423 / to_doc L451 / sync L575 | 是（导入/导出/同步菜单） | `交接文档.md`：真实草稿 810 段导入 | 结构通过 | 转场/滤镜/动画不映射 | 剪映格式 | P2 |
| 6.9 | FCPXML / OTIO / xmeml | PARTIAL | `core/fcpxml.py` / `otio.py` / `xmeml.py` | 是（导出菜单） | 代码 + 手工导出 | 能导出 | 未做目标软件回读验收 | — | P3 |
| 7.1 | 统一合成计划（预览/导出同源） | DONE | `core/compose.plan` L519；`render` 调用 | 是 | `stage1-final` t9/t10 | 通过 | 无 | — | P1 |
| 7.2 | 浏览器实时预览 | PARTIAL | `app.js` syncVideoLayers/syncSubtitle；`compose_at` | 是 | 手工 + 截图 | 可用 | DOM/CSS vs libass 字形差异；滚动 UX 差 | 浏览器 | P2 |
| 7.3 | 正式导出（MP4） | DONE | `render.render` L706；`gpu.video_encode_args` L767 | 是 | `round97/export_sync96.json`：128 clips → 128 ASS，drift 0.0 ms | 通过 | 长片导出未验收 | ffmpeg/AMF | P1 |
| 7.4 | 音频混音 / 限幅 | DONE | `compose.audio_plan` L446；`GAIN_LIMIT` | 是 | `stage1-final` t5（-32.2 → -27.2 → -24.8 dB） | 通过 | 无 | ffmpeg | P2 |
| 7.5 | 字幕渲染一致性 | PARTIAL | `render.build_ass` L187；`docs/字幕渲染容差.md` | 是 | `round97` 导出同步 + 容差文档 | 位置/时间一致；字形有容差 | 字体回退需环境一致 | 字体 | P2 |
| 7.6 | 长视频导出稳定性 | UNVERIFIED | `render.render`；`gpu` 长任务 | 是 | 无 60 min 全片导出证据 | 未测 | 未验证 | — | P1 |
| 8.1 | 素材库（55 转场/18 滤镜/10 特效） | DONE | `core/library.py`；`Bridge.library` | 是 | 实机列表 + UI | 通过 | 转场预览近似 | — | P3 |
| 8.2 | .motion 模板 / HTML 动效 | PARTIAL | `core/motion.py`；`motionrender.py`；`hyperframes.py` | 是（模板页/标题） | 代码 + 手工生成 | 能渲染 | 模板数量/质量未评估 | HyperFrames | P2 |
| 8.3 | 自动花字 / 重点词强调 | MISSING | `add_captions` 只铺转写 | 否 | 源码审计 | — | 无关键词抽取/样式决策 | 理解层 | P1 |
| 8.4 | 自动贴纸 / 梗图 / 音效 | MISSING | 只有手动 `add_text`/`add_music`/素材库 | 否 | 源码审计 | — | 无事件→包装策略 | library | P1 |
| 8.5 | 自动推拉 / 镜头运动 | PARTIAL | 关键帧/`track_object` 手动 | 否（无自动） | 源码审计 | — | 无基于内容的运镜决策 | track | P2 |
| 8.6 | 包装风格决策 | MISSING | 无 | 否 | 源码审计 | — | 无风格模型/规则 | 全部 | P2 |
| 9.1 | GPU 设备检测与任务记录 | DONE | `core/gpu.py` detect L264 / record L463 | 是 | `round93/gpu93-tasks.jsonl` 354 行 | 真实 | 全局显存不可读 | — | P2 |
| 9.2 | 人脸 DML 产品化 | DONE | `face.py`；`asset.face` | 是 | `coverage_audit.json`：gpu:dml | 真实 | 4 GB 互斥 | DML | P1 |
| 9.3 | Whisper DirectCompute 产品化 | DONE | `asr.py` L326-531；`asr_gpu.py` | 是（auto 默认） | 60 min RTF 0.104，峰值 2323 MB | 真实 | 强杀后 180 s 冷却 | Const-me | P1 |
| 9.4 | AMF 硬件编码 | DONE | `render.py` L746；`gpu.video_encode_args` | 是（导出） | `coverage_audit.json`：gpu:h264_amf；并发测试成功 | 真实 | 质量档位需按片调 | AMF | P2 |
| 9.5 | 合成 / 预览 GPU | MISSING | `compose.py` 全 CPU | 否 | `coverage_audit`：cpu:compose | — | 4 GB 下是否值得另说 | — | P2 |
| 9.6 | 显存预算 / 互斥 / 取消 | PARTIAL | `gpu.heavy_slot` L406；`process_tree_kill` L555 | 是 | `round93/vram_test.json`（unknown/cancel/kill） | 通过 | 全局显存不可读，保守串行 | — | P2 |
| 9.7 | 逐字对齐 GPU | MISSING | `align.py` 走 SenseVoice CTC int8 CPU；DML 对 int8 崩溃 | 否 | `round94/dml_probe.json` | CPU | 4 GB 下 CPU 可接受 | — | P3 |
| 10.1 | 新建 → 导入 → 转写 → 字幕 | DONE | UI + `transcribe` + `sync_captions` | 是 | 实机 | 通过 | 无 | — | P1 |
| 10.2 | 理解 → 分析 → 方案（UI） | MISSING | `understand`/`edit_plan` 均无 UI 调用方 | 否 | 源码审计 | — | 产品链路断点 | — | **P0** |
| 10.3 | Agent 执行 → 时间线 | DONE | `agent_send` + MCP 42 工具 | 是 | `stage2-acp` 7 项任务 | 通过 | 需用户逐步下指令 | Agent | P1 |
| 10.4 | 自然语言修改 | DONE | `agent_send`；`_autosave_now` | 是 | stage2 真实对话 | 通过 | 无 | Agent | P2 |
| 10.5 | 人工改字幕 / 搜索台词 | DONE | `set_segment_text` L2671；`app.js` 双击编辑 + 搜索 | 是 | 代码 + 手工 | 通过 | 改词后 words 丢弃，按字数均分 | transcript | P1 |
| 10.6 | 导出 / 回导 | PARTIAL | `export`；`export_jianying`/`import_jianying`/`sync_jianying` | 是 | 导出 MP4 通过；剪映回读结构通过 | 部分 | 特效/动画不映射 | — | P2 |
| 10.7 | 失败恢复 / 任务续跑 | PARTIAL | `persist`；`agent_cancel`；ACP 会话常驻 | 是 | 代码 + stage2 取消继续 | 部分 | 长任务断点粒度粗 | — | P2 |
| 10.8 | UI 过程信息（步骤/英文） | PARTIAL | `app.js` agentEvent 步骤渲染 | 是 | 用户实测反馈 | 可用但噪声大 | 步骤英文/计数噪声 | — | P3 |
