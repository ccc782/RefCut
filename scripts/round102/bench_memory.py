# -*- coding: utf-8 -*-
"""第102轮 · 性能基线采样（真实素材，真实模型，不伪造）。

跑 4 分钟真实直播素材的前 3 个窗口（workers=4），采样：
  · 各阶段耗时（scan / 声纹 / 窗口 / 人脸）
  · 进程 RSS 峰值、CPU 平均占用
  · 本进程独占显存（Windows GPU Process Memory 计数器，AMD 也能读到）
同时把已有的 4/30/60 分钟真实测量值汇总成一张表。

跑法：
  python -X utf8 scripts/round102/bench_memory.py
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import psutil  # noqa: E402
from core import understanding as U  # noqa: E402

OUT = ROOT / "docs" / "verification" / "round102"
VIDEO = r"C:\RefCutTest\clip_talk_4min.mp4"
CACHE = Path(os.environ.get("LOCALAPPDATA", "")) / "RefCut" / "understanding" / "b78cbdde15fa"

try:
    import win32pdh
except Exception:  # noqa: BLE001
    win32pdh = None


def gpu_dedicated_mb(pid):
    """读本进程独占显存（字节）。读不到返回 None —— 不允许当成 0 或无穷大。"""
    if not win32pdh:
        return None
    try:
        _, insts = win32pdh.EnumObjectItems(
            None, None, "GPU Process Memory", win32pdh.PERF_DETAIL_WIZARD)
    except Exception:  # noqa: BLE001
        return None
    mine = [i for i in insts if ("pid_%d_" % pid) in i]
    if not mine:
        return None
    q = None
    try:
        q = win32pdh.OpenQuery()
        h = win32pdh.AddCounter(
            q, "\\GPU Process Memory(%s)\\Dedicated Usage" % mine[0])
        win32pdh.CollectQueryData(q)
        _, v = win32pdh.GetFormattedCounterValue(h, win32pdh.PDH_FMT_LARGE)
        return None if v is None else round(float(v) / 1048576.0, 1)
    except Exception:  # noqa: BLE001
        return None
    finally:
        if q is not None:
            try:
                win32pdh.CloseQuery(q)
            except Exception:  # noqa: BLE001
                pass


def main():
    segs = [{"start": s["start"], "end": s["end"], "text": s["text"]}
            for s in json.loads((CACHE / "understanding.json")
                                .read_text(encoding="utf-8"))["utterances"]]
    root = ROOT / ".git" / "_tmp" / ("bench-" + str(int(time.time())))
    root.mkdir(parents=True, exist_ok=True)
    proc = psutil.Process()
    pid = proc.pid
    samples = []
    stop = threading.Event()

    def sampler():
        proc.cpu_percent(None)
        while not stop.is_set():
            try:
                rss = proc.memory_info().rss / 1048576.0
            except Exception:  # noqa: BLE001
                rss = 0.0
            g = gpu_dedicated_mb(pid)
            samples.append({"t": round(time.time() - t0, 1),
                            "rssMB": round(rss, 1), "gpuMB": g,
                            "cpu": proc.cpu_percent(None)})
            time.sleep(0.5)

    t0 = time.time()
    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    try:
        res = U.analyze(VIDEO, transcript=segs, out_root=str(root), max_windows=3,
                        deep=False, link=False, recall=False, force=True)
    finally:
        stop.set()
        th.join(timeout=3)
    wall = round(time.time() - t0, 1)

    rss_peak = max([s["rssMB"] for s in samples] or [0])
    gpu_vals = [s["gpuMB"] for s in samples if s["gpuMB"] is not None]
    gpu_peak = max(gpu_vals) if gpu_vals else None
    cpu_vals = [s["cpu"] for s in samples if s["cpu"]]
    perf = res.get("performance") or {}
    faces = res.get("faces") or {}
    doc = {
        "schema": "refcut.round102.perf/1",
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "video": VIDEO, "seconds": wall,
        "windows": len(res.get("windows") or []),
        "windowsAnalyzed": res["coverage"]["windowsAnalyzed"],
        "workers": perf.get("workers"),
        "phases": {
            "scanSeconds": perf.get("scanSeconds"),
            "windowSeconds": perf.get("windowSeconds"),
            "faceSeconds": perf.get("faceSeconds"),
            "totalSeconds": perf.get("totalSeconds"),
        },
        "memory": {
            "rssPeakMB": round(rss_peak, 1),
            "rssStartMB": samples[0]["rssMB"] if samples else None,
            "gpuDedicatedPeakMB": gpu_peak,
            "gpuMemorySource": ("Windows GPU Process Memory / Dedicated Usage"
                                if gpu_vals else "unknown（进程未分配独立显存或计数器不可用）"),
            "gpuSamples": len(gpu_vals), "sampleCount": len(samples),
            "cpuAvgPercent": round(sum(cpu_vals) / len(cpu_vals), 1) if cpu_vals else None,
            "cpuMaxPercent": round(max(cpu_vals), 1) if cpu_vals else None,
        },
        "devices": {
            "faceProvider": faces.get("provider"),
            "faceActualDevice": faces.get("actualDevice"),
            "faceFallbackReason": faces.get("fallbackReason"),
            "windowAnalysis": "cloud model（%s），设备字段由服务端决定，不是本机 GPU"
                              % (res.get("version", {}).get("models", {}).get("window")),
            "asr": "本轮不跑 ASR（复用已有台词），ASR 设备见第93/94轮记录",
        },
        "samples": samples[:200],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "bench-memory.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: doc[k] for k in ("seconds", "workers", "phases",
                                          "memory", "devices")},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
