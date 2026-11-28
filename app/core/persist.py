#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
工程持久化：自动保存 + 崩溃恢复
==============================

商用软件和玩具的区别，一半在这一层。

用户剪了两小时，电脑蓝屏 / 断电 / 软件崩了——
再打开必须还在，不能白干。

三件事：

  1. 自动保存：每隔 N 秒（默认 60），把工程写到
     %LOCALAPPDATA%/RefCut/autosave/<工程名>.refcut
  2. 崩溃恢复：下次启动时检查自动保存有没有比正式文件新，
     有就问用户"上次好像没正常退出，要恢复吗"
  3. 备份轮转：保留最近 10 个版本，防止改坏了没得退

工程文件格式和正常保存的一样（JSON），可以互相打开。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

APP_NAME = "RefCut"


def data_root():
    """用户数据目录。Windows 走 LOCALAPPDATA，其他系统走 XDG。"""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or "."
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def autosave_dir():
    d = data_root() / "autosave"
    d.mkdir(parents=True, exist_ok=True)
    return d


def projects_dir():
    """新建项目默认落盘的地方。

    以前新建项目只在内存里，返回首页项目就没了 —— 用户看到的就是
    「新建完一退出，项目不见了」。现在每个新项目都在这里有一个 .refcut。
    """
    d = data_root() / "projects"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_projects(limit=60):
    """列 projects/ 下所有工程，按修改时间从新到旧。"""
    out = []
    try:
        files = sorted(projects_dir().glob("*.refcut"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except Exception:
        return out
    for f in files[:limit]:
        try:
            st = f.stat()
            out.append({"name": f.stem, "path": str(f),
                        "at": int(st.st_mtime * 1000),
                        "size": st.st_size})
        except Exception:
            continue
    return out


def backup_dir():
    d = data_root() / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_dir():
    d = data_root() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- 自动保存

class AutoSave:
    """定时把工程写进自动保存目录。

    用法：
        saver = AutoSave(lambda: doc.snapshot(), project_name)
        saver.start()          # 后台线程开始跑
        saver.stop()           # 正常退出时调
        saver.mark_saved()     # 用户手动保存后调，重置计时
    """

    INTERVAL = 60          # 秒
    MIN_CHANGE = 0.5       # 至少改了这么多秒才写

    def __init__(self, getter, name="未命名项目", interval=None):
        self.getter = getter
        self.name = name
        self.interval = interval or self.INTERVAL
        self._thread = None
        self._stop = None
        self._last_write = 0.0
        self._last_rev = -1
        self.enabled = True
        self.last_error = ""

    def _file(self):
        safe = "".join(ch for ch in (self.name or "工程")
                       if ch not in r'\/:*?"<>|').strip() or "工程"
        return autosave_dir() / f"{safe}.autosave.json"

    def mark_saved(self):
        self._last_write = time.time()

    def write_now(self):
        """立刻写一次。正常退出、切换工程时调。"""
        if not self.enabled:
            return False
        try:
            data = self.getter()
            if not data:
                return False
            payload = {"savedAt": int(time.time() * 1000),
                       "name": self.name,
                       "clean": False,
                       "data": data}
            path = self._file()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, path)
            self._last_write = time.time()
            self._last_rev = data.get("revision", -1)
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False

    def _loop(self):
        while not self._stop.wait(5):
            if not self.enabled:
                continue
            if time.time() - self._last_write < self.interval:
                continue
            try:
                data = self.getter()
                if not data:
                    continue
                rev = data.get("revision", -1)
                # 没改过就不写，省磁盘
                if rev == self._last_rev and rev >= 0:
                    continue
                self.write_now()
            except Exception:
                pass

    def start(self):
        import threading
        if self._thread:
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        if self._stop:
            self._stop.set()
        self._thread = None

    def discard(self):
        """正常保存后清掉自动保存，免得下次误报。"""
        try:
            self._file().unlink(missing_ok=True)
        except Exception:
            pass

    def mark_clean(self):
        """正常退出时给自动存档盖个章：下次启动不再弹恢复提示。

        文件留着——用户真的想找回上一次的工程，还能在「项目」里看到。
        """
        try:
            p = self._file()
            if not p.exists():
                return False
            data = json.loads(p.read_text(encoding="utf-8"))
            data["clean"] = True
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, p)
            return True
        except Exception:
            return False


# ---------------------------------------------------------------- 崩溃恢复

def find_recoverable(current_path=""):
    """找可以恢复的自动保存。

    返回 [{name, path, savedAt, age, size}]，按时间从新到旧。
    """
    out = []
    try:
        files = sorted(autosave_dir().glob("*.autosave.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except Exception:
        return out

    now = time.time()
    for f in files:
        try:
            st = f.stat()
            data = json.loads(f.read_text(encoding="utf-8"))
            # 正常退出的存档不提示恢复
            if data.get("clean"):
                continue
            saved_at = data.get("savedAt", 0) / 1000
            out.append({
                "name": data.get("name") or f.stem.replace(".autosave", ""),
                "path": str(f),
                "savedAt": int(saved_at),
                "age": int(now - saved_at),
                "size": st.st_size,
                "revision": (data.get("data") or {}).get("revision", 0),
                "clips": len((data.get("data") or {}).get("clips", [])),
            })
        except Exception:
            continue
    return out


def load_recoverable(path):
    """读一个自动保存文件，返回工程数据。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data.get("data")
    except Exception:
        return None


def discard_recoverable(path):
    try:
        Path(path).unlink(missing_ok=True)
        return True
    except Exception:
        return False


def human_age(seconds):
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} 秒前"
    if s < 3600:
        return f"{s // 60} 分钟前"
    if s < 86400:
        return f"{s // 3600} 小时前"
    return f"{s // 86400} 天前"


# ---------------------------------------------------------------- 备份轮转

def make_backup(snapshot, name="工程", keep=10):
    """存一份带时间戳的备份，只留最近 keep 份。"""
    try:
        d = backup_dir()
        safe = "".join(ch for ch in (name or "工程")
                       if ch not in r'\/:*?"<>|').strip() or "工程"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = d / f"{safe}_{stamp}.json"
        path.write_text(json.dumps(snapshot, ensure_ascii=False),
                        encoding="utf-8")

        # 只留最近 keep 份
        same = sorted(d.glob(f"{safe}_*.json"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        for old in same[keep:]:
            try:
                old.unlink()
            except Exception:
                pass
        return str(path)
    except Exception:
        return None


def list_backups(name="工程"):
    try:
        safe = "".join(ch for ch in (name or "工程")
                       if ch not in r'\/:*?"<>|').strip() or "工程"
        files = sorted(backup_dir().glob(f"{safe}_*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        return [{"path": str(f), "name": f.stem,
                 "time": int(f.stat().st_mtime),
                 "size": f.stat().st_size} for f in files]
    except Exception:
        return []


# ---------------------------------------------------------------- 日志

def write_crash(exc, extra=""):
    """崩溃时把堆栈写进日志文件，方便用户发给开发者。"""
    import traceback
    try:
        d = log_dir()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = d / f"crash-{stamp}.log"
        text = "".join(traceback.format_exception(exc)) if exc else ""
        if extra:
            text += "\n\n--- 额外信息 ---\n" + str(extra)
        path.write_text(text, encoding="utf-8")
        return str(path)
    except Exception:
        return ""


def recent_logs(limit=5):
    try:
        files = sorted(log_dir().glob("*.log"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        return [str(f) for f in files[:limit]]
    except Exception:
        return []
