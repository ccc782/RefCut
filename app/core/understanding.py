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
并明确标注「声纹簇，不是身份」。人物身份只来自画面描述，且不跨窗强行合并。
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
WINDOW = 30.0                 # 一个理解窗口多少秒
WINDOW_FRAMES = 12            # 每窗取几格画面（30 秒 12 格 ≈ 2.5 秒一格）
DEEP_SECONDS = 14.0           # 深入分析看多长
DEEP_STEP = 1.0               # 深入分析取帧间隔

MAGPIE_BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
MODEL = os.environ.get("REFCUT_UNDERSTAND_MODEL", "ag/agnes-3.0-flash")
MODEL_FALLBACKS = ["group/never-stuck", "ag/agnes-2.5-flash",
                   "workbuddy/deepseek-v4.1-flash"]
LINK_MODEL = os.environ.get("REFCUT_LINK_MODEL", MODEL)

EVENT_TYPES = ["铺垫", "质疑", "回应", "争论", "冲突", "嘲讽", "调侃", "笑点",
               "误解", "解释", "反转", "意外", "情绪爆发", "结果", "其他"]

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

    feats = [None] * len(segs)
    if not segs:
        return feats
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


def _merge_people(people):
    """同一窗里同一描述合并。"""
    out = []
    for p in people or []:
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
    obj = _parse_obj(r.get("text")) if r.get("ok") else None
    if not obj:
        return {"ok": False, "error": "解析失败",
                "meta": {"index": w["index"], "start": w["start"],
                         "end": w["end"], "prompt": PROMPT_VERSION,
                         "model": MODEL, "transcript": fp,
                         "errors": r.get("errors")}}

    valid_u = {i for i, _ in lines}
    utt = []
    for row in obj.get("utterances") or []:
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
        ids = []
        for ui in row.get("u") or []:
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
        },
        "people": _merge_people(obj.get("people")),
        "shots": [{"t": str(s.get("t") or ""), "what": str(s.get("what") or "")[:200]}
                  for s in (obj.get("shots") or [])][:20],
        "utterances": utt,
        "events": events,
        "uncertain": [str(x)[:200] for x in (obj.get("uncertain") or [])][:10],
    }
    _atomic_write(cache, json.dumps(data, ensure_ascii=False, indent=1))
    return data


# ---------------------------------------------------------------- 第三层 深入

DEEP_PROMPT = """这是一段 {sec:.0f} 秒的逐秒拼图（每秒 1 格，格子底部烧了秒数），
外加这一段的台词和一条待核实的事件判断。

待核实事件：
类型：{etype}
时间：{start} – {end}
当前判断：{summary}
已有证据：{evidence}

请对照画面和台词，判断这条事件是否成立，并给出更准确的版本。

规则：
- 只依据你看到的画面和给到的台词；看不出来就 verdict="unclear"。
- 台词只能引用给你编号的 #u 行，不许编时间。
- 证据必须具体：画面证据描述动作/表情/镜头；文字证据引用原话。
- 只输出 JSON，不要解释。

输出：
{{"verdict": "confirm|refine|refute|unclear",
  "type": "{etype}",
  "u": [编号...],
  "summary": "更准确的一句话",
  "emotion": "情绪词或空",
  "emotion_evidence": "证据",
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
            if (old.get("meta") or {}).get("event") == ev_sig:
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
    out = {
        "ok": True,
        "id": idx,
        "verdict": str(obj.get("verdict") or "unclear"),
        "type": str(obj.get("type") or event.get("type")),
        "start": round(start, 2),
        "end": round(end, 2),
        "u": ids,
        "summary": str(obj.get("summary") or event.get("summary") or "")[:300],
        "emotion": str(obj.get("emotion") or "")[:12],
        "emotionEvidence": str(obj.get("emotion_evidence") or "")[:300],
        "visual": [str(x)[:160] for x in (obj.get("visual") or [])][:4],
        "confidence": round(float(obj.get("confidence") or 0.5), 2),
        "emotionVerdict": str(obj.get("emotion") or "")[:12],
        "why": str(obj.get("why") or "")[:300],
        "meta": {"model": r.get("model"), "usage": r.get("usage") or {},
                 "seconds": r.get("seconds"), "prompt": PROMPT_VERSION,
                 "sheet": str(page), "event": ev_sig},
    }
    _atomic_write(cache, json.dumps(out, ensure_ascii=False, indent=1))
    return out


# ---------------------------------------------------------------- 第四层 关联

LINK_PROMPT = """下面是同一条直播里按时间排好的事件清单（编号 e1..eN）。
请找出跨时间段的关联：前后铺垫、同一话题的重复、先质疑后回应、先冲突后反转。

逐条过一遍，重点找三类：
1. 有人物/称呼反复出现（同一外号、同一件事）；
2. 后面的某条在回答、反驳或收尾前面的某条；
3. 语气从玩笑转认真、或从冲突转和解。
一条线至少两个事件；如果有多个话题就输出多条线，最多 5 条，不要只挑一条。

规则：
- 只能引用给你的事件编号，不许编造事件。
- 看不出关系就少写，不许硬凑。
- 只输出 JSON，不要解释。

输出：
{{"threads": [{{"topic": "话题一句话", "events": ["e3","e7"], "arc": ["铺垫","冲突","结果"],
  "note": "为什么把它们串起来", "confidence": 0.7}}],
 "repeats": [{{"phrase": "反复出现的说法", "events": ["e1","e9"], "note": "含义变化"}}],
 "uncertain": ["拿不准的关系"]}}

事件清单：
{list}
"""


def link_events(events, out_dir, force=False, on_event=None):
    cache = Path(out_dir) / "global.json"
    ev_fp = hashlib.sha1(json.dumps(
        [[e.get("id"), e.get("type"), round(float(e.get("start") or 0), 2),
          round(float(e.get("end") or 0), 2), e.get("summary")]
         for e in events], ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
    if cache.exists() and not force:
        try:
            old = json.loads(cache.read_text(encoding="utf-8"))
            if (old.get("meta") or {}).get("events") == ev_fp:
                old["cached"] = True
                return old
        except Exception:  # noqa: BLE001
            pass
    if len(events) < 2:
        return {"ok": False, "error": "事件太少"}
    lines = []
    for i, e in enumerate(events, 1):
        quote = ("  「%s」" % e["quotes"][0][:40]) if e.get("quotes") else ""
        lines.append("e%d  %s–%s  [%s]  %s%s  (置信 %.2f)"
                     % (i, _mmss(e["start"]), _mmss(e["end"]), e["type"],
                        e.get("summary", ""), quote,
                        float(e.get("confidence") or 0)))
    prompt = LINK_PROMPT.format(list="\n".join(lines))
    r = _post_with_fallback(prompt, None, models=[LINK_MODEL],
                            timeout=300, max_tokens=3000, on_event=on_event)
    obj = _parse_obj(r.get("text")) if r.get("ok") else None
    if not obj:
        return {"ok": False, "error": "解析失败", "errors": r.get("errors")}

    def to_event_ids(refs):
        out = []
        for ref in refs or []:
            m = re.match(r"e(\d+)$", str(ref).strip())
            if m and 1 <= int(m.group(1)) <= len(events):
                out.append(int(m.group(1)))
        return out

    out = {"ok": True, "threads": [], "repeats": [],
           "uncertain": [str(x)[:200] for x in (obj.get("uncertain") or [])][:10],
           "meta": {"model": r.get("model"), "usage": r.get("usage") or {},
                    "seconds": r.get("seconds"),
                    "events": ev_fp,
                    "at": time.strftime("%Y-%m-%d %H:%M:%S")}}
    for t in obj.get("threads") or []:
        ids = to_event_ids(t.get("events"))
        if not ids:
            continue
        out["threads"].append({
            "topic": str(t.get("topic") or "")[:120],
            "events": ids,
            "arc": [str(x)[:20] for x in (t.get("arc") or [])][:8],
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


def analyze(path, transcript=None, out_root=None, tier="auto",
            max_windows=None, deep=True, link=True, force=False,
            on_event=None, progress=None, job_id=None):
    """完整跑一遍，返回 understanding dict（同时落盘）。"""
    ev = on_event or (lambda e: None)
    pgr = progress or (lambda s: None)
    t_start = time.time()

    segs = normalize_transcript(transcript)
    material = material_info(path, segs,
                             transcript_source=("inline" if segs else ""))
    out_dir = store_dir(material, out_root)

    pgr("扫描整体结构")
    scan_info = scan(material, segs, progress=pgr)
    windows = scan_info["windows"]
    if tier == "auto":
        todo = [w for w in windows if w["priority"] >= 1]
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
    feats = voice_features(material["path"], segs, progress=pgr) if segs else []
    labels, spk_meta = (cluster_speakers(feats) if segs else ({}, {"ok": False}))
    speakers = speakers_summary(segs, labels, feats) if segs else []

    usage = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
    for n, w in enumerate(todo, 1):
        msg = "窗口 %d/%d  %s–%s" % (n, len(todo), _mmss(w["start"]), _mmss(w["end"]))
        pgr(msg)
        _progress_write(out_dir, {"stage": "window", "done": n - 1,
                                  "total": len(todo), "text": msg,
                                  "job": job_id,
                                  "started": t_start})
        r = analyze_window(material, segs, w, out_dir, force=force, on_event=ev)
        if r.get("ok"):
            analyzed.append(w["index"])
            win_results.append((w, r))
            if not r.get("cached"):
                u = (r.get("meta") or {}).get("usage") or {}
                usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
                usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
                usage["calls"] += 1
        else:
            failed.append({"window": w["index"], "error": r.get("error")})
        ev({"type": "window", "index": w["index"], "total": len(todo),
            "ok": bool(r.get("ok")), "text": msg})
        if job_id and job_id in _JOBS:
            _JOBS[job_id].update({"done": n, "total": len(todo),
                                  "text": msg, "status": "running"})

    # 合并事件
    win_results.sort(key=lambda x: x[0]["index"])
    events = []
    for w, r in win_results:
        for e in r.get("events") or []:
            e = dict(e)
            e["window"] = w["index"]
            events.append(e)
    events = _merge_events(events)
    events.sort(key=lambda e: e["start"])
    for i, e in enumerate(events, 1):
        e["id"] = "e%d" % i

    # 第三层：挑值得复核的
    deep_results = []
    if deep and events:
        def worth(e):
            if e["type"] in ("冲突", "争论", "反转", "情绪爆发", "笑点", "误解"):
                return True
            return float(e.get("confidence") or 0) < 0.55
        picks = [e for e in events if worth(e)]
        picks.sort(key=lambda e: (e["type"] not in ("冲突", "反转"), -e["start"]))
        for e in picks[:6]:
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
                if d["verdict"] in ("refine", "refute") and d.get("u"):
                    e["deep"] = {"verdict": d["verdict"], "summary": d["summary"],
                                 "confidence": d["confidence"],
                                 "start": d["start"], "end": d["end"]}
                    if d["verdict"] == "refine":
                        e["summary"] = d["summary"]
                        e["confidence"] = d["confidence"]
                    if d["verdict"] == "refute":
                        e["confidence"] = min(0.3, d["confidence"])
                        e["rejected"] = True
                        e["rejectedReason"] = d.get("summary", "")[:200]

    # 第四层：全局关联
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
        utt_rows.append({
            "i": i,
            "start": s["start"],
            "end": s["end"],
            "text": s["text"],
            "gender": s.get("gender") or "",
            "speaker": labels.get(i, ""),
            "f0": (feats[i] or {}).get("f0", 0) if feats else 0,
            "emotion": "",
            "emotionEvidence": "",
            "emotionConfidence": 0,
            "basis": "",
        })
    by_u = {u["i"]: u for u in utt_rows}
    for w, r in win_results:
        for row in r.get("utterances") or []:
            tgt = by_u.get(row.get("u"))
            if not tgt:
                continue
            tgt["emotion"] = row.get("emotion") or tgt["emotion"]
            tgt["emotionEvidence"] = row.get("evidence") or ""
            tgt["emotionConfidence"] = row.get("confidence") or 0
            tgt["basis"] = row.get("basis") or ""

    # 覆盖情况
    done = {w["index"] for w, _ in win_results}
    coverage = {
        "analyzedWindows": sorted(done),
        "pendingWindows": [w["index"] for w in windows if w["index"] not in done],
        "failedWindows": failed,
        "note": "pending 是优先级低、尚未花模型钱的窗口；再跑一次会自动续上",
    }

    result = {
        "schema": SCHEMA,
        "material": material,
        "version": {
            "prompt": PROMPT_VERSION,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "models": {"window": MODEL, "link": LINK_MODEL},
            "transcript": transcript_fingerprint(segs),
        },
        "scan": {k: v for k, v in scan_info.items() if k != "windows"},
        "windows": [w for w in windows],
        "speakers": speakers,
        "speakerMethod": spk_meta,
        "utterances": utt_rows,
        "events": events,
        "deep": deep_results,
        "threads": (global_info.get("threads") or []),
        "repeats": (global_info.get("repeats") or []),
        "people": [{"window": w["index"], "start": w["start"], "end": w["end"],
                    "people": r.get("people") or []}
                   for w, r in win_results],
        "shots": [{"window": w["index"], "items": r.get("shots") or []}
                  for w, r in win_results if r.get("shots")],
        "uncertain": [{"window": w["index"], "items": r.get("uncertain") or []}
                      for w, r in win_results if r.get("uncertain")],
        "coverage": coverage,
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
    L.append("已分析 %d 个窗口，待分析 %d 个"
             % (len(cov.get("analyzedWindows") or []),
                len(cov.get("pendingWindows") or [])))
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
            L.append("  发生：%s" % (e.get("summary") or ""))
            if e.get("context") and e["context"] != "unknown":
                L.append("  前因：%s" % e["context"])
            if e.get("quotes"):
                L.append("  原话：%s" % " / ".join(e["quotes"]))
            if e.get("visual"):
                L.append("  画面：%s" % " / ".join(e["visual"]))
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
            if r.get("emotion"):
                tag.append(r["emotion"])
            L.append("[%s–%s] %s%s"
                     % (_mmss(r["start"]), _mmss(r["end"]),
                        ("（%s）" % "·".join(tag)) if tag else "",
                        r["text"]))
        return "\n".join(L)

    L.append("")
    L.append("## 重点事件")
    for e in (u.get("events") or [])[:12]:
        L.append("- [%s] %s–%s %s：%s"
                 % (e["id"], _mmss(e["start"]), _mmss(e["end"]),
                    e["type"], e.get("summary") or ""))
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


def find_moments(u, kinds=None, min_conf=0.5, limit=20):
    kinds = set(kinds or [])
    out = []
    for e in (u.get("events") or []):
        if kinds and e["type"] not in kinds:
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
                j["status"] = "running"

            res = analyze(path, transcript=transcript, job_id=jid,
                          progress=prog, **kw)
            j = _JOBS[jid]
            j.update({"status": "done", "text": "完成",
                      "events": len(res.get("events") or []),
                      "cost": res.get("cost"),
                      "path": str(store_dir(material, kw.get("out_root"))
                                  / "understanding.json")})
        except Exception as exc:  # noqa: BLE001
            _JOBS[jid].update({"status": "failed",
                               "text": "%s: %s" % (type(exc).__name__, exc)})

    th = threading.Thread(target=run, name="refcut-understand", daemon=True)
    th.start()
    return _JOBS[jid]


def job_status(jid):
    return _JOBS.get(jid) or {"ok": False, "error": "没有这个任务"}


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
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--brief", default=None,
                    choices=["overview", "events", "timeline"])
    a = ap.parse_args()
    tr = a.transcript
    u = analyze(a.video, transcript=tr, out_root=a.out, tier=a.tier,
                max_windows=a.max_windows, deep=not a.no_deep,
                link=not a.no_link, force=a.force,
                progress=lambda s: _log(s))
    print(json.dumps({"events": len(u["events"]),
                      "speakers": len(u["speakers"]),
                      "cost": u["cost"],
                      "path": str(store_dir(u["material"], a.out)
                                  / "understanding.json")},
                     ensure_ascii=False, indent=1))
    if a.brief:
        print(brief(u, a.brief))


if __name__ == "__main__":
    _cli()
