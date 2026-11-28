# -*- coding: utf-8 -*-
"""记忆库：照 ChatCut 的 Memory 设计抄的。

它的做法（逆向包里 01-系统提示词全文.md「## Memory」一节原文）：
  - 提示词里只放一份索引，一行一条：`名字 — 一句话说明`；
  - 细节不塞提示词，要用的时候按名字读；
  - 写的时候「更新覆盖同一主题」，不新增近似重复；
  - 正文先写规则/事实，再写 Why（当时在做什么、用户原话）和 How to apply（什么时候用）；
  - 用户说忘掉就删。

我们照抄成：%LOCALAPPDATA%\\RefCut\\memory\\memories.json
    {"items": [{"name","desc","body","scope","ts","version"}]}
scope 空 = 全局；scope = 工程绝对路径 = 只在这个工程生效。
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

MAX_INDEX = 14          # 提示词里最多列 14 条，多了只留最近改过的
MAX_BODY = 4000


def _dir():
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    p = Path(root) / "RefCut" / "memory"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _file():
    return _dir() / "memories.json"


def load():
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except Exception:
        data = {}
    items = data.get("items")
    return items if isinstance(items, list) else []


def _save(items):
    p = _file()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"items": items[-400:]}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(p)


def _norm_scope(scope):
    return str(scope or "").strip()


def _same_scope(a, b):
    return _norm_scope(a).lower() == _norm_scope(b).lower()


def visible(scope=""):
    """全局 + 当前工程，工程内的排后面（更具体，后写覆盖前写）。"""
    scope = _norm_scope(scope)
    glob = [x for x in load() if not x.get("scope")]
    own = [x for x in load() if scope and _same_scope(x.get("scope"), scope)]
    return glob + own


def find(name, scope=""):
    name = (name or "").strip()
    if not name:
        return None
    for x in visible(scope):
        if (x.get("name") or "").strip() == name:
            return x
    return None


def put(name, desc, body, scope=""):
    """有同名就覆盖并 version+1（ChatCut 的「更新而不是新增」）。"""
    name = (name or "").strip()[:40]
    if not name:
        return {"ok": False, "error": "名字不能为空"}
    desc = (desc or "").strip()[:120]
    body = (body or "").strip()[:MAX_BODY]
    scope = _norm_scope(scope)
    items = load()
    now = time.strftime("%Y-%m-%d %H:%M")
    for x in items:
        if (x.get("name") or "").strip() == name and _same_scope(x.get("scope"), scope):
            x.update({"desc": desc or x.get("desc", ""), "body": body or x.get("body", ""),
                      "ts": now, "version": int(x.get("version") or 1) + 1})
            _save(items)
            return {"ok": True, "name": name, "version": x["version"]}
    items.append({"name": name, "desc": desc, "body": body, "scope": scope,
                  "ts": now, "version": 1})
    _save(items)
    return {"ok": True, "name": name, "version": 1}


def delete(name, scope=""):
    name = (name or "").strip()
    items = load()
    keep = [x for x in items
            if not ((x.get("name") or "").strip() == name and _same_scope(x.get("scope"), scope))]
    if len(keep) == len(items):
        # 工程里没找到就退回全局删一次（用户说「忘掉 X」不该因为作用域删不掉）
        keep = [x for x in items if (x.get("name") or "").strip() != name]
        if len(keep) == len(items):
            return {"ok": False, "error": "没有这条记忆"}
    _save(keep)
    return {"ok": True}


def block(scope="", limit=MAX_INDEX):
    """提示词里那段 <memory>，只放索引。"""
    rows = visible(scope)
    if not rows:
        return ""
    rows = rows[-limit:]
    lines = ["<memory>（这是你以前记下的，只当背景；用户当轮的话永远优先）"]
    for x in rows:
        desc = (x.get("desc") or "").replace("\n", " ").strip()
        tag = "项目" if x.get("scope") else "长期"
        lines.append("- %s — %s（%s）" % ((x.get("name") or "").strip(), desc, tag))
    lines.append("细节要用时调 manage_memory 读，别凭名字猜。")
    lines.append("</memory>")
    return "\n".join(lines)


# 只认长期语气。裸的「不要/必须」多半是这一条片子的临时要求，落了就是垃圾记忆。
_RULE_HINT = re.compile(r"(记住|以后都|以后别|以后不要|以后每|下次都|每次都|往后都|一律|统一)")
_ONE_OFF = re.compile(r"(这次|这条|这一条|这句|这一段|先)")


def capture_from_user(text, scope=""):
    """用户随口立的规矩，先落一条，别等他再说一遍。

    只抓「以后/每次/别再/必须」这类长期语气；一句普通的剪辑要求不落。
    """
    t = (text or "").strip()
    if not t or len(t) < 4 or len(t) > 300:
        return None
    if not _RULE_HINT.search(t):
        return None
    if _ONE_OFF.search(t):
        return None
    # 名字取句子里最有信息量的 8 个字，避免一堆同名「记住」
    core = t
    for _ in range(3):
        core = re.sub(r"^(记住|以后|下次|每次|往后|都|别|不要|不许|必须|一律|统一)[，,：:\s]*",
                      "", core)
    name = core[:12] or t[:12]
    desc = t[:60]
    return put(name, desc, "规则：%s\n\nWhy：用户在对话里立的规矩。\nHow to apply：默认照做，和用户当轮要求冲突时以当轮为准。" % t,
               scope=scope)

