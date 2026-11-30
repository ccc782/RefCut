#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SenseVoice 转录（口音 / 方言友好，纯 CPU 也快）
=================================================

为什么多这一条：
    Whisper small 听普通话没问题，但直播间里的东北腔、川普、粤语、
    语速快、带背景音乐，掉字很严重；Whisper medium 在 6 核 CPU 上
    慢到 4~5 倍实时，两小时素材要跑半天，没法用。

    SenseVoice 是阿里达摩院训练的中文/粤语/日韩英多语模型，
    对中文口音明显更稳，int8 ONNX 在同样的 CPU 上大约 0.1 倍实时
    （两小时素材十几分钟）。

做法：
    1. ffmpeg 转 16k 单声道
    2. ffmpeg silencedetect 找说话区间（不用额外 VAD 模型）
    3. 每段丢给 SenseVoice 识别
    4. 段内按字数均分时间轴，给前端逐字高亮用

模型文件（随安装包）：app/models/sensevoice/{model.int8.onnx, tokens.txt}
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import wave
import difflib
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
MODEL_DIR = APP_DIR / "models" / "sensevoice"
MODEL = MODEL_DIR / "model.int8.onnx"
TOKENS = MODEL_DIR / "tokens.txt"

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_TAG = re.compile(r"<\|[^|]*\|>")
_recognizer = None


def _preload_ort():
    """先让进程加载自带的 onnxruntime，再碰 sherpa。

    sherpa_onnx 的 .pyd 是按名字找 onnxruntime.dll 的；机器上别处
    要是有一份老的 1.17（API 版本不够），它会先被系统找到，直接报
    「requested API version [28] is not available」。
    """
    if sys.platform != "win32":
        return
    try:
        import onnxruntime
        capi = Path(onnxruntime.__file__).resolve().parent / "capi"
        if capi.exists():
            os.add_dll_directory(str(capi))
    except Exception:
        pass


def ffmpeg():
    for p in (APP_DIR / "bin" / "ffmpeg.exe", APP_DIR / "bin" / "ffmpeg"):
        if p.exists():
            return str(p)
    return "ffmpeg"


def available():
    if not (MODEL.exists() and TOKENS.exists()):
        return False
    _preload_ort()
    try:
        import sherpa_onnx  # noqa: F401
    except Exception:
        return False
    return True


def _rec():
    global _recognizer
    if _recognizer is not None:
        return _recognizer
    _preload_ort()
    import sherpa_onnx
    provider, why = "cpu", ""
    try:
        from core import gpu
        provs, why = gpu.onnx_providers()
        provider = "cuda" if "CUDAExecutionProvider" in provs else "cpu"
    except Exception:
        pass
    kwargs = dict(model=str(MODEL), tokens=str(TOKENS),
                  num_threads=max(2, min(6, (os.cpu_count() or 4) - 1)),
                  use_itn=True, language="zh", debug=False)
    try:
        _recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            provider=provider, **kwargs)
    except TypeError:
        # 老版本 sherpa 不认 provider，退回默认后端，但要留记录
        why = (why + "；" if why else "") + "sherpa 版本不支持 provider 参数"
        _recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(**kwargs)
        provider = "cpu"
    try:
        from core import gpu
        gpu.record("asr.sensevoice", "gpu" if provider != "cpu" else "cpu",
                   "gpu:" + provider if provider != "cpu" else "cpu", 0.0, why)
    except Exception:
        pass
    return _recognizer


def _to_wav(src, dst):
    cmd = [ffmpeg(), "-y", "-v", "error", "-i", str(src),
           "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", str(dst)]
    subprocess.run(cmd, capture_output=True, timeout=3600,
                   creationflags=CREATE_NO_WINDOW)
    return Path(dst).exists()


def _speech_spans(wav_path):
    """用 silencedetect 找说话段，返回 [(start, end), ...]。"""
    cmd = [ffmpeg(), "-v", "info", "-i", str(wav_path),
           "-af", "silencedetect=noise=-32dB:d=0.35", "-f", "null", "-"]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       timeout=3600, creationflags=CREATE_NO_WINDOW)
    text = (r.stderr or "") + (r.stdout or "")
    starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", text)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", text)]
    dur_m = re.search(r"Duration:\s*(\d+):(\d+):([0-9.]+)", text)
    total = 0.0
    if dur_m:
        total = int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3))
    if not starts:
        # 一直有声音（游戏实况、带 BGM 的直播）时 silencedetect 一个都找不到，
        # 不能把整条两小时素材塞给识别器：按 20 秒切开。
        spans = []
        t = 0.0
        while total and t < total - 0.05:
            spans.append((t, min(total, t + 20.0)))
            t += 20.0
        return spans

    spans = []
    cur = 0.0
    for i, s in enumerate(starts):
        if s > cur + 0.05:
            spans.append((cur, s))
        cur = ends[i] if i < len(ends) else total
    if total and total > cur + 0.05:
        spans.append((cur, total))
    # 太短的气口丢掉，太长的一段切开（识别器单段别超过 30 秒）
    out = []
    for s, e in spans:
        if e - s < 0.25:
            continue
        while e - s > 20.0:
            out.append((s, s + 20.0))
            s += 20.0
        out.append((s, e))
    return out


def _read_wav(path):
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        raw = w.readframes(n)
    import array
    a = array.array("h")
    a.frombytes(raw)
    return sr, a


def _pseudo_words(text, start, end):
    """段内按字数均分时间，给前端逐字高亮。"""
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return []
    step = max(0.01, (end - start) / len(chars))
    out = []
    for i, c in enumerate(chars):
        s = start + i * step
        out.append({"start": round(s, 2), "end": round(s + step, 2), "word": c})
    return out


def fix_hotwords(text, words):
    """把听岔的专有名词拉回来：「东东定经」→「东东电竞」。

    只处理长度 >= 3 的热词，且相似度要够高，避免把正常词改坏。
    """
    if not text or not words:
        return text
    out = text
    for w in words:
        if len(w) < 3:
            continue
        n = len(w)
        i = 0
        while i + n <= len(out):
            piece = out[i:i + n]
            if piece != w and "\u4e00" <= piece[0] <= "\u9fff":
                # 0.85 起步：4 字词差 1 个字只有 0.75，那种交给
                # AsrFixes.txt 精确替换，避免把「东电竞待」误改成「东东电竞」
                if difflib.SequenceMatcher(None, piece, w).ratio() >= 0.85:
                    out = out[:i] + w + out[i + n:]
                    i += n
                    continue
            i += 1
    return out


_FIX_SEED = (
    "# 听错的词=正确写法，一行一条，改完重新转写生效\n"
    "东东定经=东东电竞\n"
    "东东电影=东东电竞\n"
)


def apply_fixes(text):
    """用户可维护的纠错表：RefCut\\AsrFixes.txt。"""
    if not text:
        return text
    d = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut"
    f = d / "AsrFixes.txt"
    if not f.exists():
        try:
            d.mkdir(parents=True, exist_ok=True)
            f.write_text(_FIX_SEED, encoding="utf-8")
        except OSError:
            return text
    try:
        lines = f.read_text(encoding="utf-8").splitlines()
    except OSError:
        return text
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        bad, good = line.split("=", 1)
        bad, good = bad.strip(), good.strip()
        if bad and good:
            text = text.replace(bad, good)
    return text


def transcribe(path, progress=None, cancel=None, hotwords=None):
    """返回和 asr.transcribe 一样的结构。"""
    if not available():
        return {"ok": False, "error": "SenseVoice 模型不完整", "segments": []}

    tmp = Path(os.environ.get("TEMP", "/tmp")) / "refcut-asr"
    tmp.mkdir(parents=True, exist_ok=True)
    wav = tmp / ("sv_" + str(abs(hash(str(path)))) + ".wav")
    if progress:
        progress("转成 16k 音频……")
    if not _to_wav(path, wav):
        return {"ok": False, "error": "音频转换失败", "segments": []}

    try:
        spans = _speech_spans(wav)
        if progress:
            progress(f"识别中…… 共 {len(spans)} 段")
        sr, samples = _read_wav(wav)
        rec = _rec()
        segs = []
        for i, (s, e) in enumerate(spans):
            if cancel and cancel():
                return {"ok": False, "cancelled": True, "error": "已取消", "segments": []}
            a = int(s * sr)
            b = min(len(samples), int(e * sr))
            if b - a < sr * 0.15:
                continue
            chunk = [x / 32768.0 for x in samples[a:b]]
            st = rec.create_stream()
            st.accept_waveform(sr, chunk)
            rec.decode_stream(st)
            text = _TAG.sub("", (st.result.text or "")).strip()
            text = apply_fixes(text)
            text = fix_hotwords(text, hotwords)
            if not text:
                continue
            segs.append({"start": round(s, 2), "end": round(e, 2), "text": text,
                         "words": _pseudo_words(text, s, e)})
            if progress and i % 10 == 0:
                progress(f"识别 {i + 1}/{len(spans)} 段")
    finally:
        try:
            wav.unlink()
        except OSError:
            pass

    # 每句标出男声 / 女声：Whisper 和 SenseVoice 本身都不给这个信息，
    # 这里用刚解码好的采样算基频，纯本地、不加载新模型。
    try:
        from . import gender as _gender
    except Exception:
        try:
            import gender as _gender  # type: ignore
        except Exception:
            _gender = None
    if _gender is not None:
        try:
            _gender.tag_segments(samples, sr, segs)
        except Exception:
            pass

    return {"ok": True, "language": "zh", "duration": 0.0,
            "size": "sensevoice", "engine": "sensevoice",
            "segments": segs, "text": "".join(x["text"] for x in segs)}
