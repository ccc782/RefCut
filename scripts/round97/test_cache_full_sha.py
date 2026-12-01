#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 97 轮：模型/词表完整 SHA256 必须进入对齐缓存键。

真实模型太慢，沿用第 96 轮的做法：把 _emissions 换成确定性假声学，
只验证指纹与缓存键本身。模型/词表用假文件。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import struct
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import align  # noqa: E402

OUT = ROOT / "docs/verification/round97"
TMP = Path(tempfile.mkdtemp(prefix="refcut97-fp-"))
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


def tail(fp: str) -> str:
    return fp.rsplit(":", 1)[-1]


def flip(path, pos):
    raw = bytearray(path.read_bytes())
    raw[pos] ^= 0x5A
    st = path.stat()
    path.write_bytes(bytes(raw))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def main():
    align.CACHE = TMP / "cache"
    align.CACHE.mkdir(parents=True, exist_ok=True)
    align.available = lambda: (True, "")
    align._char_ids = lambda: dict(IDS)
    align._emissions = fake_emissions

    model = TMP / "model.onnx"
    tokens = TMP / "tokens.txt"
    model.write_bytes(b"M" * 4096)
    tokens.write_text("你 1\n好 2\n世 3\n界 4\n", encoding="utf-8")
    old_model, old_tokens = align.MODEL, align.TOKENS
    align.MODEL, align.TOKENS = model, tokens

    wav = make_wav(TMP / "a.wav")
    rows = []
    state = {}

    def case(name, fn):
        try:
            rows.append({"case": name, "ok": True, "detail": fn()})
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": name, "ok": False,
                         "error": f"{type(exc).__name__}: {exc}"})

    def run():
        seg = {"start": 0.0, "end": 1.0, "text": TEXT}
        meta = align.align_segments(str(wav), [seg], use_cache=True,
                                    source="a.wav")
        return meta, seg

    def c_file_fp_64():
        fp = align._file_fp(model)
        h = tail(fp)
        assert len(h) == 64, fp
        assert h == hashlib.sha256(model.read_bytes()).hexdigest()
        return {"modelFp": fp, "hexLen": 64}

    def c_algo_version():
        assert align.ALGO_VERSION == "ctc-align-4", align.ALGO_VERSION
        assert align.FP_VERSION == 4, align.FP_VERSION
        return {"algo": align.ALGO_VERSION, "fpver": align.FP_VERSION}

    def c_baseline_miss():
        m, _ = run()
        assert m["cacheHits"] == 0, m
        state["model"] = m["modelFingerprint"]
        state["tokens"] = m["tokensFingerprint"]
        assert len(tail(state["model"])) == 64, state["model"]
        assert len(tail(state["tokens"])) == 64, state["tokens"]
        return {"modelHex": len(tail(state["model"])),
                "tokensHex": len(tail(state["tokens"]))}

    def c_hit():
        m, _ = run()
        assert m["cacheHits"] == 1, m
        return {"hits": 1}

    def c_key_has_full_fp():
        files = sorted(align.CACHE.glob("align_*.json"))
        assert files, "没有缓存文件"
        data = json.loads(files[0].read_text(encoding="utf-8"))
        key = json.loads(data["key"])
        assert key["model"] == state["model"], (key["model"], state["model"])
        assert key["tokens"] == state["tokens"]
        assert len(tail(key["model"])) == 64
        assert key["v"] == "ctc-align-4"
        assert key["fpver"] == 4
        return {"keyModelHex": len(tail(key["model"]))}

    def c_model_tail_byte():
        # 改最后一个字节：前 20 位十六进制（前 10 字节）完全不受影响，
        # 第 96 轮的截断指纹会误命中，第 97 轮必须失效。
        flip(model, model.stat().st_size - 1)
        m, _ = run()
        assert m["cacheHits"] == 0, m
        assert m["modelFingerprint"] != state["model"]
        flip(model, model.stat().st_size - 1)
        return {"hit": 0, "changed": True}

    def c_tokens_middle_byte():
        n = tokens.stat().st_size
        flip(tokens, n // 2)
        m, _ = run()
        assert m["cacheHits"] == 0, m
        assert m["tokensFingerprint"] != state["tokens"]
        flip(tokens, n // 2)
        return {"hit": 0}

    def c_restore_hits():
        m, _ = run()
        assert m["cacheHits"] == 1, m
        assert m["modelFingerprint"] == state["model"]
        return {"hits": 1, "restored": True}

    def c_name_in_fp():
        alias = TMP / "model_alias.onnx"
        alias.write_bytes(model.read_bytes())
        assert align._file_fp(alias) != align._file_fp(model)
        return {"namePartOfFp": True}

    try:
        case("file_fp_64_hex", c_file_fp_64)
        case("algo_version", c_algo_version)
        case("baseline_miss_fp64", c_baseline_miss)
        case("second_hit", c_hit)
        case("cache_key_full_fp", c_key_has_full_fp)
        case("model_tail_byte_invalidates", c_model_tail_byte)
        case("tokens_middle_byte_invalidates", c_tokens_middle_byte)
        case("restore_content_hits", c_restore_hits)
        case("file_name_part_of_fp", c_name_in_fp)
    finally:
        align.MODEL, align.TOKENS = old_model, old_tokens

    ok = all(r["ok"] for r in rows)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "test_cache_full_sha.json").write_text(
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
