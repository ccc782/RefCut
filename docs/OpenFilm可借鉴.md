# OpenFilm 可借鉴清单

> 仓库：openfilm/openfilm
> 规模：3632 个文件；monorepo（apps/desktop + packages/openfilm + skills）
> 定位：开源 AI 视频智能体 + 编辑器

---

## 一、最值得抄的一条：工程文件就是一个 HTML

这是我看过的三个项目里**最聪明的设计**。

OpenFilm 的工程不是二进制，不是专有 JSON，而是 **`film.html`**：

```html
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=1920, height=1080">
<style>
  .card { object-fit: cover; border-radius: 24px; }
</style>
</head>
<body>
<section>
  <iframe src="title.html"></iframe>
  <img src="assets/logo.png#t=0,3" at="6" style="left: 1640px; top: 60px; width: 200px">
</section>
<section>
  <video src="assets/a.mp4#t=2,8" at="2" class="card" style="left: 160px; top: 90px; width: 1600px; height: 700px"></video>
</section>
<section>
  <audio src="assets/bed.mp3" volume="0.6"></audio>
</section>
</body>
</html>
```

### 为什么这个设计是对的

| 特性 | 好处 |
|---|---|
| 是 HTML | 浏览器能直接播，**不需要自己写渲染引擎** |
| 是文本 | AI 能读能写，不需要任何协议 |
| 是标准元素 | `<video>` `<img>` `<audio>` `<iframe>`，不用自定义 DSL |
| `<section>` 是轨道 | 语义天然对应时间线 |
| `#t=2,8` 是裁剪 | 复用媒体片段语法（Media Fragments） |
| `at="2"` 是起点 | 一个属性就是时间线位置 |
| `style` 是位置 | CSS 就是构图，不需要另发明坐标系统 |
| CSS 动画 | 动效直接写，不需要 After Effects |
| `overrides` | 人的手动改动写回同一个文件 |

**最关键的一句（原文）**：

> "The person edits it in Studio at any moment: **read it right before you change it,
> and change only what you mean to**."
>
> （人随时可能在 Studio 里改它：**改之前先读一遍，只改你想改的地方**。）

这就是并发编辑的解法——不是加锁，是**版本意识**。

---

## 二、页面即动效（Page as motion graphic）

这是第二个天才设计。一个花字/动效，就是一个 HTML 文件：

```html
<script type="module">
window.film = {
  frame(t) { /* 画出第 t 秒的整张画面 */ },
  duration: 6,
  ready: loadEverything(),
  width: 480, height: 320,
};
</script>
```

**唯一的规则（原文）**："the picture depends only on t"（画面只依赖 t）。

同样的 t 永远画出同样的画面——所以可以：
- 任意跳转预览
- 分段并行渲染
- 随时暂停继续

**这解决了我之前的死结**：花字动效不用 ffmpeg 拼，用 HTML/CSS 写，浏览器渲染。

---

## 三、其他几条值得学的

### 1. 字幕用 WebVTT，放在媒体旁边

> "The words of a sound or a video are a WebVTT beside it with the same name
> (`vo/1.wav` → `vo/1.vtt`)"

字幕不是数据库里的一条记录，是**和媒体文件放一起的一个 .vtt 文件**。换机器、备份、给别人，字幕跟着走。

### 2. 指哪里，说哪里（Pointing）

> "you point back, with links to film.html: `film.html#s3` a clip by its id,
> `film.html#t=12.5` a moment, `film.html#t=12,16` a stretch,
> `film.html#t=12.5&xywh=640,200,320,180` a part of the picture"

**AI 和用户沟通用的是 URL 片段**，不是自定义消息格式。用户点时间线上某个东西，AI 收到的是 `film.html#t=12,16`，一看就懂。

这个设计跟你要的"我右击时间戳选择引用"完全对上。

### 3. `look` —— AI 的自检工具

```
openfilm look            整片的接触表 + 声音 + 一致性检查
openfilm look 4.5        某一帧，原尺寸
openfilm look 3-6        一段
openfilm look --full     渲染后逐帧检查白闪、跳帧、静止、黑屏
openfilm look --loudness=-14   响度离交付标准差多少
```

**AI 改完自己看一遍**，这是它敢自动改的前提。

### 4. 媒体获取的优先级

```
1. 用户自己的素材（get my-media）
2. OpenFilm 免费库（CC0，离线）
3. 用户接的服务（按需付费）
```

"已经拍过、已经付过钱的，优先于新的。"

### 5. 不重新编码

> "Never cut, crop or re-encode media into new files; CSS crops."

裁剪靠 `#t=` 引用，画面裁剪靠 CSS `object-fit`。**原文件永远不动**。

---

## 四、三个项目对比

| | ChatCut | OpenMontage | OpenFilm |
|---|---|---|---|
| 界面 | 有，很完整 | 无 | 有 Studio |
| 工程格式 | 专有 | JSON 决策表 | **film.html** |
| 动效 | 自研 MG | Remotion | **HTML 页面** |
| AI 接入 | MCP 工具 | 技能库 | 技能 + 文件夹 |
| 开源 | ✗ | AGPL | ✓ |
| 学习价值 | 产品设计 | 流水线 | **工程格式** |

---

## 五、对 RefCut 的直接影响

### 现在就该改的

1. **工程格式改成 HTML** —— 这是最大的一步。`film.html` 比我们的 `state.json` 强太多：
   - 浏览器直接预览，不用自己写播放器
   - AI 读写零门槛
   - 用户能直接打开看
2. **动效用 HTML 页面** —— 花字、贴图、动效都是 `.html` 文件
3. **字幕用 .vtt 放媒体旁边**

### 保持我们的优势

- 我们有 ChatCut 式界面（他们也有，但我们更轻）
- 我们用本地 Agent 的订阅额度
- 我们针对中文场景优化

---

## 六、许可证

OpenFilm 是 **MIT/Apache 混合**（需要具体看 LICENSE 和 THIRD_PARTY_NOTICES.md）。

比 OpenMontage 的 AGPL 宽松得多，**可以更自由地借鉴代码**。

但仍然建议：学设计，代码自己写，避免法律风险。

---

## 七、一句话总结

**ChatCut 教会我"产品该长什么样"，OpenMontage 教会我"流水线该怎么编排"，OpenFilm 教会我"工程文件该怎么存"。**

三个合起来，就是我们要做的东西。
