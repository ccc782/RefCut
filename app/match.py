#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
成片 → 原片，一比一还原
======================

输入一条成片、一条原片（同一场内容）。
输出：成片里的每一段，是从原片的哪一秒剪出来的。

成片通常加了背景音乐、字幕，还做了放大裁切，所以不能只比音量，
也不能拿整帧画面直接比。

做法：

1. 成片按剪辑点切开（每一刀是一段）
2. 原片每秒抽一张小图。成片这一帧可能是原片某一帧的局部放大，
   所以拿成片画面去原片画面里找裁切，而不是整帧硬比
3. 看着像的几个位置，再用「人声频段」的起伏分出哪个才是同一句
4. 背景音乐主要在低频，先滤掉，只留说话的频段

只依赖 ffmpeg 和标准库。
"""

import math

import engine

HOP = 0.05
TW, TH = 96, 54
DW, DH = 24, 14
FRAME_BYTES = TW * TH


def _say(verbose, message):
    if verbose:
        verbose(message)


def _prefix(values):
    s = [0.0]
    q = [0.0]
    for v in values:
        s.append(s[-1] + v)
        q.append(q[-1] + v * v)
    return s, q


def ncc(a, b):
    """两条等长序列的相关系数。平的（没起伏）返回 -1。"""
    n = min(len(a), len(b))
    if n < 4:
        return -1.0
    ma = sum(a[:n]) / n
    mb = sum(b[:n]) / n
    va = vb = dot = 0.0
    for i in range(n):
        da = a[i] - ma
        db = b[i] - mb
        va += da * da
        vb += db * db
        dot += da * db
    if va < 1e-8 or vb < 1e-8:
        return -1.0
    return dot / math.sqrt(va * vb)


def _rms_envelope(pcm, sr, hop):
    n = len(pcm) // 2
    if n == 0:
        return []
    step = max(1, int(sr * hop))
    try:
        import audioop
        return [audioop.rms(pcm[i * 2:(i + step) * 2], 2) / 32768.0
                for i in range(0, n - step + 1, step)]
    except Exception:
        pass
    from array import array
    a = array("h")
    a.frombytes(pcm[: n * 2])
    out = []
    take = min(step, 24)
    stride = max(1, step // take)
    for i in range(0, n - step, step):
        acc = c = 0
        for j in range(i, i + step, stride):
            v = a[j]
            acc += v * v
            c += 1
        out.append((acc / max(1, c)) ** 0.5 / 32768.0)
    return out


def _onset(env):
    out = [0.0]
    for i in range(1, len(env)):
        out.append(max(0.0, env[i] - env[i - 1]))
    return out


def voice_envelopes(path, hop=HOP):
    """人声频段的音量起伏，以及起伏的突变（说话的气口）。

    背景音乐多在低频，高通之后说话还在，音乐被压掉一截。
    """
    cmd = [engine.FFMPEG, "-v", "error", "-i", str(path), "-vn",
           "-af", "highpass=f=200,lowpass=f=3400,aresample=4000",
           "-ac", "1", "-ar", "4000", "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    pcm = engine.run(cmd).stdout or b""
    env = _rms_envelope(pcm, 4000, hop)
    return env, _onset(env)


def _window_ncc(ref_a, src_a, ref_b, src_b, i, j, n):
    """同一段时间上，音量和气口各算一个相关，合在一起。"""
    if i < 0 or j < 0 or i + n > len(ref_a) or j + n > len(src_a):
        return -1.0
    loud = ncc(ref_a[i:i + n], src_a[j:j + n])
    onset = -1.0
    if ref_b is not None and src_b is not None:
        onset = ncc(ref_b[i:i + n], src_b[j:j + n])
    if loud < 0 and onset < 0:
        return -1.0
    if onset < 0:
        return loud
    if loud < 0:
        return onset
    return 0.6 * loud + 0.4 * onset


def audio_search(ref_env, src_env, ref_on, src_on, ref_t, win_sec, hop=HOP):
    """在整条原片里找 ref_t 这一刻对应哪一秒。

    窗口以这一刻为中心，不往剪辑点后面看，避免把下一刀算进这一刀。
    返回 (原片时间, 分数)。
    """
    n = max(8, int(round(win_sec / hop)))
    i = int(round((ref_t - win_sec / 2.0) / hop))
    if i < 0:
        i = 0
    if i + n > len(ref_env):
        i = max(0, len(ref_env) - n)
    if i + n > len(ref_env) or len(src_env) <= n + 4:
        return ref_t, -1.0

    limit = len(src_env) - n
    step = 1 if limit < 6000 else 2 if limit < 20000 else 4
    best_s, best_j = -2.0, 0
    j = 0
    while j <= limit:
        s = _window_ncc(ref_env, src_env, ref_on, src_on, i, j, n)
        if s > best_s:
            best_s, best_j = s, j
        j += step

    # 粗步长再收一收，避免落在两格中间
    if step > 1:
        for j in range(max(0, best_j - step), min(limit, best_j + step) + 1):
            s = _window_ncc(ref_env, src_env, ref_on, src_on, i, j, n)
            if s > best_s:
                best_s, best_j = s, j

    src_t = ref_t + (best_j - i) * hop
    return src_t, best_s


def refine_offset(ref_env, src_env, ref_on, src_on, ref_a, ref_b, offset, hop=HOP):
    """在已经对上的位置附近 ±0.6 秒，把起点再卡准。"""
    span = int(round(0.6 / hop))
    n = max(8, int(round(min(6.0, ref_b - ref_a) / hop)))
    i = int(round(ref_a / hop))
    if i + n > len(ref_env):
        i = max(0, len(ref_env) - n)
    best_s, best_off = -2.0, offset
    j_mid = int(round((ref_a + offset) / hop))
    for dj in range(-span, span + 1):
        j = j_mid + dj
        s = _window_ncc(ref_env, src_env, ref_on, src_on, i, j, n)
        if s > best_s:
            best_s = s
            best_off = (j - i) * hop
    return best_off, best_s


# ---------------------------------------------------------------- 画面

def _crop_boxes():
    boxes = []
    for scale in (1.0, 0.75, 0.55, 0.40):
        cw = max(8, int(TW * scale))
        ch = max(8, int(TH * scale))
        if scale > 0.95:
            positions = ((0.5, 0.5),)
        else:
            positions = ((0.5, 0.5), (0.12, 0.5), (0.88, 0.5),
                         (0.5, 0.15), (0.5, 0.85))
        for ox, oy in positions:
            x = int((TW - cw) * ox)
            y = int((TH - ch) * oy)
            boxes.append((x, y, cw, ch))
    return boxes


BOXES = _crop_boxes()
_SCALE_VF = ("scale=%d:%d:force_original_aspect_ratio=decrease,"
             "pad=%d:%d:(ow-iw)/2:(oh-ih)/2" % (TW, TH, TW, TH))


def _resample(buf, x, y, cw, ch):
    """把一块区域缩成固定小图。只取样，不求平均，够用来认是不是同一帧。"""
    out = [0.0] * (DW * DH)
    sw = TW
    for dy in range(DH):
        sy = min(TH - 1, y + int((dy + 0.5) * ch / DH))
        row = sy * sw
        for dx in range(DW):
            sx = min(TW - 1, x + int((dx + 0.5) * cw / DW))
            out[dy * DW + dx] = buf[row + sx]
    return out


def _prep(buf):
    return [_resample(buf, *box) for box in BOXES]


def _picture_score(ref_vec, src_prepped):
    best = -1.0
    for vec in src_prepped:
        v = ncc(ref_vec, vec)
        if v > best:
            best = v
    return best


def _grab(path, t):
    cmd = [engine.FFMPEG, "-v", "error", "-ss", f"{max(0.0, t):.3f}",
           "-i", str(path), "-an", "-frames:v", "1", "-vf", _SCALE_VF,
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    raw = engine.run(cmd, timeout=40).stdout or b""
    if len(raw) < FRAME_BYTES:
        return None
    return raw[:FRAME_BYTES]


def index_pictures(path, duration, verbose=None):
    """原片每秒一张小图，并预先做好各种裁切。后面每段成片都拿来比。"""
    _say(verbose, "把原片画面过一遍，用来对位置……")
    cmd = [engine.FFMPEG, "-v", "error", "-i", str(path), "-an",
           "-vf", "fps=1," + _SCALE_VF,
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    timeout = max(180, int(duration * 2))
    raw = engine.run(cmd, timeout=timeout).stdout or b""
    frames = []
    for i in range(0, len(raw) - FRAME_BYTES + 1, FRAME_BYTES):
        buf = raw[i:i + FRAME_BYTES]
        frames.append((float(len(frames)), _prep(buf)))
    _say(verbose, f"原片抽了 {len(frames)} 张")
    return frames


def _top_visual(ref_buf, index, k=6, sep=2.5):
    ref_vec = _resample(ref_buf, 0, 0, TW, TH)
    scored = []
    for t, prepped in index:
        scored.append((_picture_score(ref_vec, prepped), t))
    scored.sort(reverse=True)
    picked = []
    for v, t in scored:
        if v < 0.15:
            break
        if all(abs(t - pt) > sep for _, pt in picked):
            picked.append((v, t))
        if len(picked) >= k:
            break
    if len(picked) >= 2:
        margin = picked[0][0] - picked[1][0]
    elif picked:
        margin = picked[0][0]
    else:
        margin = 0.0
    return picked, margin


def _sample_times(a, b):
    dur = b - a
    if dur < 1.6:
        return [(a + b) / 2.0]
    times = []
    t = a + min(0.45, dur * 0.2)
    while t < b - 0.3:
        times.append(t)
        t += 1.2
    if not times:
        times = [(a + b) / 2.0]
    return times


def _locate_time(ref_t, ref_buf, index, ref_env, src_env, ref_on, src_on):
    """这一帧成片，对应原片的哪一秒。

    返回 (原片时间, 声音分, 画面分, 画面区分度)。
    区分度是「最像的那一帧」比「次像的」高出多少。
    全程同一张脸时区分度接近 0，这时不能只靠画面。
    """
    if ref_buf is not None and index:
        visual_hits, margin = _top_visual(ref_buf, index)
    else:
        visual_hits, margin = [], 0.0
    audio_t, audio_s = audio_search(ref_env, src_env, ref_on, src_on, ref_t, 1.2)

    candidates = []
    for v, t in visual_hits:
        candidates.append((t, v))
    candidates.append((audio_t, None))

    best = None
    for src_t, visual in candidates:
        # 画面一秒钟一格，先在附近把声音对齐，再打分
        off, score = refine_offset(
            ref_env, src_env, ref_on, src_on,
            max(0.0, ref_t - 0.55), ref_t + 0.55, src_t - ref_t)
        src_t = ref_t + off
        if visual is None:
            visual = 0.0
            if index and ref_buf is not None:
                nearest = min(index, key=lambda it: abs(it[0] - src_t))
                ref_vec = _resample(ref_buf, 0, 0, TW, TH)
                visual = _picture_score(ref_vec, nearest[1])
        item = {"src": src_t, "audio": score, "visual": visual if visual is not None else 0.0}
        if best is None or _better(item, best):
            best = item
    if best is None:
        return ref_t, -1.0, -1.0, 0.0
    return best["src"], best["audio"], best["visual"], margin


def _better(a, b):
    """两个候选谁更像同一段。声音能拉开差距就信声音，否则看画面。"""
    if a["audio"] >= 0 and b["audio"] >= 0 and abs(a["audio"] - b["audio"]) >= 0.05:
        return a["audio"] > b["audio"]
    if abs(a["visual"] - b["visual"]) >= 0.06:
        return a["visual"] > b["visual"]
    return a["audio"] > b["audio"]


def _acceptable(audio, visual, margin):
    """声音够像就收。声音被音乐盖住时，只有画面自己就能认出来才收。"""
    if audio >= 0.42:
        return True
    if margin >= 0.12 and visual >= 0.55 and audio >= 0.24:
        return True
    return False


def _shots(path, duration, verbose=None):
    _say(verbose, "找成片上的剪辑点……")
    try:
        cuts = engine.scene_cuts(path, threshold=0.30)
    except Exception:
        cuts = []
    times = [0.0]
    for t, _score in cuts:
        if 0.4 < t < duration - 0.4:
            times.append(t)
    times.append(duration)
    shots = []
    for a, b in zip(times, times[1:]):
        if b - a >= 0.45:
            shots.append((a, b))
    if not shots:
        shots = [(0.0, duration)]
    _say(verbose, f"成片切成 {len(shots)} 段")
    return shots


def _group_points(points, tol=0.55):
    """同一段里，对上的原片位置如果突然跳了，说明中间又切了一刀。"""
    groups = []
    for p in points:
        if not groups or abs(p["offset"] - groups[-1]["offset"]) > tol:
            groups.append({"items": [p], "offset": p["offset"]})
            continue
        groups[-1]["items"].append(p)
        offs = sorted(it["offset"] for it in groups[-1]["items"])
        groups[-1]["offset"] = offs[len(offs) // 2]
    return groups


def _ranges_from_groups(groups, a, b):
    if not groups:
        return []
    edges = [a]
    for g, nxt in zip(groups, groups[1:]):
        left = g["items"][-1]["ref"]
        right = nxt["items"][0]["ref"]
        edges.append((left + right) / 2.0)
    edges.append(b)
    out = []
    for i, g in enumerate(groups):
        out.append((edges[i], edges[i + 1], g))
    return out


def restore_shots(ref_path, src_path, shots, ref_env, src_env, ref_on, src_on,
                  index, src_dur, verbose=None):
    """每一段成片 → 原片上的入点出点。"""
    found = []
    total = len(shots)
    for n, (a, b) in enumerate(shots, 1):
        _say(verbose, f"对照第 {n}/{total} 段（成片 {a:.1f}–{b:.1f}s）")
        points = []
        for ref_t in _sample_times(a, b):
            buf = _grab(ref_path, ref_t) if index else None
            src_t, audio, visual, margin = _locate_time(
                ref_t, buf, index, ref_env, src_env, ref_on, src_on)
            points.append({
                "ref": ref_t,
                "offset": src_t - ref_t,
                "audio": audio,
                "visual": visual,
                "margin": margin,
            })
        for start, end, group in _ranges_from_groups(_group_points(points), a, b):
            if end - start < 0.4:
                continue
            audio = sum(p["audio"] for p in group["items"]) / len(group["items"])
            visual = max(p["visual"] for p in group["items"])
            margin = min(p["margin"] for p in group["items"])
            offset = group["offset"]
            offset, audio2 = refine_offset(
                ref_env, src_env, ref_on, src_on, start, end, offset)
            if audio2 >= 0:
                audio = max(audio, audio2)
            if not _acceptable(audio, visual, margin):
                continue
            src_start = start + offset
            dur = end - start
            if src_start < 0:
                dur += src_start
                start -= src_start
                src_start = 0.0
            if src_start + dur > src_dur:
                dur = src_dur - src_start
            if dur < 0.4:
                continue
            found.append({
                "refStart": round(start, 2),
                "refEnd": round(start + dur, 2),
                "srcStart": round(src_start, 2),
                "srcEnd": round(src_start + dur, 2),
                "duration": round(dur, 2),
                "score": round(max(0.0, audio), 3),
                "visual": round(max(0.0, visual), 3),
            })
    found.sort(key=lambda c: c["refStart"])
    return _drop_overlaps(found)


def _drop_overlaps(clips):
    merged = []
    for c in clips:
        if merged and c["refStart"] < merged[-1]["refEnd"] - 0.12:
            if c["score"] > merged[-1]["score"]:
                merged[-1] = c
            continue
        merged.append(c)
    return merged


def build_edl(ref_path, src_path, verbose=None):
    """一比一还原。成功时返回和时间线一样的结构，mode 为 edl。"""
    try:
        ref_info = engine.probe(ref_path)
        src_info = engine.probe(src_path)
    except Exception as exc:
        return {"ok": False, "error": f"读视频失败：{exc}"}

    ref_dur = ref_info["duration"]
    src_dur = src_info["duration"]
    if ref_dur < 1 or src_dur < 1:
        return {"ok": False, "error": "视频太短，对不了"}
    if not ref_info["hasAudio"] or not src_info["hasAudio"]:
        return {"ok": False, "error": "两条片子都得有声音，才对得准"}

    _say(verbose, "读成片里的人声……")
    ref_env, ref_on = voice_envelopes(ref_path)
    _say(verbose, "读原片里的人声……")
    src_env, src_on = voice_envelopes(src_path)
    if len(ref_env) < 20 or len(src_env) < 20:
        return {"ok": False, "error": "听不到有效的声音"}

    shots = _shots(ref_path, ref_dur, verbose)
    try:
        index = index_pictures(src_path, src_dur, verbose)
    except Exception:
        index = []
    if len(index) < 2:
        _say(verbose, "画面抽不出来，只靠声音对")
        index = []

    clips = restore_shots(
        ref_path, src_path, shots, ref_env, src_env, ref_on, src_on,
        index, src_dur, verbose)

    if not clips:
        return {"ok": False,
                "error": "没对上。成片和原片得是同一段内容；"
                         "如果成片几乎全是背景音乐、或者中间换了别的片子，就对不上。"}

    cursor = 0.0
    out = []
    for c in clips:
        c = dict(c)
        c["start"] = round(cursor, 2)
        c["speed"] = 1.0
        c["layer"] = "primary"
        c["transitionIn"] = "cut"
        c["reason"] = (f"成片 {c['refStart']:.1f}–{c['refEnd']:.1f}s"
                       f" → 原片 {c['srcStart']:.1f}s")
        cursor += c["duration"]
        out.append(c)

    covered = sum(c["duration"] for c in out)
    _say(verbose, f"对上 {len(out)} 段，覆盖成片 {covered / ref_dur:.0%}")
    return {
        "ok": True,
        "mode": "edl",
        "reference": ref_path,
        "source": src_path,
        "fps": src_info["fps"],
        "width": src_info["width"],
        "height": src_info["height"],
        "hasAudio": src_info["hasAudio"],
        "duration": round(cursor, 2),
        "clips": out,
        "covered": round(covered, 1),
        "coveredRatio": round(covered / max(0.01, ref_dur), 3),
    }
