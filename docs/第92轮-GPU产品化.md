# 第 92 轮 · GPU 能力产品化与人物分析加速

机器：Windows / AMD Radeon RX 7650 GRE / 4095MB / Python 3.12.10
基线：`36b2f9d`（第 91 轮）
原则：只把已经测通的能力接进产品路径；CPU 更快的保留 CPU，并留下实测数字。

---

## 一、P0 正式工作流接入

### 1. 素材导入即人脸抽样（`app/webapp.py::_add_assets`）

导入素材时抽 3 帧（1/6、1/2、5/6 处）跑 YuNet，结果写进素材：
`faceCount / faceUnique / faceSample / faceProvider`。失败只记 `faceError`，不阻塞导入。

| 项 | 实测 |
|---|---|
| 素材 | `dist/RefCut-验证包/素材/原片_飘柔直播切片.mp4`（203.27s，1280×720） |
| 设备 | `DmlExecutionProvider` → `gpu:dml` |
| 耗时 | 0.465–0.857s / 3 帧（含 ffmpeg 取帧） |
| 结果 | 6 个人脸框，峰值同框 2 人（左右座位各一） |
| 显存 | 进程专用 52MB（Windows 性能计数器，`gpuMemorySource=process`） |
| 任务行 | `docs/verification/gpu92-tasks.jsonl` 的 `asset.face` |

### 2. 长视频理解接入人脸（`app/core/understanding.py::_face_for_window`）

每个理解窗口复用已经落盘的 12 张 480px 缩略帧跑 YuNet，不额外解码视频。
人脸结果单独缓存 `windows/wNNNN.faces.json`（`f2`），不冲掉已经花过模型钱的理解缓存。

输出新增：

- 顶层 `faces`：provider / actualDevice / 每窗 detections / peakFaces / meanMs；
- `people[]` 每窗新增 `faceCount` 与 `faceTracks`（IoU 关联后的人脸轨迹）。

| 项 | 实测（7 个窗口 × 12 帧 = 84 帧） |
|---|---|
| 设备 | `gpu:dml`（DmlExecutionProvider） |
| 推理 | 2.54–2.82ms/帧，p95 2.76ms，总推理 0.21s |
| 结果 | 168 个检出，7/7 窗有人，峰值同框 2 人 |
| 整次 analyze | 5.6s（含声纹/扫描）；人脸缓存命中后 3.1s |
| 任务行 | `understand.face`，frames=84，faces=168，VRAM 52MB |

### 3. 转写产品路径

| 路径 | 结果 |
|---|---|
| UI「听台词」`Bridge.transcribe` | 203.27s 素材 → whisper small，`cached=false`，8.68s，926MB，37 段 |
| Agent `toolcatalog.transcribe` | 同素材 → whisper medium，136 段，24.6s，1462MB |
| 默认 | `AsrModel.txt` 缺失时仍是 `auto`（SenseVoice）；显式选 `whisper-gpu` 才走 GPU |

### 4. 导出

`render.render()` 产品路径 → `gpu.video_encode_args()` → `h264_amf`：
20s / 960×540 导出 0.65s，8.18MB，任务行 `render.export`。

### 5. 回退

| 场景 | 结果 |
|---|---|
| 显式 `whisper-gpu`，模型缺失 | 直接报错（避免静默降级） |
| `REFCUT_ASR_GPU=1` + `auto`，模型缺失 | 自动回退 SenseVoice，并写 `fallbackReason="缺少模型 ggml-medium.bin"` |
| 进程被外部杀掉 | 3.4s 内返回错误，不再自动重跑整条素材；随后重跑正常 |

---

## 二、P1 人物跟踪

`track.py` 仍是模板匹配 + 平滑；新增 `link_boxes()`（IoU 贪心关联）用于人脸跨帧串联，
产物是 `people[].faceTracks`，不替换现有跟踪算法。

OpenCV 5.0.0 有 OpenCL（gfx1102），没有 CUDA。对真实 ROI 做 8 次微基准：

| 路径 | 单次耗时 |
|---|---|
| CPU `matchTemplate` | 1.40ms |
| OpenCL `UMat` | 2.72ms（首次初始化还要 4.4s） |

结论：**跟踪保留 CPU**。`REFCUT_TRACK_OCL=1` 可强制复测；默认写入任务行说明原因。

---

## 三、P2 声纹

`voice_features`（F0 + MFCC）+ 聚类全在 numpy：

| 项 | 实测 |
|---|---|
| 203.27s 素材特征 | 0.484s |
| 聚类 | 0.016s，2 簇，silhouette 0.216 |
| 1 小时外推 | ≈ 8.6s |
| 后端 | sherpa-onnx 2.0.3 只认 cpu/cuda，无 DirectML；本机无 torch/cupy |

结论：**保留 CPU**。任务行新增 `audioSeconds` 与 `realtimeFactor`，原因写明，不伪造 GPU。

---

## 四、P3 模型管理

`app/core/models.py` 目录新增：

| id | 位置 | 大小 | SHA256 |
|---|---|---|---|
| `whisper-gpu-small`（随包） | `app/models/whisper/ggml-small.bin` | 487,601,967 B | `1be3a9b2…a987b` |
| `whisper-gpu-medium`（按需） | `%LOCALAPPDATA%/RefCut/models/whisper/ggml-medium.bin` | 1,533,763,059 B | `6c14d5ad…6208` |

- 下载沿用 Range 断点续传；下载完与已装文件都做 SHA256 校验，坏了改名 `.bad` 不拿去推理。
- 已装时 `ensure()` 返回 `downloaded=0`，不重复下载。
- UI 选择 `whisper-gpu` 时自动补 small，再补 medium。
- 4GB 显存：medium 实测权重 1462MB，单独子进程执行，结束即释放（见 P4）。

打包：`build/refcut.spec` 新增 `app/models` 与 `app/bin/whisper`，
`app/bin/whisper` 里除 `main.exe` 还必须带 `Whisper.dll`（只拷 exe 会
`0xC0000135` 直接退出，已修）。small 随安装包，medium 仍走用户目录按需下载。

---

## 五、P4 长视频与稳定性

> 本机没有 30/60 分钟原始素材，长音频由 20 秒真实片段循环合成，时长与码率真实；
> 这一点在验收时如实标注，不用它冒充“真实 1 小时直播”。

| 测试 | 结果 |
|---|---|
| 30 分钟 whisper medium | 188.0s 推理 / 1800s 音频 = RTF **0.1044**；总 197.6s；1462MB |
| 60 分钟 whisper medium | 376.2s / 3600s = RTF **0.1045**；总 392.9s；1462MB；503 段 |
| 连续 3 次短转写 | 6.24 / 5.70 / 5.71s；每次前后进程显存 0MB；无 `main.exe` 残留 |
| 取消（60 分钟，12s 后） | 12.4s 返回 `cancelled=true`；无残留；随后短转写正常 |
| GPU 进程异常退出（taskkill） | 3.4s 返回错误，不重复计算；随后短转写正常 |
| AMF 导出 + whisper 同时跑 | 导出 60s 素材 2.3s 成功；whisper 30 分钟同时完成（203.3s） |
| 30 分钟视频人脸连续扫描 | 300 帧（1 帧/6s），598 脸，5.91 帧/s（含取帧），推理 3.52ms/帧，VRAM 52MB |

未验证项：

- 真实 1 小时直播素材的理解全流程（会消耗大量视觉模型调用，本轮只验证了 203s 真实素材 + 30 分钟人脸/ASR）；
- 显存不足触发：AMD 无法读全局已用显存，4GB 下没有安全手段人为压满，代码走 `has_vram()` 未知即放行；
- `-gpu` 参数不被接受时的自动重试：本机 Const-me CLI 正常，无法构造该错误。

---

## 六、顺带修复

- `analyze(deep=False)` 以前会把上一轮逐秒复核的修正冲掉（e15 从「互怼/调侃」退回「嘲讽/不满」）。
  现在 deep=False 只复用缓存、不花新调用，e15 恢复为 `互怼 / 调侃 / 夸张吐槽、带笑互呛`。
- 人物关联的 `faceTracks` 最初恒为空（`link_boxes` 收 `boxes`，调用方传 `faces`），已修并升缓存版本 `f2`。

---

## 七、文件

- `app/core/face.py`：`probe_media()`（素材抽样 + 任务行）
- `app/core/understanding.py`：`_face_for_window()`、结果 `faces`/`faceTracks`、deep 缓存复用、声纹记录
- `app/core/track.py`：`link_boxes()`、OpenCL 可选微基准（默认关）
- `app/core/models.py`：whisper 目录项、SHA256 校验、随包复制
- `app/core/asr.py`：显式 GPU 才下载模型、4GB 降级、auto 回退
- `app/core/asr_gpu.py`：用户模型目录、异常退出不盲目重跑
- `app/webapp.py`：导入素材即人脸抽样
- `app/web/app.js`：选择 whisper-gpu 时补模型
- `build/refcut.spec`：模型目录、whisper CLI（含 DLL）进包

证据：`docs/verification/gpu92-*.jsonl`
