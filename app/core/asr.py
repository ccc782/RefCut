#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
语音转录
========

把素材里的说话变成带时间戳的文字，是"听懂台词"的基础。

没有它，AI 只能靠音量和画面猜；有了它，AI 能说
"把 42 秒那句『我倒闭了』放前面当钩子"。

三件事：
    transcribe(path)     整条素材转写
    to_srt(segments)     转成 SRT
    to_captions(doc, ...) 直接铺到时间线的字幕轨上

模型：faster-whisper（本地、免费、不上传）。
模型随安装包一起落地，启动直接读本地目录，不联网。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

CACHE = Path(os.environ.get("TEMP", "/tmp")) / "refcut-asr"
CACHE.mkdir(parents=True, exist_ok=True)

try:
    from core.alignmeta import (norm_words, norm_caption, cue_status,
                                METHOD_PUNCT, METHOD_SPACE)
except ImportError:  # 直接跑 app/core/asr.py 时
    from alignmeta import (norm_words, norm_caption, cue_status,
                           METHOD_PUNCT, METHOD_SPACE)

# 国内访问 HF 经常断，默认走镜像；用户设了 HF_ENDPOINT 就用他的
if not os.environ.get("HF_ENDPOINT"):
    os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"


_MODEL_CACHE = {}


_HOT_DEFAULTS = (
    "东东电竞 飘柔 刘旭东 大将军 二创 直播切片 口播 弹幕 三角洲行动 "
    "绝密航天 航天基地 重楼 威龙 切片 直播"
)


def _user_dir():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut"


def default_size():
    """转写默认用多大的模型。用户可以在 RefCut\\AsrModel.txt 里改。"""
    size = os.environ.get("REFCUT_ASR_SIZE") or ""
    try:
        f = _user_dir() / "AsrModel.txt"
        if f.exists():
            size = f.read_text(encoding="utf-8").strip() or size
    except OSError:
        pass
    size = (size or "auto").strip().lower()
    ok = ("auto", "sensevoice", "tiny", "base", "small", "medium", "large-v3",
          "whisper-gpu")
    return size if size in ok else "auto"


def hotwords():
    """专有名词表；第一次运行写一份默认的，用户可以直接改。

    Whisper 对陌生的人名 / 战队名 / 梗名很容易听错，先把这些词喂给它，
    命中率明显高一截。
    """
    f = _user_dir() / "AsrHotwords.txt"
    if not f.exists():
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("\n".join(_HOT_DEFAULTS.split()) + "\n", encoding="utf-8")
        except OSError:
            pass
    try:
        lines = [x.strip() for x in f.read_text(encoding="utf-8").splitlines()]
    except OSError:
        lines = _HOT_DEFAULTS.split()
    out = []
    for x in lines:
        if x and not x.startswith("#") and x not in out:
            out.append(x)
    return out


def _model_roots():
    """所有可能落过模型的目录，按优先级排。

    第一个是安装包自带的 models 目录（app\\models），装完即用、不联网；
    第二个是应用自己的缓存（%TEMP%\\refcut-asr\\models），
    后面两个是用户机器上本来就有的 HuggingFace 缓存 —— 装了别的
    whisper 工具的话模型通常躺在那里，不该为同一份权重再下一遍。
    """
    roots = [APP_DIR / "models", CACHE / "models"]
    hub = os.environ.get("HF_HUB_CACHE")
    if hub:
        roots.append(Path(hub))
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    roots.append(home / ".cache" / "huggingface" / "hub")
    seen, out = set(), []
    for r in roots:
        key = str(r).lower()
        if key in seen or not r.exists():
            continue
        seen.add(key)
        out.append(r)
    return out


def _local_model_dir(size="small"):
    """找本地已落地的模型目录；找不到返回 None（调用方再退回按名字加载）。"""
    want = f"faster-whisper-{size}"
    for root in _model_roots():
        for d in root.glob(f"models--*--{want}/snapshots/*"):
            try:
                if (d / "model.bin").exists():
                    return d
            except OSError:
                continue
        # 也认直接摊平的目录（model.bin 直接躺在里面）
        for d in (root / want, root / size):
            if (d / "model.bin").exists():
                return d
    return None


def _asr_device():
    """faster-whisper 的执行后端。ctranslate2 报不出 CUDA 设备就明确走 CPU。"""
    try:
        from core import gpu
        return gpu.asr_device()
    except Exception as exc:
        return {"device": "cpu", "computeType": "int8",
                "reason": f"GPU 模块不可用：{exc}"}


def _model(size="small"):
    key = str(size)
    hit = _MODEL_CACHE.get(key)
    if hit is not None:
        return hit
    from faster_whisper import WhisperModel
    dev = _asr_device()
    device = dev.get("device") or "cpu"
    compute = dev.get("computeType") or "int8"
    local = _local_model_dir(size)
    target = str(local) if local is not None else size
    if local is not None:
        # 传本地目录：faster-whisper 不会再去 hub 探测，加载即用
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    else:
        # 兜底才联网：连不上时快速失败，不要卡在探测上
        os.environ.setdefault("HF_HUB_ETAG_TIMEOUT", "8")
        os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "15")

    kwargs = {}
    if local is None:
        kwargs["download_root"] = str(CACHE / "models")
    t0 = time.perf_counter()
    try:
        model = WhisperModel(target, device=device, compute_type=compute, **kwargs)
        fallback = dev.get("reason") or ""
    except Exception as exc:
        if device == "cpu":
            raise
        # CUDA 加载失败：记录原因再退回 CPU，不静默降级
        fallback = f"{device}/{compute} 加载失败，已退回 cpu/int8：{exc}"[:400]
        model = WhisperModel(target, device="cpu", compute_type="int8", **kwargs)
        device, compute = "cpu", "int8"
    try:
        from core import gpu
        gpu.record("asr.load_model", device, f"gpu:{device}" if device != "cpu" else "cpu",
                   time.perf_counter() - t0, fallback,
                   computeType=compute, modelSize=key)
    except Exception:
        pass
    _MODEL_CACHE[key] = model
    return model


def _cache_path(path, size):
    import hashlib
    p = Path(path)
    try:
        st = p.stat()
        # 末尾的 hw2 是转写参数版本号：改了热词/解码参数就让旧缓存作废
        key = f"{p.name}_{st.st_size}_{int(st.st_mtime)}_{size}_hw2"
    except OSError:
        key = f"{p.name}_{size}_hw2"
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return CACHE / f"asr_{h}.json"


def _mod(name):
    try:
        return __import__("core." + name, fromlist=[name])
    except Exception:
        try:
            return __import__(name)
        except Exception:
            return None


def auto_gpu_plan(progress=None):
    """auto 引擎的真实决策：能验证的 Whisper DirectCompute 优先。

    顺序是 medium → small：
      - medium 已安装且 SHA256 通过、4GB 预算放得下，就用 medium；
      - medium 没装/校验失败，用随包的 small；
      - 显存不可读时不算“无限可用”，进 heavy 串行槽，单模型驻留。
    返回 None 表示继续走原来的 SenseVoice / faster-whisper。
    """
    env = str(os.environ.get("REFCUT_ASR_AUTO_GPU", "1")).strip().lower()
    if env in ("0", "off", "false", "no"):
        return None
    try:
        from core import gpu as _gpu
        if _gpu.disabled():
            return None
    except Exception:
        return None
    _ag = _mod("asr_gpu")
    if _ag is None or _ag.exe_path() is None:
        return None
    _models = _mod("models")

    for size, mid, need in (("medium", "whisper-gpu-medium", 2300),
                            ("small", "whisper-gpu-small", 1100)):
        path = _ag.model_path(size)
        if path is None:
            continue
        verified, why = True, "未做校验（models 模块缺失）"
        if _models is not None:
            try:
                v = _models.verify_cached(mid)
                verified = bool(v.get("ok"))
                why = ("SHA256 通过（缓存）" if v.get("cached")
                       else "SHA256 通过") if verified else (v.get("error") or "校验失败")
                if not verified:
                    moved = _models._quarantine(mid, v)
                    try:
                        _gpu.record("asr.model_verify", "auto", "cpu", 0.0,
                                    why, modelSize=size,
                                    quarantined=moved)
                    except Exception:
                        pass
                    continue
            except Exception as exc:
                verified, why = False, f"校验异常：{exc}"
                continue
        if not verified:
            continue
        try:
            plan = _gpu.vram_plan(need, task=f"asr.{size}", budget_mb=3000)
        except Exception:
            plan = {"ok": True, "state": "unknown", "reason": "显存探测异常"}
        if not plan.get("ok"):
            try:
                _gpu.record("asr.decide", "auto", "cpu", 0.0,
                            f"{size} 不可用：" + (plan.get("reason") or ""),
                            modelSize=size)
            except Exception:
                pass
            continue
        return {"model": size, "modelId": mid, "needMB": need,
                "path": str(path), "verify": why,
                "vramState": plan.get("state"),
                "vramReason": plan.get("reason") or ""}
    return None


def mark_alignment(data, status="unavailable"):
    """给没有做声学对齐的结果补状态，避免下游把均分时间当成精确时间。"""
    try:
        for s in data.get("segments") or []:
            if not s.get("alignmentStatus"):
                s["alignmentStatus"] = status
                s["alignmentMethod"] = s.get("alignmentMethod") or "pseudo"
        data.setdefault("alignment", {"engine": "none", "status": status,
                                      "words": "pseudo"})
    except Exception:
        pass
    return data


def transcribe(path, size=None, progress=None, force=False, cancel=None):
    """转写一条素材。返回 {ok, segments, text, ...}。"""
    path = str(path)
    size = size or default_size()
    size = str(size).strip().lower()
    # 用户是不是明确点的 whisper-gpu（决定“缺模型要不要下”）。
    # 环境变量把 auto 提升到 GPU 时不算显式：缺模型应该回退，不是悄悄下 1.5GB。
    explicit_gpu = size in ("whisper-gpu", "whisper_gpu", "gpu")
    if not Path(path).exists():
        return {"ok": False, "error": "找不到文件", "segments": []}

    engine = "whisper"

    def _mod(name):
        try:
            return __import__("core." + name, fromlist=[name])
        except Exception:
            try:
                return __import__(name)
            except Exception:
                return None

    _sense = _mod("asr_sense")
    _para = _mod("asr_paraformer")

    # Whisper on AMD GPU（DirectCompute）。显式选 whisper-gpu，或
    # REFCUT_ASR_GPU=1 时把 auto 提到 GPU；不可用就退回原路径并留记录。
    gpu_model = (os.environ.get("REFCUT_ASR_GPU_MODEL") or "medium").strip().lower()
    want_gpu = size in ("whisper-gpu", "whisper_gpu", "gpu")
    env_gpu = (str(os.environ.get("REFCUT_ASR_GPU", "")).strip().lower()
               in ("1", "on", "true", "yes"))
    if not want_gpu and env_gpu and size == "auto":
        want_gpu = True
        size = "whisper-gpu"
    # auto 的默认策略（第 93 轮）：AMD / DirectCompute 可用且有通过校验的
    # ggml 权重时，优先 Whisper GPU；medium 放不下才 small。
    # 用户把 AsrModel.txt 明确写成 sensevoice / paraformer / whisper-gpu 时
    # size 不是 auto，这个分支不会覆盖他的选择。
    auto_choice = None
    if not want_gpu and size == "auto":
        auto_choice = auto_gpu_plan(progress)
        if auto_choice:
            gpu_model = auto_choice["model"]
            want_gpu = True
            size = "whisper-gpu"
    _gpu_asr = None
    if want_gpu:
        _gpu_asr = _mod("asr_gpu")
        explicit = explicit_gpu
        mid = ("whisper-gpu-medium" if gpu_model == "medium"
               else "whisper-gpu-small")
        # 已装模型也要校验：坏文件隔离后，显式选择才允许重下。
        _models_mod = _mod("models")
        if (_models_mod is not None and _gpu_asr is not None
                and _gpu_asr.model_path(gpu_model) is not None):
            try:
                v = _models_mod.verify_cached(mid)
            except Exception:
                v = {"ok": True, "error": ""}
            if not v.get("ok"):
                moved = _models_mod._quarantine(mid, v)
                if progress:
                    progress("Whisper 模型校验失败，已隔离：" + ", ".join(moved))
                if not explicit:
                    try:
                        from core import gpu as _gpumod
                        _gpumod.record("asr.model_verify", "auto", "cpu", 0.0,
                                       v.get("error") or "校验失败",
                                       modelSize=gpu_model, quarantined=moved)
                    except Exception:
                        pass
                    want_gpu, _gpu_asr, size, auto_choice = False, None, "auto", None
                else:
                    r_fix = _models_mod.ensure(mid, progress=progress)
                    if not r_fix.get("ok"):
                        return {"ok": False,
                                "error": "Whisper 模型损坏且修复失败：" +
                                         (r_fix.get("error") or ""),
                                "segments": []}
        # 显式选 GPU 但模型还没装：先按需下载（断点续传，装完校验 SHA256）
        if explicit and _gpu_asr is not None and _gpu_asr.model_path(gpu_model) is None:
            try:
                from . import models as _models
            except Exception:  # noqa: BLE001
                try:
                    import models as _models  # type: ignore
                except Exception:  # noqa: BLE001
                    _models = None
            if _models is not None:
                if progress:
                    progress("首次使用 Whisper %s：下载模型（支持断点续传）……"
                             % gpu_model)
                r_dl = _models.ensure(mid, progress=progress)
                if not r_dl.get("ok"):
                    return {"ok": False,
                            "error": "Whisper 模型没装好：" + (r_dl.get("error") or ""),
                            "segments": []}
        # 4GB 显存：medium 单独跑；显存能读且明显不够时降到 small，并留记录
        if explicit and gpu_model == "medium":
            try:
                from core import gpu as _gpumod
                ok_v, why_v = _gpumod.has_vram(1900)
            except Exception:  # noqa: BLE001
                ok_v, why_v = True, ""
            if not ok_v:
                if _gpu_asr.model_path("small") is None:
                    try:
                        from . import models as _models2
                        _models2.ensure("whisper-gpu-small", progress=progress)
                    except Exception:  # noqa: BLE001
                        pass
                if _gpu_asr.model_path("small") is not None:
                    try:
                        from core import gpu as _gpumod2
                        _gpumod2.record("asr.whisper-gpu", "gpu:directcompute",
                                        "gpu:directcompute", 0.0,
                                        "medium 需要约 1.9GB 显存，已降级 small：" + why_v)
                    except Exception:  # noqa: BLE001
                        pass
                    gpu_model = "small"
        ok_gpu, why_gpu = (False, "asr_gpu 模块缺失")
        if _gpu_asr is not None:
            ok_gpu, why_gpu = _gpu_asr.available(gpu_model)
        if not ok_gpu:
            if explicit_gpu:
                return {"ok": False, "error": why_gpu, "segments": []}
            try:
                from core import gpu as _gpumod
                _gpumod.record("asr.whisper-gpu", "gpu:directcompute", "cpu",
                               0.0, why_gpu)
            except Exception:
                pass
            want_gpu, _gpu_asr, size = False, None, "auto"

    if size in ("auto", "sensevoice", "paraformer"):
        # auto 仍然走 SenseVoice：实测 20 秒切段下 Paraformer 会偶发叠词，
        # 只有用户明确选「准」才用 Paraformer。
        want_para = (size == "paraformer")
        if want_para:
            if _para is None:
                return {"ok": False, "error": "Paraformer 模块缺失", "segments": []}
            if not _para.available():
                # 选了「准」但模型还没下：先下再转
                try:
                    from . import models as _models
                except Exception:
                    _models = None
                if _models is not None:
                    if progress:
                        progress("下载 Paraformer 模型（约 227 MB）……")
                    r = _models.ensure("paraformer", progress=progress)
                    if not r.get("ok") and size == "paraformer":
                        return {"ok": False, "error": r.get("error") or "模型下载失败",
                                "segments": []}
            if _para.available():
                engine = "paraformer"
            elif size == "paraformer":
                return {"ok": False, "error": "Paraformer 模型不可用", "segments": []}
        if engine != "paraformer":
            if _sense is not None and _sense.available():
                engine = "sensevoice"
            elif size == "sensevoice":
                return {"ok": False, "error": "SenseVoice 模型缺失，请重新安装", "segments": []}
            else:
                size = "small"

    if size == "whisper-turbo":
        size = "large-v3-turbo"

    ver = "na"
    if want_gpu and _gpu_asr is not None:
        try:
            _mp = _gpu_asr.model_path(gpu_model)
            _st = _mp.stat()
            ver = f"{_st.st_size}_{_st.st_mtime_ns}"
        except Exception:
            ver = "na"
    # al2 = 第 94 轮强制对齐；键里带版本，避免复用旧的均分时间缓存
    cache_key = (f"whisper-gpu-{gpu_model}-{ver}-al2_gpu" if want_gpu
                 else f"{size}_{engine}")
    cached = _cache_path(path, cache_key)
    if cached.exists() and not force:
        try:
            data = json.loads(cached.read_text(encoding="utf-8"))
            segs = data.get("segments") or []
            if segs and (data.get("genderV") != 5
                         or any("gender" not in s for s in segs)):
                # 旧缓存没有男女声：就地补一次，不必重跑整条转写
                try:
                    from . import gender as _gender
                except Exception:
                    try:
                        import gender as _gender  # type: ignore
                    except Exception:
                        _gender = None
                if _gender is not None:
                    _gender.tag_file(path, segs)
                    data["genderV"] = 5
                    try:
                        cached.write_text(json.dumps(data, ensure_ascii=False),
                                          encoding="utf-8")
                    except Exception:
                        pass
            data["cached"] = True
            return mark_alignment(data)
        except Exception:
            pass

    if want_gpu and _gpu_asr is not None:
        try:
            from core import gpu as _gpumod
            _gpumod.record("asr.decide", "auto", "gpu:directcompute", 0.0, "",
                           engine="whisper-gpu", modelSize=gpu_model,
                           userExplicit=bool(explicit_gpu),
                           verify=(auto_choice or {}).get("verify"),
                           vramState=(auto_choice or {}).get("vramState"),
                           vramUnknown=((auto_choice or {}).get("vramState")
                                        == "unknown"))
        except Exception:
            pass
        if progress:
            progress(f"Whisper {gpu_model} · GPU 转写中……")
        data = _gpu_asr.transcribe(path, size=gpu_model, progress=progress,
                                   cancel=cancel)
        if not data.get("ok"):
            if size in ("whisper-gpu", "whisper_gpu", "gpu"):
                return data
            # 自动模式：GPU 失败不挡住出稿，退回默认引擎并把原因写进记录
            try:
                from core import gpu as _gpumod
                _gpumod.record("asr.whisper-gpu", "gpu:directcompute", "cpu",
                               0.0, str(data.get("error") or "")[:300])
            except Exception:
                pass
            size, engine, want_gpu = "auto", "whisper", False
            if _sense is not None and _sense.available():
                engine = "sensevoice"
            else:
                size = "small"
            cached = _cache_path(path, f"{size}_{engine}")
        else:
            data["genderV"] = 5
            try:
                from . import gender as _gender
            except Exception:
                try:
                    import gender as _gender  # type: ignore
                except Exception:
                    _gender = None
            if _gender is not None:
                try:
                    _gender.tag_file(path, data.get("segments") or [])
                except Exception:
                    pass
            try:
                cached.write_text(json.dumps(data, ensure_ascii=False),
                                  encoding="utf-8")
            except Exception:
                pass
            return data

    if engine in ("sensevoice", "paraformer"):
        if progress:
            progress("加载语音模型……")
        mod = _para if engine == "paraformer" else _sense
        data = mod.transcribe(path, progress=progress, cancel=cancel,
                              hotwords=hotwords())
        if data.get("ok"):
            data["genderV"] = 5
            try:
                cached.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        return mark_alignment(data)

    if progress:
        progress("加载语音模型……")
    try:
        model = _model(size)
    except Exception as exc:
        return {"ok": False, "error": f"模型加载失败：{exc}", "segments": []}

    if progress:
        progress("转写中……")
    words_hint = hotwords()
    kwargs = dict(
        language="zh", vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        word_timestamps=True, beam_size=5,
        # 不让上一段猜的内容污染下一段，长视频最明显
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
    )
    if words_hint:
        kwargs["initial_prompt"] = "以下是中文直播切片口播，可能出现：" + "、".join(words_hint) + "。"
        kwargs["hotwords"] = " ".join(words_hint)
    try:
        try:
            segs, info = model.transcribe(path, **kwargs)
        except TypeError:
            # 老版本 faster-whisper 不认 hotwords
            kwargs.pop("hotwords", None)
            segs, info = model.transcribe(path, **kwargs)
    except Exception as exc:
        return {"ok": False, "error": f"转写失败：{exc}", "segments": []}

    out = []
    for s in segs:
        if cancel and cancel():
            return {"ok": False, "cancelled": True, "error": "已取消", "segments": []}
        words = [{"start": round(float(w.start), 2),
                  "end": round(float(w.end), 2),
                  "word": w.word} for w in (s.words or [])]
        out.append({"start": round(float(s.start), 2),
                    "end": round(float(s.end), 2),
                    "text": (s.text or "").strip(),
                    "words": words})

    data = {"ok": True, "language": info.language,
            "duration": round(float(info.duration), 2),
            "size": size, "segments": out,
            "text": "".join(x["text"] for x in out), "genderV": 5}
    try:
        from . import gender as _gender
    except Exception:
        try:
            import gender as _gender  # type: ignore
        except Exception:
            _gender = None
    if _gender is not None:
        try:
            _gender.tag_file(path, out)
        except Exception:
            pass
    try:
        cached.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return mark_alignment(data)


# ---------------------------------------------------------------- 输出格式

def _ts(t, sep=","):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", sep)


def to_srt(segments):
    lines = []
    for i, s in enumerate(segments, 1):
        lines.append(f"{i}\n{_ts(s['start'])} --> {_ts(s['end'])}\n{s['text']}\n")
    return "\n".join(lines)


def _wtext(w):
    return str(w.get("word") or w.get("text") or "")


def _cue_from_words(buf, seg_index):
    """一组词 → 字幕条，并把字符级对齐状态一起带上。

    第 96 轮：走 alignmeta.norm_words，逐字的 estimatedTime / reason /
    alignmentReason / alignmentConfidence 不再在这里被丢掉。
    """
    words = norm_words(buf, seg_index)
    text = "".join(_wtext(w) for w in words).strip()
    if not text:
        return None
    chars = [w for w in words
             if w["alignmentMethod"] not in (METHOD_PUNCT, METHOD_SPACE)]
    ctc = [w for w in chars if w["alignmentMethod"] == "ctc"]
    pseudo = [w for w in chars if w["alignmentMethod"] == "pseudo"]
    unsupported = [w for w in chars if w["alignmentMethod"] == "unsupported"]
    status, method = cue_status(words)
    if unsupported:
        # 有词表外的字就不算完整对齐，哪怕其余字全是 CTC。
        status = "partial"
    confs = [w.get("confidence") for w in ctc if w.get("confidence") is not None]
    conf = round(sum(confs) / len(confs), 4) if confs else None
    estimated = any(w.get("estimatedTime") for w in chars)
    reasons = sorted({w.get("reason") for w in chars if w.get("reason")})
    return {
        "start": round(float(words[0]["start"]), 3),
        "end": round(float(words[-1]["end"]), 3),
        "text": text,
        "alignmentStatus": status,
        "alignmentMethod": method,
        "alignmentConfidence": conf,
        "estimatedTime": estimated,
        "reason": ",".join(reasons),
        "alignmentReason": ",".join(sorted({w.get("alignmentReason") or ""
                                            for w in chars})).strip(","),
        "alignmentChars": {"ctc": len(ctc), "pseudo": len(pseudo),
                           "unsupported": len(unsupported), "total": len(chars)},
        "sourceSegments": [seg_index],
        "words": words,
    }


def to_captions(segments, max_chars=16, max_dur=4.0, min_dur=0.6):
    """把逐句转写切成字幕条（一行不超过 max_chars 字）。

    返回值兼容老的 start/end/text，同时带字符级对齐状态：
    alignmentStatus / alignmentMethod / alignmentConfidence /
    alignmentChars / sourceSegments / words。
    """
    cues = []
    for si, s in enumerate(segments):
        text = (s.get("text") or "").strip()
        if not text:
            continue
        words = norm_words(s.get("words") or [], si)
        if words:
            buf = []
            for w in words:
                buf.append(w)
                joined = "".join(_wtext(x) for x in buf).strip()
                dur = float(w["end"]) - float(buf[0]["start"])
                if len(joined) >= max_chars or dur >= max_dur:
                    cue = _cue_from_words(buf, si)
                    if cue:
                        cues.append(cue)
                    buf = []
            if buf:
                cue = _cue_from_words(buf, si)
                if cue:
                    cues.append(cue)
        else:
            # 没有词级时间戳就按字数均分
            n = max(1, len(text) // max_chars + (1 if len(text) % max_chars else 0))
            step = (s["end"] - s["start"]) / n
            for k in range(n):
                piece = text[k * max_chars:(k + 1) * max_chars]
                if piece:
                    cues.append({"start": s["start"] + k * step,
                                 "end": s["start"] + (k + 1) * step,
                                 "text": piece,
                                 "alignmentStatus": "pseudo",
                                 "alignmentMethod": "pseudo",
                                 "alignmentConfidence": None,
                                 "estimatedTime": True,
                                 "reason": "no_word_timestamps",
                                 "alignmentReason": "no_word_timestamps",
                                 "alignmentChars": {"ctc": 0, "pseudo": len(piece),
                                                    "unsupported": 0,
                                                    "total": len(piece)},
                                 "sourceSegments": [si],
                                 "words": []})
    # 过短的条不能直接丢（会丢字）：只把展示时长补到 120 ms，
    # words 里的原始时间不动，并在 cue 上标明这是展示补偿。
    out = []
    for c in cues:
        if not c.get("text"):
            continue
        if c["end"] - c["start"] < min_dur * 0.5:
            c["displayExtended"] = True
            c["end"] = round(c["start"] + max(0.12, c["end"] - c["start"]), 3)
        out.append(c)
    return out


def captions_to_clips(cues, track="T1", limit=None):
    """字幕条 → 可以塞进 Doc.add_clips 的条目。

    caption 子对象保留字符级来源；Doc._norm_clip 会原样收下，预览/导出
    仍只读 start/duration，不受影响。
    """
    out = []
    for c in cues:
        dur = round(c["end"] - c["start"], 3)
        if dur <= 0.05:
            continue
        item = {"start": round(c["start"], 3),
                "duration": dur, "srcStart": 0, "srcEnd": dur,
                "text": c["text"]}
        if c.get("alignmentStatus"):
            item["caption"] = {
                "status": c.get("alignmentStatus"),
                "method": c.get("alignmentMethod"),
                "confidence": c.get("alignmentConfidence"),
                "estimatedTime": bool(c.get("estimatedTime")),
                "reason": c.get("reason") or "",
                "alignmentReason": c.get("alignmentReason") or "",
                "chars": c.get("alignmentChars") or {},
                "sourceSegments": c.get("sourceSegments") or [],
                "words": c.get("words") or [],
            }
        out.append(item)
        if limit and len(out) >= limit:
            break
    return out


def words_in_range(segments, a, b):
    """取 [a, b] 时间范围内的文字，用来给 Agent 定位。"""
    hits = []
    for s in segments:
        if s["end"] < a or s["start"] > b:
            continue
        hits.append({"start": s["start"], "end": s["end"], "text": s["text"]})
    return hits


def search(segments, query):
    """在台词里搜一段话，返回时间戳。给"帮我找到他说 XX 的地方"用。"""
    q = (query or "").strip()
    if not q:
        return []
    def _pack(s):
        row = {"start": s["start"], "end": s["end"], "text": s["text"]}
        if s.get("gender"):
            row["gender"] = s["gender"]
            row["f0"] = s.get("f0", 0)
        if s.get("genderSpans"):
            row["genderSpans"] = s["genderSpans"]
        return row
    hits = []
    for s in segments:
        if q in (s.get("text") or ""):
            hits.append(_pack(s))
    if hits:
        return hits
    # 退一步：按字拆开匹配
    chars = [c for c in q if c.strip()]
    for s in segments:
        text = s.get("text") or ""
        if sum(1 for c in chars if c in text) >= max(2, len(chars) * 0.7):
            hits.append(_pack(s))
    return hits
