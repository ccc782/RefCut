# 第108轮 · 滤镜图与 PTS 证据

对象：第107轮 60 分钟工程 `p_3adad8f403a4`（16 段 V1、7 段 V2、14 条 T1，时长 323.133s）。

## 1. 修复前（旧图，640×360 探针）

文件：`probes/graph60-640-oldstyle.txt`

- 每个素材只开一条输入，`split=23` 分成 23 条分支。
- 先铺 `color=c=black ... [bg]`，再用 `overlay` 把 V1 拼接链叠上去。
- 叠层偏移用 `setpts=PTS+start/TB`：

```
setpts=PTS+0.000/TB
setpts=PTS+49.960/TB
setpts=PTS+139.760/TB
setpts=PTS+181.733/TB
setpts=PTS+272.133/TB
```

- 统计：10555 字符，`setpts=PTS+` 5 处，`[bg]` 2 处，`split=23` 2 处。

## 2. 修复后（正式 1080p 工程）

文件：`graphs/graph-60min-final.txt`

- 每个片段独立输入：`-ss <srcStart> -t <len> -i v60.mp4`，共 23 路视频 + 23 路音频。
- V1 从 0 铺满全片，直接作为底，不再生成 `[bg]`。
- 叠层偏移改成透明补帧：

```
tpad=start_duration=49.960:start_mode=add:color=black@0
tpad=start_duration=139.760:start_mode=add:color=black@0
tpad=start_duration=181.733:start_mode=add:color=black@0
tpad=start_duration=272.133:start_mode=add:color=black@0
```

- 统计：9466 字符，`setpts=PTS+` 0 处，`tpad=start_duration` 4 处，`[bg]` 0 处。

> 4 个 tpad 对应 7 段 V2 合并后的 4 个连续组（49.96、139.76、181.73、272.13）；0s 处因为 V1 已经是底，不需要补透明帧。

## 3. PTS 语义

旧图把整条叠层的 PTS 从 0 直接推到 start，overlay 的 framesync 为了等这条流的首帧，会把基础画面从 t=0 缓存到 start；start 越大缓存越大。

新图叠层仍从 PTS=0 开始，前面补 `start` 秒透明帧，真正画面自然落在 start；overlay 的每一路输入都从 0 开始，framesync 不需要等待远端首帧。

## 4. 输入参数证据

`graphs/inputs-60min-final.json` 是 23 路视频输入的 `-ss/-t` 列表；每条都按源区间 seek，不再把整条 6.8GB 素材从头解码。
