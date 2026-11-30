# -*- coding: utf-8 -*-
"""Paraformer-large 转录（阿里达摩院，工业界部署最广的中文离线模型）。

比 SenseVoice 慢一点点，但长句更稳、口音更抗；配 CT-Punc 补标点。
模型不随安装包走时，第一次用会自动从镜像下（core.models.ensure）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
def _model_dir(name):
    """先看用户目录（后下载的），再看安装目录（随包的）。"""
    user = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut" / "models" / name
    if (user / "model.int8.onnx").exists() or (user / "model.onnx").exists():
        return user
    return APP_DIR / "models" / name


MODEL_DIR = _model_dir("paraformer")
PUNC_DIR = _model_dir("ct-punc")
MODEL = MODEL_DIR / "model.int8.onnx"
TOKENS = MODEL_DIR / "tokens.txt"
PUNC_MODEL = PUNC_DIR / "model.onnx"

_recognizer = None
_punc = None


def _preload_ort():
    try:
        from core.asr_sense import _preload_ort as pre
    except Exception:
        try:
            from asr_sense import _preload_ort as pre  # type: ignore
        except Exception:
            return
    pre()


def available():
    """模型不全就返回 False，调用方回退到 SenseVoice。"""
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
    kwargs = dict(paraformer=str(MODEL), tokens=str(TOKENS),
                  num_threads=max(2, min(8, (os.cpu_count() or 4) - 1)),
                  sample_rate=16000, feature_dim=80,
                  decoding_method="greedy_search")
    try:
        _recognizer = sherpa_onnx.OfflineRecognizer.from_paraformer(
            provider=provider, **kwargs)
    except TypeError:
        why = (why + "；" if why else "") + "sherpa 版本不支持 provider 参数"
        _recognizer = sherpa_onnx.OfflineRecognizer.from_paraformer(**kwargs)
        provider = "cpu"
    try:
        from core import gpu
        gpu.record("asr.paraformer", "gpu" if provider != "cpu" else "cpu",
                   "gpu:" + provider if provider != "cpu" else "cpu", 0.0, why)
    except Exception:
        pass
    return _recognizer


def _punctuator():
    global _punc
    if _punc is not None:
        return _punc or None
    if not PUNC_MODEL.exists():
        _punc = False
        return None
    try:
        import sherpa_onnx
        mc = sherpa_onnx.OfflinePunctuationModelConfig(
            ct_transformer=str(PUNC_MODEL), num_threads=2)
        _punc = sherpa_onnx.OfflinePunctuation(sherpa_onnx.OfflinePunctuationConfig(mc))
        return _punc
    except Exception:
        _punc = False
        return None


def transcribe(path, progress=None, cancel=None, hotwords=None):
    """返回结构和 asr_sense.transcribe 一致。"""
    if available():
        helpers = _helpers()
    else:
        # 模型不在：先自动下一次（227 MB），再继续
        try:
            from core import models as _models
        except Exception:
            import models as _models  # type: ignore
        if progress:
            progress("下载 Paraformer 模型（约 227 MB）……")
        r = _models.ensure("paraformer", progress=progress)
        if not r.get("ok") or not available():
            return {"ok": False, "error": r.get("error") or "Paraformer 模型不完整",
                    "segments": []}
        helpers = _helpers()

    S = helpers
    tmp = Path(os.environ.get("TEMP", "/tmp")) / "refcut-asr"
    tmp.mkdir(parents=True, exist_ok=True)
    wav = tmp / ("pf_" + str(abs(hash(str(path)))) + ".wav")
    if progress:
        progress("转成 16k 音频……")
    if not S._to_wav(path, wav):
        return {"ok": False, "error": "音频转换失败", "segments": []}

    try:
        spans = S._speech_spans(wav)
        if progress:
            progress(f"识别中…… 共 {len(spans)} 段")
        sr, samples = S._read_wav(wav)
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
            text = (st.result.text or "").strip()
            text = S.apply_fixes(text)
            text = S.fix_hotwords(text, hotwords)
            if not text:
                continue
            segs.append({"start": round(s, 2), "end": round(e, 2), "text": text,
                         "words": S._pseudo_words(text, s, e)})
            if progress and i % 10 == 0:
                progress(f"识别 {i + 1}/{len(spans)} 段")
    finally:
        try:
            wav.unlink()
        except OSError:
            pass

    # 缺标点就补一遍（CT-Punc 不在时保持原样，不阻塞转写）
    punc = _punctuator()
    if punc is not None:
        try:
            for seg in segs:
                seg["text"] = punc.add_punctuation(seg["text"])
                seg["words"] = S._pseudo_words(seg["text"], seg["start"], seg["end"])
        except Exception:
            pass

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
            "size": "paraformer", "engine": "paraformer",
            "segments": segs, "text": "".join(x["text"] for x in segs)}


def _helpers():
    try:
        from core import asr_sense as S
    except Exception:
        import asr_sense as S  # type: ignore
    return S
