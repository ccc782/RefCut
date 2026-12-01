#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GPU 设备管理 · 任务记录 · 编解码决策（GPU FIRST 底座）
======================================================

三件事，一个文件：

    1. 探测：GPU 型号、显存、CUDA / DirectML、ffmpeg 的 hwaccel 与硬件编码器。
       只看"编译进去了"不算数，每个硬件编码器都真跑一次 0.3 秒编码，
       跑通才登记可用。
    2. 决策：导出用哪个编码器、抽帧要不要上硬件解码。
       不做"无条件 GPU"：解码在同一台机器上可能更慢，这里按真实文件
       做一次 3 秒微基准，谁快用谁，慢的一方连同数字写进记录。
    3. 记录：每个计算任务一行 JSONL，字段固定
       taskName / requestedDevice / actualDevice / gpuName /
       gpuMemoryUsed / executionTime / fallbackReason

环境变量
--------
    REFCUT_GPU=0            全部走 CPU，记录 fallbackReason="REFCUT_GPU=0"
    REFCUT_ENCODER=<codec>  强制编码器：h264_amf / h264_nvenc / h264_qsv / libx264
    REFCUT_DECODE=cpu|auto  强制解码路径（默认按微基准自动选）
    REFCUT_GPU_LOG=<path>   换任务记录文件
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine  # noqa: E402

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_BASE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".refcut") / "RefCut"
CACHE_DIR = _BASE / "cache"
LOG_DIR = _BASE / "logs"
CACHE_FILE = CACHE_DIR / "gpu.json"
LOG_FILE = Path(os.environ.get("REFCUT_GPU_LOG") or LOG_DIR / "gpu-tasks.jsonl")

_LOCK = threading.Lock()
_MEM: dict = {}
_TASKS: list = []


# ---------------------------------------------------------------- 小工具

def _run(args, timeout=20):
    try:
        return subprocess.run(args, capture_output=True, timeout=timeout,
                              creationflags=CREATE_NO_WINDOW)
    except Exception:
        return None


def _text(raw):
    return (raw or b"").decode("utf-8", "replace")


def _cache_read():
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _cache_write(data):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                              encoding="utf-8")
    except Exception:
        pass


def disabled():
    return str(os.environ.get("REFCUT_GPU", "1")).strip().lower() in (
        "0", "off", "false", "no", "cpu")


# ---------------------------------------------------------------- 设备探测

_WMI_PS = (
    "Get-CimInstance Win32_VideoController | "
    "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress"
)


def _windows_gpus():
    if sys.platform != "win32":
        return []
    res = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _WMI_PS], 25)
    if not res or res.returncode != 0:
        return []
    try:
        data = json.loads((res.stdout or b"").decode("utf-8", "replace") or "[]")
    except Exception:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for item in data:
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        ram = item.get("AdapterRAM")
        try:
            ram = int(ram) if ram else 0
        except Exception:
            ram = 0
        out.append({"name": name, "vramBytes": ram,
                    "driver": str(item.get("DriverVersion") or "")})
    return out


def _nvidia():
    if disabled():
        return {"available": False, "reason": "REFCUT_GPU=0"}
    res = _run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used",
                "--format=csv,noheader,nounits"], 10)
    if not res or res.returncode != 0:
        return {"available": False, "reason": "nvidia-smi 不可用"}
    rows = []
    for line in _text(res.stdout).splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            try:
                rows.append({"name": parts[0], "totalMB": int(float(parts[1])),
                             "usedMB": int(float(parts[2]))})
            except Exception:
                continue
    return {"available": bool(rows), "gpus": rows} if rows else {
        "available": False, "reason": "nvidia-smi 无输出"}


def _cuda_backends():
    out = {}
    if disabled():
        return {"disabled": True}
    try:
        import torch  # noqa: F401
        out["torch"] = {
            "version": getattr(torch, "__version__", "?"),
            "cuda": bool(torch.cuda.is_available()),
            "devices": int(torch.cuda.device_count()) if torch.cuda.is_available() else 0,
            "names": [torch.cuda.get_device_name(i)
                      for i in range(torch.cuda.device_count())]
            if torch.cuda.is_available() else [],
        }
    except Exception as exc:
        out["torch"] = {"installed": False, "reason": str(exc)[:120]}
    try:
        import ctranslate2
        out["ctranslate2"] = {
            "version": getattr(ctranslate2, "__version__", "?"),
            "cudaDevices": int(ctranslate2.get_cuda_device_count()),
        }
    except Exception as exc:
        out["ctranslate2"] = {"installed": False, "reason": str(exc)[:120]}
    try:
        import onnxruntime
        out["onnxruntime"] = {
            "version": getattr(onnxruntime, "__version__", "?"),
            "providers": list(onnxruntime.get_available_providers()),
        }
    except Exception as exc:
        out["onnxruntime"] = {"installed": False, "reason": str(exc)[:120]}
    try:
        import cv2
        out["opencv"] = {
            "version": getattr(cv2, "__version__", "?"),
            "cudaDevices": int(cv2.cuda.getCudaEnabledDeviceCount()),
        }
    except Exception as exc:
        out["opencv"] = {"installed": False, "reason": str(exc)[:120]}
    return out


# ffmpeg 编译进去的编码器 ≠ 这台机器能用。每个都真编 0.3 秒。
_ENCODER_ARGS = {
    "h264_nvenc": ["-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"],
    "hevc_nvenc": ["-preset", "p4", "-rc", "vbr", "-cq", "25", "-b:v", "0"],
    "h264_amf": ["-quality", "speed", "-rc", "cqp", "-qp_i", "23",
                 "-qp_p", "23", "-qp_b", "23"],
    "hevc_amf": ["-quality", "speed", "-rc", "cqp", "-qp_i", "25",
                 "-qp_p", "25", "-qp_b", "25"],
    "h264_qsv": ["-preset", "veryfast", "-global_quality", "23"],
    "hevc_qsv": ["-preset", "veryfast", "-global_quality", "25"],
    "h264_videotoolbox": ["-b:v", "4M"],
}


def _ffmpeg_caps(refresh=False):
    if _MEM.get("caps") and not refresh:
        return _MEM["caps"]
    caps = {"path": engine.FFMPEG, "hwaccels": [], "encoders": [],
            "error": ""}
    v = _run([engine.FFMPEG, "-hide_banner", "-hwaccels"], 20)
    if v and v.returncode == 0:
        caps["hwaccels"] = [x.strip() for x in _text(v.stdout).splitlines()[1:]
                            if x.strip()]
    else:
        caps["error"] = _text(getattr(v, "stderr", b""))[-200:]
    e = _run([engine.FFMPEG, "-hide_banner", "-encoders"], 20)
    if e and e.returncode == 0:
        caps["encoders"] = re.findall(r"^\s*[VAS][A-Z.]{5}\s+(\S+)",
                                      _text(e.stdout), re.M)
    _MEM["caps"] = caps
    return caps


def _test_encoder(codec, refresh=False):
    key = "enc:" + codec
    if key in _MEM and not refresh:
        return _MEM[key]
    cached = _cache_read().get("encoders", {}).get(codec) or {}
    ts = float(cached.get("ts") or 0)
    if cached and not refresh and time.time() - ts < 7 * 86400:
        _MEM[key] = cached
        return cached

    caps = _ffmpeg_caps()
    result = {"codec": codec, "ok": False, "reason": "", "ts": time.time()}
    if disabled():
        result["reason"] = "REFCUT_GPU=0"
    elif codec not in caps["encoders"]:
        result["reason"] = "ffmpeg 未编译该编码器"
    else:
        args = _ENCODER_ARGS.get(codec)
        if args is None:
            result["reason"] = "没有该编码器的测试参数"
        else:
            cmd = [engine.FFMPEG, "-v", "error", "-f", "lavfi",
                   "-i", "testsrc2=size=320x180:rate=30:duration=0.3",
                   "-c:v", codec] + args + ["-f", "null", "-"]
            t0 = time.perf_counter()
            p = _run(cmd, 40)
            result["testSeconds"] = round(time.perf_counter() - t0, 3)
            if p is not None and p.returncode == 0:
                result["ok"] = True
            else:
                result["reason"] = _text(getattr(p, "stderr", b""))[-200:] or "编码测试失败"
    data = _cache_read()
    data.setdefault("encoders", {})[codec] = result
    _cache_write(data)
    _MEM[key] = result
    return result


def detect(refresh=False):
    """整机 GPU 状况。第一次约 1~2 秒，之后走进程内缓存。"""
    if _MEM.get("detect") and not refresh:
        return _MEM["detect"]
    caps = _ffmpeg_caps(refresh)
    gpus = _windows_gpus()
    nv = _nvidia()
    if nv.get("available"):
        for g in nv.get("gpus", []):
            if not any(g["name"] == x["name"] for x in gpus):
                gpus.append({"name": g["name"],
                             "vramBytes": g["totalMB"] * 1024 * 1024})
    names = " ".join(g["name"].lower() for g in gpus)
    vendor = ("nvidia" if ("nvidia" in names or "geforce" in names or "rtx" in names)
              else "amd" if ("amd" in names or "radeon" in names)
              else "intel" if "intel" in names else "unknown")

    encoders = {}
    order = (["h264_nvenc"] if vendor == "nvidia" else
             ["h264_amf"] if vendor == "amd" else
             ["h264_qsv"] if vendor == "intel" else [])
    order += ["h264_nvenc", "h264_amf", "h264_qsv", "h264_videotoolbox"]
    for codec in dict.fromkeys(order):
        if codec in caps["encoders"]:
            encoders[codec] = _test_encoder(codec, refresh)

    info = {
        "enabled": not disabled(),
        "vendor": vendor,
        "gpus": gpus,
        "nvidia": nv,
        "cuda": _cuda_backends(),
        "ffmpeg": {
            "path": caps["path"],
            "hwaccels": caps["hwaccels"],
            "hardwareEncoders": encoders,
            "probeError": caps["error"],
        },
    }
    _MEM["detect"] = info
    return info


def preferred_hwaccel():
    """Windows 上 d3d11va 最稳；Linux 用 vaapi；macOS 用 videotoolbox。"""
    if disabled():
        return ""
    have = _ffmpeg_caps()["hwaccels"]
    for name in ("d3d11va", "cuda", "vaapi", "videotoolbox", "dxva2"):
        if name in have:
            return name
    return ""


def gpu_name():
    """挑一块真显卡报名字；虚拟显示器 / 远程桌面适配器不算。"""
    info = detect()
    skip = ("virtual", "gameviewer", "remote", "basic display", "idd",
            "parsec", "spacedesk", "oray")
    for g in info["gpus"]:
        low = g["name"].lower()
        if not any(k in low for k in skip):
            return g["name"]
    return info["gpus"][0]["name"] if info["gpus"] else ""


def gpu_memory_used_mb():
    """当前进程的显存占用。

    NVIDIA 有 nvidia-smi 的全局口径；AMD 只能用 Windows 性能计数器读
    “本进程专用占用”。读不到就 -1，绝不用 0 冒充。
    """
    nv = detect().get("nvidia") or {}
    if nv.get("available") and nv.get("gpus"):
        return int(nv["gpus"][0].get("usedMB") or 0)
    return process_memory_mb()


def vram():
    """显存全景：全局 / 本进程 / 后端报告，三者分开。

    AMD 没有 nvidia-smi 那样的“全局已用/空闲”接口，state 必须是
    unknown，而不是“无限可用”。
    """
    nv = detect().get("nvidia") or {}
    proc = process_memory_mb()
    total = _gpu_total_mb()
    if nv.get("available") and nv.get("gpus"):
        g = nv["gpus"][0]
        t = int(g.get("totalMB") or 0)
        used = int(g.get("usedMB") or 0)
        return {"known": True, "state": "known", "gpu": g.get("name"),
                "totalMB": t, "usedMB": used, "freeMB": max(0, t - used),
                "processMB": proc, "source": "nvidia-smi",
                "reason": ""}
    return {"known": False, "state": "unknown", "gpu": gpu_name(),
            "totalMB": total, "usedMB": -1, "freeMB": -1,
            "processMB": proc,
            "source": "process-counter" if proc >= 0 else "unreadable",
            "reason": "AMD/Intel 无全局已用显存接口；"
                      "只能读进程专用占用（gpuMemorySource=process）"}


def vram_plan(need_mb, task="", budget_mb=None):
    """跑一个模型前的显存决策：known / low / unknown。

    unknown 不等于安全：仍然要进 heavy 队列串行执行，并且只允许
    单模型驻留；调用方必须记录 vramUnknown=True。
    """
    need = int(need_mb or 0)
    v = vram()
    plan = {"needMB": need, "task": str(task), "vram": v}
    if v["known"]:
        if v["freeMB"] < need:
            plan.update({"ok": False, "state": "low",
                         "reason": f"显存不足：需要 {need}MB，空闲 {v['freeMB']}MB"})
        else:
            plan.update({"ok": True, "state": "known", "reason": ""})
        return plan
    total = int(v.get("totalMB") or 0)
    budget = int(budget_mb or 0)
    if budget and total > 0 and need > budget:
        plan.update({"ok": False, "state": "over-budget",
                     "reason": f"单模型预算 {budget}MB < 需要 {need}MB（显存不可读）"})
        return plan
    plan.update({"ok": True, "state": "unknown",
                 "reason": "显存不可读，按单模型串行 + 进程占用监控执行"})
    return plan


def has_vram(need_mb):
    """兼容旧调用：够了返回 True；读不到时返回 True 但带上 unknown 原因。"""
    p = vram_plan(need_mb)
    return bool(p["ok"]), (p.get("reason") or "")


# 4GB 卡上只允许一个“大模型”同时驻留。YuNet / AMF 体积小，不进这个锁。
_HEAVY_LOCK = threading.Lock()
_HEAVY = {"active": "", "since": 0.0, "waited": 0.0, "peakMB": 0}


@contextmanager
def heavy_slot(task, need_mb=0, budget_mb=None, timeout=None):
    """大模型互斥槽。等待原因、等待时长、峰值显存都写任务记录。"""
    t0 = time.perf_counter()
    acquired = _HEAVY_LOCK.acquire(timeout=timeout) if timeout else _HEAVY_LOCK.acquire()
    waited = time.perf_counter() - t0
    if not acquired:
        record("gpu.heavy_slot", "auto", "cpu", waited,
               f"等待 {task} 超时，未执行", heavyTask=task)
        raise TimeoutError(f"等待 GPU 大模型槽超时：{task}")
    plan = vram_plan(need_mb, task, budget_mb)
    before = vram()
    _HEAVY.update({"active": task, "since": time.time(), "waited": waited,
                   "peakMB": before.get("processMB") or 0})
    if waited > 0.5:
        record("gpu.queue_wait", "auto", "cpu", waited,
               f"等待大模型槽：{task}", heavyTask=task)
    try:
        yield plan
    finally:
        after = vram()
        peak = max(int(_HEAVY.get("peakMB") or 0),
                   int(after.get("processMB") or 0))
        record("gpu.heavy_slot", "auto",
               "gpu" if plan.get("state") != "low" else "cpu",
               time.perf_counter() - t0,
               plan.get("reason") or "",
               vram_mb=(peak if peak > 0 else None),
               vram_source=("process" if peak > 0 else None),
               heavyTask=task,
               vramBefore=before.get("processMB"),
               vramAfter=after.get("processMB"),
               vramPeak=peak, vramState=plan.get("state"),
               vramUnknown=plan.get("state") == "unknown")
        _HEAVY.update({"active": "", "since": 0.0, "waited": 0.0, "peakMB": 0})
        _HEAVY_LOCK.release()


def heavy_peak(pid=None):
    """采样一次进程显存，更新 heavy 槽的峰值。"""
    mb = process_memory_mb(pid)
    if mb >= 0:
        _HEAVY["peakMB"] = max(int(_HEAVY.get("peakMB") or 0), int(mb))
    return mb


def note_heavy_peak(mb):
    """子进程自己报的显存峰值（Whisper 的 CLI 读不到时由采样线程给）。"""
    try:
        mb = int(mb or 0)
    except Exception:
        return
    if mb > 0:
        _HEAVY["peakMB"] = max(int(_HEAVY.get("peakMB") or 0), mb)


# ---------------------------------------------------------------- 任务记录

def record(task_name, requested="auto", actual="cpu", execution=0.0,
           fallback="", vram_mb=None, vram_source=None, **extra):
    """写一行任务记录。失败不影响主流程。"""
    if vram_mb is None:
        v = vram()
        if v.get("known"):
            used, source = int(v.get("usedMB") or 0), "nvidia-smi"
        elif (v.get("processMB") or -1) >= 0:
            used, source = int(v["processMB"]), "process"
        else:
            used, source = -1, "unreadable"
    else:
        used, source = int(vram_mb), vram_source or "backend"
    row = {
        "ts": round(time.time(), 3),
        "taskName": str(task_name),
        "requestedDevice": str(requested),
        "actualDevice": str(actual),
        "gpuName": gpu_name(),
        "gpuMemoryUsed": used,
        "gpuMemorySource": source,
        "gpuMemoryTotal": _gpu_total_mb(),
        "executionTime": round(float(execution), 3),
        "fallbackReason": str(fallback or ""),
    }
    row.update(extra)
    with _LOCK:
        _TASKS.append(row)
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > 8 * 1024 * 1024:
                LOG_FILE.replace(LOG_FILE.with_suffix(".1.jsonl"))
            with LOG_FILE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass
    return row


def _gpu_total_mb():
    for g in detect().get("gpus") or []:
        if int(g.get("vramBytes") or 0) > 0 and "virtual" not in g["name"].lower():
            return int(g["vramBytes"] // (1024 * 1024))
    return -1


_PS_VRAM = (
    "$p=%d;"
    "try { $s=(Get-Counter '\\GPU Process Memory(*)\\Dedicated Usage' "
    "-ErrorAction Stop).CounterSamples | "
    "Where-Object { $_.InstanceName -like ('*pid_' + $p + '_*') } | "
    "Measure-Object -Property CookedValue -Sum; "
    "[math]::Round($s.Sum/1MB,1) } catch { -1 }"
)


def process_memory_mb(pid=None):
    """本进程（或指定进程）的专用显存占用，单位 MB。

    AMD 没有 nvidia-smi 那样的全局接口，但 Windows 性能计数器按 pid
    给出了每个进程的 Dedicated Usage，这是 AMD 机器上唯一能拿到
    "这个模型到底吃了多少显存"的口径。读不到返回 -1，不猜。
    """
    if sys.platform != "win32":
        return -1
    pid = int(pid or os.getpid())
    res = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                _PS_VRAM % pid], 20)
    if not res or res.returncode != 0:
        return -1
    try:
        value = float(_text(res.stdout).strip().replace(",", "."))
    except Exception:
        return -1
    return int(round(value)) if value >= 0 else -1


def pid_alive(pid):
    try:
        import psutil
        return bool(psutil.pid_exists(int(pid)))
    except Exception:
        if sys.platform == "win32":
            r = _run(["tasklist", "/FI", f"PID eq {int(pid)}", "/NH"], 10)
            return bool(r and str(int(pid)) in _text(r.stdout))
        try:
            os.kill(int(pid), 0)
            return True
        except Exception:
            return False


def process_tree_kill(pid, timeout=8.0):
    """结束一个子进程及其整棵进程树，并确认真的没了。

    whisper 的 main.exe 会带子进程；只 terminate 父进程会留下占着显存的
    孤儿。AMD 上没有 nvidia-smi 可以清理，必须自己收干净。
    """
    pid = int(pid or 0)
    if pid <= 0:
        return {"ok": True, "killed": False, "reason": "无 pid"}
    t0 = time.perf_counter()
    if sys.platform == "win32":
        _run(["taskkill", "/PID", str(pid), "/T", "/F"], 20)
    else:
        try:
            os.kill(pid, 15)
        except Exception:
            pass
    deadline = time.time() + float(timeout)
    while time.time() < deadline:
        if not pid_alive(pid):
            return {"ok": True, "killed": True,
                    "seconds": round(time.perf_counter() - t0, 3)}
        time.sleep(0.2)
    if sys.platform == "win32":
        _run(["taskkill", "/PID", str(pid), "/T", "/F"], 20)
    try:
        os.kill(pid, 9)
    except Exception:
        pass
    alive = pid_alive(pid)
    return {"ok": not alive, "killed": True, "aliveAfter": alive,
            "seconds": round(time.perf_counter() - t0, 3)}


def recent_tasks(limit=200):
    with _LOCK:
        return list(_TASKS[-limit:])


def _shutdown():
    # 任务行已经逐条落盘，这里只把内存里的尾巴再兜一次，防止写日志失败时丢证据。
    with _LOCK:
        tail = list(_TASKS[-50:])
    if not tail:
        return
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 3),
                                 "type": "session-end",
                                 "tasks": len(tail)}, ensure_ascii=False) + "\n")
    except Exception:
        pass


atexit.register(_shutdown)


# ---------------------------------------------------------------- 解码决策

def _file_key(path):
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return ""
    raw = f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}|{engine.FFMPEG}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _bench_once(path, seconds, hw):
    """取文件中间一段做计时；返回秒数或 None。"""
    try:
        info = engine.probe(path)
    except Exception:
        return None
    dur = float(info.get("duration") or 0)
    if dur <= 0.5:
        return None
    start = max(0.0, dur / 2.0)
    span = min(float(seconds), max(0.5, dur - start))
    pre = ["-hwaccel", hw] if hw else []
    cmd = [engine.FFMPEG, "-v", "error", "-ss", f"{start:.3f}", "-t", f"{span:.3f}"] \
        + pre + ["-i", str(path), "-an", "-f", "null", "-"]
    t0 = time.perf_counter()
    p = _run(cmd, 120)
    dt = time.perf_counter() - t0
    if p is None or p.returncode != 0:
        return None
    return dt


def decode_decision(path, kind="stream"):
    """kind=stream（连续解码）或 seek（定点取帧）。返回 {mode, hwaccel, reason}。"""
    mode = str(os.environ.get("REFCUT_DECODE", "auto")).strip().lower()
    hw = preferred_hwaccel()
    if mode == "cpu":
        return {"mode": "cpu", "hwaccel": "", "reason": "REFCUT_DECODE=cpu",
                "cpuSeconds": None, "hwSeconds": None}
    if disabled() or not hw:
        return {"mode": "cpu", "hwaccel": "",
                "reason": "REFCUT_GPU=0" if disabled() else "ffmpeg 没有可用 hwaccel",
                "cpuSeconds": None, "hwSeconds": None}

    key = _file_key(path)
    if not key:
        return {"mode": "cpu", "hwaccel": "", "reason": "文件不可读",
                "cpuSeconds": None, "hwSeconds": None}
    cache_name = f"{key}:{kind}:{hw}"
    cached = (_cache_read().get("decode") or {}).get(cache_name)
    if cached:
        return cached

    span = 3.0 if kind == "stream" else 1.0
    cpu = _bench_once(path, span, "")
    hwd = _bench_once(path, span, hw)
    if cpu is None or hwd is None:
        decision = {"mode": "cpu", "hwaccel": "", "cpuSeconds": cpu,
                    "hwSeconds": hwd,
                    "reason": "微基准跑不起来，保底 CPU"}
    else:
        use_hw = hwd < cpu * 0.95
        decision = {
            "mode": "hw" if use_hw else "cpu",
            "hwaccel": hw if use_hw else "",
            "cpuSeconds": round(cpu, 3),
            "hwSeconds": round(hwd, 3),
            "reason": "" if use_hw else
                      f"硬件解码更慢（{hwd:.2f}s vs CPU {cpu:.2f}s），按实测走 CPU",
        }
    data = _cache_read()
    data.setdefault("decode", {})[cache_name] = decision
    _cache_write(data)
    return decision


def decode_args(path, kind="stream"):
    d = decode_decision(path, kind)
    return ["-hwaccel", d["hwaccel"]] if d["mode"] == "hw" else []


def run_ffmpeg(build, path=None, kind="stream", task="ffmpeg", timeout=None,
               requested=None):
    """执行一条 ffmpeg 命令，解码按实测选择，失败自动退回 CPU。

    build(prefix) -> 完整参数表；prefix 要插在 -i 前面。
    """
    decision = decode_decision(path, kind) if path else {
        "mode": "cpu", "hwaccel": "", "reason": "无输入文件"}
    prefix = ["-hwaccel", decision["hwaccel"]] if decision["mode"] == "hw" else []
    req = requested or "auto"
    t0 = time.perf_counter()
    res = engine.run(build(prefix), timeout=timeout)
    dt = time.perf_counter() - t0
    fallback = decision.get("reason") or ""
    actual = f"gpu:{decision['hwaccel']}" if prefix else "cpu"
    if prefix and res.returncode != 0:
        fallback = ("硬件解码执行失败，已退回 CPU：" +
                    _text(getattr(res, "stderr", b""))[-180:])
        _MEM["hw_broken"] = decision["hwaccel"]
        t0 = time.perf_counter()
        res = engine.run(build([]), timeout=timeout)
        dt = time.perf_counter() - t0
        actual = "cpu"
    record(task, req, actual, dt, fallback,
           decodeMode=decision["mode"],
           cpuSeconds=decision.get("cpuSeconds"),
           hwSeconds=decision.get("hwSeconds"))
    return res


# ---------------------------------------------------------------- 编码决策

def _preset_bucket(preset):
    p = str(preset or "").lower()
    if p in ("ultrafast", "superfast", "veryfast", "faster", "fast"):
        return "speed"
    if p in ("medium", "slow"):
        return "balanced"
    return "quality"


def available_video_encoders():
    info = detect()
    return [k for k, v in (info["ffmpeg"]["hardwareEncoders"] or {}).items()
            if v.get("ok")]


def pick_video_encoder(quality="high", purpose="export"):
    """返回 (codec, 说明)。policy 是显式规则，不是"随缘"。"""
    forced = str(os.environ.get("REFCUT_ENCODER", "")).strip()
    if forced:
        return forced, "REFCUT_ENCODER 指定"
    if disabled():
        return "libx264", "REFCUT_GPU=0"
    ok = available_video_encoders()
    if not ok:
        info = detect()
        tested = info["ffmpeg"]["hardwareEncoders"]
        reason = "; ".join(f"{k}: {v.get('reason')}" for k, v in tested.items()) \
            or "没有可用的硬件编码器"
        return "libx264", reason
    first = ok[0]
    if purpose == "proxy":
        return first, "代理片追求速度"
    if str(quality).lower() == "original":
        # 实测 1080p：x264 crf20 VMAF 97.23 @8.3MB；AMF qp20 VMAF 97.48 @14.2MB。
        # 同画质硬件编码多花约 40% 码率。"原画质"档质量优先，保持软编。
        return "libx264", "原画质档质量优先；同质量硬件编码码率高约 40%"
    return first, "GPU 优先（实测编码速度约 3 倍）"


def video_encode_args(crf=20, preset="medium", quality="high",
                      purpose="export"):
    """返回 (参数表, codec, 说明)。参数表含 -c:v。"""
    codec, why = pick_video_encoder(quality, purpose)
    crf = int(round(float(crf)))
    if codec == "libx264":
        return (["-c:v", "libx264", "-crf", str(crf), "-preset", str(preset)],
                codec, why)
    if codec.endswith("_nvenc"):
        p = {"speed": "p2", "balanced": "p4", "quality": "p6"}[_preset_bucket(preset)]
        return (["-c:v", codec, "-preset", p, "-tune", "hq",
                 "-rc", "vbr", "-cq", str(crf), "-b:v", "0"], codec, why)
    if codec.endswith("_amf"):
        q = {"speed": "speed", "balanced": "balanced",
             "quality": "quality"}[_preset_bucket(preset)]
        qp = max(0, min(51, crf))
        return (["-c:v", codec, "-quality", q, "-rc", "cqp",
                 "-qp_i", str(qp), "-qp_p", str(qp), "-qp_b", str(qp)],
                codec, why)
    if codec.endswith("_qsv"):
        return (["-c:v", codec, "-preset", str(preset),
                 "-global_quality", str(crf)], codec, why)
    if codec == "h264_videotoolbox":
        return (["-c:v", codec, "-q:v", str(max(1, 100 - crf))], codec, why)
    return (["-c:v", "libx264", "-crf", str(crf), "-preset", str(preset)],
            "libx264", why)


def record_encode(codec, seconds, out_path, why="", task="encode",
                  requested=None):
    try:
        size = Path(out_path).stat().st_size
    except OSError:
        size = 0
    req = requested or codec
    return record(task, "gpu" if req != "libx264" else "cpu",
                  f"gpu:{codec}" if codec != "libx264" else "cpu:libx264",
                  seconds, why, codec=codec, requestedCodec=req,
                  outputBytes=size)


# ---------------------------------------------------------------- ASR / 视觉

def asr_device():
    """faster-whisper 用哪套后端。ctranslate2 自己报 CUDA 数量才算数。"""
    if disabled():
        return {"device": "cpu", "computeType": "int8", "reason": "REFCUT_GPU=0"}
    ct2 = (detect().get("cuda") or {}).get("ctranslate2") or {}
    n = int(ct2.get("cudaDevices") or 0)
    if n > 0:
        return {"device": "cuda", "computeType": "float16",
                "reason": "", "devices": n}
    return {"device": "cpu", "computeType": "int8",
            "reason": "ctranslate2 未检测到 CUDA 设备（" +
                      str(ct2.get("version") or "未安装") + "）"}


def onnx_providers():
    """sherpa-onnx 能用的执行后端；DirectML 在 AMD 机器上是唯一 GPU 路。"""
    ort = (detect().get("cuda") or {}).get("onnxruntime") or {}
    have = ort.get("providers") or []
    for p in ("CUDAExecutionProvider", "DmlExecutionProvider"):
        if p in have:
            return [p, "CPUExecutionProvider"], ""
    return ["CPUExecutionProvider"], "onnxruntime 只有 CPU provider：" + \
        (",".join(have) or "未安装")


def _ort_module():
    try:
        import onnxruntime as ort  # noqa: F401
        return ort
    except Exception:
        return None


_PROVIDER_NAMES = {
    "dml": "DmlExecutionProvider",
    "directml": "DmlExecutionProvider",
    "cuda": "CUDAExecutionProvider",
    "cpu": "CPUExecutionProvider",
}


def onnx_available(prefer="dml"):
    """这个 prefer 在本机能不能真的建会话（不是只看装了没有）。"""
    ort = _ort_module()
    if ort is None:
        return False, "onnxruntime 未安装"
    want = _PROVIDER_NAMES.get(str(prefer).lower(), "DmlExecutionProvider")
    have = list(ort.get_available_providers())
    if want not in have:
        return False, f"onnxruntime {ort.__version__} 没有 {want}（现有：" + \
            ",".join(have) + "）"
    return True, ""


def make_onnx_session(model_path, prefer="dml", task="onnx.load",
                      sess_options=None):
    """创建 ONNX 会话，DirectML 优先，失败明确降级并记录。

    返回 dict：session / requested / actual / fallback / providers
    actual 是"会话注册的首选 provider"，不是"每个算子都在 GPU 上"。
    真实的 GPU 活动由调用方的基准脚本用 GPU 计数器复核。
    """
    ort = _ort_module()
    if ort is None:
        raise RuntimeError("onnxruntime 未安装")
    prefer = str(prefer or "dml").lower()
    requested = "gpu:" + ("dml" if prefer in ("dml", "directml", "gpu", "auto")
                          else prefer)
    have = list(ort.get_available_providers())
    want = _PROVIDER_NAMES.get(prefer)
    if prefer in ("gpu", "auto"):
        want = ("DmlExecutionProvider" if "DmlExecutionProvider" in have else
                "CUDAExecutionProvider" if "CUDAExecutionProvider" in have else
                "CPUExecutionProvider")
    if want not in have:
        want = "CPUExecutionProvider"
    providers = [want] + (["CPUExecutionProvider"] if want != "CPUExecutionProvider"
                          else [])
    so = sess_options or ort.SessionOptions()
    try:
        so.log_severity_level = 3
    except Exception:
        pass
    t0 = time.perf_counter()
    fallback = ""
    try:
        session = ort.InferenceSession(str(model_path), so, providers=providers)
    except Exception as exc:
        if want == "CPUExecutionProvider":
            raise
        fallback = f"{want} 建立会话失败，已退回 CPU：{exc}"[:400]
        session = ort.InferenceSession(str(model_path), so,
                                       providers=["CPUExecutionProvider"])
        want = "CPUExecutionProvider"
    actual = ("gpu:dml" if want == "DmlExecutionProvider" else
              "gpu:cuda" if want == "CUDAExecutionProvider" else "cpu")
    if actual == "cpu" and not fallback:
        fallback = "没有可用的 GPU provider，按 CPU 执行"
    record(task, requested, actual, time.perf_counter() - t0, fallback,
           model=Path(model_path).name, providers=list(session.get_providers()))
    return {"session": session, "requested": requested, "actual": actual,
            "fallback": fallback, "providers": list(session.get_providers())}


def opencv_cuda():
    ocv = (detect().get("cuda") or {}).get("opencv") or {}
    n = int(ocv.get("cudaDevices") or 0)
    return {"available": n > 0, "devices": n,
            "reason": "" if n > 0 else
            f"OpenCV {ocv.get('version') or '?'} 无 CUDA 设备"}


# ---------------------------------------------------------------- 状态面板

def status():
    info = detect()
    enc_ok = {k: bool(v.get("ok")) for k, v in
              (info["ffmpeg"]["hardwareEncoders"] or {}).items()}
    codec, why = pick_video_encoder("high")
    asr = asr_device()
    providers, ort_reason = onnx_providers()
    ocv = opencv_cuda()
    return {
        "enabled": info["enabled"],
        "vendor": info["vendor"],
        "gpus": info["gpus"],
        "cuda": info["cuda"],
        "vram": vram(),
        "ffmpeg": {
            "path": info["ffmpeg"]["path"],
            "hwaccels": info["ffmpeg"]["hwaccels"],
            "hardwareEncoders": enc_ok,
            "encoderReasons": {k: v.get("reason") for k, v in
                               (info["ffmpeg"]["hardwareEncoders"] or {}).items()},
        },
        "policy": {
            "videoEncoder": codec,
            "videoEncoderReason": why,
            "decode": "按每个文件做 3 秒 CPU/硬件微基准，自动选快的一方",
            "asr": asr,
            "onnxProviders": providers,
            "onnxReason": ort_reason,
            "opencv": ocv,
        },
        "logFile": str(LOG_FILE),
        "taskCount": len(_TASKS),
    }


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="RefCut GPU 状态")
    parser.add_argument("--refresh", action="store_true", help="重新探测编码器")
    parser.add_argument("--decode", metavar="FILE", help="对文件做解码微基准")
    args = parser.parse_args(argv)
    if args.refresh:
        detect(refresh=True)
    data = status()
    if args.decode:
        data["decodeDecision"] = decode_decision(args.decode, "stream")
        data["decodeSeek"] = decode_decision(args.decode, "seek")
    print(json.dumps(data, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
