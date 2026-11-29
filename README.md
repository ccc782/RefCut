# RefCut

本地优先的 AI 视频剪辑软件（Windows）。不是「给剪辑软件加一个 AI 按钮」，而是让
AI Agent 直接坐在时间线上干活：读素材、转台词、剪口播、排字幕、导出成片，全程在
本机跑，不上传素材。

## 它做什么

- **本地转录**：SenseVoice（CPU，自带）优先，装了显卡可切 faster-whisper；逐字带起止时间。
- **智能剪口播**：语气词、重复、失败重录、长停顿，先出候选，人工勾选再剪；句子里垫的空档额外用音频扫描补一遍（转录看不见这种空）。
- **字幕跟剪**：剪完按词级时间戳重排字幕，剪接点自动断行，不再把 12 个字塞进 2 秒。
- **AI Agent**：接本机 Codex / Claude Code（ACP），Agent 和界面改同一份工程，每次改动可撤销；也可以只用内置规则。
- **时间线**：主轨无隙链、波纹裁剪/删除、切分、链接、复制、变速、音量、标记、缩略图与波形。
- **导出**：mp4 渲染；工程可导出/导入剪映草稿，接着在剪映里改。
- **全本地**：转录、模型、转码、渲染都在本机；播放预览默认静音。

## 下载

安装包、免安装包、源码包和验收材料都放在 [Releases](https://github.com/ccc782/RefCut/releases)，
仓库里只放代码，不放二进制。

| 文件 | 说明 |
|---|---|
| [`RefCut-1.6.1-open-portable.zip`](https://github.com/ccc782/RefCut/releases/download/v1.6.1/RefCut-1.6.1-open-portable.zip) | 免安装完整包（约 812 MB），自带嵌入式 Python、依赖、模型、ffmpeg，解压双击 `RefCut.bat` 即用 |
| [`RefCut-1.6.1-source.zip`](https://github.com/ccc782/RefCut/releases/download/v1.6.1/RefCut-1.6.1-source.zip) | 源码快照 |
| [`RefCut-1.6.1-stage2-Agent.zip`](https://github.com/ccc782/RefCut/releases/download/v1.6.1/RefCut-1.6.1-stage2-Agent.zip) | 第二阶段（外部 Codex Agent 接管时间线）审计报告、diff、验收日志、可复跑脚本 |
| [`RefCut-1.6.1-stage1-acceptance.zip`](https://github.com/ccc782/RefCut/releases/download/v1.6.1/RefCut-1.6.1-stage1-acceptance.zip) | 多轨合成 / 转场 / 关键帧 / 字幕一致性验收产物 |
| [`RefCut-1.6.1-demo-pack.zip`](https://github.com/ccc782/RefCut/releases/download/v1.6.1/RefCut-1.6.1-demo-pack.zip) | 多轨演示工程与测试素材 |

## 从源码运行

需要 Windows 10/11、Python 3.11。

```bat
pip install -r requirements.txt
启动RefCut.bat
```

或者直接 `python app\main.py`。第一次转录会用到 `app\models` 下的本地模型；
模型和 ffmpeg 体积大，不放在仓库里，见下面「大文件」。

## 不用装 Python 的包

`dist\RefCut-<版本>-open\` 是自带 Windows 嵌入式 Python、依赖、模型和 ffmpeg 的
免安装目录，双击 `RefCut.bat` 即用。构建脚本：`build\make_open_release.py`。

## 目录

```
app/            程序本体
  web/          网页界面（原生 HTML/CSS/JS）
  core/         文档模型、渲染、转录、字幕、Agent、工程互导
  models/       本地模型（不进仓库）
  bin/          ffmpeg / ffprobe（不进仓库）
build/          打包脚本
```

## 大文件

GitHub 单文件限制 100 MB，模型和转码器不进 Git：

- `app/models/`：SenseVoice、faster-whisper
- `app/bin/`：ffmpeg.exe、ffprobe.exe

需要的话从 Release 附件下载，解压到对应目录即可。

## 开发

改界面看 `app/web/`，改行为看 `app/core/`，改工具/Agent 能力看
`app/toolcatalog.py` 与 `app/core/agent.py`。打包见 `build/` 下的脚本。

## 许可

MIT，见 `LICENSE`。
