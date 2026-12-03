# -*- coding: utf-8 -*-
"""第113轮：用真实音频波形核对「听到的」和「显示的」是同一条语音。

做法不是看 JSON，而是：

1. 把成片音轨和原素材音轨都解码成 16k 单声道 PCM；
2. 对每条字幕，按时间线时间取一小段成片音频；
3. 用工程里 V1 的 srcStart/duration/speed 把它映射回原素材时间，取同长音频；
4. 做归一化互相关：相关系数接近 1 且时延接近 0，说明成片这一刻放的
   就是原素材那一段声音；
5. 再把该原素材时间上的 ASR 词拼起来，和屏幕字幕比对。

三步同时成立，才算「听到什么就显示什么」。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import subtitles as SUB  # noqa: E402

SR = 16000


def ffmpeg_bin():
    try:
        import engine  # noqa: E402
        return engine.FFMPEG
    except Exception:  # noqa: BLE001
        return "ffmpeg"


def decode(src, dst):
    dst = Path(dst)
    if dst.exists() and dst.stat().st_size > 1000:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(src),
                    "-vn", "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le",
                    str(dst)], check=True)
    return dst


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        n = w.getnframes()
        raw = w.readframes(n)
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def norm_corr(a, b):
    a = a - a.mean()
    b = b - b.mean()
    na = float(np.sqrt((a * a).sum()))
    nb = float(np.sqrt((b * b).sum()))
    if na < 1e-6 or nb < 1e-6:
        return 0.0
    return float((a * b).sum() / (na * nb))


def lowpass(x, fc=4000.0):
    """只留 4kHz 以下。语音主体都在这；AAC 重编码 + 重采样会在高频
    产生与内容无关的差异，直接算会把掌声/音乐误判成不同步。"""
    n = len(x)
    if n < 32:
        return x
    f = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, 1.0 / SR)
    f[freqs > fc] = 0
    return np.fft.irfft(f, n)


def best_lag(exp, src, max_lag_ms=250):
    """在 ±max_lag 内找让两段最像的时延（毫秒）。用 FFT 互相关。"""
    n = 1
    while n < len(exp) + len(src):
        n <<= 1
    fa = np.fft.rfft(exp - exp.mean(), n)
    fb = np.fft.rfft(src - src.mean(), n)
    cc = np.fft.irfft(fa * np.conj(fb), n)
    # 圆相关：正 lag 在 [0, len(exp))，负 lag 在尾部
    cc = np.concatenate([cc[n - (len(src) - 1):], cc[:len(exp)]])
    lags = np.arange(-len(src) + 1, len(exp))
    max_s = int(max_lag_ms * SR / 1000)
    mask = (lags >= -max_s) & (lags <= max_s)
    idx = int(np.argmax(cc[mask]))
    lag = int(lags[mask][idx])
    denom = float(np.sqrt((exp * exp).sum() * (src * src).sum())) or 1.0
    return round(lag * 1000.0 / SR, 1), float(cc[mask][idx] / denom)


def window(x, t, dur):
    a = int(round((t - dur / 2) * SR))
    b = a + int(round(dur * SR))
    a = max(0, a)
    b = min(len(x), b)
    return x[a:b]


def v1_map(clips):
    out = []
    for c in clips:
        if c.get("track") != "V1":
            continue
        out.append({"start": float(c["start"]),
                    "srcStart": float(c.get("srcStart") or 0.0),
                    "dur": float(c.get("duration") or 0.0),
                    "speed": float(c.get("speed") or 1.0),
                    "eventId": c.get("eventId") or ""})
    out.sort(key=lambda x: x["start"])
    return out


def to_source(maps, t):
    for m in maps:
        if m["start"] - 1e-6 <= t < m["start"] + m["dur"] - 1e-6:
            return m["srcStart"] + (t - m["start"]) * m["speed"], m
    return None, None


def asr_text_at(segs, a, b):
    """取 [a,b] 内 ASR 词拼成的文本；没有词就用句子重叠。"""
    words = []
    for s in segs:
        ws = s.get("words") or []
        if ws:
            for w in ws:
                try:
                    x0 = float(w.get("start"))
                    x1 = float(w.get("end"))
                except (TypeError, ValueError):
                    continue
                if x1 <= a + 0.02 or x0 >= b - 0.02:
                    continue
                words.append((x0, str(w.get("word") or w.get("text") or "")))
        elif s["end"] > a and s["start"] < b:
            words.append((float(s["start"]), str(s.get("text") or "")))
    words.sort(key=lambda x: x[0])
    return "".join(x[1] for x in words)


def sim(x, y):
    from difflib import SequenceMatcher
    return round(SequenceMatcher(None, SUB._norm(x)[0], SUB._norm(y)[0],
                                 autojunk=False).ratio(), 3)


def text_status(text, heard):
    """exact / homophone / mismatch。

    ASR 有同音错字（乐不私属 / 乐不思蜀），字幕被 AI 花字校正过时，字符
    不同但长度一致、差异不超过 2 个字，判为同音校正而不是错配。
    """
    a, b = SUB._norm(text)[0], SUB._norm(heard)[0]
    if a == b:
        return "exact", 1.0
    from difflib import SequenceMatcher
    r = round(SequenceMatcher(None, a, b, autojunk=False).ratio(), 3)
    if len(a) == len(b) and sum(1 for x, y in zip(a, b) if x != y) <= 2:
        return "homophone", r
    return ("homophone" if r >= 0.7 else "mismatch"), r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=r"D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4")
    ap.add_argument("--export", default=r"C:\RefCutTest\refcut113-piaorou\round105-r113.mp4")
    ap.add_argument("--project", default=r"C:\RefCutTest\refcut113-piaorou\round105-r113.refcut")
    ap.add_argument("--baseline-project", default=r"C:\RefCutTest\refcut112-piaorou\round105-r112-piaorou.refcut")
    ap.add_argument("--work", default=r"C:\RefCutTest\refcut113-audio")
    ap.add_argument("--outdir", default=str(ROOT / "docs/verification/round113/subtitle-audit"))
    ap.add_argument("--clip", action="store_true", help="导出每条字幕的成片小音频")
    a = ap.parse_args()

    work = Path(a.work)
    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    src_wav = decode(a.source, work / "source16.wav")
    exp_wav = decode(a.export, work / "export16.wav")
    S = read_wav(src_wav)
    E = read_wav(exp_wav)
    print("source %.2fs / export %.2fs" % (len(S) / SR, len(E) / SR))

    proj = json.loads(Path(a.project).read_text(encoding="utf-8"))
    maps = v1_map(proj.get("clips") or [])
    segs = SUB.load_transcript(a.source)
    print("V1 段 %d / ASR 句 %d" % (len(maps), len(segs)))

    cues = [c for c in (proj.get("clips") or [])
            if c.get("track") in ("T1", "T2") and (c.get("text") or "").strip()]
    cues.sort(key=lambda c: (float(c["start"]), c["track"]))

    rows = []
    for i, c in enumerate(cues):
        t = float(c["start"]) + float(c.get("duration") or 0.1) / 2.0
        s0 = float(c.get("sourceStart") if c.get("sourceStart") is not None
                   else c.get("srcStart") or 0.0)
        s1 = float(c.get("sourceEnd") if c.get("sourceEnd") is not None
                   else c.get("srcEnd") or s0 + 0.5)
        mapped, seg = to_source(maps, t)
        # 窗口取 0.6~1.0s：太短在低能量句子上会被噪声带偏，太长又会
        # 跨过剪接点。再夹到本段内部，保证映射不会越界。
        win = max(0.6, min(1.0, float(c.get("duration") or 0.6)))
        if seg:
            room = min(t - seg["start"], seg["start"] + seg["dur"] - t)
            win = min(win, max(0.3, 2 * room - 0.05))
        e = window(E, t, win)
        s = window(S, mapped if mapped is not None else (s0 + s1) / 2.0, win)
        n = min(len(e), len(s))
        e2, s2 = lowpass(e[:n]), lowpass(s[:n])
        c0 = norm_corr(e2, s2) if n > 100 else 0.0
        lag_ms, cbest = best_lag(e2, s2) if n > 400 else (0.0, 0.0)
        heard = asr_text_at(segs, s0, s1)
        tstat, tratio = text_status(c.get("text") or "", heard)
        rows.append({
            "index": i + 1,
            "track": c["track"],
            "outputStart": round(float(c["start"]), 3),
            "outputEnd": round(float(c["start"]) + float(c.get("duration") or 0),
                               3),
            "text": c.get("text") or "",
            "utteranceId": c.get("utteranceId") or "",
            "sourceStart": round(s0, 3),
            "sourceEnd": round(s1, 3),
            "mappedSourceMid": round(mapped, 3) if mapped is not None else None,
            "eventId": (seg or {}).get("eventId") or c.get("eventId") or "",
            "heardAsr": heard,
            "textMatch": tratio,
            "textStatus": tstat,
            "corr": round(c0, 4),
            "bestLagMs": lag_ms,
            "corrBest": round(cbest, 4),
        })
        if a.clip:
            name = "cue-%02d-%s-%05.2fs.wav" % (i + 1, c["track"],
                                                float(c["start"]))
            dst = out / "audio" / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            a0 = max(0, int(round((float(c["start"]) - 0.15) * SR)))
            a1 = min(len(E), int(round((float(c["start"]) + float(
                c.get("duration") or 0.4) + 0.15) * SR)))
            with wave.open(str(dst), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SR)
                w.writeframes((np.clip(E[a0:a1], -1, 1) * 32767)
                              .astype("<i2").tobytes())

    # 全片一致性：只在段内采样，避开 0.25s 拼接边界。
    # 必须用带时延的互相关：AAC 编解码会有几毫秒偏移，零时延会误判。
    samples = []
    lags = []
    silent = 0
    for m in maps:
        for t in np.arange(m["start"] + 0.85, m["start"] + m["dur"] - 0.85, 1.0):
            src = m["srcStart"] + (float(t) - m["start"]) * m["speed"]
            e = window(E, float(t), 1.6)
            s = window(S, src, 1.6)
            n = min(len(e), len(s))
            if n > 1000:
                # 近静音段互相关没有意义，单独统计，不混进一致性指标
                if (float(np.sqrt((e[:n] ** 2).mean())) < 0.01
                        or float(np.sqrt((s[:n] ** 2).mean())) < 0.01):
                    silent += 1
                    continue
                lg, cc = best_lag(lowpass(e[:n]), lowpass(s[:n]))
                samples.append(cc)
                lags.append(lg)
    samples = np.array(samples) if samples else np.array([0.0])
    lags = np.array(lags) if lags else np.array([0.0])

    ok = [r for r in rows if r["corrBest"] >= 0.90 and abs(r["bestLagMs"]) <= 40
          and r["textStatus"] in ("exact", "homophone")]
    summary = {
        "source": a.source, "export": a.export, "project": a.project,
        "cues": len(rows),
        "pass": len(ok),
        "fail": len(rows) - len(ok),
        "corrMin": round(float(samples.min()), 4),
        "corrMedian": round(float(np.median(samples)), 4),
        "corrMean": round(float(samples.mean()), 4),
        "corrP05": round(float(np.percentile(samples, 5)), 4),
        "lagMinMs": round(float(lags.min()), 1),
        "lagMaxMs": round(float(lags.max()), 1),
        "lagMedianMs": round(float(np.median(lags)), 1),
        "samples": len(samples),
        "silentSkipped": silent,
        "criteria": "corrBest>=0.90 且 |lag|<=40ms 且 textStatus=exact|homophone",
        "rows": rows,
    }

    # 第112轮基线：花字按「片段起点+4s」摆，量化它压错了多少
    base = None
    bp = Path(a.baseline_project)
    if bp.exists():
        b = json.loads(bp.read_text(encoding="utf-8"))
        bmaps = v1_map(b.get("clips") or [])
        bad = []
        for c in b.get("clips") or []:
            if c.get("track") not in ("T1", "T2") or not (c.get("text") or ""):
                continue
            t0 = float(c["start"])
            t1 = t0 + float(c.get("duration") or 0)
            src0, m = to_source(bmaps, t0)
            src0 = src0 if src0 is not None else t0
            src1 = src0 + (t1 - t0) * ((m or {}).get("speed") or 1.0)
            heard = asr_text_at(segs, src0, src1)
            # 这句话真正该出现的位置（在整条素材里找）
            true = SUB.locate(segs, c.get("text") or "", 0.0,
                              len(S) / SR)
            true_s = true.get("sourceStart") if true else None
            bad.append({"start": round(t0, 3), "end": round(t1, 3),
                        "text": c.get("text"),
                        "shownSourceStart": round(src0, 3),
                        "shownSourceEnd": round(src1, 3),
                        "heardAsr": heard,
                        "textMatch": sim(c.get("text") or "", heard),
                        "trueSourceStart": true_s,
                        "timingErrorS": (round(src0 - true_s, 3)
                                         if true_s is not None else None)})
        base = {"project": str(bp), "cues": bad,
                "mismatched": sum(1 for x in bad if x["textMatch"] < 0.4),
                "misplaced": sum(1 for x in bad
                                 if x["timingErrorS"] is None
                                 or abs(x["timingErrorS"]) > 0.3)}
    summary["baseline112"] = base
    (out / "audio-sync.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    print(json.dumps({k: summary[k] for k in
                      ("cues", "pass", "fail", "corrMin", "corrMedian",
                       "corrP05", "samples")}, ensure_ascii=False))
    for r in rows:
        print("%02d %s %6.2f-%6.2f  %-6s corr=%.3f lag=%5.1fms text=%.2f  %s"
              % (r["index"], r["track"], r["outputStart"], r["outputEnd"],
                 r["utteranceId"], r["corrBest"], r["bestLagMs"],
                 r["textMatch"], r["text"][:18]))
    return 0 if not rows or len(ok) == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
