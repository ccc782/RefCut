#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RefCut 引擎
===========

全部依赖只有 ffmpeg。不需要 numpy、不需要联网、不需要下载模型。

    analyze_reference  参考视频 → 节奏档案（切点、镜头长度、快慢、BPM）
    analyze_source     素材 → 说话段、静音、音量分数
    plan_timeline      节奏档案 + 素材 → 可编辑时间线
    render_timeline    时间线 → mp4（保持原始分辨率）
"""

import json
import os
import re
import subprocess
import sys
import time
from array import array
from pathlib import Path

# ---------------------------------------------------------------- 基础

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def run(args, timeout=None):
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.run(args, capture_output=True, timeout=timeout, **kwargs)


def _resolve(name, env_key, exe):
    """找 ffmpeg/ffprobe：环境变量 > 打包目录 > 程序目录 > PATH。"""
    override = os.environ.get(env_key)
    if override:
        return override

    candidates = []

    # 打包成 exe 之后，资源在 _MEIPASS（单文件）或 exe 同级目录（单目录）
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(Path(bundle) / "bin" / exe)
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "bin" / exe)

    here = Path(__file__).resolve().parent
    candidates += [here / "bin" / exe, here.parent / "bin" / exe]

    for cand in candidates:
        if cand.exists():
            return str(cand)
    return name


def _resolve_working(name, env_key, exe):
    """优先用打包自带的，但它跑不起来就退回系统 PATH。

    这样即使自带的 exe 有问题（架构不对、被杀软隔离），
    只要机器上装了 ffmpeg，软件照样能用。
    """
    bundled = _resolve(name, env_key, exe)
    if bundled != name:
        try:
            if run([bundled, "-version"]).returncode == 0:
                return bundled
        except Exception:
            pass
    return name


FFMPEG = _resolve_working("ffmpeg", "REFCUT_FFMPEG", "ffmpeg.exe")
FFPROBE = _resolve_working("ffprobe", "REFCUT_FFPROBE", "ffprobe.exe")


def check_tools():
    """启动自检。返回 (ok, 说明)。"""
    missing = []
    for exe, label in ((FFMPEG, "ffmpeg"), (FFPROBE, "ffprobe")):
        try:
            if run([exe, "-version"]).returncode != 0:
                missing.append(label)
        except Exception:
            missing.append(label)
    if missing:
        return False, (
            "找不到 " + "、".join(missing) + "。\n\n"
            "把 ffmpeg.exe 和 ffprobe.exe 放到本程序目录下的 bin 文件夹里，\n"
            "或者把 ffmpeg 加进系统 PATH，然后重新打开。"
        )
    return True, "ok"


def probe(path):
    p = run([FFPROBE, "-v", "error", "-show_entries",
             "format=duration:stream=width,height,r_frame_rate,codec_type",
             "-of", "json", str(path)])
    if p.returncode != 0:
        raise RuntimeError((p.stderr or b"").decode("utf-8", "ignore")[-400:])
    data = json.loads((p.stdout or b"").decode("utf-8", "ignore") or "{}")
    duration = float(data.get("format", {}).get("duration") or 0.0)
    width = height = 0
    fps = 30.0
    has_audio = False
    for s in data.get("streams", []):
        if s.get("codec_type") == "audio":
            has_audio = True
            continue
        if s.get("codec_type") != "video" or width:
            continue
        width = int(s.get("width") or 0)
        height = int(s.get("height") or 0)
        try:
            a, b = (s.get("r_frame_rate") or "30/1").split("/")
            fps = float(a) / float(b) if float(b) else 30.0
        except Exception:
            pass
    return {"duration": round(duration, 3), "width": width, "height": height,
            "fps": round(fps, 3), "hasAudio": has_audio}


def parse_time(text):
    text = text.strip()
    if ":" in text:
        total = 0.0
        for part in text.split(":"):
            total = total * 60 + float(part)
        return total
    return float(text)


# ---------------------------------------------------------------- 画面切点

def scene_cuts(path, threshold=0.22, scale=480):
    """场景变化点。

    缩到 480 宽再比，4K 素材也不会慢到不能等。
    不加 fps 限制：切点时间戳直接来自原始帧，比降帧更准。
    """
    vf = f"scale={scale}:-2,select='gt(scene,{threshold})',metadata=print"
    try:
        from core import gpu
        p = gpu.run_ffmpeg(
            lambda pre: [FFMPEG, "-hide_banner", *pre, "-i", str(path),
                         "-vf", vf, "-an", "-f", "null", "-"],
            path=path, kind="stream", task="engine.scene_cuts", timeout=1800)
    except Exception:
        p = run([FFMPEG, "-hide_banner", "-i", str(path), "-vf", vf,
                 "-an", "-f", "null", "-"])
    text = (p.stderr or b"").decode("utf-8", "ignore")

    raw, pending = [], None
    for line in text.splitlines():
        m = re.search(r"pts_time:([0-9.]+)", line)
        if m:
            pending = float(m.group(1))
        m2 = re.search(r"lavfi\.scene_score=([0-9.]+)", line)
        if m2 and pending is not None:
            raw.append((pending, float(m2.group(1))))
            pending = None

    raw.sort()
    merged = []
    for t, score in raw:
        if merged and t - merged[-1][0] <= 0.35:
            if score > merged[-1][1]:
                merged[-1] = (t, score)
        else:
            merged.append((t, score))
    return merged


# ---------------------------------------------------------------- 声音

def decode_pcm(path, sr=8000, start=None, dur=None):
    """解码成 16 位单声道 PCM。"""
    cmd = [FFMPEG, "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    if dur:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(sr),
            "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    return run(cmd).stdout or b""


def rms_envelope(pcm, sr=8000, win=0.02):
    """每 20ms 一个 RMS（0~1）。

    长录播有几十万个窗口，纯 Python 逐样本算会慢到不能用：
    有 audioop 就走 C 实现；没有（Python 3.13+ 已移除）就在每个窗口里
    均匀取样算近似值，精度足够用来找说话段和打分。
    """
    n = len(pcm) // 2
    if n == 0:
        return [], win
    step = max(1, int(sr * win))

    try:
        import audioop
        return [audioop.rms(pcm[i * 2:(i + step) * 2], 2) / 32768.0
                for i in range(0, n - step + 1, step)], win
    except Exception:
        pass

    a = array("h")
    a.frombytes(pcm[: n * 2])
    take = min(step, 32)
    stride = max(1, step // take)
    out = []
    for i in range(0, n - step, step):
        s = 0
        c = 0
        for j in range(i, i + step, stride):
            v = a[j]
            s += v * v
            c += 1
        out.append((s / max(1, c)) ** 0.5 / 32768.0)
    return out, win


def silences(path, noise_db=-32.0, min_dur=0.35):
    """ffmpeg 静音检测 → [(start, end)]。"""
    p = run([FFMPEG, "-hide_banner", "-i", str(path), "-vn",
             "-af", f"silencedetect=noise={noise_db}dB:d={min_dur}",
             "-f", "null", "-"])
    text = (p.stderr or b"").decode("utf-8", "ignore")
    starts = [parse_time(m) for m in re.findall(r"silence_start:\s*([0-9:.]+)", text)]
    ends = [parse_time(m) for m in re.findall(r"silence_end:\s*([0-9:.]+)", text)]
    out = []
    for i, s in enumerate(starts):
        if i < len(ends) and ends[i] > s:
            out.append((round(s, 2), round(ends[i], 2)))
    return out


def speech_from_silences(duration, sils, min_len=0.4, max_len=14.0):
    """静音的反面就是说话段。太长的段按 max_len 切开，否则节奏会死。"""
    out = []

    def push(a, b):
        while b - a > max_len:
            out.append((round(a, 2), round(a + max_len, 2)))
            a += max_len
        if b - a >= min_len:
            out.append((round(a, 2), round(b, 2)))

    cursor = 0.0
    for a, b in sils:
        if a - cursor >= min_len:
            push(cursor, a)
        cursor = max(cursor, b)
    if duration - cursor >= min_len:
        push(cursor, duration)
    return out


def score_regions(env, win, regions):
    """给每段打分：平均音量 + 峰值 + 起伏（起伏大 = 有情绪、有笑声）。"""
    out = []
    for a, b in regions:
        i0, i1 = int(a / win), int(b / win)
        seg = env[i0:i1]
        if len(seg) < 2:
            out.append(0.0)
            continue
        mean = sum(seg) / len(seg)
        peak = max(seg)
        var = sum((x - mean) ** 2 for x in seg) / len(seg)
        out.append(round(mean + peak * 0.5 + (var ** 0.5) * 2.0, 4))
    return out


def estimate_bpm(env, win, lo=60.0, hi=180.0):
    """自相关估 BPM。为控耗时只取前 40 秒的包络。"""
    env = env[: int(40.0 / win)]
    if len(env) < 60:
        return None
    onset = [0.0] + [max(0.0, env[i] - env[i - 1]) for i in range(1, len(env))]
    mean = sum(onset) / len(onset)
    onset = [x - mean for x in onset]
    fps = 1.0 / win
    max_lag = min(int(fps * 60.0 / lo), len(onset) // 2)
    min_lag = max(1, int(fps * 60.0 / hi))
    if max_lag <= min_lag:
        return None
    best_lag, best_val = None, 0.0
    n = len(onset)
    for lag in range(min_lag, max_lag):
        s = 0.0
        for i in range(n - lag):
            s += onset[i] * onset[i + lag]
        if s > best_val:
            best_val, best_lag = s, lag
    if not best_lag:
        return None
    return round(60.0 * fps / best_lag, 1)


# ---------------------------------------------------------------- 参考视频

def analyze_reference(path, threshold=0.22):
    info = probe(path)
    duration = info["duration"]

    cuts = scene_cuts(path, threshold)
    times = [t for t, _ in cuts]
    bounds = [0.0] + times + [duration]
    shots = []
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        if b - a <= 0.01:
            continue
        shots.append({"start": round(a, 2), "duration": round(b - a, 2),
                      "score": round(cuts[i][1], 3) if i < len(cuts) else None})

    lens = sorted(s["duration"] for s in shots)

    def pct(p):
        if not lens:
            return None
        k = (len(lens) - 1) * p / 100.0
        lo = int(k)
        hi = min(lo + 1, len(lens) - 1)
        return round(lens[lo] + (lens[hi] - lens[lo]) * (k - lo), 2)

    scores = [s for _, s in cuts]
    hard = sum(1 for s in scores if s >= 0.5)

    pace, win, t = [], 5.0, 0.0
    while t < duration:
        pace.append({"start": round(t, 1),
                     "cuts": sum(1 for x in times if t <= x < t + win)})
        t += win

    bpm = None
    if info["hasAudio"]:
        # 只用前 120 秒、100ms 一格；估 BPM 不需要高精度
        pcm = decode_pcm(path, sr=4000, dur=min(duration, 120.0))
        env, w = rms_envelope(pcm, sr=4000, win=0.1)
        bpm = estimate_bpm(env, w)

    return {
        "ok": True,
        "path": str(path),
        "name": Path(path).name,
        "duration": duration,
        "width": info["width"],
        "height": info["height"],
        "fps": info["fps"],
        "cuts": [round(t, 2) for t in times],
        "shots": shots,
        "stats": {
            "cutCount": len(cuts),
            "cutsPerMinute": round(len(cuts) / duration * 60, 1) if duration else 0,
            "medianShot": pct(50),
            "p10Shot": pct(10),
            "p90Shot": pct(90),
            "minShot": round(min(lens), 2) if lens else None,
            "maxShot": round(max(lens), 2) if lens else None,
            "hardCutRatio": round(hard / len(scores), 3) if scores else None,
        },
        "paceCurve": pace,
        "bpm": bpm,
    }


# ---------------------------------------------------------------- 素材

def analyze_source(path, noise_db=-32.0):
    info = probe(path)
    duration = info["duration"]

    sils = silences(path, noise_db) if info["hasAudio"] else []
    speech = speech_from_silences(duration, sils) if info["hasAudio"] else []

    env, win = [], 0.02
    if info["hasAudio"]:
        # 打分只看音量起伏，2kHz / 100ms 一格足够，比全采样快得多
        env, win = rms_envelope(decode_pcm(path, sr=2000), sr=2000, win=0.1)

    regions = []
    if speech:
        for (a, b), sc in zip(speech, score_regions(env, win, speech)):
            regions.append({"start": a, "end": b, "duration": round(b - a, 2),
                            "score": sc})
    else:
        # 没有音轨或整条静音：按 8 秒一段硬切，至少能出时间线
        t = 0.0
        while t < duration - 0.5:
            b = min(duration, t + 8.0)
            regions.append({"start": round(t, 2), "end": round(b, 2),
                            "duration": round(b - t, 2), "score": 0.0})
            t = b

    return {
        "ok": True,
        "path": str(path),
        "name": Path(path).name,
        "duration": duration,
        "width": info["width"],
        "height": info["height"],
        "fps": info["fps"],
        "hasAudio": info["hasAudio"],
        "silences": [{"start": a, "end": b} for a, b in sils],
        "regions": regions,
        "stats": {
            "regionCount": len(regions),
            "speechSeconds": round(sum(r["duration"] for r in regions), 1),
            "speechRatio": round(sum(r["duration"] for r in regions) / duration, 3)
                           if duration else 0,
        },
    }


# ---------------------------------------------------------------- 时间线规划

def plan_timeline(ref, src, max_shot=10.0):
    """
    把参考的镜头长度，套到素材上。

    max_shot：单段最长多少秒。参考片镜头太长就均分，否则原样套过来是死镜头。
    """
    target = ref["duration"]
    shots = []
    for s in ref["shots"]:
        d = s["duration"]
        if d <= max_shot:
            shots.append(d)
            continue
        n = max(1, int(d / max_shot) + (1 if d % max_shot > 0.5 else 0))
        shots.extend([round(d / n, 2)] * n)

    regions = [r for r in src["regions"] if r["duration"] >= 0.4]
    if not regions:
        return {"ok": False, "error": "素材里没有可用的片段"}

    # 按分数挑，但保持时间顺序；不够就按顺序补
    ranked = sorted(range(len(regions)), key=lambda i: -regions[i]["score"])
    picked, used, total = [], set(), 0.0
    for i in ranked:
        if total >= target:
            break
        picked.append(i)
        used.add(i)
        total += regions[i]["duration"]
    if total < target:
        for i in range(len(regions)):
            if i not in used:
                picked.append(i)
                total += regions[i]["duration"]
                if total >= target:
                    break
    picked.sort()

    # 一段一段地切。参考要 3.1 秒，就从一句（或连着几句）里取 3.1 秒。
    # 取不满就接下一句，接缝落在两句话之间的静音里，不会切断句子。
    clips, pi, cursor_out = [], 0, 0.0
    for want in shots:
        if pi >= len(picked) or cursor_out >= target - 0.1:
            break
        want = min(want, target - cursor_out)
        if want < 0.3:
            continue
        got = 0.0
        while got < want - 0.05 and pi < len(picked):
            r = regions[picked[pi]]
            take = min(want - got, r["duration"])
            if take >= 0.25:
                clips.append({
                    "srcStart": round(r["start"], 2),
                    "srcEnd": round(r["start"] + take, 2),
                    "duration": round(take, 2),
                    "score": r["score"],
                })
                got += take
                cursor_out += take
            pi += 1

    if not clips:
        return {"ok": False, "error": "没能生成任何片段"}

    # 时间轴位置 + 剪辑理由（学 OpenMontage 的 edit_decisions）
    cursor = 0.0
    for c in clips:
        c["start"] = round(cursor, 2)
        c["speed"] = 1.0
        c["layer"] = "primary"
        c["transitionIn"] = "cut"
        bits = []
        if c.get("score", 0) > 0.35:
            bits.append("声音起伏大")
        if c["duration"] <= 1.2:
            bits.append("短切，保节奏")
        elif c["duration"] >= 5:
            bits.append("长段，让人说完")
        c["reason"] = "，".join(bits) or "常规节奏"
        cursor += c["duration"]

    return {
        "ok": True,
        "mode": "pace",
        "source": src["path"],
        "reference": ref["path"],
        "fps": src["fps"],
        "width": src["width"],
        "height": src["height"],
        "hasAudio": src.get("hasAudio", True),
        "duration": round(cursor, 2),
        "clips": clips,
    }


# ---------------------------------------------------------------- 渲染

def render_timeline(timeline, out_path, crf=20, preset="veryfast",
                    progress=None, on_progress=None):
    """按时间线切出来拼成 mp4，不缩放、不改分辨率。

    on_progress(0~1) 会被持续调用，界面用它显示进度。
    4K 素材导出要几分钟，没有进度条用户会以为卡死。
    """
    src = timeline["source"]
    clips = timeline["clips"]
    if not clips:
        raise RuntimeError("时间线是空的")

    audio = timeline.get("hasAudio", True)
    parts, labels = [], []
    for i, c in enumerate(clips):
        a, b = c["srcStart"], c["srcEnd"]
        # 尺寸不变；只在宽高是奇数时裁掉最后 1 像素，否则 h264 编码会失败
        parts.append(
            f"[0:v]trim=start={a}:end={b},setpts=PTS-STARTPTS,"
            f"scale=trunc(iw/2)*2:trunc(ih/2)*2[v{i}]")
        labels.append(f"[v{i}]")
        if audio:
            parts.append(f"[0:a]atrim=start={a}:end={b},asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[a{i}]")

    if audio:
        graph = ";".join(parts) + ";" + "".join(labels) + \
                f"concat=n={len(clips)}:v=1:a=1[vout][aout]"
        maps = ["-map", "[vout]", "-map", "[aout]"]
        acodec = ["-c:a", "aac", "-b:a", "192k"]
    else:
        graph = ";".join(parts) + ";" + "".join(labels) + \
                f"concat=n={len(clips)}:v=1[vout]"
        maps = ["-map", "[vout]"]
        acodec = ["-an"]

    try:
        from core import gpu
        vargs, codec, why = gpu.video_encode_args(
            crf, preset, quality="standard", purpose="export")
    except Exception:
        gpu, codec, why = None, "libx264", ""
        vargs = ["-c:v", "libx264", "-crf", str(crf), "-preset", preset]
    requested = codec

    if progress:
        progress("渲染中……")

    total = sum(c["duration"] for c in clips)

    def _encode(codec_args):
        cmd = [FFMPEG, "-y", "-v", "error", "-i", src,
               "-filter_complex", graph] + maps + codec_args + \
              ["-pix_fmt", "yuv420p"] + acodec + \
              ["-progress", "pipe:1", "-nostats", str(out_path)]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        last = 0.0
        for raw in proc.stdout:
            line = raw.decode("utf-8", "ignore").strip()
            if line.startswith("out_time_ms=") and on_progress and total > 0:
                try:
                    sec = float(line.split("=", 1)[1]) / 1_000_000
                    frac = max(0.0, min(1.0, sec / total))
                    if frac - last >= 0.01:
                        last = frac
                        on_progress(frac)
                except ValueError:
                    pass
        proc.wait()
        return proc.returncode, (proc.stderr.read() or b"").decode("utf-8", "ignore")

    started = time.time()
    rc, err = _encode(vargs)
    fallback = ""
    if rc != 0 and codec != "libx264":
        # 硬件编码器在这台机器上跑不动：记下原因，退回软编重渲一次
        fallback = f"硬件编码 {codec} 失败，已退回 libx264：{err[-200:]}"
        codec = "libx264"
        vargs = ["-c:v", "libx264", "-crf", str(crf), "-preset", preset]
        rc, err = _encode(vargs)
    if gpu is not None:
        try:
            gpu.record_encode(codec, time.time() - started, out_path, why=fallback,
                              task="engine.render_timeline", requested=requested)
        except Exception:
            pass
    if rc != 0:
        raise RuntimeError(err[-800:])
    if on_progress:
        on_progress(1.0)
    return str(out_path)
