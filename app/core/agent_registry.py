# -*- coding: utf-8 -*-
"""Agent 目录与本地扫描
======================

扫描规则移植自 ChatCut 的 ACP 运行时（project-runtime.js）：

    CLI_BY_AGENT_ID = {antigravity:agy, claude:claude, codex:codex, dsh:dsh,
                       hermes:hermes, kimi:kimi, minimax:mcode, pi:pi}

关键点：GUI 进程拿到的 PATH 往往比终端少（npm / winget / scoop / Codex 缓存
目录都不在里面），所以不能只靠 shutil.which，要按 ChatCut 的做法把常见
安装目录全部拼进搜索路径，再按 PATHEXT 逐个试。

与 ChatCut 的差异：版本号只做展示，不当作可用条件。用户装了就能用，
不该因为版本前缀不匹配被判成"没装"。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# id, 显示名, CLI 可执行名, 一句话说明（文案对齐 ChatCut 的 registry）
AGENTS = [
    {"id": "codex-acp", "label": "Codex CLI", "cli": "codex",
     "desc": "OpenAI 的编码助手"},
    {"id": "claude-acp", "label": "Claude Code", "cli": "claude",
     "desc": "Anthropic 的 Claude 客户端"},
    {"id": "dsh-acp", "label": "DeepSeek Harness", "cli": "dsh",
     "desc": "DeepSeek 的本地代理"},
    {"id": "hermes-acp", "label": "Hermes Agent", "cli": "hermes",
     "desc": "Hermes 本地代理"},
    {"id": "antigravity-acp", "label": "Antigravity", "cli": "agy",
     "desc": "Google Antigravity CLI"},
    {"id": "pi-acp", "label": "Pi", "cli": "pi",
     "desc": "本机已安装的 Pi CLI"},
    {"id": "kimi-acp", "label": "Kimi Code", "cli": "kimi",
     "desc": "Kimi 的编码代理"},
    {"id": "minimax-acp", "label": "MiniMax Code", "cli": "mcode",
     "desc": "MiniMax 的编码代理"},
]

_BY_ID = {a["id"]: a for a in AGENTS}


def _env(name, default=""):
    """Windows 上环境变量大小写不敏感，这里统一取一次。"""
    if sys.platform == "win32":
        for k, v in os.environ.items():
            if k.upper() == name.upper():
                return v
    return os.environ.get(name, default)


def _home():
    return str(Path.home())


def _prefix_bin(prefix):
    if not prefix:
        return None
    return str(Path(prefix) / ("Scripts" if sys.platform == "win32" else "bin"))


def _child_dirs(root, pattern=None):
    """列出 root 下的子目录，按修改时间倒序（新版 CLI 优先）。"""
    try:
        entries = [p for p in Path(root).iterdir() if p.is_dir()]
    except Exception:
        return []
    if pattern:
        entries = [p for p in entries if re.match(pattern, p.name)]
    try:
        entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    except Exception:
        pass
    return entries


def search_dirs():
    """ChatCut buildGuiSafeSearchDirs 的等价实现。"""
    dirs = []
    path = _env("PATH")
    if path:
        dirs.extend([p for p in path.split(os.pathsep) if p])

    home = Path(_home())
    dirs += [
        _env("PNPM_HOME"),
        _prefix_bin(_env("NPM_CONFIG_PREFIX")),
        _prefix_bin(_env("npm_config_prefix")),
        str(home / ".local" / "bin"),
        str(home / ".minimax-code" / "bin"),
        str(Path(_env("MCODE_INSTALL_DIR")) / "bin") if _env("MCODE_INSTALL_DIR") else None,
        str(home / ".local" / "share" / "pnpm"),
        str(home / ".bun" / "bin"),
        str(home / ".deno" / "bin"),
        str(home / ".cargo" / "bin"),
        str(home / ".volta" / "bin"),
        str(home / ".asdf" / "shims"),
        str(home / ".local" / "share" / "mise" / "shims"),
    ]

    if sys.platform == "win32":
        appdata = _env("APPDATA") or str(home / "AppData" / "Roaming")
        local = _env("LOCALAPPDATA") or str(home / "AppData" / "Local")
        codex_root = Path(local) / "OpenAI" / "Codex" / "bin"
        dirs += [
            str(Path(appdata) / "npm"),
            str(Path(local) / "Microsoft" / "WinGet" / "Links"),
            str(Path(_env("SCOOP") or str(home / "scoop")) / "shims"),
            str(Path(local) / "agy" / "bin"),
            *[str(p) for p in _child_dirs(codex_root)],
            str(codex_root),
            str(Path(local) / "Programs" / "OpenAI" / "Codex" / "bin"),
            str(Path(local) / "hermes" / "bin"),
        ]
    else:
        dirs += ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin",
                 "/usr/bin", "/bin"]
        for root, subs in (
            (home / ".nvm" / "versions" / "node", ["bin"]),
            (home / ".fnm" / "node-versions", ["installation", "bin"]),
            (home / ".asdf" / "installs" / "nodejs", ["bin"]),
            (home / ".local" / "share" / "mise" / "installs" / "node", ["bin"]),
        ):
            for child in _child_dirs(root):
                dirs.append(str(child.joinpath(*subs)))
        dirs.append(str(home / ".npm-global" / "bin"))

    seen, out = set(), []
    for d in dirs:
        if not d:
            continue
        key = d.lower() if sys.platform == "win32" else d
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def _pathext():
    raw = _env("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
    exts = [e.lower() for e in raw.split(";") if e]
    return exts or [".exe", ".cmd", ".bat"]


def find_executable(command, dirs=None):
    """按 PATHEXT 在搜索目录里找可执行文件，返回绝对路径或 None。"""
    if not command:
        return None
    dirs = dirs or search_dirs()
    if sys.platform == "win32":
        exts = _pathext()
        names = [command + e for e in exts] + [command]
    else:
        names = [command]
    for d in dirs:
        for name in names:
            cand = Path(d) / name
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                continue
    return None


def _version_of(path):
    """跑 --version，失败就返回空串。3 秒超时，不阻塞界面。"""
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True, text=True, timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        return out.splitlines()[0][:80] if out else ""
    except Exception:
        return ""


def scan(deep=False):
    """返回 [{id,label,desc,available,path,version}]。

    deep=False 只找路径（快，界面打开就能出结果）；
    deep=True  额外跑 --version（慢，点开详情或手动刷新时用）。
    """
    dirs = search_dirs()
    out = []
    for agent in AGENTS:
        cli = agent.get("cli")
        path = find_executable(cli, dirs) if cli else None
        item = {
            "id": agent["id"],
            "label": agent["label"],
            "desc": agent["desc"],
            "cli": cli,
            "available": bool(path),
            "path": path or "",
            "version": "",
        }
        if path and deep:
            item["version"] = _version_of(path)
        if agent["id"] == "magpie-acp":
            item.update(_magpie_item())
        elif agent["id"] == "codex-acp" and path:
            models = _codex_catalog()
            if models:
                item["models"] = models
                item["defaultModel"] = _codex_default_model(models)
                item["provider"] = "magpie"
        out.append(item)
    return out


def _codex_home():
    return Path(_env("CODEX_HOME") or (Path(_home()) / ".codex"))


def _codex_catalog():
    """读 Codex 自己的模型目录（magpie 给它生成的 magpie-models.json）。

    用户的 codex 已经挂在 magpie 网关上，这份目录就是他真正能用的路由清单。
    读不到就退回直接问 magpie /v1/models。
    """
    path = _codex_home() / "magpie-models.json"
    models = []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        for m in (data.get("models") or []):
            slug = m.get("slug") or m.get("id")
            if not slug:
                continue
            models.append({"id": slug, "label": m.get("display_name") or slug})
    except Exception:
        models = []
    if models:
        return models
    try:
        from core import magpie_agent
        ok, listed = magpie_agent.probe(timeout=1.5)
        if ok:
            return [{"id": m["id"], "label": m.get("label") or m["id"]} for m in listed]
    except Exception:
        pass
    return []


def _codex_default_model(models):
    """config.toml 里那行 model = "..."，就是他当前在用的那条路由。"""
    try:
        text = (_codex_home() / "config.toml").read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^\s*model\s*=\s*"([^"]+)"', text, re.M)
        if m:
            return m.group(1)
    except Exception:
        pass
    return models[0]["id"] if models else ""


def _magpie_item():
    """Magpie 不是 CLI，是本机 HTTP 网关：探 3425，把路由名单一起带回去。"""
    try:
        from core import magpie_agent
        ok, models = magpie_agent.probe(timeout=1.5)
    except Exception as exc:
        return {"available": False, "transport": "http", "models": [], "error": str(exc)}
    if not ok:
        return {"available": False, "transport": "http", "models": [],
                "error": str(models)[:160]}
    keep = [m for m in models if not m["id"].startswith("openrouter/")]
    return {
        "available": True,
        "transport": "http",
        "path": magpie_agent.base_url(),
        "version": "在线",
        "desc": f"{len(models)} 条路由 · 免费优先",
        "models": keep,
        "defaultModel": magpie_agent.pick_default_model(models),
    }


def by_id(agent_id):
    return _BY_ID.get(agent_id)


def resolve(agent_id):
    """按 id 找可执行文件，找不到返回 None。"""
    agent_id = str(agent_id or "")
    if agent_id == "magpie-acp" or agent_id.startswith("magpie:"):
        try:
            from core import magpie_agent
            return "magpie://" + magpie_agent.base_url()
        except Exception:
            return None
    base = agent_id.split(":", 1)[0]
    agent = _BY_ID.get(base)
    if not agent or not agent.get("cli"):
        return None
    return find_executable(agent["cli"])
