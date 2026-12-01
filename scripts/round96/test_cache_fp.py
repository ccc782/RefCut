#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 96 轮：缓存键必须基于实际 CTC 音频的完整内容。

真实模型太慢，这里把 _emissions 换成确定性假声学（按行位置放峰），
只验证缓存机制本身：指纹、key 组成、命中/失效、结果一致。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align  # noqa: E402

OUT = ROOT / "docs/verification/round96"
TMP = Path(tempfile.mkdtemp(prefix="refcut96-cache-"))
TEXT = "你好世界"
IDS = {"你": 1, "好": 2, "世": 3, "界": 4}


def make_wav(path, seconds=1.0, sr=16000, freq=440.0):
    n = int(seconds * sr)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / sr)))
            for i in range(n)))
    return path


def fake_emissions(samples, sr=16000):
    """确定性的假 CTC：四个目标字各占一个高概率峰。"""
    T = max(16, int(len(samples) / float(sr) * 100))
    logp = np.full((T, 8), -12.0)
    for k, tid in enumerate(IDS.values()):
        f = int(T * (k + 0.5) / len(IDS))
        logp[f, tid] = 0.0
        logp[f, 0] = -8.0
    logp -= logp.max(axis=1, keepdims=True)
    np.exp(logp, out=logp)
    logp /= logp.sum(axis=1, keepdims=True)
    return np.log(logp + 1e-12), "cpu"


def install():
    align.CACHE = TMP / "cache"
    align.CACHE.mkdir(parents=True, exist_ok=True)
    align.available = lambda: (True, "")
    align._char_ids = lambda: dict(IDS)
    align._emissions = fake_emissions


def run(wav, source=None):
    seg = {"start": 0.0, "end": 1.0, "text": TEXT}
    meta = align.align_segments(str(wav), [seg], use_cache=True,
                                source=str(source or wav))
    return meta, seg


def flip(path, pos):
    raw = bytearray(path.read_bytes())
    raw[pos] ^= 0x5A
    st = path.stat()
    path.write_bytes(bytes(raw))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def main():
    install()
    wav = make_wav(TMP / "a.wav")
    rows = []

    def case(name, fn):
        try:
            rows.append({"case": name, "ok": True, "detail": fn()})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    state = {}

    def c_miss():
        m, _ = run(wav)
        assert m["cacheHits"] == 0
        assert m["cache"]["reasons"].get("absent") == 1
        state["sha"] = m["audioSha256"]
        state["fp"] = m["audioFingerprint"]
        state["words"] = None
        return {"reason": "absent", "sha": m["audioSha256"][:16],
                "fp": m["audioFingerprint"]}

    def c_hit():
        m, seg = run(wav)
        assert m["cacheHits"] == 1, m["cache"]
        state["words"] = [(w["text"], w["start"], w["end"],
                           w["alignmentMethod"], w["alignmentStatus"])
                          for w in seg["words"]]
        return {"hits": 1, "status": seg["alignmentStatus"]}

    def c_middle_same_size():
        st = wav.stat()
        mid = st.st_size // 2
        flip(wav, mid)
        m, _ = run(wav)
        assert wav.stat().st_size == st.st_size
        assert m["cacheHits"] == 0, m
        assert m["audioSha256"] != state["sha"]
        flip(wav, mid)                     # 还原
        return {"hit": 0, "shaChanged": True}

    def c_tail():
        st = wav.stat()
        flip(wav, st.st_size - 3)
        m, _ = run(wav)
        assert m["cacheHits"] == 0, m
        flip(wav, st.st_size - 3)
        return {"hit": 0}

    def c_resample():
        wav8 = make_wav(TMP / "a8.wav", sr=8000, seconds=1.0)
        m, _ = run(wav8)
        assert m["cacheHits"] == 0
        assert m["audioFormat"]["sr"] == 8000
        return {"sr": 8000, "hit": 0}

    def c_preproc():
        old = align.PREPROC_VERSION
        try:
            align.PREPROC_VERSION = old + "-test"
            m, _ = run(wav)
            assert m["cacheHits"] == 0, m
            assert m["preprocess"].endswith("-test")
            return {"hit": 0}
        finally:
            align.PREPROC_VERSION = old

    def c_model():
        old = align.MODEL
        fake = TMP / "fake.onnx"
        fake.write_bytes(b"not the real model")
        try:
            align.MODEL = fake
            m, _ = run(wav)
            assert m["cacheHits"] == 0, m
            return {"hit": 0, "model": m["modelFingerprint"]}
        finally:
            align.MODEL = old

    def c_tokens():
        old = align.TOKENS
        fake = TMP / "tokens.txt"
        fake.write_text("你 1\n好 2\n世 3\n界 4\n", encoding="utf-8")
        try:
            align.TOKENS = fake
            m, _ = run(wav)
            assert m["cacheHits"] == 0, m
            return {"hit": 0, "tokens": m["tokensFingerprint"]}
        finally:
            align.TOKENS = old

    def c_source_ignored():
        other = TMP / "other_source.mp4"
        other.write_bytes(b"x" * 1024)
        m1, _ = run(wav)
        m2, _ = run(wav, source=other)
        assert m1["cacheHits"] == 1 and m2["cacheHits"] == 1
        return {"hitWithOtherSource": m2["cacheHits"]}

    def c_same_result():
        m, seg = run(wav)
        got = [(w["text"], w["start"], w["end"],
                w["alignmentMethod"], w["alignmentStatus"])
               for w in seg["words"]]
        assert got == state["words"], (got, state["words"])
        return {"identicalWords": len(got)}

    def c_corrupt():
        for p in align.CACHE.glob("align_*.json"):
            p.unlink()
        m, _ = run(wav)
        assert m["cacheHits"] == 0
        files = sorted(align.CACHE.glob("align_*.json"))
        files[0].write_text("{broken", encoding="utf-8")
        m2, _ = run(wav)
        assert m2["cacheHits"] == 0
        assert m2["cache"]["reasons"].get("stale_or_corrupt") == 1
        return {"hit": 0, "reason": "stale_or_corrupt"}

    def c_stream_hash():
        a = TMP / "h1.bin"
        b = TMP / "h2.bin"
        blob = bytearray(b"x" * (3 << 20))
        a.write_bytes(bytes(blob))
        blob[len(blob) * 6 // 10] ^= 0xFF       # 只在 60% 处改一个字节
        b.write_bytes(bytes(blob))
        ha, hb = align._sha256_stream(a), align._sha256_stream(b)
        assert ha != hb
        c = TMP / "h3.bin"
        shutil.copyfile(a, c)
        assert align._sha256_stream(c) == ha
        return {"differs": True, "copyIdentical": True}

    case("first_miss_absent", c_miss)
    case("second_hit", c_hit)
    case("middle_byte_same_size_mtime", c_middle_same_size)
    case("tail_byte", c_tail)
    case("resample_8k", c_resample)
    case("preprocess_version", c_preproc)
    case("model_changed", c_model)
    case("tokens_changed", c_tokens)
    case("source_arg_not_in_key", c_source_ignored)
    case("cache_hit_same_result", c_same_result)
    case("corrupt_cache_recovery", c_corrupt)
    case("stream_sha256_full_file", c_stream_hash)

    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_cache_fp.json").write_text(
        json.dumps({"ok": ok, "cacheDir": str(align.CACHE), "cases": rows},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(("PASS " if r["ok"] else "FAIL ") + r["case"] +
              ("" if r["ok"] else " :: " + r.get("error", "")))
    print(f"total={len(rows)} pass={sum(1 for r in rows if r['ok'])} "
          f"fail={sum(1 for r in rows if not r['ok'])}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
