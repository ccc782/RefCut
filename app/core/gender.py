# -*- coding: utf-8 -*-
"""男女声判定（纯本地、不加载模型）。

为什么要自己算：
    Whisper / SenseVoice 只出文字，不告诉我们这句话是男声还是女声。
    吃瓜切片里两个人一来一回，Agent 要按"女的说的那句"动手，就得先知道谁在说。

做法（不需要再装任何模型）：
    1. 取这句话里的有声帧，用自相关估基频 F0（成年男 ~85–165Hz，女 ~165–255Hz）；
    2. 取中位数，避免个别爆音把结果带偏；
    3. 整条素材一起看：能分成两簇就按两簇的边界分（同一个人的音高更一致），
       分不出来才退回 165Hz 硬阈值；
    4. 单句反向跳变（男-女-男）用邻居多数修正，避免一句话判错。

输出写回每句：
    gender      "男" / "女" / ""（这句几乎没声音）
    f0          估出来的基频中位数（Hz，整数）
    genderConf  0~1，离边界越远越可信
"""

from __future__ import annotations

from pathlib import Path

F_MIN = 60.0
F_MAX = 400.0
WIN = 0.05     # 50ms：60Hz 的低音也能看到两个周期
HOP = 0.02     # 20ms 一帧，够密

MALE_LINE = 165.0


def _f0_frames(x, sr):
    """一帧一帧估基频，返回有声帧的 Hz 列表。x 是 float32 的一小段。"""
    import numpy as np

    x = np.asarray(x, dtype=np.float32)
    n = int(sr * WIN)
    hop = max(1, int(sr * HOP))
    if x.size < n:
        return []

    lo = max(2, int(sr / F_MAX))
    hi = min(n - 2, int(sr / F_MIN))
    if hi <= lo + 2:
        return []

    # 静音帧不参与：先算整段的 RMS 分布，取 30 分位当门槛
    rms_all = []
    for i in range(0, x.size - n + 1, hop):
        fr = x[i:i + n]
        rms_all.append(float(np.sqrt(np.mean(fr * fr))))
    if not rms_all:
        return []
    gate = max(0.004, float(np.percentile(rms_all, 30)) * 0.6)

    out = []
    nfft = 1 << (2 * n - 1).bit_length()
    for i in range(0, x.size - n + 1, hop):
        fr = x[i:i + n].astype(np.float32)
        fr = fr - fr.mean()
        rms = float(np.sqrt(np.mean(fr * fr)))
        if rms < gate:
            continue
        spec = np.fft.rfft(fr, nfft)
        ac = np.fft.irfft(spec * np.conj(spec), nfft)[:n]
        if ac[0] <= 1e-9:
            continue
        ac = ac / ac[0]
        seg = ac[lo:hi + 1]
        k = int(np.argmax(seg)) + lo
        peak = float(ac[k])
        if peak < 0.32:
            continue
        # 抛物线插值：整数 lag 的误差在 200Hz 上能有十几 Hz
        if 0 < k < len(ac) - 1:
            a, b, c = float(ac[k - 1]), float(ac[k]), float(ac[k + 1])
            den = a - 2 * b + c
            shift = 0.5 * (a - c) / den if abs(den) > 1e-9 else 0.0
        else:
            shift = 0.0
        hz = sr / (k + shift)
        # 倍频误判修正：比一比「这个频率的谐波」和「它一半的谐波」谁的谱峰更硬。
        # 低音男声被误判成 220Hz 时，110Hz 的奇次谐波反而更强。
        if hz > 185 and hz / 2 >= F_MIN:
            mag = np.abs(spec)
            step = sr / nfft

            def _harm(f):
                total = 0.0
                for h in range(1, 9):
                    idx = int(round(f * h / step))
                    if idx >= mag.size - 2:
                        break
                    total += float(mag[max(0, idx - 2):idx + 3].max())
                return total

            if _harm(hz / 2) > _harm(hz) * 1.2:
                hz /= 2.0
        if F_MIN <= hz <= F_MAX:
            out.append(hz)
    return out


def _kmeans2(values):
    """一维两簇；返回 (低簇中心, 高簇中心, 边界) 或 None。"""
    if len(values) < 4:
        return None
    vals = sorted(values)
    c1 = vals[len(vals) // 4]
    c2 = vals[(len(vals) * 3) // 4]
    if abs(c2 - c1) < 10:
        return None
    for _ in range(12):
        g1 = [v for v in vals if abs(v - c1) <= abs(v - c2)]
        g2 = [v for v in vals if abs(v - c1) > abs(v - c2)]
        if not g1 or not g2:
            return None
        n1 = sum(g1) / len(g1)
        n2 = sum(g2) / len(g2)
        if abs(n1 - c1) < 0.3 and abs(n2 - c2) < 0.3:
            c1, c2 = n1, n2
            break
        c1, c2 = n1, n2
    lo, hi = min(c1, c2), max(c1, c2)
    if hi - lo < 22:
        return None
    g_lo = [v for v in vals if abs(v - lo) <= abs(v - hi)]
    g_hi = [v for v in vals if abs(v - lo) > abs(v - hi)]
    if len(g_lo) < 2 or len(g_hi) < 2:
        return None
    return lo, hi, (lo + hi) / 2.0


WIN_TAG = 2.0      # 判男女用的窗口：2 秒够看清音高，又不会把一次换人抹平
HOP_TAG = 1.0


def _runs(windows):
    """[(t0, t1, "男"/"女"/"")] → 合并成连续段，丢掉不足 0.9 秒的抖动。"""
    if not windows:
        return []
    wins = sorted(windows, key=lambda w: w[0])
    out = []
    last_center = (wins[0][0] + wins[0][1]) / 2.0
    for t0, t1, lab in wins:
        center = (t0 + t1) / 2.0
        if out and (out[-1][2] == lab or not lab or not out[-1][2]):
            if lab and not out[-1][2]:
                out[-1][2] = lab
            out[-1][1] = max(out[-1][1], t1)
        else:
            # 换人点在两个重叠窗口的中心之间，不能直接用后一个窗口的开头
            cut = (last_center + center) / 2.0
            if out:
                out[-1][1] = cut
                out.append([cut, t1, lab])
            else:
                out.append([t0, t1, lab])
        last_center = center
    # 短于 0.9 秒的翻转并回前一段；开头的短段并到后一段
    i = 0
    while i < len(out):
        t0, t1, lab = out[i]
        if t1 - t0 < 1.4 and len(out) > 1:
            if i > 0:
                out[i - 1][1] = t1
            else:
                out[i + 1][0] = t0
            out.pop(i)
            continue
        i += 1
    merged = []
    for t0, t1, lab in out:
        if merged and (merged[-1][2] == lab or not merged[-1][2] or not lab):
            merged[-1][1] = t1
            if not merged[-1][2]:
                merged[-1][2] = lab
        else:
            merged.append([t0, t1, lab])
    out = merged
    return [(a, b, c) for a, b, c in out]


def tag_segments(samples, sr, segments):
    """给每句补 gender / f0 / genderConf；一句话里换人时额外给 genderSpans。"""
    import numpy as np

    arr = np.asarray(samples, dtype=np.int16) if not hasattr(samples, "dtype") else samples

    # 先按 2 秒窗口扫一遍，再回头给每句汇总：30 秒的长句里换人也能看出来
    windows = []      # (seg_index, t0, t1, f0)
    for si, seg in enumerate(segments):
        try:
            a = max(0, int(float(seg.get("start", 0)) * sr))
            b = min(arr.size, int(float(seg.get("end", 0)) * sr))
        except (TypeError, ValueError):
            continue
        if b - a < int(sr * 0.3):
            continue
        short = (b - a) < int(sr * 0.9)
        min_len = int(sr * (0.25 if short else 0.6))
        t = a
        while t < b:
            e = min(b, t + int(sr * WIN_TAG))
            if e - t >= min_len:
                vals = _f0_frames(arr[t:e].astype(np.float32) / 32768.0, sr)
                if len(vals) >= 3:
                    windows.append((si, t / sr, e / sr, float(np.median(vals))))
            t = e if e - t < min_len else t + int(sr * HOP_TAG)

    all_f0 = [w[3] for w in windows]
    split = _kmeans2(all_f0)
    if split:
        _lo, _hi, boundary = split
        # 两簇离得够远才信聚类；都在男声区里抖不算两个人
        if _hi - _lo < 35:
            boundary = MALE_LINE
    else:
        boundary = MALE_LINE

    for seg in segments:
        seg["gender"] = ""
        seg["f0"] = 0
        seg["genderConf"] = 0.0
        seg.pop("genderSpans", None)

    by_seg = {}
    for si, t0, t1, f0 in windows:
        lab = "男" if f0 < boundary - 3 else "女" if f0 > boundary + 3 else (
            "男" if f0 < boundary else "女")
        by_seg.setdefault(si, []).append([t0, t1, lab, f0])

    for si, rows in by_seg.items():
        seg = segments[si]
        voiced = sum(r[1] - r[0] for r in rows)
        male = sum(r[1] - r[0] for r in rows if r[2] == "男")
        female = voiced - male
        share = max(male, female) / voiced if voiced else 0
        runs = _runs([(r[0], r[1], r[2]) for r in rows])
        if len(runs) > 1:
            seg["genderSpans"] = [{"start": round(a, 2), "end": round(b, 2), "gender": c}
                                  for a, b, c in runs]
        if share >= 0.66:
            main = "男" if male >= female else "女"
            vals = [r[3] for r in rows if r[2] == main]
            seg["gender"] = main
            seg["f0"] = int(round(float(np.median(vals)))) if vals else 0
            seg["genderConf"] = round(min(1.0, 0.45 + 0.55 * (share - 0.5) / 0.5), 2)
        else:
            seg["gender"] = "混"
            vals = [r[3] for r in rows]
            seg["f0"] = int(round(float(np.median(vals)))) if vals else 0
            seg["genderConf"] = 0.5
    return segments


def tag_file(path, segments):
    """Whisper 路线用：整条素材转一次 16k wav，再按句切片。失败就原样返回。"""
    if not segments:
        return segments
    import time as _time
    _t0 = _time.perf_counter()
    try:
        from . import asr_sense
    except Exception:
        try:
            import asr_sense  # type: ignore
        except Exception:
            return segments
    try:
        import hashlib
        import os
        import tempfile
        p = Path(path)
        st = p.stat()
        key = f"{p.name}_{st.st_size}_{int(st.st_mtime)}_gender"
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
        wav = Path(tempfile.gettempdir()) / "refcut-asr" / f"gd_{h}.wav"
        wav.parent.mkdir(parents=True, exist_ok=True)
        if not wav.exists() and not asr_sense._to_wav(path, wav):
            return segments
        sr, samples = asr_sense._read_wav(wav)
        tag_segments(samples, sr, segments)
        try:
            wav.unlink()
        except OSError:
            pass
    except Exception:
        pass
    try:
        from core import gpu as _gpu
        _gpu.record("asr.gender", "cpu", "cpu:numpy",
                    _time.perf_counter() - _t0, "",
                    segments=len(segments), method="f0+mfcc")
    except Exception:
        pass
    return segments
