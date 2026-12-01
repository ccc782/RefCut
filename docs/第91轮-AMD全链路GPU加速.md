# 第 91 轮 · AMD RX 7650 GRE 全链路 GPU 加速

日期：2026-11-30　机器：Windows / AMD Radeon RX 7650 GRE / 4095 MB / Python 3.12.10

本轮只做 GPU 化与真实验收，不做剪辑决策、不改 UI 结构、不动 Agent Runtime、不改工程格式。

---

## 一、结论

| 模块 | 结论 | 实际执行设备 | 真实证据 |
|---|---|---|---|
| 人脸检测（YuNet） | **已接入 DirectML** | `gpu:dml`（DmlExecutionProvider） | 203 帧 ×8 轮，GPU 3D 峰值 27.9%，进程显存 52 MB |
| 语音转写（Whisper medium） | **已接入 DirectCompute**，作为可选引擎 | `gpu:directcompute` | 300 秒音频 33.9 秒跑完（RTF 0.113），GPU 3D 峰值 94.6% |
| 语音转写（SenseVoice） | 保持 CPU | `cpu` | sherpa-onnx 2.0.3 的 provider 只支持 `cpu / cuda / coreml`，没有 dml |
| 视频编码 | h264_amf | `gpu:video codec engine` | 120 秒 1080p 6.44 秒编完，编码引擎峰值 99.8% |
| 视频解码 | 按件微基准，本轮仍选 CPU | `cpu` | 120 秒长样本 + 预热 + 4 轮交替：720p CPU 0.122s vs HW 0.433s |
| 人物跟踪 / 声纹 | 保持 CPU | `cpu` | OpenCV 5.0.0 无 CUDA 设备；没有可用的 DirectML 声纹模型 |
| 显存释放 | 任务结束归零 | — | whisper 退出后 `afterExitVRAM=0`，AMF 退出后 `0` |

一句话：**AMD 卡上能稳定跑的两条大路已经打通——DirectML 做视觉推理、DirectCompute 做 Whisper；编解码继续按实测选，不为了“GPU”两个字启用更慢的路径。**

---

## 二、环境审计（真实读数）

`python app/core/gpu.py --refresh` → `docs/verification/gpu91-status.json`

| 项 | 结果 |
|---|---|
| 显卡 | AMD Radeon RX 7650 GRE，AdapterRAM 4293918720（4095 MB） |
| 虚拟显示器 | GameViewer Virtual Display Adapter（已被 `gpu_name()` 排除） |
| onnxruntime | **1.24.4**，providers `DmlExecutionProvider / CPUExecutionProvider`，`get_device()=CPU-DML` |
| CTranslate2 | 4.8.5，`get_cuda_device_count()=0` |
| OpenCV | 5.0.0，`cv2.cuda.getCudaEnabledDeviceCount()=0` |
| sherpa-onnx | 2.0.3，`from_sense_voice(provider=...)` 文档合法值：`cpu, cuda, coreml` |
| FFmpeg | h264_amf 编码器实测可用；hwaccels 含 d3d11va / dxva2 |

说明：`onnxruntime-directml` 会替代同版本的 `onnxruntime` 包。安装后 SenseVoice 的 sherpa 加载、转写仍正常（本轮多次实跑）。

---

## 三、代码改动

| 文件 | 改动 |
|---|---|
| `app/core/gpu.py` | 新增 `onnx_available()` / `make_onnx_session()`（DML 优先、失败明确回退并记录）；新增 `process_memory_mb()`（按 pid 读 Windows `GPU Process Memory` 计数器，AMD 上唯一可读口径）；`record()` 支持 `vram_mb` 与 `gpuMemorySource` |
| `app/core/face.py` | 新增 YuNet 人脸检测：BGR 输入、640×640 letterbox、三段特征图解码、NMS；会话复用；按批写任务记录；CLI 可直接跑图片/帧目录 |
| `app/core/asr_gpu.py` | 新增 Whisper GPU 转写：ffmpeg → 16k 单声道 → `main.exe`（DirectCompute）→ SRT → 分段/逐字时间；解析 CLI 自报 VRAM / 耗时；支持取消 |
| `app/core/asr.py` | 新增 `whisper-gpu` 引擎与 `REFCUT_ASR_GPU=1` 开关；GPU 失败时显式选择报错、自动模式回退并写记录；保留 SenseVoice / faster-whisper 原路径 |
| `app/webapp.py` | `set_asr_engine` 接受 `whisper-gpu` |
| `app/web/index.html` | 转写引擎下拉新增「Whisper · AMD GPU」 |
| `requirements.txt` | Windows 增加 `onnxruntime-directml>=1.24` |
| `tools/_gpu91_dml.py` | 产品代码 CPU vs DML 基准 + 一致性对比 |
| `tools/_gpu91_whisper.py` | SenseVoice / Whisper small / medium 对照 + 300 秒长音频 |
| `tools/_gpu91_decode.py` | 解码基准重做（长样本、预热、交替顺序、中位数） |
| `tools/_gpu91_sample.ps1` | 按 pid（含子进程）采样 GPU 引擎利用率与专用显存，退出后再采一次证明释放 |

模型：`app/models/face/yunet.onnx`（232,589 B）。

---

## 四、模块验收

### 4.1 DirectML 人脸检测

命令：

```powershell
python tools\_gpu91_dml.py --provider cpu --repeat 2 --out out\gpu91_dml_cpu.json
python tools\_gpu91_dml.py --provider dml --repeat 8 --out out\gpu91_dml_dml.json
```

203 帧（飘柔短片 1fps / 640 宽），每帧都走「读图 → letterbox → 推理 → 解码 → NMS」：

| 指标 | CPU | DirectML | 对比 |
|---|---|---|---|
| 平均 | 5.54 ms | 4.48 ms | **1.24× 更快** |
| p50 | 5.59 ms | 4.39 ms | — |
| p95 | 6.35 ms | 5.15 ms | — |
| 吞吐 | 180.6 帧/秒 | 223.0 帧/秒 | — |
| 人脸总数 | 2/帧 | 2/帧 | 完全一致 |

一致性：203/203 帧人数相同，框坐标最大绝对差 **0.0**；与 OpenCV `FaceDetectorYN` 参考实现抽 30 帧对比，人数 30/30 一致。

GPU 活动（`out/gpu91_dml_dml.txt`）：

```
maxGpuUtil=27.9%   engine 3d: peak 27.9%
peakDedicatedVRAM=52MB   afterExitVRAM=0MB
```

CPU 对照组：`maxGpuUtil=0%`、`peakDedicatedVRAM=0MB`（12 次采样）。

### 4.2 Whisper · AMD GPU

关于「whisper.cpp Vulkan」：本机 Vulkan 本身可用（`vulkaninfo` 1.4.309，GPU0 = AMD RX 7650 GRE，`docs/verification/gpu91-vulkan.txt`），但没有 MSVC / cmake / ninja，从源码构建 Vulkan 后端不可行。改用 Const-me/Whisper 的预编译 DirectCompute 版本（同一目标：Whisper 权重跑在 Radeon 上）。Vulkan 路线见「未完成」。

命令：

```powershell
python tools\_gpu91_whisper.py --models small,medium --long 300
```

20 秒素材（`out/asr-clip.wav`）：

| 引擎 | 墙钟 | 推理 | 加载 | 显存 | 与 SenseVoice 相似度 |
|---|---|---|---|---|---|
| SenseVoice（CPU） | 1.94 s | — | — | — | 1.00（基线） |
| Whisper small（GPU） | 1.82 s | 0.78 s | 0.67 s | 869 MB | 0.729（“电竞”听成“那你”） |
| Whisper medium（GPU） | 4.06 s | 2.44 s | 1.22 s | 1462 MB | **0.875**，专有名词正确 |

medium 文本：`主要是主要是人家来了东东电竞发现东东电竞确实好…`（与 SenseVoice 基本一致）。

300 秒连续音频：

- 33.9 秒跑完，**RTF 0.113（约 8.8 倍实时）**，49 段，显存 1462 MB。
- 进程树 GPU 采样：`3d` 峰值 **94.6%**，`copy` 14.7%，专用显存峰值 2322.7 MB，退出后 **0 MB**。

结论：medium 达到可用质量；small 只保留作快速对照，不作为默认。4 GB 卡上 medium 必须单独跑（见 4.5）。

### 4.3 视频处理

**编码（AMF）**：1080p、120 秒、CQP 23，6.44 秒完成（约 18.6× 实时），`video codec engine` 峰值 **99.8%**，显存 34.3 MB，退出后归零。

```powershell
ffmpeg -y -stream_loop 11 -i out\gpu_probe\src1080.mp4 -t 120 -an ^
  -c:v h264_amf -quality speed -rc cqp -qp_i 23 -qp_p 23 -qp_b 23 out\gpu91_amf_long.mp4
```

**解码（重做基准）**：`tools/_gpu91_decode.py`

- 720p / 120 秒长样本（不是 20 秒短片），中间 20 秒窗口，先预热 3 秒，CPU / d3d11va 交替 4 轮取中位数：
  - CPU **0.122 s**，d3d11va **0.433 s**（硬件慢 3.5×）。
- 1080p / 10 秒，5 秒窗口：CPU **0.151 s**，d3d11va **0.307 s**（硬件慢 2×）。

结论没有变：`-hwaccel d3d11va` 默认会把帧回读到系统内存，本机管线里反而更慢，继续按实测走 CPU。尝试 `-hwaccel_output_format d3d11 + scale_d3d11` 时驱动报 `Could not create the texture (80070057)`，全 GPU 常驻帧链路在这台机器上不可用。

### 4.4 人物与声纹

- 人脸检测：已 GPU 化（4.1）。
- 人物跟踪：`track.py` 是模板匹配 + 平滑，跑在 OpenCV CPU 上；OpenCV 5.0.0 没有 CUDA，DirectML 也不能直接加速 `matchTemplate`，本轮不改。
- 声纹 / 性别：`gender.py` 是 F0 + MFCC + 聚类（numpy），没有 GPU 版本；sherpa 的 speaker embedding 也不接受 dml。没有为了“GPU”换模型。

### 4.5 显存管理（4 GB 硬约束）

| 任务 | 权重 / 进程显存 | 说明 |
|---|---|---|
| YuNet DML | 52 MB | 可与其它任务共存 |
| Whisper small | 869 MB | 可短时共存 |
| Whisper medium | 1462 MB（整棵进程树峰值 2322.7 MB） | **单独跑**：4 GB 下不再同时加载第二个大模型 |
| h264_amf | 34.3 MB | 可与 AI 任务共存 |

释放：whisper / AMF 进程退出后，`afterExitVRAM=0 MB`。`asr_gpu` 每次转写结束即退出子进程，不常驻显存。

---

## 五、未完成 / 限制

1. **whisper.cpp Vulkan 未构建**：本机无 MSVC / cmake / ninja。后续路线：装 VS Build Tools + Vulkan SDK + cmake，`-DGGML_VULKAN=ON`，再与本轮 DirectCompute 数据对比；未验证前不替换现有实现。
2. **SenseVoice / Paraformer 没有 AMD GPU 后端**：sherpa-onnx 2.0.3 只接受 cpu/cuda/coreml。除非上游支持 dml，否则保持 CPU。
3. **声纹 Embedding 未 GPU 化**：没有可用的 DirectML 声纹模型；不换模型、不伪造。
4. **OpenCV 跟踪 / 光流仍是 CPU**：OpenCV 无 CUDA，DirectML 不覆盖 `matchTemplate`。
5. **AMD 全局已用显存读不到**：`gpuMemoryUsed=-1`（nvidia-smi 口径不存在）；进程级峰值走 `GPU Process Memory` 计数器或后端自报，已标注 `gpuMemorySource`。
6. **解码全 GPU 帧链路不可用**：d3d11 纹理创建失败（`80070057`），只能回读，继续用 CPU 解码。
7. **打包**：`app/models/whisper` 尚未随安装包落地（当前开发目录在仓库根 `models/whisper`）。medium 1.46 GB，建议 small 随包、medium 首次按需下载；本轮未改打包脚本。

---

## 六、复现命令

```powershell
cd C:\CLuda\RefCut
$env:PYTHONIOENCODING='utf-8'

# 设备与策略
python app\core\gpu.py --refresh

# 人脸 CPU / DML + GPU 采样
powershell -NoProfile -File tools\_gpu91_sample.ps1 -Exe python `
  -ArgLine "tools\_gpu91_dml.py --provider dml --repeat 8 --out out\gpu91_dml_dml.json" -Label dml_dml
python tools\_gpu91_dml.py --compare out\gpu91_dml_cpu.json out\gpu91_dml_dml.json

# Whisper 三方对照 + 300 秒长音频
python tools\_gpu91_whisper.py --models small,medium --long 300

# 解码基准
python tools\_gpu91_decode.py --reps 4

# 产品路径
python -c "import sys;sys.path.insert(0,'app');from core import asr;print(asr.transcribe(r'out\asr-clip.wav','whisper-gpu')['text'])"
```

---

## 七、交付物

- 代码：本轮 commit（见 `git log`）
- 报告：本文件
- 证据：
  - `docs/verification/gpu91-status.json`
  - `docs/verification/gpu91_dml_cpu.txt` / `gpu91_dml_dml.txt` / `gpu91_dml_cpu.json` / `gpu91_dml_dml.json`
  - `docs/verification/gpu91-whisper.json` / `gpu91_whisper.txt`
  - `docs/verification/gpu91-vulkan.txt`
  - `docs/verification/gpu91-decode.json`
  - `docs/verification/gpu91_amf_long.txt`
  - `docs/verification/gpu91-tasks.jsonl`（任务记录样本）
- 脚本：`tools/_gpu91_dml.py`、`_gpu91_whisper.py`、`_gpu91_decode.py`、`_gpu91_sample.ps1`
