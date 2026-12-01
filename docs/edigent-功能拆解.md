# Edigent 功能拆解 · 它凭什么能做综艺包装

> 样本：本机 `C:\AI`（Inno Setup 安装，发布者 Mingo）。前端明文、后端字节码已解密、
> Python 子进程已反汇编，材料在 `C:\AI Video Studio工程参考\edigent_re\`。
> 本文只写「它怎么做到的」，供自研同功能参考；不含任何绕过授权的内容。

## 0. 一句话

它不是「AI 直接生成视频」，而是**把节目包装变成一套图层数据 + 确定性渲染器**；
AI 只负责决定「哪一秒、给谁、加什么」，像素由渲染器算。
所以预览和导出一样、能撤销、能重算、能批量套模板。

## 1. 它是什么技术栈（有证据）

| 层 | 事实 | 证据 |
|---|---|---|
| 启动 | `wscript.exe launcher.vbs` → 隐藏窗口跑 `runtime\node\node.exe server.js` | `C:\AI\launcher.vbs` |
| 程序本体 | 10 行加载器：读 `engine/core.bin`（`EDG1` 魔数）→ AES-256-CTR 解密 → `vm.Script(..., {cachedData})` 执行 | `C:\AI\server.js` |
| 前端 | 明文 JS，约 60 个文件；`app.js` 122 KB、`render.js` 27 KB、`timemap.js` 15 KB、`guide.js` 16 KB | `C:\AI\public\*` |
| 后端 | 本地 HTTP `127.0.0.1:7802`，头 `x-edigent-token`；另有 MCP 桥 `/api/agent/tools`、`/api/agent/call` | `engine/mcp.js`、逆向报告 |
| 重活 | Python 3.12 子进程（pyc）：`prepare / asr_worker / fx / mediafx / matte / cutout / separate / track / export / replay_sfx / refpages` | `C:\AI\engine\*.pyc` |
| 动画 | Remotion（React→视频），子进程跑，透明走 VP9、`gop 15`、关 alt-ref | `engine/remotion_job.mjs` |
| 模型 | `u2net_human_seg.onnx` 176 MB（抠人）、SenseVoice `model.int8.onnx` 239 MB、Spleeter 双轨（人声/伴奏） | `C:\AI\models\` |
| 音效 | 391 个 mp3（综艺常用：弹簧、耳光、铃声、翻书…） | `C:\AI\sfx\` |

关键点：**没有 Electron**。界面是本地服务 + 浏览器窗口，Python 只做重活，Node 管状态和 API。

## 2. 数据模型（核心，值得照抄的部分）

时间线不是「一段段视频」，而是 **layers 数组**，每条 layer 有：

```
track: video | text | fx | matte      // 画面 / 花字字幕 / 特效 / 遮罩层
kind : huazi | namecard | card | sticker | effect | phone | draw | image | subs
start, end, x, y, scale, rotate, opacity, lane, hidden, blend, mask
recipe: { ... }                       // 这条图层怎么画
anim  : { in, out }                   // 入场/出场
tracking: { pts: [[t,x,y],...], anchor: [x,y] }   // 跟人
fx    : { lut, sharpen, vignette, grain, key, round, shadow, stroke, blend }
```

花字的 `recipe` 是完整的排版描述（`render.js` 直接按它画）：

```
text, font, size, fill, strokes: [[颜色, 宽度], ...], glow{color,size,strength},
shadow{color,angle,dist,blur,opacity}, ls(字距), lh(行高), align, curve(弯曲度),
sub(副标题/拼音), lines([[起,止,文本],...])  // 一句花字可以分时段换字
```

动效不是视频素材，是**参数 + 曲线**：`recipe.anim` 取 `pop / slide / boom / fade / none`，
时间函数写死在渲染器里（smoothstep、back-out、按字数推进的 boom）。
所以同样的花字，换字号、换字数、换时长都不用重新出素材。

### 2.1 它为什么能自动「对齐」

- **台词时间轴**：`subs` 图层带着逐句起止，花字挂在句子上，句子一动花字跟着动；
- **人脸/物体跟踪**：`tracking.pts` 是逐帧坐标，`render.js` 用二分查找插值，
  花字每帧减去 `anchor` 得到跟随位移；
- **镜头**：`project.camera` 是 `{type:"push", zoom, focus, start, end}` 和 `shake`，
  作用在整帧上（所以推镜头时花字跟着画面一起被推，不会「贴纸飘在镜头外」）；
- **转场**：`trans.js` 先算出每帧「A 段在哪、B 段在哪、透明度多少」，渲染器只照着画。

## 3. 渲染：预览和导出是同一套画法

- 预览：浏览器 `canvas 2D` + `glfx`（WebGL 做 LUT/模糊/色差）；
- 导出：**同一个 `render.js`** 在无头浏览器里逐帧画成透明 PNG（或 VP9 透明视频），
  再由 Python `export.pyc` 用 ffmpeg 叠到原片、混音效、编码；
- 导出链顺序（它自己写的）：原片拼好 → 镜头推拉/震屏 → **人后面的特效（先抠人，再压上去）**
  → 花字等图层 → 编码 → 音效按时间混进原声；
- `frameKey()` 给每帧算一个状态签名（坐标/缩放/透明度/文字），命中的帧直接复用缓存——
  这是它拖时间线不卡的关键。

## 4. AI 在哪里加、为什么能加准

AI 不碰像素，只调工具改数据。工具面（从路由和模块能确认的）：

- 读：工程、素材、参考页、台词、时间换算；
- 写：加/改/删图层（花字、贴纸、特效、字幕）、切点、变速、音量、音效、标记；
- 重活：`transcribe`（本地 ASR）、`cutout`（抠人）、`separate`（人声/伴奏）、
  `track`（逐帧跟踪）、`matte`（遮罩）、`export`。

**「为什么在这加」= 三条输入叠加**：

1. **参考视频拆解**（`refpages.pyc` 里写得很清楚）：
   参考视频 → 每页 2×3 共 6 帧的拼图，左上角写秒数 + 逐句台词 + 「声音突然冲高」的时刻（音效点）
   → AI 一页页看，总结出这条视频的包装风格（什么位置放什么字号、什么时候上音效）
   → 再照着这个风格给用户自己的片子做。
2. **美术参考**：PDF/图片 → 一页页 JPG 给 AI 看（版式、配色、字体感觉）。
3. **本片结构**：台词时间轴 + 人物位置 + 情绪点，决定「这句该上花字」「这个人要贴住」。

所以它的 AI 包装不是「让模型想象画面」，而是**先给模型看带时间码的证据，再让它填参数**。

## 5. 它的「AI 在工作」可视化（这条对我们最直接）

两套东西：

1. **guide-map.json + guide.js**：把界面上每个能点的东西登记成
   `{sel, name, where, desc}`（219 条，例如「输入框」「画布比例」「AI 助手」）。
   对话里说一个人话名字，`guide.js` 用模糊匹配在真实 DOM 里找到那个元素，
   画紫框、给「👉 再指一次 / 第 N/M 步 / 你帮我做完」。
   找不到就说「现在界面上找不到它（可能要先打开上一步的窗口）」——**不编位置**。
2. **replay**：`/api/snapshot`、`/api/replay`、`replay-sample.mp4`、`replay_sfx.pyc`——
   AI 每步操作留快照，可以按时间回放，还带音效。

对比我们上一轮做的多光标：我们已经有「真实落点 + 真实结果」，
缺的是**元素登记表**（现在靠固定选择器猜）。照它的做法补一张表，光标就能精确落到任意按钮/面板。

## 6. 我们怎么用（按投入产出排序）

| 优先级 | 做什么 | 现状 | 说明 |
|---|---|---|---|
| P0 | **声明式花字图层**：`recipe` 这套字段 | 只有 HyperFrames 出 mp4 标题 | 花字应该是数据 + canvas 画，不是每次渲一段视频；改字号不用重出 |
| P0 | **图层 z 序 + `behindPeople`**：抠人层压住特效 | 抠像能力为 0（缺 u2net） | 先接 u2net（175 MB），再做「人后面的特效」 |
| P1 | **参考片拆解**：2×3 拼图 + 台词 + 音效尖峰 → 风格卡 | 无 | 我们已有本地 ASR，缺拼图和「音效点」检测 |
| P1 | **跟踪贴花字** | 第 64 轮已有 `track_box` | 把 `tracking.pts` 接到花字位移上即可 |
| P2 | **元素登记表 + 精确光标** | 第 65/66 轮有光标，落点靠选择器 | 照 `guide-map.json` 建一张表，光标和「指给你看」共用 |
| P2 | **同帧签名缓存** | 无 | 拖时间线卡的时候再上 |
| P3 | 导出复用同一套画法 | ffmpeg 直拼 | 改造成本最高，等图层系统稳定后再动 |

## 7. 合法边界（一句话）

功能、交互、数据结构可以自己做——这些不受版权保护；
它的**代码、内置音效、字体、模板/素材文件**不能直接搬。我们照「同一套原理」重写。

## 8. craft-anything 要不要跑

**不用跑。** 它是 Rust 写的「研究任意软件并让 Agent 重写一份」的引擎，
能用，但要 Rust 1.97 + 编译 + 本机 Claude Code，解决的是「黑盒程序怎么摸清」。
我们这个目标是 Node 程序，前端明文、后端字节码已解密可加载、Python 已反汇编——
**信息已经比它能给的更全**。它值得借的只有两条工作方式：
① 结果都写成「证据记录」（带置信度/覆盖率/局限）；
② 「建 → 查 → 改」闭环里的**查**（我们现在剪完没人验）。
