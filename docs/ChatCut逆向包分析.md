# ChatCut 逆向包分析

> 来源：`C:\AI Video Studio工程参考\ChatCut逆向包-20261123`
> 目标：ChatCut Desktop **0.10.10**（Flux **2.0.6**）
> 方法：REA 6.10.1 静态分析（未执行任何代码）
> 规模：767 文件 / 442 MB；源码 359 文件；413 个 IPC 通道

---

## 一、包里有什么

| 目录 | 内容 | 对我们的价值 |
|---|---|---|
| 01-报告 | REA 静态分析报告 | 了解整体架构 |
| 02-IPC面 | **413 个 IPC 通道**完整清单 | ★★★ 功能全景图 |
| 03-Flux引擎 | 849 文件清单 + **139 个内置素材全表** | ★★★ 转场/特效名单 |
| 04/09-插件SDK | 官方插件开发工具包 + **276 个 .d.ts** | ★★★★ 最干净的接口文档 |
| 07-源码 | asar 全量解包（主进程 61 文件 / 渲染层 295 文件） | ★★ 代码可读但量大 |
| 10-Flux运行时 | 9 个渲染 runtime JS | ★★ 渲染架构 |

---

## 二、最重要的发现：插件 SDK 的 276 个 .d.ts

这是整个包里**最干净的东西**。它比读 12MB 的混淆 bundle 强一百倍——类型定义就是接口文档。

### Agent 能用的 12 个原生工具（原文枚举）

```ts
inspect_asset          // 看一个素材
estimate_generation    // 估生成成本
submit_image           // 生成图片
submit_video           // 生成视频
submit_generation_batch// 批量生成
track_progress         // 跟进度
inspect_item           // 看一个时间线片段
edit_item              // ★ 改一个时间线片段
read_captions          // 读字幕
edit_captions          // 改字幕
preview_timeline       // ★ 预览时间线（出图）
export                 // 导出
```

**注意 `edit_item` 和 `preview_timeline` 这两个。** 这印证了我之前的研究：

- `edit_item` —— AI 改的是**片段对象**，不是成片
- `preview_timeline` —— AI 改完能**自己看**，这是它敢自动改的前提

### 插件能挂的 11 个能力

```ts
context.agents      // 启动独立 Agent 任务（可 mountChat 嵌入对话 UI）
context.tools       // 注册自定义工具（带 inputSchema/outputSchema）
context.native      // 调上面那 12 个原生工具
context.media       // 导入素材
context.ui          // 嵌 UI（@chatcut/ui/button 等）
context.commands    // 注册快捷键命令
context.speech      // 语音数据
context.storage     // 插件自己的存储
context.templates   // 模板
context.project     // 工程数据
context.data        // 资产标签（订阅 + 提交变更）
```

### 关键类型：`ProjectPluginAgents.start()`

```ts
start(input: {
  name: string;
  prompt: string;
  instructions?: string;
  tools?: string[];              // 自定义工具 id
  nativeTools?: PluginNativeToolName[];  // 从 12 个里挑
  outputSchema?: Record<string, unknown>;
  files?: PluginAgentFile[];     // 给 Agent 的文件（utf8/base64）
}): Promise<PluginAgentTask>
```

**这就是"给 Agent 一个任务，限定它能用哪些工具，告诉它输出什么格式"的完整接口。**

还有个细节很聪明：

```ts
mountChat(element: HTMLElement, options: { taskId }): () => void
```

**宿主把自己的对话 UI 嵌进插件里。** 插件不用自己写聊天界面。

---

## 三、413 个 IPC 通道告诉我的功能全景

按命名空间分组，能看出 ChatCut 到底做了多少事：

| 命名空间 | 通道数 | 说明 |
|---|---|---|
| `mcp` | 24 | **接外部 Agent**：connect-claude-code / connect-chatgpt / connect-workbuddy / connect-hermes / detect-installed-agents |
| `acp-agents` | 16 | **Agent 协议**：authenticate / detect-presence / get-catalog / select / steer / goal-control |
| `jianying` | 10 | **剪映草稿导出**：detect / export / importDraft / listDrafts |
| `renderer_timeline` | 11 | 时间线渲染：cacheAcquire / resolveAssetSource / mutationFailure |
| `project` | 11 | 工程管理 |
| `renderer_render` | 9 | 渲染 |
| `assets` | 39 | 素材管理 |
| `file` | 26 | 文件操作 |

### 两条最关键的信息

**1. `mcp:connect-claude-code` / `connect-chatgpt` / `detect-installed-agents`**

ChatCut 是**主动去检测你机器上装了什么 Agent**，然后一键连接。
这正是你要的"选择任意一个 Agent 接入"。

**2. `acp-agents:*` 这一组（16 个通道）**

ACP = Agent Client Protocol。它有完整的：
- `authenticate` / `verify-authentication` —— 认证
- `get-catalog` —— 列出可用 Agent
- `detect-presence` —— 检测是否装了
- `select` —— 选中
- `steer` —— **中途改变 Agent 的方向**
- `goal-control` —— 控制目标

**`steer` 这个通道说明：Agent 跑到一半，用户可以插话改方向。** 这是很成熟的设计。

**3. `jianying:export` 10 个通道**

ChatCut 直接支持导出剪映草稿，还支持**导入**剪映草稿（`importDraft`）。
这说明"和剪映互操作"是他们的核心卖点之一。

---

## 四、Flux 渲染引擎（2.0.6）

### 9 个渲染 runtime

| runtime | 大小 | 干什么 |
|---|---|---|
| `pixel-html-runtime.js` | 8.3 MB | HTML 像素特效 |
| `motion-graphic-html-runtime.js` | 7.3 MB | **HTML 动效** |
| `motion-graphic-remotion-runtime.js` | 5.5 MB | Remotion 动效 |
| `caption-runtime.js` | 2.3 MB | 字幕 |
| `pixel-web-runtime.js` | 1.1 MB | WebGL 特效 |
| `audio-web-runtime.js` | 685 KB | 音频 |
| `module-graph-runtime.js` | 332 KB | 模块图 |
| `text-runtime.js` | 5.6 KB | 文字 |

**结论：ChatCut 的动效也是 HTML/Remotion 渲染的，和我们选的路一样。**
这验证了 OpenFilm 那个 "页面即动效" 的设计是业界共识。

### 内置素材清单（139 项）

- **转场 30 个**：cross-dissolve / dip-to-black / flash / clean-line-wipe / anticipation-zoom / frei0r-push-left/right/up/down / slide-* / wipe-*
- **像素特效 83 个**：ascii-rain / crt / big-head / bigmouth / brain-confusion / color-wheels / custom-curves / circle-mask / camera-tracking / ai-portrait-matte
- **音频特效 22 个** + **音频转场 4 个**

注意 `frei0r-*` 这一批——**frei0r 是开源特效插件集**（GPL）。
说明 ChatCut 也在用开源特效。

---

## 五、这份包对我们最直接的价值

### 1. Agent 工具清单可以直接照抄

那 12 个原生工具就是 AI 剪辑需要的**完整最小集**：

```
inspect_asset     看素材
inspect_item      看片段
edit_item         改片段     ← 核心
preview_timeline  预览       ← 自检
read_captions     读字幕
edit_captions     改字幕
export            导出
submit_*          生成（我们暂时不用）
```

**我们只要实现前 7 个，就覆盖了"AI 剪辑"的全部核心能力。**

### 2. 验证了我们的架构选择

| 我们的选择 | ChatCut 的做法 | 结论 |
|---|---|---|
| 工程是数据对象 | `edit_item` 改片段 | ✓ 对 |
| 动效用 HTML/Remotion | `motion-graphic-html-runtime` | ✓ 对 |
| AI 要能自检 | `preview_timeline` | ✓ 对 |
| 转录是编辑界面 | `read_captions` / `edit_captions` | ✓ 对 |
| 接外部 Agent | `mcp:connect-*` + `acp-agents:*` | ✓ 对 |
| 导出剪映草稿 | `jianying:*` 10 个通道 | ✓ 对 |

**没有一条是错的。** 这让我有信心继续。

### 3. 发现了一个我们没做的：`steer`

Agent 跑到一半，用户能插话改方向。这需要 Agent 任务是可中断、可续的。

### 4. 剪映互操作是刚需

ChatCut 专门做了 10 个通道处理剪映。说明**用户强烈需要把结果导回剪映继续改**。

---

## 六、法律与使用边界

这份包是**静态分析产物**（REA 工具生成），包含：

- ChatCut 的完整源码（版权归 ChatCut Inc.）
- 官方插件 SDK 的类型定义

**能做什么：**
- 读、学、理解架构
- 学习接口设计（API 设计本身不受版权保护）
- 参考功能清单

**不能做什么：**
- 直接复制代码进我们的产品（侵权）
- 分发这份包
- 声称是原创

**我的做法：只学设计，代码全部自己写。**

---

## 七、下一步（按这份包调整优先级）

### 立刻做

1. **实现那 7 个核心 Agent 工具**（inspect_asset / inspect_item / edit_item / preview_timeline / read_captions / edit_captions / export）
2. **转录面板**（`read_captions` / `edit_captions` 对应）
3. **`preview_timeline`** —— AI 改完能自己看

### 之后做

4. **Agent 接入的完整流程**：检测 → 认证 → 选中 → 跑 → steer
5. **剪映草稿导出**（`jianying:export`）
6. **转场/特效库**（参考那 30 个转场 + 83 个特效的命名）

### 不用做

- 生成类工具（submit_image/video）—— 我们不做生成，只做剪辑
