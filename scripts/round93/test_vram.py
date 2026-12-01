#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 93 轮显存未知 / 大模型串行 / 取消 / 进程树回收验收。"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import asr_gpu, gpu  # noqa: E402

CLIP = Path(r"C:\RefCutTest\clip_talk_4min.mp4")


def main_procs():
    p = subprocess.run(["tasklist", "/FI", "IMAGENAME eq main.exe", "/NH"],
                       capture_output=True, text=True)
    return [x for x in (p.stdout or "").splitlines() if "main.exe" in x.lower()]


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))
    if not cond:
        raise SystemExit(1)


def main():
    out = {"cases": []}

    # 1 显存未知：不是“无限可用”，但允许串行执行
    plan = gpu.vram_plan(2300, "asr.medium", budget_mb=3000)
    check("1 显存未知显式标记", plan.get("state") == "unknown" and plan.get("ok"),
          json.dumps(plan, ensure_ascii=False))
    out["cases"].append({"case": "unknown-vram", "plan": plan})
    over = gpu.vram_plan(4096, "asr.over", budget_mb=3000)
    check("1b 超预算被拒绝", over.get("ok") is False, over.get("reason"))

    # 2 heavy 槽串行：后一个必须等前一个释放
    times = []
    def worker(name, hold):
        t0 = time.time()
        with gpu.heavy_slot("test-" + name, need_mb=100, budget_mb=3000):
            times.append((name, "in", round(time.time() - t0, 2)))
            time.sleep(hold)
        times.append((name, "out", round(time.time() - t0, 2)))
    ta = threading.Thread(target=worker, args=("a", 2.0))
    tb = threading.Thread(target=worker, args=("b", 0.2))
    ta.start(); time.sleep(0.2); tb.start(); ta.join(); tb.join()
    b_in = next(t for n, k, t in times if n == "b" and k == "in")
    check("2 大模型槽串行", b_in >= 1.8, f"b 进入耗时 {b_in}s")

    # 3 取消：真实子进程树必须结束
    ev = threading.Event()
    res = {}
    def run_cancel():
        res.update(asr_gpu.transcribe(str(CLIP), size="medium",
                                      cancel=ev.is_set) or {})
    th = threading.Thread(target=run_cancel)
    th.start()
    time.sleep(6)
    before = main_procs()
    ev.set()
    th.join(timeout=60)
    time.sleep(1.5)
    after = main_procs()
    check("3 取消返回 cancelled", bool(res.get("cancelled")), str({k: res.get(k) for k in ("ok","cancelled","error")}))
    check("3b 取消后无 main.exe 残留", not after, f"before={len(before)} after={len(after)}")
    check("3c 退出后显存回落", gpu.process_memory_mb() in (0, -1),
          f"processMB={gpu.process_memory_mb()}")
    out["cases"].append({"case": "cancel", "before": len(before),
                         "after": len(after), "result": res.get("error")})

    # 4 外部强杀：错误返回 + 冷却，不无限重试
    res2 = {}
    def run_kill():
        res2.update(asr_gpu.transcribe(str(CLIP), size="small") or {})
    th = threading.Thread(target=run_kill)
    th.start()
    time.sleep(8)
    subprocess.run(["taskkill", "/IM", "main.exe", "/T", "/F"],
                   capture_output=True)
    th.join(timeout=90)
    check("4 外部强杀返回错误", not res2.get("ok"), str(res2.get("error"))[:160])
    check("4b 进入失败冷却", asr_gpu.recent_failure("small") is not None,
          str(asr_gpu.recent_failure("small")))
    again = asr_gpu.transcribe(str(CLIP), size="small")
    check("4c 冷却期不再拉起进程", again.get("cooldown") and not again.get("ok"),
          str(again.get("error"))[:120])
    asr_gpu.clear_failure()
    out["cases"].append({"case": "kill", "error": res2.get("error"),
                         "cooldown": True})

    out["ok"] = True
    p = ROOT / "docs/verification/round93/vram_test.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
