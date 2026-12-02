# -*- coding: utf-8 -*-
"""素材理解层（第三阶段 · 第一部分）
=====================================

目标：把一条 1~3 小时的直播原片，变成一份**有时间戳、有上下文、有证据、
音视频对得上**的内容理解结果，供剪辑 Agent 直接引用。

和已有模块的分工
----------------
- ``understand.py``     ：单条素材的粗档案（场景数 / 音量高点 / 抽帧拼图）。
- ``scene_table.py``    ：逐秒画面表的低层实现（30 格一页，模型描述画面）。
- ``edit_plan.py``      ：只看文字出剪辑方案，不看画面。
- 本模块                ：把「转写 + 画面 + 声音」合成同一根时间轴，产出
  人物 / 对话 / 情绪 / 事件 / 画面五类结构化结果，并保留证据与置信度。

四层流程（长视频不整段塞模型）
------------------------------
1. 扫描   ：探针、场景切点、语速/话量密度、音量起伏 → 每 30 秒一个窗口，打分。
2. 分段   ：窗口拼图（12 格）+ 窗口转写 → 多模态模型逐窗出结构化结果，页级缓存。
3. 深入   ：对冲突/笑点/反转/低置信事件，抽 1 秒 1 帧的密图复核。
4. 关联   ：只喂事件摘要（不带图）给文本模型，串出铺垫→冲突→反转→结果的线。

缓存与恢复
----------
每个窗口一个 ``windows/w0001.json``，带 prompt 版本、模型、转写指纹、耗时、用量。
重跑时命中缓存直接跳过；``force=True`` 才重算。进度写 ``progress.json``。

说话人
------
不假装能认人。只做**声纹簇**：基频 + MFCC 音色聚类，输出 S1/S2…，附置信度，
并明确标注「声纹簇，不是身份」。人物身份只来自画面描述；跨窗口只按固定机位、
座位和稳定特征（眼镜/发型/帽子/年龄等）关联，证据不足时保留 unknown，不强行合并。

事件与情绪
---------
事件类型、事件形态（现场/转述/引用/玩笑/单方）、情绪类型、情绪强度、表达方式
是五个独立字段。``情绪爆发`` 只表示强度，不自动等于 ``愤怒``；转述过去的冲突
不能记成现场冲突。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine  # noqa: E402
from core import contact_sheet, frames  # noqa: E402


# ---------------------------------------------------------------- 常数

SCHEMA = "refcut.understanding/1"
PROMPT_VERSION = "u1"
POST_VERSION = "p2"           # 后处理版本：人物关联/类型/情绪/归组/事件线
DEEP_PROMPT_VERSION = "d3"
LINK_PROMPT_VERSION = "l4"
RECALL_VERSION = "r1"         # 高召回扫描：按 90 秒块补事件，只引用台词编号
RECALL_BLOCK = 90.0           # 高召回块长度
WINDOW = 30.0                 # 一个理解窗口多少秒
WINDOW_FRAMES = 12            # 每窗取几格画面（30 秒 12 格 ≈ 2.5 秒一格）
DEEP_SECONDS = 14.0           # 深入分析看多长
DEEP_STEP = 1.0               # 深入分析取帧间隔

MAGPIE_BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
MODEL = os.environ.get("REFCUT_UNDERSTAND_MODEL", "ag/agnes-3.0-flash")
MODEL_FALLBACKS = ["group/never-stuck", "ag/agnes-2.5-flash",
                   "workbuddy/deepseek-v4.1-flash"]
LINK_MODEL = os.environ.get("REFCUT_LINK_MODEL", MODEL)

EVENT_TYPES = ["铺垫", "质疑", "互怼", "争论", "现场冲突", "转述冲突",
               "嘲讽", "调侃", "笑点", "误解", "解释", "反转", "意外",
               "情绪爆发", "回应", "结果", "其他"]
# 旧缓存里可能还有泛化的「冲突」，读入时保留，输出前会被细化成现场/转述。
LEGACY_EVENT_TYPES = ["冲突"]
WINDOW_SCHEMA_HINT = (
    '{"people":[{"seat":"left|center|right","look":"","clothes":"","do":"",'
    '"emotion":"","confidence":0.0}],'
    '"utterances":[{"u":0,"speaker":"","emotion":"","evidence":"","basis":"",'
    '"confidence":0.0}],'
    '"events":[{"type":"上面事件类型里的一个","t":["mm:ss","mm:ss"],"u":[0],'
    '"who":[],"summary":"","context":"","quotes":[],"visual":[],'
    '"confidence":0.0,"needs_context":false}],'
    '"shots":[{"t":"mm:ss","what":""}],"uncertain":[]}')
RECALL_SCHEMA_HINT = (
    '{"moments":[{"u":[0,1],"type":"笑点|冲突|反转|情绪|观点|信息|其他",'
    '"why":"为什么值得看","confidence":0.0,"context_dependency":false}],'
    '"uncertain":[]}')

EVENT_FORMS = ["现场", "转述", "引用", "玩笑", "单方"]
EMOTION_TYPES = ["愤怒", "不满", "嘲讽", "调侃", "开心", "尴尬", "惊讶",
                 "委屈", "紧张", "平静", "其他", "unknown"]
ARC_LABELS = ["铺垫", "提出问题", "回应", "冲突", "反转", "结果"]

_NUM_LOCK = threading.Lock()


def _log(msg):
    print(f"[understanding] {msg}", flush=True)


# ---------------------------------------------------------------- HTTP

def _post(model, content, timeout=240, max_tokens=4000, temperature=0.1):
    """调 Magpie（OpenAI 兼容）。content 可以是字符串或 parts 列表。"""
    body = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "stream": False,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        MAGPIE_BASE + "/chat/completions", data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        obj = json.loads(r.read().decode("utf-8", "replace"))
    text = ((obj.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return {
        "text": text,
        "usage": obj.get("usage") or {},
        "model": obj.get("model") or model,
        "seconds": round(time.time() - t0, 2),
    }


def _post_with_fallback(prompt, image_b64=None, models=None,
                        timeout=300, max_tokens=4000, on_event=None):
    """带模型回退的调用。返回 {ok,text,model,usage,seconds,errors}。"""
    tried = models or ([MODEL] + [m for m in MODEL_FALLBACKS if m != MODEL])
    if image_b64:
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64," + image_b64}},
        ]
    else:
        content = prompt
    errors = []
    for m in tried:
        try:
            r = _post(m, content, timeout=timeout, max_tokens=max_tokens)
            if (r["text"] or "").strip():
                r["ok"] = True
                r["errors"] = errors
                return r
            errors.append(f"{m}: 空回复")
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__}: {str(exc)[:120]}"
            errors.append(f"{m}: {msg}")
            if on_event:
                on_event({"type": "model_retry", "model": m, "text": msg})
    return {"ok": False, "text": "", "errors": errors, "usage": {}, "seconds": 0}


def _parse_obj(text):
    """从模型回复里挖 JSON 对象。容忍 ```json、尾逗号、前后废话。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return None
    raw = s[i:j + 1]
    for candidate in (raw, re.sub(r",\s*([\]}])", r"\1", raw)):
        try:
            obj = json.loads(candidate)
            return obj if isinstance(obj, dict) else None
        except Exception:  # noqa: BLE001
            continue
    return None


def _llmjson():
    try:
        from core import llmjson as L
    except Exception:  # noqa: BLE001
        import llmjson as L
    return L


def _text_post(prompt, timeout=90):
    """格式修复用的纯文本调用（不带图），失败返回 ok=False，不抛。"""
    try:
        r = _post(MODEL, prompt, timeout=timeout, max_tokens=2500,
                  temperature=0)
        return {"ok": bool((r.get("text") or "").strip()),
                "text": r.get("text") or "", "model": r.get("model"),
                "usage": r.get("usage") or {}, "seconds": r.get("seconds")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "text": "",
                "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}


# ---------------------------------------------------------------- 基础

def _mmss(t):
    t = max(0.0, float(t or 0))
    return "%02d:%05.2f" % (int(t // 60), t - int(t // 60) * 60)


def material_info(path, transcript=None, transcript_source=""):
    p = Path(path)
    info = engine.probe(str(p))
    info.update({
        "path": str(p),
        "name": p.name,
        "size": p.stat().st_size if p.exists() else 0,
        "mtime": int(p.stat().st_mtime) if p.exists() else 0,
    })
    key_src = f"{str(p).lower()}|{info['size']}|{info['mtime']}"
    uid = hashlib.sha1(key_src.encode("utf-8")).hexdigest()[:12]
    return {
        "id": uid,
        "path": str(p),
        "name": p.name,
        "duration": round(float(info.get("duration") or 0), 3),
        "width": info.get("width") or 0,
        "height": info.get("height") or 0,
        "fps": info.get("fps") or 0,
        "hasAudio": bool(info.get("hasAudio")),
        "size": info["size"],
        "transcriptSource": transcript_source if transcript else "",
        "utteranceCount": len(transcript or []),
    }


def store_root(root=None):
    if root:
        return Path(root)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
    return Path(base) / "RefCut" / "understanding"


def store_dir(material, root=None):
    d = store_root(root) / material["id"]
    (d / "windows").mkdir(parents=True, exist_ok=True)
    (d / "deep").mkdir(parents=True, exist_ok=True)
    (d / "sheets").mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write(path, text):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def normalize_transcript(raw):
    """接受多种输入，统一成 [{start,end,text,gender,f0,genderSpans}]。"""
    if raw is None:
        return []
    if isinstance(raw, (str, Path)):
        obj = json.loads(Path(raw).read_text(encoding="utf-8"))
        return normalize_transcript(obj)
    if isinstance(raw, dict):
        for k in ("segments", "transcript", "rows", "script"):
            if isinstance(raw.get(k), list):
                return normalize_transcript(raw[k])
        return []
    out = []
    for s in raw or []:
        if not isinstance(s, dict):
            continue
        text = str(s.get("text") or "").strip()
        if not text or text in ("。", "，", "."):
            continue
        try:
            a = float(s.get("start") or 0)
            b = float(s.get("end") or 0)
        except Exception:  # noqa: BLE001
            continue
        if b <= a:
            b = a + 0.6
        out.append({
            "start": round(a, 2),
            "end": round(b, 2),
            "text": text,
            "gender": str(s.get("gender") or ""),
            "f0": int(s.get("f0") or 0),
            "genderSpans": s.get("genderSpans") or [],
        })
    out.sort(key=lambda x: x["start"])
    return out


def transcript_fingerprint(segs):
    h = hashlib.sha1()
    for s in segs:
        h.update(f"{s['start']:.2f}|{s['end']:.2f}|{s['text']}".encode("utf-8"))
    return h.hexdigest()[:12]


# ---------------------------------------------------------------- 声音特征

_MEL_CACHE = {}


def _mel_matrix(sr, n_fft, n_mels=26):
    key = (sr, n_fft, n_mels)
    if key in _MEL_CACHE:
        return _MEL_CACHE[key]
    import numpy as np

    def hz2mel(f):
        return 2595.0 * np.log10(1.0 + f / 700.0)

    def mel2hz(m):
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    lo, hi = hz2mel(60.0), hz2mel(min(sr / 2.0 - 200.0, 7600.0))
    points = mel2hz(np.linspace(lo, hi, n_mels + 2))
    bins = np.floor((n_fft + 1) * points / sr).astype(int)
    m = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for i in range(1, n_mels + 1):
        left, center, right = bins[i - 1], bins[i], bins[i + 1]
        if center == left:
            center = left + 1
        if right == center:
            right = center + 1
        for k in range(left, min(center, m.shape[1])):
            m[i - 1, k] = (k - left) / max(1, center - left)
        for k in range(center, min(right, m.shape[1])):
            m[i - 1, k] = (right - k) / max(1, right - center)
    _MEL_CACHE[key] = m
    return m


def _mfcc(x, sr, n_ceps=13):
    """轻量 MFCC：25ms 窗 / 10ms 跳，返回 (帧数 × 13) 矩阵。"""
    import numpy as np

    n_fft = 512
    win = int(0.025 * sr)
    hop = max(1, int(0.010 * sr))
    if win > n_fft:
        n_fft = 1 << (win - 1).bit_length()
    if x.size < win:
        return None
    count = 1 + (x.size - win) // hop
    if count < 3:
        return None
    idx = np.arange(win)[None, :] + hop * np.arange(count)[:, None]
    framed = x[idx] * np.hamming(win)[None, :]
    spec = np.abs(np.fft.rfft(framed, n=n_fft, axis=1)) ** 2
    mel = spec @ _mel_matrix(sr, n_fft).T
    logmel = np.log(mel + 1e-8)
    n_mels = logmel.shape[1]
    dct = np.cos(np.pi / n_mels * (np.arange(n_mels)[None, :] + 0.5)
                 * np.arange(n_ceps)[:, None]).astype(np.float32)
    return logmel @ dct.T


def _pitch_median(x, sr):
    try:
        from core.gender import _f0_frames
        vals = _f0_frames(x, sr)
        if not vals:
            return 0.0
        import numpy as np
        return float(np.median(vals))
    except Exception:  # noqa: BLE001
        return 0.0


def voice_features(video, segs, sr=8000, chunk=600.0, progress=None):
    """按 10 分钟一块解码，给每句算基频 + MFCC 均值。返回 [feat|None]。"""
    import numpy as np
    import time as _time

    feats = [None] * len(segs)
    if not segs:
        return feats
    _t0 = _time.perf_counter()
    total = float(segs[-1]["end"]) or 1.0
    t0 = 0.0
    chunk_index = 0
    while t0 < total:
        t1 = min(total + 1.0, t0 + chunk)
        chunk_index += 1
        if progress:
            progress("声音特征 %d%%" % int(100 * t0 / max(total, 1)))
        try:
            pcm = engine.decode_pcm(video, sr=sr, start=t0, dur=t1 - t0)
        except Exception:  # noqa: BLE001
            pcm = b""
        if not pcm:
            t0 = t1
            continue
        x_all = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        for i, s in enumerate(segs):
            if feats[i] is not None:
                continue
            if s["start"] < t0 or s["start"] >= t1:
                continue
            a = int((s["start"] - t0) * sr)
            b = int((min(s["end"], s["start"] + 12.0) - t0) * sr)
            if b - a < int(0.2 * sr):
                continue
            seg = x_all[max(0, a):min(len(x_all), b)]
            if seg.size < int(0.2 * sr):
                continue
            m = _mfcc(seg, sr)
            if m is None:
                continue
            energy = np.sqrt(np.mean(seg ** 2))
            if energy < 0.002:
                continue
            feats[i] = {
                "f0": round(_pitch_median(seg, sr), 1),
                "mfcc": [round(float(v), 4) for v in m.mean(axis=0)],
                "rms": round(float(energy), 5),
            }
        t0 = t1
    try:
        from core import gpu as _gpu
        _gpu.record("understand.voice_features", "cpu", "cpu:numpy",
                    _time.perf_counter() - _t0, "",
                    audioSeconds=round(total, 2), chunks=chunk_index,
                    segments=len(segs),
                    features=sum(1 for x in feats if x),
                    method="f0+mfcc")
    except Exception:
        pass
    return feats


def _silhouette(X, labels):
    import numpy as np

    uniq = sorted(set(labels))
    if len(uniq) < 2:
        return 0.0
    n = len(labels)
    scores = []
    for i in range(n):
        same = [j for j in range(n) if labels[j] == labels[i] and j != i]
        if not same:
            scores.append(0.0)
            continue
        a = float(np.mean([np.linalg.norm(X[i] - X[j]) for j in same]))
        b = None
        for c in uniq:
            if c == labels[i]:
                continue
            other = [j for j in range(n) if labels[j] == c]
            if not other:
                continue
            d = float(np.mean([np.linalg.norm(X[i] - X[j]) for j in other]))
            b = d if b is None else min(b, d)
        if b is None:
            scores.append(0.0)
        else:
            scores.append((b - a) / max(a, b, 1e-6))
    return float(np.mean(scores))


def _kmeans(X, k, iters=40):
    import numpy as np

    n = len(X)
    if k >= n:
        return list(range(n))
    order = np.argsort(X[:, 0])
    centers = np.stack([X[order[int((i + 0.5) * n / k)]] for i in range(k)])
    labels = np.zeros(n, dtype=int)
    for _ in range(iters):
        d = ((X[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
        new = d.argmin(axis=1)
        if (new == labels).all():
            break
        labels = new
        for c in range(k):
            pts = X[labels == c]
            if len(pts):
                centers[c] = pts.mean(axis=0)
    return [int(v) for v in labels]


def cluster_speakers(feats, max_k=4):
    """把句子按音色/音高聚成声纹簇。返回 (labels, meta)。"""
    import numpy as np

    idx = [i for i, f in enumerate(feats) if f]
    if len(idx) < 4:
        return {i: "" for i in range(len(feats))}, {
            "ok": False, "reason": "有声音的句子太少", "method": "f0+mfcc-v1"}

    X = []
    for i in idx:
        f = feats[i]
        # 基频权重高（说话人差异最稳），MFCC 只取 c1–c6（去 c0 能量）
        pitch = np.log(max(60.0, f["f0"] or 120.0)) * 3.6
        X.append([pitch] + [v * 1.5 for v in f["mfcc"][1:7]])
    X = np.asarray(X, dtype=np.float32)
    X = (X - X.mean(axis=0)) / (X.std(axis=0) + 1e-6)

    best = (None, -1.0, 1)
    for k in range(2, min(max_k, max(2, len(idx) // 5)) + 1):
        labels = _kmeans(X, k)
        score = _silhouette(X, labels)
        if score > best[1]:
            best = (labels, score, k)

    labels, score, k = best
    if labels is None or score < 0.12:
        labels = [0] * len(idx)
        k = 1
        score = max(score, 0.0)

    # 按第一次出现顺序命名 S1..Sn
    order, mapping = [], {}
    for lab in labels:
        if lab not in mapping:
            mapping[lab] = "S%d" % (len(order) + 1)
            order.append(lab)
    out = {i: "" for i in range(len(feats))}
    for pos, i in enumerate(idx):
        out[i] = mapping[labels[pos]]
    return out, {
        "ok": k > 1,
        "clusters": k,
        "silhouette": round(score, 3),
        "method": "f0+mfcc-v1",
        "note": "声纹簇，不是身份；同一人换语气也可能分错",
    }


def speakers_summary(segs, labels, feats):
    groups = {}
    for i, s in enumerate(segs):
        sid = labels.get(i) or ""
        if not sid:
            continue
        g = groups.setdefault(sid, {"id": sid, "count": 0, "seconds": 0.0,
                                    "first": s["start"], "last": s["end"],
                                    "genders": {}, "f0": []})
        g["count"] += 1
        g["seconds"] += max(0.0, s["end"] - s["start"])
        g["last"] = max(g["last"], s["end"])
        if s.get("gender"):
            g["genders"][s["gender"]] = g["genders"].get(s["gender"], 0) + 1
        if feats[i] and feats[i]["f0"]:
            g["f0"].append(feats[i]["f0"])
    out = []
    for g in groups.values():
        gender = max(g["genders"], key=g["genders"].get) if g["genders"] else ""
        f0 = sorted(g["f0"])
        out.append({
            "id": g["id"],
            "gender": gender,
            "utterances": g["count"],
            "speechSeconds": round(g["seconds"], 1),
            "first": round(g["first"], 2),
            "last": round(g["last"], 2),
            "f0Median": f0[len(f0) // 2] if f0 else 0,
        })
    out.sort(key=lambda x: x["id"])
    return out


# ---------------------------------------------------------------- 第一层 扫描

def scan(material, segs, progress=None):
    """整体扫描：切点、语速、话量、音量起伏 → 窗口优先级。"""
    import numpy as np

    dur = float(material["duration"]) or 0.0
    if progress:
        progress("扫描场景切点")
    try:
        cuts = [round(t, 2) for t, _ in engine.scene_cuts(material["path"], 0.28)]
    except Exception:  # noqa: BLE001
        cuts = []

    if progress:
        progress("扫描音量")
    env, win = [], 0.1
    try:
        pcm = engine.decode_pcm(material["path"], sr=2000)
        if pcm:
            x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
            step = int(2000 * win)
            n = len(x) // step
            env = [float(np.sqrt(np.mean(x[i * step:(i + 1) * step] ** 2)))
                   for i in range(n)]
    except Exception:  # noqa: BLE001
        env = []

    windows = []
    count = max(1, int((dur + WINDOW - 1) // WINDOW))
    speech_by_win, chars_by_win, utt_by_win = {}, {}, {}
    for i, s in enumerate(segs):
        w = int(s["start"] // WINDOW)
        speech_by_win[w] = speech_by_win.get(w, 0.0) + max(0.0, s["end"] - s["start"])
        chars_by_win[w] = chars_by_win.get(w, 0) + len(s["text"])
        utt_by_win[w] = utt_by_win.get(w, 0) + 1

    for w in range(count):
        a, b = w * WINDOW, min(dur, (w + 1) * WINDOW)
        seg_a, seg_b = int(a / win), int(b / win)
        part = env[seg_a:seg_b] if env else []
        mean = float(np.mean(part)) if part else 0.0
        peak = float(np.max(part)) if part else 0.0
        var = float(np.std(part)) if part else 0.0
        speech = speech_by_win.get(w, 0.0)
        density = speech / max(1.0, b - a)
        cuts_n = sum(1 for c in cuts if a <= c < b)
        priority = 0
        if density >= 0.35:
            priority = 1
        if density >= 0.55:
            priority = 2
        if cuts_n >= 3 or (mean > 0 and peak > mean * 2.2):
            priority = max(priority, 2)
        if density >= 0.6 and (var > 0.02 or peak > mean * 2.6):
            priority = 3
        windows.append({
            "index": w,
            "start": round(a, 2),
            "end": round(b, 2),
            "speechSeconds": round(speech, 1),
            "speechDensity": round(density, 3),
            "chars": chars_by_win.get(w, 0),
            "utterances": utt_by_win.get(w, 0),
            "cuts": cuts_n,
            "rmsMean": round(mean, 4),
            "rmsPeak": round(peak, 4),
            "rmsStd": round(var, 4),
            "priority": priority,
        })

    return {
        "duration": dur,
        "cutCount": len(cuts),
        "cuts": cuts[:500],
        "windows": windows,
        "selected": [w["index"] for w in windows if w["priority"] >= 1],
        "summary": {
            "windows": len(windows),
            "speechSeconds": round(sum(speech_by_win.values()), 1),
            "utterances": len(segs),
            "chars": sum(chars_by_win.values()),
        },
    }


# ---------------------------------------------------------------- 第二层 分段

WINDOW_PROMPT = """你在看一段直播/真人对话视频的 30 秒切片。

图像：{n} 格拼图，每格右上角烧了 MM:SS 时间码（取自原片），按行从左到右。
文字：这一窗里已经转写好的台词，每条有编号 #u<编号> 和原片时间。

任务：只根据你**真正看到的画面**和给到你的台词，输出这一段发生了什么。

严格规则：
1. 人物只能按画面描述（衣着/位置/发型），不许猜名字、不许猜身份；看不出就写 unknown。
2. 台词的说话人只能填画面能对应上的人；对应不上填 unknown。
3. 时间只用两种：台词里的 #u 编号，或画面格子上烧的时间码。不许自己编时间。
4. 每个判断都要给证据：画面证据描述你看到的动作/表情；文字证据引用原话。
5. 不确定的写进 uncertain，不要硬编。
6. 只输出 JSON，不要解释，不要 markdown 代码块。

情绪只能用这些词：愤怒 不满 嘲讽 调侃 开心 尴尬 惊讶 委屈 紧张 平静 其他。
事件类型只能用这些词：{types}。

输出结构：
{{
 "people": [{{"desc": "左侧穿黑衣短发男子", "seat": "左", "count": 1, "confidence": 0.8}}],
 "shots": [{{"t": "MM:SS", "what": "镜头从双人切到单人特写"}}],
 "utterances": [{{"u": 12, "speaker": "左侧黑衣男子", "emotion": "调侃",
   "evidence": "语气上扬，画面里右侧的人笑了一下", "basis": "文本+画面", "confidence": 0.7}}],
 "events": [{{"type": "调侃", "u": [12, 13], "t": ["00:12", "00:18"], "who": ["左侧黑衣男子"],
   "summary": "一句话概括发生了什么", "context": "前因（如果这一窗里看不出来就写 unknown）",
   "quotes": ["原话"], "visual": ["画面证据"], "confidence": 0.7,
   "needs_context": true}}],
 "uncertain": ["拿不准的点"]
}}

台词（没有台词就按画面时间码填 t，u 留空）：
{lines}
"""


def _window_lines(segs, a, b):
    return [(i, s) for i, s in enumerate(segs) if s["end"] > a and s["start"] < b]


def _tc_to_sec(tc):
    s = str(tc or "").strip().replace("：", ":")
    if not s:
        return None
    try:
        parts = s.split(":")
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        return float(s)
    except Exception:  # noqa: BLE001
        return None


def _sheet_for_window(material, a, b, out_dir, n=WINDOW_FRAMES):
    """从原片取 n 帧拼一页，返回 {path, times}。"""
    info = engine.probe(material["path"])
    w = info.get("width") or 1280
    h = info.get("height") or 720
    span = max(0.5, b - a)
    times = [a + span * (i + 0.5) / n for i in range(n)]
    entries = []
    for t in times:
        out = Path(out_dir) / ("f_%07.2f.jpg" % t)
        if not out.exists():
            try:
                frames.grab(material["path"], t, out=out, long_edge=480)
            except Exception:  # noqa: BLE001
                continue
        if out.exists():
            entries.append({"path": str(out), "label": _mmss(t)})
    if not entries:
        return None
    page = Path(out_dir) / ("sheet_%06.1f.jpg" % a)
    contact_sheet._compose(entries, w, h, page,
                           footer="%s – %s · 每格 %.1f 秒"
                                  % (_mmss(a), _mmss(b), span / n))
    return {"path": str(page), "times": [round(t, 2) for t in times]}


# ---------------------------------------------------------------- 人脸（YuNet/DirectML）

SHEET_FACES_VERSION = "f2"   # f2: 人脸框轨迹按 boxes 传入，修掉 tracks 恒为空


def _face_for_window(material, w, out_dir, n=WINDOW_FRAMES):
    """对一窗已经抽好的缩略帧跑 YuNet，返回这一窗的人脸统计。

    只复用 `_sheet_for_window` 落盘的那 12 张 480px 帧，不额外解码视频，
    所以对长视频来说增量成本只有 12 次 DirectML 推理（每次约 4~6 ms）。
    结果单独缓存成 windows/wNNNN.faces.json：理解主缓存的 PROMPT_VERSION
    不变，不会把已经花过模型钱的窗口结果冲掉。
    """
    from core import face as _face
    from core import track as _track

    out_dir = Path(out_dir)
    cache = out_dir / "windows" / ("w%04d.faces.json" % w["index"])
    meta_key = {"version": SHEET_FACES_VERSION,
                "start": round(float(w["start"]), 2),
                "end": round(float(w["end"]), 2),
                "n": int(n)}
    if cache.exists():
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
            if old.get("ok") and old.get("meta") == meta_key:
                old["cached"] = True
                return old
        except Exception:  # noqa: BLE001
            pass

    a, b = float(w["start"]), float(w["end"])
    span = max(0.5, b - a)
    times = [a + span * (i + 0.5) / n for i in range(n)]
    det = _face.detector("dml")
    before = det.frames
    per = []
    t0 = time.perf_counter()
    for t in times:
        jpg = out_dir / "sheets" / ("f_%07.2f.jpg" % t)
        if not jpg.exists():
            continue
        faces = det.detect_file(jpg)
        per.append({"t": round(t, 2),
                    "faces": [{"box": f["box"], "score": f["score"]}
                              for f in faces]})
    if not per:
        return {"ok": False, "error": "没有现成缩略帧",
                "meta": meta_key, "frames": []}
    used = det.frames - before
    data = {
        "ok": True,
        "meta": meta_key,
        "provider": det.provider,
        "actualDevice": det.actual,
        "fallbackReason": det.fallback,
        "window": w["index"],
        "start": round(a, 2),
        "end": round(b, 2),
        "frames": per,
        "samples": len(per),
        "detections": sum(len(f["faces"]) for f in per),
        "uniqueFaces": None,
        "tracks": [],
        "seconds": round(time.perf_counter() - t0, 3),
        "meanMs": round(det.times[-used] * 1000, 2) if used and det.times else None,
    }
    tracks = _track.link_boxes(
        [{"t": f["t"], "boxes": [x["box"] for x in f["faces"]]}
         for f in per])
    data["tracks"] = tracks[:12]
    # 2.5 秒一格，IoU 串不起来是常态；用峰值同框数作为“这窗几个人”的估计，
    # 轨迹数另给，避免把一个人移动位置算成 12 个人。
    data["peakFaces"] = max([len(f["faces"]) for f in per] or [0])
    data["uniqueFaces"] = data["peakFaces"]
    data["trackCount"] = len(tracks)
    try:
        _atomic_write(cache, json.dumps(data, ensure_ascii=False, indent=1))
    except Exception:  # noqa: BLE001
        pass
    return data


def _merge_people(people):
    """同一窗里同一描述合并。"""
    out = []
    for p in people or []:
        if not isinstance(p, dict):
            continue
        desc = str(p.get("desc") or "").strip()
        if not desc or desc == "unknown":
            continue
        hit = None
        for q in out:
            if q["desc"] == desc:
                hit = q
                break
        if hit:
            hit["count"] = max(hit["count"], int(p.get("count") or 1))
            hit["confidence"] = max(hit["confidence"],
                                    float(p.get("confidence") or 0.5))
        else:
            out.append({"desc": desc, "seat": str(p.get("seat") or ""),
                        "count": int(p.get("count") or 1),
                        "confidence": round(float(p.get("confidence") or 0.5), 2)})
    return out[:8]


# ---------------------------------------------------------------- 人物跨窗关联

_TRAIT_WEIGHTS = {
    "glasses": 2.0, "hair": 1.6, "hat": 1.4, "beard": 1.4,
    "gender": 1.0, "age": 1.0, "phones": 1.1, "hairColor": 0.7,
    "mask": 0.6,
}


def _seat_norm(seat):
    s = str(seat or "")
    if "左" in s:
        return "左"
    if "右" in s:
        return "右"
    if "中" in s:
        return "中"
    return ""


def _person_traits(desc):
    """只抽稳定的身份特征；衣服款式会换，不作为主依据。"""
    s = str(desc or "")
    t = {}
    if re.search(r"不戴眼镜|没戴眼镜|无眼镜", s):
        t["glasses"] = "无"
    elif re.search(r"眼镜|镜框|墨镜", s):
        t["glasses"] = "有"
    if re.search(r"小辫|扎起|辫子", s):
        t["hair"] = "辫子"
    elif re.search(r"长发|中长发|披肩", s):
        t["hair"] = "长发"
    elif re.search(r"短.?卷发|短发|寸头", s):
        t["hair"] = "短发"
    if re.search(r"棒球帽|鸭舌帽|毛线帽|渔夫帽|帽子|戴着.{0,4}帽", s):
        t["hat"] = "有"
    if re.search(r"胡|络腮", s):
        t["beard"] = "有"
    if re.search(r"女|女生|女子|女士", s):
        t["gender"] = "女"
    elif re.search(r"男|男生|男子|男士", s):
        t["gender"] = "男"
    if re.search(r"年轻|少年|小伙", s):
        t["age"] = "年轻"
    elif re.search(r"中年|年长", s):
        t["age"] = "中年"
    elif re.search(r"老年|老人", s):
        t["age"] = "老年"
    if re.search(r"耳麦|耳机|头戴", s):
        t["phones"] = "有"
    if re.search(r"口罩", s):
        t["mask"] = "有"
    if re.search(r"黑发|黑色头发", s):
        t["hairColor"] = "黑"
    elif re.search(r"黄发|染黄", s):
        t["hairColor"] = "黄"
    elif re.search(r"白发|银发", s):
        t["hairColor"] = "白"
    return t


def _trait_similarity(a, b):
    """返回 (相似度, 是否冲突)。冲突时不合并，交给 unknown。"""
    for key in ("gender",):
        if key in a and key in b and a[key] != b[key]:
            return 0.0, True
    # 发型、年龄、眼镜、帽子、口罩都容易被模型描述错，只当弱证据，不硬拆人。

    matched = 0.0
    total = 0.0
    for key, weight in _TRAIT_WEIGHTS.items():
        if key not in a and key not in b:
            continue
        total += weight
        if key in a and key in b:
            if key == "hair" and {a[key], b[key]} <= {"辫子", "长发"}:
                matched += weight * 0.85
            else:
                matched += weight
    if total <= 0:
        return 0.35, False
    return matched / total, False


def _desc_token_overlap(text, desc):
    tokens = ["眼镜", "短发", "长发", "辫子", "帽", "胡", "耳麦", "耳机",
              "卫衣", "羽绒", "短袖", "T恤", "西装", "年轻", "中年"]
    return sum(1 for t in tokens if t in str(text or "") and t in str(desc or ""))


def build_persons(win_results):
    """按座位 + 稳定特征把各窗画面人物串成 personId；证据不足就新建，不硬并。"""
    persons, window_map, skipped = [], [], []
    fake_re = re.compile(
        r"游戏角色|角色模型|游戏画面|第一人称|弹幕|未出镜|不露脸|未露面|"
        r"游戏内队友|两名|两人|一男一女|画面下方小窗口|观众视角")
    for w, r in sorted(win_results, key=lambda x: x[0]["index"]):
        seat_counts = {}
        for p in r.get("people") or []:
            desc0 = str(p.get("desc") or "")
            seat0 = _seat_norm(desc0) or _seat_norm(p.get("seat"))
            if seat0:
                seat_counts[seat0] = seat_counts.get(seat0, 0) + 1
        for p in r.get("people") or []:
            desc = str(p.get("desc") or "").strip()
            if not desc or desc.lower() == "unknown":
                skipped.append({"window": w["index"], "desc": desc or "unknown",
                                "reason": "空描述，不是可关联的画面人物"})
                continue
            if fake_re.search(desc):
                skipped.append({
                    "window": w["index"], "desc": desc,
                    "reason": "非画面人物（游戏画面/第一人称/多人合称/未出镜）"})
                continue
            if len(desc) < 3:
                skipped.append({"window": w["index"], "desc": desc,
                                "reason": "描述过短，无法建立稳定身份"})
                continue
            # 描述里明确写了左/右时以描述为准，模型偶尔把 seat 填成中。
            seat = _seat_norm(desc) or _seat_norm(p.get("seat"))
            traits = _person_traits(desc)
            cands = [q for q in persons if q["seat"] == seat] if seat else []
            best, best_sim = None, -1.0
            for q in cands:
                sim, conflict = _trait_similarity(q["traits"], traits)
                if conflict:
                    continue
                if q["lastSeen"] is not None and 0 <= w["start"] - q["lastSeen"] <= 600:
                    sim += 0.05
                if sim > best_sim:
                    best, best_sim = q, sim
            only_one = bool(seat) and seat_counts.get(seat, 0) == 1
            accept = best is not None and (
                best_sim >= 0.50
                or (only_one and best_sim >= 0.30)
                or (len(cands) == 1 and best_sim >= 0.34))
            if not accept:
                pid = "P%d" % (len(persons) + 1)
                person = {
                    "personId": pid,
                    "seat": seat,
                    "descVariants": [desc],
                    "windows": [w["index"]],
                    "firstSeen": round(float(w["start"]), 2),
                    "lastSeen": round(float(w["end"]), 2),
                    "confidence": round(float(p.get("confidence") or 0.5), 2),
                    "traits": traits,
                    "basis": "",
                    "linkUncertain": not bool(seat),
                }
                persons.append(person)
            else:
                person = best
                if desc not in person["descVariants"]:
                    person["descVariants"].append(desc)
                person["windows"].append(w["index"])
                person["firstSeen"] = min(person["firstSeen"], float(w["start"]))
                person["lastSeen"] = max(person["lastSeen"], float(w["end"]))
                person["confidence"] = round(
                    0.7 * person["confidence"]
                    + 0.3 * float(p.get("confidence") or 0.5), 2)
                for k, v in traits.items():
                    person["traits"].setdefault(k, v)
                if best_sim < 0.50:
                    person["linkUncertain"] = True
            window_map.append({
                "window": w["index"],
                "personId": person["personId"],
                "seat": seat,
                "desc": desc,
                "confidence": round(float(p.get("confidence") or 0.5), 2),
                "match": "座位+稳定特征" if len(cands) and accept else "新建",
            })

    persons, window_map = _consolidate_persons(persons, window_map)

    for person in persons:
        traits = person["traits"]
        labels = []
        if traits.get("gender"):
            labels.append(traits["gender"])
        if traits.get("age"):
            labels.append(traits["age"])
        if traits.get("hair"):
            labels.append(traits["hair"])
        if traits.get("glasses"):
            labels.append("戴眼镜" if traits["glasses"] == "有" else "不戴眼镜")
        if traits.get("hat"):
            labels.append("戴帽")
        if traits.get("phones"):
            labels.append("戴耳麦")
        person["basis"] = "固定机位；座位=%s%s" % (
            person["seat"] or "unknown",
            ("；稳定特征：" + "/".join(labels)) if labels else "；稳定特征不足")
        person["descVariants"] = person["descVariants"][:12]
        person["windows"] = sorted(set(person["windows"]))
        person["firstSeen"] = round(person["firstSeen"], 2)
        person["lastSeen"] = round(person["lastSeen"], 2)

    return persons, window_map, skipped


def _annotate_person(p, window_index, window_map, skipped):
    """把窗口原始人物条目补上 personId；明确不是画面人物的条目标 skipped。

    关联不到时保留 personId=None，不拿声纹簇或座位猜一个身份。
    """
    desc = str(p.get("desc") or "").strip()
    out = dict(p)
    hit = next((m for m in window_map
                if m["window"] == window_index and m["desc"] == desc), None)
    if hit:
        out["personId"] = hit.get("personId")
        out["personConfidence"] = hit.get("confidence")
        out["personBasis"] = hit.get("match")
        return out
    skip = next((s for s in skipped
                 if s["window"] == window_index and s["desc"] == desc), None)
    out["personId"] = None
    out["personConfidence"] = 0.0
    if skip:
        out["skipped"] = True
        out["skipReason"] = skip["reason"]
        out["personBasis"] = skip["reason"]
    else:
        out["skipped"] = False
        out["personBasis"] = "未关联：同窗证据不足"
    return out


def _merge_person_into(dst, src):
    n_dst = max(1, len(dst.get("windows") or []))
    n_src = max(1, len(src.get("windows") or []))
    dst["confidence"] = round(
        (float(dst.get("confidence") or 0) * n_dst
         + float(src.get("confidence") or 0) * n_src) / (n_dst + n_src), 2)
    dst["firstSeen"] = min(dst["firstSeen"], src["firstSeen"])
    dst["lastSeen"] = max(dst["lastSeen"], src["lastSeen"])
    dst["windows"] = sorted(set(dst["windows"]) | set(src["windows"]))
    for desc in src.get("descVariants") or []:
        if desc not in dst["descVariants"]:
            dst["descVariants"].append(desc)
    for k, v in (src.get("traits") or {}).items():
        dst["traits"].setdefault(k, v)
    dst["linkUncertain"] = bool(dst.get("linkUncertain") or src.get("linkUncertain"))


def _consolidate_persons(persons, window_map):
    """单遍关联会把同一人拆成多个 P；这里按座位做一次保守回收。"""
    changed = True
    while changed:
        changed = False
        for i in range(len(persons)):
            for j in range(i + 1, len(persons)):
                a, b = persons[i], persons[j]
                if a["seat"] != b["seat"]:
                    continue
                sim, conflict = _trait_similarity(a["traits"], b["traits"])
                if conflict:
                    continue
                a_weak = set(a["traits"]) <= {"gender", "age"}
                b_weak = set(b["traits"]) <= {"gender", "age"}
                same_seat_main = False
                if a_weak or b_weak:
                    same_seat_main = True
                if sim >= 0.45 or same_seat_main:
                    keep, drop = (a, b) if a["firstSeen"] <= b["firstSeen"] else (b, a)
                    _merge_person_into(keep, drop)
                    persons.remove(drop)
                    changed = True
                    break
            if changed:
                break
    remap = {}
    for p in persons:
        for w in p["windows"]:
            remap[(w, p["seat"])] = p["personId"]
    # 同一座位只保留一个主 personId；多出来的（女嘉宾/口罩 guests）按原 id 保留。
    for m in window_map:
        owner = None
        for p in persons:
            if p["seat"] == m["seat"] and m["window"] in p["windows"]:
                if m["desc"] in p["descVariants"]:
                    owner = p["personId"]
                    break
        if owner:
            m["personId"] = owner
    return persons, window_map


def map_speakers_to_persons(segs, labels, win_results, window_map):
    """声纹簇 → 画面人物。只做证据映射；对不上就 null，不拿 S1 当身份。"""
    by_u = {}
    for w, r in win_results:
        for row in r.get("utterances") or []:
            try:
                by_u[int(row.get("u"))] = (w, row)
            except Exception:  # noqa: BLE001
                continue
    by_win_seat = {}
    for m in window_map:
        if m["seat"]:
            by_win_seat.setdefault((m["window"], m["seat"]), []).append(m)

    per_u = {}
    counts = {}
    for i in range(len(segs)):
        hit = by_u.get(i)
        sid = labels.get(i) or ""
        if not hit:
            per_u[i] = {"personId": None, "confidence": 0.0,
                        "basis": "没有画面说话人信息"}
            continue
        w, row = hit
        spk = str(row.get("speaker") or "")
        seat = _seat_norm(spk) or _seat_norm(spk.replace("画面", ""))
        if not sid or "unknown" in spk.lower() or not seat:
            per_u[i] = {"personId": None, "confidence": 0.0,
                        "basis": "画面说话人无法对应到座位"}
            continue
        cands = by_win_seat.get((w["index"], seat), [])
        if len(cands) == 1:
            pid = cands[0]["personId"]
            overlap = _desc_token_overlap(spk, cands[0]["desc"])
            conf = 0.82 if overlap else 0.62
        elif len(cands) > 1:
            cands = sorted(cands, key=lambda m: -_desc_token_overlap(spk, m["desc"]))
            if _desc_token_overlap(spk, cands[0]["desc"]) > 0:
                pid, conf = cands[0]["personId"], 0.7
            else:
                pid, conf = None, 0.0
        else:
            pid, conf = None, 0.0
        per_u[i] = {"personId": pid, "confidence": round(conf, 2),
                    "basis": "画面座位+特征" if pid else "同座位候选不唯一"}
        if sid:
            c = counts.setdefault(sid, {"total": 0, "mapped": 0, "by": {}})
            c["total"] += 1
            if pid:
                c["mapped"] += 1
                c["by"][pid] = c["by"].get(pid, 0) + 1

    out = []
    for sid in sorted(counts, key=lambda x: int(re.sub(r"\D", "", x) or 0)):
        c = counts[sid]
        by = sorted(c["by"].items(), key=lambda kv: -kv[1])
        pid, n = (by[0] if by else (None, 0))
        share = n / max(1, c["total"])
        if pid and n >= 3 and share >= 0.6:
            conf = round(min(0.9, share * 0.85), 2)
            basis = "多数句画面说话人映射（%d/%d）；声纹簇不是身份" % (n, c["total"])
        else:
            pid, conf = None, 0.0
            basis = "声纹簇无法与画面人物稳定对应（不是身份）"
        out.append({
            "speaker": sid, "personId": pid, "confidence": conf,
            "basis": basis,
            "counts": {"mapped": c["mapped"], "total": c["total"],
                       "byPerson": c["by"]},
        })

    # 两个声纹簇同时落到同一个人身上：要么是同一人的声纹分裂，要么是
    # 画面说话人判断有误。保留证据最强的一簇，其余显式降为不确定。
    by_pid = {}
    for m in out:
        if m["personId"]:
            by_pid.setdefault(m["personId"], []).append(m)
    for pid, rows in by_pid.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda m: -m["counts"]["mapped"])
        keep = rows[0]
        for m in rows[1:]:
            m["personId"] = None
            m["confidence"] = 0.0
            m["basis"] = ("与%s同时映射到%s（声纹分裂或画面说话人误判），"
                          "保留不确定" % (keep["speaker"], pid))
    return out, per_u


def attach_event_persons(events, window_map):
    by_win_seat = {}
    for m in window_map:
        if m["seat"]:
            by_win_seat.setdefault((m["window"], m["seat"]), []).append(m)
    for e in events:
        pids, confs = [], []
        for who in e.get("who") or []:
            seat = _seat_norm(who)
            if not seat:
                continue
            cands = by_win_seat.get((e.get("window"), seat), [])
            if not cands:
                continue
            cands = sorted(cands, key=lambda m: -_desc_token_overlap(who, m["desc"]))
            if len(cands) == 1 or _desc_token_overlap(who, cands[0]["desc"]) > 0:
                pid = cands[0]["personId"]
                if pid not in pids:
                    pids.append(pid)
                confs.append(0.82 if _desc_token_overlap(who, cands[0]["desc"]) else 0.62)
        e["personIds"] = pids
        e["whoConfidence"] = round(min(confs), 2) if confs else 0.0
        # who 没写全时，用摘要/画面里明确提到的左/右补人，仍标低置信。
        blob = " ".join([str(e.get("summary") or "")]
                        + [str(x) for x in (e.get("visual") or [])])
        for seat in ("左", "右"):
            if seat + "侧" not in blob and "画面" + seat not in blob:
                continue
            cands = by_win_seat.get((e.get("window"), seat), [])
            if len(cands) == 1 and cands[0]["personId"] not in pids:
                pids.append(cands[0]["personId"])
                e["whoConfidence"] = round(
                    min(float(e.get("whoConfidence") or 0.6), 0.6), 2)
        e["personIds"] = pids


# ---------------------------------------------------------------- 类型 / 情绪

_REPORTED_RE = re.compile(
    r"转述|陈述者|他说|她说|说我|对方说|称|声称|自称|骂我|"
    r"告诉我|跟我说|据.{0,8}说|当时.{0,4}说|曾经|原话|引用|传话|"
    r"第三方|第二组打手|另一家|利米电竞|厘米电竞")
_LAUGH_RE = re.compile(r"笑|乐|捂嘴|前仰后合|嘴角上扬|相视")
_CONFRONT_RE = re.compile(r"对喷|争吵|互相指责|指着|拍桌|提高音量|对峙|打断|怒视")
_CONFRONT_VISUAL_RE = re.compile(
    r"对喷|争吵|互相指责|指责|反驳|拍桌|提高音量|对峙|打断|怒视|"
    r"闭嘴|激动|身体前倾|前倾")
_QUESTION_RE = re.compile(r"是不是|到底|问你|回答我|有没有|质问|追问|质疑")


def _who_seats(who):
    return {s for s in (_seat_norm(x) for x in (who or [])) if s}


def _event_text(e):
    return " ".join([str(e.get("summary") or ""), str(e.get("context") or "")]
                    + [str(x) for x in (e.get("quotes") or [])]
                    + [str(x) for x in (e.get("visual") or [])])


def _norm_emotion(value):
    s = str(value or "")
    if not s:
        return "unknown"
    table = {
        "愤怒": "愤怒", "生气": "愤怒", "恼火": "愤怒", "暴怒": "愤怒",
        "发火": "愤怒", "火大": "愤怒", "怒": "愤怒",
        "不满": "不满", "指责": "不满", "指控": "不满", "抱怨": "不满",
        "控诉": "不满", "反驳": "不满", "不爽": "不满",
        "嘲讽": "嘲讽", "讽刺": "嘲讽", "挖苦": "嘲讽", "阴阳": "嘲讽",
        "调侃": "调侃", "玩笑": "调侃", "打趣": "调侃", "逗": "调侃",
        "开心": "开心", "大笑": "开心", "笑": "开心", "欢乐": "开心",
        "高兴": "开心", "轻松": "开心", "愉快": "开心",
        "尴尬": "尴尬", "窘": "尴尬", "歉意": "尴尬",
        "惊讶": "惊讶", "吃惊": "惊讶", "意外": "惊讶",
        "委屈": "委屈", "紧张": "紧张", "平静": "平静", "冷静": "平静",
        "激动": "其他", "无奈": "其他", "其他": "其他",
        "unknown": "unknown", "未知": "unknown", "不明确": "unknown",
    }
    for token in re.split(r"[、,，/|;；\s]+", s):
        token = token.strip()
        if token in table:
            return table[token]
    for key, val in table.items():
        if key in s:
            return val
    return "unknown"


def _emotion_intensity(etype, raw):
    if etype == "愤怒":
        return 0.85
    if etype in ("不满", "委屈", "紧张"):
        return 0.65
    if etype in ("调侃", "嘲讽"):
        return 0.6
    if etype == "开心":
        return 0.7
    if etype == "平静":
        return 0.3
    if etype == "unknown":
        return 0.0
    if re.search(r"!\s*$|！\s*$|他妈|娘的|滚|闭嘴", str(raw or "")):
        return 0.75
    return 0.45


def _emotion_expression(etype, text):
    s = str(text or "")
    if etype in ("调侃", "嘲讽") and _LAUGH_RE.search(s):
        return "带笑夸张吐槽"
    if etype == "开心":
        return "带笑回应"
    if etype == "愤怒":
        return "语速加快、表情激动"
    if etype == "不满":
        return "严肃陈述/抱怨"
    if etype == "平静":
        return "平静陈述"
    if etype == "unknown":
        return "证据不足"
    return "语气与表情综合表达"


def _expand_u_refs(text, segs):
    """把模型写的 #u12 换成真实台词，避免证据只剩编号。"""
    def repl(m):
        try:
            i = int(m.group(1))
        except Exception:  # noqa: BLE001
            return m.group(0)
        if 0 <= i < len(segs):
            return "「%s」" % str(segs[i].get("text") or "")[:80]
        return m.group(0)
    return re.sub(r"#u(\d+)", repl, str(text or ""))


def apply_emotion_fields(e, raw_emotion=None, evidence_text=None,
                         evidence_visual=None, confidence=None, source="window"):
    if raw_emotion is None:
        raw_emotion = e.get("emotionRaw") or e.get("emotion") or ""
    etype = _norm_emotion(raw_emotion)
    text = " ".join([str(e.get("summary") or "")]
                    + [str(x) for x in (e.get("quotes") or [])]
                    + [str(x) for x in (e.get("visual") or [])])
    e["emotionRaw"] = str(raw_emotion or "")[:80]
    e["emotionType"] = etype
    e["emotionIntensity"] = round(_emotion_intensity(etype, raw_emotion), 2)
    e["emotionExpression"] = _emotion_expression(etype, text)
    e["emotionEvidenceText"] = list(evidence_text or [])[:6]
    e["emotionEvidenceVisual"] = list(evidence_visual or [])[:6]
    e["emotionConfidence"] = round(
        float(confidence if confidence is not None else e.get("confidence") or 0), 2)
    e["emotionSource"] = source


def correct_emotion_with_visual(e):
    """画面里在笑，就不能只凭脏话判愤怒。"""
    blob = " ".join([str(e.get("summary") or "")]
                    + [str(x) for x in (e.get("visual") or [])]
                    + [str(x) for x in (e.get("emotionEvidenceVisual") or [])])
    if e.get("emotionType") == "愤怒" and _LAUGH_RE.search(blob):
        e["emotionType"] = "嘲讽" if re.search(r"嘲笑|冷笑|讥笑", blob) else "调侃"
        e["emotionExpression"] = ("带笑夸张吐槽" if "吐槽" in blob
                                   else "带笑回应")
        e["emotionConfidence"] = round(
            min(float(e.get("emotionConfidence") or 0.6), 0.72), 2)
        e["emotionCorrected"] = True
        e["emotionCorrectionBasis"] = "原判愤怒，但画面证据出现笑/乐，按画面改为带笑表达"


def finalize_emotion_evidence(e):
    """没有画面证据的情绪不能写成确定情绪。

    台词能说明语气，但说不出表情；九宫格小窗、静帧、看不清脸的时候，
    唯一诚实的做法是把情绪降为 unknown 并标明视觉证据不足。
    """
    vis = [v for v in (e.get("emotionEvidenceVisual") or [])
           if evidence_is_visual("画面", v)]
    e["emotionEvidenceVisual"] = vis
    if not vis:
        e["visualEvidenceInsufficient"] = True
        note = ("缺少可靠画面证据：没有可直接观察的表情或情绪性肢体动作，"
                "情绪类型降为 unknown")
        if e.get("emotionType") in (None, "", "unknown"):
            e["emotionEvidenceNote"] = note
        else:
            _demote_emotion(e, note)
        return
    if not _visual_supports_emotion(e.get("emotionType"), vis):
        e["visualEvidenceInsufficient"] = True
        e["emotionEvidenceVisualUnsupported"] = list(vis)
        e["emotionEvidenceVisual"] = []
        note = ("画面证据不支持原情绪判断（例如笑容不能证明平静），"
                "情绪类型降为 unknown")
        if e.get("emotionType") in (None, "", "unknown"):
            e["emotionEvidenceNote"] = note
        else:
            _demote_emotion(e, note)
        return
    e["visualEvidenceInsufficient"] = False


_VISUAL_BASIS_RE = re.compile(r"画面|视觉|镜头|visual|拼图", re.I)
_TEXT_ONLY_BASIS_RE = re.compile(r"^(文本|文字|text)( ?only)?$|^文本内容$", re.I)


def basis_has_visual(basis):
    """窗口给的 evidence 是画面观察还是纯文本推断。"""
    b = str(basis or "").strip()
    if not b:
        return False
    if _VISUAL_BASIS_RE.search(b):
        return True
    if _TEXT_ONLY_BASIS_RE.match(b):
        return False
    return False


_NONVISUAL_EVIDENCE_RE = re.compile(
    r"^(文本|文字|text)|文本|无法|看不清|静态画面|"
    r"未出镜|无真人|无实体人物|无对应人物|无人员|无人出镜|"
    r"字幕|界面|封面|标题|主页|列表页|游戏画面|终端|文档|录屏|"
    r"台词|上下文|语气|推断|未见|无具体|无夸张|无明显|没有明显|"
    r"仅通过|画面保持|账号|网页|后台|口型|似乎在说话|说话状态|"
    r"正在说话|继续说话|讲述状态|陈述状态|"
    r"^unknown$|^无$", re.I)

# 只认可以直接观察的表情或明确的情绪性肢体动作。
# “表情严肃 / 表情自然 / 神情认真 / 表情平静”这类笼统描述不在其中；
# 只描述说话、口型、点头、托腮、低头、字幕、界面的条目也不在其中。
_EXPRESSION_CUE_RE = re.compile(
    r"微笑|浅笑|大笑|笑容|笑意|含笑|笑着|笑了笑|笑了|笑起来|笑出声|笑称|"
    r"咧嘴|咧开|龇牙|憋笑|笑场|笑到|"
    r"开怀大笑|嘴角上扬|皱眉|眉头|怒视|瞪|惊讶|吃惊|哭|流泪|抹泪|"
    r"捂脸|捂嘴|抱头|扶额|摊手|拍桌|前仰后合|后仰|微张")

_NEGATION_RE = re.compile(r"没有|没|无|未|毫无|缺乏|不带")


def _match_positive(s, pattern):
    """表情线索前面带否定词就不算，例如“无明显笑容”。"""
    for m in pattern.finditer(s):
        prefix = s[max(0, m.start() - 6):m.start()]
        if not _NEGATION_RE.search(prefix):
            return True
    return False


def _has_positive_cue(s):
    return _match_positive(s, _EXPRESSION_CUE_RE)


_JOY_RE = re.compile(
    r"微笑|浅笑|大笑|笑容|笑意|含笑|笑着|笑了笑|笑了|笑起来|笑出声|笑称|"
    r"咧嘴|咧开|龇牙|憋笑|笑场|笑到|"
    r"开怀大笑|嘴角上扬")
_ANGER_RE = re.compile(r"皱眉|眉头|怒视|瞪")
_SAD_RE = re.compile(r"哭|流泪|抹泪")
_SURPRISE_RE = re.compile(r"惊讶|吃惊|微张|瞪")
_EMBARRASS_RE = re.compile(r"捂脸|捂嘴")


def _visual_supports_emotion(emotion_type, vis):
    """画面里有表情，不等于能证明这个情绪。

    笑不能证明“平静”，抱头大笑也不能证明“不满”。
    平静必须靠可判读的细节，而本轮规则不接受“表情平静”这种笼统描述，
    所以没有可支持的画面时宁可降 unknown。
    """
    blob = " ".join(str(v) for v in vis)
    et = str(emotion_type or "")
    if et in ("", "unknown", "其他"):
        return True
    if et == "平静":
        return False
    if et in ("开心", "调侃", "嘲讽"):
        return _match_positive(blob, _JOY_RE)
    if et in ("不满", "愤怒"):
        return _match_positive(blob, _ANGER_RE)
    if et == "惊讶":
        return _match_positive(blob, _SURPRISE_RE)
    if et == "委屈":
        return _match_positive(blob, _SAD_RE)
    if et == "尴尬":
        return _match_positive(blob, _EMBARRASS_RE) or _match_positive(blob, _SAD_RE)
    if et == "紧张":
        return _match_positive(blob, _ANGER_RE)
    return True


def _demote_emotion(e, note):
    if e.get("emotionType") in (None, "", "unknown"):
        return
    e["emotionCandidate"] = e.get("emotionType")
    e["emotionType"] = "unknown"
    e["emotionIntensity"] = 0.0
    e["emotionExpression"] = ""
    e["emotionConfidence"] = round(min(
        float(e.get("emotionConfidence") or 0.2), 0.2), 2)
    e["emotionSource"] = "text-only"
    e["emotionEvidenceNote"] = note


def evidence_is_visual(basis, evid):
    """一条 evidence 到底是画面观察，还是文本推断/“看不见”的说明。"""
    s = str(evid or "").strip()
    if len(s) < 4:
        return False
    if _NONVISUAL_EVIDENCE_RE.search(s):
        return False
    if not basis_has_visual(basis):
        return False
    return _has_positive_cue(s)


_THIRD_PARTY_STRONG = re.compile(
    r"他说|她说|对方说|第二组打手|第三组打手|利米电竞|厘米电竞|"
    r"刘旭东的直播|辱骂你|老板说|店长说|转述|陈述者")
_DIRECT_ADDRESS = re.compile(r"你刚|你别|你他妈|你插|你懂|你说|你这|闭嘴|别插")


def enforce_type_consistency(e):
    """deep 可能被画面带偏；用台词里的人称关系做最后一道一致性校验。"""
    text = _event_text(e)
    visual = " ".join(str(x) for x in (e.get("visual") or []))
    if e.get("type") == "现场冲突":
        third = bool(_THIRD_PARTY_STRONG.search(text)) or e.get("eventForm") == "转述"
        direct = bool(_DIRECT_ADDRESS.search(text))
        if third and not direct:
            e["type"] = "转述冲突"
            e["eventForm"] = "转述"
            e["confidence"] = round(min(float(e.get("confidence") or 0.8), 0.82), 2)
            e["typeBasis"] = (str(e.get("typeBasis") or "")
                              + "；最终按第三人称转述纠正为转述冲突")
            e["typeChangedByDeep"] = True
    if (e.get("type") == "嘲讽"
            and e.get("emotionType") in ("调侃", "开心")
            and len(e.get("personIds") or []) >= 2
            and _QUESTION_RE.search(text)
            and _LAUGH_RE.search(visual)):
        e["type"] = "互怼"
        e["eventForm"] = "玩笑"
        e["confidence"] = round(min(float(e.get("confidence") or 0.8), 0.8), 2)
        e["typeBasis"] = (str(e.get("typeBasis") or "")
                          + "；最终纠正：双方都在笑且互相追问，按互怼归型，"
                            "deep 的“单方调侃”只作参考")
        e["typeChangedByDeep"] = True


def refine_event_type(e):
    raw = str(e.get("type") or "其他")
    if raw not in EVENT_TYPES and raw not in LEGACY_EVENT_TYPES:
        raw = "其他"
    text = _event_text(e)
    visual = " ".join(str(x) for x in (e.get("visual") or []))
    seats = _who_seats(e.get("who"))
    new = raw
    basis = ""
    conf = float(e.get("confidence") or 0)

    if raw == "冲突":
        if len(seats) >= 2 and _CONFRONT_VISUAL_RE.search(visual):
            new = "现场冲突"
            basis = "双方都在场，画面有正面对峙/指责/打断"
            conf = min(conf, 0.85)
        elif _REPORTED_RE.search(text) or len(seats) == 0:
            new = "转述冲突"
            basis = "转述/指控第三方，不是现场双方对峙"
            conf = min(conf, 0.82)
        elif _CONFRONT_RE.search(text):
            new = "现场冲突"
            basis = "双方都在场，画面有正面对峙"
            conf = min(conf, 0.85)
        elif re.search(r"要求|提出|建议|解决|承诺|协调", text):
            new = "回应"
            basis = "双方在场但内容是提出/协调方案，不是冲突"
            conf = min(conf, 0.75)
        elif _QUESTION_RE.search(text):
            new = "质疑"
            basis = "只有一方发言且是追问"
            conf = min(conf, 0.72)
        else:
            new = "其他"
            basis = "既无现场对峙也无明确追问，降级为其他"
            conf = min(conf, 0.55)
    elif raw == "争论":
        if _LAUGH_RE.search(visual) and len(seats) >= 2:
            new = "互怼"
            basis = "双方在场，画面有笑/缓和，不是认真吵架"
            conf = min(conf, 0.8)
        elif len(seats) <= 1:
            new = "质疑"
            basis = "只有一方发言，属于单方追问"
            conf = min(conf, 0.75)
        elif _QUESTION_RE.search(text) and re.search(r"反复|追问|质问", text):
            new = "质疑"
            basis = "连续追问，不是对等争论"
            conf = min(conf, 0.78)
    elif raw == "情绪爆发":
        basis = "情绪爆发只描述强度，情绪类型单独判断"
        e["intensityEvent"] = True

    e["typeRaw"] = raw
    e["type"] = new
    e["typeConfidence"] = round(conf, 2)
    e["typeBasis"] = basis or "原判断与证据一致"
    e["typeUncertain"] = bool(new == "其他" or conf < 0.55)

    blob = text
    if new == "转述冲突":
        form = "转述"
    elif re.search(r"引用|原话|他说.{0,8}[「“]", blob):
        form = "引用"
    elif new in ("调侃", "互怼", "笑点") and _LAUGH_RE.search(visual):
        form = "玩笑"
    elif len(seats) >= 2:
        form = "现场"
    else:
        form = "单方"
    e["eventForm"] = form
    if e["typeRaw"] != new:
        e["typeChanged"] = True


EVENT_PRIORITY = {
    "现场冲突": 10.0, "转述冲突": 9.5, "情绪爆发": 9.0, "笑点": 8.5,
    "互怼": 8.0, "争论": 7.5, "质疑": 7.0, "调侃": 6.5, "嘲讽": 6.4,
    "回应": 6.0, "解释": 5.5, "铺垫": 5.0, "反转": 4.5, "误解": 4.4,
    "结果": 4.0, "意外": 3.8, "其他": 3.0,
}


def _event_family(t):
    if t in ("现场冲突", "转述冲突", "争论", "互怼", "质疑", "情绪爆发", "嘲讽"):
        return "conflict"
    if t in ("调侃", "笑点"):
        return "play"
    return "explain"


def group_events(events):
    """先同类型合并，再按真实时间重叠归组；不同类型保留，但标 parent。"""
    events = _merge_events(events)
    n = len(events)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        for j in range(i + 1, n):
            a, b = events[i], events[j]
            inter = min(a["end"], b["end"]) - max(a["start"], b["start"])
            if inter <= 0:
                continue
            base = min(a["end"] - a["start"], b["end"] - b["start"])
            ratio = inter / base if base > 0 else 0
            if ratio < 0.4:
                continue
            same_family = _event_family(a["type"]) == _event_family(b["type"])
            # 同族（玩笑/冲突/解释）重叠 40% 就归组：同一段你来我往常被
            # 不同窗口描述成两条，不能因为描述不同就算两个独立事件。
            if not same_family and ratio < 0.6:
                continue
            if same_family and ratio < 0.4:
                continue
            if abs((a["start"] + a["end"]) / 2 - (b["start"] + b["end"]) / 2) > 180:
                continue
            union(i, j)

    buckets = {}
    for i, e in enumerate(events):
        buckets.setdefault(find(i), []).append(e)
    groups = list(buckets.values())
    groups.sort(key=lambda g: (min(e["start"] for e in g),
                               -max(e["end"] for e in g)))

    for gi, members in enumerate(groups, 1):
        span_a = min(e["start"] for e in members)
        span_b = max(e["end"] for e in members)
        contain = [e for e in members
                   if e["start"] <= span_a + 0.01 and e["end"] >= span_b - 0.01]
        longest = max(members, key=lambda e: e["end"] - e["start"])
        if (contain and (longest["end"] - longest["start"])
                >= 1.5 * max([e["end"] - e["start"] for e in members
                              if e is not longest] or [0])):
            primary = longest
        else:
            primary = max(members, key=lambda e: (
                EVENT_PRIORITY.get(e["type"], 0),
                float(e.get("confidence") or 0),
                e["end"] - e["start"]))
        for e in members:
            e["_group"] = gi
            e["_primary"] = primary is e

    # 起始/结束完全相同的两条事件，不能靠输入顺序决定谁先：加类型/摘要/
    # 窗口号做稳定 tiebreaker，保证 workers=1/2/4 得到同样的 id 序列。
    events.sort(key=lambda e: (round(float(e["start"]), 3),
                               -round(float(e["end"]), 3),
                               not e.get("_primary"),
                               str(e.get("type") or ""),
                               str(e.get("summary") or "")[:60],
                               int(e.get("window") if e.get("window") is not None else -1)))
    for i, e in enumerate(events, 1):
        e["id"] = "e%d" % i
    for e in events:
        gi = e["_group"]
        members = groups[gi - 1]
        primary = next(x for x in members if x.get("_primary"))
        e["groupId"] = "g%d" % gi
        e["parentEventId"] = None if e is primary else primary["id"]
        e["relatedEventIds"] = [x["id"] for x in members if x is not e]

    event_groups = []
    for gi, members in enumerate(groups, 1):
        primary = next(x for x in members if x.get("_primary"))
        event_groups.append({
            "groupId": "g%d" % gi,
            "primaryEventId": primary["id"],
            "eventIds": [x["id"] for x in sorted(
                members, key=lambda y: (0 if y is primary else 1, y["start"]))],
            "types": [x["type"] for x in sorted(
                members, key=lambda y: (0 if y is primary else 1, y["start"]))],
            "start": round(min(x["start"] for x in members), 2),
            "end": round(max(x["end"] for x in members), 2),
            "summary": primary.get("summary") or "",
        })
    event_groups.sort(key=lambda g: g["start"])
    for e in events:
        e.pop("_group", None)
        e.pop("_primary", None)
    return events, event_groups


def rebuild_groups_meta(events):
    """deep 复核可能改类型，组关系不变，但组摘要要按最终字段重算。"""
    buckets = {}
    for e in events:
        buckets.setdefault(e.get("groupId") or "g0", []).append(e)
    out = []
    for gid, members in buckets.items():
        primary = next((e for e in members if not e.get("parentEventId")),
                       members[0])
        ordered = sorted(members, key=lambda e: (
            0 if e is primary else 1, e["start"], -e["end"]))
        out.append({
            "groupId": gid,
            "primaryEventId": primary["id"],
            "eventIds": [e["id"] for e in ordered],
            "types": [e["type"] for e in ordered],
            "start": round(min(e["start"] for e in members), 2),
            "end": round(max(e["end"] for e in members), 2),
            "summary": primary.get("summary") or "",
        })
    out.sort(key=lambda g: g["start"])
    return out


def regroup_events(events):
    """deep 复核会改事件时间；归组必须按最终时间重算，否则同一段内容
    会留在两个组里，决策层就会把同一段剪两遍。

    id 保持不变（deep/threads 都引用它），只重算 groupId/parentEventId。
    """
    events = list(events or [])
    n = len(events)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # 原来同组的必须还在一组：避免一次重算把已经归好的事件拆散
    by_gid = {}
    for i, e in enumerate(events):
        by_gid.setdefault(e.get("groupId") or "", []).append(i)
    for ids in by_gid.values():
        for j in ids[1:]:
            union(ids[0], j)

    for i in range(n):
        for j in range(i + 1, n):
            a, b = events[i], events[j]
            inter = min(float(a["end"]), float(b["end"])) - max(
                float(a["start"]), float(b["start"]))
            if inter <= 0:
                continue
            base = min(float(a["end"]) - float(a["start"]),
                       float(b["end"]) - float(b["start"]))
            if base <= 0:
                continue
            ratio = inter / base
            same = _event_family(a["type"]) == _event_family(b["type"])
            if ratio < (0.4 if same else 0.6):
                continue
            if abs((a["start"] + a["end"]) / 2
                   - (b["start"] + b["end"]) / 2) > 180:
                continue
            union(i, j)

    buckets = {}
    for i, e in enumerate(events):
        buckets.setdefault(find(i), []).append(e)
    groups = sorted(buckets.values(),
                    key=lambda g: (min(float(e["start"]) for e in g),
                                   -max(float(e["end"]) for e in g)))
    for gi, members in enumerate(groups, 1):
        prev = next((e for e in members if not e.get("parentEventId")), None)
        primary = prev or max(members, key=lambda e: (
            EVENT_PRIORITY.get(e.get("type"), 0),
            float(e.get("confidence") or 0),
            float(e["end"]) - float(e["start"])))
        for e in members:
            e["groupId"] = "g%d" % gi
            e["parentEventId"] = None if e is primary else primary.get("id")
            e["relatedEventIds"] = [x.get("id") for x in members
                                    if x is not e and x.get("id")]
    return events, rebuild_groups_meta(events)


def thread_coverage(events, threads):
    """事件线覆盖率：只统计组代表；子事件随组代表一起算覆盖。"""
    prim_by_group = {}
    for e in events:
        if not e.get("parentEventId"):
            prim_by_group[e.get("groupId")] = e.get("id")
    covered = set()
    for t in threads or []:
        for n in t.get("events") or []:
            eid = "e%s" % n
            covered.add(eid)
            hit = next((e for e in events if e.get("id") == eid), None)
            if hit:
                covered.add(prim_by_group.get(hit.get("groupId")))
    covered_prim = [pid for pid in prim_by_group.values() if pid in covered]
    key_types = ("互怼", "现场冲突", "转述冲突", "情绪爆发", "反转")
    key = [e for e in events if e.get("type") in key_types]
    miss_key = [e["id"] for e in key
                if prim_by_group.get(e.get("groupId")) not in covered]
    return {
        "primaries": len(prim_by_group),
        "coveredPrimaries": len(covered_prim),
        "coveredGroups": [g for g, pid in prim_by_group.items()
                          if pid in covered],
        "keyEvents": [e["id"] for e in key],
        "uncoveredKeyEvents": miss_key,
        "note": "只按可说明的回应/反转/结果串线，不为覆盖率硬串主题",
    }


def analyze_window(material, segs, w, out_dir, force=False, on_event=None):
    """分析一个 30 秒窗。命中缓存直接返回。"""
    cache = Path(out_dir) / "windows" / ("w%04d.json" % w["index"])
    fp = transcript_fingerprint(segs)
    if cache.exists() and not force:
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
            if (old.get("ok")
                    and old.get("meta", {}).get("prompt") == PROMPT_VERSION
                    and old.get("meta", {}).get("transcript") == fp
                    and old.get("meta", {}).get("model") == MODEL):
                old["cached"] = True
                return old
        except Exception:  # noqa: BLE001
            pass

    lines = _window_lines(segs, w["start"], w["end"])

    ptext = "\n".join(
        "#u%d  %s–%s  %s" % (i, _mmss(s["start"]), _mmss(s["end"]), s["text"])
        for i, s in lines) or "（这一窗没有转写台词，只能看画面）"
    sheet = _sheet_for_window(material, w["start"], w["end"],
                              Path(out_dir) / "sheets")
    if not sheet:
        return {"ok": False, "error": "取帧失败", "meta": {"index": w["index"]}}

    b64 = base64.b64encode(Path(sheet["path"]).read_bytes()).decode()
    prompt = WINDOW_PROMPT.format(
        n=len(sheet["times"]), types=" / ".join(EVENT_TYPES), lines=ptext)
    r = _post_with_fallback(prompt, b64, on_event=on_event, timeout=300)
    # 第103轮：解析失败不再直接作废这一窗 —— 先做一次「只修格式」的请求，
    # 仍然不行才失败，并把原始响应按 sha256 写进 llm_incidents.jsonl。
    L = _llmjson()
    info = L.ensure(
        r.get("text") or "", _text_post, kind="understand.window",
        schema=WINDOW_SCHEMA_HINT,
        validator=lambda o: L.validate_window(
            o, w["start"], w["end"], EVENT_TYPES),
        log_path=Path(out_dir) / "llm_incidents.jsonl",
        label="w%04d" % w["index"],
        allow_repair=bool(r.get("ok")))
    obj = info.get("obj") if r.get("ok") else None
    if not obj:
        return {"ok": False,
                "error": "解析失败（%s）" % (info.get("status") or "parse_failed"),
                "meta": {"index": w["index"], "start": w["start"],
                         "end": w["end"], "prompt": PROMPT_VERSION,
                         "model": MODEL, "transcript": fp,
                         "repair": {"status": info.get("status"),
                                    "attempts": info.get("repairAttempts")},
                         "errors": r.get("errors")}}
    win_warn = L.window_warnings(obj, w["start"], w["end"], EVENT_TYPES)

    valid_u = {i for i, _ in lines}
    utt = []
    for row in obj.get("utterances") or []:
        if not isinstance(row, dict):
            continue
        try:
            ui = int(row.get("u"))
        except Exception:  # noqa: BLE001
            continue
        if ui not in valid_u:
            continue
        utt.append({
            "u": ui,
            "speaker": str(row.get("speaker") or "unknown")[:40],
            "emotion": str(row.get("emotion") or "")[:12],
            "evidence": str(row.get("evidence") or "")[:300],
            "basis": str(row.get("basis") or "")[:40],
            "confidence": round(float(row.get("confidence") or 0.5), 2),
        })

    events = []
    for row in obj.get("events") or []:
        if not isinstance(row, dict):
            continue
        ids = []
        u_refs = row.get("u")
        if not isinstance(u_refs, list):
            u_refs = [u_refs] if u_refs is not None else []
        for ui in u_refs:
            try:
                n = int(ui)
            except Exception:  # noqa: BLE001
                continue
            if n in valid_u:
                ids.append(n)
        etype = str(row.get("type") or "其他")
        if etype not in EVENT_TYPES:
            etype = "其他"
        if ids:
            a = min(segs[i]["start"] for i in ids)
            b = max(segs[i]["end"] for i in ids)
        else:
            tr = row.get("t") or []
            ta = _tc_to_sec(tr[0]) if len(tr) > 0 else None
            tb = _tc_to_sec(tr[1]) if len(tr) > 1 else None
            a = ta if ta is not None else float(w["start"])
            b = tb if tb is not None else float(min(w["end"], a + 8.0))
            a = max(float(w["start"]), min(float(w["end"]), a))
            b = max(a + 0.5, min(float(w["end"]), b))
        events.append({
            "type": etype,
            "start": round(a, 2),
            "end": round(b, 2),
            "u": ids,
            "who": [str(x)[:40] for x in (row.get("who") or [])][:5],
            "summary": str(row.get("summary") or "")[:300],
            "context": str(row.get("context") or "")[:300],
            "quotes": [str(x)[:160] for x in (row.get("quotes") or [])][:4],
            "visual": [str(x)[:160] for x in (row.get("visual") or [])][:4],
            "confidence": round(float(row.get("confidence") or 0.5), 2),
            "needsContext": bool(row.get("needs_context")),
        })

    data = {
        "ok": True,
        "meta": {
            "index": w["index"],
            "start": w["start"],
            "end": w["end"],
            "prompt": PROMPT_VERSION,
            "model": r.get("model") or MODEL,
            "usage": r.get("usage") or {},
            "seconds": r.get("seconds"),
            "transcript": fp,
            "sheet": sheet["path"],
            "analyzedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "repair": {"status": info.get("status"),
                       "attempts": info.get("repairAttempts"),
                       "warnings": win_warn},
        },
        "people": _merge_people(obj.get("people")),
        "shots": [{"t": str(s.get("t") or ""), "what": str(s.get("what") or "")[:200]}
                  for s in (obj.get("shots") or []) if isinstance(s, dict)][:20],
        "utterances": utt,
        "events": events,
        "uncertain": [str(x)[:200] for x in (obj.get("uncertain") or [])][:10],
    }
    _atomic_write(cache, json.dumps(data, ensure_ascii=False, indent=1))
    return data


# ---------------------------------------------------------------- 第三层 深入

DEEP_PROMPT = """这是一段 {sec:.0f} 秒的逐秒拼图（每秒 1 格，格子底部烧了秒数），
外加这一段的台词和一条待核实的事件判断。请对照画面和台词，判断是否成立，
并给出更准确的类型、事件形态和情绪。

待核实事件：
类型：{etype}
时间：{start} – {end}
当前判断：{summary}
已有证据：{evidence}

必须区分这五个东西：
1. 事件类型：铺垫/质疑/互怼/争论/现场冲突/转述冲突/嘲讽/调侃/笑点/误解/
   解释/反转/意外/情绪爆发/回应/结果/其他。
2. 事件形态：现场 / 转述 / 引用 / 玩笑 / 单方。
3. 情绪类型：愤怒/不满/嘲讽/调侃/开心/尴尬/惊讶/委屈/紧张/平静/其他/unknown。
4. 情绪强度：0~1 的数字。
5. 表达方式：例如「带笑夸张吐槽」「平静陈述」「语速加快」「无奈苦笑」。

判断规则（逐条执行，不要只看关键词）：
- 如果画面里有人在笑、嘴角上扬、捂嘴笑，不能判「愤怒」；应按笑的性质判
  「调侃」「嘲讽」或「开心」。
- 「情绪爆发」只表示表达强度高，不等于愤怒；必须单独判断情绪类型。
- 一个人在讲述过去发生的冲突、引用别人的话、转述第三方指责时，
  事件形态应为「转述」或「引用」，事件类型用「转述冲突」，不能记成「现场冲突」。
- 双方带笑互相追问、互相拆台，用「互怼」；单方面连续追问用「质疑」；
  「争论」只留给双方认真对立、气氛没有缓和的情况。
- 画面和台词都看不出来时，情绪类型填 unknown，不要猜。
- 台词只能引用给你编号的 #u 行，不许编时间。
- 证据必须具体：文字证据引用原话，画面证据描述动作/表情/镜头。
- 只输出 JSON，不要解释，不要 markdown。

输出：
{{"verdict": "confirm|refine|refute|unclear",
  "type": "上面事件类型里的一个",
  "event_form": "现场|转述|引用|玩笑|单方",
  "u": [编号...],
  "summary": "更准确的一句话",
  "emotion": {{"type": "情绪类型", "intensity": 0.0,
    "expression": "表达方式", "evidence_text": ["原话或 #u 编号"],
    "evidence_visual": ["画面证据"], "confidence": 0.0}},
  "visual": ["画面证据"],
  "confidence": 0.0,
  "why": "为什么这样判断"}}

台词：
{lines}
"""


def deep_dive(material, segs, event, out_dir, force=False, on_event=None):
    idx = event.get("id") or ("d_%06.1f_%s" % (event["start"], event["type"]))
    cache = Path(out_dir) / "deep" / (idx + ".json")
    ev_sig = hashlib.sha1(("%s|%.2f|%.2f|%s" % (
        event.get("type"), float(event["start"]), float(event["end"]),
        event.get("summary") or "")).encode("utf-8")).hexdigest()[:12]
    if cache.exists() and not force:
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
            # 事件 id 会随新增窗口重排；用「类型+起止+摘要」指纹确认还是同一条事件，
            # 否则 e13 可能已经变成另一条，旧复核结果不能复用。
            if ((old.get("meta") or {}).get("event") == ev_sig
                    and (old.get("meta") or {}).get("prompt") == DEEP_PROMPT_VERSION):
                old["cached"] = True
                return old
        except Exception:  # noqa: BLE001
            pass
    dur = float(material["duration"])
    span = float(event["end"]) - float(event["start"])
    if span > DEEP_SECONDS - 3.0:
        # 长事件取「结尾那一段」：冲突的反击、笑点的包袱通常落在后面
        a = max(0.0, float(event["end"]) - (DEEP_SECONDS - 3.0))
        b = min(dur, a + DEEP_SECONDS)
    else:
        a = max(0.0, event["start"] - 3.0)
        b = min(dur, max(event["end"] + 5.0, a + 8.0))
        if b - a > DEEP_SECONDS:
            b = a + DEEP_SECONDS

    times = []
    t = a
    while t < b:
        times.append(round(t, 2))
        t += DEEP_STEP
    entries = []
    for t in times:
        out = Path(out_dir) / "sheets" / ("d_%07.2f.jpg" % t)
        if not out.exists():
            try:
                frames.grab(material["path"], t, out=out, long_edge=560)
            except Exception:  # noqa: BLE001
                continue
        if out.exists():
            entries.append({"path": str(out), "label": "%.2f" % t})
    if not entries:
        return {"ok": False, "error": "取帧失败"}
    page = Path(out_dir) / "sheets" / ("deep_%06.1f.jpg" % a)
    info = engine.probe(material["path"])
    contact_sheet._compose(entries, info.get("width") or 1280,
                           info.get("height") or 720, page,
                           footer="%s – %s · 每秒 1 格" % (_mmss(a), _mmss(b)))

    lines = _window_lines(segs, a, b)
    ptext = "\n".join("#u%d  %s–%s  %s" % (i, _mmss(s["start"]),
                                          _mmss(s["end"]), s["text"])
                      for i, s in lines) or "（这一段没有台词）"
    prompt = DEEP_PROMPT.format(
        sec=b - a, etype=event.get("type"), start=_mmss(event["start"]),
        end=_mmss(event["end"]), summary=event.get("summary", ""),
        evidence=" / ".join((event.get("quotes") or []) + (event.get("visual") or [])),
        lines=ptext)
    b64 = base64.b64encode(page.read_bytes()).decode()
    r = _post_with_fallback(prompt, b64, on_event=on_event, timeout=300)
    obj = _parse_obj(r.get("text")) if r.get("ok") else None
    if not obj:
        return {"ok": False, "error": "解析失败", "errors": r.get("errors")}
    valid = {i for i, _ in lines}
    ids = []
    for ui in obj.get("u") or []:
        try:
            n = int(ui)
        except Exception:  # noqa: BLE001
            continue
        if n in valid:
            ids.append(n)
    if ids:
        start = min(segs[i]["start"] for i in ids)
        end = max(segs[i]["end"] for i in ids)
    else:
        start, end = event["start"], event["end"]
    emotion_obj = obj.get("emotion")
    if not isinstance(emotion_obj, dict):
        emotion_obj = {
            "type": obj.get("emotion") or "",
            "intensity": None,
            "expression": obj.get("emotion_expression") or "",
            "evidence_text": [obj.get("emotion_evidence")] if obj.get("emotion_evidence") else [],
            "evidence_visual": [],
            "confidence": None,
        }
    out = {
        "ok": True,
        "id": idx,
        "verdict": str(obj.get("verdict") or "unclear"),
        "type": str(obj.get("type") or event.get("type")),
        "eventForm": str(obj.get("event_form") or ""),
        "start": round(start, 2),
        "end": round(end, 2),
        "u": ids,
        "summary": str(obj.get("summary") or event.get("summary") or "")[:300],
        "emotion": str(emotion_obj.get("type") or "")[:20],
        "emotionIntensity": emotion_obj.get("intensity"),
        "emotionExpression": str(emotion_obj.get("expression") or "")[:60],
        "emotionEvidence": " / ".join(
            str(x)[:200] for x in (emotion_obj.get("evidence_text") or []))[:500],
        "emotionEvidenceVisual": [
            str(x)[:160] for x in (emotion_obj.get("evidence_visual") or [])][:4],
        "emotionConfidence": emotion_obj.get("confidence"),
        "visual": [str(x)[:160] for x in (obj.get("visual") or [])][:4],
        "confidence": round(float(obj.get("confidence") or 0.5), 2),
        "emotionVerdict": str(emotion_obj.get("type") or "")[:20],
        "why": str(obj.get("why") or "")[:300],
        "meta": {"model": r.get("model"), "usage": r.get("usage") or {},
                 "seconds": r.get("seconds"), "prompt": DEEP_PROMPT_VERSION,
                 "sheet": str(page), "event": ev_sig},
    }
    _atomic_write(cache, json.dumps(out, ensure_ascii=False, indent=1))
    return out


# ---------------------------------------------------------------- 第四层 关联

LINK_PROMPT = """下面是同一条直播里的事件组代表（每组只给主事件，已去掉同段的重复描述），
按真实时间排好。请找出跨时间段的真实关联：前后铺垫、同一话题的回应、先质疑后回应、
先冲突后反转/结果。

硬性规则：
- 只能引用给你的编号，不许编造事件。
- 一条线至少两个事件。不能只因为「主题相似」就硬串；必须能说出后一条如何
  回应、反驳、收尾或反转前一条。
- 类型是 互怼 / 现场冲突 / 转述冲突 / 情绪爆发 / 反转 的事件是重点，
  每个这样的重点事件都要出现在某条线里（可以并进最相关的那条）。
- 事件必须按真实发生时间排列；arc 与 events 一一对应。
- arc 只能从这六个词里选：{arcs}。
- 如果没有明确的回应/反转/结果，就少写一条线，不要凑数。
- 最多 5 条线；多个话题就分开写。
- 只输出 JSON，不要解释。

输出：
{{"threads": [{{"topic": "话题一句话", "events": ["e3","e7"], "arc": ["铺垫","冲突","结果"],
  "note": "为什么把它们串起来（必须写后一条如何回应前一条）", "confidence": 0.7}}],
 "repeats": [{{"phrase": "反复出现的说法", "events": ["e1","e9"], "note": "含义变化"}}],
 "uncertain": ["拿不准的关系"]}}

事件清单：
{list}
"""


def link_events(events, out_dir, force=False, on_event=None):
    primaries = [e for e in events if not e.get("parentEventId")]
    cache = Path(out_dir) / "global.json"
    ev_fp = hashlib.sha1(json.dumps(
        [LINK_PROMPT_VERSION,
         [[e.get("id"), e.get("type"), round(float(e.get("start") or 0), 2),
           round(float(e.get("end") or 0), 2), e.get("summary")]
          for e in primaries]], ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    if cache.exists() and not force:
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
            if ((old.get("meta") or {}).get("events") == ev_fp
                    and (old.get("meta") or {}).get("prompt") == LINK_PROMPT_VERSION):
                old["cached"] = True
                return old
        except Exception:  # noqa: BLE001
            pass
    if len(primaries) < 2:
        return {"ok": False, "error": "事件太少"}
    by_num = {}
    for e in primaries:
        m = re.match(r"e(\d+)$", str(e.get("id") or ""))
        if m:
            by_num[int(m.group(1))] = e
    lines = []
    for num in sorted(by_num):
        e = by_num[num]
        quote = ("  「%s」" % e["quotes"][0][:40]) if e.get("quotes") else ""
        lines.append("e%d  %s–%s  [%s]  %s%s  (置信 %.2f)"
                     % (num, _mmss(e["start"]), _mmss(e["end"]), e["type"],
                        e.get("summary", ""), quote,
                        float(e.get("confidence") or 0)))
    prompt = LINK_PROMPT.format(list="\n".join(lines), arcs=" / ".join(ARC_LABELS))
    r = _post_with_fallback(prompt, None, models=[LINK_MODEL],
                            timeout=300, max_tokens=3000, on_event=on_event)
    obj = _parse_obj(r.get("text")) if r.get("ok") else None
    if not obj:
        return {"ok": False, "error": "解析失败", "errors": r.get("errors")}

    def to_event_ids(refs):
        out = []
        for ref in refs or []:
            m = re.match(r"e?(\d+)$", str(ref).strip())
            if m and int(m.group(1)) in by_num:
                n = int(m.group(1))
                if n not in out:
                    out.append(n)
        return out

    def arc_for(etype):
        if etype == "铺垫":
            return "铺垫"
        if etype in ("质疑",):
            return "提出问题"
        if etype in ("回应", "解释", "调侃", "笑点"):
            return "回应"
        if etype in ("现场冲突", "转述冲突", "争论", "互怼", "情绪爆发", "嘲讽"):
            return "冲突"
        if etype == "反转":
            return "反转"
        if etype == "结果":
            return "结果"
        return "回应"

    def norm_arc(label):
        s = str(label or "")
        if "铺垫" in s:
            return "铺垫"
        if "提出" in s or "质疑" in s:
            return "提出问题"
        if "回应" in s or "解释" in s or "澄清" in s:
            return "回应"
        if "冲突" in s or "争吵" in s or "争执" in s or "对抗" in s:
            return "冲突"
        if "反转" in s:
            return "反转"
        if "结果" in s or "结局" in s or "收尾" in s:
            return "结果"
        return ""

    out = {"ok": True, "threads": [], "repeats": [],
           "uncertain": [str(x)[:200] for x in (obj.get("uncertain") or [])][:10],
           "meta": {"model": r.get("model"), "usage": r.get("usage") or {},
                    "seconds": r.get("seconds"),
                    "events": ev_fp, "prompt": LINK_PROMPT_VERSION,
                    "at": time.strftime("%Y-%m-%d %H:%M:%S")}}
    for t in obj.get("threads") or []:
        ids = to_event_ids(t.get("events"))
        if len(ids) < 2:
            continue
        pairs = [(n, by_num[n]["start"], by_num[n]["end"]) for n in ids]
        sorted_pairs = sorted(pairs, key=lambda x: (x[1], x[2]))
        fixed = [p[0] for p in sorted_pairs]
        raw_arc = [str(x)[:20] for x in (t.get("arc") or [])]
        if len(raw_arc) != len(ids):
            arcs = [arc_for(by_num[n]["type"]) for n in fixed]
        else:
            by_id = {n: raw_arc[i] for i, n in enumerate(ids)}
            arcs = [norm_arc(by_id[n]) or arc_for(by_num[n]["type"]) for n in fixed]
        out["threads"].append({
            "topic": str(t.get("topic") or "")[:120],
            "events": fixed,
            "arc": arcs,
            "eventTypes": [by_num[n]["type"] for n in fixed],
            "timeOrderFixed": fixed != ids,
            "note": str(t.get("note") or "")[:300],
            "confidence": round(float(t.get("confidence") or 0.5), 2),
        })
    for t in obj.get("repeats") or []:
        ids = to_event_ids(t.get("events"))
        if not ids:
            continue
        out["repeats"].append({"phrase": str(t.get("phrase") or "")[:60],
                               "events": ids,
                               "note": str(t.get("note") or "")[:300]})
    # 一条线只讲一个故事：后写出的线如果和已有线共用事件，保留置信更高的那条。
    kept = []
    for t in sorted(out["threads"], key=lambda x: -float(x.get("confidence") or 0)):
        if any(set(t["events"]) & set(k["events"]) for k in kept):
            continue
        kept.append(t)
    kept.sort(key=lambda t: min(by_num[n]["start"] for n in t["events"]))
    out["threads"] = kept
    _atomic_write(cache, json.dumps(out, ensure_ascii=False, indent=1))
    return out


# ---------------------------------------------------------------- 汇总

def _progress_write(out_dir, payload):
    _atomic_write(Path(out_dir) / "progress.json",
                  json.dumps(payload, ensure_ascii=False, indent=1))


def _lifetime_usage(out_dir):
    """累计这条素材历来花掉的模型调用（含已缓存窗口），不是本次增量。"""
    tot = {"calls": 0, "promptTokens": 0, "completionTokens": 0,
           "modelSeconds": 0.0}
    out_dir = Path(out_dir)
    files = []
    for sub in ("windows", "deep"):
        d = out_dir / sub
        if d.is_dir():
            files.extend(sorted(d.glob("*.json")))
    g = out_dir / "global.json"
    if g.exists():
        files.append(g)
    for p in files:
        try:
            meta = json.loads(p.read_text(encoding="utf-8")).get("meta") or {}
        except Exception:  # noqa: BLE001
            continue
        u = meta.get("usage") or {}
        if not u:
            continue
        tot["calls"] += 1
        tot["promptTokens"] += int(u.get("prompt_tokens") or 0)
        tot["completionTokens"] += int(u.get("completion_tokens") or 0)
        tot["modelSeconds"] += float(meta.get("seconds") or 0)
    tot["modelSeconds"] = round(tot["modelSeconds"], 1)
    return tot


def cancelling(job_id):
    """后台任务是否已被要求取消。没有 job 上下文时永远 False。"""
    if not job_id:
        return False
    return (_JOBS.get(job_id) or {}).get("status") == "cancelling"


def content_windows(windows):
    """需要真正理解的窗口：有台词、有人声，或扫描判定为高优先级。

    纯静音窗口不参与覆盖率分母。否则长视频里几段静音会永远把
    coverage 卡在 90%，看起来像漏分析。
    """
    out = []
    for w in windows or []:
        if (int(w.get("utterances") or 0) > 0
                or float(w.get("speechSeconds") or 0) > 0.5
                or int(w.get("priority") or 0) >= 1):
            out.append(w)
    return out


def _merge_ranges(rows):
    out = []
    for r in sorted(rows, key=lambda x: float(x["start"])):
        if out and float(r["start"]) <= float(out[-1]["end"]) + 0.01:
            out[-1]["end"] = max(float(out[-1]["end"]), float(r["end"]))
        else:
            out.append({"start": float(r["start"]), "end": float(r["end"])})
    for r in out:
        r["start"] = round(r["start"], 2)
        r["end"] = round(r["end"], 2)
        r["seconds"] = round(r["end"] - r["start"], 2)
    return out


def coverage_report(windows, done_idx, failed, budget=None):
    """覆盖率只按内容窗口算，并给出真实的未处理时间区间。

    这是本轮的核心不变量：部分理解必须被明确标出来，不能伪装成
    “素材里只有这么多事件”。
    """
    windows = list(windows or [])
    content = content_windows(windows)
    content_ids = {w["index"] for w in content}
    done_idx = set(int(x) for x in (done_idx or []))
    total_sec = sum(max(0.0, float(w["end"]) - float(w["start"])) for w in content)
    done_sec = sum(max(0.0, float(w["end"]) - float(w["start"]))
                   for w in content if w["index"] in done_idx)
    pending = [w for w in content if w["index"] not in done_idx]
    failed_idx = sorted({int(f.get("window")) for f in (failed or [])
                         if isinstance(f, dict) and f.get("window") is not None})
    if total_sec <= 0:
        ratio = 1.0 if not content else 0.0
    else:
        ratio = done_sec / total_sec
    reason = ""
    if pending:
        if budget:
            reason = "budget:maxWindows=%s" % budget
        elif failed_idx and all(w["index"] in failed_idx for w in pending):
            reason = "blocked:window_failures"
        else:
            reason = "partial:not_processed"
    return {
        "analyzedWindows": sorted(done_idx & content_ids),
        "pendingWindows": [w["index"] for w in pending],
        "failedWindows": failed or [],
        "windowsTotal": len(content),
        "windowsAnalyzed": len(done_idx & content_ids),
        "allWindows": len(windows),
        "skippedSilentWindows": [w["index"] for w in windows
                                 if w["index"] not in content_ids],
        "coverageRatio": round(ratio, 4),
        "coveredSeconds": round(done_sec, 2),
        "totalSeconds": round(total_sec, 2),
        "analyzedRanges": _merge_ranges([
            {"start": w["start"], "end": w["end"]} for w in content
            if w["index"] in done_idx]),
        "unprocessedRanges": _merge_ranges([
            {"start": w["start"], "end": w["end"]} for w in pending]),
        "partial": bool(pending),
        "complete": not pending,
        "reason": reason,
        "budgetLimited": bool(pending and budget),
        "note": ("还有未分析的内容窗口；先补齐再判断素材是否足够"
                 if pending else "所有含语音的窗口都已分析"),
    }


# ---------------------------------------------------------------- 高召回扫描

RECALL_PROMPT = """你在做直播/访谈素材的“高召回”事件扫描，目标是尽量别漏掉可剪的内容。

下面是 {sec:.0f} 秒的一段台词，带编号 #u<句号> 和原片时间。
「前文」「后文」只用来理解上下文，事件必须落在【本段】里，不能引用前文/后文的时间。

要求：
1. 只根据台词判断，不要编画面、不要编人物身份；画面可以写 unknown。
2. 宁可多报，不要漏报。不确定也可以报，confidence 写 0.3。
3. 不要把每一句都当事件。一个事件可以覆盖连续几句（给 u 数组）。
4. 关注：铺垫、质疑、互怼、争论、现场冲突、转述冲突、嘲讽、调侃、笑点、
   误解、解释、反转、意外、情绪爆发、回应、结果、其他。
5. 「一个人讲过去发生的冲突」不是现场冲突，类型写转述冲突。
6. 如果这段确实没有值得剪的内容，返回空数组。
7. 只输出 JSON，不要解释，不要 markdown。

输出：
{{"moments": [{{"u": [12, 13], "type": "争执|调侃|笑点|铺垫|反转|回应|解释|其他",
  "why": "一句话说清这里发生了什么、为什么值得留",
  "confidence": 0.0, "context_dependency": true}}],
  "uncertain": ["拿不准的"]}}

本段时间：{a}–{b}
台词：
{lines}
"""


def _recall_type(raw):
    s = str(raw or "").strip()
    alias = {
        "争执": "争论", "争吵": "争论", "口角": "争论", "互喷": "互怼",
        "冲突": "现场冲突", "吵架": "现场冲突", "打架": "现场冲突",
        "讲冲突": "转述冲突", "转述": "转述冲突", "引用冲突": "转述冲突",
        "玩笑": "调侃", "搞笑": "笑点", "笑": "笑点", "幽默": "笑点",
        "情绪": "情绪爆发", "爆发": "情绪爆发", "惊讶": "意外",
        "提问": "质疑", "追问": "质疑", "信息": "解释", "说明": "解释",
        "承接": "回应", "收尾": "结果", "结论": "结果", "背景": "铺垫",
    }
    if s in EVENT_TYPES:
        return s
    if s in alias:
        return alias[s]
    for k, v in alias.items():
        if k and k in s:
            return v
    for t in EVENT_TYPES:
        if t in s:
            return t
    return "其他"


def _recall_blocks(segs, block=RECALL_BLOCK):
    """按时间切块，块里至少有一句台词。返回 [(a, b, [utt idx])]。"""
    if not segs:
        return []
    end = max(float(s["end"]) for s in segs)
    out, a = [], 0.0
    while a < end:
        b = min(end, a + block)
        ids = [i for i, s in enumerate(segs)
               if float(s["end"]) > a and float(s["start"]) < b]
        if ids:
            out.append((round(a, 2), round(b, 2), ids))
        a = b
    return out


def recall_moments(material, segs, out_dir, force=False, on_event=None):
    """第二阶段：纯台词的高召回扫描。只补候选，不改任何已有事件。"""
    ev = on_event or (lambda e: None)
    out_dir = Path(out_dir)
    cache_dir = out_dir / "recall"
    cache_dir.mkdir(parents=True, exist_ok=True)
    fp = transcript_fingerprint(segs)
    blocks = _recall_blocks(segs)
    rows, errors, calls = [], [], 0
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    for bi, (a, b, ids) in enumerate(blocks, 1):
        cache = cache_dir / ("b%03d.json" % bi)
        old = None
        if cache.exists() and not force:
            try:
                cand = json.loads(cache.read_text(encoding="utf-8"))
                meta = cand.get("meta") or {}
                if (cand.get("ok") and meta.get("prompt") == RECALL_VERSION
                        and meta.get("transcript") == fp
                        and meta.get("model") in (None, MODEL, "")):
                    old = cand
            except Exception:  # noqa: BLE001
                old = None
        if old is None:
            before = [(i, s) for i, s in enumerate(segs)
                      if float(s["end"]) <= a][-2:]
            after = [(i, s) for i, s in enumerate(segs)
                     if float(s["start"]) >= b][:2]
            lines = []
            for i, s in before:
                lines.append("前文 #u%d  %s–%s  %s"
                             % (i, _mmss(s["start"]), _mmss(s["end"]), s["text"]))
            for i in ids:
                s = segs[i]
                lines.append("#u%d  %s–%s  %s"
                             % (i, _mmss(s["start"]), _mmss(s["end"]), s["text"]))
            for i, s in after:
                lines.append("后文 #u%d  %s–%s  %s"
                             % (i, _mmss(s["start"]), _mmss(s["end"]), s["text"]))
            prompt = RECALL_PROMPT.format(
                sec=b - a, a=_mmss(a), b=_mmss(b), lines="\n".join(lines))
            ev({"type": "recall", "text": "高召回 %d/%d  %s–%s"
                % (bi, len(blocks), _mmss(a), _mmss(b))})
            r = _post_with_fallback(prompt, None, timeout=240,
                                    max_tokens=3000, on_event=ev)
            L = _llmjson()
            info = L.ensure(
                r.get("text") or "", _text_post, kind="understand.recall",
                schema=RECALL_SCHEMA_HINT,
                validator=lambda o: L.validate_recall(o, ids),
                log_path=out_dir / "llm_incidents.jsonl",
                label="b%03d" % bi, allow_repair=bool(r.get("ok")))
            obj = info.get("obj") if r.get("ok") else None
            if not obj:
                errors.append({"block": bi, "start": a, "end": b,
                               "error": ("解析失败（%s）" % info.get("status"))
                                        if r.get("ok") else
                                        "; ".join(r.get("errors") or [])[:300],
                               "repairAttempts": info.get("repairAttempts")})
                continue
            old = {
                "ok": True,
                "meta": {"prompt": RECALL_VERSION,
                         "model": r.get("model") or MODEL,
                         "transcript": fp,
                         "usage": r.get("usage") or {},
                         "seconds": r.get("seconds"),
                         "start": a, "end": b, "block": bi,
                         "repair": {"status": info.get("status"),
                                    "attempts": info.get("repairAttempts")},
                         "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                "moments": [{
                    "u": [int(x) for x in (m.get("u") or [])
                          if str(x).strip().lstrip("-").isdigit()],
                    "type": str(m.get("type") or "其他")[:20],
                    "why": str(m.get("why") or "")[:300],
                    "confidence": round(float(m.get("confidence") or 0.4), 2),
                    "contextDependency": bool(m.get("context_dependency")),
                } for m in (obj.get("moments") or [])],
                "uncertain": [str(x)[:200] for x in (obj.get("uncertain") or [])][:8],
            }
            u = old["meta"].get("usage") or {}
            usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
            calls += 1
            _atomic_write(cache, json.dumps(old, ensure_ascii=False, indent=1))
        rows.append(old)

    moments = []
    for bi, (a, b, ids) in enumerate(blocks, 1):
        block = next((r for r in rows
                      if (r.get("meta") or {}).get("block") == bi), None)
        if not block:
            continue
        valid = set(ids)
        for m in block.get("moments") or []:
            refs = [i for i in (m.get("u") or []) if i in valid]
            if not refs:
                continue
            sa = min(float(segs[i]["start"]) for i in refs)
            sb = max(float(segs[i]["end"]) for i in refs)
            moments.append({
                "type": _recall_type(m.get("type")),
                "start": round(max(a, sa), 2),
                "end": round(min(b, sb), 2),
                "u": sorted(set(refs)),
                "who": [],
                "summary": str(m.get("why") or "")[:300],
                "context": "unknown",
                "quotes": [segs[i]["text"][:160] for i in refs[:2]],
                "visual": [],
                "confidence": round(max(0.15, min(0.9,
                                     float(m.get("confidence") or 0.4))), 2),
                "needsContext": bool(m.get("contextDependency")),
                "stage": "recall",
                "recallBlock": bi,
                "recallWhy": str(m.get("why") or "")[:300],
                "window": int(max(a, sa) // WINDOW),
                "candidate": float(m.get("confidence") or 0.4) < 0.5,
            })
    # 去掉块内完全重复的候选（同一批 u、同一类型）
    dedup, seen = [], set()
    for m in moments:
        key = (m["type"], tuple(m["u"]))
        if key in seen:
            continue
        seen.add(key)
        dedup.append(m)
    return dedup, {
        "ok": True,
        "version": RECALL_VERSION,
        "blocks": len(blocks),
        "blocksCached": len(rows) - calls,
        "calls": calls,
        "candidates": len(dedup),
        "lowConfidence": sum(1 for m in dedup if m.get("candidate")),
        "errors": errors,
        "usage": usage,
        "seconds": None,
    }


def merge_recall_events(events, recalls):
    """把高召回候选并进窗口事件：重叠的补证据，不重叠的作为低置信候选保留。"""
    added = confirmed = 0
    for r in recalls:
        hit = None
        for e in events:
            if _event_family(e["type"]) != _event_family(r["type"]):
                continue
            inter = min(float(e["end"]), r["end"]) - max(float(e["start"]), r["start"])
            if inter <= 0:
                continue
            base = min(float(e["end"]) - float(e["start"]), r["end"] - r["start"])
            if base > 0 and inter / base >= 0.35:
                hit = e
                break
        if hit is None:
            events.append(dict(r))
            added += 1
            continue
        hit["recallConfirmed"] = True
        hit["recallWhy"] = r.get("recallWhy") or ""
        hit["confidence"] = round(min(0.95, max(
            float(hit.get("confidence") or 0),
            float(r.get("confidence") or 0) * 0.9)), 2)
        quotes = list(hit.get("quotes") or [])
        for q in (r.get("quotes") or []):
            if q and q not in quotes:
                quotes.append(q)
        hit["quotes"] = quotes[:4]
        confirmed += 1
    return events, {"added": added, "confirmed": confirmed}


def merge_cross_window(events, max_gap=2.0):
    """把被 30 秒窗口边界劈开的同一事件接回去。

    只在“相邻窗口 + 同一事件族 + 台词编号相邻 + 间隔 <= 2 秒”时合并；
    不靠主题相似硬串，避免把两件不同的事揉成一件。
    """
    ordered = sorted(events, key=lambda e: (float(e["start"]), -float(e["end"])))
    out = []
    for e in ordered:
        if out:
            p = out[-1]
            pa, pb = float(p["end"]), float(e["start"])
            if (p.get("stage") != "recall" and e.get("stage") != "recall"
                    and isinstance(p.get("window"), int)
                    and isinstance(e.get("window"), int)
                    and abs(int(e["window"]) - int(p["window"])) == 1
                    and _event_family(p["type"]) == _event_family(e["type"])
                    and -0.5 <= pb - pa <= max_gap
                    and (float(p["end"]) - float(p["start"]))
                    + (float(e["end"]) - float(e["start"])) <= 120.0):
                pu = [int(x) for x in (p.get("u") or [])]
                eu = [int(x) for x in (e.get("u") or [])]
                if not pu or not eu or min(eu) - max(pu) <= 2:
                    p["start"] = round(min(float(p["start"]), float(e["start"])), 2)
                    p["end"] = round(max(float(p["end"]), float(e["end"])), 2)
                    p["u"] = sorted(set(pu) | set(eu))
                    p["quotes"] = list(dict.fromkeys(
                        (p.get("quotes") or []) + (e.get("quotes") or [])))[:6]
                    p["visual"] = list(dict.fromkeys(
                        (p.get("visual") or []) + (e.get("visual") or [])))[:6]
                    p["who"] = list(dict.fromkeys(
                        (p.get("who") or []) + (e.get("who") or [])))[:5]
                    p["windows"] = sorted(set(
                        (p.get("windows") or [p.get("window")])
                        + (e.get("windows") or [e.get("window")])))
                    p.setdefault("mergedFrom", []).append({
                        "window": e.get("window"), "start": e.get("start"),
                        "end": e.get("end"), "type": e.get("type")})
                    p["crossWindowMerged"] = True
                    if e["type"] != p["type"]:
                        p["secondaryTypes"] = sorted(set(
                            (p.get("secondaryTypes") or []) + [e["type"]]))
                    if len(str(e.get("summary") or "")) > len(str(p.get("summary") or "")):
                        p["summary"] = e.get("summary")
                    p["confidence"] = round(max(float(p.get("confidence") or 0),
                                                float(e.get("confidence") or 0)), 2)
                    p["needsContext"] = bool(p.get("needsContext")
                                             or e.get("needsContext"))
                    continue
        out.append(dict(e))
    return out


def evaluate_event(e):
    """给事件打“剪辑可用性”多维分。

    返回的是分维度，不是总分：不同剪辑目标（综艺/访谈/冷静）权重不同，
    总分在 decide 里按 style 现算，避免一个固定阈值把所有内容压平。
    """
    dur = max(0.0, float(e.get("end") or 0) - float(e.get("start") or 0))
    quotes = [str(q) for q in (e.get("quotes") or []) if str(q).strip()]
    fam = _event_family(e.get("type") or "")
    emo = max(0.0, min(1.0, float(e.get("emotionIntensity") or 0)))
    expr = str(e.get("emotionExpression") or "")
    completeness = 0.0
    completeness += 0.30 if quotes else 0.0
    completeness += 0.20 if len(str(e.get("summary") or "")) >= 6 else 0.0
    if 2.0 <= dur <= 90.0:
        completeness += 0.25
    elif dur > 0:
        completeness += 0.05
    completeness += 0.15 if (e.get("u") or []) else 0.0
    if str(e.get("context") or "") not in ("", "unknown"):
        completeness += 0.10
    conflict = 0.0
    if fam == "conflict":
        conflict = 0.50 + 0.30 * emo + (0.20 if e.get("eventForm") == "现场" else 0.0)
    humor = 0.0
    if e.get("type") in ("调侃", "笑点", "嘲讽"):
        humor = 0.60 + 0.20 * emo + (0.20 if "笑" in expr else 0.0)
    info = 0.0
    if e.get("type") in ("解释", "回应", "铺垫", "结果", "其他"):
        info = 0.45
    info += min(0.25, len("".join(quotes)) / 120.0)
    if e.get("threadTopic"):
        info += 0.20
    arc = str(e.get("arcRole") or "")
    narrative = {"铺垫": 0.90, "提出问题": 0.80, "回应": 0.70,
                 "冲突": 0.85, "反转": 0.95, "结果": 0.80}.get(arc, 0.40)
    persons = len(set([str(x) for x in (e.get("personIds") or [])])
                  | set([str(x) for x in (e.get("who") or []) if x]))
    sources = []
    if e.get("stage") != "recall":
        sources.append("window")
    if e.get("stage") == "recall" or e.get("recallConfirmed"):
        sources.append("recall")
    if e.get("deep"):
        sources.append("deep")
    if (e.get("emotionEvidenceVisual") or e.get("visual")):
        sources.append("visual")
    if quotes:
        sources.append("text")
    return {
        "completeness": round(min(1.0, completeness), 3),
        "conflict": round(min(1.0, conflict), 3),
        "humor": round(min(1.0, humor), 3),
        "info": round(min(1.0, info), 3),
        "narrative": round(min(1.0, narrative), 3),
        "person": round(min(1.0, persons / 2.0), 3),
        "contextDependency": 0.85 if e.get("needsContext") else 0.45,
        "confidence": round(float(e.get("confidence") or 0), 3),
        "duration": round(dur, 2),
        "evidenceSources": sources,
    }


def apply_event_values(events, threads=None):
    """写入 arcRole（叙事位置）和 value（多维分）。"""
    arc_by_id = {}
    for t in threads or []:
        nums = t.get("events") or []
        arcs = t.get("arc") or []
        for i, n in enumerate(nums):
            eid = "e%s" % n
            arc_by_id[eid] = {
                "arcRole": str(arcs[i]) if i < len(arcs) else "",
                "threadTopic": t.get("topic") or "",
                "arcPosition": i,
                "arcSize": len(nums),
            }
    fallback = {"铺垫": "铺垫", "质疑": "提出问题", "回应": "回应",
                "解释": "回应", "调侃": "回应", "结论": "结果",
                "结果": "结果", "反转": "反转"}
    for e in events or []:
        info = arc_by_id.get(str(e.get("id")) or "", {})
        if info:
            e.update(info)
        elif not e.get("arcRole"):
            if _event_family(e.get("type") or "") == "conflict":
                e["arcRole"] = "冲突"
            else:
                e["arcRole"] = fallback.get(e.get("type") or "", "回应")
        e["value"] = evaluate_event(e)
        e["value"]["arcRole"] = e.get("arcRole") or ""
    return events


def _workers():
    """窗口并发数。保守默认 4：云模型限流比本地 CPU 更容易踩到。"""
    try:
        n = int(os.environ.get("REFCUT_UNDERSTAND_WORKERS", "4"))
    except Exception:  # noqa: BLE001
        n = 4
    return max(1, min(8, n))


def _absorb_window(w, r, n, n_total, analyzed, win_results, failed, usage, ev, pgr):
    """把单个窗口的结果并进总账。串行/并发共用，保证两条路径口径一致。"""
    msg = "窗口 %d/%d  %s–%s" % (n, n_total, _mmss(w["start"]), _mmss(w["end"]))
    if r.get("cancelled"):
        raise RuntimeError("任务已取消")
    if r.get("ok"):
        analyzed.append(w["index"])
        win_results.append((w, r))
        if not r.get("cached"):
            u = (r.get("meta") or {}).get("usage") or {}
            usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
            usage["calls"] += 1
    else:
        failed.append({"window": w["index"], "start": w["start"],
                       "end": w["end"], "error": r.get("error")})
    ev({"type": "window", "index": w["index"], "total": n_total,
        "ok": bool(r.get("ok")), "text": msg})
    pgr(msg)
    return len(analyzed) + len(failed)


def _merge_events(events):
    """同一类型、时间高度重叠的事件合并，避免一个笑点占三条。"""
    out = []
    for e in sorted(events, key=lambda x: (x["start"], -x["end"])):
        hit = None
        for q in out:
            if q["type"] != e["type"]:
                continue
            inter = min(q["end"], e["end"]) - max(q["start"], e["start"])
            if inter <= 0:
                continue
            base = min(q["end"] - q["start"], e["end"] - e["start"])
            if base > 0 and inter / base >= 0.5:
                hit = q
                break
        if not hit:
            out.append(dict(e))
            continue
        hit["start"] = min(hit["start"], e["start"])
        hit["end"] = max(hit["end"], e["end"])
        hit["u"] = sorted(set(hit.get("u") or []) | set(e.get("u") or []))
        hit["quotes"] = (hit.get("quotes") or []) + [
            q for q in (e.get("quotes") or []) if q not in (hit.get("quotes") or [])]
        hit["quotes"] = hit["quotes"][:6]
        hit["visual"] = (hit.get("visual") or []) + [
            v for v in (e.get("visual") or []) if v not in (hit.get("visual") or [])]
        hit["visual"] = hit["visual"][:6]
        hit["who"] = list(dict.fromkeys((hit.get("who") or []) + (e.get("who") or [])))[:5]
        if float(e.get("confidence") or 0) > float(hit.get("confidence") or 0):
            hit["summary"] = e.get("summary") or hit.get("summary")
            hit["confidence"] = e.get("confidence")
        hit["needsContext"] = bool(hit.get("needsContext") or e.get("needsContext"))
    return out


_ANALYZE_LOCKS = {}
_ANALYZE_GUARD = threading.Lock()


def analyze(path, transcript=None, out_root=None, tier="auto",
            max_windows=None, deep=True, link=True, recall=True, force=False,
            on_event=None, progress=None, job_id=None):
    """同一份素材同一时间只跑一条分析。

    第103轮修的是「重复提交同一个任务」：界面上连点两次 AI 剪辑，会起两条
    线程、把同一批窗口各花一次模型钱，两个结果互相覆盖。这里按 out_dir 加
    单飞锁：第二条线程等第一条跑完，然后直接命中磁盘缓存（不再请求模型）。
    """
    if cancelling(job_id):
        raise RuntimeError("任务已取消")
    key = ""
    try:
        key = str(store_dir(material_info(
            path, normalize_transcript(transcript)), out_root).resolve())
    except Exception:  # noqa: BLE001
        key = ""
    if not key:
        return _analyze_impl(path, transcript=transcript, out_root=out_root,
                             tier=tier, max_windows=max_windows, deep=deep,
                             link=link, recall=recall, force=force,
                             on_event=on_event, progress=progress, job_id=job_id)
    with _ANALYZE_GUARD:
        ent = _ANALYZE_LOCKS.setdefault(
            key, {"lock": threading.Lock(), "waiting": 0})
    t0 = time.time()
    with ent["lock"]:
        waited = time.time() - t0
        if cancelling(job_id):
            raise RuntimeError("任务已取消")
        if waited > 0.5 and progress:
            try:
                progress("另一个同素材任务正在跑，等它完成（不重复消耗模型）…")
            except Exception:  # noqa: BLE001
                pass
        res = _analyze_impl(path, transcript=transcript, out_root=out_root,
                            tier=tier, max_windows=max_windows, deep=deep,
                            link=link, recall=recall, force=force,
                            on_event=on_event, progress=progress, job_id=job_id)
        perf = res.setdefault("performance", {})
        perf["queueWaitSeconds"] = round(waited, 2)
        perf["deduped"] = bool(waited > 0.5)
        return res


def _analyze_impl(path, transcript=None, out_root=None, tier="auto",
                  max_windows=None, deep=True, link=True, recall=True,
                  force=False, on_event=None, progress=None, job_id=None):
    """完整跑一遍，返回 understanding dict（同时落盘）。"""
    ev = on_event or (lambda e: None)
    pgr = progress or (lambda s: None)
    t_start = time.time()
    perf = {}

    segs = normalize_transcript(transcript)
    material = material_info(path, segs,
                             transcript_source=("inline" if segs else ""))
    out_dir = store_dir(material, out_root)

    pgr("扫描整体结构")
    _t = time.perf_counter()
    scan_info = scan(material, segs, progress=pgr)
    perf["scanSeconds"] = round(time.perf_counter() - _t, 2)
    windows = scan_info["windows"]
    content = content_windows(windows)
    silent = [w for w in windows if w not in content]
    if tier == "auto":
        # auto 也要覆盖所有“有人说话”的窗口：低语音密度不等于没内容，
        # 一句笑点完全可能落在密度 0.2 的窗口里。纯静音窗口才跳过。
        todo = list(content)
    elif tier == "all":
        todo = list(windows)
    else:
        todo = []
    if max_windows:
        todo = todo[:int(max_windows)]

    # 增量跑：本次没选中的窗口，如果之前已经分析过，仍然并进结果，
    # 这样 maxWindows 只限制「这次新花多少钱」，不会把已有结果冲掉。
    fp_all = transcript_fingerprint(segs)
    todo_idx = {w["index"] for w in todo}
    analyzed, failed = [], []
    win_results = []
    if not force:
        for w in windows:
            if w["index"] in todo_idx:
                continue
            cache = out_dir / "windows" / ("w%04d.json" % w["index"])
            if not cache.exists():
                continue
            try:
                old = json.loads(cache.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            meta = old.get("meta") or {}
            if (old.get("ok") and meta.get("prompt") == PROMPT_VERSION
                    and meta.get("transcript") == fp_all
                    and meta.get("model") == MODEL):
                old["cached"] = True
                win_results.append((w, old))
                analyzed.append(w["index"])

    # 说话人聚类（本地，不花模型钱）
    pgr("声纹聚类")
    _t_spk = __import__("time").perf_counter()
    feats = voice_features(material["path"], segs, progress=pgr) if segs else []
    labels, spk_meta = (cluster_speakers(feats) if segs else ({}, {"ok": False}))
    speakers = speakers_summary(segs, labels, feats) if segs else []
    try:
        from core import gpu
        _spk_secs = __import__("time").perf_counter() - _t_spk
        _audio = float((material or {}).get("duration") or 0.0)
        gpu.record("understand.cluster_speakers", "cpu", "cpu",
                   _spk_secs,
                   "F0+MFCC 是 numpy 实现；sherpa-onnx 2.0.3 只认 cpu/cuda，"
                   "本机无 torch/cupy 数值后端。实测 203 秒素材 0.48 秒，"
                   "1 小时约 9 秒，GPU 化的收益抵不过数据搬运",
                   utterances=len(segs or []),
                   audioSeconds=round(_audio, 2),
                   realtimeFactor=(round(_spk_secs / _audio, 5) if _audio else None))
    except Exception:
        pass

    usage = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
    n_total = len(todo)

    # 第102轮：窗口分析并发化。
    #
    # 这一步是「网络 + 云模型」负载，不是 GPU 负载；串行跑 60 分钟素材要 120 次
    # 往返，纯等 IO。并发只改等待方式，不改任何判定逻辑：
    #   · 每个窗口仍然用同样的 prompt / 图片 / 重试策略
    #   · 结果按窗口 index 归位，最后 sort 一次，合并顺序与串行完全一致
    #   · 单窗失败只记 failed，不影响其它窗口
    #   · 取消：提交前检查一次，worker 内再检查一次
    # 并发数默认 4（保守，避免把云模型打限流），可用 REFCUT_UNDERSTAND_WORKERS 覆盖。
    workers = _workers()
    _t_win = time.perf_counter()

    def run_window(w, n):
        if cancelling(job_id):
            return w, {"ok": False, "error": "任务已取消", "cancelled": True}, n
        msg = "窗口 %d/%d  %s–%s" % (n, n_total, _mmss(w["start"]), _mmss(w["end"]))
        r = {"ok": False, "error": "未执行"}
        for attempt in (1, 2):
            if cancelling(job_id):
                return w, {"ok": False, "error": "任务已取消", "cancelled": True}, n
            try:
                r = analyze_window(material, segs, w, out_dir,
                                   force=force, on_event=ev)
            except Exception as exc:  # noqa: BLE001
                r = {"ok": False,
                     "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}
            if r.get("ok"):
                break
            if attempt == 1:
                ev({"type": "window_retry", "index": w["index"],
                    "error": str(r.get("error") or "")[:160]})
                time.sleep(1.0)
        return w, r, n

    done_n = 0
    if workers <= 1 or n_total <= 1:
        for n, w in enumerate(todo, 1):
            msg = "窗口 %d/%d  %s–%s" % (n, n_total, _mmss(w["start"]), _mmss(w["end"]))
            pgr(msg)
            _progress_write(out_dir, {"stage": "window", "done": n - 1,
                                      "total": n_total, "text": msg,
                                      "job": job_id, "started": t_start,
                                      "workers": workers,
                                      "coverage": coverage_report(
                                          windows, analyzed, failed)})
            w, r, n = run_window(w, n)
            done_n = _absorb_window(w, r, n, n_total, analyzed, win_results,
                                    failed, usage, ev, pgr)
    else:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        pgr("窗口分析 %d/%d 并发（workers=%d）" % (n_total, n_total, workers))
        with ThreadPoolExecutor(max_workers=workers,
                                thread_name_prefix="win") as ex:
            futs = {ex.submit(run_window, w, n): (w, n)
                    for n, w in enumerate(todo, 1)}
            try:
                for fut in as_completed(futs):
                    w, r, n = fut.result()
                    done_n = _absorb_window(w, r, n, n_total, analyzed,
                                            win_results, failed, usage, ev, pgr)
                    msg = "窗口 %d/%d  %s–%s" % (n, n_total,
                                                _mmss(w["start"]), _mmss(w["end"]))
                    _progress_write(out_dir, {"stage": "window", "done": done_n,
                                              "total": n_total, "text": msg,
                                              "job": job_id, "started": t_start,
                                              "workers": workers,
                                              "coverage": coverage_report(
                                                  windows, analyzed, failed)})
            except Exception:
                for f in futs:
                    f.cancel()
                raise
    # 并发窗口的完成顺序不能影响最终事件 ID / 排序（第103轮）。
    # as_completed 是按完成先后回调的，这里恢复成窗口序号顺序再合并。
    win_results.sort(key=lambda wr: wr[0]["index"])
    win_seconds = round(time.perf_counter() - _t_win, 2)

    # 合并事件
    win_results.sort(key=lambda x: x[0]["index"])

    # 人脸：复用每窗已抽好的 12 张缩略帧，走 YuNet（DirectML 可用就走 GPU）。
    # 这一步不花模型钱，也不额外解码视频，所以对 1~3 小时素材也是常数级增量。
    pgr("人脸检测（YuNet）")
    _t_face = time.perf_counter()
    face_rows, face_err = [], ""
    try:
        from core import face as _face
        for w, r in win_results:
            try:
                fr = _face_for_window(material, w, out_dir)
            except Exception as exc:  # noqa: BLE001
                fr = {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                      "window": w["index"]}
            r["faces"] = fr
            face_rows.append({
                "window": w["index"],
                "start": w["start"], "end": w["end"],
                "ok": bool(fr.get("ok")),
                "samples": fr.get("samples") or 0,
                "detections": fr.get("detections") or 0,
                "uniqueFaces": fr.get("uniqueFaces") or 0,
                "actualDevice": fr.get("actualDevice") or "",
                "meanMs": fr.get("meanMs"),
                "cached": bool(fr.get("cached")),
                "error": fr.get("error") or "",
            })
        face_summary = _face.detector("dml").flush("understand.face")
    except Exception as exc:  # noqa: BLE001
        face_err = f"{type(exc).__name__}: {exc}"
        face_summary = {}
    perf["faceSeconds"] = round(time.perf_counter() - _t_face, 2)

    face_counts = {row["window"]: row["uniqueFaces"] for row in face_rows}
    _window_ms = [r["meanMs"] for r in face_rows if r.get("meanMs")]
    _face_mean = (round(sum(_window_ms) / len(_window_ms), 2) if _window_ms
                  else (face_summary or {}).get("meanMs"))
    persons, window_map, skipped_people = build_persons(win_results)
    speaker_person_map, per_u_person = map_speakers_to_persons(
        segs, labels, win_results, window_map)

    events = []
    for w, r in win_results:
        for e in r.get("events") or []:
            e = dict(e)
            e["window"] = w["index"]
            events.append(e)

    # 第二阶段：高召回扫描。窗口模型只报告它认得出的事件，容易漏；
    # 这里用纯台词再扫一遍，重叠的补证据，不重叠的作为低置信候选保留。
    recall_info = {"ok": False, "reason": "关闭"}
    if recall and segs:
        pgr("高召回扫描")
        recalls, recall_info = recall_moments(
            material, segs, out_dir, force=force, on_event=ev)
        for key in ("prompt_tokens", "completion_tokens"):
            usage[key] += int((recall_info.get("usage") or {}).get(key) or 0)
        usage["calls"] += int(recall_info.get("calls") or 0)
        events, merged_info = merge_recall_events(events, recalls)
        recall_info.update(merged_info)
    events = merge_cross_window(events)

    # 事件类型细化 + 情绪拆分（先用画面/台词能看到的证据，不猜）
    for e in events:
        refine_event_type(e)
        inferred = ""
        if e["type"] in ("调侃", "互怼", "笑点"):
            inferred = "调侃"
        elif e["type"] in ("现场冲突", "转述冲突", "争论", "质疑", "嘲讽"):
            inferred = "不满"
        elif e["type"] in ("解释", "回应", "铺垫", "结果"):
            inferred = "平静"
        apply_emotion_fields(
            e, inferred,
            evidence_text=list(e.get("quotes") or [])[:4],
            evidence_visual=list(e.get("visual") or [])[:4],
            confidence=round(min(0.55, float(e.get("confidence") or 0.5) * 0.6), 2),
            source="inferred")
        e["emotion"] = e.get("emotionType")

    events, event_groups = group_events(events)
    for e in events:
        attach_event_persons([e], window_map)

    # 第三层：挑值得复核的。新引入/易混淆的形态优先各保一条，再按分数补。
    # deep=False 表示“不花新的模型钱”，但已经复核过的结果必须仍然生效：
    # 否则一次快速刷新就会把上一轮逐秒复核的类型/情绪修正冲掉。
    deep_results = []
    if events:
        def worth(e):
            if e["type"] in ("现场冲突", "转述冲突", "争论", "互怼", "质疑",
                             "反转", "情绪爆发", "笑点", "误解", "嘲讽"):
                return True
            return bool(e.get("typeChanged")) or float(e.get("confidence") or 0) < 0.55

        def score(e):
            return (EVENT_PRIORITY.get(e["type"], 3.0)
                    + (1.2 if e.get("typeChanged") else 0)
                    + (0.5 if e.get("needsContext") else 0)
                    + (0.8 if float(e.get("confidence") or 0) < 0.55 else 0))

        candidates = [e for e in events if worth(e)]
        picks, seen = [], set()
        for must in ("互怼", "转述冲突", "现场冲突", "情绪爆发"):
            bucket = [e for e in candidates if e["type"] == must]
            if bucket:
                e = max(bucket, key=score)
                picks.append(e)
                seen.add(e["id"])
        for e in sorted(candidates, key=score, reverse=True):
            if len(picks) >= 10:
                break
            if e["id"] in seen:
                continue
            picks.append(e)
            seen.add(e["id"])
        picks.sort(key=lambda e: e["start"])

        for e in picks:
            if not deep:
                cached_deep = Path(out_dir) / "deep" / (str(e["id"]) + ".json")
                if not cached_deep.exists():
                    continue
            pgr("复核事件 %s" % e["id"])
            d = deep_dive(material, segs, e, out_dir, force=force, on_event=ev)
            if d.get("ok"):
                d["eventId"] = e["id"]
                d["eventType"] = e["type"]
                deep_results.append(d)
                if not d.get("cached"):
                    u = (d.get("meta") or {}).get("usage") or {}
                    usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
                    usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
                    usage["calls"] += 1

                verdict = d.get("verdict")
                if verdict in ("confirm", "refine", "refute", "unclear"):
                    e["deep"] = {
                        "verdict": verdict, "summary": d.get("summary"),
                        "confidence": d.get("confidence"),
                        "start": d.get("start"), "end": d.get("end"),
                        "type": d.get("type"),
                        "emotionType": _norm_emotion(d.get("emotion")),
                        "emotionExpression": d.get("emotionExpression"),
                        "emotionEvidence": d.get("emotionEvidence"),
                    }
                if verdict in ("confirm", "refine"):
                    if d.get("type") in EVENT_TYPES:
                        old_type = e["type"]
                        if old_type == "情绪爆发":
                            e["intensityEvent"] = True
                            if d["type"] != "情绪爆发":
                                e["secondaryTypes"] = sorted(set(
                                    (e.get("secondaryTypes") or []) + ["情绪爆发"]))
                        if d["type"] == "情绪爆发":
                            e["intensityEvent"] = True
                        if d["type"] != e["type"]:
                            e["typeChangedByDeep"] = True
                        e["type"] = d["type"]
                        e["typeBasis"] = ("逐秒复核：" +
                                          str(d.get("why") or "")[:200])
                        e["typeConfidence"] = d.get("confidence")
                        e["typeUncertain"] = False
                    if d.get("eventForm") in EVENT_FORMS:
                        e["eventForm"] = d["eventForm"]
                    if d.get("summary"):
                        e["summary"] = d["summary"]
                    if d.get("confidence") is not None:
                        e["confidence"] = d["confidence"]
                    if d.get("u"):
                        e["u"] = d["u"]
                        e["start"] = d["start"]
                        e["end"] = d["end"]
                    if d.get("visual"):
                        merged = list(dict.fromkeys(
                            (e.get("visual") or []) + d["visual"]))
                        e["visual"] = merged[:6]
                    if d.get("emotion"):
                        apply_emotion_fields(
                            e, d["emotion"],
                            evidence_text=[d.get("emotionEvidence") or ""],
                            evidence_visual=(d.get("emotionEvidenceVisual") or [])
                                             + (d.get("visual") or []),
                            confidence=(d.get("emotionConfidence")
                                        if d.get("emotionConfidence") is not None
                                        else d.get("confidence")),
                            source="deep")
                        if isinstance(d.get("emotionIntensity"), (int, float)):
                            e["emotionIntensity"] = round(
                                max(0.0, min(1.0, float(d["emotionIntensity"]))), 2)
                        if d.get("emotionExpression"):
                            e["emotionExpression"] = d["emotionExpression"]
                        e["emotionEvidenceText"] = [
                            _expand_u_refs(x, segs)
                            for x in (e.get("emotionEvidenceText") or [])][:6]
                        if e.get("deep"):
                            e["deep"]["emotionEvidence"] = _expand_u_refs(
                                d.get("emotionEvidence") or "", segs)[:300]
                elif verdict == "refute":
                    e["confidence"] = min(0.3, float(d.get("confidence") or 0.3))
                    e["rejected"] = True
                    e["rejectedReason"] = str(d.get("summary") or "")[:200]
                    if d.get("emotion"):
                        e["deepEmotion"] = _norm_emotion(d.get("emotion"))

        for e in events:
            enforce_type_consistency(e)
            correct_emotion_with_visual(e)
            finalize_emotion_evidence(e)
            e["emotion"] = e.get("emotionType")

    events, event_groups = regroup_events(events)

    # 事件类型在 deep 后可能变化，事件线和人物归属按最终结果重算一次
    for e in events:
        attach_event_persons([e], window_map)

    # 第四层：全局关联（只喂每个事件组的代表，避免同段重复）
    global_info = {"ok": False, "reason": "跳过"}
    if link and len(events) >= 2:
        pgr("串事件线")
        global_info = link_events(events, out_dir, force=force, on_event=ev)
        if global_info.get("ok") and not global_info.get("cached"):
            u = (global_info.get("meta") or {}).get("usage") or {}
            usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
            usage["calls"] += 1

    # 把说话人分配写回每句（局部）
    utt_rows = []
    for i, s in enumerate(segs):
        pm = per_u_person.get(i) or {}
        utt_rows.append({
            "i": i,
            "start": s["start"],
            "end": s["end"],
            "text": s["text"],
            "gender": s.get("gender") or "",
            "speaker": labels.get(i, ""),
            "personId": pm.get("personId"),
            "personConfidence": pm.get("confidence", 0.0),
            "personBasis": pm.get("basis", ""),
            "f0": (feats[i] or {}).get("f0", 0) if feats else 0,
            "emotion": "",
            "emotionType": "unknown",
            "emotionIntensity": 0.0,
            "emotionExpression": "",
            "emotionEvidence": "",
            "emotionEvidenceText": [],
            "emotionEvidenceVisual": [],
            "emotionConfidence": 0,
            "basis": "",
        })
    by_u = {u["i"]: u for u in utt_rows}
    for w, r in win_results:
        for row in r.get("utterances") or []:
            tgt = by_u.get(row.get("u"))
            if not tgt:
                continue
            basis = str(row.get("basis") or "")
            evid = str(row.get("evidence") or "")
            # basis 只说明来源类别，单条 evidence 可能是“文本内容带有质疑语气”
            # 这种推断；这类不能当作画面观察写进 emotionEvidenceVisual。
            has_visual = evidence_is_visual(basis, evid)
            # 同一句可能跨两个窗口：别让后到的纯文本行覆盖已经拿到的画面证据。
            if not has_visual and tgt.get("emotionEvidenceVisual"):
                continue
            emo_holder = {}
            apply_emotion_fields(
                emo_holder, row.get("emotion") or "",
                evidence_text=[tgt["text"]],
                evidence_visual=[evid] if has_visual else [],
                confidence=row.get("confidence") or 0,
                source="window" if has_visual else "text-only")
            tgt["emotion"] = emo_holder.get("emotionType") or ""
            for key in ("emotionType", "emotionIntensity", "emotionExpression",
                        "emotionEvidenceText", "emotionEvidenceVisual",
                        "emotionConfidence"):
                tgt[key] = emo_holder.get(key)
            tgt["emotionEvidence"] = evid
            tgt["emotionEvidenceBasis"] = basis
            tgt["basis"] = basis
            # 纯文本推断不能写成画面证据；降为 unknown，保留候选供人工核对。
            if not has_visual:
                tgt["visualEvidenceInsufficient"] = True
                if tgt.get("emotionType") not in (None, "", "unknown"):
                    tgt["emotionCandidate"] = tgt.get("emotionType")
                    tgt["emotionType"] = "unknown"
                    tgt["emotionIntensity"] = 0.0
                    tgt["emotionExpression"] = ""
                    tgt["emotionConfidence"] = round(min(
                        float(tgt.get("emotionConfidence") or 0.2), 0.2), 2)
                    tgt["emotionSource"] = "text-only"
            else:
                tgt["visualEvidenceInsufficient"] = False
                tgt["emotionSource"] = "window"
                tgt.pop("emotionCandidate", None)
                tgt.pop("emotionEvidenceNote", None)
            # 同一套“表情是否能证明这个情绪”的规则也用到台词层。
            finalize_emotion_evidence(tgt)

    # 覆盖情况：只统计有内容的窗口；部分理解必须显式标出来。
    done = {w["index"] for w, _ in win_results}
    coverage = coverage_report(windows, done, failed, budget=max_windows)
    coverage["silentWindows"] = [w["index"] for w in silent]

    # 叙事位置 + 多维价值：必须在 link 之后算，事件线才知道谁在铺垫谁在收尾。
    apply_event_values(events, global_info.get("threads") or [])

    result = {
        "schema": SCHEMA,
        "material": material,
        "version": {
            "prompt": PROMPT_VERSION,
            "post": POST_VERSION,
            "deepPrompt": DEEP_PROMPT_VERSION,
            "linkPrompt": LINK_PROMPT_VERSION,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "models": {"window": MODEL, "link": LINK_MODEL},
            "transcript": transcript_fingerprint(segs),
        },
        "scan": {k: v for k, v in scan_info.items() if k != "windows"},
        "windows": [w for w in windows],
        "speakers": speakers,
        "speakerMethod": spk_meta,
        "speakerPersonMap": speaker_person_map,
        "persons": persons,
        "windowPersonMap": window_map,
        "utterances": utt_rows,
        "events": events,
        "eventGroups": event_groups,
        "deep": deep_results,
        "threads": (global_info.get("threads") or []),
        "threadCoverage": thread_coverage(events,
                                          global_info.get("threads") or []),
        "repeats": (global_info.get("repeats") or []),
        "people": [{"window": w["index"], "start": w["start"], "end": w["end"],
                    "faceCount": face_counts.get(w["index"], 0),
                    "faceTracks": (r.get("faces") or {}).get("tracks") or [],
                    "people": [
                        _annotate_person(
                            p, w["index"], window_map, skipped_people)
                        for p in (r.get("people") or [])]}
                   for w, r in win_results],
        "faces": {
            "method": "YuNet + DirectML（复用窗口缩略帧）",
            "available": bool(face_rows) and not face_err,
            "error": face_err,
            "provider": (face_summary or {}).get("provider", ""),
            "actualDevice": (face_summary or {}).get("actualDevice", ""),
            "fallbackReason": (face_summary or {}).get("fallbackReason", ""),
            "summary": {
                "windows": len(face_rows),
                "windowsWithFaces": sum(1 for r in face_rows
                                        if r["uniqueFaces"] > 0),
                "totalDetections": sum(r["detections"] for r in face_rows),
                "uniqueFaces": sum(r["uniqueFaces"] for r in face_rows),
                "maxFacesPerWindow": max([r["uniqueFaces"] for r in face_rows]
                                         or [0]),
                "meanMs": _face_mean,
            },
            "windows": face_rows,
        },
        "peopleSkipped": skipped_people,
        "shots": [{"window": w["index"], "items": r.get("shots") or []}
                  for w, r in win_results if r.get("shots")],
        "uncertain": [{"window": w["index"], "items": r.get("uncertain") or []}
                      for w, r in win_results if r.get("uncertain")],
        "coverage": coverage,
        "performance": dict(perf, workers=workers,
                            windowSeconds=win_seconds,
                            windowCount=len(todo),
                            totalSeconds=round(time.time() - t_start, 2)),
        "analysisComplete": bool(coverage.get("complete")),
        "recall": recall_info,
        "valueSummary": {
            "events": len(events),
            "candidates": sum(1 for e in events if e.get("stage") == "recall"),
            "lowConfidence": sum(1 for e in events
                                 if float(e.get("confidence") or 0) < 0.5),
            "crossWindowMerged": sum(1 for e in events
                                     if e.get("crossWindowMerged")),
            "recallConfirmed": sum(1 for e in events
                                   if e.get("recallConfirmed")),
            "withValue": sum(1 for e in events if e.get("value")),
        },
        "cost": {
            "calls": usage["calls"],
            "promptTokens": usage["prompt_tokens"],
            "completionTokens": usage["completion_tokens"],
            "wallSeconds": round(time.time() - t_start, 1),
            "lifetime": _lifetime_usage(out_dir),
        },
    }

    _atomic_write(out_dir / "understanding.json",
                  json.dumps(result, ensure_ascii=False, indent=1))
    _progress_write(out_dir, {"stage": "done", "done": len(todo),
                              "total": len(todo), "text": "完成",
                              "job": job_id,
                              "path": str(out_dir / "understanding.json")})
    ev({"type": "done", "path": str(out_dir / "understanding.json"),
        "events": len(events), "cost": result["cost"]})
    return result


def load(path, root=None):
    material = material_info(path)
    d = store_root(root) / material["id"] / "understanding.json"
    if d.exists():
        return json.loads(d.read_text(encoding="utf-8"))
    # 同一个文件用相对路径 / 绝对路径跑过时 id 不同；按「文件名 + 大小」兜底找，
    # 避免 CLI 和工程内路径写法不一致就误报「还没理解」。
    best = None
    for cand in store_root(root).glob("*/understanding.json"):
        try:
            u = json.loads(cand.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        m = u.get("material") or {}
        if (m.get("name") == material["name"]
                and int(m.get("size") or 0) == int(material["size"] or 0)):
            if best is None or cand.stat().st_mtime > best[0]:
                best = (cand.stat().st_mtime, u)
    return best[1] if best else None


# ---------------------------------------------------------------- 给 Agent 看

def brief(u, scope="overview", start=None, end=None, limit=40):
    """把理解结果压成模型好读的文本。"""
    if not u:
        return "还没有理解结果。先跑 understand_material。"
    m = u["material"]
    L = ["# 素材理解：%s" % m["name"],
         "时长 %s · %d×%d · %g fps · 转写 %d 句"
         % (_mmss(m["duration"]), m["width"], m["height"],
            float(m["fps"] or 0), len(u.get("utterances") or []))]
    cov = u.get("coverage") or {}
    L.append("覆盖 %.1f%% · 已分析 %d/%d 个内容窗口%s"
             % (float(cov.get("coverageRatio") or 0) * 100,
                len(cov.get("analyzedWindows") or []),
                int(cov.get("windowsTotal") or 0),
                "" if cov.get("complete") else
                " · 未处理 %s 段（事件数可能偏少）"
                % len(cov.get("unprocessedRanges") or [])))
    if cov.get("unprocessedRanges"):
        L.append("  未处理区间：%s"
                 % "、".join("%s–%s" % (_mmss(r["start"]), _mmss(r["end"]))
                            for r in cov["unprocessedRanges"][:8]))
    spk = u.get("speakers") or []
    if spk:
        L.append("")
        L.append("## 声纹簇（不是身份）")
        for s in spk:
            L.append("- %s：%s声，%d 句，%s–%s，基频约 %s Hz"
                     % (s["id"], s["gender"] or "未知", s["utterances"],
                        _mmss(s["first"]), _mmss(s["last"]), s["f0Median"] or "?"))
        if (u.get("speakerMethod") or {}).get("silhouette") is not None:
            L.append("  （聚类轮廓系数 %.2f，越低越不可靠）"
                     % float(u["speakerMethod"]["silhouette"]))

    persons = u.get("persons") or []
    if persons:
        L.append("")
        L.append("## 画面人物（跨窗关联，声纹簇不等于身份）")
        for p in persons:
            L.append("- %s · %s · %s–%s · %d 窗 · 置信 %.2f%s"
                     % (p["personId"], p.get("seat") or "unknown",
                        _mmss(p.get("firstSeen") or 0),
                        _mmss(p.get("lastSeen") or 0),
                        len(p.get("windows") or []),
                        float(p.get("confidence") or 0),
                        "（关联不确定）" if p.get("linkUncertain") else ""))
            L.append("  特征：%s" % (p.get("basis") or ""))
            if p.get("descVariants"):
                L.append("  描述：%s" % " / ".join(p["descVariants"][:4]))
        for m in u.get("speakerPersonMap") or []:
            L.append("- 声纹 %s → %s（%.2f）：%s"
                     % (m["speaker"], m.get("personId") or "未知",
                        float(m.get("confidence") or 0), m.get("basis") or ""))

    if scope == "events":
        L.append("")
        L.append("## 事件（带证据）")
        for e in (u.get("events") or []):
            if start is not None and e["end"] < start:
                continue
            if end is not None and e["start"] > end:
                continue
            L.append("")
            L.append("[%s] %s–%s  %s  置信 %.2f"
                     % (e["id"], _mmss(e["start"]), _mmss(e["end"]),
                        e["type"], float(e.get("confidence") or 0)))
            L.append("  形态：%s · 情绪：%s（强度 %.2f，%s）"
                     % (e.get("eventForm") or "unknown",
                        e.get("emotionType") or "unknown",
                        float(e.get("emotionIntensity") or 0),
                        e.get("emotionExpression") or "证据不足"))
            if e.get("arcRole"):
                L.append("  叙事位置：%s%s"
                         % (e["arcRole"],
                            "（事件线：%s）" % e["threadTopic"]
                            if e.get("threadTopic") else ""))
            if e.get("value"):
                v = e["value"]
                L.append("  价值：完整 %.2f · 冲突 %.2f · 趣味 %.2f · 信息 %.2f"
                         " · 人物 %.2f · 依赖上下文 %.2f · 来源 %s"
                         % (v.get("completeness", 0), v.get("conflict", 0),
                            v.get("humor", 0), v.get("info", 0),
                            v.get("person", 0), v.get("contextDependency", 0),
                            ",".join(v.get("evidenceSources") or [])))
            if e.get("stage") == "recall":
                L.append("  来源：高召回候选%s"
                         % ("（低置信，保留待人工/AI 复核）"
                            if float(e.get("confidence") or 0) < 0.5 else ""))
            if e.get("personIds"):
                L.append("  人物：%s（%s）"
                         % (", ".join(e["personIds"]),
                            " / ".join(e.get("who") or [])))
            if e.get("parentEventId"):
                L.append("  归组：%s 的子事件，主事件 %s；同类描述：%s"
                         % (e.get("groupId"), e["parentEventId"],
                            "、".join(e.get("relatedEventIds") or [])))
            elif e.get("groupId"):
                L.append("  归组：%s 的主事件" % e["groupId"])
            L.append("  发生：%s" % (e.get("summary") or ""))
            if e.get("context") and e["context"] != "unknown":
                L.append("  前因：%s" % e["context"])
            if e.get("quotes"):
                L.append("  原话：%s" % " / ".join(e["quotes"]))
            if e.get("visual"):
                L.append("  画面：%s" % " / ".join(e["visual"]))
            if e.get("emotionEvidenceText"):
                L.append("  情绪文字证据：%s"
                         % " / ".join(e["emotionEvidenceText"]))
            if e.get("emotionEvidenceVisual"):
                L.append("  情绪画面证据：%s"
                         % " / ".join(e["emotionEvidenceVisual"]))
            if e.get("typeBasis"):
                L.append("  类型依据：%s" % e["typeBasis"])
            if e.get("deep"):
                L.append("  复核：%s（%s）" % (e["deep"]["verdict"],
                                             _mmss(e["deep"]["start"])))
        return "\n".join(L)

    if scope == "timeline":
        L.append("")
        L.append("## 逐句（带情绪与说话人）")
        n = 0
        for r in (u.get("utterances") or []):
            if start is not None and r["end"] < start:
                continue
            if end is not None and r["start"] > end:
                continue
            n += 1
            if n > limit:
                L.append("……（还有更多，调大 limit）")
                break
            tag = []
            if r.get("speaker"):
                tag.append(r["speaker"])
            if r.get("personId"):
                tag.append(r["personId"])
            if r.get("emotionType"):
                tag.append(r["emotionType"])
            L.append("[%s–%s] %s%s"
                     % (_mmss(r["start"]), _mmss(r["end"]),
                        ("（%s）" % "·".join(tag)) if tag else "",
                        r["text"]))
        return "\n".join(L)

    L.append("")
    L.append("## 重点事件（每组只列主事件）")
    shown = [e for e in (u.get("events") or [])
             if not e.get("parentEventId")][:12]
    for e in shown:
        L.append("- [%s] %s–%s %s：%s"
                 % (e["id"], _mmss(e["start"]), _mmss(e["end"]),
                    e["type"], e.get("summary") or ""))
    groups = u.get("eventGroups") or []
    if groups:
        L.append("")
        L.append("## 事件组（同段不同描述只算一个实际事件）")
        for g in groups:
            if len(g.get("eventIds") or []) > 1:
                L.append("- %s %s–%s 主 %s ← %s（%s）"
                         % (g["groupId"], _mmss(g["start"]), _mmss(g["end"]),
                            g["primaryEventId"], ", ".join(g["eventIds"]),
                            "、".join(g["types"])))
    if u.get("threads"):
        L.append("")
        L.append("## 事件线")
        for t in u["threads"]:
            L.append("- %s：%s（%s）"
                     % (t["topic"], " → ".join(t.get("arc") or []),
                        ", ".join("e%d" % i for i in t["events"])))
    if u.get("repeats"):
        L.append("")
        L.append("## 反复出现的说法")
        for r in u["repeats"]:
            L.append("- 「%s」出现在 %s：%s"
                     % (r["phrase"], ", ".join("e%d" % i for i in r["events"]),
                        r.get("note") or ""))
    return "\n".join(L)


def find_moments(u, kinds=None, min_conf=0.5, limit=20, include_related=False):
    kinds = set(kinds or [])
    out = []
    for e in (u.get("events") or []):
        if kinds and e["type"] not in kinds:
            continue
        if e.get("parentEventId") and not include_related and not kinds:
            continue
        if float(e.get("confidence") or 0) < min_conf:
            continue
        out.append(e)
    out.sort(key=lambda e: -float(e.get("confidence") or 0))
    return out[:limit]


# ---------------------------------------------------------------- 后台任务

_JOBS = {}


def start_job(path, transcript=None, **kw):
    material = material_info(path)
    out_dir = store_dir(material, kw.get("out_root"))
    jid = "%s-%d" % (material["id"], int(time.time()))
    _JOBS[jid] = {"id": jid, "ok": True, "status": "running",
                  "text": "启动", "done": 0, "total": 0,
                  "path": str(out_dir / "understanding.json")}

    def run():
        try:
            def prog(text):
                j = _JOBS[jid]
                j["text"] = text
                if j.get("status") != "cancelling":
                    j["status"] = "running"

            res = analyze(path, transcript=transcript, job_id=jid,
                          progress=prog, **kw)
            j = _JOBS[jid]
            j.update({"status": "done", "text": "完成",
                      "events": len(res.get("events") or []),
                      "cost": res.get("cost"),
                      "coverage": res.get("coverage"),
                      "analysisComplete": res.get("analysisComplete"),
                      "recall": res.get("recall"),
                      "path": str(store_dir(material, kw.get("out_root"))
                                  / "understanding.json")})
        except RuntimeError as exc:
            j = _JOBS[jid]
            j.update({"status": "cancelled", "text": str(exc) or "已取消"})
            try:
                p = store_dir(material, kw.get("out_root")) / "progress.json"
                if p.exists():
                    j["coverage"] = (json.loads(p.read_text(encoding="utf-8"))
                                     .get("coverage"))
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            _JOBS[jid].update({"status": "failed",
                               "text": "%s: %s" % (type(exc).__name__, exc)})

    th = threading.Thread(target=run, name="refcut-understand", daemon=True)
    th.start()
    return _JOBS[jid]


def job_status(jid):
    return _JOBS.get(jid) or {"ok": False, "error": "没有这个任务"}


def cancel_job(jid):
    j = _JOBS.get(jid)
    if not j:
        return {"ok": False, "error": "没有这个任务"}
    if j.get("status") in ("done", "failed", "cancelled"):
        return {"ok": False, "error": "任务已结束：%s" % j.get("status")}
    j["status"] = "cancelling"
    j["text"] = "正在取消（当前窗口结束后停止）"
    return {"ok": True, "jobId": jid}


def latest_job():
    if not _JOBS:
        return None
    return _JOBS[sorted(_JOBS)[-1]]


# ---------------------------------------------------------------- CLI

def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="RefCut 素材理解")
    ap.add_argument("video")
    ap.add_argument("--transcript", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tier", default="auto", choices=["auto", "all", "scan"])
    ap.add_argument("--max-windows", type=int, default=None)
    ap.add_argument("--no-deep", action="store_true")
    ap.add_argument("--no-link", action="store_true")
    ap.add_argument("--no-recall", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--brief", default=None,
                    choices=["overview", "events", "timeline"])
    a = ap.parse_args()
    tr = a.transcript
    u = analyze(a.video, transcript=tr, out_root=a.out, tier=a.tier,
                max_windows=a.max_windows, deep=not a.no_deep,
                link=not a.no_link, recall=not a.no_recall, force=a.force,
                progress=lambda s: _log(s))
    print(json.dumps({"events": len(u["events"]),
                      "speakers": len(u["speakers"]),
                      "cost": u["cost"],
                      "coverage": u.get("coverage"),
                      "analysisComplete": u.get("analysisComplete"),
                      "path": str(store_dir(u["material"], a.out)
                                  / "understanding.json")},
                     ensure_ascii=False, indent=1))
    if a.brief:
        print(brief(u, a.brief))


if __name__ == "__main__":
    _cli()
