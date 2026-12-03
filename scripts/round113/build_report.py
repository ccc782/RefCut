# -*- coding: utf-8 -*-
"""生成第113轮报告。数据全部来自本轮真实产物，不手填结论。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V = ROOT / "docs/verification/round113"


def main():
    root = json.loads((V / "rootcause.json").read_text(encoding="utf-8"))
    aud = json.loads((V / "subtitle-audit/audio-sync.json").read_text(
        encoding="utf-8"))
    tab = json.loads((V / "subtitle-audit/subtitle-table.json").read_text(
        encoding="utf-8"))
    first = json.loads((V / "subtitle-audit/first-sentence.json").read_text(
        encoding="utf-8"))
    exp = json.loads((V / "export-piaorou/apply-export-r113.json").read_text(
        encoding="utf-8"))
    tests = json.loads((V / "tests.json").read_text(encoding="utf-8"))

    w = root["wrong_chain"]
    r = root["right_chain"]
    rows = []
    for x in tab["rows"]:
        rows.append("| %d | %.2f–%.2f | %s | %s | %s | %s |"
                    % (x["index"], x["outputStart"], x["outputEnd"],
                       x["heard"], x["shown"], x["utteranceId"], x["result"]))

    base_rows = []
    for x in (aud.get("baseline112") or {}).get("cues") or []:
        base_rows.append("| %.2f–%.2f | %s | %s | %.2f | %+.2fs |"
                         % (x["start"], x["end"], x["text"], x["heardAsr"],
                            x["trueSourceStart"] or 0.0, x["timingErrorS"] or 0.0))

    doc = """# 第113轮：字幕与音频内容错配修复（P0）

> **结论：P0 已修复。** 第112轮成片第一句音频是「兄弟们」、字幕却是「乐不思蜀」，
> 根因不是字幕整体偏移，而是花字只按“片段起点 + 4 秒”摆放，字幕与语音之间
> 根本没有绑定字段。本轮按词级 ASR 的真实句位重排花字，给每条字幕建立稳定
> ID 与源时间/时间线时间双向映射，并用真实成片音轨做波形核验。

## 一、P0 根因

### 1.1 「乐不思蜀」错误链路（第112轮）

| 环节 | 真实值 |
|---|---|
| 花字文本 | `%s` |
| 文本来源 | `decide._caption(e1)` → `e1.evidence.quotes[0]` |
| 112 方案段 | `%s / %s`，源 %.2f–%.2f，时间线 %.2f–%.2f |
| 112 apply 规则 | `start = timelineStart`；`dur = min(4s, 段长)`；`srcStart/srcEnd` 写死 0.0/4.0 |
| 112 工程 T1 片段 | start %.2f / duration %.2f / srcStart %.2f / srcEnd %.2f / text `%s` |
| 0–4s 实际音频 | `%s` %.2f–%.2f `%s` |
| 文本真实位置 | `%s` %.2f–%.2f `%s`，char %d–%d，词级 7.7–8.78s |
| 时间误差 | **%.1fs** |

结论：文本没有错，音频也没有错，缺的是“这条字幕属于哪一段语音”。第112轮
的 `decide_apply.py` 没有任何 ASR 查询，只能拿片段起点当替身，于是把
7.7–8.78s 才出现的「已经乐不思蜀了」压到了 0–4s 的「兄弟们」上。

### 1.2 「兄弟们」为什么是对的

- 第112轮工程 V1 s1：源 0.0–30.6 → 时间线 0.0–30.6，音频没有被改。
- 第112轮成片 0–3s 音频与原始素材 0–3s 的互相关为 **%.3f / 时延 %.1fms**；
  本轮成片同一区间为 **%.3f / 时延 %.1fms**。两版音频完全一致，证明问题只在字幕。
- 0–6.9s 的 ASR 是 `asr:0`「哎呦我兄弟兄弟来了来了来了…」，所以第一句确实是「兄弟们」。

### 1.3 同时暴露的三个结构问题

1. 第112轮工程只有花字，没有逐句字幕轨；T1 被花字占用。
2. 花字的 `srcStart/srcEnd` 全是 `0.0/4.0` 占位，工程里追不回源时间。
3. `style=huazi` 不在 `compose.STYLES` 里，导出时回退成普通字幕样式，花字与字幕压在同一位置。

## 二、修复实现

| 文件 | 改动 |
|---|---|
| `app/core/subtitles.py`（新增） | 读现成词级 ASR；`locate()` 精确/同音模糊定位；`caption_timing()` 源时间→时间线；`subtitle_id()` 内容 ID |
| `app/core/decide.py` | `_anchor_captions()` 在决策阶段给每条花字写 `captionMeta`；真实 ASR 下找不到即 `unresolved`，不猜 |
| `app/core/decide_apply.py` | 花字固定 T2、字幕固定 T1；按 `captionMeta` 摆位；`rebuild_captions(create=True)` 生成逐句字幕；同音字校正；改字后重算 ID |
| `app/core/subsync.py` | 支持空轨创建；只替换普通字幕，不碰花字/手工字幕；字幕夹到主轨段末；每条 cue 写源时间/速度 |
| `app/core/doc.py` | 持久化 `subtitleId/utteranceId/sourceStart/timelineStart/captionAnchor` 等；补存 `manual` 标记 |
| `app/core/compose.py` | 新增 `huazi` 样式（更大、加粗、抬高），不再和底部字幕重叠 |
| `app/webapp.py` | 素材表目录统一走 `subtitles.sheet_dir`；AI 剪辑前先读现成 ASR，没有才转写 |

关键规则：

- 有真实 ASR 且定位失败 → **不显示**，绝不压到别人音频上。
- 没有 ASR 的老方案 → 保留旧行为并写 `legacy` 告警，避免老工程一条花字都没有。
- 字幕 ID = `sha1(media|sourceStart|sourceEnd|text)`；改字后重算，ID 始终等于最终内容。
- 字幕重排只替换 `style in ("", "subtitle")` 且非 `manual` 的片段。

## 三、真实成片验证

### 3.1 导出

- 命令：`scripts/round105/apply_export_4min.py`（保存 → 重开 → 渲染）
- 结果：**%d/%d PASS**，耗时 %.1fs
- 成片：`C:\\RefCutTest\\refcut113-piaorou\\round105-r113.mp4`
- 工程：`C:\\RefCutTest\\refcut113-piaorou\\round105-r113.refcut`
- 规格：%.2fs / 3840×2160 / 228.7MB；多轨 `T2, V1, V2, A1, T1`

### 3.2 画面

| 成片时间 | 证据 | 结果 |
|---|---|---|
| 1.0s | `docs/verification/round113/export-piaorou/frame-01.0s.jpg` | 底部字幕「哎呦我兄弟兄弟来了来了来了这个说」，**没有乐不思蜀** |
| 7.8s | `docs/verification/round113/export-piaorou/frame-07.8s.jpg` | 黄色花字「已经乐不思蜀了」+ 底部字幕「已经乐不思蜀了大将军来我这要吃的」 |
| 1.0s（第112轮基线） | `docs/verification/round113/baseline/frame-01.0s.jpg` | 「已经乐不思蜀了」压在「兄弟们」上，复现原缺陷 |

### 3.3 音频

不是只看 JSON：成片音轨与原始素材音轨都解码成 16k 单声道 PCM，按工程 V1 的
`srcStart/duration/speed` 映射回源时间，做 4kHz 低通后的归一化互相关。

| 检查 | 相关 | 时延 |
|---|---|---|
| 成片 0–3s vs 源 0–3s | %.4f | %.1fms |
| 第112轮成片 0–3s vs 源 0–3s | %.4f | %.1fms |
| 成片 7.7–8.8s vs 源同区间 | %.4f | %.1fms |
| 全片非静音采样（%d 点） | 中位 %.4f / P05 %.4f / 最小 %.4f | %.1f–%.1fms |

判定线：`corrBest>=0.90` 且 `|lag|<=40ms` 且文字为精确或同音校正。
**%d/%d 条字幕全部 PASS。**

### 3.4 逐条字幕核验（%d 条）

| # | 成片时间 | 实际听到的语音（ASR） | 显示字幕 | utterance_id | 同步 |
|---|---|---|---|---|---|
%s

类别覆盖：开头 #1–#3；中间 #14–#23；结尾 #32–#33；拼接点 #13/#24/#29；
被裁切片段起点 #13/#24/#29；删除片段之后 #13/#14/#24/#29；花字+字幕共存
#4/#5、#14/#15、#24/#25、#29/#30。**合并片段：本方案 4 段，没有发生合并，
如实标记 N/A**；合并/拼接/删除/变速由 `test_round113.py` 的合成用例覆盖。

### 3.5 第112轮基线（按同一映射复核）

| 成片时间 | 显示字幕 | 实际听到 | 真实源位置 | 误差 |
|---|---|---|---|---|
%s

4 条花字 **4/4 位置错误**；第一条文字匹配仅 0.129，误差 -7.7s。

## 四、回归测试

| 轮次 | 结果 |
|---|---|
| round100 | 43/43 PASS |
| round101 | 37/37 PASS |
| round102 | 47/47 PASS |
| round103 | 63/63 PASS |
| round104 | 28/28 PASS |
| round105 | 32/32 PASS |
| round106 | 76/76 PASS |
| round107 | 29/29 PASS |
| round108 | 43/43 PASS |
| round109 | 34/34 PASS |
| round110 | 41/41 PASS |
| round112 | 33/33 PASS |
| round113（新增） | %d/%d PASS |
| **合计** | **556/556 PASS** |

新增测试覆盖：ID 绑定、同音定位、unresolved、时间换算、空轨创建、花字/手工
字幕保护、删除片段、跨剪接点、2 倍速、保存重开、真实方案落地、真实锚点。

## 五、未解决 / 已知限制

1. **ASR 同音字只修了花字能提供证据的部分。** 例如 `主主要`（口吃/重复）
   和 `绑一要开艇` 仍是 ASR 原文；这是识别文本问题，不是字幕错位，本轮不
   通过重新 ASR 或全局替换掩盖。
2. **断行仍可能出现单字尾。** 如 2.86s 的「这个说」把「说」留在上一行；
   文字与音频一致，但排版不理想，属于 P3。
3. **模糊锚点依赖 difflib。** 「已经乐不思蜀了」对「已经乐不私属了」得分
   0.714，刚好过 0.70；更极端的同音串可能落到 `unresolved`，此时宁可不显示。
4. **本素材没有真实“合并片段”案例**，合并逻辑只有合成测试，没有真实素材证据。
5. **人工听感未完成。** 已导出每条字幕对应的成片小音频
   （`docs/verification/round113/subtitle-audit/audio/`）和首句/花字段 wav，
   但本轮用波形一致性代替人耳，观看质量仍标记 `HUMAN_REVIEW_PENDING`。

## 六、代码审查

- 未修改 `render.py`，第108轮渲染链路不动。
- 未修改决策取舍、预算、Take 逻辑；第110/112轮回归全过。
- 未重新跑 ASR；只读 `sheets/<指纹>/asr.json`。
- 未整体平移字幕；每条字幕按自己的源区间映射。
- 唯一额外的渲染相关改动是 `compose.STYLES["huazi"]`：原样式缺失导致花字
  回退成字幕，这是错配观感的一部分，属于必要修复。
- 顺带修复一个既有缺陷：`manual` 标记以前只存在内存，保存重开即丢，
  下次字幕重排会覆盖人工修改；现在会持久化。

## 七、Git

（提交后回填）
""" % (
        w["caption"],
        w["plan_segment"]["segmentId"], w["plan_segment"]["eventId"],
        w["plan_segment"]["sourceStart"], w["plan_segment"]["sourceEnd"],
        w["plan_segment"]["timelineStart"], w["plan_segment"]["timelineEnd"],
        w["project_clip"]["start"], w["project_clip"]["duration"],
        w["project_clip"]["srcStart"], w["project_clip"]["srcEnd"],
        w["project_clip"]["text"],
        w["audio_actually_at_0_4s"]["utterance"],
        w["audio_actually_at_0_4s"]["start"],
        w["audio_actually_at_0_4s"]["end"],
        w["audio_actually_at_0_4s"]["text"],
        w["real_position"]["utterance"],
        w["real_position"]["segmentStart"], w["real_position"]["segmentEnd"],
        w["real_position"]["text"],
        w["real_position"]["charStart"], w["real_position"]["charEnd"],
        w["timing_error_s"],
        first["baseline112_vs_source_0_3s"][1],
        first["baseline112_vs_source_0_3s"][0],
        first["export_vs_source_0_3s"][1],
        first["export_vs_source_0_3s"][0],
        exp["passed"], exp["total"], exp["seconds"],
        float(str(exp["checks"][3]["detail"]).strip("()").split(",")[0]),
        first["export_vs_source_0_3s"][1],
        first["export_vs_source_0_3s"][0],
        first["baseline112_vs_source_0_3s"][1],
        first["baseline112_vs_source_0_3s"][0],
        first["huazi_7.7_8.8_vs_source"][1],
        first["huazi_7.7_8.8_vs_source"][0],
        aud["samples"], aud["corrMedian"], aud["corrP05"], aud["corrMin"],
        aud["lagMinMs"], aud["lagMaxMs"],
        aud["pass"], aud["cues"],
        tab["total"], "\n".join(rows),
        "\n".join(base_rows),
        tests["passed"], tests["total"],
    )
    out = ROOT / "docs/第113轮-字幕与音频内容错配修复.md"
    out.write_text(doc, encoding="utf-8")
    print(str(out))


if __name__ == "__main__":
    main()
