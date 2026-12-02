# -*- coding: utf-8 -*-
"""第103轮 · 60 分钟全链路并发压测（真实素材 / 真实模型）。

用法：
  python -X utf8 scripts/round103/bench_60min.py --workers 4
  python -X utf8 scripts/round103/bench_60min.py --workers 2
  python -X utf8 scripts/round103/bench_60min.py --workers 1   # 约 70 分钟

产物：docs/verification/round103/concurrency-<workers>-60min.json

要点：
  · 每次都用全新的 out_root + force=True，不复用旧窗口结果；
  · 采样 RSS / 进程独占显存 / CPU，显存读不到写 null（不当 0 或无穷大）；
  · 事件指纹（id + 起止 + 类型）一并落盘，供 workers 之间对比。
"""
import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import psutil  # noqa: E402

VIDEO = r"C:\RefCutTest\v60.mp4"
TRANS = r"C:\RefCutTest\v60.transcript.json"
OUT = ROOT / "docs" / "verification" / "round103"

try:
    import win32pdh
except Exception:  # noqa: BLE001
    win32pdh = None


def gpu_dedicated_mb(pid):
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
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--video", default=VIDEO)
    ap.add_argument("--transcript", default=TRANS)
    ap.add_argument("--max-windows", type=int, default=0)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()

    os.environ["REFCUT_UNDERSTAND_WORKERS"] = str(a.workers)
    from core import understanding as U  # noqa: E402  必须在设环境变量之后

    tr = json.loads(Path(a.transcript).read_text(encoding="utf-8"))
    segs = tr.get("segments") or []
    root = ROOT / ".git" / "_tmp" / ("r103-bench-w%d-%d" % (a.workers, int(time.time())))
    root.mkdir(parents=True, exist_ok=True)

    proc = psutil.Process()
    pid = proc.pid
    samples = []
    stop = threading.Event()
    t0 = time.time()

    def sampler():
        proc.cpu_percent(None)
        while not stop.is_set():
            try:
                rss = proc.memory_info().rss / 1048576.0
            except Exception:  # noqa: BLE001
                rss = 0.0
            samples.append({"t": round(time.time() - t0, 1),
                            "rssMB": round(rss, 1),
                            "gpuMB": gpu_dedicated_mb(pid),
                            "cpu": proc.cpu_percent(None)})
            time.sleep(1.0)

    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    err = ""
    res = {}
    try:
        res = U.analyze(a.video, transcript=segs, out_root=str(root),
                        force=True, max_windows=(a.max_windows or None),
                        on_event=lambda m: print("  · " + str(m)[:160], flush=True))
    except Exception as exc:  # noqa: BLE001
        import traceback
        err = "%s: %s" % (type(exc).__name__, exc)
        traceback.print_exc()
    finally:
        stop.set()
        th.join(timeout=5)
    wall = round(time.time() - t0, 1)

    perf = (res or {}).get("performance") or {}
    events = (res or {}).get("events") or []
    fp_rows = sorted([str(e.get("id")), round(float(e.get("start") or 0), 3),
                      round(float(e.get("end") or 0), 3), str(e.get("type") or "")]
                     for e in events)
    import hashlib
    fp = hashlib.sha256(json.dumps(fp_rows, ensure_ascii=False).encode()).hexdigest()[:16]
    rss_vals = [s["rssMB"] for s in samples]
    gpu_vals = [s["gpuMB"] for s in samples if s["gpuMB"] is not None]
    cpu_vals = [s["cpu"] for s in samples if s["cpu"]]
    doc = {
        "schema": "refcut.round103.concurrency/1",
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        "video": a.video, "transcript": a.transcript,
        "workers": a.workers,
        "wallSeconds": wall,
        "error": err,
        "windows": len((res or {}).get("windows") or []),
        "coverage": (res or {}).get("coverage"),
        "events": len(events),
        "eventFingerprint": fp,
        "eventIds": [e.get("id") for e in events][:240],
        "phases": {
            "scanSeconds": perf.get("scanSeconds"),
            "windowSeconds": perf.get("windowSeconds"),
            "windowCount": perf.get("windowCount"),
            "faceSeconds": perf.get("faceSeconds"),
            "totalSeconds": perf.get("totalSeconds"),
        },
        "memory": {
            "rssStartMB": rss_vals[0] if rss_vals else None,
            "rssPeakMB": round(max(rss_vals), 1) if rss_vals else None,
            "rssEndMB": rss_vals[-1] if rss_vals else None,
            "gpuDedicatedPeakMB": max(gpu_vals) if gpu_vals else None,
            "gpuMemorySource": ("Windows GPU Process Memory / Dedicated Usage"
                                if gpu_vals else "unknown（计数器未取到，按保守预算处理）"),
            "gpuSamples": len(gpu_vals), "sampleCount": len(samples),
            "cpuAvgPercent": round(sum(cpu_vals) / len(cpu_vals), 1) if cpu_vals else None,
            "cpuPeakPercent": round(max(cpu_vals), 1) if cpu_vals else None,
        },
        "devices": {
            "windowAnalysis": "cloud model %s（服务端执行，非本机 GPU）"
                              % (((res or {}).get("version") or {}).get("models") or {})
                              .get("window"),
            "face": {"provider": ((res or {}).get("faces") or {}).get("provider"),
                     "actualDevice": ((res or {}).get("faces") or {}).get("actualDevice"),
                     "fallbackReason": ((res or {}).get("faces") or {}).get("fallbackReason")},
            "asr": "本轮复用已有台词（v60.transcript.json），不重复跑 ASR；"
                   "ASR 设备与耗时见第94–97轮记录",
        },
        "samples": samples[:4000],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    name = a.tag or ("concurrency-%d-60min" % a.workers)
    (OUT / (name + ".json")).write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: doc[k] for k in
                      ("workers", "wallSeconds", "events", "eventFingerprint",
                       "phases", "memory", "error")},
                     ensure_ascii=False, indent=1))
    return 0 if not err else 1


if __name__ == "__main__":
    sys.exit(main())
