# OpenMontage 可借鉴清单

> 仓库：OpenMontageInc/OpenMontage（AGPL-3.0）
> 规模：2285 个文件，165MB；13 条流水线、158 个技能文件、93 个 agent 技能
> 定位：**开源、代理式的视频制作系统**——把 AI 编程助手变成视频工作室

---

## 一、它和 ChatCut 的差别（这点很重要）

| | ChatCut | OpenMontage |
|---|---|---|
| 形态 | 商业编辑器 + 内建 Agent | **纯技能库**，寄生在你的 Agent 里 |
| 有没有界面 | 有，完整时间线编辑器 | **没有**，全靠 Agent 对话 |
| 产出 | 可编辑时间线 | **渲染好的成片 mp4** |
| 谁执行 | 自家后端 | 你的 Agent + 本地 ffmpeg/Remotion |
| 许可证 | 闭源 | AGPL-3.0，可改可学 |

**结论：OpenMontage 是"没有界面的 ChatCut"。** 它证明了我们要做的那条流水线是可行的，而且全部用开源工具实现。

---

## 二、最有价值的三样东西

### 1. 七阶段流水线（这个结构要抄）

每条流水线都是七个"导演"接力，每个导演只干一件事：

```
idea      → 想清楚要做什么
script    → 定稿脚本（口播流水线是从转录里提取，不是从零写）
scene_plan→ 分场景，定每个场景要什么
assets    → 生成素材（字幕、配乐、贴图）
edit      → **产出剪辑决策表 edit_decisions.json**
compose   → 按决策表渲染
publish   → 导出/发布
```

关键在 **edit 阶段**：它不渲染视频，只输出一份 **JSON 决策表**。

### 2. edit_decisions.json —— 这就是"时间线的数据形态"

```json
{
  "version": "1.0",
  "cuts": [
    {
      "id": "cut_1",
      "source": "raw_footage.mp4",
      "in_seconds": 42.3,
      "out_seconds": 48.1,
      "speed": 1.0,
      "layer": "primary",
      "transition_in": "cut",
      "reason": "笑点，放前面当钩子"
    }
  ],
  "overlays": [...]
}
```

**注意 `reason` 字段**：每一刀都要写为什么。这跟 ChatCut 那条"学目的不学时间戳"是同一个思想。

而且这个结构跟我们的 `timeline.clips` 几乎一样，只是它多了 `reason`、`transition_in`、`layer`、`speed`。

### 3. Executive Producer（总导演）

这是我觉得最聪明的设计：

> "You are the **Executive Producer (EP)**... You are the stateful brain;
> the directors are stateless workers."
>
> （你是总导演，是有状态的大脑；各个导演是无状态工人。）

EP 维护一份累积状态，在每个阶段之间做**质量门禁**：

```
EP_STATE:
  raw_footage_path / duration / resolution
  target_duration_seconds
  budget_total_usd / spent / remaining
  artifacts: { idea, script, scene_plan, assets, edit, compose, publish }
```

原文列了没有 EP 会出什么问题，每一条都戳中我们：

- 转录错误会静默传到下游所有阶段
- 字幕时间和说话对不上，没人发现
- 场景覆盖有空洞，成片里留着死气
- 最终渲染前没有音画同步校验
- 一个阶段错了，只能全部重跑

**这就是我们缺的"导演层"。**

---

## 三、可以直接用的工具（都只依赖 ffmpeg）

| 工具 | 干什么 | 我们要不要 |
|---|---|---|
| `silence_cutter` | 检测静音并剪掉（三种模式：remove / speed_up / mark） | **要**，口播必备 |
| `frame_sampler` | 抽帧，支持按间隔/数量/时间戳 | **要**，已有类似 |
| `audio_energy` | 用 ffmpeg ebur128 找音乐"好听的那段"的起点 | **要**，配乐必备 |
| `subtitle_gen` | 词级时间戳 → SRT/VTT/JSON | **要**，纯 Python |
| `scene_detect` | 场景检测 | 已有 |
| `visual_qa` | 渲染后自检画面 | **要** |
| `auto_reframe` | 自动重构图（横转竖） | 以后 |

`silence_cutter` 的参数很值得抄：

```python
{
  "mode": "remove",              # remove=硬跳切  speed_up=6倍速跳过（更不突兀）
  "silence_threshold_db": -35,
  "min_silence_duration": 0.5,
  "padding_seconds": 0.08,       # 防止切到字
}
```

**`speed_up` 这个模式我没想到**：长视频里把静音处 6 倍速快进，比硬切自然得多。短视频用 remove，长视频用 speed_up。

---

## 四、风格手册（playbook）

它有 6 个预置风格，每个是一个 YAML，定义了转场、节奏、字幕样式：

- `clean-professional` — 干净专业
- `flat-motion-graphics` — 扁平动效
- `premium-minimalist` — 高级极简
- `minimalist-diagram` — 极简图解
- `anime-ghibli` — 吉卜力动画

**这就是我们要的"参考视频风格"的数据形态**：把风格从视频里提出来，存成一个 YAML。

---

## 五、它没做的（我们的机会）

| OpenMontage 没有 | 我们有 / 要做 |
|---|---|
| 没有界面 | 我们要有 ChatCut 那样的界面 |
| 不接本地 Agent 的订阅额度 | 我们要（用 Codex/Claude Code） |
| 不产出可编辑时间线（直接出 mp4） | 我们要可编辑 |
| 没有多人协作 | 以后 |
| 不支持中文场景优化 | 我们要 |

**它验证了流水线，我们补上界面和可编辑性。** 这两个东西合起来，才是你要的产品。

---

## 六、要抄进 RefCut 的具体东西

### 立刻做

1. **edit_decisions.json 结构** —— 给每个 clip 加 `reason`、`transitionIn`、`layer`、`speed`
2. **silence_cutter** —— 三种模式，口播必备
3. **audio_energy** —— 配乐自动找起点
4. **七阶段流水线** —— idea → script → scene → assets → edit → compose → publish

### 下一步

5. **EP 状态机** —— 累积状态 + 每阶段质量门禁
6. **playbook YAML** —— 风格数据化
7. **visual_qa** —— 渲染后自检

---

## 七、许可证提醒

OpenMontage 是 **AGPL-3.0**。

- 可以读、可以学、可以改
- 但如果把它的代码合进我们的软件并**分发**，我们的软件也得开源（AGPL 传染性）
- **安全做法**：只学它的**思路和数据结构**，代码自己写。数据结构（JSON 字段）不受版权保护。

我们现在就是按这个做的：`workspace.py` 的 `mep.json` / `state.json` 是我们自己写的，只是借鉴了它的字段设计。
