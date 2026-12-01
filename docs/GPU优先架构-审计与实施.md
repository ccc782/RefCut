# RefCut GPU FIRST 架构：审计 + 实施 + 实测（第 90 轮）

范围：只做 GPU 能力层与调用接线。不改 UI，不改 Agent Runtime，不换模型，不新增必须安装的依赖。
未跑的项一律标 NOT RUN，不拿配置文件冒充 GPU 生效。

## 一、本机实测环境

| 项 | 实测值 |
|---|---|
| GPU | AMD Radeon RX 7650 GRE（另有一块 GameViewer 虚拟显示器，已从 gpuName 里排除） |
| 显存 | 4095 MB（WMI AdapterRAM 口径；AMD 无"已用显存"查询，记录里 gpuMemoryUsed=-1） |
| NVIDIA / nvidia-smi | 不存在 |
| ffmpeg hwaccels | cuda / vaapi / dxva2 / qsv / d3d11va / d3d12va / amf |
| 硬件编码器真跑测试 | h264_amf ✅；h264_nvenc ❌（build 里有，硬件没有）；h264_qsv ❌ |
| torch | 未安装 |
| ctranslate2 | 4.8.5，CUDA 设备 0 → faster-whisper 只能 CPU int8 |
| onnxruntime | 1.31.1，只有 Azure/CPU provider → sherpa-onnx 只能 CPU |
| OpenCV | 5.0.0，CUDA 设备 0 → matchTemplate 只能 CPU |

## 二、模块审计与改造结果

| 模块 | 位置 | 改造前 | 改造后 | 本机实际设备 |
|---|---|---|---|---|
| 全片 1fps 抽帧 | `core/frames.ensure_1fps` | 固定 CPU 解码 | `gpu.run_ffmpeg(kind=stream)`，按文件微基准选解码 | CPU（d3d11va 实测慢 1.6~2 倍） |
| 定点取帧 | `core/frames.grab` / `grab_range` | 固定 CPU | 同上（seek / stream 分开基准） | CPU |
| 素材缩略图/首帧/九宫格 | `core/media.thumb` / `frame_at` / `contact_sheet` | 固定 CPU | 走同一解码决策 | CPU |
| 场景切点 | `engine.scene_cuts` | 固定 CPU | 走同一解码决策 | CPU |
| 经典理解层拼图 | `understand.contact_sheet` / `_contact_sheet_slow` | 固定 CPU | 走同一解码决策 | CPU |
| 正式导出 | `core/render.render` | 写死 libx264 | `gpu.video_encode_args()`；high/standard 用 h264_amf，original 保持 x264；失败自动回退并记录 | GPU：h264_amf |
| 时间线导出 | `engine.render_timeline` | 写死 libx264 | 同上 + 失败回退 | GPU：h264_amf |
| 低清预览 | `core/render.preview` | libx264 | 同上（quality=standard） | GPU：h264_amf |
| 代理片 | `core/proxy.ensure` | libx264 ultrafast | 硬件编码（purpose=proxy），失败回退 | GPU：h264_amf |
| 动效页烘焙 | `core/motionrender.frames_to_video` | libx264 | 硬件编码 + 回退 | GPU：h264_amf |
| faster-whisper | `core/asr._model`、`understand.transcribe` | 写死 `cpu/int8` | `gpu.asr_device()`：ctranslate2 报 CUDA 设备就用 `cuda/float16`，否则 `cpu/int8` 并写原因；CUDA 加载失败自动回退并记录 | CPU（ct2 CUDA=0） |
| SenseVoice / Paraformer | `core/asr_sense._rec`、`asr_paraformer._rec` | 不传 provider | 按 onnxruntime provider 选 cuda/cpu；老版本不支持时回退并记录 | CPU（无 CUDA/DML provider） |
| 声纹聚类 | `core/understanding.cluster_speakers` | 无记录 | 记录实际设备与原因 | CPU（numpy 实现，本机无 torch） |
| 模板跟踪 | `core/track.track_box` | 无记录 | 记录 matchTemplate 设备；无 OpenCV CUDA 时明确写原因 | CPU |
| 多模态视觉理解 | Magpie 云端调用 | — | 不进本地 GPU 路径 | 云端 |
| Embedding / 向量检索 | 项目暂无本地实现 | — | 不新增 | — |

## 三、核心新模块 `app/core/gpu.py`

- `detect()`：WMI 取显卡、nvidia-smi 取显存、ctranslate2/torch/onnxruntime/opencv 各自报真实后端。
- `_test_encoder()`：每个硬件编码器真编 0.3 秒，结果缓存 7 天。**编译进去不等于能用**。
- `decode_decision(path, kind)`：对每个文件在中间取 3 秒，CPU 与 hwaccel 各跑一次，谁快用谁；结论按 `文件指纹+kind+hwaccel` 缓存。慢的一方写明 "硬件解码更慢（x.xx s vs CPU y.yy s）"。
- `run_ffmpeg(build, path, kind, task)`：解码前缀注入；硬件解码执行失败自动退回 CPU 并记录原因。
- `video_encode_args(crf, preset, quality, purpose)`：显式策略
  - `purpose=proxy` → 硬件编码（速度优先）
  - `quality=original` → libx264（质量优先；实测同 VMAF 硬件编码多约 40% 码率）
  - 其它 → 硬件编码；无可用硬件编码器时写清是哪一条测试失败
- 参数映射：AMF `-quality/-rc cqp/-qp_i|p|b`；NVENC `-preset p2..p6 -tune hq -rc vbr -cq -b:v 0`；QSV `-global_quality`；失败一律回退 libx264。
- `record()/record_encode()`：每任务一行 JSONL，字段 `taskName / requestedDevice / actualDevice / gpuName / gpuMemoryUsed / gpuMemoryTotal / executionTime / fallbackReason`（另有 codec、decodeMode、cpuSeconds、hwSeconds、outputBytes 等扩展字段）。
- `vram()` / `has_vram()`：NVIDIA 可读空闲显存；AMD/Intel 明确返回 unknown，不假装知道。
- `status()`：给自检和验收用的总览（`python -m core.gpu`）。

环境变量：`REFCUT_GPU=0`、`REFCUT_ENCODER=<codec>`、`REFCUT_DECODE=cpu|auto`、`REFCUT_GPU_LOG=<path>`。

## 四、实测数据（真实运行，命令与输出见 docs/verification/）

### 1. 编码：1080p / 20s / 无滤镜直编（同一素材、同一 crf）

| 档位 | h264_amf | libx264 | 提速 | 体积 |
|---|---|---|---|---|
| standard（crf20/veryfast） | 1.15 s | 1.63 s | 1.42x | 14138 KB vs 6717 KB |
| high（crf18/medium） | 1.17 s | 4.51 s | 3.85x | 18541 KB vs 10333 KB |

质量（VMAF，1080p 20s，`docs/verification/gpu-vmaf.txt`）：

| 编码 | 体积 | VMAF |
|---|---|---|
| x264 crf20 | 8287 KB | 97.23 |
| x264 crf23 | 5982 KB | 96.49 |
| AMF qp20 | 14153 KB | 97.48 |
| AMF qp24 | 8725 KB | 96.55 |

结论：同 VMAF 下 AMF 码率高约 40%。所以 `original` 档保留 x264，其余档用 AMF 换 3~4 倍导出速度；策略写死在 `pick_video_encoder()`，不是随缘。

### 2. 解码：CPU vs d3d11va（同文件中间 3 秒）

| 素材 | CPU | d3d11va | 决策 |
|---|---|---|---|
| 短片 720p | 0.097 s | 0.195 s | CPU |
| 长片 1080p | 0.135 s | 0.238 s | CPU |
| 一小时 720p | 0.128 s | 0.228 s | CPU |

原因：滤镜链在 CPU 上跑，硬件解码后还要把帧传回内存，1080p H.264 软解本来就快。
这段不是"没做 GPU"，是**按实测拒绝**；遇到 4K/HEVC 等软解吃力的素材，同一套代码会自动选硬件解码（本机没有这类素材，标 NOT RUN）。

### 3. 长视频连续处理

- 2134 秒 1080p：1fps 全片抽帧 2134 帧，28.6 s。
- 5295 秒（1 小时 28 分）720p：1fps 全片抽帧 5295 帧，32.65 s；3 秒区间逐帧 60 帧，0.24 s。

### 4. 真实导出（1280x720 / 20s 工程，V1 单轨 + 音频）

| 档位 | 编码 | 耗时 | 体积 |
|---|---|---|---|
| standard | h264_amf | 1.43 s | 8889 KB |
| standard | libx264 | 1.61 s | 4789 KB |
| high | h264_amf | 1.44 s | 11446 KB |
| high | libx264 | 3.03 s | 6267 KB |
| original | libx264（策略） | 4.87 s | 9258 KB |

### 5. 降级 / 关闭测试（`docs/verification/gpu-fallback.txt`）

| 场景 | 结果 |
|---|---|
| `REFCUT_ENCODER=h264_nvenc`（硬件不存在） | 首编失败 → 自动 libx264 重编成功；记录 `requestedDevice=gpu / actualDevice=cpu:libx264 / fallbackReason=硬件编码 h264_nvenc 失败…` |
| `REFCUT_GPU=0` | 全程 CPU；记录 `fallbackReason=REFCUT_GPU=0` |
| `REFCUT_DECODE=cpu` | 解码强制 CPU，记录写明 |
| 硬件解码执行失败 | `run_ffmpeg` 自动退回 CPU 并记录 stderr 摘要（代码路径覆盖，本机未触发） |

## 五、日志与查看方式

- 文件：`%LOCALAPPDATA%\RefCut\logs\gpu-tasks.jsonl`（超过 8MB 自动轮转一份）。
- 状态：`cd app; python -m core.gpu`（加 `--refresh` 重新测编码器，加 `--decode 文件` 看解码决策）。
- 自检：`python app/selftest_core.py` 新增 `[2b] GPU` 段，输出显卡、硬件编码器、导出策略、ASR 设备。

## 六、没做 / 限制（如实）

1. 本机无 NVIDIA，NVENC/NVDEC 只验证了"识别 → 测试失败 → 回退并记录"这条链，真实 NVENC 编码 **NOT RUN**。
2. AMD 读不到"已用显存"，`gpuMemoryUsed=-1`，只给总量 4095MB；不编数字。
3. onnxruntime 是 CPU 版：SenseVoice/Paraformer 上不了 GPU。要上需换 `onnxruntime-directml`（AMD）或 `onnxruntime-gpu`（NVIDIA），属于替换依赖，按本轮约束没动；`onnx_providers()` 已能识别并自动启用。
4. torch 未安装，声纹聚类没有 GPU 数值库可用；没有为了 GPU 化去新增 torch/cupy。
5. 多模态视觉理解走云端 Magpie，不在本地 GPU 路径。
6. 解码在 1080p H.264 上实测 GPU 更慢，所以本机走 CPU；4K/HEVC 的 GPU 解码收益 **NOT RUN**（无素材）。
7. `original` 档故意不用硬件编码，原因是同质量码率高约 40%；这是质量优先策略，不是漏接。
