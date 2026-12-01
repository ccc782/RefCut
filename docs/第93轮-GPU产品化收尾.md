# 第 93 轮 · AMD GPU 产品化收尾与全链路验收

实机：Windows / AMD Radeon RX 7650 GRE / 4095 MB / Python 3.12.10
基线 commit：`2ace095`（第 92 轮）
本轮范围：ASR 默认策略、模型完整性、4GB 显存安全、全工作流覆盖率、真实长视频、P2 后端复核。
未动：UI 结构、Agent Runtime、`.refcut` 工程格式、剪辑决策。

---

## 0. 结论

1. `auto` 引擎不再默认 SenseVoice。AMD + DirectCompute 可用、ggml 权重校验通过、4GB 预算放得下时，默认走 **Whisper medium GPU**，否则 small，再否则回退原引擎。用户手写的引擎偏好不被覆盖。
2. 已安装模型也会校验，但用 `size + mtime_ns` 指纹缓存 SHA256 结果；1.5 GB 权重不是每次转写都重算。坏文件先隔离再修。
3. 显存"读不到"不再当成"无限可用"：AMD 无全局显存接口，只能读进程专用占用，状态显式记为 `unknown`，全部大模型走单模型串行槽，等待时长、前后占用、峰值都落盘。
4. 真实长视频 20 / 30 / 60 分钟全部跑通，medium 稳定在 1462 MB 常驻、2323 MB 峰值，缓存命中 1.5 s。
5. 剩余未做：场景检测 GPU 化、音频处理链路、声学级词时间戳、全局显存读数（AMD 平台无接口）。

---

## 1. P0-1 · ASR 默认执行策略

### 1.1 改动

`app/core/asr.py`

| 新增 | 作用 |
|---|---|
| `auto_gpu_plan()` | `auto` 的真实决策：medium（校验通过 + 需要 2300 MB ≤ 3000 MB 单模型预算）→ small（1100 MB）→ `None`（回退原引擎） |
| `transcribe()` auto 分支 | 只有在 `size == "auto"` 且用户没有显式选 GPU 时才介入；`AsrModel.txt` 写成 `sensevoice` / `paraformer` / `whisper-gpu` 时 `size` 不是 `auto`，分支不执行 |
| `asr.decide` 任务行 | 记录 `engine / modelSize / userExplicit / verify / vramState / vramUnknown` |
| 缓存键 | `whisper-gpu-{size}-{bytes}_{mtime_ns}_gpu`，引擎、模型版本、GPU 后端都进键 |
| 模型前置校验 | 转写前 `verify_cached()`；失败则隔离；非显式选择直接回退，显式选择才允许重下 |

`REFCUT_ASR_AUTO_GPU=0` 可整体关掉这条策略。

### 1.2 策略实测（`policy_test.json`）

| 场景 | 实际结果 |
|---|---|
| 默认 auto | `whisper-gpu` / `medium` / `cached=True` |
| `AsrModel.txt = sensevoice` | `sensevoice`（用户偏好未被覆盖） |
| `REFCUT_ASR_AUTO_GPU=0` | `sensevoice` |
| medium `ensure()` | 0.0 s，`sha256Checked=false`（命中指纹缓存） |
| medium `verify_cached()` | 0.0002 s |
| small 首次 `ensure()` | `sha256Checked=true`（真算了一遍） |

### 1.3 中文语音对照（真实对话切片，245.6 s，刘旭东直播庭审段）

素材：`clip_talk_4min.mp4`。三引擎同一文件、同一机器、连续重跑，证据：
`asr_compare.json` + `asr_sensevoice_cpu.json` + `asr_whisper_small_gpu.json` + `asr_whisper_medium_gpu.json`。

| 引擎 | 耗时 | RTF | 段数 | 字数 | 热词总数 | 与 SenseVoice 字符一致率 | 峰值显存 |
|---|---|---|---|---|---|---|---|
| SenseVoice CPU | 8.64 s | — | 26 | 1881 | 66 | 基线 | — |
| Whisper small GPU | 17.87 s | 0.0728 | 166 | 1711 | 64 | 0.7918 | 963 MB |
| Whisper medium GPU | 43.10 s | 0.1755 | 26 | 1697 | 70 | 0.8206 | 2323 MB |

专有名词（同一热词表）：

| 热词 | SenseVoice | small | medium |
|---|---|---|---|
| 飘柔 | 1 | **0** | **5** |
| 刘旭东 | 2 | **0** | **3** |
| 打手 | 14 | 12 | 14 |
| 剧本 | 32 | 33 | 32 |

判断：

- **人名/店名**：small 直接把 `飘柔`、`刘旭东` 全丢了；medium 反而比 SenseVoice 多命中（5 / 3），说明 medium 在这类直播专有名词上确实更强。
- **断句**：small 碎成 166 段（2~8 s），medium 与 SenseVoice 同为 26 段，但 medium 段落跨度 8~25 s，粒度偏粗。
- **速度**：SenseVoice 快约 5 倍。CPU 快就是快，不粉饰。
- **为什么要换默认**：见 1.4 的真实失败样本。

### 1.4 强 BGM 场景下 SenseVoice 退化（新证据）

素材：`clip_4min.mp4`（游戏画面 + 背景音乐），证据 `asr_sensevoice_game_bgm.json`：

```
ok=true  wall=7.795s  segments=74  chars=121  dotOnlySegments=64
text ≈ "。。。。。。。。。。。。。。。。。。。。。。。不看。。。。。。。。。最后一个人呢。没事吗？……"
```

74 段里 64 段只有标点，4 分钟只出 121 个字。这类素材上 SenseVoice 不可用，Whisper 的中文鲁棒性明显更好。

### 1.5 结论

默认 = **质量优先 medium**，代价是 5 倍耗时，并在任务记录里写清引擎与模型；用户可随时改回 SenseVoice 或关掉自动策略。
字幕级词时间戳不是本轮内容，medium 段落粒度偏粗的问题列入未完成项（见 §8）。

---

## 2. P0-2 · 模型完整性校验

`app/core/models.py`

| 新增 | 作用 |
|---|---|
| `_fingerprint(m)` | `size + mtime_ns` 作为文件身份 |
| `verify_cached(mid)` | 指纹命中直接用缓存结果，常数时间；大小或 mtime 变化立刻重算 |
| `_quarantine(mid, v)` | 坏文件改名 `.bad-<时间戳>` 隔离，并清掉校验缓存；绝不拿坏权重推理 |
| `ensure()` 改造 | 已安装也校验；失败先隔离、再尝试仓库根同版权重修复；仍失败返回明确错误 |

缓存位置：`%LOCALAPPDATA%\RefCut\models\.verify\<modelId>.json`。

### 2.1 九项测试（`models_test.json`，全部 PASS）

| # | 场景 | 结果 |
|---|---|---|
| 1 | 正常安装 | PASS |
| 2 | 已安装再次 `ensure`，不重算 SHA（sha 调用 0 次） | PASS |
| 3 | 文件缺失后补齐 | PASS |
| 4 | 文件截断 → 识别 + 隔离 + 重下 | PASS |
| 5 | 同大小替换 → 被 SHA256 识破 | PASS |
| 6 | 替换后修复 | PASS |
| 7 | 下载中断保留 `.part` | PASS |
| 8 | 断点续传 + 完成后校验 | PASS |
| 9 | mtime 变化触发重算 | PASS |

第 5 项是本轮最关键的回归：只比文件大小会被"同大小替换"骗过去，指纹只解决"要不要重算"，判定仍然靠 SHA256。

---

## 3. P0-3 · 4GB 显存管理

`app/core/gpu.py`

| 新增 | 作用 |
|---|---|
| `vram()` 重构 | 拆成全局 / 本进程 / 后端三份口径；AMD 返回 `state=unknown, usedMB=-1, freeMB=-1, source=process-counter`，绝不返回 0 冒充"空闲" |
| `vram_plan(need, task, budget)` | `known` 比较空闲；`unknown` 时按单模型预算判定，超预算返回 `over-budget` |
| `heavy_slot()` | 大模型互斥槽：等待时长、前后占用、峰值、`vramUnknown` 全部落盘；YuNet / AMF 这种小任务不进槽 |
| `process_tree_kill()` | `taskkill /T /F` + `pid_alive` 复核，确认整棵进程树结束 |
| `record()` | AMD 上 `gpuMemorySource` 优先记 `process`，读不到记 `unreadable` |

### 3.1 安全实测（`vram_test.json`）

| 场景 | 结果 |
|---|---|
| 显存未知 | `state=unknown`、`usedMB=-1`，原因写明"AMD/Intel 无全局已用显存接口"，仍按串行执行 |
| 两个大任务并发 | 第二个在 `gpu.queue_wait` 等了 7.97 s 才进槽（任务记录可查） |
| 任务取消 | 取消前 1 个 `main.exe` → 取消后 0 残留，进程显存回落到 0 |
| 外部强杀 whisper | 返回 `rc=1` 错误、进入 180 s 冷却，冷却期内不再拉起 |

`asr_gpu.py` 的失败冷却、超时（600 s + 2×音频时长）、显存采样线程、`process_tree_kill` 都是这一节的落点；
GPU 失败不会重跑整条素材，只回退一次并记录原因。

---

## 4. P1 · 全工作流 GPU 覆盖率

方法：真实跑一遍「导入 → 识别人脸 → 转写 → 合成计划 → 预览 → 导出」，从 `gpu-tasks.jsonl` 里按任务名归并。
证据：`coverage_audit.json`（16 行原始记录 / 9 个产品任务 + 3 个汇总任务）。

| 任务 | requestedDevice | actualDevice | 显存 | 耗时 | 说明 |
|---|---|---|---|---|---|
| media.probe | auto | cpu:ffprobe | — | 0.001 s | 元数据探测无 GPU 实现 |
| media.thumb | auto | cpu:ffmpeg | — | 0.052 s | 该文件硬件解码更慢，按实测走 CPU |
| frames.grab | auto | cpu | 52 MB | 0.455 s/3 帧 | 同上，`fallbackReason` 写了 0.31 s vs 0.19 s |
| face.model | auto | gpu:dml | 8 MB | 0.199 s | YuNet + DML 加载 |
| asset.face | auto | gpu:dml | 52 MB | 5.136 s | 导入即人脸检测 |
| asr.decide | auto | gpu:directcompute | — | 0.0 s | 策略决策行 |
| gpu.heavy_slot | auto | gpu | 2323 MB | 43.1 s | 串行槽 + 峰值 |
| asr.whisper-gpu | gpu:directcompute | gpu:directcompute | 1462 MB | 43.5 s | medium |
| asr.gender | auto | cpu:numpy | — | 1.222 s | F0 + MFCC，无可靠 AMD 后端 |
| timeline.compose_plan | auto | cpu:compose | — | 0.001 s | 合成计划是纯逻辑 |
| timeline.preview | auto | cpu:compose | — | 0.0 s | 浏览器侧渲染，不冒充 GPU |
| render.export | auto | gpu:h264_amf | — | 1.357 s | AMF，记录里写明"实测编码速度约 3 倍" |

混合执行按真实边界拆行：`understand.*` 里人脸走 DML、声纹走 CPU，各自一行，不因为父流程用了 GPU 就整段标 GPU。

未覆盖：场景检测（`engine.scene_cuts` 只有 CPU 行）、音频处理/配乐链路（本轮未跑，见 §8）。

---

## 5. P1 · 真实长视频验收

素材是真实直播 **stream-copy** 切片，不是循环拼接的短音频：

| 素材 | 来源 | 时长 |
|---|---|---|
| v20.mp4 | `D:\下载\刘旭东外网颜粉\...` | 1200 s |
| v30.mp4 | 同上，接续片段 | 1800 s |
| v60.mp4 | `D:\BaiduNetdiskDownload\3.水浒打手造谣东哥剧本.mp4` | 3600 s |

| 素材 | 转写耗时 | RTF | 段数 | 峰值显存 | 缓存命中 | 第二次全量耗时 | 人脸抽样 |
|---|---|---|---|---|---|---|---|
| 20 min | 208.91 s | 0.1741 | 144 | 2323 MB | 是 | 1.517 s | 40 帧 / 76 脸 / 峰值 3 人 / 69.2 s |
| 30 min | 335.22 s | 0.1862 | 219 | 2323 MB | 是 | 1.520 s | 60 帧 / 116 脸 / 峰值 3 人 / 103.1 s |
| 60 min | 373.74 s | 0.1038 | 640 | 2323 MB | 是 | 1.506 s | 120 帧 / 324 脸 / 峰值 6 人 / 209.1 s |

三条全部 `h264_amf` / medium / `gpu:directcompute`，`vramMB=1462`、`vramPeak=2323`，无回退。
60 分钟 RTF 反而更低，原因是该素材静音段更多；不做美化，按实测报。

并发：`concurrent_test.json` —— Whisper medium GPU 49.39 s 与 AMF 导出（960×540，20 s 素材）2.247 s 同时进行，输出 8.2 MB，两者都成功，无互相拖挂。

素材限制：本机没有"同一人连续 60 分钟纯对话"的原始源，v60 是另一场直播。**60 分钟这一项算部分完成**（长时资源行为已验证，内容连续性未覆盖）。

---

## 6. P2 · 剩余后端复核（只有实测更快才迁移）

| 模块 | 实测 | 结论 |
|---|---|---|
| 视频解码（v60） | d3d11va stream 0.300 s vs CPU 0.433 s；seek 0.205 s vs 0.242 s | 保留硬件解码 |
| 4 分钟素材解码 | 硬件 0.31 s vs CPU 0.19 s | 按文件微基准回落 CPU，产品里本就是逐文件决策 |
| 人物跟踪（5 s / 10 fps / 51 帧） | CPU 3.639 s vs OpenCL 4.685 s | 保留 CPU，`REFCUT_TRACK_OCL=1` 留复测开关 |
| 声纹特征 | F0 + MFCC，sherpa/onnx 无 DML 路径 | 保留 CPU，记录 `fallbackReason` |
| OpenCV | 5.0.0，`cudaDevices=0` | matchTemplate 无 DML 后端，不硬上 |
| FFmpeg | hwaccel 含 d3d11va / amf / qsv / vaapi；可用硬件编码器仅 `h264_amf` | 维持现状 |

> 说明：`p2_backend.json` 第一次产出时脚本读错了返回键（`frames` → 实际是 `points`），显示 0 帧。
> 已修正脚本并重跑，上表是 51 帧有效对照。

---

## 7. 六态标注（哪些真的在产品里）

| 能力 | 状态 |
|---|---|
| ASR auto 优先 Whisper GPU | 产品已接入 + 已验证 GPU 实际执行 |
| 模型完整性（指纹缓存 / 隔离 / 断点续传） | 产品已接入 + 测试脚本九项验证 |
| 4GB 显存串行槽 / 进程树回收 | 产品已接入 + 实测（取消、强杀、排队） |
| 人脸检测 DirectML | 产品已接入 + 已验证 GPU 实际执行 |
| Whisper DirectCompute | 产品已接入 + 已验证 GPU 实际执行 |
| AMF 导出 | 产品已接入 + 已验证 GPU 实际执行 |
| 硬件解码 | 产品已接入，逐文件基准决定；4 分钟素材回 CPU |
| 声纹 / 性别 | CPU 回退，已记录原因 |
| 预览合成 | CPU（浏览器侧），不计 GPU |
| 场景检测 | 仅检测/记录，未 GPU 化 |
| 音频处理链路 | 本轮未验证 |
| 全局显存读数 | 平台无接口，仅进程口径（`unknown`） |
| 长视频 60 分钟 | 部分完成（资源行为已验，内容连续性未验） |

---

## 8. 未完成与风险

1. **字幕级词时间戳**：`asr_gpu` 的词时间是按字符在段落内均分（`_pseudo_words`），medium 段落跨度 8~25 s，字幕同步会偏。需要声学对齐（如 forced alignment）才能进剪辑决策阶段。
2. **场景检测**：只有 CPU 的 `engine.scene_cuts` 行，未接 GPU，也未做 AMD 后端评估。
3. **音频处理**（配乐/音效/降噪）：本轮未跑，无证据。
4. **AMD 全局显存**：驱动不提供接口，只能读进程专用占用；跨进程抢占判断不了，靠串行槽规避。
5. **60 分钟同一人连续对话**：本机无原始素材，未覆盖。
6. **Whisper medium 速度**：比 SenseVoice 慢约 5 倍，是质量换速度的显式取舍；长视频 60 分钟仍需 6 分钟转写。

---

## 9. 证据索引（`docs/verification/round93/`）

| 文件 | 内容 |
|---|---|
| `asr_compare.json` / `asr_*_cpu.json` / `asr_whisper_*_gpu.json` | 三引擎中文对照（含全量分段） |
| `asr_sensevoice_game_bgm.json` | 强 BGM 场景 SenseVoice 退化样本 |
| `policy_test.json` | auto 策略 / 用户偏好 / 开关 |
| `models_test.json` | 模型完整性九项 |
| `vram_test.json` | 显存未知 / 取消 / 强杀 |
| `longrun_20min|30min|60min.json` + `.jsonl` | 长视频转写 + 人脸 |
| `concurrent_test.json` | GPU 转写 + AMF 导出并发 |
| `coverage_audit.json` | 产品工作流逐任务设备 |
| `understanding_cache.json` | 理解层缓存（首次 109.75 s → 11.03 s） |
| `p2_backend.json` | 解码 / 跟踪 / OpenCV 复核 |
| `gpu93-tasks.jsonl` | 本轮全部 GPU 任务行（原始 JSONL） |
| `git93-diff.patch` | 第 92 轮基线到本轮的完整 Diff |

脚本：`scripts/round93/*.py`（`bench_asr` `test_models` `test_vram` `longrun` `test_concurrent` `audit_coverage` `test_understanding_cache` `test_p2` `test_policy`）。

---

## 10. 复现

```powershell
cd C:\CLuda\RefCut
$env:PYTHONIOENCODING='utf-8'

python scripts\round93\test_policy.py
python scripts\round93\test_models.py
python scripts\round93\test_vram.py
python scripts\round93\bench_asr.py --clip C:\RefCutTest\clip_talk_4min.mp4 --out docs\verification\round93
python scripts\round93\longrun.py --video C:\RefCutTest\v20.mp4 --name 20min
python scripts\round93\audit_coverage.py
python scripts\round93\test_p2.py
```

任务记录：`%LOCALAPPDATA%\RefCut\logs\gpu-tasks.jsonl`（`REFCUT_GPU_LOG` 可改）。
