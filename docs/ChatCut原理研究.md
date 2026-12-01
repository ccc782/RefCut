# ChatCut 原理研究

> 来源：ChatCut 官方文档（chatcut.io/docs），2026-11-19 / 11-20 更新版本。
> ChatCut 是闭源的，以下是**官方文档明说的**内容，不是猜测。

---

## 一、它到底是什么

ChatCut 官方原话：

> "ChatCut is a video editor with an AI agent built into the editing workspace."
> （一个把 AI 智能体内建在编辑工作区里的视频编辑器。）

注意这句话的语序：**先有编辑器，AI 长在里面**。不是"AI 产品带个播放器"。

它的界面结构：

```
AI 面板  |  Viewer（预览）     ← 默认布局
         |
Media Pool / Library / Transcript
         |
Timeline（时间轴）
```

**Workspace 菜单可以自由开关面板**，还有四种预设布局：Default / Text Based Editing / NLE / Portrait Preview。

这是关键：它不是固定界面，是**可配置工作区**。

---

## 二、最核心的一条：AI 改的是时间线，不是成片

官方文档原话：

> "Agent changes are normal Timeline edits. New media appears in the Media Pool,
> Timeline changes appear on clips and tracks, and the Viewer shows the current result.
> You can move or trim clips, edit transcript words and captions, use Undo..."
>
> （Agent 的改动就是普通的时间线编辑。新素材进素材池，时间线改动落在片段和轨道上，
> 预览显示当前结果。你可以移动、裁剪、编辑转录文字和字幕、撤销……）

这解决了我之前最大的误解。ChatCut 从来不"生成一段视频"，它**改的是时间线上的片段对象**。

所以"可改"不是事后补的功能，而是**从第一行代码开始就是数据**。

---

## 三、AI 怎么"看见"素材（这是你问的核心）

ChatCut 没有魔法。它把视频翻译成四种 AI 能读的东西：

### 1. 转录（Transcript）—— 最重要的一个

官方把它当成**一级编辑界面**，不是辅助功能：

> "The Transcript panel turns transcribed speech into an editing surface:
> deleting words cuts their time range from the selected track."
>
> （转录面板把说的话变成编辑界面：删掉文字，就把它对应的时间段从轨道上切掉。）

具体能力：

- **逐字时间戳**（点一个字，播放头跳到那一刻）
- **分说话人**（双击标签可改名、可合并说话人）
- **段落视图 / 片段视图**（连续阅读 vs 一刀一块）
- **暂停控制**：统一调整停顿长度，"能恢复原片里已有的停顿，但造不出原片没有的静音"
- 删词会**在词边界切开**，删完自动合缝

这就是为什么 ChatCut 特别适合口播、访谈、播客——因为**说话的内容变成了可以像文档一样编辑的文字**。

### 2. 画面（Frames）

官方在"复刻视频"文档里写：

> "The Agent inspects the reference before choosing a method.
> For a remake, it reviews **shot boundaries and frames**..."
>
> （Agent 动手前先检查参考片：看镜头边界和画面帧。）

我之前在 OpenChatCut 源码里看到的实现细节：

- `view_asset_frames` —— 一次最多 8 帧，拼成**带标签的一张九宫格**（contact sheet）
- `view_timeline_frames` —— 渲染**合成后**的画面（含花字、转场、缩放）
- 文本模型看不到图时，走"视觉旁路"：用单独的视觉模型把图描述成文字再喂给主模型

**为什么拼图**：一张九宫格 = 8 帧，token 消耗是分开发 8 张的 1/8。

### 3. 镜头边界（Shot boundaries）

场景检测，找出画面切换点。AI 靠这个知道"这里换镜头了"，而不是在时间轴上盲切。

### 4. 目的，不是时间戳

这是我认为最值得抄的一条。官方原话：

> "For an editing-only recreation, the Agent breaks down **why** each editing technique
> appears where it does. It then finds moments in your footage that **serve the same
> purpose** rather than copying the reference's timestamps mechanically, and compares
> the result with the reference."
>
> （只学剪辑的复刻：Agent 先分析每种手法**为什么**出现在那个位置，
> 然后在你素材里找**起同样作用**的时刻，而不是机械照抄参考片的时间戳，
> 最后把结果和参考片对比。）

我之前的"节奏复刻"错就错在这——我照抄了镜头长度，没管"这一刀为什么在这"。

---

## 四、Agent 怎么接（你说的"用我的额度"）

官方给了三种产品形态：

| 形态 | 说明 |
|---|---|
| **ChatCut Desktop** | 本地项目，`.chatcutproject` 包文件 |
| **ChatCut Web** | 浏览器里跑 |
| **Agent Plugin** | 在你已有的 Agent 里用 ChatCut |

关键：**外部 Agent 走本机 MCP 工具**，工具名叫 `chatcut_desktop`。

官方列的 Agent 侧工具：

- `list_projects` —— 列出项目
- `target_project` —— 选中某个项目（`openWindow=true` 可以打开窗口）
- `read_project` —— 读项目结构（时间线、素材）
- `create_project` —— 新建项目
- `push_asset` —— 把本地文件导进项目
- `submit_video_remake` —— 提交视频重制任务

官方明确说：

> "Closing a window is not a completion or cancellation signal."
> "A successful tool reply or summary alone does not prove that the saved project
> contains the intended cut."
>
> （关窗口不代表任务完成或取消。工具返回成功，也不证明项目里真的是你要的那一版。）

**这就是为什么每一步都要回读验证。**

### 关于额度

官方定价页写得很明确：

> "Editing through external agents like Claude Code or Codex uses **no credits**,
> but generating content still does."
>
> （通过 Claude Code 或 Codex 这类外部 Agent 剪辑**不消耗 ChatCut 额度**，
> 但生成内容仍然消耗。）

所以：**剪辑用你的订阅额度，生成（视频/图片/音乐）用他们的额度。**

这正是你要的模式。

---

## 五、Skills（技能）

官方有 100+ 个预置技能，本质是**打包好的工作流 + 提示词**：

- Speech Cleanup（清口误）
- Add Captions（加字幕）
- Long Video to Shorts（长转短）
- Talking-Head Edit Recreation（口播复刻）
- Motion Graphics Styles（花字包装）
- Multicast Edit（多机位）

每个技能：上传素材 → 选技能 → 说一句话 → 得到**可编辑的时间线**。

注意：**技能产出的是时间线，不是成片。**

---

## 六、导出

- 视频 / 音频 / 字幕（SRT/TXT）
- **Premiere / DaVinci XML**
- **剪映 / CapCut 草稿**
- Final Cut Pro
- 透明背景 MG（动效）

这一条很聪明：**不跟专业软件抢，而是把结果交回去。** 用户可以在剪映里继续精修。

---

## 七、我之前的软件错在哪

| 我做的 | ChatCut 做的 |
|---|---|
| 生成一条 mp4 | 改时间线对象 |
| 用"镜头长度"复刻节奏 | 分析"这一刀为什么在这"，再找你素材里起同样作用的时刻 |
| 界面是 Tkinter 拼的 | 可配置工作区，四种预设布局 |
| 时间轴是方块列表 | 多轨道（V1-V4 / A1-A2），可拖可裁可切 |
| AI 靠猜 | 转录 + 关键帧拼图 + 镜头边界 + 情绪，四样喂进去 |
| 没有转录面板 | 转录是一级编辑界面，删字就是剪片子 |

---

## 八、要做的清单（按优先级）

### P0 —— 骨架

1. **时间线是数据，不是视频**：所有 AI 操作改的都是片段对象
2. **转录面板**：逐字时间戳、点字跳转、删字剪片、分说话人
3. **多轨道**：V1-V4 / A1-A2，可拖可裁可切
4. **可配置工作区**：面板开关 + 预设布局

### P1 —— AI 能看懂

5. **本地转录**（faster-whisper，免费不上传）
6. **关键帧拼图**（contact sheet，8 帧一张）
7. **场景检测**（镜头边界）
8. **情绪地图**（音量 + 起伏 → 笑点/高能/冷场）
9. **素材档案**：把上面四样压成一段文字给 Agent 读

### P2 —— Agent 接法

10. **本机 MCP 工具**：`read_project` / `apply_edit` / `push_asset`
11. **工作区文件夹**（已做）：`mep.json` / `state.json` / `requests/` / `results/`
12. **版本号 + 回执 + 整单撤销**（已做）

### P3 —— 包装能力

13. 字幕样式（黄字白描边，从参考片学）
14. 花字 / 贴片 / 动效（生成 MG，作为时间线条目）
15. 配乐（按情绪段落切歌）
16. 导出到剪映草稿 / Premiere XML

---

## 九、不能照抄的

- **ChatCut 闭源**，上面全是从官方文档读的，不是逆向
- 他们的 MG 生成、语音克隆、视频重制模型都是自研或采购的，我这边要用开源替代
- 他们的云服务规模（40 万创作者）我没法复制，但架构可以学
