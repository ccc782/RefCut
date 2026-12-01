#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮模型完整性 / 断点续传 / 指纹缓存验收。"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import models  # noqa: E402

GOOD = (b"REF-CUT-MODEL-" * 4096)
SHA = hashlib.sha256(GOOD).hexdigest()
STATE = {"interrupt": False, "fail_sha": False}


def fake_download(url, out, progress=None, label=""):
    out = Path(out)
    part = out.with_suffix(out.suffix + ".part")
    have = part.stat().st_size if part.exists() else 0
    if STATE["interrupt"]:
        with open(part, "ab") as fh:
            fh.write(GOOD[have:have + 1000])
        raise IOError("模拟网络中断")
    with open(part, "ab") as fh:
        fh.write(GOOD[have:])
    part.replace(out)
    return out


def setup(tmp):
    models.MODELS_DIR = tmp / "app_models"
    models.USER_DIR = tmp / "user_models"
    models.VERIFY_DIR = models.USER_DIR / ".verify"
    models.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    models.USER_DIR.mkdir(parents=True, exist_ok=True)
    models.CATALOG = [{
        "id": "fake", "name": "Fake", "vendor": "test", "kind": "asr",
        "note": "", "repo": "fake/repo", "dir": "fake",
        "files": ["m.bin"], "sha256": {"m.bin": SHA},
    }]
    models._download = fake_download
    models._sha256_orig = models._sha256


def mpath():
    return models.USER_DIR / "fake" / "m.bin"


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    if not cond:
        raise SystemExit(1)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="refcut-model-test-"))
    results = []
    try:
        setup(tmp)

        r = models.ensure("fake")
        check("1 正常模型首次安装", r.get("ok") and r.get("verified"), str(r))
        check("1b 文件落地", mpath().exists() and mpath().stat().st_size == len(GOOD))

        # 2 已安装再次 ensure：指纹命中，不再算 SHA256
        calls = {"n": 0}
        def boom(path, chunk=0):
            calls["n"] += 1
            raise AssertionError("不应重复计算 SHA256")
        models._sha256 = boom
        r2 = models.ensure("fake")
        check("2 已安装再次 ensure 不重算 SHA256",
              r2.get("ok") and calls["n"] == 0, f"sha calls={calls['n']}")
        models._sha256 = models._sha256_orig

        # 3 文件缺失 → 补下
        mpath().unlink()
        r3 = models.ensure("fake")
        check("3 文件缺失自动补齐", r3.get("ok") and mpath().exists())

        # 4 文件截断 → 校验失败 → 隔离并重下
        mpath().write_bytes(GOOD[:1000])
        v4 = models.verify_cached("fake")
        check("4 截断文件校验失败", not v4.get("ok"))
        r4 = models.ensure("fake")
        check("4b 截断后重下成功", r4.get("ok") and mpath().stat().st_size == len(GOOD))
        bads = list((models.USER_DIR / "fake").glob("*.bad-*"))
        check("4c 坏文件已隔离", len(bads) >= 1, str([b.name for b in bads]))

        # 5 同大小替换 → 指纹变化，SHA256 不一致
        mpath().write_bytes(b"X" * len(GOOD))
        v5 = models.verify_cached("fake")
        check("5 同大小替换被 SHA256 识破", not v5.get("ok"), str(v5.get("error")))

        # 6 ensure 修复被替换的文件
        r6 = models.ensure("fake")
        check("6 替换文件被修复", r6.get("ok") and models.verify_cached("fake").get("ok"))

        # 7 下载中断：保留 .part，返回错误
        shutil.rmtree(models.USER_DIR / "fake")
        STATE["interrupt"] = True
        r7 = models.ensure("fake")
        part = mpath().with_suffix(".bin.part")
        check("7 下载中断返回失败且保留 .part",
              not r7.get("ok") and part.exists() and part.stat().st_size > 0, str(r7))

        # 8 断点续传：从 .part 续上，最终 SHA 正确
        STATE["interrupt"] = False
        r8 = models.ensure("fake")
        check("8 断点续传完成并校验通过",
              r8.get("ok") and models.verify_cached("fake").get("ok"), str(r8))

        # 9 文件 mtime 变化 → 重新校验（指纹失效）
        before = models.verify_cached("fake").get("cached")
        time.sleep(0.01)
        mpath().touch()
        after = models.verify_cached("fake")
        check("9 mtime 变化触发重新校验",
              after.get("ok") and after.get("cached") is False,
              f"before cached={before}")

        results = [{"case": i + 1, "ok": True} for i in range(9)]
    finally:
        print("tmp:", tmp)
        shutil.rmtree(tmp, ignore_errors=True)
    out = ROOT / "docs/verification/round93/models_test.json"
    out.write_text(json.dumps({"ok": True, "cases": results}, ensure_ascii=False,
                              indent=1), encoding="utf-8")
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
