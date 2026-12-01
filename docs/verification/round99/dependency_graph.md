# 第 99 轮 · 项目模块依赖图

> 依据：`app/` 实际 import 关系、`app/toolcatalog.py` 注册表、`app/webapp.py` Bridge 暴露表。
> 生成时间：2026-12-01 · HEAD `44a0554` · 只读勘察。

## 1. 运行时分层

```text
┌─────────────────────────────────────────────────────────────────────┐
│ UI 层  app/web/index.html + app/web/app.js (316 KB)                  │
│   window.pywebview.api.<method>()  →  Bridge                        │
└──────────────────────────────┬──────────────────────────────────────┘
                               │ expose (webapp.py L3240-3275)
┌──────────────────────────────▼──────────────────────────────────────┐
│ 桥接层  app/webapp.py  Bridge (约 3275 行, 60+ 暴露方法)              │
│  工程状态: app.doc (Doc) / app.timeline (legacy) / project_path      │
│  预览: compose_at() → core.compose.snapshot                          │
│  导出: export() → core.render.render                                 │
│  Agent: agent_send() → acp_agent / core.agent / magpie_agent         │
│  MCP: _drain_mcp_ops() ← mcp_server 写 mcp-state.json                │
└───────┬───────────────┬───────────────┬───────────────┬─────────────┘
        │               │               │               │
        ▼               ▼               ▼               ▼
┌──────────────┐ ┌─────────────┐ ┌─────────────┐ ┌──────────────────┐
│ 工程/时间线   │ │ 合成/渲染    │ │ 素材/音频    │ │ Agent / MCP      │
│ core.doc     │ │ core.compose │ │ core.media   │ │ core.acp_agent   │
│ core.persist │ │ core.render  │ │ core.asr     │ │ core.agent       │
│ core.jianying│ │ core.motion  │ │ core.align   │ │ core.magpie_agent│
│ core.fcpxml  │ │ core.motion- │ │ core.alignmeta│ │ core.agent_registry│
│ core.otio    │ │ render       │ │ core.subsync │ │ core.skills      │
│ core.xmeml   │ │ core.hyper-  │ │ core.filler  │ │ core.rules       │
│ core.lint    │ │ frames       │ │ core.silence │ │ core.memstore    │
└──────────────┘ └─────────────┘ │ core.music   │ └──────────────────┘
                                 │ core.gender  │
                                 │ core.track   │
                                 │ core.face    │
                                 │ core.gpu     │
                                 │ core.scene_  │
                                 │ table        │
                                 │ core.script_ │
                                 │ table        │
                                 │ core.under-  │
                                 │ standing     │
                                 └─────────────┘
```

## 2. 关键依赖（实际 import）

| 上游 | 下游 | 用途 |
|---|---|---|
| `webapp.Bridge` | `core.doc.Doc` | 工程唯一数据源 |
| `webapp.Bridge.compose_at` | `core.compose.snapshot` | 预览图层栈 |
| `webapp.Bridge.export` | `core.render.render` | 正式导出 |
| `core.render` | `core.compose`（plan/layer_rect/audio_plan/transition_meta） | 预览/导出共用几何与音频口径 |
| `webapp.Bridge.edit_plan` | `core.edit_plan.build` | LLM 文本剪辑方案（**UI 无调用方**） |
| `webapp.Bridge.understand` | `core.scene_table` + `core.script_table` | 点「看画面」（**UI 无按钮**） |
| `toolcatalog` | `core.understanding` | `understand_material` / `read_understanding` / `find_moments`（**仅 Agent 可达**） |
| `webapp.Bridge.agent_send` | `core.acp_agent.AcpChat` → `npx @zed-industries/codex-acp` | 外部 Codex 接管 |
| `webapp.Bridge.agent_send` | `core.agent.Agent` | 内置兜底（解析 `TOOL:` 文本） |
| `webapp.Bridge.agent_send` | `core.magpie_agent.MagpieAgent` | Magpie HTTP 网关 |
| `mcp_server` | `toolcatalog` | 42 个工具的统一出口 |
| `core.asr` | `core.asr_gpu` / `core.align` / `core.models` / `core.gpu` | 转写 → 对齐 → 缓存 |
| `core.jianying` | `core.doc.Doc` | 剪映草稿双向 |
| `core.understanding` | `core.face` / `core.gpu` / Magpie HTTP | 窗口理解 + 人脸 + DML |

## 3. 三条“断头路”（本轮最重要的发现）

```text
① AI 剪辑方案
   webapp.Bridge.edit_plan ──► core.edit_plan.build ──► edit_plan.json/md
        ▲
        └── 无 JS 调用、无工具注册、无按钮。当前产品里跑不到。

② 画面理解（场景表）
   webapp.Bridge.understand ──► scene_table.analyze + script_table.build
        ▲
        └── bridge 已暴露，index.html/app.js 均无调用点（只剩 understandDone 回调）。

③ 深度素材理解
   mcp_server → toolcatalog.understand_material → understanding.analyze
        ▲
        └── 只有 Agent（MCP 客户端）能调；UI 与 edit_plan 都不消费它。
```

## 4. 工具注册表（42 个，实测）

```text
read_project, read_history, lint_check, read_view, set_playhead, read_script,
read_captions, apply_script, edit_item, split_item, edit_track, clean_script,
add_captions, find_transcript, find_clips, inspect_asset, inspect_item,
preview_frames, export, transcribe, add_music, analyze_mood, move_clips,
add_clips, remove_assets, add_text, add_marker, close_gaps, cut_ranges,
sync_captions, undo, detect_scene_cuts, detect_beats, library, manage_memory,
film_code, film_apply, track_object, understand_material, understand_status,
read_understanding, find_moments
```

计数命令（本轮实际执行）：

```powershell
python -X utf8 -c "import sys; sys.path.insert(0,'app'); import toolcatalog; print(len(toolcatalog.catalog_describe()))"
# 42
```

## 5. 依赖风险

| 风险 | 说明 | 影响 |
|---|---|---|
| `webapp.py` 单文件过大 | 约 3275 行，UI 桥接 + 业务 + 线程 + 窗口管理混在一起 | 改动回归面大，审计困难 |
| UI 与工具两套入口 | 剪辑动作既能走 `Bridge.op` 又能走 MCP 工具 | 同一能力两套语义，易漂移 |
| 理解层只服务 Agent | `understanding.py` 3048 行未进入 UI/决策 | 投入大、产品收益为零 |
| 预览/导出双渲染器 | 浏览器 DOM/CSS vs FFmpeg/libass | 像素级差异只能靠容差 |
| 单源假设残留 | `generate()` 仍用 `app.src_path` 单素材 | 多素材工程走旧路径会漏素材 |
