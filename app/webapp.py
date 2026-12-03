#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
网页界面（pywebview）
======================

界面只负责显示和交互，真正的活都在内核里：

    core/doc.py      工程文档（多轨、撤销、版本号）
    core/media.py    素材探测、缩略图、波形
    core/render.py   多轨合成、预览、导出
    core/agent.py    Agent 工具循环

前端通过 window.pywebview.api.xxx() 调这里的 Bridge（window.expose 暴露）。
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import engine
import filmhtml
import workspace
from core.doc import Doc, DocError, clip_duration, migrate_v1
from core import media as coremedia
from core import render as corerender
from core import compose as corecompose
from core import agent as coreagent
from core import persist
from core import motion
from core import motionrender
from core import lint
from core import httpserver
import mcp_register
import dialogs

# MCP 检测缓存：连接面板点开要立刻有内容，子进程探测放后台
_MCP_CACHE = {"at": 0.0, "data": None, "busy": False}
_MCP_CACHE_LOCK = threading.Lock()
_GENDER_TAGGING = set()


def _web_dir():
    """网页界面在源码目录、打包目录、单文件解包目录里的位置都不一样。"""
    cands = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        cands.append(Path(bundle) / "web")
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / "web")
        cands.append(Path(sys.executable).resolve().parent / "_internal" / "web")
    cands += [APP_DIR / "web", APP_DIR.parent / "web"]
    for c in cands:
        if (c / "index.html").exists():
            return c
    return APP_DIR / "web"


WEB_DIR = _web_dir()


def _templates_dir():
    """模板目录：源码目录、打包目录、单文件解包目录都找一遍。"""
    cands = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        cands.append(Path(bundle) / "templates")
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / "templates")
        cands.append(Path(sys.executable).resolve().parent / "_internal" / "templates")
    cands += [APP_DIR / "templates", APP_DIR.parent / "templates"]
    for c in cands:
        if (c).exists():
            return c
    return APP_DIR / "templates"
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


# ---------------------------------------------------------------- 旧格式

def legacy_timeline(doc):
    """内核文档 → 老代码（filmhtml / workspace）认识的时间线。"""
    clips = []
    for c in sorted(doc.clips, key=lambda c: (c["track"], c["start"])):
        a = doc.assets.get(c.get("assetId") or "") or {}
        clips.append({
            "start": c["start"], "srcStart": c["srcStart"], "srcEnd": c["srcEnd"],
            "duration": clip_duration(c), "speed": c.get("speed", 1),
            "score": 0, "reason": c.get("reason", ""),
            "transitionIn": c.get("transitionIn", "cut"),
            "volume": c.get("volume", 1),
            "track": c["track"], "text": c.get("text", ""),
        })
    first = next((a for a in doc.assets.values()
                  if a.get("path") and a.get("role") != "reference"), None)
    return {
        "ok": True,
        "mode": "doc",
        "source": (first or {}).get("path", ""),
        "reference": next((a.get("path") for a in doc.assets.values()
                           if a.get("role") == "reference"), ""),
        "fps": doc.fps, "width": doc.width, "height": doc.height,
        "hasAudio": True, "duration": doc.duration(), "clips": clips,
    }


class Bridge:
    """暴露给 JS 的接口。每个方法都会被 window.pywebview.api.xxx() 调用。"""

    def __init__(self, window):
        self.window = window
        self.app = None
        self.agent = None
        self._lock = threading.Lock()
        self.tmpdir = Path(os.environ.get("TEMP", "/tmp")) / "refcut-frames"
        self.tmpdir.mkdir(parents=True, exist_ok=True)
        self._asr_cancel = None
        # 界面当前视图（播放头 / 静音 / 预览就绪）。Agent 需要知道用户
        # 正看着哪一帧；只存标量，每次 _sync_mcp_state 随工程一起写出去。
        self._ui = {"playhead": 0.0, "muted": False, "previewReady": False}

    def report_ui(self, playhead=None, muted=None, preview_ready=None):
        """前端每秒报一次视图状态；只更新变化的字段。"""
        ui = self._ui
        if playhead is not None:
            try:
                ui["playhead"] = max(0.0, float(playhead))
            except Exception:
                pass
        if muted is not None:
            ui["muted"] = bool(muted)
        if preview_ready is not None:
            ui["previewReady"] = bool(preview_ready)
        return {"ok": True}

    # ------------------------------------------------------------ 状态

    @property
    def doc(self):
        return self.app.doc

    def _payload(self, extra=None):
        data = {"doc": self.doc.snapshot(), "name": self.doc.name,
                "revision": self.doc.revision,
                "canUndo": self.doc.can_undo(), "canRedo": self.doc.can_redo()}
        if getattr(self.app, "project_path", ""):
            data["path"] = self.app.project_path
        if extra:
            data.update(extra)
        self.app.timeline = legacy_timeline(self.doc)
        self._sync_mcp_state()
        return data

    def _drain_mcp_ops(self):
        """界面定时调：把外部 Agent 提交的操作执行掉，并把结果写回 results。"""
        try:
            import mcp_register
            import toolcatalog
            path = mcp_register.state_path()
            if not path.exists():
                return []
            data = json.loads(path.read_text(encoding="utf-8"))
            pending = data.get("pending") or []
            if not pending:
                return []

            results = list(data.get("results") or [])
            batch = []
            changed = False
            processed = []
            missing_id = False
            for i, item in enumerate(pending):
                rid = item.get("id") or f"legacy-{time.time_ns()}-{i}"
                if not item.get("id"):
                    missing_id = True
                kind = item.get("kind")
                mutating = True
                try:
                    if kind == "tool":
                        r = toolcatalog.call_tool(
                            item.get("name"), self.doc, item.get("args") or {})
                        spec = toolcatalog.TOOLS.get(
                            toolcatalog.resolve_name(item.get("name")) or "")
                        mutating = not (spec or {}).get("readOnly", False)
                    elif kind == "edit":
                        ops = item.get("ops") or []
                        for op in ops:
                            self._apply_mcp_op(op)
                        r = {"ok": True, "count": len(ops),
                             "text": f"执行了 {len(ops)} 个编辑操作"}
                    elif kind == "captions":
                        self._mcp_add_captions(item)
                        r = {"ok": True, "text": "已铺字幕"}
                    elif kind == "apply_script":
                        cnt = self._apply_script_text(item.get("text", ""))
                        if cnt:
                            r = {"ok": True, "count": cnt,
                                 "text": f"应用了 {cnt} 段台词"}
                        else:
                            r = {"ok": False, "error": "没有可应用的台词"}
                    elif kind == "clean_script":
                        self._mcp_clean_script(item)
                        r = {"ok": True, "text": "已清理停顿"}
                    elif kind == "preview":
                        self._js("RefCutUI.idle()")
                        r = {"ok": True, "text": "已刷新预览"}
                    elif kind == "export":
                        self._js("RefCutUI.toast('AI 请求导出，请用右上角导出按钮')")
                        r = {"ok": True, "text": "已提示导出"}
                    else:
                        r = {"ok": False, "error": f"未知操作：{kind}"}
                except Exception as exc:
                    r = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

                _args = item.get("args") or {}
                # 工具可以顺手动一下视图（例如 set_playhead）：这是给界面
                # 的指令，不算工程修改，也不该混进工具返回值里。
                ui_cmd = r.get("_ui") if isinstance(r, dict) else None
                if isinstance(ui_cmd, dict):
                    try:
                        if ui_cmd.get("seek") is not None:
                            self._ui["playhead"] = max(0.0, float(ui_cmd["seek"]))
                            self._js("RefCutUI.seek(%f)" % float(ui_cmd["seek"]))
                        if ui_cmd.get("muted") is not None:
                            self._ui["muted"] = bool(ui_cmd["muted"])
                            self._js("RefCutUI.setPreviewMuted(%s)"
                                     % ("true" if ui_cmd["muted"] else "false"))
                    except Exception:
                        pass
                entry = {"id": rid, "ok": bool(r.get("ok")), "result": r,
                         "name": item.get("name") or kind,
                         "targets": {"ids": _args.get("ids") or [],
                                     "at": _args.get("at"),
                                     "track": _args.get("track")}}
                if not entry["ok"]:
                    entry["error"] = r.get("error") or "执行失败"
                results.append(entry)
                batch.append(entry)
                processed.append(rid)
                if entry["ok"] and mutating:
                    changed = True

            # 只清掉已经执行过的 pending，保留 results 最近 50 条。
            # 重新读一次文件，避免把执行期间新提交的 pending 一起清掉。
            try:
                latest = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                latest = data
            if missing_id:
                latest["pending"] = []
            else:
                done = set(processed)
                latest["pending"] = [
                    p for p in (latest.get("pending") or [])
                    if p.get("id") not in done]
            latest["results"] = (list(latest.get("results") or []) + batch)[-50:]
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(latest, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, path)
            if changed:
                self._push()
            return batch
        except Exception:
            return []

    def _main_sig(self):
        """主轨的指纹：剪没剪、动没动过。"""
        try:
            mid = self.doc.main_track_id()
            if not mid:
                return ()
            return tuple((c["id"], round(float(c.get("start") or 0), 3),
                          round(float(c.get("srcStart") or 0), 3),
                          round(float(c.get("srcEnd") or 0), 3))
                         for c in self.doc.clips_on(mid))
        except Exception:
            return ()

    def _sync_captions_quiet(self):
        """剪完把字幕对齐；没有字幕或没文字稿就悄悄跳过。"""
        try:
            from core import subsync
            return subsync.rebuild_captions(self.doc, push_undo=False)
        except Exception:
            return None

    def _apply_mcp_op(self, op):
        """执行一条旧格式的 MCP 操作。"""
        doc = self.doc
        kind = op.get("op")
        _main0 = self._main_sig()
        ids = op.get("ids") or ([op["id"]] if op.get("id") else [])
        if kind == "remove":
            # Agent / MCP 通道删段也走联动，和界面上手删一致
            doc.remove_clips_linked(ids)
        elif kind == "move":
            doc.move_clips(ids, delta=op.get("delta"), to=op.get("to"),
                           track=op.get("track"))
        elif kind == "trim":
            doc.trim_clip(op.get("id"), op.get("side", "out"), op.get("at"))
        elif kind == "split":
            doc.split_at(op.get("at"), track=op.get("track"))
        elif kind == "speed":
            doc.set_props(ids, speed=op.get("speed", 1))
        elif kind == "volume":
            doc.set_props(ids, volume=op.get("volume", 1))
        elif kind == "close_gaps":
            doc.close_gaps(op.get("track"))
        elif kind == "add_text":
            doc.add_clips([{
                "srcStart": 0, "srcEnd": op.get("duration", 2),
                "text": op.get("text", ""),
                "style": op.get("style", "subtitle"),
            }], track=op.get("track", "T1"), start=op.get("at"))
        elif kind == "batch_update":
            for u in (op.get("updates") or []):
                cid = u.get("id")
                if not cid:
                    continue
                c = doc.clip(cid)
                if not c:
                    continue
                if "start" in u or "track" in u:
                    doc.move_clips([cid], to=u.get("start"),
                                   track=u.get("track"))
                c = doc.clip(cid)
                speed = max(0.05, float(c.get("speed") or 1))
                if "srcStart" in u:
                    doc.trim_clip(
                        cid, "in",
                        c["start"] + (float(u["srcStart"]) - c["srcStart"]) / speed)
                c = doc.clip(cid)
                if "srcEnd" in u:
                    doc.trim_clip(
                        cid, "out",
                        c["start"] + (float(u["srcEnd"]) - c["srcStart"]) / speed)
                elif "duration" in u:
                    doc.trim_clip(cid, "out", c["start"] + float(u["duration"]))
                props = {k: v for k, v in u.items() if k in
                         ("speed", "volume", "opacity", "scale", "x", "y",
                          "text", "reason", "transitionIn", "style")}
                if props:
                    doc.set_props([cid], **props)
        elif kind == "batch_add":
            for a in (op.get("adds") or []):
                track = a.get("track") or ("T1" if a.get("text") else "V1")
                item = {k: v for k, v in a.items() if k != "track"}
                doc.add_clips([item], track=track, start=a.get("start"))
        # 主轨时间变了（剪 / 裁 / 提速 / 接缝）→ 字幕按词级时间戳重排
        if self._main_sig() != _main0:
            self._sync_captions_quiet()

    def _apply_script_text(self, text):
        """把 Agent 改完的台词文本套回时间线。

        文本格式（read_script 返回的）：
            [00:12.34] 我倒闭了？
            [00:15.00] 大将军来的第一天

        规则：保留的行 → 对应的原片时间段留下；删掉的行 → 那段画面去掉。
        """
        import re
        kept = []
        for line in (text or "").splitlines():
            m = re.match(r"\s*\[?(\d{1,2}):(\d{1,2}(?:\.\d+)?)\]?\s*(.*)$", line)
            if not m:
                continue
            mm, ss, body = m.group(1), m.group(2), m.group(3).strip()
            if not body or body.startswith("#"):
                continue
            kept.append(float(mm) * 60 + float(ss))

        if not kept:
            return 0

        # 找到对应的转写，按保留的起点重建片段
        tr = None
        for a in self.doc.assets.values():
            if a.get("transcript"):
                tr = a["transcript"]
                break
        if not tr:
            return 0

        # 每个保留的句子 → 一段
        clips = []
        for s in tr:
            if not any(abs(s["start"] - t) < 0.3 for t in kept):
                continue
            a = max(0.0, float(s["start"]) - 0.05)
            b = float(s["end"]) + 0.10
            if b - a < 0.2:
                continue
            clips.append({"srcStart": round(a, 3), "srcEnd": round(b, 3),
                          "duration": round(b - a, 3),
                          "reason": (s.get("text") or "")[:20]})

        if not clips:
            return 0

        # 换掉视频轨的全部片段
        old = [c["id"] for c in self.doc.clips_on("V1")]
        if old:
            self.doc.remove_clips(old)
        self.doc.add_clips(clips, track="V1", start=None)
        self._sync_captions_quiet()
        return len(clips)

    def _mcp_clean_script(self, item):
        """清停顿：按说话段重建视频轨。"""
        import engine as eng
        src = getattr(self.app, "src_path", "")
        if not src:
            return
        info = eng.analyze_source(src)
        regions = [r for r in info.get("regions") or []
                   if r["duration"] >= 0.8]
        if not regions:
            return
        clips = [{"srcStart": round(max(0.0, r["start"] - 0.05), 3),
                  "srcEnd": round(r["end"] + 0.10, 3),
                  "duration": round(r["duration"] + 0.15, 3),
                  "reason": "说话段"} for r in regions]
        old = [c["id"] for c in self.doc.clips_on("V1")]
        if old:
            self.doc.remove_clips(old)
        self.doc.add_clips(clips, track="V1", start=None)
        self._sync_captions_quiet()

    def _mcp_add_captions(self, item):
        from core import asr
        a = next((x for x in self.doc.assets.values() if x.get("transcript")),
                 None)
        if not a:
            return
        cues = asr.to_captions(a["transcript"],
                               max_chars=int(item.get("maxChars") or 16))
        items = asr.captions_to_clips(cues)
        track = item.get("track") or "T1"
        old = [c["id"] for c in self.doc.clips_on(track) if c.get("text")]
        if old:
            self.doc.remove_clips(old)
        self.doc.add_clips(items, track=track, start=None)

    def _sync_mcp_state(self):
        """把当前工程写进 MCP 状态文件，让外部 Agent 读得到。

        关键：保留已经排队的 pending 和最近的结果，不能每次 _payload 都清空。
        """
        try:
            import mcp_register
            path = mcp_register.state_path()
            prev = {}
            try:
                if path.exists():
                    prev = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                prev = {}

            doc = self.doc
            assets = {}
            transcript = []
            for aid, a in doc.assets.items():
                assets[aid] = {
                    "id": aid,
                    "name": a.get("name", ""),
                    "path": a.get("path", ""),
                    "kind": a.get("kind", ""),
                    "duration": a.get("duration", 0),
                    "width": a.get("width", 0),
                    "height": a.get("height", 0),
                    "fps": a.get("fps", 0),
                    "hasAudio": a.get("hasAudio"),
                    "role": a.get("role", ""),
                }
                for s in (a.get("transcript") or []):
                    transcript.append({"assetId": aid,
                                       "start": s.get("start", 0),
                                       "end": s.get("end", 0),
                                       "text": s.get("text", "")})

            payload = {
                "revision": doc.revision,
                "updated": time.time(),
                "doc": {
                    "name": doc.name,
                    "fps": doc.fps,
                    "width": doc.width,
                    "height": doc.height,
                    "duration": doc.duration(),
                    "tracks": [{"id": t["id"], "kind": t["kind"],
                                "name": t.get("name", t["id"]),
                                "muted": bool(t.get("muted")),
                                "hidden": bool(t.get("hidden")),
                                "locked": bool(t.get("locked")),
                                "volume": t.get("volume", 1)}
                               for t in doc.tracks],
                    "assets": assets,
                    "clips": [{"id": c["id"], "track": c["track"],
                               "assetId": c.get("assetId", ""),
                               "start": c.get("start", 0),
                               "duration": clip_duration(c),
                               "srcStart": c.get("srcStart", 0),
                               "srcEnd": c.get("srcEnd", 0),
                               "speed": c.get("speed", 1),
                               "volume": c.get("volume", 1),
                               "text": c.get("text", ""),
                               "style": c.get("style", ""),
                               "reason": c.get("reason", "")}
                              for c in doc.clips],
                    "markers": list(doc.markers),
                },
                "transcript": transcript,
                "ui": dict(getattr(self, "_ui", {}) or {}),
                "pending": prev.get("pending") or [],
                "results": prev.get("results") or [],
            }
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    def _push(self, extra=None):
        payload = json.dumps(self._payload(extra), ensure_ascii=False)
        try:
            self.window.evaluate_js(f"RefCutUI.setDoc({payload})")
        except Exception:
            pass
        return payload

    def _js(self, code):
        try:
            self.window.evaluate_js(code)
        except Exception:
            pass

    # ------------------------------------------------------------ 选文件

    MEDIA_TYPES = (
        "视频/音频/图片 (*.mp4;*.mov;*.mkv;*.avi;*.flv;*.ts;*.m4v;*.webm;"
        "*.mp3;*.wav;*.m4a;*.aac;*.flac;*.png;*.jpg;*.jpeg;*.webp)",
        "所有文件 (*.*)",
    )

    def _wv(self):
        try:
            import webview
            return webview
        except Exception:
            return None

    def _ask_files(self, title, multi=False):
        """选文件。走 dialogs，不依赖 tkinter。"""
        if multi:
            paths = dialogs.open_files_multi(title)
        else:
            one = dialogs.open_file(title)
            paths = [one] if one else []
        return [p for p in paths if p]

    def _ask_save(self, title, filename, ext, desc):
        out = dialogs.save_file(title, filename,
                                [(desc, "*" + ext), ("所有文件", "*.*")])
        if out and ext and not out.lower().endswith(ext.lower()):
            out += ext
        return out or ""

    def _ask_dir(self, title):
        return dialogs.pick_folder(title)

    def _add_assets(self, paths):
        added = []
        for p in paths or []:
            p = str(p)
            if not coremedia.is_media(p):
                continue
            t_probe = time.perf_counter()
            try:
                info = coremedia.info(p)
            except Exception as exc:
                self._err("读不了这个文件", exc)
                continue
            try:
                from core import gpu as _gpu
                _gpu.record("media.probe", "cpu", "cpu:ffprobe",
                            time.perf_counter() - t_probe,
                            inputBytes=os.path.getsize(p) if os.path.exists(p) else 0)
            except Exception:
                pass
            asset = self.doc.add_asset(p, info)
            t_thumb = time.perf_counter()
            asset["thumb"] = coremedia.thumb(p, 1.0)
            try:
                from core import gpu as _gpu
                d = _gpu.decode_decision(p, "seek")
                _gpu.record("media.thumb", "auto",
                            "gpu:" + d.get("hwaccel", "") if d.get("mode") == "hw"
                            else "cpu:ffmpeg",
                            time.perf_counter() - t_thumb,
                            d.get("reason") or "",
                            decodeMode=d.get("mode"),
                            cpuSeconds=d.get("cpuSeconds"),
                            hwSeconds=d.get("hwSeconds"))
            except Exception:
                pass
            # 素材池里先看一眼“有没有人、几个人”：只抽 3 帧，走 YuNet
            # （DirectML 可用即 GPU）。失败不阻塞导入，原因写进 GPU 任务记录。
            try:
                from core import face as _face
                probe = _face.probe_media(p, samples=3, long_edge=480)
                if probe.get("ok"):
                    asset["faceCount"] = probe.get("faceCount", 0)
                    asset["faceUnique"] = probe.get("uniqueFaces", 0)
                    asset["faceSample"] = probe.get("frames") or []
                    asset["faceProvider"] = probe.get("provider", "")
                else:
                    asset["faceError"] = probe.get("error") or ""
            except Exception as exc:  # noqa: BLE001
                asset["faceError"] = f"{type(exc).__name__}: {exc}"
            added.append(asset)
        if not added:
            return None
        if not getattr(self.app, "src_path", ""):
            self.app.src_path = added[0]["path"]
        self.app.timeline = legacy_timeline(self.doc)
        return {"ok": True, "assets": added, **_payload_merge(self._payload())}

    def pick_media(self):
        """导入素材（可多选），登记进文档，返回素材信息。"""
        return self._add_assets(self._ask_files("导入素材", multi=True))

    def add_paths(self, paths):
        """拖拽进来的文件（前端已经拿到路径）。"""
        if isinstance(paths, str):
            paths = [paths]
        return self._add_assets(paths)

    def pick_source(self):
        r = self.pick_media()
        if not r:
            return None
        return r["assets"][0] if r.get("assets") else None

    def pick_ref(self):
        paths = self._ask_files("选择参考视频")
        if not paths:
            return None
        path = paths[0]
        self.app.ref_path = path
        try:
            res = engine.analyze_reference(path)
        except Exception as exc:
            self._err("分析参考视频失败", exc)
            return None
        asset = self.doc.add_asset(path, coremedia.info(path), asset_id="ref1")
        asset["role"] = "reference"
        self._push()
        return {**self._media(path), "shots": len(res.get("shots") or [])}

    # ------------------------------------------------------------ 参考视频模板

    def pick_reference_template(self):
        """选一个参考视频，只做分析，不往当前工程里加素材。"""
        paths = self._ask_files("选择参考视频")
        if not paths:
            return None
        try:
            import reference
            analysis = reference.analyze_reference(paths[0])
        except Exception as exc:
            self._err("分析参考视频失败", exc)
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "analysis": analysis}

    def save_reference_template(self, analysis):
        try:
            import reference
            base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            out_dir = base / "RefCut" / "templates"
            out_dir.mkdir(parents=True, exist_ok=True)
            path = reference.save_template(analysis or {}, out_dir)
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            self._err("保存参考模板失败", exc)
            return {"ok": False, "error": str(exc)}

    def project_thumb(self, path):
        """项目卡缩略图：取工程里第一条视频素材的一帧。"""
        try:
            p = Path(str(path or ""))
            if not p.exists():
                return {"ok": False}
            data = json.loads(p.read_text(encoding="utf-8"))
            assets = data.get("assets") or {}
            clips = data.get("clips") or []
            ids = []
            for c in clips:
                if str(c.get("track") or "").upper().startswith("V") and c.get("assetId"):
                    ids.append(c.get("assetId"))
            ids += [k for k in assets.keys() if k not in ids]
            for aid in ids:
                a = assets.get(aid) or {}
                src = str(a.get("path") or "")
                if not src or not Path(src).exists():
                    continue
                meta = coremedia.info(src)
                if not meta.get("width"):
                    continue
                dur = float(meta.get("duration") or 0)
                t = min(1.0, dur * 0.15) if dur else 0.0
                uri = coremedia.thumb(src, t=t, width=420)
                if uri:
                    return {"ok": True, "uri": uri}
            return {"ok": False}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def delete_project(self, path):
        """删一个工程：文件挪进 RefCut\\trash（还能找回），素材原文件不动。"""
        try:
            p = Path(str(path or ""))
            if not p.exists():
                return {"ok": True, "missing": True}
            if p.suffix.lower() != ".refcut":
                return {"ok": False, "error": "只能删工程文件（.refcut）"}
            base = Path(os.environ.get("LOCALAPPDATA")
                        or (Path.home() / "AppData" / "Local")) / "RefCut" / "trash"
            base.mkdir(parents=True, exist_ok=True)
            dst = base / (time.strftime("%Y%m%d-%H%M%S") + "-" + p.name)
            shutil.move(str(p), str(dst))
            # 历史备份一起清，别在「恢复」里又冒出来
            try:
                bd = persist.backup_dir()
                safe = "".join(ch for ch in p.stem
                               if ch not in r'\\/:*?"<>|').strip() or "工程"
                for old in bd.glob(f"{safe}_*.json"):
                    try:
                        old.unlink()
                    except Exception:
                        pass
            except Exception:
                pass
            return {"ok": True, "trash": str(dst)}
        except Exception as exc:
            self._err("删除工程失败", exc)
            return {"ok": False, "error": str(exc)}

    def _mark_manual_captions(self, ids):
        """手动拖过 / 裁过的字幕条打标记：重新对齐时绕开它们。"""
        try:
            want = {str(i) for i in (ids or []) if i}
            if not want:
                return
            for c in self.doc.clips:
                if c.get("id") not in want:
                    continue
                t = self.doc.track(c.get("track")) or {}
                if t.get("kind") == "text":
                    c["manual"] = True
        except Exception:
            pass

    def _media(self, path):
        info = coremedia.info(path)
        return {"name": Path(path).name, "path": str(path),
                "duration": info.get("duration"), "width": info.get("width"),
                "height": info.get("height"), "fps": info.get("fps"),
                "hasAudio": info.get("hasAudio"),
                "thumb": coremedia.thumb(path)}

    # ------------------------------------------------------------ 文档操作

    def doc_state(self):
        return self._payload()

    # ---------------------------------------------------------- 合成口径
    def compose_plan(self):
        """整份时间线的合成计划：界面的摆位 / 关键帧插值都按它来。"""
        t0 = time.perf_counter()
        try:
            out = corecompose.plan(self.doc)
            try:
                from core import gpu as _gpu
                _gpu.record("timeline.compose_plan", "cpu", "cpu:compose",
                            time.perf_counter() - t0, "",
                            clips=len(out.get("clips") or []),
                            tracks=len(out.get("tracks") or []))
            except Exception:
                pass
            return out
        except Exception as exc:
            self._err("合成计划出错", exc)
            return {"ok": False, "error": str(exc)}

    def compose_at(self, t=0.0):
        """预览调这个：第 t 秒的图层栈 + 每条声音当时的增益。

        几何、透明度、字号边距、音量全在 core/compose.py 里算，
        导出走的是同一份函数——预览和成片不会再各算一套。
        """
        try:
            t = max(0.0, float(t))
            t_start = time.perf_counter()
            snap = corecompose.snapshot(self.doc, t)
            audio = []
            for item in corecompose.audio_plan(self.doc):
                if not (item["start"] <= t < item["start"] + item["duration"]):
                    continue
                clip = self.doc.clip(item["clipId"]) or {}
                audio.append({
                    "clipId": item["clipId"],
                    "track": item["track"],
                    "assetId": item["assetId"],
                    "local": round(t - item["start"], 3),
                    "gain": round(corecompose.gain_at(
                        self.doc, clip, t - item["start"]), 4),
                })
            snap["audio"] = audio
            snap["ok"] = True
            try:
                now = time.time()
                if now - float(getattr(self, "_last_compose_rec", 0)) > 10:
                    self._last_compose_rec = now
                    from core import gpu as _gpu
                    _gpu.record("timeline.preview", "cpu", "cpu:compose",
                                time.perf_counter() - t_start, "",
                                atSeconds=round(t, 3),
                                layers=len(snap.get("layers") or []),
                                audioClips=len(audio))
            except Exception:
                pass
            return snap
        except Exception as exc:
            self._err("合成口径出错", exc)
            return {"ok": False, "error": str(exc)}

    def op(self, payload):
        """界面上的每一个动作都走这里：加/删/移/裁/切/改属性/撤销。"""
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                return {"ok": False, "error": "参数看不懂"}
        payload = payload or {}
        name = payload.get("op") or payload.get("name")
        doc = self.doc
        extra = {}
        _main0 = self._main_sig()
        try:
            with self._lock:
                if name == "add_assets":
                    for p in payload.get("paths") or []:
                        doc.add_asset(p, coremedia.info(p))
                elif name == "remove_assets":
                    # 媒体池删除。默认只从池子里拿掉，时间线留着（片段变「缺失素材」）；
                    # drop_clips=True 连引用它的片段一起删——剪映的两种选择都给。
                    extra["removed"] = doc.remove_assets(
                        payload.get("ids") or [],
                        drop_clips=bool(payload.get("drop_clips")))
                elif name == "add_clip":
                    doc.add_clips([payload.get("clip") or payload],
                                  track=payload.get("track") or "V1",
                                  start=payload.get("start"))
                elif name == "remove":
                    # 删除联动：删画面时同一时间窗的字幕/音效一起删（剪映行为）。
                    # 前端显式传 linked=False 才是「只删选中的那几段」。
                    _ids_in = payload.get("ids") or []
                    _linked = payload.get("linked", True)
                    _gone = (doc.remove_clips_linked(_ids_in) if _linked
                             else doc.remove_clips(_ids_in))
                    extra["removed"] = [c["id"] for c in _gone]
                elif name == "prune_outside":
                    # 清理画面之外的孤儿段（历史上手工摆到画面末端之后的音效 / 字幕）。
                    # 用户删了画面却还能听到声音、看到字幕，就是这几条在作怪。
                    _gone = doc.prune_outside_main()
                    extra["removed"] = [c["id"] for c in _gone]
                elif name == "move":
                    doc.move_clips(payload.get("ids") or [],
                                   delta=payload.get("delta"),
                                   to=payload.get("to"),
                                   track=payload.get("track"))
                    self._mark_manual_captions(payload.get("ids"))
                elif name == "trim":
                    doc.trim_clip(payload["id"], payload.get("side", "out"),
                                  payload.get("t"))
                    self._mark_manual_captions([payload.get("id")])
                elif name == "split":
                    if payload.get("id"):
                        c = doc.clip(payload["id"])
                        doc.split_at(payload.get("at"), track=c["track"] if c else None)
                    else:
                        doc.split_at(payload.get("at"), track=payload.get("track"))
                elif name == "props":
                    doc.set_props(payload.get("ids") or [],
                                  **{k: v for k, v in payload.items()
                                     if k not in ("op", "name", "ids")})
                elif name == "close_gaps":
                    doc.close_gaps(payload.get("track"))
                elif name == "link":
                    # 剪映的「链接」：选中的几段绑成一组，一起动 / 一起删
                    res = doc.link_clips(payload.get("ids") or [], payload.get("group"))
                    self._last_link = res
                elif name == "duplicate":
                    # 剪映的「复制」：默认贴在选中段的末尾，也可以指定偏移
                    doc.duplicate_clips(payload.get("ids") or [], payload.get("offset"))
                elif name == "project":
                    # 时间线设置：画幅 / 帧率 / 名称
                    doc.set_project(**{k: v for k, v in payload.items()
                                       if k in ("name", "width", "height", "fps")})
                elif name == "marker":
                    doc.add_marker(payload.get("t") or 0, payload.get("label") or "")
                elif name == "remove_marker":
                    doc.remove_marker(payload.get("id"))
                elif name == "track":
                    doc.set_track(payload.get("track"),
                                  **{k: v for k, v in payload.items()
                                     if k in ("name", "muted", "hidden", "locked",
                                              "volume")})
                elif name == "add_track":
                    doc.add_track(payload.get("kind") or "video")
                elif name == "remove_track":
                    doc.remove_track(payload.get("track"))
                elif name == "replace_track":
                    # 整条轨道换内容（铺字幕用）
                    t = payload.get("track") or "T1"
                    old = [c["id"] for c in doc.clips_on(t)]
                    if old:
                        doc.remove_clips(old)
                    items = payload.get("clips") or []
                    if items:
                        doc.add_clips(items, track=t, start=None)
                elif name == "undo":
                    doc.undo()
                elif name == "redo":
                    doc.redo()
                elif name == "rename":
                    doc.name = payload.get("name") or doc.name
                else:
                    return {"ok": False, "error": f"没有这个操作：{name}"}
        except DocError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            self._err("操作失败", exc)
            return {"ok": False, "error": str(exc)}
        # 剪 / 裁 / 切 / 提速以后，字幕按词级时间戳重排（和剪映一致）。
        # 撤销/重做不动：快照里本来就是对的，重排反而会破坏重做栈。
        if name not in ("undo", "redo") and self._main_sig() != _main0:
            extra["captions"] = self._sync_captions_quiet()
        out = {"ok": True, **_payload_merge(self._payload())}
        if extra:
            out.update(extra)
        return out

    def asset_usage(self, ids=None):
        """删素材前先问：这几条在时间线上被几段引用。

        返回 {"ok": True, "items": [{"id", "name", "clips": [clipId...], "count"}]}
        """
        try:
            if isinstance(ids, str):
                ids = [ids]
            ids = [str(i) for i in (ids or []) if i] or list(self.doc.assets.keys())
            items = []
            for aid in ids:
                a = self.doc.assets.get(aid)
                if not a:
                    continue
                hits = self.doc.asset_usage(aid)
                items.append({"id": aid, "name": a.get("name") or aid,
                              "clips": [c.get("id") for c in hits],
                              "count": len(hits)})
            return {"ok": True, "items": items}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def undo(self):
        self.doc.undo()
        return {"ok": True, **_payload_merge(self._payload())}

    def redo(self):
        self.doc.redo()
        return {"ok": True, **_payload_merge(self._payload())}

    # ------------------------------------------------------------ 素材细节

    def strip(self, asset_id, count=24, width=192, height=108, start=0.0, dur=0.0):
        """缩略图条（一张图），时间轴片段里铺背景。

        count、格子尺寸和窗口都由前端算：格子按轨道高度铺成 16:9（剪映的胶片就是这样），
        取帧步长吸附到固定阶梯；一个窗口只装 40 格，放大时换窗口而不是把整条硬塞进一张图。
        """
        a = self.doc.asset(asset_id)
        if not a or not a.get("path"):
            return {"uri": "", "count": 0}
        try:
            n = max(2, min(60, int(count or 24)))
            w = max(64, min(480, int(width or 192)))
            h = max(32, min(320, int(height or 108)))
            return coremedia.filmstrip(a["path"], n, w, h, start=float(start or 0),
                                       dur=float(dur or 0))
        except Exception:
            return {"uri": "", "count": 0}

    def peaks(self, asset_id, buckets=800):
        a = self.doc.asset(asset_id)
        if not a or not a.get("path"):
            return []
        try:
            return coremedia.waveform(a["path"], buckets)
        except Exception:
            return []

    def image_url(self, path):
        """图片给网页看的地址（走本地服务，绕开 file:// 限制）。"""
        if not path or not Path(path).exists():
            return ""
        try:
            return httpserver.url_for(path)
        except Exception:
            return ""

    # ------------------------------------------------------------ 看画面

    def _asset_sheet_dir(self, a):
        """场景表的存放目录：按素材路径+大小+修改时间生成指纹，换片不串。"""
        from core import subtitles as SUB
        d = SUB.sheet_dir(a.get("path") or "")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def understand(self, asset_id=""):
        """点「看画面」：逐秒截帧 → 拼图 → 多模态 → 场景表 + 剧本。

        结果写进 data/sheets/<指纹>/，下次点直接读缓存。
        """
        from core import scene_table, script_table
        from core import asr as asr_mod

        def job():
            try:
                a = self.doc.assets.get(asset_id) if asset_id else None
                if not a:
                    a = next((x for x in self.doc.assets.values() if x.get("path")), None)
                if not a or not Path(a.get("path") or "").exists():
                    self._js("RefCutUI.understandDone(" + json.dumps(
                        {"ok": False, "error": "没有可分析的素材"}, ensure_ascii=False) + ")")
                    return

                path = a["path"]
                out = self._asset_sheet_dir(a)

                def prog(e):
                    msg = e.get("text") if isinstance(e, dict) else str(e)
                    self._js("RefCutUI.understandProgress(" + json.dumps(
                        msg or "", ensure_ascii=False) + ")")

                prog("逐秒截帧，生成拼图……")
                r = scene_table.analyze(path, out_dir=str(out), on_event=prog)

                segs = a.get("transcript") or []
                if not segs:
                    prog("听台词……")
                    t = asr_mod.transcribe(path, progress=prog)
                    if t.get("ok"):
                        segs = t.get("segments") or []
                        a["transcript"] = segs
                        self.doc._touch()

                script = None
                if segs and r.get("ok"):
                    prog("画面和台词对齐……")
                    ap = out / "asr.json"
                    ap.write_text(json.dumps({"segments": segs}, ensure_ascii=False),
                                  encoding="utf-8")
                    script = script_table.build(str(out / "scene_table.json"), str(ap),
                                                out_dir=str(out))

                self._push()
                self._js("RefCutUI.understandDone(" + json.dumps({
                    "ok": bool(r.get("ok")),
                    "rows": len(r.get("rows") or []),
                    "paras": int((script or {}).get("paragraphs") or 0),
                    "errors": r.get("errors") or [],
                }, ensure_ascii=False) + ")")
            except Exception as exc:
                self._err("看画面失败", exc)
                self._js("RefCutUI.understandDone(" + json.dumps(
                    {"ok": False, "error": "看画面失败：%s" % exc}, ensure_ascii=False) + ")")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    def edit_plan(self, asset_id=""):
        """点「分析素材」：听台词 → 判断留删 → 出剪辑方案。"""
        from core import edit_plan as plan_mod
        from core import asr as asr_mod

        def job():
            try:
                a = self.doc.assets.get(asset_id) if asset_id else None
                if not a:
                    a = next((x for x in self.doc.assets.values() if x.get("path")), None)
                if not a or not Path(a.get("path") or "").exists():
                    self._js("RefCutUI.planDone(" + json.dumps(
                        {"ok": False, "error": "没有可分析的素材"}, ensure_ascii=False) + ")")
                    return
                path = a["path"]
                out = self._asset_sheet_dir(a)

                def prog(msg):
                    self._js("RefCutUI.planProgress(" + json.dumps(
                        str(msg or ""), ensure_ascii=False) + ")")

                segs = a.get("transcript") or []
                if not segs:
                    prog("听台词……")
                    t = asr_mod.transcribe(path, progress=prog)
                    if t.get("ok"):
                        segs = t.get("segments") or []
                        a["transcript"] = segs
                        self.doc._touch()
                if not segs:
                    self._js("RefCutUI.planDone(" + json.dumps(
                        {"ok": False, "error": "没听出台词"}, ensure_ascii=False) + ")")
                    return

                ap = out / "asr.json"
                ap.write_text(json.dumps({"segments": segs}, ensure_ascii=False),
                              encoding="utf-8")
                prog("判断哪句留、哪句删……")
                r = plan_mod.build(str(ap), out_dir=str(out), on_event=prog)
                plan = r.get("plan") or {}
                keep = plan.get("keep") or []

                # 直接落到时间线：时间线是唯一真相，不搞中间文档
                applied = 0
                if r.get("ok") and keep:
                    def _range(tc):
                        try:
                            a, b = (tc or "").replace("–", "-").split("-", 1)
                            a = a.strip().split(":")
                            b = b.strip().split(":")
                            return (int(a[0]) * 60 + float(a[1]),
                                    int(b[0]) * 60 + float(b[1]))
                        except Exception:
                            return None
                    items = []
                    for k in keep:
                        rg = _range(k.get("tcode"))
                        if rg and rg[1] - rg[0] > 0.2:
                            items.append({"assetId": a["id"],
                                          "srcStart": round(rg[0], 3),
                                          "srcEnd": round(rg[1], 3),
                                          "reason": (k.get("role") or "")})
                    if items:
                        old = [c["id"] for c in self.doc.clips_on("V1")]
                        if old:
                            self.doc.remove_clips(old)
                        self.doc.add_clips(items, track="V1")
                        self.doc._touch()
                        applied = len(items)

                self._push()
                self._js("RefCutUI.planDone(" + json.dumps({
                    "ok": bool(r.get("ok")),
                    "keep": len(keep),
                    "cut": len(plan.get("cut") or []),
                    "applied": applied,
                    "error": r.get("error") or "",
                }, ensure_ascii=False) + ")")
            except Exception as exc:
                self._err("分析失败", exc)
                self._js("RefCutUI.planDone(" + json.dumps(
                    {"ok": False, "error": "分析失败：%s" % exc}, ensure_ascii=False) + ")")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    def plan(self, asset_id=""):
        """读已生成的剪辑方案。"""
        a = self.doc.assets.get(asset_id) if asset_id else None
        if not a:
            a = next((x for x in self.doc.assets.values() if x.get("path")), None)
        if not a or not a.get("path"):
            return {"ok": False}
        out = self._asset_sheet_dir(a)
        jp = out / "edit_plan.json"
        if not jp.exists():
            return {"ok": False, "hint": "还没分析过"}
        try:
            data = json.loads(jp.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "plan": data, "dir": str(out)}

    def scene(self, asset_id=""):
        """读已生成的剧本。没跑过就返回空，前端据此提示。"""
        a = self.doc.assets.get(asset_id) if asset_id else None
        if not a:
            a = next((x for x in self.doc.assets.values() if x.get("path")), None)
        if not a or not a.get("path"):
            return {"ok": False, "rows": [], "paragraphs": []}
        out = self._asset_sheet_dir(a)
        jp = out / "script_table.json"
        if not jp.exists():
            return {"ok": False, "rows": [], "paragraphs": [],
                    "hint": "还没看过这条素材"}
        try:
            data = json.loads(jp.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "rows": [], "paragraphs": [], "error": str(exc)}
        return {"ok": True,
                "rows": data.get("rows") or [],
                "paragraphs": data.get("paragraphs") or [],
                "dir": str(out)}

    # ------------------------------------------------------------ AI 剪辑决策

    def plan_edit(self, asset_id="", target=0, style="variety",
                  extra="", use_llm=True):
        """AI 剪辑：理解结果 → 剪辑方案。只出方案，不动时间线。

        和 Agent 手里的 plan_edit 工具走同一个 core.decide.build，
        界面这一步只是多了进度回显。

        target<=0 表示「不预设时长」：由 decide.auto_target 按素材里真正
        有分量的内容算。界面上留空就是这个值。
        """
        from core import decide

        def job():
            try:
                a = self.doc.asset(asset_id) if asset_id else None
                if not a:
                    a = next((x for x in self.doc.assets.values()
                              if x.get("path")), None)
                if not a or not Path(a.get("path") or "").exists():
                    self._js("RefCutUI.aiEditPlanDone(" + json.dumps(
                        {"ok": False, "error": "没有可用的素材"}, ensure_ascii=False) + ")")
                    return

                def prog(msg):
                    self._js("RefCutUI.aiEditProgress(" + json.dumps(
                        str(msg or ""), ensure_ascii=False) + ")")

                # 台词是理解、决策和字幕的共同底座。没有就先读已经跑过的
                # 词级 ASR；再没有才转写。已有结果绝不重新识别。
                from core import asr as asr_mod
                from core import subtitles as SUB
                if not (a.get("transcript") or []):
                    segs0 = SUB.load_transcript(a["path"])
                    if segs0:
                        a["transcript"] = segs0
                        self.doc._touch()
                if not (a.get("transcript") or []):
                    prog("听台词……")
                    tr = asr_mod.transcribe(a["path"], progress=prog)
                    if tr.get("ok"):
                        a["transcript"] = tr.get("segments") or []
                        self.doc._touch()

                # AI 剪辑依赖 understanding.json。界面上原来没有入口生成它，
                # 用户点“AI 剪辑”只会看到“先跑 understand_material”的死路。
                # 这里按正式链路自动补齐：全窗口覆盖 + 高召回，再进决策。
                from core import understanding as U
                u0 = U.load(a["path"])
                # 只有“跑过但没跑完”的旧结果也要补：以前 auto 只挑重点窗口，
                # 覆盖率可能只有 20%，直接拿去决策会把“没分析”当成“没内容”。
                if not u0 or not u0.get("analysisComplete"):
                    prog("还没有完整素材理解，先做全片理解（可随时看进度）…")
                    U.analyze(a["path"],
                              transcript=a.get("transcript") or None,
                              tier="auto", deep=True, link=True, recall=True,
                              progress=prog)
                    prog("素材理解完成，开始做剪辑决策…")

                r = decide.build(a["path"],
                                 target=float(target or 0),
                                 style=str(style or "variety"),
                                 extra=str(extra or ""),
                                 use_llm=bool(use_llm),
                                 on_event=prog)
                if not r.get("ok"):
                    self._js("RefCutUI.aiEditPlanDone(" + json.dumps(
                        {"ok": False, "error": r.get("error") or "方案生成失败"},
                        ensure_ascii=False) + ")")
                    return
                p = r["plan"]
                self._js("RefCutUI.aiEditPlanDone(" + json.dumps({
                    "ok": True,
                    "planId": p["planId"],
                    "engine": p.get("engine"),
                    "summary": p.get("summary"),
                    "segments": [{
                        "segmentId": s["segmentId"],
                        "eventId": s["eventId"],
                        "role": s.get("role"),
                        "reason": s.get("reason"),
                        "sourceStart": s["sourceStart"],
                        "sourceEnd": s["sourceEnd"],
                        "quotes": (s.get("evidence") or {}).get("quotes") or [],
                    } for s in p["segments"]],
                    "warnings": p.get("warnings") or [],
                }, ensure_ascii=False) + ")")
            except Exception as exc:  # noqa: BLE001
                self._err("AI 剪辑方案失败", exc)
                self._js("RefCutUI.aiEditPlanDone(" + json.dumps(
                    {"ok": False, "error": "方案生成失败"}, ensure_ascii=False) + ")")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    def apply_ai_plan(self, plan_id="", overwrite=False, replace_manual=False):
        """把方案落到真实时间线。成功后推文档 + 立刻写盘。

        replace_manual=True 表示用户在界面上确认过「用 AI 方案替换当前
        时间线」：先把 V1 上的手工片段删掉再按 overwrite 应用。删除和
        应用合并成一步撤销，Ctrl+Z 能回到应用前；应用失败则把手片段
        原样还回去，不留半条时间线。
        """
        from core import decide, decide_apply

        def job():
            try:
                a = next((x for x in self.doc.assets.values()
                          if x.get("path")), None)
                if not a:
                    self._js("RefCutUI.aiEditApplyDone(" + json.dumps(
                        {"ok": False, "error": "工程里没有素材"}, ensure_ascii=False) + ")")
                    return
                plan = decide.load(str(plan_id or ""), a["path"])
                if not plan:
                    self._js("RefCutUI.aiEditApplyDone(" + json.dumps(
                        {"ok": False, "error": "找不到这个方案，先点生成"},
                        ensure_ascii=False) + ")")
                    return
                pre = None
                ow = bool(overwrite)
                if replace_manual:
                    manual = [c["id"] for c in self.doc.clips_on("V1")
                              if not c.get("planId")]
                    if manual:
                        pre = {"state": self.doc._state(),
                               "undo": len(self.doc._undo),
                               "revision": self.doc.revision}
                        self.doc.remove_clips(manual)
                    ow = True
                r = decide_apply.apply(self.doc, plan, overwrite=ow)
                if pre is not None:
                    if r.get("ok") and not r.get("alreadyApplied"):
                        if self.doc._undo:
                            # 删手工片段 + 落方案 = 一步撤销
                            self.doc._undo[-1] = pre["state"]
                    elif not r.get("ok"):
                        # 落方案失败：手工片段原样还回去
                        self.doc._restore(pre["state"])
                        self.doc._undo = self.doc._undo[:pre["undo"]]
                        self.doc._redo = []
                        self.doc.revision = pre["revision"]
                if r.get("ok") and not r.get("alreadyApplied"):
                    self._push()
                    self._autosave_now()
                self._js("RefCutUI.aiEditApplyDone(" + json.dumps(
                    r, ensure_ascii=False) + ")")
            except Exception as exc:  # noqa: BLE001
                self._err("应用剪辑方案失败", exc)
                self._js("RefCutUI.aiEditApplyDone(" + json.dumps(
                    {"ok": False, "error": "应用失败"}, ensure_ascii=False) + ")")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    def frame_at(self, asset_id, t):
        a = self.doc.asset(asset_id)
        if not a or not a.get("path"):
            return ""
        try:
            return coremedia.frame_at(a["path"], t)
        except Exception:
            return ""

    def media_url(self, asset_id):
        """给 <video> 播的地址。

        WebView2 禁止网页直接播 file://，必须走本地 HTTP 服务。
        这就是之前"导入成功但预览黑屏"的根因。
        """
        a = self.doc.asset(asset_id)
        if not a or not a.get("path"):
            return ""
        path = a["path"]
        if not Path(path).exists():
            return ""
        try:
            return httpserver.url_for(path)
        except Exception:
            try:
                return Path(path).as_uri()
            except ValueError:
                return ""

    def thumbs(self):
        """媒体池用的缩略图。"""
        out = {}
        for aid, a in self.doc.assets.items():
            if a.get("path"):
                try:
                    out[aid] = coremedia.thumb(a["path"], 1.0)
                except Exception:
                    out[aid] = ""
        return out

    # ------------------------------------------------------------ 生成

    def generate(self, mode="pace"):
        """生成时间线。

        两种模式：
          cut  （默认）**智能剪**：按台词/静音切，像剪映那样一镜到底，
                只在句子之间断开，不按固定秒数硬切。
          pace 节奏复刻：按参考视频的镜头长度切。

        都不依赖 AI。
        """
        app = self.app
        if not getattr(app, "src_path", None):
            return {"ok": False, "error": "先导入素材"}
        try:
            if mode == "edl":
                def job():
                    try:
                        import match
                        tl = match.build_edl(app.ref_path, app.src_path)
                        if not tl.get("ok"):
                            self._js("RefCutUI.toast(" + json.dumps(
                                tl.get("error") or "没对上", ensure_ascii=False) + ")")
                            self._js("RefCutUI.idle()")
                            return
                        self._apply_timeline(tl)
                        ratio = int(round(tl.get("coveredRatio", 0) * 100))
                        self._js("RefCutUI.toast(" + json.dumps(
                            f"还原完成：{len(tl['clips'])} 段，对上成片的 {ratio}%",
                            ensure_ascii=False) + ")")
                        self._js("RefCutUI.idle()")
                    except Exception as exc:
                        self._err("一比一还原失败", exc)
                        self._js("RefCutUI.idle()")
                threading.Thread(target=job, daemon=True).start()
                return {"ok": True, "pending": True}

            def pace_job():
                try:
                    src = engine.analyze_source(app.src_path)
                    if mode == "pace" and getattr(app, "ref_path", None):
                        ref = engine.analyze_reference(app.ref_path)
                    elif mode == "pace":
                        # 节奏模式但没参考片：退回智能剪
                        tl = self._smart_cut(app.src_path, src)
                        if not tl.get("ok"):
                            self._js("RefCutUI.toast(" + json.dumps(
                                tl.get("error") or "没生成出来", ensure_ascii=False) + ")")
                            self._js("RefCutUI.idle()")
                            return
                        self._apply_timeline(tl)
                        self._js("RefCutUI.toast(" + json.dumps(
                            f"剪好了：{len(tl['clips'])} 段", ensure_ascii=False) + ")")
                        self._js("RefCutUI.idle()")
                        return
                    else:
                        # 默认：智能剪（按说话段切，不按固定秒数）
                        tl = self._smart_cut(app.src_path, src)
                        if not tl.get("ok"):
                            self._js("RefCutUI.toast(" + json.dumps(
                                tl.get("error") or "没生成出来", ensure_ascii=False) + ")")
                            self._js("RefCutUI.idle()")
                            return
                        self._apply_timeline(tl)
                        self._js("RefCutUI.toast(" + json.dumps(
                            f"剪好了：{len(tl['clips'])} 段", ensure_ascii=False) + ")")
                        self._js("RefCutUI.idle()")
                        return
                    tl = engine.plan_timeline(ref, src)
                    if not tl.get("ok"):
                        self._js("RefCutUI.toast(" + json.dumps(
                            tl.get("error") or "没生成出来", ensure_ascii=False) + ")")
                        self._js("RefCutUI.idle()")
                        return
                    self._apply_timeline(tl)
                    self._js("RefCutUI.toast(" + json.dumps(
                        f"生成完成：{len(tl['clips'])} 段", ensure_ascii=False) + ")")
                    self._js("RefCutUI.idle()")
                except Exception as exc:
                    self._err("生成时间线失败", exc)
                    self._js("RefCutUI.idle()")

            threading.Thread(target=pace_job, daemon=True).start()
            return {"ok": True, "pending": True}
        except Exception as exc:
            self._err("生成时间线失败", exc)
            return {"ok": False, "error": str(exc)}

    def _smart_cut(self, path, src_info=None):
        """智能剪：按说话段切，像剪映那样。

        不按固定秒数硬切。规则：
          - 有台词 → 按句子切，句子之间断开（不切断句子）
          - 没台词 → 按静音切
          - 都没有 → 整条保留（不切）
        """
        import engine as eng
        from core import asr as _asr

        info = src_info or eng.analyze_source(path)
        duration = info["duration"]

        # 找素材上已有的转写（用户可能点过「听台词」）
        transcript = None
        for a in self.doc.assets.values():
            if a.get("path") == path and a.get("transcript"):
                transcript = a["transcript"]
                break

        clips = []
        if transcript:
            # 按句子切：每句一段，句间留 0.15 秒呼吸
            for s in transcript:
                a = max(0.0, float(s["start"]) - 0.05)
                b = min(duration, float(s["end"]) + 0.10)
                if b - a < 0.25:
                    continue
                clips.append({"srcStart": round(a, 3),
                              "srcEnd": round(b, 3),
                              "duration": round(b - a, 3),
                              "reason": (s.get("text") or "")[:20]})
            mode = "按台词切"
        else:
            # 没转写：按说话段（静音的反面）切
            regions = [r for r in info.get("regions") or []
                       if r["duration"] >= 0.8]
            if regions:
                for r in regions:
                    a = max(0.0, r["start"] - 0.05)
                    b = min(duration, r["end"] + 0.10)
                    clips.append({"srcStart": round(a, 3),
                                  "srcEnd": round(b, 3),
                                  "duration": round(b - a, 3),
                                  "reason": "说话段"})
                mode = "按停顿切"
            else:
                # 什么都没有：整条保留，不硬切
                clips = [{"srcStart": 0.0, "srcEnd": duration,
                          "duration": duration, "reason": "整条保留"}]
                mode = "整条保留"

        if not clips:
            return {"ok": False, "error": "没能生成片段"}

        cursor = 0.0
        for i, c in enumerate(clips):
            c["start"] = round(cursor, 3)
            c["speed"] = 1.0
            c["transitionIn"] = "cut"
            cursor += c["duration"]

        return {"ok": True, "mode": mode,
                "source": path, "fps": info["fps"],
                "width": info["width"], "height": info["height"],
                "hasAudio": info.get("hasAudio", True),
                "duration": round(cursor, 2), "clips": clips}

    def _apply_timeline(self, tl):
        """把引擎产出的时间线灌进文档（变成可编辑的多轨工程）。"""
        data = migrate_v1({"timeline": tl, "srcPath": tl.get("source"),
                           "refPath": tl.get("reference")})
        doc = Doc(data)
        doc.name = Path(tl.get("source") or "未命名").stem
        self.app.doc = doc
        self.app.timeline = legacy_timeline(doc)
        self._push()

    # ------------------------------------------------------------ 预览 / 导出

    def render_preview(self, max_width=1280):
        doc = self.doc
        problems = corerender.check(doc)
        if problems:
            return {"ok": False, "error": "；".join(problems)}
        out = self.tmpdir / f"preview_{doc.revision}.mp4"

        def job():
            try:
                corerender.preview(
                    doc, out, max_width=max_width,
                    on_progress=lambda f: self._progress(f * 100))
                self._progress(0)
                url = httpserver.url_for(out)
                self._js("RefCutUI.onPreview(" + json.dumps(url) + ")")
            except Exception as exc:
                self._err("预览渲染失败", exc)
                self._progress(0)
                self._js("RefCutUI.idle()")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    def preview(self):
        return self.render_preview()

    def proxy_url(self, asset_id=""):
        """预览代理：有就返回地址，没有就后台转，转完推给界面。"""
        from core import proxy as proxy_lib
        a = (self.doc.assets or {}).get(asset_id) or {}
        if not a or a.get("kind") == "audio":
            return {"ok": False, "error": "不是视频素材"}
        p = proxy_lib.ready(a)
        if p:
            return {"ok": True, "ready": True, "url": httpserver.url_for(p)}

        def done(out):
            if not out:
                return
            try:
                self._js("RefCutUI.onProxy(" + json.dumps(asset_id) + ","
                         + json.dumps(httpserver.url_for(out)) + ")")
            except Exception:
                pass

        proxy_lib.ensure(a, done)
        return {"ok": True, "ready": False}

    def open_external(self, url=""):
        """外链只交给系统浏览器，绝不让主窗口跳走。"""
        try:
            u = str(url or "").strip()
            if not re.match(r"^https?://", u, re.I):
                return {"ok": False, "error": "只允许 http/https 链接"}
            import webbrowser
            webbrowser.open(u)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def export(self, path=None, quality="high", open_after=True):
        """导出 mp4。quality: original / high / standard。

        open_after=False 给自动化 / 验收用：导完不拉起系统播放器，
        免得录屏或批量导出时弹窗、出声。
        """
        doc = self.doc
        problems = corerender.check(doc)
        if problems:
            return {"ok": False, "error": "；".join(problems)}
        if not path:
            path = self._ask_save("导出 mp4", f"{doc.name}.mp4", ".mp4", "MP4 视频")
        if not path:
            return None

        def job():
            try:
                corerender.render(doc, path, quality=quality,
                                  on_progress=lambda f: self._progress(f * 100))
                self._progress(0)
                self._js("RefCutUI.toast(" + json.dumps(
                    f"导出完成：{Path(path).name}", ensure_ascii=False) + ")")
                if open_after:
                    try:
                        os.startfile(path)
                    except Exception:
                        pass
            except Exception as exc:
                self._err("导出失败", exc)
                self._progress(0)

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True, "path": str(path)}

    def frame(self, t):
        """老接口：按原片时间抽一帧。"""
        src = getattr(self.app, "src_path", None)
        if not src:
            return ""
        try:
            return coremedia.frame_at(src, t)
        except Exception:
            return ""

    def seek(self, t):
        return True

    # ------------------------------------------------------------ 工程

    def new_project(self):
        """新建工程：立刻起个唯一名字并落盘。

        以前这里只把内存里的 Doc 换掉，既不落盘也不登记 —— 用户点「新建项目」、
        剪两下、返回首页，项目卡片根本没有，磁盘上也找不到，看着就像丢了。
        自动保存还会因为名字都叫「未命名项目」而全部撞同一个文件。

        现在：
          · 名字带时间戳，天然唯一
          · 立刻写进 %LOCALAPPDATA%/RefCut/projects/*.refcut
          · saver 同步改名并立刻写一次自动存档
          · 返回里带 path，前端能直接把它登记成项目卡片
        """
        stamp = time.strftime("%m-%d %H-%M")
        name = f"新项目 {stamp}"
        base = persist.projects_dir()
        path = base / f"{name}.refcut"
        # 同一分钟内连点两次：加序号，别覆盖上一个
        n = 2
        while path.exists():
            path = base / f"{name} ({n}).refcut"
            n += 1

        doc = Doc()
        doc.name = path.stem
        self.app.doc = doc
        self.app.project_path = str(path)
        self.app.src_path = ""
        self.app.ref_path = ""
        self.app.timeline = legacy_timeline(doc)

        try:
            doc.save(path)
        except Exception as exc:
            self._err("新工程落盘失败", exc)

        if self.app.saver:
            self.app.saver.name = doc.name
            self.app.saver.mark_saved()
            self.app.saver.write_now()

        return {"ok": True, "path": str(path),
                **_payload_merge(self._payload())}

    def list_projects(self):
        """磁盘上的工程列表（projects/ 目录）。

        前端的「最近项目」是 localStorage，清缓存 / 换 WebView2 配置就没了；
        磁盘上的 .refcut 才是真的。首页把两边合起来显示。
        """
        items = persist.list_projects()
        return {"ok": True, "items": items,
                "dir": str(persist.projects_dir())}

    def save_project(self):
        doc = self.doc
        # 已经有工程文件就直接覆盖同名：AI 改完 / 用户按 Ctrl+S 都不该再弹一次
        # 保存对话框（以前每次都弹，坐标一偏就把文件存到别处，看起来就是「没保存」）。
        out = getattr(self.app, "project_path", "") or ""
        if not out:
            out = self._ask_save("保存工程", f"{doc.name or '未命名项目'}.refcut",
                                 ".refcut", "RefCut 工程")
            if not out:
                return None
        doc.name = Path(out).stem
        doc.save(out)
        self.app.project_path = out

        # 手动保存后：清自动保存、留一份历史备份
        if self.app.saver:
            self.app.saver.name = doc.name
            self.app.saver.mark_saved()
            self.app.saver.discard()
        persist.make_backup(doc.snapshot(), doc.name)

        return {"ok": True, "path": out, "name": doc.name,
                **_payload_merge(self._payload())}

    def open_project(self):
        wv = self._wv()
        path = ""
        if wv is not None and self.window is not None:
            try:
                res = self.window.create_file_dialog(
                    wv.OPEN_DIALOG, allow_multiple=False,
                    file_types=("RefCut 工程 (*.refcut)", "所有文件 (*.*)"))
                if res:
                    path = str(res if isinstance(res, str) else res[0])
            except Exception:
                path = ""
        if not path:
            path = dialogs.open_file(
                "打开工程", [("RefCut 工程", "*.refcut"), ("所有文件", "*.*")])
        if not path:
            return None
        return self._load_path(path)

    def open_project_path(self, path):
        return self._load_path(path)

    def _load_path(self, path):
        try:
            doc = Doc.from_file(path)
        except Exception as exc:
            self._err("打开工程失败", exc)
            return None
        self.app.doc = doc
        self.app.project_path = str(path)
        first = next((a for a in doc.assets.values() if a.get("path")), None)
        self.app.src_path = (first or {}).get("path", "")
        self.app.ref_path = next((a.get("path") for a in doc.assets.values()
                                  if a.get("role") == "reference"), "")
        self.app.timeline = legacy_timeline(doc)
        return {"ok": True, **_payload_merge(self._payload())}

    def export_project(self):
        """把时间线导出成 film.html 工程文件夹。"""
        tl = legacy_timeline(self.doc)
        if not tl.get("clips") or not tl.get("source"):
            return None
        base = self._ask_dir("选一个文件夹导出工程")
        if not base:
            return None
        try:
            out = Path(base) / "RefCut工程"
            r = filmhtml.export_project(tl, out, tl["source"], tl.get("reference"),
                                        title=self.doc.name)
            if r.get("ok"):
                self.app.film_path = r["film"]
            return r
        except Exception as exc:
            self._err("导出工程失败", exc)
            return None

    def import_film(self, path=""):
        """把网页工程（film.html）读回时间线。

        只替换视频主轨和音频轨；字幕轨留着，免得把已经排好的台词冲掉。
        读的是标签属性，人改 HTML、Agent 改 HTML 都算数。
        """
        p = str(path or "")
        if not p:
            files = self._ask_files("选一个 film.html")
            if not files:
                return None
            p = files[0]
        src = Path(p)
        if src.is_dir():
            src = src / "film.html"
        if not src.exists():
            return {"ok": False, "error": "找不到 film.html"}
        try:
            text = src.read_text(encoding="utf-8")
            parsed = filmhtml.parse_film(text)
            r = filmhtml.apply_to_doc(self.doc, parsed, base_dir=src.parent)
            if not r.get("ok"):
                return {"ok": False, "error": r.get("error") or "这段代码里没有片段"}
            self.app.timeline = legacy_timeline(self.doc)
            return {"ok": True, "imported": r["imported"], "audio": r["audio"],
                    "pages": r["pages"],
                    **_payload_merge(self._payload())}
        except Exception as exc:
            self._err("导入网页工程失败", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------ 剪映草稿

    def import_jianying(self, path=""):
        """选一个剪映草稿目录，读回当前工程（替换时间线）。

        path 非空时不弹框，直接读那个目录/文件。
        """
        try:
            from core import jianying
        except Exception as exc:
            self._err("剪映模块没加载上", exc)
            return {"ok": False, "error": str(exc)}
        target = str(path or "").strip()
        if not target:
            # 先选目录（剪映一个草稿 = 一个文件夹），取消再退回选文件
            target = self._ask_dir("选择剪映草稿文件夹")
            if not target:
                paths = self._ask_files("或选草稿里的 draft_info.json")
                if not paths:
                    return None
                target = paths[0]
        r = jianying.load(target)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "读不了这个草稿"}
        try:
            res = jianying.to_doc(r["data"])
        except Exception as exc:
            self._err("剪映草稿转工程失败", exc)
            return {"ok": False, "error": str(exc)}
        if not res.get("imported"):
            return {"ok": False,
                    "error": "草稿里没有能用的片段（原片可能已经不在原路径）"}
        with self._lock:
            doc = res["doc"]
            doc.name = r.get("name") or doc.name
            self.app.doc = doc
            self.app.project_path = ""
            first = next((a for a in doc.assets.values() if a.get("path")), None)
            self.app.src_path = (first or {}).get("path", "")
            self.app.timeline = legacy_timeline(doc)
            self._push()
        return {"ok": True, "name": doc.name,
                "imported": res["imported"], "skipped": res["skipped"],
                **_payload_merge(self._payload())}

    def export_jianying(self, register=True):
        """导出成剪映草稿目录。

        剪映的 Timelines/<id>/draft_content.json 接受明文 JSON（逆向报告 §3.5 实测），
        所以这里直接写明文，不走它自己的加密。
        """
        from core import jianying
        if not self.doc.clips:
            return {"ok": False, "error": "时间线是空的"}
        base = self._ask_dir("选一个文件夹放剪映草稿")
        if not base:
            return None
        try:
            name = self.doc.name or "RefCut草稿"
            out = Path(base) / name
            cover = ""
            try:
                first = next((a for a in self.doc.assets.values()
                              if a.get("path") and a.get("kind") != "audio"), None)
                if first:
                    cover = jianying.make_cover(first["path"],
                                                Path(base) / "_cover.jpg", 0.5)
            except Exception:
                cover = ""
            r = jianying.export(self.doc, out, name=name, cover=cover)
            if r.get("ok"):
                try:
                    d = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut"
                    d.mkdir(parents=True, exist_ok=True)
                    (d / "last_draft.txt").write_text(str(out), encoding="utf-8")
                except OSError:
                    pass
            if r.get("ok") and register:
                reg = jianying.register(r["path"], name)
                r["registered"] = bool(reg.get("ok"))
                if not reg.get("ok"):
                    r["register_error"] = reg.get("error")
            return r
        except Exception as exc:
            self._err("导出剪映草稿失败", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _export_nle(self, mod_name, ext, desc, title):
        """通用：把当前时间线导成别的剪辑软件能读的工程文件。"""
        if not self.doc.clips:
            return {"ok": False, "error": "时间线是空的"}
        out = self._ask_save(title, f"{self.doc.name or '未命名项目'}{ext}", ext, desc)
        if not out:
            return None
        try:
            mod = __import__(f"core.{mod_name}", fromlist=["export"])
            return mod.export(self.doc, out, name=self.doc.name or None)
        except Exception as exc:
            self._err(f"{title}失败", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def export_fcpxml(self):
        """导出 FCPXML 1.9（Final Cut Pro / 达芬奇 / Premiere）。"""
        return self._export_nle("fcpxml", ".fcpxml", "FCPXML", "导出 FCPXML")

    def export_otio(self):
        """导出 OpenTimelineIO（达芬奇及支持 OTIO 的工具）。"""
        return self._export_nle("otio", ".otio", "OpenTimelineIO", "导出 OTIO")

    def export_xmeml(self):
        """导出 FCP7 XML（Premiere / 达芬奇旧版 / Vegas）。"""
        return self._export_nle("xmeml", ".xml", "Premiere XML", "导出 Premiere XML")

    def _last_draft(self):
        try:
            d = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut"
            p = d / "last_draft.txt"
            if p.exists():
                return p.read_text(encoding="utf-8").strip()
        except OSError:
            pass
        return ""

    def sync_jianying(self, path=""):
        """把剪映里改完的草稿同步回来（覆盖当前项目的轨道和片段）。"""
        from core import jianying
        p = str(path or "").strip() or self._last_draft()
        if not p or not Path(p).exists():
            p = self._ask_dir("选剪映里刚剪过的那份草稿文件夹")
            if not p:
                return None
        r = jianying.load(p)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error"),
                    "encrypted": bool(r.get("encrypted"))}
        backup = ""
        try:
            import time as _t
            d = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut" / "backups"
            d.mkdir(parents=True, exist_ok=True)
            backup = str(d / (_t.strftime("before-sync-%Y%m%d-%H%M%S") + ".refcut"))
            Path(backup).write_text(json.dumps(self.doc.snapshot(), ensure_ascii=False),
                                    encoding="utf-8")
        except Exception:
            backup = ""
        try:
            with self._lock:
                res = jianying.sync(r["data"], self.doc)
                first = next((a for a in self.doc.assets.values() if a.get("path")), None)
                self.app.src_path = (first or {}).get("path", "")
                self.app.timeline = legacy_timeline(self.doc)
                self._push()
            stats = res.get("stats") or {}
            return {"ok": True, "path": r.get("path"), "backup": backup, **stats,
                    **_payload_merge(self._payload())}
        except Exception as exc:
            self._err("同步剪映草稿失败", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def asr_models(self):
        """本地模型清单：谁家的、多大、装没装。"""
        from core import models as m
        return m.status()

    def asr_ensure(self, mid):
        """下载 / 补齐某个模型（界面只显示一句进度）。"""
        from core import models as m

        def say(msg):
            try:
                self._js("window.transcribeProgress && window.transcribeProgress(%s)"
                         % json.dumps(msg, ensure_ascii=False))
            except Exception:
                pass
        try:
            return m.ensure(mid, progress=say)
        except Exception as exc:
            self._err(f"下载模型失败：{mid}", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def asr_engine(self):
        """当前转写引擎（auto / sensevoice / paraformer / whisper-turbo）。"""
        from core import asr
        return {"ok": True, "engine": asr.default_size(), "models": self.asr_models()}

    def set_asr_engine(self, name):
        """写进 RefCut\\AsrModel.txt，下次转写就用它。"""
        name = str(name or "auto").strip().lower()
        if name not in ("auto", "sensevoice", "paraformer", "whisper-turbo",
                        "whisper-gpu"):
            return {"ok": False, "error": "不认识的引擎"}
        d = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RefCut"
        try:
            d.mkdir(parents=True, exist_ok=True)
            (d / "AsrModel.txt").write_text(name, encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "engine": name}

    def hf_status(self):
        """HyperFrames 能不能用。不能用也不影响剪片，只是没有 HTML 动效。"""
        try:
            from core import hyperframes as hf
            ok, why = hf.available()
            return {"ok": bool(ok), "why": why}
        except Exception as exc:
            return {"ok": False, "why": f"{type(exc).__name__}: {exc}"}

    def render_title(self, text, sub="", seconds=3.0, tag="", at=None):
        """把一句标题渲染成 mp4，落到「标题」轨（V2）上。"""
        if not self.doc:
            return {"ok": False, "error": "还没有打开工程"}
        text = str(text or "").strip()
        if not text:
            return {"ok": False, "error": "标题不能空着"}
        try:
            from core import hyperframes as hf
            ok, why = hf.available()
            if not ok:
                return {"ok": False, "error": why}
            dur = max(1.0, min(20.0, float(seconds or 3.0)))
            w = int(self.doc.width or 1920)
            h = int(self.doc.height or 1080)
            fps = int(round(float(self.doc.fps or 30)))
            r = hf.render_title(text, sub=sub or "", seconds=dur,
                                width=w, height=h, fps=fps, tag=tag or "")
            if not r.get("ok"):
                return r
            path = r["path"]
            asset = self.doc.add_asset(path, coremedia.info(path))
            track = None
            for tk in self.doc.tracks:
                if tk.get("kind") == "video" and tk.get("name") == "标题":
                    track = tk
                    break
            if not track:
                track = self.doc.add_track("video", "标题")
            start = None
            if at not in (None, ""):
                try:
                    start = max(0.0, float(at))
                except (TypeError, ValueError):
                    start = None
            if start is None:
                start = float(self.doc.duration())
            self.doc.add_clips([{
                "assetId": asset["id"], "srcStart": 0, "srcEnd": dur,
                "duration": dur, "reason": text,
            }], track=track["id"], start=start)
            self.app.timeline = legacy_timeline(self.doc)
            return {"ok": True, "path": path, "track": track["id"],
                    "start": start, "seconds": dur, "elapsed": r.get("elapsed"),
                    **_payload_merge(self._payload())}
        except Exception as exc:
            self._err("生成标题动画失败", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def library(self):
        """素材库清单：转场 / 滤镜 / 特效。"""
        from core import library as lib
        return lib.catalog()

    def film_preview(self):
        app = self.app
        film = getattr(app, "film_path", None)
        if not film or not Path(film).exists():
            tl = legacy_timeline(self.doc)
            if not tl.get("clips") or not tl.get("source"):
                return ""
            try:
                out = self.tmpdir / "preview_project"
                r = filmhtml.export_project(tl, out, tl["source"],
                                            tl.get("reference"), title="预览")
                if not r.get("ok"):
                    return ""
                film = r["film"]
                app.film_path = film
            except Exception:
                return ""
        player = self.tmpdir / "player.html"
        player.write_text(filmhtml.html_player_page(film), encoding="utf-8")
        return httpserver.url_for(player)

    def workspace(self):
        app = self.app
        if not self.doc.clips:
            return None
        base = self._ask_dir("选一个文件夹放工程")
        if not base:
            return None
        try:
            ws_root = workspace.default_root(base, self.doc.name or "我的剪辑")
            ws = workspace.Workspace(ws_root, self.doc.name or "我的剪辑")
            ws.create(getattr(app, "src_path", ""), legacy_timeline(self.doc),
                      getattr(app, "ref_path", None))
            app.ws = ws
            app.ws_root = ws_root
            self._start_ws_poll(ws, ws_root)
            return str(ws_root)
        except Exception as exc:
            self._err("建立工作区失败", exc)
            return None

    def _start_ws_poll(self, ws, root):
        app = self.app

        def loop():
            while True:
                time.sleep(1.5)
                try:
                    tl, handled = ws.poll(getattr(app, "src_path", ""),
                                          legacy_timeline(app.doc))
                    if handled:
                        doc = Doc(migrate_v1({"timeline": tl,
                                              "srcPath": getattr(app, "src_path", "")}))
                        app.doc = doc
                        self._push()
                        ok = sum(1 for h in handled if h.get("ok"))
                        self._js("RefCutUI.toast(" + json.dumps(
                            f"Agent 改完了：{ok} 单成功", ensure_ascii=False) + ")")
                except Exception:
                    pass

        threading.Thread(target=loop, daemon=True).start()

    # ------------------------------------------------------------ Agent

    # ------------------------------------------------------------ MCP 接入

    def poll_mcp(self):
        """前端定时调：执行外部 Agent 提交的操作，返回执行结果。"""
        results = self._drain_mcp_ops()
        return {"ok": True, "applied": len(results), "results": results}

    # ------------------------------------------------------------ 动效模板

    def templates(self):
        """列出内置的 .motion 模板。"""
        try:
            base = _templates_dir()
            if not base.exists():
                return {"ok": True, "items": []}
            items = []
            for d in sorted(base.iterdir()):
                if not d.is_dir():
                    continue
                mf_path = d / "motion.json"
                if not mf_path.exists():
                    continue
                try:
                    mf = motion.read_manifest(d)
                except Exception:
                    continue
                if motion.kind_of(mf) != "template":
                    continue
                tpl = mf.get("template") or {}
                guide = motion.read_guide(d, mf) or {}
                items.append({
                    "id": tpl.get("id"),
                    "name": tpl.get("name"),
                    "version": tpl.get("version"),
                    "description": tpl.get("description", ""),
                    "purpose": guide.get("purpose", ""),
                    "dir": str(d),
                    "entry": str(motion.find_entry(d, mf) or ""),
                    "output": mf.get("output") or {},
                    "params": motion.read_params_schema(d, mf),
                    "preset": motion.default_preset(d, mf),
                })
            return {"ok": True, "items": items}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "items": []}

    def add_page_clip(self, template_id, at=None, duration=None, params=None,
                      track="V1"):
        """把一个动效页放到时间线上。"""
        try:
            r = self.templates()
            tpl = next((x for x in r.get("items", [])
                        if x.get("id") == template_id), None)
            if not tpl:
                return {"ok": False, "error": f"没有这个模板：{template_id}"}

            entry = tpl["entry"]
            if not entry:
                return {"ok": False, "error": "模板没有入口页面"}

            info = motion.page_info(entry)
            dur = float(duration or info.get("duration") or 3.0)
            start = float(at if at is not None else self.doc.duration())
            p = dict(tpl.get("preset") or {})
            if params:
                p.update(params)

            self.doc.add_clips([{
                "page": entry, "srcStart": 0, "srcEnd": dur,
                "duration": dur, "pageParams": p,
                "reason": tpl.get("name", ""),
            }], track=track, start=start)
            return {"ok": True, **_payload_merge(self._payload())}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def lint_check(self):
        """跑一遍检查。"""
        try:
            rep = lint.check_doc(self.doc)
            return {"ok": True, **rep.to_dict(), "text": rep.summary()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def page_preview(self, template_id):
        """返回模板入口页的 URL，给界面 iframe 预览。"""
        try:
            r = self.templates()
            tpl = next((x for x in r.get("items", [])
                        if x.get("id") == template_id), None)
            if not tpl or not tpl.get("entry"):
                return ""
            return httpserver.url_for(tpl["entry"])
        except Exception:
            return ""

    @staticmethod
    def _mcp_cache_drop():
        """连接/断开后缓存立即失效，下次打开面板就是新状态。"""
        try:
            with _MCP_CACHE_LOCK:
                _MCP_CACHE["data"] = None
                _MCP_CACHE["at"] = 0.0
        except Exception:
            pass


    def mcp_state(self, agent_id=""):
        """返回某个 Agent 的当前连接状态（毫秒级，纯读配置）。"""
        try:
            cfgs = mcp_register.read_config_status()
            if agent_id:
                c = cfgs.get(agent_id) or {}
                return {"ok": True, "id": agent_id,
                        "configured": bool(c.get("configured")),
                        "path": c.get("path", "")}
            return {"ok": True, "items": {k: {"configured": bool(v.get("configured")),
                                               "path": v.get("path", "")}
                                     for k, v in cfgs.items()}}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def mcp_detect(self):
        """检测装了哪些 Agent。

        连接面板点开就要有反应：先返回缓存/本地探测结果，
        `mcp list` 这种要起子进程的活放后台刷新，绝不让界面等。
        """
        now = time.time()
        with _MCP_CACHE_LOCK:
            fresh = (_MCP_CACHE["data"] is not None
                     and now - _MCP_CACHE["at"] < 90)
            busy = _MCP_CACHE["busy"]
            cached = _MCP_CACHE["data"]
            if not fresh and not busy:
                _MCP_CACHE["busy"] = True

                def refresh():
                    try:
                        data = self._mcp_detect_now()
                        with _MCP_CACHE_LOCK:
                            _MCP_CACHE["data"] = data
                            _MCP_CACHE["at"] = time.time()
                    except Exception:
                        pass

                    finally:
                        with _MCP_CACHE_LOCK:
                            _MCP_CACHE["busy"] = False

                threading.Thread(target=refresh, daemon=True).start()

        if cached is not None:
            return cached
        return self._mcp_detect_quick()

    def _mcp_detect_quick(self):
        """不等子进程：只看装了没、配置文件写没写。毫秒级。"""
        try:
            agents = mcp_register.detect()
            cfgs = mcp_register.read_config_status()
            for k, v in agents.items():
                if k in cfgs:
                    v["configPath"] = cfgs[k]["path"]
                    v["configured"] = cfgs[k]["configured"]
                    if cfgs[k]["configured"]:
                        v["connected"] = True
            agents["generic"] = {
                "label": "其他桌面 Agent（通用配置）",
                "installed": True,
                "connected": cfgs.get("generic", {}).get("configured", False),
                "configPath": cfgs.get("generic", {}).get("path", ""),
                "path": cfgs.get("generic", {}).get("path", ""),
            }
            return {"ok": True, "pending": True, "agents": agents,
                    "toolCount": len(__import__("mcp_server").TOOLS)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _mcp_detect_now(self):
        """检测装了哪些 Agent，以及配没配好。

        两条路都查：
          - CLI 注册（claude mcp add）
          - 配置文件（桌面版直接改 json/toml）
        """
        try:
            agents = mcp_register.detect()
            st = mcp_register.status()
            cfgs = mcp_register.read_config_status()
            for k, v in agents.items():
                v.update(st.get(k, {}))
                if k in cfgs:
                    v["configPath"] = cfgs[k]["path"]
                    v["configured"] = cfgs[k]["configured"]
                    if cfgs[k]["configured"]:
                        v["connected"] = True
            # 通用配置（给没有 CLI 的桌面 Agent）
            agents["generic"] = {
                "label": "其他桌面 Agent（通用配置）",
                "installed": True,
                "connected": cfgs.get("generic", {}).get("configured", False),
                "configPath": cfgs.get("generic", {}).get("path", ""),
                "path": cfgs.get("generic", {}).get("path", ""),
            }
            return {"ok": True, "agents": agents,
                    "launcher": str(mcp_register.launcher_path()),
                    "launcherContents": mcp_register.build_launcher_contents(
                        mcp_register.get_server_launch(), "claude_code"),
                    "instructionsLength": len(
                        __import__("mcp_server").INSTRUCTIONS),
                    "toolCount": len(__import__("mcp_server").TOOLS)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def mcp_write_config(self, agent_id):
        """直接写配置文件（桌面版没有 CLI 时用）。"""
        try:
            return mcp_register.write_config(agent_id)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def mcp_connect(self, agent_id):
        """把 RefCut 注册到指定 Agent（照 ChatCut 的 mcp add）。

        注册要起 CLI 子进程（`codex mcp add` / `claude mcp add`），
        实测 2–3 秒，慢的机器上十几秒。以前这里是同步返回：JS 那边
        await 住，整个面板的按钮全部失灵，用户看到的就是"点了没反应、
        转圈转到超时"。现在改成后台线程 + 事件回推，界面立刻拿到
        {pending:true}，完成后由 RefCutUI.mcpResult 收口。
        """
        def job():
            try:
                res = mcp_register.connect(agent_id)
            except Exception as exc:
                res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            self._mcp_cache_drop()
            self._js("RefCutUI.mcpResult(" + json.dumps(
                {"id": agent_id, **res}, ensure_ascii=False) + ")")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True, "id": agent_id}

    def mcp_disconnect(self, agent_id):
        """断开也走后台：`mcp remove` 一样要起子进程，实测 2 秒以上。"""
        def job():
            try:
                res = mcp_register.disconnect(agent_id)
            except Exception as exc:
                res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            self._mcp_cache_drop()
            self._js("RefCutUI.mcpResult(" + json.dumps(
                {"id": agent_id, "off": True, **res}, ensure_ascii=False) + ")")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True, "id": agent_id, "off": True}


    def mcp_manual(self):
        try:
            return {"ok": True, "items": mcp_register.manual_commands()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def test_agent(self, who=""):
        """真的发一句话过去，看这个 Agent 能不能用。"""
        import cli_agent
        clis = cli_agent.find_cli()
        # 以前这里写的是 path = path or ...，path 从来没定义过 →
        # 点一下「测试连接」就 NameError，界面上就是"点了没反应 / 一直转圈"。
        # who 可能是界面上的 agent id（codex-acp / claude-acp / magpie-acp…），
        # 也可能带模型（codex-acp:xxx）。按 base 映射到 cli_agent 的显示名。
        base = str(who or "").split(":", 1)[0]
        by_id = {"codex-acp": "Codex", "claude-acp": "Claude Code",
                 "hermes-acp": "Hermes Agent"}
        path = (clis.get(by_id.get(base, "")) or clis.get(who)
                or (next(iter(clis.values())) if clis else None))
        if not path:
            return {"ok": False, "error": "没找到本机的 Codex 或 Claude Code"}

        def job():
            self._js("RefCutUI.agentEvent(" + json.dumps(
                {"type": "status", "text": "测试连接中……"}, ensure_ascii=False) + ")")
            # 这个线程以前没有 try：探测里任何异常都会让线程静默死掉，
            # 界面永远收不到结果 —— 就是「点了测试连接，一点反应都没有」。
            try:
                # 只问版本（本地、<1 秒）。真发一句话要 20 秒以上。
                ok, msg = cli_agent.probe_cli(path, timeout=6)
            except Exception as exc:
                ok, msg = False, f"{type(exc).__name__}: {exc}"
            self._js("RefCutUI.testResult(" + json.dumps(
                {"ok": bool(ok), "name": who or Path(path).stem, "message": str(msg)},
                ensure_ascii=False) + ")")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    def list_agents(self):
        """本机 Agent 目录（移植 ChatCut 的 ACP 扫描规则）。

        返回每项 {id,label,desc,cli,available,path,version}，前端按 ChatCut 的
        选择器渲染：已装的亮、没装的灰、点一下切换。
        """
        try:
            from core import agent_registry
            return agent_registry.scan()
        except Exception:
            import cli_agent
            return [{"id": k, "label": k, "desc": "", "cli": k,
                     "available": True, "path": v, "version": ""}
                    for k, v in cli_agent.find_cli().items()]

    def agents_scan(self, deep=False):
        """重新扫一遍；deep=True 时顺带跑 --version（慢，手动刷新用）。"""
        try:
            from core import agent_registry
            return {"ok": True, "agents": agent_registry.scan(bool(deep))}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "agents": []}

    _acp = None

    def _acp_chat(self, model, emitter):
        """同一个模型就复用同一个 ACP 进程，不每次冷启动。"""
        from core import acp_agent
        cur = type(self)._acp
        if cur is not None and getattr(cur, "model", "") == (model or ""):
            cur.doc = self.doc
            cur.on_event = emitter
            return cur
        if cur is not None:
            try:
                # 换模型要真的释放旧会话：只 cancel 会把 codex-acp 和它
                # 拉起的 MCP 子进程留在后台，切几次模型就攒一堆。
                cur.close()
            except Exception:
                pass
        ag = acp_agent.AcpChat(self.doc, model=model or None, on_event=emitter)
        type(self)._acp = ag
        return ag

    def _autosave_now(self):
        """Agent 改完就把同名工程写回磁盘。

        以前只有 self._push()：新文档推到界面、内存里也对，但文件还是旧的。
        用户关掉重开，AI 那一刀的成果就没了——看起来像「AI 根本没改工程」。
        """
        path = getattr(self.app, "project_path", "") or ""
        if not path:
            return
        try:
            self.doc.save(path)
            if self.app.saver:
                self.app.saver.name = self.doc.name
                self.app.saver.mark_saved()
                self.app.saver.discard()
        except Exception as exc:
            self._err("工程没能写回磁盘", exc)

    def agent_send(self, text, who=""):
        """对话里的一句话 → 内核 Agent 改时间线。"""
        if not (text or "").strip():
            return {"ok": False}
        who = who or ""
        # who 可以带模型：magpie:ag/agnes-3.0-flash（HTTP）或
        # codex-acp:workbuddy-ai/deepseek-v4.1-flash-sg（CLI + -m）。
        model = who.split(":", 1)[1] if ":" in who else ""
        path = None
        try:
            from core import agent_registry
            path = agent_registry.resolve(who) if who else None
        except Exception:
            path = None
        if not path:
            clis = {}
            try:
                import cli_agent
                clis = cli_agent.find_cli()
            except Exception:
                pass
            path = clis.get(who) or (next(iter(clis.values())) if clis else None)

        def job():
            if not path:
                ok, note = coreagent.rule_edit(self.doc, text)
                self._js("RefCutUI.agentEvent(" + json.dumps(
                    {"type": "reply", "text": note or
                     "没找到本机 Agent（Codex / Claude Code / 豆包）。"}, ensure_ascii=False) + ")")
                if ok:
                    self._push()
                    self._autosave_now()
                self._js("RefCutUI.agentDone()")
                return
            try:
                emitter = lambda e: self._js(
                    "RefCutUI.agentEvent("
                    + json.dumps(e, ensure_ascii=False) + ")")
                base = str(who or "").split(":", 1)[0]
                if str(path).startswith("magpie://"):
                    from core import magpie_agent
                    ag = magpie_agent.MagpieAgent(
                        self.doc, model=model or None, on_event=emitter)
                elif base == "codex-acp":
                    # Codex 走 ACP（和 ChatCut 一样的协议）：常驻进程 + 逐字流式
                    ag = self._acp_chat(model, emitter)
                else:
                    ag = coreagent.Agent(self.doc, cli_path=path, who=who,
                                         on_event=emitter, model=model or None)
                self.agent = ag
                # 让 transcribe 这类慢工具能把进度推给界面
                ag.context = {"progress": lambda m: self._js(
                    "RefCutUI.agentEvent(" + json.dumps(
                        {"type": "status", "text": m}, ensure_ascii=False) + ")")}
                try:
                    from core import skills as skill_lib
                    coreagent.set_skill_block(
                        skill_lib.prompt_for(skill_lib.match(text)))
                except Exception:
                    coreagent.set_skill_block("")
                try:
                    from core import rules as rule_lib
                    from core import memstore
                    _scope = getattr(self.app, "project_path", "") or ""
                    coreagent.set_base_block(rule_lib.base_rules())
                    # 用户当轮随口立的规矩先记下来，再拼提示词，同一轮就能用上
                    try:
                        memstore.capture_from_user(text, _scope)
                    except Exception:
                        pass
                    coreagent.set_memory_block(rule_lib.memory_block(_scope))
                except Exception:
                    coreagent.set_base_block("")
                    coreagent.set_memory_block("")
                res = ag.chat(text)
                # 兜底：模型说没工具 / 没动手，但用户给了起止秒数要剪 —— 按原话真剪
                if not (res.get("ops") or []):
                    try:
                        cut = coreagent.rule_cut_ranges(self.doc, text)
                    except Exception:
                        cut = None
                    if cut:
                        self._js("RefCutUI.agentEvent(" + json.dumps(
                            {"type": "tool", "name": "cut_ranges", "args": {}},
                            ensure_ascii=False) + ")")
                        self._js("RefCutUI.agentEvent(" + json.dumps(
                            {"type": "tool_done", "name": "cut_ranges", **cut},
                            ensure_ascii=False) + ")")
                        res["ops"] = [{"name": "cut_ranges", "args": {},
                                       "result": cut}]
                        res["reply"] = ((res.get("reply") or "").strip()
                                        + "\n\n" + cut["text"]).strip()
                        self._push()
                # 永远要有回声：空回复会让界面看起来"根本没回我"
                reply_text = (res.get("reply") or "").strip() or "Agent 这一轮没有返回内容。"
                # 记忆：每轮落一条流水；Agent 写了「经验：」再落一条经验
                try:
                    from core import rules as rule_lib
                    project = getattr(self.app, "project_path", "") or ""
                    rule_lib.log_run(text, reply_text, res.get("ops") or [], project)
                    lesson = rule_lib.extract_lesson(reply_text)
                    if lesson:
                        rule_lib.remember(lesson, project=project)
                    pref = rule_lib.extract_pref(reply_text)
                    if pref:
                        rule_lib.add_pref(pref, project=project)
                except Exception:
                    pass
                ev = {"type": "reply", "text": reply_text}
                if not res.get("ok"):
                    ev["error"] = True
                    ev["hint"] = res.get("hint", "")
                self._js("RefCutUI.agentEvent(" + json.dumps(
                    ev, ensure_ascii=False) + ")")
                if res.get("ops"):
                    self._push()
                    self._autosave_now()
                self._js("RefCutUI.agentDone()")
            except Exception as exc:
                self._err("Agent 出错", exc)
                self._js("RefCutUI.agentDone()")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    # ------------------------------------------------------------ 崩溃恢复

    def recoverable(self):
        """启动时问界面：有没有上次没保存的工程。"""
        items = persist.find_recoverable()
        for it in items:
            it["ageText"] = persist.human_age(it["age"])
        return {"ok": True, "items": items}

    def recover(self, path):
        """恢复一个自动保存。"""
        data = persist.load_recoverable(path)
        if not data:
            return {"ok": False, "error": "这个自动保存读不出来"}
        try:
            self.app.doc = Doc(data)
            if self.app.saver:
                self.app.saver.name = self.app.doc.name or "未命名项目"
                self.app.saver.mark_saved()
            return {"ok": True, **_payload_merge(self._payload())}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def discard_recovery(self, path):
        persist.discard_recoverable(path)
        return {"ok": True}

    def backups(self):
        return {"ok": True, "items": persist.list_backups(self.doc.name)}

    def app_info(self):
        """关于页：版本、数据目录、日志。"""
        return {
            "ok": True,
            "name": "RefCut",
            "version": __import__("version").APP_VERSION,
            "build": __import__("version").APP_BUILD,
            "copyright": __import__("version").APP_COPYRIGHT,
            "dataDir": str(persist.data_root()),
            "logDir": str(persist.log_dir()),
            "backupDir": str(persist.backup_dir()),
            "autosaveDir": str(persist.autosave_dir()),
            "logs": persist.recent_logs(),
            "python": sys.version.split()[0],
        }

    def open_data_dir(self, which="data"):
        d = {"data": persist.data_root(), "log": persist.log_dir(),
             "backup": persist.backup_dir()}.get(which, persist.data_root())
        try:
            os.startfile(str(d))
            return {"ok": True}
        except Exception:
            return {"ok": False}

    def transcribe(self, asset_id=""):
        """界面上直接点「听台词」。"""
        from core import asr
        self._asr_cancel = threading.Event()
        cancel_ev = self._asr_cancel

        def job():
            try:
                a = self.doc.assets.get(asset_id) if asset_id else None
                if not a:
                    a = next((x for x in self.doc.assets.values()
                              if x.get("hasAudio")), None)
                if not a:
                    self._js("RefCutUI.transcribeDone(" + json.dumps(
                        {"ok": False, "error": "没有带声音的素材"},
                        ensure_ascii=False) + ")")
                    return

                def prog(msg):
                    self._js("RefCutUI.transcribeProgress(" + json.dumps(
                        msg, ensure_ascii=False) + ")")

                r = asr.transcribe(a["path"], progress=prog,
                                   cancel=cancel_ev.is_set)
                if r.get("ok"):
                    a["transcript"] = r["segments"]
                    self.doc._touch()
                    self._push()
                self._js("RefCutUI.transcribeDone(" + json.dumps(
                    {"ok": r.get("ok", False),
                     "count": len(r.get("segments", [])),
                     "cancelled": bool(r.get("cancelled")),
                     # cached 以前在这里被吃掉：后端 asr 明明标了命中缓存，
                     # 界面却当普通结果处理，秒出看着像造假。现在原样透传。
                     "cached": bool(r.get("cached")),
                     "engine": r.get("engine") or r.get("size") or "",
                     "modelSize": r.get("size") or "",
                     "vramMB": r.get("vramMB"),
                     "fallbackReason": r.get("fallbackReason") or "",
                     "name": a.get("name", ""),
                     "error": r.get("error", "")}, ensure_ascii=False) + ")")
            except Exception as exc:
                self._err("转录失败", exc)
                self._js("RefCutUI.transcribeDone({\"ok\":false})")

        threading.Thread(target=job, daemon=True).start()
        return {"ok": True, "pending": True}

    def cancel_transcribe(self):
        """取消正在跑的转录。线程会在下一句处停下。"""
        ev = self._asr_cancel
        if ev is not None:
            ev.set()
        return {"ok": True}

    def transcript(self, asset_id=""):
        """读某条素材的台词。"""
        a = self.doc.assets.get(asset_id) if asset_id else None
        if not a:
            a = next((x for x in self.doc.assets.values()
                      if x.get("transcript")), None)
        if not a:
            return {"ok": False, "segments": []}
        segs = a.get("transcript") or []
        path = a.get("path") or ""
        # 老工程里的台词没有男女声：后台补一次，算完让界面重新拉一遍
        if segs and path and any("gender" not in s for s in segs):
            key = (id(a), len(segs))
            if key not in _GENDER_TAGGING:
                _GENDER_TAGGING.add(key)

                def job():
                    try:
                        from core import gender
                        gender.tag_file(path, segs)
                        a["genderV"] = 5
                        self._js("RefCutUI.reloadTranscript && RefCutUI.reloadTranscript()")
                    except Exception:
                        pass
                threading.Thread(target=job, daemon=True).start()
        # 返回副本：后台标男女声时会往原句里写字段，别和序列化撞上
        return {"ok": True, "segments": ([dict(s) for s in segs] if segs else []),
                "name": a.get("name", "")}

    def set_segment_text(self, o=None, **kw):
        """手改一句台词（识别错的字、人名、口音，人工修）。

        改的是素材的 transcript；字幕轨上跟这句同起点的片段一起改，
        不然文字稿改对了、画面上的字幕还是错的。
        """
        d = dict(o) if isinstance(o, dict) else {}
        d.update(kw)
        asset_id = d.get("assetId") or ""
        text = (d.get("text") or "").strip()
        try:
            idx = int(d.get("index"))
        except Exception:
            return {"ok": False, "error": "缺句号"}
        a = self.doc.assets.get(asset_id) if asset_id else None
        if not a:
            a = next((x for x in self.doc.assets.values() if x.get("transcript")), None)
        if not a:
            return {"ok": False, "error": "这条素材没有文字稿"}
        segs = a.get("transcript") or []
        if not (0 <= idx < len(segs)):
            return {"ok": False, "error": "找不到这一句"}
        if not text:
            return {"ok": False, "error": "不能改成空"}
        seg = segs[idx]
        seg["text"] = text
        # 词级时间戳跟旧字对不上了，丢掉，前端按字数在 [start,end] 里重新均分
        seg.pop("words", None)
        synced = 0
        try:
            t0 = float(seg.get("start") or 0)
            for c in self.doc.clips:
                if (c.get("assetId") or "") != a.get("id"):
                    continue
                if abs(float(c.get("start") or 0) - t0) > 0.06:
                    continue
                c["text"] = text
                synced += 1
        except Exception:
            pass
        try:
            self.doc._touch()
        except Exception:
            pass
        return {"ok": True, "changed": 1, "synced": synced,
                "segments": segs, **_payload_merge(self._payload())}

    def detect_fillers(self, asset_id=""):
        """智能剪口播的判断：结构事实 + 候选清单。只读，不动工程。

        规则来自剪映 studio.edit.speaker_cut：gap>=300ms、整句逐字重复、
        >2s 无效停顿、300–1000ms 自然换气保留、失败重录只认前缀重启。
        实现在 core/filler.py。
        """
        from core import filler
        a = self.doc.assets.get(asset_id) if asset_id else None
        if not a:
            a = next((x for x in self.doc.assets.values()
                      if x.get("transcript")), None)
        if not a:
            return {"ok": False, "items": [], "error": "没有文字稿"}
        try:
            res = filler.detect(a.get("transcript") or [])
        except Exception as exc:
            return {"ok": False, "items": [],
                    "error": f"{type(exc).__name__}: {exc}"}
        if not res.get("ok"):
            return res
        # 文字稿看不见句内的空：一句话里面垫了 1 秒没声，转写会算成同一句。
        # 这里再量一遍音频，把句内真静音补成 gap 候选（和文字稿已有的空档去重）。
        try:
            from core import silence as sil_lib
            segs = a.get("transcript") or []
            path = a.get("path") or ""
            sils = sil_lib.scan(path) if path else []
            pads = sil_lib.pads_from(sils, segs)
            items = res.get("items") or []
            existing = [(it["s"], it["e"]) for it in items
                        if it.get("kind") == "gap"]

            def _dup(x, y):
                return any(not (y <= a0 + 0.05 or x >= b0 - 0.05)
                           for a0, b0 in existing)

            nid = max([it.get("id", 0) for it in items] or [0]) + 1
            fresh = []
            for pad in pads:
                if pad["dur"] < 0.35 or _dup(pad["s"], pad["e"]):
                    continue
                it = {
                    "id": nid, "kind": "gap",
                    "s": pad["s"], "e": pad["e"],
                    "wis": [], "gi": -1,
                    "text": "%.1fs" % pad["dur"], "dur": pad["dur"],
                    "reason": "A1_audio_pad",
                    "conf": 0.88,
                }
                items.append(it)
                fresh.append(it)
                nid += 1
            if fresh:
                items.sort(key=lambda it: it["s"])
                for i, it in enumerate(items):
                    it["id"] = i
                res["items"] = items
                counts = res.setdefault("counts", {})
                counts["gap"] = counts.get("gap", 0) + len(fresh)
                secs = res.setdefault("seconds", {})
                secs["gap"] = round(secs.get("gap", 0.0)
                                    + sum(it["dur"] for it in fresh), 1)
                res.setdefault("facts", {})["audioPads"] = len(fresh)
                res["policy"] = dict(res.get("policy") or {},
                                     audioPadDb=sil_lib.NOISE_DB,
                                     audioPadMs=int(sil_lib.MIN_SEC * 1000))
        except Exception:
            pass
        # 第105轮：九阶段清理计划（归一化/分页/语义单元/候选/终审/编译）。
        # 只加数据，不改前端；原有 items 仍是唯一落时间线的入口。
        try:
            from core import cleanup as cleanup_lib
            res["cleanup"] = cleanup_lib.build(
                a.get("transcript") or [], asset_id=a.get("id") or "",
                compact=True)
        except Exception as exc:
            res["cleanup"] = {"ok": False,
                              "error": f"{type(exc).__name__}: {exc}"}
        return res

    def cut_fillers(self, ranges=None):
        """智能剪口播：把语气词 / 重复词的时间段从主轨剪掉。

        ranges 是时间线时间（秒）的 [起, 止] 数组。波纹删除，后面的补上来。
        一次撤销可退。
        """
        if not ranges:
            return {"ok": False, "error": "没有标出口癖"}
        caps = None
        try:
            with self._lock:
                n = self.doc.cut_ranges(ranges)
                if not n:
                    return {"ok": False, "error": "这些时间段没有可剪的内容"}
                # 字幕跟着剪：按词级时间戳重排，不然字数和时长对不上
                from core import subsync
                caps = subsync.rebuild_captions(self.doc, push_undo=False)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        out = {"ok": True, "changed": n, **_payload_merge(self._payload())}
        if caps:
            out["captions"] = caps
        return out

    def skills(self):
        """技能清单：我们自己那套 + 145 条外部目录。"""
        from core import skills as skill_lib
        return {"ok": True, **skill_lib.list_all()}

    def rules(self):
        """封印规则 + 统计来源 + 偏好 + 记忆。技能页「底层规则」用。"""
        from core import rules as rule_lib
        from core import memstore
        mined = rule_lib.mined()
        return {"ok": True,
                "base": rule_lib.base_rules(),
                "mined": {"generated": mined.get("generated", ""),
                          "stats": mined.get("stats") or {},
                          "rules": mined.get("rules") or [],
                          "corpus": mined.get("corpus") or []},
                "prefs": rule_lib.prefs(),
                "lessons": rule_lib.all_lessons()[-40:],
                "memories": memstore.visible(getattr(self.app, "project_path", "") or ""),
                "memoryDir": str(rule_lib._mem_dir())}

    def rules_mine(self):
        """重新统计一遍（跑 tools/mine_rules.py）。"""
        from core import rules as rule_lib
        return rule_lib.remine()

    def pref_add(self, text):
        from core import rules as rule_lib
        return rule_lib.add_pref(text)

    def pref_del(self, rid):
        from core import rules as rule_lib
        return rule_lib.del_pref(rid)

    def pref_clear(self):
        from core import rules as rule_lib
        return {"ok": rule_lib.clear_prefs()}

    def memory_clear(self):
        from core import rules as rule_lib
        return {"ok": rule_lib.clear_lessons()}

    def mem_add(self, o=None, **kw):
        """记一条（界面上手写的那条路）。project=True 就记到当前工程。"""
        from core import memstore
        d = dict(o) if isinstance(o, dict) else {}
        d.update(kw)
        scope = (getattr(self.app, "project_path", "") or "") if d.get("project") else ""
        return memstore.put(d.get("name") or "", d.get("desc") or "",
                            d.get("body") or "", scope=scope)

    def mem_del(self, o=None, **kw):
        from core import memstore
        d = dict(o) if isinstance(o, dict) else {}
        d.update(kw)
        scope = (getattr(self.app, "project_path", "") or "") if d.get("project") else ""
        return memstore.delete(d.get("name") or "", scope=scope)

    def run_skill(self, skill_id, params=None):
        """技能页的「直接执行」。

        只做本地能做的（现在：铺字幕）。做不了的返回 mode=agent + 提示词，
        界面把它放进输入框交给 Agent —— 点了永远有反应。
        """
        from core import skills as skill_lib
        plan = skill_lib.plan_for(skill_id, params or {})
        if not plan.get("ok"):
            return plan
        if plan.get("mode") != "local":
            return plan

        op = plan.get("op")
        try:
            if op == "add_captions":
                from core import asr
                a = next((x for x in self.doc.assets.values()
                          if x.get("transcript")), None)
                if not a:
                    return {"ok": False, "mode": "local",
                            "error": "还没有文字稿，先点「转录」"}
                cues = asr.to_captions(a["transcript"], max_chars=16)
                items = asr.captions_to_clips(cues)
                if not items:
                    return {"ok": False, "mode": "local",
                            "error": "文字稿是空的"}
                with self._lock:
                    old = [c["id"] for c in self.doc.clips_on("T1")
                           if c.get("text")]
                    if old:
                        self.doc.remove_clips(old)
                    self.doc.add_clips(items, track="T1", start=None)
                return {"ok": True, "mode": "local", "changed": len(items),
                        **self._payload()}

            if op == "cut_fillers":
                # 口癖区间由前端按逐字稿算，再走 cut_fillers；这里不猜。
                return {"ok": False, "mode": "local",
                        "error": "口癖要在文字稿里标出来再剪"}

            return {"ok": False, "mode": "local",
                    "error": "这个本地动作还没接：%s" % op}
        except Exception as exc:
            return {"ok": False, "mode": "local",
                    "error": "%s: %s" % (type(exc).__name__, exc)}

    def agent_cancel(self):
        if self.agent:
            self.agent.cancel()
        return {"ok": True}

    def ask_agent(self, who, text, ctx):
        """老接口：只问不执行。"""
        import cli_agent
        clis = cli_agent.find_cli()
        path = clis.get(who) or (next(iter(clis.values())) if clis else None)
        if not path:
            return {"ok": False, "error": f"找不到 {who}"}
        prompt = (f"你是这个视频剪辑软件里的剪辑师。\n\n{ctx}\n\n"
                  f"用户说：{text}\n\n用中文简短回答，不要写代码。")
        ok, out = cli_agent.run_cli(path, prompt, cwd=APP_DIR)
        return {"ok": ok, "text": out if ok else "", "error": "" if ok else out}

    def apply_edit(self, ops):
        return self.op(ops)

    def timeline_changed(self):
        self.app.timeline = legacy_timeline(self.doc)
        return True

    # ------------------------------------------------------------ 工具

    def _progress(self, pct):
        self._js(f"RefCutUI.setProgress({pct:.0f})")

    def _err(self, title, exc):
        # 界面上只给一句人话；异常类型和原文进日志，避免把英文堆栈甩给用户
        try:
            d = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "RefCut" / "logs"
            d.mkdir(parents=True, exist_ok=True)
            with open(d / "agent.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{title}] "
                        f"{type(exc).__name__}: {exc}\n")
        except Exception:
            pass
        kind = type(exc).__name__
        if isinstance(exc, TimeoutError):
            tail = "这次等太久了，再发一次就行。"
        elif "format" in str(exc).lower() or kind == "ValueError":
            # 上一版这里写「已经修好了」，但实际并没有——用户再发一次还是错。
            # 现在只说实话：这一轮没发出去，原因已进日志。
            tail = "这一轮没发出去，错误已记日志；把这句话再发一次，我直接按原话处理。"
        else:
            tail = "再发一次就行；要是还不行，去「关于」页看日志。"
        msg = f"{title}：{tail}"
        self._js("RefCutUI.addMessage('ai', " + json.dumps(msg, ensure_ascii=False)
                 + ", true)")


def _payload_merge(payload):
    """把文档快照拆平，前端直接拿 doc / canUndo 这些。"""
    return payload


class Holder:
    """存放 app 的共享状态，桥和界面都能拿到。"""
    def __init__(self):
        self.doc = Doc()
        self.timeline = None
        self.ref_path = ""
        self.src_path = ""
        self.project_path = ""
        self.ws = None
        self.ws_root = None
        self.film_path = None
        self.saver = None          # AutoSave
        self.started_at = time.time()


def _start_nav_guard(window, app_url):
    """兜底：主窗口一旦被导航到外站（点链接 / 拖网址 / 脚本跳转），立刻拉回 RefCut。"""
    import threading
    import urllib.parse

    home = urllib.parse.unquote(app_url).replace("\\", "/")
    folder = home.rsplit("/", 1)[0]

    def run():
        time.sleep(2.0)
        # 先强制回一次首页：WebView2 的 user-data 里如果留着上次的会话/恢复页
        # （曾经点开过外站），启动时会直接落在那个页面上——用户看到的就是
        # 「我的剪辑软件变成今日头条了」。这一步把这个状态一次性洗掉。
        try:
            window.load_url(app_url)
        except Exception:
            pass
        while True:
            time.sleep(1.5)
            try:
                u = window.get_current_url() or ""
            except Exception:
                continue
            if not u:
                continue
            cur = urllib.parse.unquote(str(u)).replace("\\", "/")
            if cur.startswith("about:"):
                continue
            if cur.startswith("file:") and folder in cur:
                continue
            if cur.startswith("http://127.0.0.1") or cur.startswith("http://localhost"):
                continue
            try:
                window.load_url(app_url)
            except Exception:
                pass

    threading.Thread(target=run, daemon=True).start()


def _webview_storage():
    """WebView2 的用户数据目录。

    以前没传 storage_path，pywebview 就落到 %APPDATA%\\pywebview —— 那个目录
    是**所有** pywebview 程序共用的。别的程序在里面留下外站会话，本程序启动
    就会被恢复成那个外站页面（用户说的「变成今日头条」就是这么来的）。
    这里改成 RefCut 自己的目录，互不干扰。
    """
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    d = base / "RefCut" / "webview2"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        return None
    return str(d)


def _force_front(window, title, maximize=True):
    """把主窗口拽到前台。

    为什么需要这个：pythonw 启动时窗口常常是 IsWindowVisible=False，
    或者建好了却停在其他程序（比如 ChatCut）后面。用户双击图标看不到东西，
    就会以为"软件根本没打开 / 这不是我的软件"。

    Windows 有前台锁（foreground lock），单次 SetForegroundWindow 基本必失败。
    可行组合：ShowWindow(RESTORE) → ShowWindow(MAXIMIZE) → AttachThreadInput
    到当前前台线程 → BringWindowToTop + SetForegroundWindow + SetFocus，
    循环若干次并留间隔。实测 3 次稳定生效。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
    except Exception:
        return False

    def _log(msg):
        # 启动期排障用：写到 %LOCALAPPDATA%\RefCut\logs\front.log。
        # 这是本机自检日志，不参与业务逻辑。
        try:
            d = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "RefCut" / "logs"
            d.mkdir(parents=True, exist_ok=True)
            with open(d / "front.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        except Exception:
            pass

    u = ctypes.windll.user32
    k = ctypes.windll.kernel32

    # 关键：AttachThreadInput 要求调用线程自己也有输入队列。
    # 回调线程刚起来时往往还没有，先 PeekMessage 强制建一个，
    # 否则 AttachThreadInput 直接返回 0，SetForegroundWindow 也就无效。
    try:
        class _MSG(ctypes.Structure):
            _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                        ("wParam", ctypes.c_void_p), ("lParam", ctypes.c_void_p),
                        ("time", ctypes.c_uint), ("pt", ctypes.c_long * 2),
                        ("lPrivate", ctypes.c_uint)]
        _m = _MSG()
        u.PeekMessageW(ctypes.byref(_m), None, 0, 0, 0)   # PM_NOREMOVE
    except Exception:
        pass

    def _hwnd():
        # 优先问 pywebview 要，拿不到再按标题找。
        for attr in ("gui", "window", "hwnd"):
            try:
                w = getattr(window, attr, None)
                if w is None:
                    continue
                h = getattr(w, "hwnd", None) or getattr(w, "Handle", None) or w
                if isinstance(h, int) and h:
                    _log(f"attr={attr} -> hwnd={h}")
                    return h
                _log(f"attr={attr} type={type(w).__name__} no int hwnd")
            except Exception:
                continue
        try:
            h = u.FindWindowW(None, title)
            if h:
                _log(f"FindWindowW -> {h}")
                return h
        except Exception:
            pass
        # 最后退路：枚举本进程的顶层窗口，挑标题对得上的
        try:
            pid = k.GetCurrentProcessId()
            found = []
            CB = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _cb(hwnd, _lp):
                p = ctypes.c_ulong(0)
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
                if p.value == pid and u.IsWindowVisible(hwnd):
                    buf = ctypes.create_unicode_buffer(512)
                    u.GetWindowTextW(hwnd, buf, 512)
                    if title.split(" — ")[0] in (buf.value or ""):
                        found.append(hwnd)
                return True

            u.EnumWindows(CB(_cb), None)
            if found:
                _log(f"EnumWindows -> {found}")
                return found[0]
        except Exception:
            pass
        _log("hwnd NOT FOUND")
        return None

    h = None
    for _ in range(60):          # 最多等 12 秒让窗口建出来
        h = _hwnd()
        if h:
            break
        time.sleep(0.2)
    if not h:
        _log("timeout waiting for hwnd")
        return False
    _log(f"h={h} iconic={u.IsIconic(h)} visible={u.IsWindowVisible(h)}")

    try:
        # 只在最小化时还原；最大化只做一次。
        # 反复 RESTORE + MAXIMIZE 会让窗口不停闪、来回跳，像弹了一堆窗。
        if u.IsIconic(h):
            u.ShowWindow(h, 9)   # SW_RESTORE
        if maximize and not u.IsZoomed(h):
            u.ShowWindow(h, 3)   # SW_MAXIMIZE
    except Exception:
        pass
    time.sleep(0.3)
    _log(f"after ShowWindow iconic={u.IsIconic(h)} visible={u.IsWindowVisible(h)}")

    for _ in range(12):          # 3 次常不够：窗口刚建好时前台会来回抢
        try:
            fg = u.GetForegroundWindow()
            if fg == h:
                break
            tf = u.GetWindowThreadProcessId(fg, None) if fg else 0
            tm = k.GetCurrentThreadId()
            if tf and tf != tm:
                u.AttachThreadInput(tf, tm, True)
                u.BringWindowToTop(h)
                u.SetForegroundWindow(h)
                u.SetFocus(h)
                u.AttachThreadInput(tf, tm, False)
            else:
                u.BringWindowToTop(h)
                u.SetForegroundWindow(h)
                u.SetFocus(h)
        except Exception:
            pass
        time.sleep(0.25)

    try:
        return bool(u.IsWindowVisible(h)) and u.GetForegroundWindow() == h
    except Exception:
        return False


def _front_keeper(window, title, seconds=8.0):
    """后台线程反复抢前台，直到抢到或超时。

    _force_front 只跑一次很容易被别的程序（比如 ChatCut）在窗口加载
    完成的那一刻抢回去，用户看到的还是别人的界面。
    """
    deadline = time.time() + seconds
    first = True
    while time.time() < deadline:
        try:
            if _force_front(window, title, maximize=first):
                return
        except Exception:
            pass
        first = False
        time.sleep(0.4)


def main():
    # 注意：不要在这里"退回 tkinter 版"。
    # 打包版用的是嵌入式 Python，根本没有 tkinter，
    # 一退回就会抛 No module named 'tkinter'，掩盖真正的原因。
    try:
        import webview
    except Exception as exc:
        raise RuntimeError(
            f"网页界面组件（pywebview）加载失败：{exc}\n"
            f"这是打包问题，请重新安装 RefCut。"
        ) from exc

    holder = Holder()
    app_url = (WEB_DIR / "index.html").as_uri()
    window = webview.create_window(
        "RefCut — 参考驱动剪辑",
        str(WEB_DIR / "index.html"),
        width=1500, height=940,
        min_size=(1200, 760),
        background_color="#fcfcfb",
    )
    bridge = Bridge(window)
    bridge.app = holder

    # 自动保存：每 60 秒把工程写进 %LOCALAPPDATA%/RefCut/autosave
    holder.saver = persist.AutoSave(
        lambda: holder.doc.snapshot() if holder.doc.clips else None,
        name=holder.doc.name or "未命名项目")
    holder.saver.start()

    window.expose(
        bridge.pick_media, bridge.add_paths, bridge.pick_ref, bridge.pick_source,
        bridge.doc_state, bridge.compose_plan, bridge.compose_at,
        bridge.op, bridge.undo, bridge.redo, bridge.asset_usage,
        bridge.strip, bridge.peaks, bridge.frame_at, bridge.thumbs,
        bridge.media_url, bridge.image_url,
        bridge.generate, bridge.render_preview, bridge.preview,
        bridge.open_external,
        bridge.proxy_url,
        bridge.export, bridge.frame, bridge.seek,
        bridge.new_project, bridge.save_project, bridge.open_project,
        bridge.list_projects,
        bridge.delete_project,
        bridge.open_project_path, bridge.export_project, bridge.film_preview,
        bridge.workspace,
        bridge.project_thumb, bridge.pick_reference_template, bridge.save_reference_template,
        bridge.list_agents, bridge.agents_scan, bridge.test_agent, bridge.agent_send,
        bridge.mcp_detect, bridge.mcp_connect, bridge.mcp_disconnect,
        bridge.mcp_manual, bridge.poll_mcp, bridge.mcp_write_config,
        bridge.report_ui,
        bridge.templates, bridge.add_page_clip, bridge.lint_check,
        bridge.page_preview, bridge.agent_cancel,
        bridge.ask_agent, bridge.apply_edit, bridge.timeline_changed,
        bridge.transcribe, bridge.cancel_transcribe, bridge.transcript, bridge.cut_fillers,
        bridge.set_segment_text,
        bridge.detect_fillers,
        bridge.skills, bridge.run_skill, bridge.rules, bridge.memory_clear,
        bridge.rules_mine, bridge.pref_add, bridge.pref_del, bridge.pref_clear,
        bridge.mem_add, bridge.mem_del,
        bridge.understand, bridge.scene,
        bridge.edit_plan, bridge.plan,
        bridge.plan_edit, bridge.apply_ai_plan,
        bridge.recoverable, bridge.recover, bridge.discard_recovery,
        bridge.backups, bridge.app_info, bridge.open_data_dir,
        bridge.export_jianying, bridge.import_jianying, bridge.library,
    bridge.export_fcpxml, bridge.export_otio, bridge.export_xmeml,
    bridge.asr_models, bridge.asr_ensure, bridge.asr_engine, bridge.set_asr_engine,
    bridge.sync_jianying,
    bridge.hf_status, bridge.render_title, bridge.import_film,
    )

    _start_nav_guard(window, app_url)
    storage = _webview_storage()

    # webview.start() 的 func 是在窗口建好之后才跑的回调线程。
    # 窗口标题必须和 create_window 的 title 一致，FindWindowW 退路靠它。
    def _on_gui_ready():
        try:
            _force_front(window, "RefCut — 参考驱动剪辑")
        except Exception:
            pass
        # 单独线程持续抢 20 秒：覆盖 WebView2 首帧渲染、别的程序回抢的窗口
        try:
            threading.Thread(
                target=_front_keeper,
                args=(window, "RefCut — 参考驱动剪辑", 20.0),
                daemon=True).start()
        except Exception:
            pass

    try:
        # private_mode=False：本地偏好（面板宽度、最近项目）要能留住。
        # storage_path：只给 RefCut 自己一个 WebView2 目录，不再和别的
        # pywebview 程序共用一个 user-data，避免互相污染导航状态。
        webview.start(
            _on_gui_ready,
            debug=False, private_mode=False, storage_path=storage)
    finally:
        # 正常关窗：停自动保存，并盖章「干净退出」。
        # 不盖这个章，下次启动就会弹「上次好像没有正常退出」挡住整个界面。
        try:
            if holder.saver:
                holder.saver.stop()
                holder.saver.mark_clean()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        try:
            import dialogs
            dialogs.error_box("RefCut 打不开", traceback.format_exc()[-1600:])
        except Exception:
            sys.stderr.write(traceback.format_exc())
        sys.exit(1)
