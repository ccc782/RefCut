#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Whisper · AMD GPU 转录
======================

为什么不是 faster-whisper：
    faster-whisper 走 CTranslate2，只认 CUDA。AMD 卡上它只能退 CPU，
    medium 模型在 6 核机器上慢到 4~5 倍实时，两小时素材没法用。

    这里用 Const-me/Whisper 的预编译 CLI（DirectCompute / DX12），
    同一份 ggml 权重直接跑在 Radeon 上。实测 RX 7650 GRE + medium：
    20 秒音频加载 0.86s、推理 2.5s，显存 1.46GB，中文准确度和
    SenseVoice 基本一致。

约定：
    - 只做转写，不替换现有 SenseVoice / faster-whisper；由 asr.py 按
      用户选择（whisper-gpu）或 REFCUT_ASR_GPU=1 调用。
    - 4GB 显存：medium 单独跑，不与其他大模型常驻；small 只作对照。
    - 任务记录里的 gpuMemoryUsed 用 CLI 自己报的 VRAM 数，不猜。

可执行文件：app/bin/whisper/main.exe（打包后）/ vendor/whisper-dml/cli/main.exe（开发）
模型：app/models/whisper/ggml-{small,medium}.bin
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
ROOT = APP_DIR.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine  # noqa: E402

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_EXE_CANDIDATES = (
    APP_DIR / "bin" / "whisper" / "main.exe",
    APP_DIR / "bin" / "whisper" / "main",
    # PyInstaller 把 datas 放到 _MEIPASS 根下，不在 app 子目录里
    APP_DIR.parent / "bin" / "whisper" / "main.exe",
    APP_DIR.parent / "bin" / "whisper" / "main",
    ROOT / "vendor" / "whisper-dml" / "cli" / "main.exe",
    ROOT / "vendor" / "whisper-dml" / "cli" / "main",
)

_MODEL_DIRS = (
    APP_DIR / "models" / "whisper",
    ROOT / "models" / "whisper",
    # 按需下载的 medium 落在用户目录（重装不丢）
    Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut" / "models" / "whisper",
)

_TS = re.compile(
    r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")

# 失败冷却：同模型短时间内反复拉起只会烧显存、拖慢整机。
_FAILS = {}
_FAIL_LOCK = threading.Lock()
COOLDOWN_SECONDS = 180


def note_failure(size, reason):
    with _FAIL_LOCK:
        _FAILS[str(size)] = {"ts": time.time(), "reason": str(reason)[:300]}


def recent_failure(size):
    with _FAIL_LOCK:
        row = _FAILS.get(str(size))
    if not row:
        return None
    age = time.time() - float(row.get("ts") or 0)
    if age > COOLDOWN_SECONDS:
        return None
    return {"age": round(age, 1), "reason": row.get("reason") or ""}


def clear_failure(size=None):
    with _FAIL_LOCK:
        if size is None:
            _FAILS.clear()
        else:
            _FAILS.pop(str(size), None)


def exe_path():
    env = os.environ.get("REFCUT_WHISPER_GPU_EXE")
    if env and Path(env).exists():
        return Path(env)
    for p in _EXE_CANDIDATES:
        if p.exists():
            return p
    return None


def model_path(size="medium"):
    env = os.environ.get("REFCUT_WHISPER_GPU_MODEL")
    if env and Path(env).exists():
        return Path(env)
    name = f"ggml-{size}.bin"
    for d in _MODEL_DIRS:
        p = d / name
        if p.exists() and p.stat().st_size > 1024 * 1024:
            return p
    return None


def models():
    out = []
    for d in _MODEL_DIRS:
        if not d.exists():
            continue
        for p in sorted(d.glob("ggml-*.bin")):
            if p.stat().st_size > 1024 * 1024:
                out.append({"name": p.stem.replace("ggml-", ""),
                            "path": str(p),
                            "bytes": p.stat().st_size})
    if not out:
        return out
    seen, uniq = set(), []
    for m in out:
        if m["name"] in seen:
            continue
        seen.add(m["name"])
        uniq.append(m)
    return uniq


def available(size="medium"):
    exe = exe_path()
    if exe is None:
        return False, "缺少 whisper GPU 可执行文件（app/bin/whisper/main.exe）"
    model = model_path(size)
    if model is None:
        return False, f"缺少模型 ggml-{size}.bin"
    try:
        import numpy  # noqa: F401
    except Exception as exc:
        return False, f"numpy 不可用：{exc}"
    return True, ""


def _ffmpeg():
    f = Path(engine.FFMPEG)
    return str(f) if f.exists() else "ffmpeg"


def _to_wav(src, dst):
    cmd = [_ffmpeg(), "-y", "-v", "error", "-i", str(src),
           "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le", str(dst)]
    p = subprocess.run(cmd, capture_output=True, timeout=7200,
                       creationflags=CREATE_NO_WINDOW)
    if p.returncode != 0 or not Path(dst).exists():
        raise RuntimeError("ffmpeg 转 16k 单声道失败：" +
                           (p.stderr or b"").decode("utf-8", "replace")[-300:])
    return Path(dst)


def _wav_seconds(path):
    try:
        with wave.open(str(path), "rb") as fh:
            return fh.getnframes() / float(fh.getframerate() or 16000)
    except Exception:
        return 0.0


def _parse_ts(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000.0


def _parse_srt(path):
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8-sig", "replace").replace("\r\n", "\n")
    segments = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [x.strip() for x in block.splitlines() if x.strip()]
        if not lines:
            continue
        hit, idx = None, -1
        for i, line in enumerate(lines[:3]):
            m = _TS.search(line)
            if m:
                hit, idx = m, i
                break
        if not hit:
            continue
        start = _parse_ts(*hit.groups()[:4])
        end = _parse_ts(*hit.groups()[4:])
        body = " ".join(lines[idx + 1:]).strip()
        if not body or end <= start:
            continue
        segments.append({"start": round(start, 2), "end": round(end, 2),
                         "text": body})
    return segments


def _pseudo_words(text, start, end):
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return []
    step = max(0.01, (end - start) / len(chars))
    out = []
    for i, c in enumerate(chars):
        s = start + i * step
        out.append({"start": round(s, 2), "end": round(s + step, 2), "word": c})
    return out


def _hotwords():
    try:
        from core import asr as _asr
        return _asr.hotwords()
    except Exception:
        return []


def _fix_hotwords(text, words):
    try:
        from core import asr_sense
        return asr_sense.fix_hotwords(text, words)
    except Exception:
        return text


def _run(exe, args, tmp, cancel=None, timeout=None):
    """跑 CLI，stdout/stderr 落盘（管道不读会堵），支持取消。"""
    out_log = tmp / "stdout.log"
    err_log = tmp / "stderr.log"
    t0 = time.perf_counter()
    peak = 0
    killed = None
    timed_out = False
    started_wall = time.time()
    with open(out_log, "wb") as fo, open(err_log, "wb") as fe:
        proc = subprocess.Popen([str(exe)] + args, stdout=fo, stderr=fe,
                                creationflags=CREATE_NO_WINDOW)
        last_sample = 0.0
        while proc.poll() is None:
            if cancel and cancel():
                try:
                    from core import gpu as _gpu
                    killed = _gpu.process_tree_kill(proc.pid)
                except Exception:
                    proc.kill()
                return None, "已取消", time.perf_counter() - t0, peak, killed
            now = time.time()
            # 模型加载阶段采样密一点，加载完只看稀疏采样，避免 powershell
            # 和转写抢 CPU。
            gap = 5.0 if (now - started_wall) < 40 else 60.0
            if now - last_sample >= gap:
                try:
                    from core import gpu as _gpu
                    mb = _gpu.process_memory_mb(proc.pid)
                    if mb > peak:
                        peak = mb
                except Exception:
                    pass
                last_sample = now
            if timeout and (time.perf_counter() - t0) > timeout:
                timed_out = True
                try:
                    from core import gpu as _gpu
                    killed = _gpu.process_tree_kill(proc.pid)
                except Exception:
                    proc.kill()
                break
            time.sleep(0.25)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
    wall = time.perf_counter() - t0
    try:
        err = err_log.read_bytes().decode("utf-8", "replace")
    except OSError:
        err = ""
    if timed_out:
        err = (err + "\n[refcut] 超时结束：%ss" % int(timeout)).strip()
    return proc.returncode, err, wall, peak, killed


def transcribe(path, size="medium", progress=None, cancel=None, language="zh",
               threads=None):
    """转写一条素材：ffmpeg → whisper GPU → SRT → 分段。"""
    path = str(path)
    if not Path(path).exists():
        return {"ok": False, "error": "找不到文件", "segments": []}
    exe = exe_path()
    model = model_path(size)
    if exe is None or model is None:
        return {"ok": False, "error": available(size)[1], "segments": []}
    fail = recent_failure(size)
    if fail and not os.environ.get("REFCUT_ASR_GPU_FORCE"):
        return {"ok": False, "cooldown": True,
                "error": f"Whisper {size} 最近失败，{int(fail['age'])}s 内不重复拉起："
                         + fail["reason"],
                "segments": []}

    tmp = Path(tempfile.mkdtemp(prefix="refcut-asr-gpu-"))
    wav = tmp / "audio.wav"
    t_all = time.perf_counter()
    try:
        if progress:
            progress("转为 16k 单声道……")
        _to_wav(path, wav)
        if cancel and cancel():
            return {"ok": False, "cancelled": True, "error": "已取消",
                    "segments": []}

        base = ["-m", str(model), "-f", str(wav),
                "-l", str(language), "-osrt", "-otxt", "-nt",
                "-t", str(int(threads or max(2, min(8, (os.cpu_count() or 4) - 1)))),
                "-p", "1"]
        if progress:
            progress(f"加载 Whisper {size}（GPU）……")
        audio_s = _wav_seconds(wav)
        # 2 倍实时 + 10 分钟加载余量；超时就收进程树，不留孤儿占显存。
        timeout = 600 + max(300.0, audio_s * 2.0)
        need_mb = {"small": 1100, "medium": 2300}.get(str(size).lower(), 1400)
        rc, text_err, wall, peak_mb, killed = (None, "", 0.0, 0, None)
        fallback = ""
        srt = wav.with_suffix(".srt")
        try:
            from contextlib import nullcontext
            from core import gpu as _gpu
            slot = _gpu.heavy_slot(f"asr.whisper-gpu-{size}", need_mb=need_mb,
                                   budget_mb=3000)
        except Exception:
            slot = nullcontext(None)
        with slot as _plan:
            rc, text_err, wall, peak_mb, killed = _run(
                exe, base + ["-gpu", "0"], tmp, cancel, timeout)
            try:
                _gpu.note_heavy_peak(peak_mb)
            except Exception:
                pass
            if rc is None:
                return {"ok": False, "cancelled": True, "error": "已取消",
                        "segments": []}

            if rc != 0 or not srt.exists():
                tail = [x for x in text_err.strip().splitlines() if x.strip()][-1:]
                low = text_err[-4000:].lower()
                # 只有“-gpu 参数不被接受 / 初始化不了设备”才值得再跑一次默认后端。
                # 进程被外部杀掉、崩溃、超时重试只会把整条素材再算一遍。
                gpu_related = any(k in low for k in (
                    "error", "failed", "cannot", "unsupported", "not supported",
                    "unable", "invalid", "exception", "0x800"))
                retry_ok = (gpu_related and wall < 90 and not srt.exists()
                            and not (killed or {}).get("killed"))
                if not retry_ok:
                    msg = "Whisper 进程异常退出（rc=%s）：%s" % (
                        rc, tail[0][:300] if tail else "无错误输出")
                    note_failure(size, msg)
                    try:
                        _gpu.record("asr.whisper-gpu", "gpu:directcompute", "cpu",
                                    time.perf_counter() - t_all, msg,
                                    vram_mb=peak_mb or None, vram_source="process",
                                    model=f"ggml-{size}.bin", modelSize=size,
                                    exitCode=rc, vramPeak=peak_mb,
                                    processKilled=bool(killed),
                                    timedOut=bool(timeout and wall >= timeout - 1))
                    except Exception:
                        pass
                    return {"ok": False, "error": msg, "segments": [],
                            "exitCode": rc, "vramPeakMB": peak_mb}
                fallback = "-gpu 0 执行失败，尝试默认后端：" + (
                    tail[0][:200] if tail else "无错误输出")
                rc, text_err, wall2, peak2, killed = _run(
                    exe, base, tmp, cancel, timeout)
                wall += wall2
                peak_mb = max(peak_mb or 0, peak2 or 0)
                try:
                    _gpu.note_heavy_peak(peak_mb)
                except Exception:
                    pass
                if rc is None:
                    return {"ok": False, "cancelled": True, "error": "已取消",
                            "segments": []}
                if rc != 0 or not srt.exists():
                    msg = "Whisper GPU 转写失败：" + text_err[-400:]
                    note_failure(size, msg)
                    return {"ok": False, "error": msg, "segments": [],
                            "vramPeakMB": peak_mb}

        if progress:
            progress("整理分段与时间码……")
        segments = _parse_srt(srt)
        words = _hotwords()
        for seg in segments:
            seg["text"] = _fix_hotwords(seg["text"], words)
            seg["words"] = _pseudo_words(seg["text"], seg["start"], seg["end"])

        # 第 94 轮：逐字时间从"按字数均分"换成 CTC 强制对齐。
        # 对齐失败只降级，不阻挡出稿，也不重跑转写。
        align_meta = {}
        try:
            from core import align as _align
            align_meta = _align.align_segments(
                wav, segments, cancel=cancel, source=path, progress=progress)
        except Exception as exc:
            align_meta = {"status": "unavailable", "engine": "none",
                          "error": f"{type(exc).__name__}: {exc}"}
            for seg in segments:
                seg["alignmentStatus"] = "unavailable"
                seg["alignmentMethod"] = "pseudo"

        vram_mb = None
        m = re.search(r"Loaded\s+\d+\s+GPU tensors,\s*([0-9.]+)\s*MB VRAM", text_err)
        if m:
            vram_mb = int(float(m.group(1)))
        t = re.search(r"^\s*Total\s+[0-9.]+\s*MB RAM,\s*([0-9.]+)\s*MB VRAM",
                      text_err, re.M)
        if t:
            # 权重 + 上下文的总占用，比单看权重更接近真实峰值
            vram_mb = max(int(vram_mb or 0), int(float(t.group(1))))
        gpu_line = ""
        g = re.search(r'Using GPU\s+"([^"]+)"', text_err)
        if g:
            gpu_line = g.group(1)
        def _secs(label):
            hit = re.search(label + r"\s+([0-9.]+)\s*(seconds|milliseconds)",
                            text_err)
            if not hit:
                return None
            v = float(hit.group(1))
            return v if hit.group(2) == "seconds" else v / 1000.0

        run_s = _secs(r"RunComplete")
        load_s = _secs(r"LoadModel")
        clear_failure(size)

        try:
            from core import gpu as _gpu
            _gpu.record("asr.whisper-gpu", "gpu:directcompute",
                        "gpu:directcompute", time.perf_counter() - t_all,
                        fallback, vram_mb=vram_mb, model=f"ggml-{size}.bin",
                        modelSize=size, backendGpu=gpu_line,
                        vramPeak=max(int(vram_mb or 0), int(peak_mb or 0)),
                        vramBefore=None, vramSource="backend+process",
                        runSeconds=round(run_s, 3) if run_s else None,
                        loadSeconds=round(load_s, 3) if load_s else None,
                        segments=len(segments), audioSeconds=round(_wav_seconds(wav), 2))
        except Exception:
            pass

        duration = _wav_seconds(wav)
        text = "".join(x["text"] for x in segments)
        return {"ok": True, "engine": "whisper-gpu", "size": size,
                "language": language, "duration": round(duration, 2),
                "segments": segments, "text": text,
                "alignment": align_meta,
                "gpu": gpu_line, "vramMB": vram_mb,
                "vramPeakMB": max(int(vram_mb or 0), int(peak_mb or 0)),
                "runSeconds": round(run_s, 3) if run_s else None,
                "loadSeconds": round(load_s, 3) if load_s else None,
                "wallSeconds": round(time.perf_counter() - t_all, 3),
                "fallbackReason": fallback}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "segments": []}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    import argparse
    import json
    ap = argparse.ArgumentParser(description="Whisper GPU 转录（DirectCompute）")
    ap.add_argument("audio")
    ap.add_argument("--model", default="medium")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    ok, why = available(args.model)
    if not ok:
        print(json.dumps({"ok": False, "error": why}, ensure_ascii=False))
        return 1
    data = transcribe(args.audio, size=args.model,
                      progress=lambda m: print("[asr]", m, flush=True))
    if args.out:
        Path(args.out).write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
    print(json.dumps({k: v for k, v in data.items() if k != "segments"},
                     ensure_ascii=False))
    return 0 if data.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
