# Edigent 全量拆解（功能 · 交互 · 数据结构）

> 依据：本机 `C:\AI`（前端明文 60 个 JS、后端字节码已解密、Python 已反汇编）、
> `public\guide-map.json`（218 组界面登记）、`py_中文常量.txt`（模块自述）、
> `engine\remotion_job.mjs`、`render.js`。逐条可核对，不猜。
> 配套：`edigent-功能拆解.md`（原理篇）、`edigent-界面元素清单.md`（218 组明细）。

## 1. 信息架构（从 218 组登记归纳）

```
首页 home
 ├ 导入（视频 / 参考 / 素材）  imp_video / imp_ref / imp_asset
 ├ 工程网格（批量导出 / 批量删除）  home_batch_export / home_batch_delete
 └ 账号 / 语言 / 设置

工程 project
 ├ 顶栏：画布比例 · 画质 · 历史 · 版本 · 任务 · 账号 · 导出
 ├ 左栏（三个标签）
 │   ├ AI  ：对话、@ 点选、麦克风、附件、发送
 │   ├ 素材：素材库 / 音效库 / 抠出来的透明素材
 │   └ 参考：美术包装参考（PDF/图片）+ 视频复刻（一比一 / 参考风格）
 ├ 中间：预览舞台 stage + 播放器（播放、逐帧、全屏、时间码、音量表、布局、预览缩放）
 ├ 右栏：参数面板（随选中对象换页签）
 └ 底栏：时间线（工具、剃刀、切分、删除、入出点、标记、吸附、字幕、快捷键、缩放）

导出 export：格式 / 分辨率 / 画质 / 范围 / （单独）AI 后台实况回放
```

## 2. 时间线交互（逐项）

| 能力 | 交互事实 |
|---|---|
| 选择 / 剃刀 | 工具切换；`split` 在播放头切；`delete` 删选中（连字幕声音一起） |
| 入点 / 出点 | 打点后「交给 AI」只改这一段（`range_ai`） |
| 吸附 / 磁铁 | `magnet` 开关；`snap` 吸附 |
| 标记 | `marker`；时间线上显示 |
| 字幕 | `subs` 一键把识别的台词铺成字幕；字幕可在时间线上直接改（`subs_edit`） |
| 变速 | 常规变速（滑块 + 数字 + 重置）与**曲线变速**（`speed_slider` 只作用于选中段） |
| 倒放 / 定格 | `reverse`、`freeze_here` + `freeze_dur` |
| 音量 | 片段音量 / 静音 / 全轨静音；整条**音量线**（关键点增删、淡入淡出秒数） |
| 轨道 | 显示 / 静音 / 锁定 / solo / 换轨（`track_hide/track_lock/track_solo`） |
| 图层 | 锁定 / 隐藏 / 复制 / 删除（`lock_layer/hide_layer/dup_layer/del_layer`） |
| 关键帧 | 画面关键帧（位置/缩放/旋转）在播放头打点，两个点之间自动过渡（=推镜头） |
| 录音 | 从播放头录，落到音频轨 |
| 缩放 | 缩放滑块 / ± / 适应 |

## 3. 参数面板（按对象换页签）

- 选中**视频片段**：画面 / 音频 / 变速 / 动画 / 调整
  - 画面：基础 / 抠像 / 蒙版
  - 变速：常规 / 曲线
  - 动画：入场 / 出场 / 组合（循环）
  - 调整：基础 / HSL / 曲线 / 色轮
- 选中**文字（花字）**：文本 / 动画
- 选中**贴纸**：贴纸 / 动画
- 选中**特效**：特效 / 动画
- 选中**转场**：名称 / 时长 / 应用到全部接缝 / 删除
- 选中**滤镜**：名称 / 强度 / 隐藏 / 删除
- 选中**贴人的图层**：重新跟踪 / 取消跟踪
- 选中 **AI 画的特效**：「让 AI 改这个」输入框 + 按钮

## 4. 图层数据模型（render.js 实证）

```
layer = {
  id, track: video|text|fx|matte, kind: huazi|namecard|card|sticker|effect|phone|draw|image|subs,
  start, end, x, y, scale, rotate, opacity, lane, hidden,
  blend, mask, anim{in,out}, tracking{pts[[t,x,y]],anchor}, fx{...},
  recipe{ text,font,size,fill,strokes[[c,w]],glow,shadow,ls,lh,align,curve,sub,lines,anim,full }
}
project = { layers[], camera[{type:push|shake, zoom, focus, start, end}], fps, w, h, transitions[] }
```

关键：**花字是数据不是视频**。所以改字号/换字/改时长都不重新出素材，撤销一步就回来。

## 5. AI 包装两条路（这是它的招牌）

| 模式 | 触发 | 行为 |
|---|---|---|
| 一比一复刻 | 参考视频卡片下「一比一复刻」 | 每个花字/图形/特效的**出现时刻对齐到同一句台词**、位置、大小、样子都照参考；没素材就整条重做画面 |
| 参考风格做 | 旁边「参考风格做」 | 只学字体/配色/节奏/动效，内容和位置按用户这条来 |

输入证据（`refpages.pyc` 自述）：
1. 参考视频 → 每页 2×3 六帧拼图 + 左上角秒数；
2. 逐句台词（本地 ASR）；
3. 「声音突然冲高」的时刻 = 音效点；
4. 美术参考 PDF/图片 → 一页页 JPG。
AI 读完写「复刻说明」（逐条清单），再按清单落图层。

## 6. 导出矩阵

格式：MP4 / 带透明通道 / HEVC / MOV / GIF / MP3 / WAV / PNG / SRT
分辨率：720p / 1080p / 4K；画质：高 / 中 / 低；范围：整条 / 入出点；
另有「AI 后台实况」：把 AI 剪这条片的过程导成快放视频（默认 4×，不消耗积分）。

导出链（`export.pyc` 自述）：原片拼好 → 镜头推拉/震屏 → 人后面的特效（先抠人再压上）→ 花字等图层 → 编码 → 音效按时间混入。
图层画面由**界面同一套 render.js** 在无头浏览器里画成透明图，所以预览=导出。

## 7. 本地能力与实物资产

- ASR：SenseVoice（自带 CPU）/ Whisper（有显卡时）；**逐字**时间戳；不联网不花 token
- 抠像：`u2net_human_seg.onnx` 176 MB（人 / 主体 / 纯色背景三种模式；可加白描边）
- 分离：sherpa-onnx + Spleeter 双轨（人声 / 伴奏）
- 跟踪：模板匹配 + 模板更新 + 平滑（花字贴人）
- 音效：391 个 mp3 内置库，可搜索、试听、替换
- 字体：`C:\AI\fonts`（花字排版直接读系统/内置字体）

## 8. 照搬清单（功能 → 我们怎么落 → 现状）

| # | 功能 | RefCut 落地方式 | 现状 |
|---|---|---|---|
| 1 | 图层模型（video/text/fx/matte + recipe） | 文档加 `layers[]`，前端 canvas 画 | 无（现在只有 clip） |
| 2 | 花字（描边/发光/阴影/字距/行高/弯曲/副标） | 照 recipe 字段实现 canvas 绘制 | 只有 HyperFrames 出 mp4 |
| 3 | 花字动效（pop/slide/boom/fade） | 参数+曲线，不渲素材 | 无 |
| 4 | 人后面的特效（behindPeople） | 抠人层 + z 序 | 抠像零 |
| 5 | 跟踪贴花字 | 已有 `track_box`，接到位移 | 有引擎无 UI |
| 6 | 参考视频拆解（拼图+台词+音效点） | 本地抽帧拼 2×3 + 现有 ASR | 无 |
| 7 | 一比一复刻 / 参考风格做 | 两个动作用同一个「风格卡」 | 无 |
| 8 | 转场预计算（每帧 A/B 状态） | trans 模块 | 无 |
| 9 | 曲线变速 | 数据 + 重采样 | 无（只有倍速） |
| 10 | 音量线（关键点 + 淡入淡出） | 数据 + ffmpeg 表达式 | 无 |
| 11 | 画面关键帧（推镜头） | 关键帧插值 | 无 |
| 12 | 元素登记表（218 组） | `guide-map` 式 JSON + 模糊匹配 | 无（选择器写死） |
| 13 | AI 后台实况回放 | 每步快照 + 合成快放 | 无（有多光标） |
| 14 | 导出透明通道 | VP9/PNG 序列 | 只有 h264 |
| 15 | 音效库（搜索/试听/替换） | 自建合法音效库 | 无 |

## 9. craft-anything 实际使用记录（已跑通，2026-11-28）

- clone 在 `C:\CLuda\_tools\craft-anything`（depth 1，Rust）；
- 工具链：本机只有 gnu ABI，缺 dlltool → 下 `w64devkit v2.11.0 x64` 并把 `bin` 加进 PATH；
  GCC 16 只带 `libgcc.a`，把 `libgcc.a` 复制成 `libgcc_eh.a` 后链接通过；
- `cargo build --release -p craft-anything-cli` 成功（6m11s），二进制 39,105,383 B；
- `doctor` healthy：MCP 自测 39 个工具、Ghidra 12.1.4、Java 21、Edge Chromium；
- **实跑**：`js-app-map --input-path C:\AI\public` →
  `docs/edigent-js-app-map.json`（1,130,465 B）：
  37 个源文件（coverage 37/45，partial）、67 个接口、0 IPC（本地 web 应用，非 Electron）。
  关键接口：`/api/export/vframe?job&id&t`（逐帧图层渲染）、`/api/export/job`、`/api/snap/job`、
  `/api/replay/meta`、`/api/track`、`/api/mediafx`、`/api/asr*`、`/api/sfx*`、`/api/fonts*`、
  `/api/projects/{id}/chat|assets|retranscribe`、`/api/state`、`/api/memory`、`/api/jobs`；
- 结论：导出是把同一套前端渲染函数按帧调用（vframe）——**预览 = 导出**在它这里是结构性事实，
  不是文案；这一条已经作为 RefCut 的设计约束写进交接文档。
- 用途定位不变：它的 320 个工具偏原生 / .NET / Java / APK / 固件；对我们真正有用的是
  「证据记录 + 建→查→改」的闭环，以及这次实测出来的「同一套渲染、逐帧导出」架构。

## 10. 边界（一句）

功能、交互、数据结构照做；它的源码文件、内置音效、字体、模板素材不直接拷进我们工程，
按同一功能重写（效果一致，资产自备）。
