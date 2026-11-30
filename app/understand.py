#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
让 AI 真正"看懂"素材
====================

这是整个软件最核心的一层。没有它，AI 只能瞎猜。

AI 不能直接"看视频"，所以软件要先替它把视频变成 AI 能读的东西。
四步，每一步都是业界通行的做法：

1. **听懂台词** —— 语音识别，把声音变成带时间戳的文字。
   有了文字，AI 才知道"第 42 秒他在说'我倒闭了'"。

2. **看懂画面** —— 抽关键帧拼成一张图（contact sheet），交给能看图的模型。
   一张图里放 6~8 帧，比单独发 8 张图省 8 倍 token。

3. **认出场景** —— 场景检测，找出画面切换的地方。
   这样 AI 知道"这里换了个场景"，而不是在时间轴里盲切。

4. **抓住情绪** —— 音量包络 + 语义检索，找出笑点、高潮、冷场。

做完之后，AI 拿到的是这样一份东西：

    00:42.3–00:48.1  [笑]  "我倒闭了？"  音量高，两人都在笑
    00:48.1–01:02.5  [平]  "大将军来的第一天..."  正常对话
    01:02.5–01:10.0  [静]  停顿，无人说话

有了这个，AI 才能说"把 42 秒那个笑点放前面当钩子"。
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import engine

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


# ---------------------------------------------------------------- 1. 听懂台词

def transcribe(path, model_size="small", progress=None):
    """语音识别 → 带时间戳的文字。

    优先本地 faster-whisper（免费、不上传）；没装就返回空，
    让 Agent 自己决定要不要用云端。
    """
    if progress:
        progress("加载语音模型……")

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return {"ok": False, "reason": "没装 faster-whisper",
                "hint": "pip install faster-whisper", "segments": []}

    try:
        from core import gpu
        dev = gpu.asr_device()
    except Exception as exc:
        dev = {"device": "cpu", "computeType": "int8",
               "reason": f"GPU 模块不可用：{exc}"}

    t_load = __import__("time").perf_counter()
    try:
        model = WhisperModel(model_size, device=dev["device"],
                             compute_type=dev["computeType"])
        fallback = dev.get("reason") or ""
    except Exception as exc:
        if dev["device"] == "cpu":
            return {"ok": False, "reason": f"模型加载失败：{exc}", "segments": []}
        fallback = f"{dev['device']} 加载失败，已退回 cpu/int8：{exc}"[:400]
        try:
            model = WhisperModel(model_size, device="cpu", compute_type="int8")
            dev = {"device": "cpu", "computeType": "int8"}
        except Exception as exc2:
            return {"ok": False, "reason": f"模型加载失败：{exc2}", "segments": []}
    try:
        from core import gpu
        gpu.record("understand.transcribe", dev["device"],
                   "gpu:" + dev["device"] if dev["device"] != "cpu" else "cpu",
                   __import__("time").perf_counter() - t_load, fallback,
                   modelSize=str(model_size))
    except Exception:
        pass

    if progress:
        progress("转写中……")

    try:
        segments, info = model.transcribe(
            str(path), language="zh", vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 400},
            word_timestamps=True, beam_size=5,
            initial_prompt="东东电竞 飘柔 大将军 刘旭东 东哥 直播间")
    except Exception as exc:
        return {"ok": False, "reason": f"转写失败：{exc}", "segments": []}

    out = []
    for seg in segments:
        words = [{"start": round(float(w.start), 2),
                  "end": round(float(w.end), 2),
                  "word": w.word}
                 for w in (seg.words or [])]
        out.append({"start": round(float(seg.start), 2),
                    "end": round(float(seg.end), 2),
                    "text": seg.text.strip(),
                    "words": words})

    return {"ok": True, "language": info.language,
            "duration": round(float(info.duration), 2),
            "model": model_size, "segments": out}


def segments_to_script(segments, max_chars=60):
    """把逐句转写压成 AI 好读的剧本格式。"""
    lines = []
    for s in segments:
        t = s["text"]
        if not t:
            continue
        lines.append(f"[{_mmss(s['start'])}–{_mmss(s['end'])}] {t}")
    return "\n".join(lines)


def _mmss(t):
    m = int(t // 60)
    s = t - m * 60
    return f"{m:02d}:{s:04.1f}"


# ---------------------------------------------------------------- 2. 看懂画面

def contact_sheet(path, count=8, cols=4, start=None, dur=None, out=None,
                  tile_w=480):
    """抽关键帧拼成一张图。

    AI 看一张拼图 = 看 count 帧。比逐帧发省 token，也是业界标准做法。
    """
    info = engine.probe(path)
    total = info["duration"]
    a = start if start is not None else 0.0
    d = dur if dur is not None else total

    n = max(1, min(16, count))
    rows = (n + cols - 1) // cols

    # 在区间里均匀取 n 个点（取每段中点，避开首尾的黑帧）
    step = d / n
    times = [a + step * (i + 0.5) for i in range(n)]

    if out is None:
        out = Path(os.environ.get("TEMP", "/tmp")) / f"sheet_{abs(hash(str(path))) % 10**8}.jpg"
    out = Path(out)

    # 用 select 精确取帧，拼成网格
    expr = "+".join(f"eq(n\\,{int(round(t * info['fps']))})" for t in times)
    vf = (f"select='{expr}',scale={tile_w}:-2,"
          f"tile={cols}x{rows}:padding=4:margin=4:color=0x111111")

    try:
        from core import gpu
        p = gpu.run_ffmpeg(
            lambda pre: [engine.FFMPEG, "-y", "-v", "error", *pre,
                         "-i", str(path), "-vf", vf, "-frames:v", "1",
                         "-q:v", "3", str(out)],
            path=path, kind="stream", task="understand.contact_sheet")
    except Exception:
        p = engine.run([engine.FFMPEG, "-y", "-v", "error", "-i", str(path),
                        "-vf", vf, "-frames:v", "1", "-q:v", "3", str(out)])

    if p.returncode != 0 or not out.exists():
        # 退路：逐帧抽再拼
        return _contact_sheet_slow(path, times, cols, rows, out, tile_w)

    return {"ok": True, "path": str(out), "times": [round(t, 2) for t in times],
            "cols": cols, "rows": rows}


def _contact_sheet_slow(path, times, cols, rows, out, tile_w):
    """ffmpeg 的 tile 滤镜偶尔会失败，用逐帧 + 手工拼图兜底。"""
    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="sheet-"))
    files = []
    for i, t in enumerate(times):
        f = tmp / f"{i:02d}.jpg"
        try:
            from core import gpu
            gpu.run_ffmpeg(
                lambda pre, _t=t, _f=f: [
                    engine.FFMPEG, "-y", "-v", "error", "-ss", f"{_t:.3f}",
                    *pre, "-i", str(path), "-frames:v", "1",
                    "-vf", f"scale={tile_w}:-2", str(_f)],
                path=path, kind="seek", task="understand.contact_sheet_slow")
        except Exception:
            engine.run([engine.FFMPEG, "-y", "-v", "error", "-ss", f"{t:.3f}",
                        "-i", str(path), "-frames:v", "1",
                        "-vf", f"scale={tile_w}:-2", str(f)])
        if f.exists():
            files.append(f)

    if not files:
        return {"ok": False, "reason": "抽不到帧"}

    # 用 ffmpeg 的 concat 拼
    lst = tmp / "list.txt"
    lst.write_text("".join(f"file '{f.name}'\nduration 1\n" for f in files),
                   encoding="utf-8")
    p = engine.run([engine.FFMPEG, "-y", "-v", "error", "-f", "concat",
                    "-safe", "0", "-i", str(lst),
                    "-vf", f"tile={cols}x{rows}:padding=4:margin=4",
                    "-frames:v", "1", str(out)])
    return {"ok": out.exists(), "path": str(out),
            "times": [round(t, 2) for t in times],
            "cols": cols, "rows": rows}


# ---------------------------------------------------------------- 3. 认出场景

def scene_list(path, threshold=0.3):
    """场景切换点。"""
    cuts = engine.scene_cuts(path, threshold)
    return {"ok": True, "cuts": [round(t, 2) for t, _ in cuts],
            "count": len(cuts)}


# ---------------------------------------------------------------- 4. 抓住情绪

def emotion_map(path, noise_db=-32.0):
    """情绪地图：按说话段给每段打上"笑 / 高能 / 平 / 静"的标签。

    判据：
      - 音量高 + 起伏大 → 笑/高能（两人一起笑的时候音量会突然上去）
      - 音量平 → 正常对话
      - 静音 → 停顿
    """
    info = engine.probe(path)
    if not info["hasAudio"]:
        return {"ok": False, "reason": "没有音轨"}

    sils = engine.silences(path, noise_db)
    speech = engine.speech_from_silences(info["duration"], sils)

    env, win = engine.rms_envelope(
        engine.decode_pcm(path, sr=2000), sr=2000, win=0.1)

    scored = []
    for a, b in speech:
        i0, i1 = int(a / win), int(b / win)
        seg = env[i0:i1]
        if len(seg) < 2:
            continue
        mean = sum(seg) / len(seg)
        peak = max(seg)
        var = (sum((x - mean) ** 2 for x in seg) / len(seg)) ** 0.5
        scored.append({"start": a, "end": b, "mean": mean,
                       "peak": peak, "var": var})

    if not scored:
        return {"ok": False, "reason": "找不到说话段"}

    means = sorted(s["mean"] for s in scored)
    p20 = means[int(len(means) * 0.2)]
    p80 = means[int(len(means) * 0.8)]
    vars_ = sorted(s["var"] for s in scored)
    v60 = vars_[int(len(vars_) * 0.6)]

    for s in scored:
        if s["mean"] >= p80 and s["var"] >= v60:
            s["tag"] = "高能"     # 大声 + 起伏大 = 笑/激动
        elif s["mean"] >= p80:
            s["tag"] = "响"
        elif s["mean"] <= p20:
            s["tag"] = "轻"
        else:
            s["tag"] = "平"
        # 打分：AI 排序用
        s["score"] = round(s["mean"] * 2 + s["var"] * 3, 4)

    scored.sort(key=lambda x: -x["score"])
    return {"ok": True, "segments": scored,
            "hot": [s for s in scored if s["tag"] == "高能"][:20]}


# ---------------------------------------------------------------- 汇总

def understand(path, progress=None, do_transcribe=True, frame_count=8):
    """一条素材 → AI 能读的完整档案。

    这是 Agent 在动手剪之前必须拿到的东西。
    """
    def step(msg):
        if progress:
            progress(msg)

    info = engine.probe(path)
    result = {
        "path": str(path),
        "name": Path(path).name,
        "duration": info["duration"],
        "width": info["width"],
        "height": info["height"],
        "fps": info["fps"],
        "hasAudio": info["hasAudio"],
    }

    step("认场景……")
    result["scenes"] = scene_list(path)

    step("抓情绪……")
    result["emotion"] = emotion_map(path) if info["hasAudio"] else {"ok": False}

    if do_transcribe and info["hasAudio"]:
        step("听台词……")
        tr = transcribe(path, progress=progress)
        result["transcript"] = tr
        if tr.get("ok"):
            result["script"] = segments_to_script(tr["segments"])
    else:
        result["transcript"] = {"ok": False, "reason": "跳过"}

    step("抽关键帧……")
    result["sheet"] = contact_sheet(path, count=frame_count)

    return result


def build_agent_brief(u):
    """把档案压成一段给 Agent 读的文字。

    这是"AI 怎么知道素材长什么样"的最终答案：
    软件把视频变成这段话，Agent 读完就懂了。
    """
    lines = [
        f"# 素材档案：{u['name']}",
        f"时长 {u['duration']:.1f} 秒 · {u['width']}×{u['height']} · {u['fps']:g}fps",
        "",
    ]

    em = u.get("emotion") or {}
    if em.get("ok"):
        hot = em.get("hot", [])
        lines.append(f"## 情绪高点（{len(hot)} 处，按强度排序）")
        for h in hot[:12]:
            lines.append(f"  {_mmss(h['start'])}–{_mmss(h['end'])}  "
                         f"[{h['tag']}] 强度 {h['score']:.2f}")
        lines.append("")

    sc = u.get("scenes") or {}
    if sc.get("count"):
        lines.append(f"## 画面切换（{sc['count']} 处）")
        lines.append("  " + ", ".join(_mmss(t) for t in sc["cuts"][:30]))
        lines.append("")

    tr = u.get("transcript") or {}
    if tr.get("ok") and tr.get("segments"):
        lines.append(f"## 台词（共 {len(tr['segments'])} 句）")
        for s in tr["segments"][:80]:
            lines.append(f"  [{_mmss(s['start'])}–{_mmss(s['end'])}] {s['text']}")
        if len(tr["segments"]) > 80:
            lines.append(f"  ……还有 {len(tr['segments']) - 80} 句")
        lines.append("")
    elif tr.get("reason"):
        lines.append(f"## 台词：拿不到（{tr['reason']}）")
        lines.append("")

    sheet = u.get("sheet") or {}
    if sheet.get("ok"):
        lines.append(f"## 画面样张：{sheet['path']}")
        lines.append(f"  （{sheet['cols']}×{sheet['rows']} 拼图，"
                     f"按行从左到右依次是：")
        lines.append("   " + ", ".join(_mmss(t) for t in sheet["times"]) + "）")
        lines.append("")

    lines.append("## 怎么用这份档案")
    lines.append("  · 要剪「好笑的地方」→ 看情绪高点的 [高能] 段")
    lines.append("  · 要剪「某句话」→ 在台词里找，用它的时间戳")
    lines.append("  · 要判断画面 → 让软件把那段渲染成图给你看")

    return "\n".join(lines)
