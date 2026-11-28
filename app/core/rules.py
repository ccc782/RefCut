#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
底层规则 + 记忆
==============

三层：

0. base_rules.md —— 封印在软件里的规则。不是 skill，不能关。
   优先级：用户当轮要求 > 你的偏好 > 项目记忆 > 底层规则 > 外部技能。

1. prefs.jsonl —— 用户偏好。用户说「以后别…」「这次要…」就记一条，
   下一轮开工排在规则前面；用户自己能在技能页删掉。

2. lessons.jsonl + runs.jsonl —— 软件自己的记忆。
   每轮任务结束写一条 run；Agent 写了「经验：…」就合并一条 lesson
   （同一句重复出现只加计数，不刷屏；重复 3 次算「稳定经验」，排前面）。

全部落在 %LOCALAPPDATA%\\RefCut\\memory，不上传。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
BASE = APP_DIR / "skills" / "base_rules.md"
MINED = APP_DIR / "skills" / "rules_mined.json"


def _mem_dir():
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    p = Path(root) / "RefCut" / "memory"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _lessons():
    return _mem_dir() / "lessons.jsonl"


def _runs():
    return _mem_dir() / "runs.jsonl"


def _prefs():
    return _mem_dir() / "prefs.jsonl"


_cache = {"base": None, "mined": None}


def base_rules():
    """封印规则全文。"""
    if _cache["base"] is not None:
        return _cache["base"]
    try:
        text = BASE.read_text(encoding="utf-8").strip()
    except Exception:
        text = ""
    _cache["base"] = text
    return text


def mined():
    """统计结果（rules_mined.json）。没有就返回空壳。"""
    if _cache["mined"] is not None:
        return _cache["mined"]
    try:
        data = json.loads(MINED.read_text(encoding="utf-8"))
    except Exception:
        data = {"generated": "", "corpus": [], "rules": [],
                "stats": {"files": 0, "chars": 0, "rules": 0,
                          "consensus": 0, "totalHits": 0}}
    _cache["mined"] = data
    return data


def remine():
    """重跑统计脚本。失败返回 ok=False + 错误原文。"""
    import subprocess
    import sys
    if getattr(sys, "frozen", False):
        # 打包后 sys.executable 是 RefCut.exe，再跑一次等于把软件又开一遍
        return {"ok": False, "error": "打包版不支持重新统计，改规则请改 base_rules.md"}
    script = APP_DIR.parent / "tools" / "mine_rules.py"
    if not script.is_file():
        return {"ok": False, "error": "找不到 tools/mine_rules.py"}
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", str(script)],
                           cwd=str(APP_DIR.parent), capture_output=True,
                           text=True, timeout=120)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    _cache["mined"] = None
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout or "")[-400:]}
    return {"ok": True, "stats": mined().get("stats") or {}}


def _tail(path, n):
    """读最后 n 行（文件可能很长）。"""
    try:
        with path.open("r", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return []
    return lines[-n:]


def _append(path, obj, cap=600):
    try:
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        # 太大就只留最后 cap 行
        if path.stat().st_size > 512 * 1024:
            keep = _tail(path, cap)
            path.write_text("".join(keep), encoding="utf-8")
    except Exception:
        pass


def _key(text):
    """去重用的指纹：去掉标点和空白，只比意思。"""
    return re.sub(r"[\s，。、；：！？,.;:!?~～…·\"'“”‘’()（）\[\]【】-]+", "", text or "")


def _load(path):
    out = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        pass
    return out


def _save(path, rows, cap=400):
    try:
        rows = rows[-cap:]
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(path)
    except Exception:
        pass


def remember(text, kind="lesson", project=""):
    """写一条经验。同一句重复出现只加计数，不刷屏。"""
    text = (text or "").strip()
    if not text:
        return False
    text = text[:300]
    k = _key(text)
    rows = _load(_lessons())
    now = time.strftime("%Y-%m-%d %H:%M")
    for r in rows:
        if _key(r.get("text")) == k:
            r["n"] = int(r.get("n") or 1) + 1
            r["ts"] = now
            if project:
                r["project"] = project
            _save(_lessons(), rows)
            return True
    rows.append({
        "ts": now,
        "kind": kind or "lesson",
        "text": text,
        "project": project or "",
        "n": 1,
    })
    _save(_lessons(), rows)
    return True


def recent(n=10):
    """最近的经验（新的在后）。重复多的排后面，方便 memory_block 反过来读。"""
    return _load(_lessons())[-n:]


def all_lessons():
    """全部经验，按 (稳定程度, 时间) 排好，界面直接用。"""
    rows = _load(_lessons())
    for r in rows:
        r["stable"] = int(r.get("n") or 1) >= 3
    rows.sort(key=lambda r: (int(r.get("n") or 1), r.get("ts") or ""))
    return rows


# ── 用户偏好：比规则更靠前，用户自己可删 ─────────────────────────
def add_pref(text, project=""):
    text = (text or "").strip()[:200]
    if not text:
        return {"ok": False, "error": "空的"}
    rows = _load(_prefs())
    k = _key(text)
    for r in rows:
        if _key(r.get("text")) == k:
            r["ts"] = time.strftime("%Y-%m-%d %H:%M")
            _save(_prefs(), rows)
            return {"ok": True, "id": r.get("id")}
    rid = hashlib.md5((k + str(time.time())).encode("utf-8")).hexdigest()[:10]
    rows.append({"id": rid, "ts": time.strftime("%Y-%m-%d %H:%M"),
                 "text": text, "project": project or ""})
    _save(_prefs(), rows)
    return {"ok": True, "id": rid}


def prefs(project=""):
    rows = _load(_prefs())
    if project:
        rows = [r for r in rows if not r.get("project") or r.get("project") == project]
    return rows


def del_pref(rid):
    rows = _load(_prefs())
    keep = [r for r in rows if r.get("id") != rid]
    if len(keep) == len(rows):
        return {"ok": False, "error": "没这条"}
    _save(_prefs(), keep)
    return {"ok": True}


def clear_prefs():
    try:
        _prefs().unlink()
        return True
    except Exception:
        return False


def log_run(user, reply, ops=None, project=""):
    """每轮任务落一条流水。"""
    _append(_runs(), {
        "ts": time.strftime("%Y-%m-%d %H:%M"),
        "user": (user or "")[:300],
        "reply": (reply or "")[:600],
        "ops": len(ops or []),
        "project": project or "",
    })


_LESSON = re.compile(r"经验\s*[:：]\s*(.+)")
# 模型自我否定的那句（缺少工具 / 无法删除）不能当经验存，否则会毒化下一轮提示词
_BAD_LESSON = re.compile(r"缺少.{0,8}工具|没有.{0,8}工具|无法.{0,4}删除|不能.{0,4}删除|没有权限|做不到")
_PREF = re.compile(r"(?:记住|偏好|以后)\s*[:：]\s*(.+)")


def extract_lesson(reply):
    """从 Agent 回复里取最后一行「经验：…」。"""
    found = ""
    for line in (reply or "").splitlines():
        m = _LESSON.search(line)
        if m:
            found = m.group(1).strip()
    if _BAD_LESSON.search(found):
        return ""
    return found[:200]


def extract_pref(reply):
    """Agent 写了「记住：…」就当用户偏好收下。"""
    found = ""
    for line in (reply or "").splitlines():
        m = _PREF.search(line)
        if m:
            found = m.group(1).strip()
    return found[:200]


def auto_lesson(ops):
    """Agent 没写「经验：」时，从这轮动作用了哪些工具自动总结一条。

    同样的动作组合重复出现会合并成 n≥3，自动升成「稳定经验」——
    这就是用户要的「每轮自己总结、叠加」。
    """
    names = []
    for op in ops or []:
        name = ""
        if isinstance(op, dict):
            name = op.get("tool") or op.get("op") or op.get("name") or ""
        elif isinstance(op, str):
            name = op
        name = str(name).strip()
        if name and name not in names:
            names.append(name)
    if not names:
        return ""
    return "做了 %d 步：%s" % (len(ops or []), "、".join(names[:4]))


def memory_block(scope="", n=8):
    """给提示词用的记忆块（2026-11-27 重写，照 ChatCut 的 Memory 设计）。

    只在提示词里放索引：一行一条「名字 — 一句话说明」，细节按需读。
    旧的「做了 N 步：工具名…」流水账不再进提示词——它记的是动作不是内容，
    对剪辑没有价值（用户原话：我需要知道他走几步吗）。
    """
    from . import memstore
    parts = []
    p = prefs()
    if p:
        lines = ["【你的偏好 · 压过下面所有规则】"]
        for r in p[-n:]:
            lines.append("- " + (r.get("text") or ""))
        parts.append("\n".join(lines))
    mem = memstore.block(scope)
    if mem:
        parts.append(mem)
    return "\n\n".join(parts)


def memory_block_legacy(n=8):
    """旧流水账版，只留着排查用，不再进提示词。"""
    p = prefs()
    rows = all_lessons()[-n:]
    if not p and not rows:
        return ""
    lines = []
    if p:
        lines.append("【用户偏好 · 压过下面的规则】")
        for r in p[-8:]:
            lines.append("- " + (r.get("text") or ""))
    if rows:
        lines.append("【这个软件记得的事】")
    for r in rows:
        kind = r.get("kind") or "lesson"
        ts = r.get("ts") or ""
        n = int(r.get("n") or 1)
        tag = "稳定" if n >= 3 else kind
        lines.append("- %s [%s] %s" % (ts, tag, r.get("text") or ""))
    return "\n".join(lines)


def clear_lessons():
    try:
        _lessons().unlink()
        return True
    except Exception:
        return False


def reload():
    _cache["base"] = None
    _cache["mined"] = None
