#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 RefCut 注册到本机 Agent —— 完全照抄 ChatCut Desktop 0.10.10
==============================================================

来源：逆向包 `07-源码/主进程/main/application-Buoe_VPC.js`

ChatCut 的做法（原文）：

    MCP_SERVER_NAME = "chatcut_desktop"

    function getMcpServerLaunch() {
      return {
        args: [getMcpServerScriptPath()],
        command: process.execPath,        // ← 用自己这个 exe
        env: { CHATCUT_MCP_SOCKET, CHATCUT_MCP_USER_DATA, ... }
      }
    }

    function ensureMcpLauncher() {
      const launcher = getMcpLauncherPath();
      const contents = buildMcpLauncherContents(server);
      writeFileSync(launcher, contents);
      chmodSync(launcher, 0o700);
      return launcher;
    }

    function buildMcpLauncherContents(server) {
      const [script] = server.args;
      if (win32) {
        return ["@echo off",
                "chcp 65001 >nul",
                ...env.map(([k,v]) => `set "${k}=${v}"`),
                `"${server.command}" "${script}" %*`,
                ""].join("\r\n");
      }
      return ["#!/bin/sh",
              ...env.map(([k,v]) => `export ${k}=${quote(v)}`),
              `exec ${quote(server.command)} ${quote(script)} "$@"`,
              ""].join("\n");
    }

    // 注册
    claude mcp add --scope user chatcut_desktop \
        -e CHATCUT_MCP_CLIENT=claude_code -- <launcher>
    codex mcp add --env CHATCUT_MCP_CLIENT=codex_app \
        chatcut_desktop -- <launcher>

我们照抄：
  · launcher 是 .cmd / .sh，内容是「设环境变量 + 启动自己」
  · command 是 **RefCut 自己的可执行文件**（打包后是 RefCut.exe / pythonw.exe）
  · 参数是 mcp_server.py 的路径
  · 注册用 `claude mcp add` / `codex mcp add`
  · 也支持直接写配置文件（桌面版没有 CLI 时）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
SERVER_SCRIPT = APP_DIR / "mcp_server.py"

# 完全照 ChatCut 的命名
SERVER_NAME = "refcut_desktop"
CLIENT_ENV = "REFCUT_MCP_CLIENT"
CLAUDE_MCP_CLIENT = "claude_code"
CODEX_MCP_CLIENT = "codex_app"
HERMES_MCP_CLIENT = "hermes_agent"

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


# ---------------------------------------------------------------- 目录

def user_data_dir():
    """照 ChatCut 的 app.getPath("userData")。"""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or "."
        return Path(base) / "RefCut"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "RefCut"


def launcher_path():
    """照 ChatCut 的 getMcpLauncherPath()。"""
    d = user_data_dir()
    d.mkdir(parents=True, exist_ok=True)
    name = f"{SERVER_NAME}.cmd" if sys.platform == "win32" else f"{SERVER_NAME}.sh"
    return d / name


def state_path():
    # 测试 / 多实例可以指到独立队列；不指定就是界面默认那个。
    forced = os.environ.get("REFCUT_STATE")
    if forced:
        return Path(forced)
    d = user_data_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / "mcp-state.json"


# ---------------------------------------------------------------- 启动命令

def get_server_launch():
    """照 ChatCut 的 getMcpServerLaunch()。

    返回 {command, args, env}。
    command 是 **RefCut 自己的可执行文件**，不是另找一个 Python。
    """
    # 打包后：sys.executable 是 pythonw.exe（我们打包的是嵌入式 Python）
    # 源码运行：sys.executable 是 python
    exe = sys.executable

    env = {
        # 照 ChatCut 的 CHATCUT_MCP_USER_DATA
        "REFCUT_MCP_USER_DATA": str(user_data_dir()),
        # 测试 / 多实例时允许外面用 REFCUT_STATE 指定独立队列；
        # 不指定就和界面共用 %APPDATA%\RefCut\mcp-state.json。
        "REFCUT_STATE": os.environ.get("REFCUT_STATE") or str(state_path()),
        "REFCUT_MCP_APP_VERSION": "1.3.0",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }

    return {
        "command": exe,
        "args": [str(SERVER_SCRIPT)],
        "env": env,
    }


def build_launcher_contents(server, client):
    """照 ChatCut 的 buildMcpLauncherContents()，逐字对应。"""
    command = server["command"]
    script = server["args"][0] if server.get("args") else ""
    env = dict(server.get("env") or {})
    env[CLIENT_ENV] = client

    if sys.platform == "win32":
        lines = ["@echo off",
                 "chcp 65001 >nul"]
        for k, v in env.items():
            lines.append(f'set "{k}={v}"')
        lines.append(f'"{command}" "{script}" %*')
        lines.append("")
        return "\r\n".join(lines)

    def q(s):
        return "'" + str(s).replace("'", "'\\''") + "'"

    lines = ["#!/bin/sh"]
    for k, v in env.items():
        lines.append(f"export {k}={q(v)}")
    lines.append(f"exec {q(command)} {q(script)} \"$@\"")
    lines.append("")
    return "\n".join(lines)


def ensure_launcher(client="claude_code"):
    """照 ChatCut 的 ensureMcpLauncher()。"""
    server = get_server_launch()
    contents = build_launcher_contents(server, client)
    p = launcher_path()

    try:
        if not p.exists() or p.read_text(encoding="utf-8") != contents:
            p.write_text(contents, encoding="utf-8")
        if sys.platform != "win32":
            p.chmod(0o700)
    except Exception:
        pass
    return p


# ---------------------------------------------------------------- 检测

# 照 ChatCut 的 detectInstalledMcpAgents()：只查 CLI 在不在
AGENTS = [
    {"id": "claude-code", "label": "Claude Code", "cli": "claude",
     "client": CLAUDE_MCP_CLIENT},
    {"id": "codex", "label": "Codex CLI", "cli": "codex",
     "client": CODEX_MCP_CLIENT},
    {"id": "hermes-agent", "label": "Hermes Agent", "cli": "hermes",
     "client": HERMES_MCP_CLIENT},
]

_CLI_CANDIDATES = {
    "claude": [
        "{APPDATA}/npm/claude.cmd", "{APPDATA}/npm/claude.ps1",
        "{LOCALAPPDATA}/Programs/claude/claude.exe",
        "{HOME}/.local/bin/claude", "{HOME}/.claude/local/claude",
        "{HOME}/.npm-global/bin/claude",
        "/usr/local/bin/claude", "/opt/homebrew/bin/claude",
    ],
    "codex": [
        "{APPDATA}/npm/codex.cmd", "{APPDATA}/npm/codex.ps1",
        "{LOCALAPPDATA}/Programs/codex/codex.exe",
        "{HOME}/.local/bin/codex", "{HOME}/.npm-global/bin/codex",
        "/usr/local/bin/codex", "/opt/homebrew/bin/codex",
    ],
    "hermes": [
        "{APPDATA}/npm/hermes.cmd", "{HOME}/.local/bin/hermes",
        "/usr/local/bin/hermes",
    ],
}


def _expand(tpl):
    return tpl.format(
        APPDATA=os.environ.get("APPDATA", ""),
        LOCALAPPDATA=os.environ.get("LOCALAPPDATA", ""),
        HOME=str(Path.home()),
    )


def find_cli(name):
    p = shutil.which(name)
    if p:
        return p
    if sys.platform == "win32":
        for ext in (".cmd", ".exe", ".bat", ".ps1"):
            p = shutil.which(name + ext)
            if p:
                return p
    for tpl in _CLI_CANDIDATES.get(name, []):
        cand = Path(_expand(tpl))
        if cand.exists():
            return str(cand)
    return None


def detect():
    """照 ChatCut 的 detectInstalledMcpAgents()。"""
    out = {}
    for a in AGENTS:
        path = find_cli(a["cli"])
        out[a["id"]] = {"label": a["label"], "path": path,
                        "installed": path is not None}
    return out


# ---------------------------------------------------------------- 注册

def _run(args, timeout=60):
    base = Path(args[0]).name.lower()
    try:
        p = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
            shell=base.endswith((".cmd", ".bat")))
    except subprocess.TimeoutExpired:
        return False, f"超过 {timeout} 秒没回"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    return p.returncode == 0, out


def build_command(agent_id, cli_path, launcher):
    """照 ChatCut 的 INTEGRATIONS 表。

    ChatCut 原文：
      claude mcp add --scope user chatcut_desktop -e CHATCUT_MCP_CLIENT=claude_code -- <launcher>
      codex mcp add --env CHATCUT_MCP_CLIENT=codex_app chatcut_desktop -- <launcher>
      hermes mcp add chatcut_desktop --command <launcher> --env CHATCUT_MCP_CLIENT=hermes_agent
    """
    if agent_id == "claude-code":
        return [cli_path, "mcp", "add", "--scope", "user",
                SERVER_NAME, "-e", f"{CLIENT_ENV}={CLAUDE_MCP_CLIENT}",
                "--", str(launcher)]
    if agent_id == "codex":
        return [cli_path, "mcp", "add",
                "--env", f"{CLIENT_ENV}={CODEX_MCP_CLIENT}",
                SERVER_NAME, "--", str(launcher)]
    if agent_id == "hermes-agent":
        return [cli_path, "mcp", "add", SERVER_NAME,
                "--command", str(launcher),
                "--env", f"{CLIENT_ENV}={HERMES_MCP_CLIENT}"]
    return None


def connect(agent_id):
    """照 ChatCut 的 connectClaudeCodeMcp()：先删旧的，再注册，再验证。"""
    spec = next((a for a in AGENTS if a["id"] == agent_id), None)
    if not spec:
        return {"ok": False, "error": f"不认识的 Agent：{agent_id}"}

    cli = find_cli(spec["cli"])
    if not cli:
        return {"ok": False,
                "error": f"没找到 {spec['label']}。先装它。"}

    launcher = ensure_launcher(spec["client"])

    # 1. 先删旧的（照 ChatCut）
    if agent_id == "claude-code":
        _run([cli, "mcp", "remove", SERVER_NAME, "--scope", "user"], timeout=30)
    else:
        _run([cli, "mcp", "remove", SERVER_NAME], timeout=30)

    # 2. 注册
    cmd = build_command(agent_id, cli, launcher)
    ok, out = _run(cmd)
    if not ok:
        return {"ok": False, "error": out[-400:] or "注册失败",
                "command": " ".join(str(c) for c in cmd)}

    # 3. 验证（照 ChatCut 的 readClaudeCodeMcpConnection）
    verify = status(force=True).get(agent_id, {})
    return {"ok": True,
            "connected": verify.get("connected", False),
            "message": f"已把 RefCut 注册到 {spec['label']}。\n"
                       f"重启该 Agent 后就能用了。",
            "command": " ".join(str(c) for c in cmd),
            "launcher": str(launcher)}


def disconnect(agent_id):
    spec = next((a for a in AGENTS if a["id"] == agent_id), None)
    if not spec:
        return {"ok": False, "error": "不认识的 Agent"}
    cli = find_cli(spec["cli"])
    if not cli:
        return {"ok": False, "error": "没找到 CLI"}
    if agent_id == "claude-code":
        ok, out = _run([cli, "mcp", "remove", SERVER_NAME, "--scope", "user"])
    else:
        ok, out = _run([cli, "mcp", "remove", SERVER_NAME])
    try:
        status(force=True)
    except Exception:
        pass
    return {"ok": ok, "message": out[-300:]}


_STATUS_CACHE = {"at": 0.0, "data": None}


def status(max_age=120.0, force=False):
    """照 ChatCut 的 readClaudeCodeMcpConnection：跑 `mcp list` 看有没有我们。

    两个关键点（之前点开连接面板要等半分钟，就是这里）：
      - 所有 Agent 并行探测，不再一个接一个排队
      - 单个 CLI 最多等 6 秒，超时就算没连上，绝不拖住界面
    结果缓存 2 分钟，连接/断开后强制刷新。
    """
    now = time.time()
    if (not force and _STATUS_CACHE["data"] is not None
            and now - _STATUS_CACHE["at"] < max_age):
        return _STATUS_CACHE["data"]

    pairs = [(spec, find_cli(spec["cli"])) for spec in AGENTS]
    results = {}

    def probe(spec, cli):
        if not cli:
            results[spec["id"]] = {"installed": False, "connected": False}
            return
        ok, text = _run([cli, "mcp", "list"], timeout=6)
        results[spec["id"]] = {
            "installed": True,
            "connected": SERVER_NAME in (text or ""),
            "raw": (text or "")[:400],
        }

    threads = []
    for spec, cli in pairs:
        t = threading.Thread(target=probe, args=(spec, cli), daemon=True)
        t.start()
        threads.append(t)
    deadline = time.time() + 8.0
    for t in threads:
        t.join(timeout=max(0.1, deadline - time.time()))

    out = {}
    for spec, cli in pairs:
        out[spec["id"]] = results.get(
            spec["id"], {"installed": bool(cli), "connected": False})

    _STATUS_CACHE["data"] = out
    _STATUS_CACHE["at"] = time.time()
    return out


# ---------------------------------------------------------------- 直接写配置
#
# ChatCut 有 CLI 的 Agent 走 mcp add；没有 CLI 的（比如某些桌面版）
# 直接改配置文件。两条路都保留。

def config_paths():
    home = Path.home()
    return {
        "claude-code": {"path": home / ".claude.json", "key": "mcpServers",
                        "label": "Claude Code / Claude 桌面版"},
        "codex": {"path": Path(os.environ.get("CODEX_HOME") or (home / ".codex")) / "config.toml",
                  "key": "mcp_servers", "label": "Codex", "format": "toml"},
        "cursor": {"path": home / ".cursor" / "mcp.json", "key": "mcpServers",
                   "label": "Cursor"},
        "generic": {"path": user_data_dir() / "mcp-config.json",
                    "key": "mcpServers", "label": "通用配置（复制到任意桌面 Agent）"},
    }


def write_config(agent_id):
    cfgs = config_paths()
    cfg = cfgs.get(agent_id)
    if not cfg:
        return {"ok": False, "error": f"不认识：{agent_id}"}

    launcher = ensure_launcher(agent_id.replace("-", "_"))
    path = Path(cfg["path"])
    path.parent.mkdir(parents=True, exist_ok=True)

    if cfg.get("format") == "toml":
        block = (f"\n[mcp_servers.{SERVER_NAME}]\n"
                 f'command = "{launcher}"\n'
                 f'args = []\n'
                 f'[mcp_servers.{SERVER_NAME}.env]\n'
                 f'{CLIENT_ENV} = "{agent_id}"\n')
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        if f"[mcp_servers.{SERVER_NAME}]" in existing:
            return {"ok": True, "path": str(path),
                    "message": "已经配好了，不用重复添加。"}
        path.write_text(existing + block, encoding="utf-8")
        return {"ok": True, "path": str(path),
                "message": f"已写入 {cfg['label']} 的配置文件。重启它就能用。"}

    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    servers = data.get(cfg["key"]) or {}
    if not isinstance(servers, dict):
        servers = {}
    servers[SERVER_NAME] = {
        "command": str(launcher),
        "args": [],
        "env": {CLIENT_ENV: agent_id},
    }
    data[cfg["key"]] = servers
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)

    return {"ok": True, "path": str(path),
            "message": f"已写入 {cfg['label']} 的配置文件。重启它就能用。"}


def read_config_status():
    out = {}
    for aid, cfg in config_paths().items():
        path = Path(cfg["path"])
        found = False
        if path.exists():
            try:
                found = SERVER_NAME in path.read_text(encoding="utf-8")
            except Exception:
                pass
        out[aid] = {"label": cfg["label"], "path": str(path),
                    "configured": found, "exists": path.exists()}
    return out


def manual_commands():
    launcher = ensure_launcher()
    return [
        {"agent": "Claude Code",
         "command": f'claude mcp add --scope user {SERVER_NAME} '
                    f'-e {CLIENT_ENV}={CLAUDE_MCP_CLIENT} -- "{launcher}"'},
        {"agent": "Codex",
         "command": f'codex mcp add --env {CLIENT_ENV}={CODEX_MCP_CLIENT} '
                    f'{SERVER_NAME} -- "{launcher}"'},
        {"agent": "Hermes",
         "command": f'hermes mcp add {SERVER_NAME} --command "{launcher}" '
                    f'--env {CLIENT_ENV}={HERMES_MCP_CLIENT}'},
    ]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["detect", "status", "connect",
                                       "disconnect", "manual", "launcher",
                                       "contents"])
    ap.add_argument("agent", nargs="?", default="")
    args = ap.parse_args()

    if args.action == "detect":
        print(json.dumps(detect(), ensure_ascii=False, indent=1))
    elif args.action == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=1))
    elif args.action == "connect":
        print(json.dumps(connect(args.agent), ensure_ascii=False, indent=1))
    elif args.action == "disconnect":
        print(json.dumps(disconnect(args.agent), ensure_ascii=False, indent=1))
    elif args.action == "manual":
        print(json.dumps(manual_commands(), ensure_ascii=False, indent=1))
    elif args.action == "launcher":
        print(ensure_launcher())
    elif args.action == "contents":
        print(build_launcher_contents(get_server_launch(), "claude_code"))
