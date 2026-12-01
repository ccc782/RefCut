# RefCut 第二阶段 · Agent 架构审计与实施报告

日期：2026-11-29
基线：`80b3352`（第一阶段 1.1 已合入）；本轮提交
`999b78e` + `3af0904` + `b1804fb`
范围：`app/core/acp_agent.py`、`app/core/agent.py`、`app/core/doc.py`、
`app/toolcatalog.py`、`app/mcp_server.py`、`app/mcp_register.py`、
`app/webapp.py`、`app/web/app.js`

---

## 一、结论

RefCut 现在跑的是**真正的外部 Codex Agent**：

```
界面 → AcpChat → npx @zed-industries/codex-acp（ACP / JSON-RPC over stdio）
     → codex 子进程（读 RefCut 自己的 CODEX_HOME，走用户已有的 Magpie 路由）
     → MCP stdio（refcut_desktop，38 个原生工具）
     → mcp-state.json → 界面线程执行 toolcatalog → 真改 Doc
     → 结果写回 → Agent 继续决定下一步
```

不是聊天机器人，不是固定剪辑脚本，也不是让模型输出 `TOOL: xxx` 文本再解析。
本轮 `TOOL:` 文本路径只作为 ACP 起不来时的兜底保留。

最关键的实测：一个真实工程（6 轨 / 78 段 / 183.267 秒）上，外部 Codex 连续
完成「读工程 → 找冲突段落 → 缩短片段并补空隙 → 加字幕/贴纸/音效 → 自检并修复
→ 剪掉 3 秒再自检 → 中途取消后继续对话」七项任务，工程数据逐项核对通过。

---

## 二、工单 12 问（按代码 + 实跑回答）

| # | 问题 | 答案 | 证据 |
|---|---|---|---|
| 1 | 用的什么 Agent 协议 | ACP（Agent Client Protocol），JSON-RPC over stdio，一行一条 | `acp_agent.py` `initialize/session/new/session/prompt/session/update`；握手 5.9s |
| 2 | 是否真正启动外部 Codex | 是。`npx @zed-industries/codex-acp` 起独立进程，session 常驻 | `acp_run.json > acp.session`；进程列表可见 codex-acp |
| 3 | 是否支持完整事件流 | 支持文本增量、思考状态、工具调用/进度/完成/失败、计划、权限请求 | `AcpAgent._on_update`；`acp_run.json > events` |
| 4 | 是否原生工具调用 | 是。`session/new` 里带 `mcpServers`，模型直接发 function call | `tools_supported=true`、`native=true`；MCP 日志逐条 `call` |
| 5 | MCP 是否真注册 | 是。stdio server 由 RefCut 自己拉起，`initialize` 下发 38 个工具 | `mcp_server.py`；`mcp_calls` 里真实工具名与返回 |
| 6 | 能否读当前工程 | 能。`read_project` 默认 overview，可按 timeline/local/assets 分层读 | 测试 1：6 轨 / 78 段 / 183.3 秒，一次 `read_project` |
| 7 | 能否拿素材分析 | 能。台词 `read_script/find_transcript`、抽帧 `preview_frames`、镜头 `detect_scene_cuts`、情绪 `analyze_mood`、节拍 `detect_beats` | 测试 2 用 `read_script` 给出 3 个时间段与原话 |
| 8 | 能否改真实时间线 | 能。改的是 Doc，随后 autosave 回 `.refcut` | 测试 3/4/6 前后对比：c3 94.00s、c4 134.00s、新增 c207/c208/c209 |
| 9 | 能否拿到结果继续推理 | 能。MCP 结果回写 `results`，ACP 把 `tool_call_update` 送进同一轮 | 测试 5：`lint_check` 两次，第一次报问题、第二次 clean |
| 10 | 能否多轮 / 长任务 | 能。同一 session 连续 7 轮；单轮内可多次工具调用 | `acp_run.json` 全流程同一个 session |
| 11 | 能否取消 / 恢复 | 能。`session/cancel` 只停当前这一轮，进程与 session 保留 | 测试 7：`cancelled=true`，下一句仍答出 183.3 秒 |
| 12 | 是否复用 Magpie | 是。RefCut 自己的 `CODEX_HOME` 用 `model_provider=magpie`、`base_url=http://127.0.0.1:3425/backend-api/codex`，不复制、不硬编码 Key | `%LOCALAPPDATA%\RefCut\acp-codex-home\config.toml`；模型列表 36 个；实跑走 127.0.0.1:3425 |

---

## 三、本轮实现

### 1. ACP Runtime（`app/core/acp_agent.py`）

- `session/new` 带客户端 MCP（`mcpServers`），工具是原生 function call。
- `_handshake` 失败自动回退「不带 MCP 的会话」，老 `TOOL:` 路径仍可用，不会整条挂掉。
- 工具事件：`tool_call` → `tool`；`tool_call_update` → `tool_progress` / `tool_done`
  （带 `ok`、`brief`）；`plan` → 计划条目。tool_call_update 不带标题时沿用
  tool_call 记下的工具名，不再退化成 `other`。
- `prompt()` 加会话锁：同一 session 不并发；连点两次会排队而不是抢 sessionId。
- `cancel_turn()` 发 `session/cancel`，保留进程与 session；`close()` 才释放。
- 取消后返回 `cancelled=true`，界面能明确说「停在这一步，已改的可以撤销」。
- 权限请求自动选 allow（配合 `approval_policy=never`）。
- 换模型时 `AcpChat.close()` 真正释放 codex-acp 和它拉起的 MCP 子进程，
  不再只 cancel 留一堆后台进程。

### 2. Agent 接入（`app/core/acp_agent.py::AcpChat`）

- 默认 `use_mcp=True`：真正的 `_chat_native`，一轮 prompt 跑到底，工具由 MCP 执行。
- `_mcp_servers()` 用 `mcp_register.get_server_launch()`，打包后 pythonw 自动换同目录
  python.exe（保证 stdio 可写）。
- 复用同一模型的常驻进程，切换工程只换 `doc`，不冷启动。
- 模型选择仍走用户已有的 Magpie 模型 id（`codex-acp:<model>`），不新建模型中心。

### 3. 分层工程上下文（`app/toolcatalog.py` + `app/core/doc.py`）

`read_project` 不再无条件把整条时间线塞给模型：

- `scope=overview`：规模、画布、轨道、素材数量、最近编辑动作。
- `scope=timeline`：紧凑片段表（默认最多 260 段）。
- `scope=local` + `from/to`：只看某一时间窗，带位置/缩放/透明度/转场。
- `scope=assets`：素材清单。
- `scope=full`：旧行为（兼容）。

新增：

- `read_history`：版本号、可撤销/重做步数、最近编辑动作。
- `read_view`：播放头、静音、预览是否就绪（读界面写出的 `ui` 字段）。
- `set_playhead`：把播放头挪到某一秒，界面执行 `RefCutUI.seek()`。
- `lint_check`：素材丢失、同轨重叠、空字幕、字幕超出画布、非法时长、
  源素材越界；只报不改，修完再查。
- `Doc.op_log`：每次 `_touch` 记下真正的方法名与版本（50ms 内合并），
  Agent 下一轮不靠模型记忆也知道刚才做了什么。

### 4. 界面事件与停止（`app/web/app.js`、`app/webapp.py`）

- `tool_progress`：只更新当前步骤，不刷屏。
- `tool_done`：成功贴结果；失败单独标红。
- `plan`：在步骤条上显示计划首项与步数。
- 忙碌时发送键变成「■ 停止」：点击调 `agent_cancel`，不再只能等。
- 前端每秒 `report_ui(playhead, muted, previewReady)`，Agent 能用 `read_view`
  知道用户正看着哪一帧。
- `set_playhead` 的 `_ui` 指令由界面线程分发到 `RefCutUI.seek()`，工具返回值里
  不把内部指令泄露给模型。
- `REFCUT_STATE` 现在可被外部指定（测试/多实例），默认仍是 `%APPDATA%\RefCut\mcp-state.json`。

### 5. 工具目录

本轮从 34 个增到 38 个：`read_history`、`lint_check`、`read_view`、`set_playhead`。
所有工具仍走同一份 `toolcatalog`，内置 Agent 与外部 MCP 不各维护一套。

---

## 四、真实验收（不是 Mock）

工程：`dist/RefCut-验证包/多轨演示 飘柔直播切片.refcut`
6 轨 / 78 段 / 183.267 秒，V1 主轨 3 段、V2/V3 贴纸、A1/A2 音频、T1 71 条字幕。
模型：`ag/agnes-3.0-flash`（经 Magpie `127.0.0.1:3425`）。

脚本：`tools/verify_stage2_acp.py`（自起「假界面」执行 MCP 队列，和
`webapp._drain_mcp_ops` 同一套 `toolcatalog.call_tool`）。
结果：`docs/verification/stage2-acp/acp_run.json`

| 测试 | 结果 | 实测 |
|---|---|---|
| 1 工程理解 | 通过 | 12.9s，只调 `read_project`，答「6 轨 / 78 段 / 183.3 秒，未修改」 |
| 2 素材理解 | 通过 | 8.3s，`read_script`，给出 0–5s、36–51s 等 3 段并引用原话 |
| 3 时间线编辑 | 通过 | 8.3s，c3 40–136 → 94.00s，c4 自动从 136 前移到 134.00s，总长 181.27s |
| 4 多轨包装 | 通过 | 4.6s，新增字幕 c207、贴纸 c208（a201/V2/150s）、音效 c209（a202/A1/150s） |
| 5 自主修正 | 通过 | 52.2s，先 `lint_check` 报字幕出画布，`edit_item` 修 x=1.8→0.5，再 `lint_check` clean |
| 6 连续任务 | 通过 | 6.1s，`cut_ranges` 剪 40–43s，`lint_check` clean，总长 183.27→180.27s |
| 7 中断恢复 | 通过 | 3.5s 取消成功（`cancelled=true`），同一 session 下一句仍准确答 183.3 秒 |

界面胶水层（不弹窗口，直接跑 `webapp.Bridge`）：
`tools/verify_stage2_bridge.py` → `bridge_run.json`

- `report_ui(12.3s)` 后 `read_view` 读到「播放头 12.30s，有声，预览就绪」。
- `set_playhead(100)` 经 MCP 队列后界面收到 `RefCutUI.seek(100)`。
- `agent_send` → ACP → MCP → `Bridge._drain_mcp_ops` → Doc：贴纸 c203 从 40.0s
  真移到 42.0s，界面收到 1 个 tool 事件和 1 个 reply 事件，14.4 秒完成。

第一阶段回归：`python tools/verify_stage1b.py` → **13 passed / 0 failed / 7.1s**
（`docs/verification/stage1b-20261129-000425`），本轮改动没有破坏多轨合成、
转场、旋转、关键帧、增益和字幕。

---

## 五、完成度标注

### 已完成

- 外部 Codex（ACP）真实接入、常驻 session、真实原生工具调用。
- Magpie 配置复用（provider / base_url / 模型路由），不碰用户 Key。
- MCP 38 工具，全部落到真实 Doc；读写工具共用同一目录。
- 事件流：文本、思考、工具开始/进度/完成/失败、计划、回复、错误、取消。
- 分层上下文（overview / timeline / local / assets / full）+ 操作历史 + 视图状态。
- 自主闭环：读 → 改 → 查 → 修，同一轮多次工具，不写死步骤。
- 取消当前轮且保留 session；取消后工程可继续编辑、可撤销。
- 检查器 `lint_check` 与播放头控制。
- 七项真实验收 + 界面胶水层验收全部通过。

### 部分完成

- **素材理解**：台词/镜头/情绪/节拍工具齐全，但本轮测试 2 只用了台词证据；
  抽帧看画面尚未纳入自动验收（工具本身可用）。
- **工程管理**：Agent 能读写当前工程，但没有 `new_project/save_project` 专用工具
  （保存由界面在每轮后自动完成）。
- **导出**：`export` 工具存在，但没有导出进度轮询工具。
- **关键帧**：工程与预览/导出支持关键帧，但工具目录还没有独立的
  「读/写关键帧」工具，只能通过 `edit_item` 改静态属性。
- **轨道管理**：`edit_track` 可改名/静音/隐藏/锁定/音量，没有建轨/删轨工具。

### 未完成

- 播放/暂停/预览状态的 MCP 工具（`read_view` 只读状态，不能控制播放）。
- 多 session 并发（当前一个模型一个常驻 session，多窗口未验证）。
- 超过 45 秒且无进度推送的单个工具仍会超时（转写/导出这类长任务）。

### 尚未验证

- **真实 GUI 窗口**的视觉验收与录屏：本轮没有重启桌面窗口（避免打断用户），
  界面层用 `Bridge` + 假窗口验证了同一条调用链。停止按钮、进度文案、
  播放头联动属于纯前端，已通过语法检查，但未截真机图。
- 弱模型（非 `agnes-3.0-flash`）对 `move_clips` / `lint_check` 的遵循度。
- 真实 10 分钟以上长片的上下文压力。

---

## 六、改动文件

- `app/core/acp_agent.py`：MCP 会话、工具事件、取消、工具名回填。
- `app/core/agent.py`：原生工具提示词（分层上下文、主轨语义、工具选择、自检）。
- `app/core/doc.py`：`op_log` 操作历史。
- `app/toolcatalog.py`：`read_project` 分层；新增 `read_history`、`lint_check`、
  `read_view`、`set_playhead`。
- `app/mcp_server.py`：工具说明补充；`_ui` 不下发模型；45 秒结果等待。
- `app/mcp_register.py`：`REFCUT_STATE` 可覆盖（测试/多实例）。
- `app/webapp.py`：`report_ui`、MCP 状态带 `ui`、`_ui` 指令分发、取消。
- `app/web/app.js`：发送键变停止、`tool_progress` / `plan` / 失败步骤、
  `RefCutUI.seek`、视图上报。

新增验收脚本：

- `tools/verify_stage2_acp.py`
- `tools/verify_stage2_bridge.py`

---

## 七、已知限制与下一步

1. 接真机窗口做一轮截图/录屏（启动后点一次 Agent，确认停止键和进度文案）。
2. 给 `export` / `transcribe` 增加进度事件，避免 45 秒一刀切。
3. 补建轨/删轨、播放控制、关键帧读写工具。
4. 用长片（>10 分钟、>300 段）压一次 `scope=timeline` 与 `local` 的上下文预算。
5. 对轻量模型加「必须用某个工具」的回归集，防止绕路。

