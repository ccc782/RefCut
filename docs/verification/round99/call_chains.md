# 第 99 轮 · 核心调用链（源码级）

> 所有行号基于 HEAD `44a0554`。只列真实存在、可点开的路径。

## 1. 导入 → 转写 → 字幕

```text
index.html #btn-import
 → app.js importMedia()
 → Bridge.pick_media / add_paths              webapp.py L641 / L645
 → Bridge._add_assets()                       webapp.py L584
 → Doc.add_asset(path, media.info(path))      core/doc.py
 → Bridge.transcribe(asset_id)                webapp.py L2587
 → core.asr.transcribe()                      core/asr.py L306-531
     ├─ auto 判定：AMD + DirectCompute + 模型完整 → whisper-gpu medium
     │             否则 small，再否则 SenseVoice
     ├─ core.asr_gpu.transcribe()              core/asr_gpu.py
     ├─ core.align.mark_alignment()            core/align.py（CTC 强制对齐）
     └─ 缓存键含引擎/模型版本/后端/音频指纹
 → 写回 asset["transcript"]
 → Bridge.sync_captions / add_captions         webapp.py L2805 / toolcatalog L1026
```

证据：`docs/verification/round93/asr_compare.json`、`round93/longrun_60min.json`、
`round94/align_60min.json`、`round96/real_runs.json`。

## 2. 智能剪口播（当前 UI 真正在用的“自动剪辑”）

```text
index.html #btn-plan（智能剪口播）
 → app.js L6909：有文字稿 → openFillerModal()
                 没文字稿 → Bridge.transcribe()
 → openFillerModal() → scanFillerItems() → Bridge.detect_fillers()
 → Bridge.detect_fillers()                    webapp.py L2718
     ├─ core.filler.detect(transcript)        规则：gap / 重复 / 重录 / 语气词
     └─ core.silence.scan + pads_from         句内静音补成 gap 候选
 → 用户勾选 → Bridge.cut_fillers(ranges)     webapp.py L2789
 → Doc.remove_clips / trim                   core/doc.py L462
```

这是**规则驱动**的粗剪：按句子与停顿切，没有内容价值判断。

## 3. “AI 分析素材”（代码存在，产品不可达）

```text
Bridge.edit_plan(asset_id)                    webapp.py L1113
 → core.asr.transcribe（如无转写）
 → 写 <sheet>/asr.json
 → core.edit_plan.build(asr.json)             core/edit_plan.py L86
     ├─ 把逐字稿拼成 "mm:ss-mm:ss 台词"
     ├─ POST http://127.0.0.1:3425/v1/chat/completions
     │   model = ag/agnes-3.0-flash（REFCUT_PLAN_MODEL 可覆盖）
     ├─ Prompt：hook / keep / cut / flow；keep 60%–85%、cut ≤35%
     └─ 兜底：keep 不足 60% 按时间补回
 → 输出 edit_plan.json / edit_plan.md
 → 若 ok：删除 V1 全部片段，按 keep 的 tcode add_clips(track="V1")
```

**断点**：`app/web/index.html` 与 `app/web/app.js` 没有任何地方调用
`bridge.editPlan()`；`toolcatalog` 也没注册 `edit_plan`。
当前产品工作流里这条链跑不到。

## 4. 深度素材理解（仅 Agent 可达）

```text
MCP tools/call understand_material
 → toolcatalog._understand_material()        toolcatalog.py L2029
 → core.understanding.start_job()            understanding.py L2974
 → core.understanding.analyze()              understanding.py L2306
     ├─ scan()                               窗口扫描 / 说话人聚类
     ├─ voice_features()                      F0 + MFCC（CPU）
     ├─ cluster_speakers()                    KMeans
     ├─ build_persons() / map_speakers_to_persons()
     ├─ analyze_window()                     每窗口：画面拼图 + 多模态 + 事件
     ├─ deep_dive() / link_events() / group_events()
     └─ 产物：understanding.json + 缓存
 → read_understanding / find_moments 返回文本给 Agent
```

**断点**：UI 不用它；`edit_plan` 不读它；没有任何“事件 → 时间线”的自动映射。

## 5. 预览

```text
app.js syncVideoLayers / syncSubtitle / layerBox
 → Bridge.compose_at(t)                       webapp.py L808
 → core.compose.snapshot(doc, t)              compose.py L505
     ├─ layers_at(doc,t)                      compose.py L314
     │   ├─ video/image: layer_rect() + kf_value()
     │   ├─ text: text_box() + anchor_xy()
     │   └─ transition: transition_meta()/transition_at()
     └─ audio_plan() + gain_at()
 → app.js 用 DOM/CSS 摆位；转场用 transitionVisual()
```

## 6. 导出

```text
Bridge.export(path, quality)                  webapp.py L1507
 → core.render.render(doc, out)               render.py L706
     ├─ core.compose.needs_bake()            图片/贴纸/关键帧 → bake_layers
     ├─ build_ass(doc)                        render.py L187（libass 字幕）
     ├─ build_filter(doc)                     render.py L388（ffmpeg filtergraph）
     │   ├─ compose.layer_rect()              同一份几何
     │   ├─ compose.transition_meta()         xfade
     │   └─ compose.audio_plan()/GAIN_LIMIT   同一份音频口径
     └─ gpu.video_encode_args()               h264_amf 优先
```

## 7. Agent 接管

```text
index.html 右侧 AI 面板 / #sk-agent
 → app.js agentSend(who, text)
 → Bridge.agent_send(text, who)               webapp.py L2407
     ├─ agent_registry.resolve(who)            core/agent_registry.py L295
     ├─ who 以 magpie:// 开头 → MagpieAgent
     ├─ who 以 codex-acp 开头 → AcpChat
     │    → npx @zed-industries/codex-acp      acp_agent.py L141
     │    → initialize / session/new(mcpServers=RefCut mcp_server)
     │    → session/prompt（流式）
     │    → 工具调用写 mcp-state.json
     │    → Bridge._drain_mcp_ops()            webapp.py L164
     │    → toolcatalog 执行 → 结果回 Agent
     └─ 否则 → core.agent.Agent（TOOL: 文本协议）
 → 成功后 _autosave_now() 写回 .refcut
```

证据：`docs/verification/stage2-acp/acp_run.json`（外部 Codex 连续 7 项任务）。

## 8. 工程保存 / 恢复

```text
Doc.snapshot() → .refcut JSON
 → Bridge.save_project()                      webapp.py L1610
 → persist.AutoSave（60 s 间隔）              core/persist.py L94-104
 → crash/断电后 Bridge.recoverable() / recover()
```
