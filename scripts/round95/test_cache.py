#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 95 轮：对齐缓存内容指纹、失效与损坏恢复。

全部在临时目录里跑，不碰 %LOCALAPPDATA%\\RefCut\\cache 的生产缓存。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align  # noqa: E402

OUT = ROOT / "docs/verification/round95"
TMP = Path(tempfile.mkdtemp(prefix="refcut95-cache-"))
STATE = {}


def real_clip():
    """用第 94 轮真实 4 分钟素材的第一段，保证强制对齐能成功写缓存。"""
    src = Path(os.environ.get("TEMP", ".")) / "refcut94-4min.wav"
    if not src.exists():
        return None, None
    wav = TMP / "real.wav"
    shutil.copyfile(src, wav)
    segs = json.loads((ROOT / "docs/verification/round94/align_4min_segments.json")
                      .read_text(encoding="utf-8"))["segments"]
    s0 = segs[0]
    return wav, {"start": 0.0, "end": float(s0["end"]), "text": s0["text"]}


def make_wav(path, seconds=2.0, freq=440.0, amp=0.25, seed=0):
    sr = 16000
    n = int(seconds * sr)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        buf = bytearray()
        for i in range(n):
            v = amp * math.sin(2 * math.pi * freq * i / sr + seed)
            buf += struct.pack("<h", int(v * 32767))
        w.writeframes(bytes(buf))
    return path


def main():
    rows = []
    align.CACHE = TMP / "cache"
    align.CACHE.mkdir(parents=True, exist_ok=True)
    wav_a, base_seg = real_clip()
    if wav_a is None:
        print("SKIP 缺少 %TEMP%\\refcut94-4min.wav")
        return 2
    unique = base_seg["text"]

    def run(wav):
        s = [dict(base_seg)]
        meta = align.align_segments(str(wav), s, use_cache=True,
                                    source=str(wav))
        return meta, s

    def case(name, fn):
        nonlocal rows
        try:
            rows.append({"case": name, "ok": True, "detail": fn()})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    def c_first():
        m, _ = run(wav_a)
        assert m["cacheHits"] == 0, m
        assert m["status"] != "failed", m
        STATE["afp"] = m["audioFingerprint"]
        return {"cacheHits": 0, "status": m["status"], "afp": m["audioFingerprint"]}

    def c_second():
        m, _ = run(wav_a)
        assert m["cacheHits"] == 1, m
        return {"cacheHits": 1}

    def c_same_size_new_content():
        st = wav_a.stat()
        before = STATE["afp"]
        raw = wav_a.read_bytes()
        bak = bytes(raw)
        ba = bytearray(raw)
        for i in range(max(0, len(ba) - 2048), len(ba), 2):
            ba[i] ^= 0x0F
        wav_a.write_bytes(bytes(ba))
        assert wav_a.stat().st_size == st.st_size  # 同大小
        os.utime(wav_a, ns=(st.st_atime_ns, st.st_mtime_ns))  # 保持 mtime
        m, _ = run(wav_a)
        assert m["cacheHits"] == 0, m
        assert m["audioFingerprint"] != before, (before, m["audioFingerprint"])
        wav_a.write_bytes(bak)  # 还原，后面的测试继续用真音频
        os.utime(wav_a, ns=(st.st_atime_ns, st.st_mtime_ns))
        return {"hit": 0, "size": st.st_size, "afp": m["audioFingerprint"]}

    def c_tokens_change():
        bak = align.TOKENS.read_bytes()
        try:
            align.TOKENS.write_bytes(bak + b"\n<|dummy|> 999999\n")
            align.reset()
            m, _ = run(wav_a)
            assert m["cacheHits"] == 0, m
            return {"hit": 0, "tokensFingerprint": m["tokensFingerprint"]}
        finally:
            align.TOKENS.write_bytes(bak)
            align.reset()

    def c_model_fp():
        # 不替换 239 MB 真模型：只验证指纹与 key 输入都来自内容。
        a = align._file_fp(align.MODEL)
        fake = TMP / "fake.onnx"
        with align.MODEL.open("rb") as f:
            fake.write_bytes(f.read(65536))
        b = align._file_fp(fake)
        assert a != b
        src = (ROOT / "app/core/align.py").read_text(encoding="utf-8")
        assert '"model": mfp' in src and '"tokens": tfp' in src
        return {"real": a, "fake": b}

    def c_param_change():
        old = align.ALGO_VERSION
        try:
            align.ALGO_VERSION = "ctc-align-3-test"
            m, _ = run(wav_a)
            assert m["cacheHits"] == 0, m
            return {"hit": 0, "algo": m["algo"]}
        finally:
            align.ALGO_VERSION = old

    def c_corrupt_cache():
        for p in align.CACHE.glob("align_*.json"):
            p.unlink()
        m1, _ = run(wav_a)
        assert m1["status"] != "failed", m1
        files = sorted(align.CACHE.glob("align_*.json"))
        assert files, "没有缓存文件"
        target = files[0]
        target.write_text("{ this is not json", encoding="utf-8")
        m2, _ = run(wav_a)
        assert m2["cacheHits"] == 0, m2
        assert m2["status"] in ("aligned", "partial", "failed"), m2
        return {"hit": 0, "recoveredStatus": m2["status"]}

    case("first_miss", c_first)
    case("second_hit", c_second)
    case("same_size_same_mtime_new_content", c_same_size_new_content)
    case("tokens_change", c_tokens_change)
    case("model_fingerprint", c_model_fp)
    case("algo_version_change", c_param_change)
    case("corrupt_cache_recovery", c_corrupt_cache)

    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_cache.json").write_text(
        json.dumps({"ok": ok, "cacheDir": str(TMP / "cache"), "cases": rows},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(("PASS " if r["ok"] else "FAIL ") + r["case"] +
              ("" if r["ok"] else " :: " + r.get("error", "")))
    print(f"total={len(rows)} pass={sum(1 for r in rows if r['ok'])} "
          f"fail={sum(1 for r in rows if not r['ok'])}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
