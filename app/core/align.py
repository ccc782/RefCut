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
import math
import os
import re
import sys
import time
import wave
from pathlib import Path

import numpy as np

try:
    from core.alignmeta import PUNCT as _PUNCT, norm_words
except ImportError:  # 直接以脚本方式跑 core/align.py 时
    from alignmeta import PUNCT as _PUNCT, norm_words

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

# 字符分类：unsupported 绝不能伪装成 punctuation。
CHAR_PUNCT = "punctuation"
CHAR_SPACE = "whitespace"
CHAR_SUPPORTED = "supported"
CHAR_UNSUPPORTED = "unsupported"

# 改对齐算法、特征或阈值时必须动它，否则旧缓存会冒充新结果。
# 第 97 轮：缓存键里的模型/词表指纹从 20 位截断改为完整 SHA256，
# 键语义变了，版本必须跟着走，旧缓存自然失效。
ALGO_VERSION = "ctc-align-4"
# 音频预处理实现版本：fbank 参数、LFR、增益、CMVN 规则任何一处变了都要动。
PREPROC_VERSION = "fbank80-lfr7x6-povey-20-400-nodither-gain32768-cmvn-sess-v1"
FP_VERSION = 4
FP_CHUNK = 1 << 20

# 字符级异常检测阈值。只报警，不直接判失败。
DEFAULT_CHECKS = {
    "seg_slack": 0.25,        # 允许超出 segment 边界的余量（秒）
    "min_ctc": 0.010,         # 单字短于 10 ms 只 warning
    "max_ctc": 0.450,         # 单字长于 450 ms 只 warning（拖音/连读）
    "overlap": 0.050,         # 相邻 CTC 字允许 50 ms 内重叠
    "same_point_eps": 0.002,  # 起点差小于 2 ms 视为挤在同一点
    "cluster_max": 6,         # 连续 >6 个字同起点判 invalid
    "edge_window": 0.10,      # 贴 segment 首尾 100 ms 视为贴边
    "edge_ratio": 0.50,       # 超过一半 CTC 字贴边判 warning
    "overlap_ratio": 0.50,    # 重叠超过较短字的一半判 warning（连读允许小重叠）
    "order_eps": 1e-3,        # 起点回退超过 1 ms 判时间乱序
}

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
    # 复用对齐会话，避免为了读 metadata 再加载一次 239 MB 模型。
    s, _, _ = _session()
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
    global _SESS, _SESS_DEV, _SESS_WHY, _VOCAB, _CMVN
    _SESS = None
    _SESS_DEV = _SESS_WHY = ""
    _VOCAB = None
    _CMVN = None
    # _CHAR_IDS 是按词表懒加载的，tokens 换了必须一起清。
    globals().pop("_CHAR_IDS", None)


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
    seg["words"] = [norm_words([w])[0] for w in seg.get("words") or []]


def _mark_failed(seg, reason, n_supported=0, n_unsupported=0,
                 n_punct=0, n_space=0):
    """失败也把状态写全，别让统计脚本靠猜。"""
    seg["alignmentStatus"] = "failed"
    seg["alignmentReason"] = reason
    seg["alignmentMethod"] = "none" if reason == "empty_text" else "pseudo"
    seg["alignmentChars"] = {
        "supported": n_supported, "ctc": 0, "pseudo": n_supported,
        "unsupported": n_unsupported,
        "punctuation": n_punct, "whitespace": n_space,
    }
    _label_pseudo(seg)


def _targets(text):
    """文本 → [(char, token_id, kind)]。

    kind 只有四种：punctuation / whitespace / supported / unsupported。
    词表里没有的字必须标 unsupported，不能塞进标点分支。
    """
    ids = _char_ids()
    out = []
    for ch in text:
        if ch.isspace():
            out.append((ch, None, CHAR_SPACE))
            continue
        if ch in _PUNCT:
            out.append((ch, None, CHAR_PUNCT))
            continue
        tid = ids.get(ch)
        if tid is None:
            out.append((ch, None, CHAR_UNSUPPORTED))
        else:
            out.append((ch, tid, CHAR_SUPPORTED))
    return out


def _frame_time(i):
    return max(0.0, (i * LFR_N - (LFR_M - 1) // 2) * FRAME_SHIFT)


def _sha256_stream(path, chunk=FP_CHUNK):
    """整文件流式 SHA256。不把文件读进内存，3 小时素材也只占一个块。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(chunk), b""):
            h.update(blk)
    return h.hexdigest()


def _file_fp(path, full=True):
    """整文件内容指纹（全量 SHA256）。

    第 95 轮是"头/中/尾各 1 MB"抽样，改动落在采样块之间就会误命中。
    第 96 轮起模型、词表这类小文件一律全量；``full`` 参数保留只为兼容
    老调用点，传 False 也仍然是全量。

    第 97 轮：返回 **完整 64 位十六进制** SHA256。此前截断到前 20 位，
    模型/词表后段字节变化在缓存键上无法区分。截断只保留在给人看的
    ``_fp_id`` 一行里（前 16 位），缓存键与 meta 里一律用完整值。
    """
    try:
        p = Path(path)
        size = p.stat().st_size
        return f"{p.name}:{size}:{_sha256_stream(p)}"
    except OSError:
        return str(path)


def _wav_fingerprint(path):
    """对真正送进 CTC 的 WAV 做完整指纹。

    只哈希 PCM 采样（wave.readframes 流式读），不哈希 RIFF 头：同一段
    音频换封装不该让缓存失效；采样率、声道、位深单独进 key。
    """
    p = Path(path)
    with wave.open(str(p), "rb") as w:
        sr = w.getframerate()
        channels = w.getnchannels()
        width = w.getsampwidth()
        frames = w.getnframes()
        h = hashlib.sha256()
        while True:
            blk = w.readframes(FP_CHUNK)
            if not blk:
                break
            h.update(blk)
    return {"sha256": h.hexdigest(), "sr": sr, "channels": channels,
            "sampleWidth": width, "frames": frames,
            "gain": "int16/32768", "preprocess": PREPROC_VERSION,
            "version": FP_VERSION}


def _fp_id(fp):
    """指纹 → 便于人看的一行（前 16 位 + 采样参数）。"""
    return (f"wav:{fp['sr']}Hz/{fp['channels']}ch/"
            f"{fp['sampleWidth'] * 8}bit:{fp['sha256'][:16]}")


def _audio_fp(path):
    """兼容第 94/95 轮调用点：返回实际 WAV 的内容指纹字符串。"""
    try:
        return _fp_id(_wav_fingerprint(path))
    except (OSError, wave.Error):
        return str(path)


def _cache_path(key):
    h = hashlib.sha1(key.encode("utf-8", "ignore")).hexdigest()[:24]
    return CACHE / f"align_{h}.json"


def _load_cache(cp, text, key=None):
    """读缓存前先验结构；坏了就当没命中，不能把转写拖挂。

    ``key`` 是完整缓存键（含音频 SHA256 / 模型 / 词表 / 预处理 / 算法
    版本）。第 96 轮起不再只比文本：任何一项变了都必须失效。
    """
    try:
        c = json.loads(cp.read_text(encoding="utf-8"))
        if c.get("v") != ALGO_VERSION or c.get("text") != text:
            return None
        if key is not None and c.get("key") != key:
            return None
        raw = c.get("spans")
        if not isinstance(raw, list) or not raw:
            return None
        spans = []
        for pair in raw:
            if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
                return None
            f0, f1 = int(pair[0]), int(pair[1])
            if f0 < 0 or f1 <= f0:
                return None
            spans.append((f0, f1))
        conf = c.get("conf")
        if conf is not None:
            if not isinstance(conf, list) or len(conf) != len(spans):
                return None
            conf = [float(x) for x in conf]
        return spans, conf
    except Exception:
        return None


def check_words(seg, audio_duration=None, thresholds=None):
    """字符级质量检查。返回 [{index,char,level,reason,...}]。

    warning 只提示；invalid 表示时间戳/状态已经不可信。调用方按需
    把 aligned 降为 partial，不直接判整句失败。
    """
    th = dict(DEFAULT_CHECKS)
    if thresholds:
        th.update(thresholds)
    words = seg.get("words") or []
    seg_start = float(seg.get("start", 0.0))
    seg_end = float(seg.get("end", 0.0))
    seg_status = seg.get("alignmentStatus")
    issues = []
    prev_ctc_end = None
    same_run = 0
    prev_start = None
    ctc_total = 0
    ctc_edge = 0

    def add(i, ch, level, reason, **kw):
        issues.append({"index": i, "char": ch, "level": level,
                       "reason": reason, **kw})

    for i, w in enumerate(words):
        ch = w.get("text") or w.get("word") or ""
        method = w.get("alignmentMethod") or ""
        s, e = w.get("start"), w.get("end")
        if s is None or e is None:
            add(i, ch, "invalid", "missing_time")
            continue
        try:
            s, e = float(s), float(e)
        except (TypeError, ValueError):
            add(i, ch, "invalid", "bad_time_type")
            continue
        if not (math.isfinite(s) and math.isfinite(e)):
            add(i, ch, "invalid", "non_finite_time", start=str(s), end=str(e))
            continue
        if e < s - 1e-6:
            add(i, ch, "invalid", "end_before_start", start=s, end=e)
        zero_ok = (method == "pseudo" and w.get("alignmentStatus") == "failed")
        if (method not in (CHAR_PUNCT, CHAR_SPACE, "unsupported")
                and not zero_ok and e <= s + 1e-9):
            add(i, ch, "invalid", "non_positive_duration", start=s, end=e)
        if s < -0.05:
            add(i, ch, "invalid", "negative_start", start=s, end=e)
        if audio_duration is not None and e > float(audio_duration) + 0.1:
            add(i, ch, "invalid", "out_of_audio", start=s, end=e,
                audio=str(round(float(audio_duration), 3)))
        if s < seg_start - th["seg_slack"] or e > seg_end + th["seg_slack"]:
            add(i, ch, "invalid", "out_of_segment", start=s, end=e,
                segment=[round(seg_start, 3), round(seg_end, 3)])
        if prev_start is not None and s < prev_start - th["order_eps"]:
            add(i, ch, "invalid", "start_regress", start=s,
                prev_start=round(prev_start, 3))
        # 同一字符同一时间重复出现：多半是拼接/重排时复制了一份。
        prev_w = words[i - 1] if i > 0 else None
        if isinstance(prev_w, dict):
            try:
                ps, pe = float(prev_w["start"]), float(prev_w["end"])
            except (KeyError, TypeError, ValueError):
                ps = pe = None
            # 只有两个都有真实时长、又落在同一帧区间时才算异常；
            # "APP" 这种文本本身就重复的字 + 10 ms 帧量化是正常现象，报 warning。
            if (ps is not None and (prev_w.get("text") or prev_w.get("word")) == ch
                    and abs(ps - s) < 1e-6 and abs(pe - e) < 1e-6
                    and e > s + 1e-9):
                add(i, ch, "warning", "duplicate_span", start=s, end=e)

        if method in (CHAR_PUNCT, CHAR_SPACE):
            if e - s > 1e-6:
                add(i, ch, "invalid", "punct_has_duration", start=s, end=e)
            prev_start = None
            same_run = 0
            continue
        if method == "unsupported":
            if w.get("alignmentStatus") != CHAR_UNSUPPORTED:
                add(i, ch, "invalid", "unsupported_not_marked")
            if e - s > 1e-6:
                add(i, ch, "invalid", "unsupported_has_duration", start=s, end=e)
            if w.get("confidence") is not None:
                add(i, ch, "invalid", "unsupported_has_confidence")
            prev_start = None
            same_run = 0
            continue
        if method == "ctc":
            ctc_total += 1
            if w.get("alignmentStatus") == CHAR_UNSUPPORTED:
                add(i, ch, "invalid", "unsupported_as_ctc")
            dur = e - s
            if dur < th["min_ctc"]:
                add(i, ch, "warning", "too_short", start=s, end=e,
                    duration=round(dur, 4))
            if dur > th["max_ctc"]:
                add(i, ch, "warning", "too_long", start=s, end=e,
                    duration=round(dur, 4))
            if prev_ctc_end is not None and s < prev_ctc_end - th["overlap"]:
                add(i, ch, "warning", "overlap_prev",
                    start=s, prev_end=round(prev_ctc_end, 3))
            if prev_ctc_end is not None and s < prev_ctc_end - th["overlap"]:
                ov = prev_ctc_end - s
                if ov > th["overlap_ratio"] * max(1e-3, dur):
                    add(i, ch, "warning", "overlap_large",
                        start=s, overlap=round(ov, 3), duration=round(dur, 3))
            if s <= seg_start + th["edge_window"] or e >= seg_end - th["edge_window"]:
                ctc_edge += 1
            prev_ctc_end = e
            if prev_start is not None and abs(s - prev_start) <= th["same_point_eps"]:
                same_run += 1
                if same_run >= th["cluster_max"]:
                    add(i, ch, "invalid", "same_start_cluster",
                        start=s, run=same_run + 1)
            else:
                same_run = 0
            prev_start = s
            continue
        if method == "pseudo":
            if w.get("confidence") is not None:
                add(i, ch, "warning", "pseudo_has_confidence")
            if not (w.get("estimatedTime") or w.get("alignmentStatus") in
                    ("pseudo", "failed", "partial")):
                add(i, ch, "warning", "pseudo_not_marked")
            prev_start = None
            same_run = 0
            continue
        add(i, ch, "invalid", "unknown_method", method=method)

    # 文本 ↔ 字符一一对应：缺字/多字/错位都要报出来，不能只看时间。
    src = "".join(ch for ch in str(seg.get("text") or "") if not ch.isspace())
    got = "".join((w.get("text") or w.get("word") or "")
                  for w in words if not (w.get("text") or w.get("word") or "").isspace())
    if src and got != src:
        if len(got) != len(src):
            add(-1, "", "invalid", "word_count_mismatch",
                text_chars=len(src), word_chars=len(got))
        else:
            add(-1, "", "invalid", "text_mismatch",
                text=src[:40], words=got[:40])
    if seg_status == "aligned":
        bad = [w for w in words if w.get("alignmentMethod") in
               ("pseudo", "unsupported")]
        if bad:
            add(-1, "", "invalid", "aligned_with_non_ctc")
        if ctc_total and ctc_edge / ctc_total > th["edge_ratio"]:
            add(-1, "", "warning", "mostly_at_segment_edges",
                edge=ctc_edge, total=ctc_total)
    return issues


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
    # 指纹必须来自真正送进 CTC 的 WAV，不是 source 视频。流式 SHA256，
    # 每次调用只做一遍；6 GB 源视频完全不读。
    try:
        wavfp = _wav_fingerprint(audio_path)
    except (OSError, wave.Error) as exc:
        for s in segments or []:
            s["alignmentStatus"] = "unavailable"
            s["alignmentMethod"] = "pseudo"
        meta.update({"error": f"读音频指纹失败：{exc}", "status": "unavailable"})
        _LAST = meta
        return meta
    afp = _fp_id(wavfp)
    mfp = _file_fp(MODEL)
    tfp = _file_fp(TOKENS)
    meta["audioFingerprint"] = afp
    meta["audioSha256"] = wavfp["sha256"]
    meta["audioFormat"] = {"sr": wavfp["sr"], "channels": wavfp["channels"],
                           "sampleWidth": wavfp["sampleWidth"],
                           "frames": wavfp["frames"],
                           "preprocess": wavfp["preprocess"]}
    meta["modelFingerprint"] = mfp
    meta["tokensFingerprint"] = tfp
    meta["algo"] = ALGO_VERSION
    meta["preprocess"] = PREPROC_VERSION
    meta["cache"] = {"hits": 0, "misses": 0, "reasons": {}}
    meta["issues"] = {"warning": 0, "invalid": 0}
    meta["unsupportedChars"] = 0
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
        ids = [tid for _, tid, kind in pairs if kind == CHAR_SUPPORTED]
        n_unsupported = sum(1 for _, _, k in pairs if k == CHAR_UNSUPPORTED)
        n_punct = sum(1 for _, _, k in pairs if k == CHAR_PUNCT)
        n_space = sum(1 for _, _, k in pairs if k == CHAR_SPACE)
        meta["unsupportedChars"] += n_unsupported
        if not text or not ids:
            seg["words"] = seg.get("words") or []
            _mark_failed(seg, "empty_text" if not text else "no_supported_chars",
                         len(ids), n_unsupported, n_punct, n_space)
            meta["failed"] += 1
            continue
        a = max(0.0, float(seg["start"]) - PAD)
        b = min(dur, float(seg["end"]) + PAD)
        if b - a < 0.25:
            _mark_failed(seg, "segment_too_short", len(ids), n_unsupported,
                         n_punct, n_space)
            meta["failed"] += 1
            continue
        key = json.dumps({
            "v": ALGO_VERSION,
            # 第 96 轮：缓存键 = 实际 WAV 的完整 SHA256 + 采样参数 +
            # 预处理实现版本 + 模型全量指纹 + 词表全量指纹 + 算法版本。
            "audio": wavfp["sha256"],
            "sr": wavfp["sr"], "ch": wavfp["channels"],
            "sw": wavfp["sampleWidth"], "frames": wavfp["frames"],
            "preproc": PREPROC_VERSION, "fpver": FP_VERSION,
            "model": mfp, "tokens": tfp,
            "pad": PAD, "minConf": MIN_CONF,
            "a": round(a, 3), "b": round(b, 3), "text": text,
            "lfr": [LFR_M, LFR_N]}, ensure_ascii=False, sort_keys=True)
        cp = _cache_path(key)
        spans, confs = None, None
        if use_cache and cp.exists():
            got = _load_cache(cp, text, key)
            if got:
                spans, confs = got
                meta["cacheHits"] += 1
                meta["cache"]["hits"] += 1
            else:
                meta["cacheMisses"] = meta.get("cacheMisses", 0) + 1
                meta["cache"]["misses"] += 1
                meta["cache"]["reasons"]["stale_or_corrupt"] = (
                    meta["cache"]["reasons"].get("stale_or_corrupt", 0) + 1)
        elif use_cache:
            meta["cache"]["misses"] += 1
            meta["cache"]["reasons"]["absent"] = (
                meta["cache"]["reasons"].get("absent", 0) + 1)
        if spans is None:
            chunk = samples[int(a * sr): int(b * sr)]
            logp, device = _emissions(chunk, sr)
            if logp is None:
                _mark_failed(seg, "emission_failed", len(ids), n_unsupported,
                             n_punct, n_space)
                meta["failed"] += 1
                continue
            spans, complete = _viterbi(logp, ids)
            if not spans:
                _mark_failed(seg, "no_viterbi_path", len(ids), n_unsupported,
                             n_punct, n_space)
                meta["failed"] += 1
                continue
            confs = []
            for k, (f0, f1) in enumerate(spans):
                p = np.exp(logp[f0:f1, ids[k]])
                confs.append(round(float(p.mean()), 4))
            try:
                CACHE.mkdir(parents=True, exist_ok=True)
                cp.write_text(json.dumps({"v": ALGO_VERSION, "spans": spans,
                                          "conf": confs, "a": a, "b": b,
                                          "text": text, "key": key},
                                         ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        complete = len(spans) == len(ids)
        # 帧 → 绝对时间
        seg_s = float(seg["start"])
        seg_e = float(seg["end"])
        times = [(max(seg_s, min(_frame_time(f0) + a, seg_e)),
                  max(seg_s, min(_frame_time(f1) + a, seg_e)))
                 for f0, f1 in spans]
        ki = 0
        prev_end = seg_s
        out = []
        used = 0
        # 没被声学覆盖到的尾部字（通常是 Whisper 多写/幻觉）按剩余时间均分，
        # 每个字自己标 pseudo，句子标 partial —— 不冒充 aligned。
        rest = len(ids) - len(spans)
        tail_start = times[-1][1] if times else seg_s
        tail_start = max(seg_s, min(tail_start, seg_e))
        tail_end = seg_e
        tail_step = max(0.0, (tail_end - tail_start)) / rest if rest > 0 else 0.0
        tail_i = 0
        for ch, tid, kind in pairs:
            if kind in (CHAR_PUNCT, CHAR_SPACE):
                out.append({"word": ch, "text": ch,
                            "start": round(prev_end, 3), "end": round(prev_end, 3),
                            "confidence": 0.0, "alignmentMethod": kind,
                            "alignmentStatus": kind})
                continue
            if kind == CHAR_UNSUPPORTED:
                # 词表里没有这个字：保留原文，零宽占位，明确标 unsupported。
                # 不给它任何"看起来精确"的语音时间。
                out.append({"word": ch, "text": ch,
                            "start": round(prev_end, 3), "end": round(prev_end, 3),
                            "confidence": None,
                            "alignmentMethod": "unsupported",
                            "alignmentStatus": CHAR_UNSUPPORTED,
                            "estimatedTime": True,
                            "reason": "char_not_in_vocab"})
                continue
            if ki >= len(spans):
                s0 = tail_start + tail_i * tail_step
                s1 = s0 + tail_step
                tail_i += 1
                # 段落尾部已经没有音频可分了（tail_step≈0）：这个字没有任何
                # 声学支持，标 failed 而不是伪造成一个 0.01 s 的"时间"。
                no_tail = tail_step <= 0.001
                out.append({"word": ch, "text": ch,
                            "start": round(s0, 3), "end": round(s1, 3),
                            "confidence": None, "alignmentMethod": "pseudo",
                            "alignmentStatus": "failed" if no_tail else "pseudo",
                            "estimatedTime": True,
                            "reason": "no_acoustic_coverage"})
                prev_end = s1
                continue
            s0, s1 = times[ki]
            s0 = max(seg_s, min(s0, max(seg_s, seg_e - 0.01)))
            s1 = min(seg_e, max(s1, s0 + 0.01))
            prev_end = s1
            out.append({"word": ch, "text": ch,
                        "start": round(s0, 3), "end": round(s1, 3),
                        "confidence": confs[ki] if confs else None,
                        "alignmentMethod": "ctc",
                        "alignmentStatus": "aligned"})
            ki += 1
            used += 1
        seg["words"] = norm_words(out, n)
        # 短语级：中文没有空格，这里按标点和 ≥350ms 停顿分组。
        # 不是语言学分词，但对字幕断行 / Agent 定位够用。
        phrases = []
        buf = []
        for w in out:
            if w.get("alignmentMethod") == CHAR_PUNCT:
                if buf:
                    phrases.append({"text": "".join(x["text"] for x in buf),
                                    "start": buf[0]["start"], "end": buf[-1]["end"]})
                    buf = []
                continue
            if w.get("alignmentMethod") == CHAR_SPACE:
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
        seg["alignmentChars"] = {
            "supported": len(ids), "ctc": used,
            "pseudo": max(0, len(ids) - used),
            "unsupported": n_unsupported,
            "punctuation": sum(1 for _, _, k in pairs if k == CHAR_PUNCT),
            "whitespace": sum(1 for _, _, k in pairs if k == CHAR_SPACE),
        }
        if used == len(ids) and mean_conf >= MIN_CONF and n_unsupported == 0:
            status = "aligned"
        elif used >= max(1, int(len(ids) * 0.5)):
            status = "partial"
        else:
            status = "failed"
        issues = check_words(seg, dur)
        if issues:
            seg["alignmentIssues"] = issues
            for it in issues:
                meta["issues"][it["level"]] = meta["issues"].get(it["level"], 0) + 1
            bad = [it for it in issues if it["level"] == "invalid"]
            if bad and status == "aligned":
                # 句级平均置信度高，但字级检查不过：降为 partial，不装完整。
                status = "partial"
                seg["alignmentReason"] = bad[0]["reason"]
        seg["alignmentStatus"] = status
        meta[status] += 1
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
