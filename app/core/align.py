#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中文声学强制对齐（CTC forced alignment）
========================================

为什么需要它：
    Whisper 只给段落时间，段内逐字时间是按字数均分出来的（`_pseudo_words`），
    15 秒 20 个字就是每字 0.75 秒 —— 停顿、快语速、标点全都不对。

做法：
    复用随包的 SenseVoice int8 ONNX（`sense_voice_ctc`，Apache-2.0）：

    1. 16 kHz 单声道 → Kaldi fbank 80 维 → LFR(7,6) → CMVN
    2. 按段落切音频（前后各留 150 ms），一次只跑 ≤30 秒，避免 4GB 显存和
       长输入的精度退化
    3. 取 CTC logits，用目标文本（Whisper 识别结果）做 Viterbi 强制对齐
    4. 得到每个汉字的起止帧 → 绝对时间；标点不占语音时间

没有模型、对齐失败或置信度不足时，保留原始段落，状态写 failed / unavailable，
绝不把均分时间标成 aligned。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import wave
from pathlib import Path

import numpy as np

APP_DIR = Path(__file__).resolve().parent.parent
MODEL = APP_DIR / "models" / "sensevoice" / "model.int8.onnx"
TOKENS = APP_DIR / "models" / "sensevoice" / "tokens.txt"
CACHE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut" / "cache"

LFR_M, LFR_N = 7, 6
FRAME_SHIFT = 0.01          # fbank 帧移 10 ms
FRAME_LEN = 0.025
BLANK = 0
PAD = 0.15                  # 段落前后各留 150 ms，避免切掉字头字尾
MIN_CONF = 0.35             # 句级平均置信度低于它就不算 aligned

_SESS = None
_SESS_DEV = ""
_SESS_WHY = ""
_VOCAB = None
_CMVN = None
_LAST = {}


def available():
    if not (MODEL.exists() and TOKENS.exists()):
        return False, "缺少 SenseVoice CTC 模型（app/models/sensevoice）"
    try:
        import onnxruntime  # noqa: F401
        import kaldi_native_fbank  # noqa: F401
    except Exception as exc:
        return False, f"缺少依赖：{exc}"
    return True, ""


def _vocab():
    global _VOCAB
    if _VOCAB is not None:
        return _VOCAB
    tok = {}
    for line in TOKENS.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.rstrip().rsplit(" ", 1)
        if len(parts) != 2:
            continue
        try:
            tok[int(parts[1])] = parts[0]
        except ValueError:
            continue
    _VOCAB = tok
    return tok


def _char_ids():
    """汉字/字母 → token id。SenseVoice 中文是单字 token。"""
    global _CHAR_IDS
    try:
        return _CHAR_IDS
    except NameError:
        pass
    m = {}
    for i, t in _vocab().items():
        if i in (0, 1, 2):
            continue
        if t.startswith("<|"):
            continue
        key = t[1:] if t.startswith("▁") else t
        if len(key) == 1:
            m.setdefault(key, i)
    _CHAR_IDS = m
    return m


def _cmvn():
    global _CMVN
    if _CMVN is not None:
        return _CMVN
    import onnxruntime as ort
    s = ort.InferenceSession(str(MODEL), providers=["CPUExecutionProvider"])
    meta = s.get_modelmeta().custom_metadata_map
    neg = np.array([float(x) for x in meta["neg_mean"].split(",")], np.float32)
    inv = np.array([float(x) for x in meta["inv_stddev"].split(",")], np.float32)
    _CMVN = (neg, inv)
    return _CMVN


def _session():
    """优先 DirectML，失败回落 CPU，并记录真实原因。"""
    global _SESS, _SESS_DEV, _SESS_WHY
    if _SESS is not None:
        return _SESS, _SESS_DEV, _SESS_WHY
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    try:
        opts.intra_op_num_threads = max(2, min(8, (os.cpu_count() or 4) - 1))
    except Exception:
        pass
    want = str(os.environ.get("REFCUT_ALIGN_DEVICE", "auto")).strip().lower()
    if want in ("dml", "gpu", "directml"):
        try:
            s = ort.InferenceSession(str(MODEL), opts,
                                     providers=["DmlExecutionProvider",
                                                "CPUExecutionProvider"])
            dev = "gpu:dml" if "DmlExecutionProvider" in s.get_providers() else "cpu"
            why = "" if dev != "cpu" else "DirectML 未注册，回退 CPU"
        except Exception as exc:
            s = ort.InferenceSession(str(MODEL), opts,
                                     providers=["CPUExecutionProvider"])
            dev, why = "cpu", f"DirectML 初始化失败：{exc}"
    else:
        # int8 量化算子 + DML 在本机（AMD 7650 GRE / onnxruntime 1.24）会直接
        # 触发访问冲突，进程级崩溃，try/except 兜不住。默认 CPU；需要复测时
        # 显式 REFCUT_ALIGN_DEVICE=dml，由 scripts/round94 在子进程里探测。
        s = ort.InferenceSession(str(MODEL), opts,
                                 providers=["CPUExecutionProvider"])
        dev = "cpu"
        why = "" if want == "cpu" else "默认 CPU（DML 对 int8 量化模型会崩溃，未启用）"
    _SESS, _SESS_DEV, _SESS_WHY = s, dev, why
    return s, dev, why


def reset():
    """释放 session（换模型 / 显存紧张时用）。"""
    global _SESS, _SESS_DEV, _SESS_WHY
    _SESS = None
    _SESS_DEV = _SESS_WHY = ""


def _fbank(samples, sr):
    import kaldi_native_fbank as knf
    opts = knf.FbankOptions()
    opts.frame_opts.samp_freq = sr
    opts.frame_opts.dither = 0
    opts.frame_opts.snip_edges = True
    opts.frame_opts.window_type = "povey"
    opts.mel_opts.num_bins = 80
    opts.mel_opts.low_freq = 20
    opts.mel_opts.high_freq = -400
    f = knf.OnlineFbank(opts)
    f.accept_waveform(sr, samples)
    f.input_finished()
    frames = np.stack([f.get_frame(i) for i in range(f.num_frames_ready)])
    return frames


def _lfr(frames):
    T = frames.shape[0]
    if T == 0:
        return np.zeros((0, 560), np.float32)
    left = (LFR_M - 1) // 2
    pad = np.repeat(frames[:1], left, axis=0)
    a = np.concatenate([pad, frames], axis=0)
    out = []
    for i in range(int(np.ceil(T / LFR_N))):
        seg = a[i * LFR_N: i * LFR_N + LFR_M]
        if seg.shape[0] < LFR_M:
            seg = np.concatenate([seg, np.repeat(seg[-1:], LFR_M - seg.shape[0],
                                                 axis=0)], axis=0)
        out.append(seg.reshape(-1))
    return np.stack(out).astype(np.float32)


def _emissions(samples, sr=16000):
    """一段音频 → CTC log 概率 (T, V)。"""
    sess, dev, _ = _session()
    neg, inv = _cmvn()
    feats = (_lfr(_fbank(samples, sr)) + neg) * inv
    if feats.shape[0] == 0:
        return None, dev
    lo = sess.run(None, {
        "x": feats[None],
        "x_length": np.array([feats.shape[0]], np.int32),
        "language": np.array([3], np.int32),      # zh
        "text_norm": np.array([15], np.int32),    # without itn
    })[0][0]
    lo = lo.astype(np.float64)
    lo -= lo.max(axis=1, keepdims=True)
    np.exp(lo, out=lo)
    lo /= lo.sum(axis=1, keepdims=True)
    return np.log(lo + 1e-12), dev


def _viterbi(logp, targets):
    """CTC 强制对齐：返回 (spans, complete)。

    spans 是已覆盖 token 的 [起帧, 止帧)；文本比音频长时允许只覆盖前半段，
    由调用方把没覆盖到的字标成 pseudo，绝不编造精确时间。
    """
    T = logp.shape[0]
    if not targets or T < len(targets):
        return None, False
    ext = [BLANK]
    for t in targets:
        ext += [t, BLANK]
    L = len(ext)
    NEG = -1e30
    alpha = np.full((T, L), NEG)
    back = np.zeros((T, L), np.int8)
    alpha[0, 0] = logp[0, BLANK]
    if L > 1:
        alpha[0, 1] = logp[0, ext[1]]
    ext_arr = np.array(ext)
    allow_skip = np.zeros(L, bool)
    if L > 2:
        allow_skip[2:] = (ext_arr[2:] != BLANK) & (ext_arr[2:] != ext_arr[:-2])
    for t in range(1, T):
        prev = alpha[t - 1]
        stay = prev
        step1 = np.concatenate(([NEG], prev[:-1]))
        step2 = np.where(allow_skip, np.concatenate(([NEG, NEG], prev[:-2])), NEG)
        cand = np.stack([stay, step1, step2])
        pick = cand.argmax(axis=0)
        alpha[t] = cand[pick, np.arange(L)] + logp[t, ext_arr]
        back[t] = pick
    last = alpha[T - 1]
    s = int(np.argmax(last))
    # 结尾可能停在静音尾；只要最后两个状态（末 token / 末 blank）不是明显
    # 更差，就优先认为整句都被覆盖。
    for cand in (L - 1, L - 2):
        if 0 <= cand < L and last[cand] > last[s] - 8.0:
            s = cand
            break
    if last[s] <= NEG / 2:
        return None, False
    path = [0] * T
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(back[t, s])
    spans = []
    idx = 0
    for k in range(1, L, 2):
        while idx < T and path[idx] != k:
            idx += 1
        if idx >= T:
            break
        a = idx
        while idx + 1 < T and path[idx + 1] == k:
            idx += 1
        spans.append((a, idx + 1))
    return spans, len(spans) == len(targets)


_PUNCT = set("，。！？、；：“”‘’（）《》…—,.!?;:\"'()[]{}<>~· \t\n\r")


def _cancelled(cancel):
    """兼容 threading.Event、Event.is_set 和普通无参回调。"""
    if cancel is None:
        return False
    try:
        if hasattr(cancel, "is_set") and callable(getattr(cancel, "is_set")):
            return bool(cancel.is_set())
        if callable(cancel):
            return bool(cancel())
    except Exception:
        return False
    return False


def _label_pseudo(seg):
    """失败段的旧均分时间必须自报 pseudo，不能混进 ctc。"""
    for w in seg.get("words") or []:
        if not w.get("alignmentMethod"):
            w["alignmentMethod"] = "pseudo"


def _targets(text):
    """文本 → [(char, token_id or None)]；标点单独标记，不参与 CTC。"""
    ids = _char_ids()
    out = []
    for ch in text:
        if ch in _PUNCT or ch.isspace():
            out.append((ch, None))
            continue
        tid = ids.get(ch)
        out.append((ch, tid))
    return out


def _frame_time(i):
    return max(0.0, (i * LFR_N - (LFR_M - 1) // 2) * FRAME_SHIFT)


def _audio_fp(path):
    try:
        st = Path(path).stat()
        return f"{Path(path).name}:{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return str(path)


def _cache_path(key):
    h = hashlib.sha1(key.encode("utf-8", "ignore")).hexdigest()[:24]
    return CACHE / f"align_{h}.json"


def align_segments(audio_path, segments, cancel=None, source=None,
                   progress=None, use_cache=True):
    """给 segments 补真实逐字时间。

    audio_path: 16 kHz 单声道 wav（asr_gpu 已经转好）
    source:     原始素材路径，仅用于缓存键
    返回 metadata（写进 ASR 结果）；segments 原地修改。
    """
    global _LAST
    ok, why = available()
    meta = {"engine": "sensevoice-ctc", "model": MODEL.name,
            "device": "", "segments": len(segments or []),
            "aligned": 0, "partial": 0, "failed": 0,
            "duration": 0.0, "cacheHits": 0, "error": ""}
    if not ok:
        for s in segments or []:
            s["alignmentStatus"] = "unavailable"
            s["alignmentMethod"] = "pseudo"
        meta.update({"error": why, "status": "unavailable"})
        _LAST = meta
        return meta
    try:
        w = wave.open(str(audio_path), "rb")
        sr = w.getframerate()
        total = w.getnframes()
        raw = np.frombuffer(w.readframes(total), dtype=np.int16)
        w.close()
    except Exception as exc:
        for s in segments or []:
            s["alignmentStatus"] = "unavailable"
            s["alignmentMethod"] = "pseudo"
        meta.update({"error": f"读音频失败：{exc}", "status": "unavailable"})
        _LAST = meta
        return meta
    samples = raw.astype(np.float32) * 32768.0
    dur = len(samples) / float(sr)
    meta["duration"] = round(dur, 2)
    meta["audioFingerprint"] = _audio_fp(source or audio_path)
    device = ""
    t0 = time.perf_counter()
    for n, seg in enumerate(segments or []):
        if _cancelled(cancel):
            meta["error"] = "已取消"
            meta["status"] = "partial"
            meta["cancelled"] = True
            break
        text = (seg.get("text") or "").strip()
        pairs = _targets(text)
        words = [{"text": ch, "word": ch} for ch, _ in pairs]
        ids = [tid for _, tid in pairs if tid is not None]
        if not text or not ids:
            seg["words"] = seg.get("words") or []
            seg["alignmentStatus"] = "failed"
            seg["alignmentMethod"] = "none" if not text else "pseudo"
            _label_pseudo(seg)
            meta["failed"] += 1
            continue
        a = max(0.0, float(seg["start"]) - PAD)
        b = min(dur, float(seg["end"]) + PAD)
        if b - a < 0.25:
            seg["alignmentStatus"] = "failed"
            seg["alignmentMethod"] = "pseudo"
            _label_pseudo(seg)
            meta["failed"] += 1
            continue
        key = json.dumps({
            "v": 1, "audio": _audio_fp(source or audio_path),
            "model": f"{MODEL.name}:{MODEL.stat().st_size}:{MODEL.stat().st_mtime_ns}",
            "a": round(a, 3), "b": round(b, 3), "text": text,
            "lfr": [LFR_M, LFR_N]}, ensure_ascii=False, sort_keys=True)
        cp = _cache_path(key)
        spans, confs = None, None
        if use_cache and cp.exists():
            try:
                c = json.loads(cp.read_text(encoding="utf-8"))
                spans, confs = c.get("spans"), c.get("conf")
                if spans:
                    meta["cacheHits"] += 1
                else:
                    spans = None
            except Exception:
                spans = None
        if spans is None:
            chunk = samples[int(a * sr): int(b * sr)]
            logp, device = _emissions(chunk, sr)
            if logp is None:
                seg["alignmentStatus"] = "failed"
                seg["alignmentMethod"] = "pseudo"
                _label_pseudo(seg)
                meta["failed"] += 1
                continue
            spans, complete = _viterbi(logp, ids)
            if not spans:
                seg["alignmentStatus"] = "failed"
                seg["alignmentMethod"] = "pseudo"
                _label_pseudo(seg)
                meta["failed"] += 1
                continue
            confs = []
            for k, (f0, f1) in enumerate(spans):
                p = np.exp(logp[f0:f1, ids[k]])
                confs.append(round(float(p.mean()), 4))
            try:
                CACHE.mkdir(parents=True, exist_ok=True)
                cp.write_text(json.dumps({"spans": spans, "conf": confs,
                                          "a": a, "b": b, "text": text},
                                         ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        complete = len(spans) == len(ids)
        # 帧 → 绝对时间
        times = [(_frame_time(f0) + a, _frame_time(f1) + a) for f0, f1 in spans]
        ki = 0
        prev_end = float(seg["start"])
        out = []
        used = 0
        # 没被声学覆盖到的尾部字（通常是 Whisper 多写/幻觉）按剩余时间均分，
        # 每个字自己标 pseudo，句子标 partial —— 不冒充 aligned。
        rest = len(ids) - len(spans)
        tail_start = times[-1][1] if times else float(seg["start"])
        tail_end = max(tail_start + 0.05, float(seg["end"]))
        tail_step = (tail_end - tail_start) / rest if rest > 0 else 0.0
        tail_i = 0
        for ch, tid in pairs:
            if tid is None:
                out.append({"word": ch, "text": ch,
                            "start": round(prev_end, 3), "end": round(prev_end, 3),
                            "confidence": 0.0, "alignmentMethod": "punctuation"})
                continue
            if ki >= len(spans):
                s0 = tail_start + tail_i * tail_step
                s1 = s0 + tail_step
                tail_i += 1
                out.append({"word": ch, "text": ch,
                            "start": round(s0, 3), "end": round(s1, 3),
                            "confidence": None, "alignmentMethod": "pseudo"})
                prev_end = s1
                continue
            s0, s1 = times[ki]
            s0 = max(float(seg["start"]), min(s0, float(seg["end"])))
            s1 = max(s0 + 0.02, min(s1, float(seg["end"])))
            prev_end = s1
            out.append({"word": ch, "text": ch,
                        "start": round(s0, 3), "end": round(s1, 3),
                        "confidence": confs[ki] if confs else None,
                        "alignmentMethod": "ctc"})
            ki += 1
            used += 1
        seg["words"] = out
        # 短语级：中文没有空格，这里按标点和 ≥350ms 停顿分组。
        # 不是语言学分词，但对字幕断行 / Agent 定位够用。
        phrases = []
        buf = []
        for w in out:
            if w.get("alignmentMethod") == "punctuation":
                if buf:
                    phrases.append({"text": "".join(x["text"] for x in buf),
                                    "start": buf[0]["start"], "end": buf[-1]["end"]})
                    buf = []
                continue
            if buf and float(w["start"]) - float(buf[-1]["end"]) >= 0.35:
                phrases.append({"text": "".join(x["text"] for x in buf),
                                "start": buf[0]["start"], "end": buf[-1]["end"]})
                buf = []
            buf.append(w)
        if buf:
            phrases.append({"text": "".join(x["text"] for x in buf),
                            "start": buf[0]["start"], "end": buf[-1]["end"]})
        seg["phrases"] = phrases
        vals = [w["confidence"] for w in out if w.get("alignmentMethod") == "ctc"
                and w.get("confidence") is not None]
        mean_conf = float(np.mean(vals)) if vals else 0.0
        seg["alignmentConfidence"] = round(mean_conf, 4)
        seg["alignmentMethod"] = "ctc" if used else "pseudo"
        if used == len(ids) and mean_conf >= MIN_CONF:
            seg["alignmentStatus"] = "aligned"
            meta["aligned"] += 1
        elif used >= max(1, int(len(ids) * 0.5)):
            seg["alignmentStatus"] = "partial"
            meta["partial"] += 1
        else:
            seg["alignmentStatus"] = "failed"
            meta["failed"] += 1
        if progress and n % 10 == 0:
            progress(f"对齐 {n + 1}/{len(segments)} 段……")
    meta["device"] = device or _SESS_DEV or "cpu"
    meta["seconds"] = round(time.perf_counter() - t0, 3)
    if not meta.get("cancelled"):
        meta["status"] = ("aligned" if meta["failed"] == 0 and meta["partial"] == 0
                          else "partial" if meta["aligned"] else "failed")
    try:
        from core import gpu as _gpu
        _gpu.record("asr.align", "auto", _SESS_DEV or "cpu", meta["seconds"],
                    _SESS_WHY, segments=meta["segments"], model=MODEL.name,
                    aligned=meta["aligned"], partial=meta["partial"],
                    failed=meta["failed"], cacheHits=meta["cacheHits"])
    except Exception:
        pass
    _LAST = meta
    return meta


def last_meta():
    return dict(_LAST)
