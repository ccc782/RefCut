#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本机 Agent 的调用逻辑
====================

从 agentpanel.py 里抽出来的纯逻辑部分——**不依赖 tkinter**。

嵌入式 Python 没有 tkinter，所以任何会被安装版加载的模块都不能顶层 import 它。

这里只做三件事：
    find_cli()     找本机的 Codex / Claude Code / Hermes
    run_cli()      跑一句 prompt，拿输出
    probe_cli()    测试这个 CLI 到底能不能用

界面（Tkinter 版）还在 agentpanel.py 里，它 import 这个模块。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

# 项目根：源码运行时是 app 的上一级；打包后是 RefCut.exe 所在目录。
# codex exec 的 -C 需要一个真实存在的工作目录，否则它会退回
# 「当前目录是否可信」的判断，直接报
# "Not inside a trusted directory and --skip-git-repo-check was not specified."
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    PROJECT_ROOT = APP_DIR
else:
    APP_DIR = Path(__file__).resolve().parent
    PROJECT_ROOT = APP_DIR.parent

# 各平台常见的安装位置
_CANDIDATES = {
    "codex": [
        "{APPDATA}/npm/codex.cmd",
        "{APPDATA}/npm/codex.ps1",
        "{LOCALAPPDATA}/Programs/codex/codex.exe",
        "{HOME}/.local/bin/codex",
        "{HOME}/.npm-global/bin/codex",
        "/usr/local/bin/codex",
        "/opt/homebrew/bin/codex",
    ],
    "claude": [
        "{APPDATA}/npm/claude.cmd",
        "{APPDATA}/npm/claude.ps1",
        "{LOCALAPPDATA}/Programs/claude/claude.exe",
        "{HOME}/.local/bin/claude",
        "{HOME}/.claude/local/claude",
        "{HOME}/.npm-global/bin/claude",
        "/usr/local/bin/claude",
        "/opt/homebrew/bin/claude",
    ],
    "hermes": [
        "{APPDATA}/npm/hermes.cmd",
        "{HOME}/.local/bin/hermes",
        "/usr/local/bin/hermes",
    ],
}

LABELS = {"codex": "Codex", "claude": "Claude Code", "hermes": "Hermes Agent"}


def _expand(tpl):
    return tpl.format(
        APPDATA=os.environ.get("APPDATA", ""),
        LOCALAPPDATA=os.environ.get("LOCALAPPDATA", ""),
        HOME=str(Path.home()),
    )


def _tail(text, limit=800):
    """保留尾部 limit 个字符。上游会把错误再截一次，尾巴必须是有用信息。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "…" + text[-limit:]


def _workdir(cwd=None):
    """挑一个真实存在的工作目录：调用方给的 → 项目根 → app 目录。"""
    for cand in (cwd, PROJECT_ROOT, APP_DIR):
        if not cand:
            continue
        try:
            path = Path(cand).expanduser().resolve()
        except Exception:
            continue
        if path.is_dir():
            return str(path)
    return str(PROJECT_ROOT)


def _fail_text(prefix, proc, limit=800):
    """拼失败文本。stderr 放最后 —— 上层 core/agent.py 只留 out[-120:]，
    只有尾巴是 stderr 时，真实报错才不会被截没。"""
    parts = [prefix]
    out = _tail(proc.stdout, 400)
    err = _tail(proc.stderr, limit)
    if out:
        parts.append("stdout:\n" + out)
    if err:
        parts.append("stderr:\n" + err)
    return "\n".join(parts)


def find_cli():
    """找本机的 Codex / Claude Code / Hermes。返回 {显示名: 路径}。"""
    found = {}
    for exe, label in LABELS.items():
        path = shutil.which(exe)
        if not path and sys.platform == "win32":
            for ext in (".cmd", ".exe", ".bat", ".ps1"):
                p = shutil.which(exe + ext)
                if p:
                    path = p
                    break
        if not path:
            for tpl in _CANDIDATES.get(exe, []):
                cand = Path(_expand(tpl))
                if cand.exists():
                    path = str(cand)
                    break
        if path:
            found[label] = path
    return found


def run_cli(cli_path, prompt, cwd=None, timeout=180, model=None):
    """调本地 CLI，拿它的输出。返回 (ok, 文本)。

    用用户自己的订阅额度，不消耗 API key。
    model 有值时会传给 codex exec -m，用来切换 magpie 里那些路由。
    """
    base = Path(cli_path).name.lower()
    is_codex = "codex" in base
    workdir = _workdir(cwd) if is_codex else (str(cwd) if cwd else None)

    if "claude" in base:
        cmd = [cli_path, "-p", prompt, "--output-format", "text"]
    elif is_codex:
        # codex exec 默认检查 cwd 是不是 git 仓库/可信目录，非交互场景必须显式放行；
        # -C 把工作目录钉死，避免继承桌面快捷方式的启动目录。
        # -m 让用户在 RefCut 里直接切 magpie 的路由（他的 codex 已经挂在 magpie 上）。
        cmd = [cli_path, "exec", "--skip-git-repo-check", "-C", workdir]
        if model:
            cmd += ["-m", str(model)]
        cmd.append(prompt)
    else:
        cmd = [cli_path, prompt]

    try:
        p = subprocess.run(
            cmd, cwd=workdir, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            shell=base.endswith((".cmd", ".bat")))
    except subprocess.TimeoutExpired:
        return False, f"超过 {timeout} 秒没回"
    except FileNotFoundError:
        return False, f"找不到 {cli_path}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    blob = (out + "\n" + err).lower()

    if "insufficient balance" in blob or "insufficient_quota" in blob:
        return False, ("API 余额不足。\n"
                       "你用的 Claude Code 走的是按量计费，账户里没钱了。\n"
                       "两个办法：\n"
                       "  1. 去 console.anthropic.com 充值\n"
                       "  2. 改成用订阅额度：在命令行运行 claude，输入 /login 重新登录")
    if "not logged in" in blob or "please run /login" in blob:
        return False, ("还没登录。\n"
                       "打开命令行运行 claude（或 codex），输入 /login 登录。")
    if "invalid_api_key" in blob or "unauthorized" in blob or "401" in blob[:300]:
        return False, ("登录失效。\n"
                       "打开命令行运行 claude（或 codex），输入 /login 重新登录。")
    if "rate limit" in blob or "429" in blob[:300]:
        return False, "请求太频繁，等一分钟再试。"

    if p.returncode != 0 and (is_codex or not out):
        return False, _fail_text(f"CLI 退出码 {p.returncode}", p)
    return True, out


def _probe_version(cli_path, timeout=6):
    """只问版本号：本地执行，不发网络请求，毫秒级。"""
    base = Path(cli_path).name.lower()
    try:
        p = subprocess.run(
            [cli_path, "--version"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            shell=base.endswith((".cmd", ".bat")))
    except subprocess.TimeoutExpired:
        return False, f"超过 {timeout} 秒没回"
    except FileNotFoundError:
        return False, "找不到这个程序"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    if p.returncode != 0 and not out:
        return False, f"退出码 {p.returncode}"
    return True, out.splitlines()[0][:120] if out else "可执行"


def probe_cli(cli_path, timeout=40, cwd=None):
    """真的发一句话过去，看它能不能用。返回 (ok, 说明)。"""
    base = Path(cli_path).name.lower()
    is_codex = "codex" in base
    workdir = _workdir(cwd) if is_codex else (str(cwd) if cwd else None)

    # 先跑 --version：本地、毫秒级、不发网络请求。
    # 以前这里一上来就 codex exec 发一句话，实测要 20 秒以上还常常超时，
    # 用户看到的就是「点了测试连接一直转圈、没有任何反馈」。
    ver_ok, ver_msg = _probe_version(cli_path, timeout=6)
    if not ver_ok:
        return False, ver_msg

    # 版本能出来就说明这个 CLI 是可执行的；深度探测（真的发一句话）
    # 放到 quick=True 时才做，界面默认走快速路径。
    if timeout <= 8:
        return True, ver_msg

    if "claude" in base:
        cmd = [cli_path, "-p", "回复两个字：正常", "--output-format", "text"]
    elif is_codex:
        cmd = [cli_path, "exec", "--skip-git-repo-check", "-C", workdir,
               "回复两个字：正常"]
        timeout = min(timeout, 25)
    else:
        return True, ver_msg

    try:
        p = subprocess.run(
            cmd, cwd=workdir, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            shell=base.endswith((".cmd", ".bat")))
    except subprocess.TimeoutExpired:
        return False, f"超过 {timeout} 秒没回"
    except FileNotFoundError:
        return False, "找不到这个程序"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

    out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    blob = out.lower()
    if "insufficient balance" in blob or "insufficient_quota" in blob:
        return False, "余额不足：账户里没钱了，去控制台充值或改用订阅登录"
    if "not logged in" in blob or "please run /login" in blob:
        return False, "未登录：打开命令行运行 claude，输入 /login"
    if "invalid_api_key" in blob or "unauthorized" in blob or "401" in blob[:300]:
        return False, "登录失效：输入 /login 重新登录"
    if "rate limit" in blob or "429" in blob[:300]:
        return False, "请求太频繁，等一分钟"
    if p.returncode != 0:
        return False, _fail_text(f"探测失败（退出码 {p.returncode}）", p)
    if not out:
        return False, "没有输出"
    return True, out.splitlines()[0][:80]
