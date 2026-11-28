#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cli_agent 的回归自测：参数构造 / stdin / 错误尾部保留。

    python selftest_cli_agent.py          # 只跑离线断言
    python selftest_cli_agent.py --live   # 再跑一次真实 probe_cli
"""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "app"))

import cli_agent  # noqa: E402

CODEX = r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1117.4957.0_x64__2p2nqsd0c76g0\app\resources\codex.EXE"
CLAUDE = str(Path.home() / "AppData/Roaming/npm/claude.CMD")

fails = []


def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + (("  :: " + detail) if detail and not cond else ""))
    if not cond:
        fails.append(name)


def capture(cmd_result=None):
    """替换 subprocess.run，只记录 argv / kwargs。"""
    seen = {}

    def fake(cmd, **kw):
        seen["cmd"] = cmd
        seen["kw"] = kw
        return cmd_result or SimpleNamespace(returncode=0, stdout="OK\n", stderr="")

    cli_agent.subprocess.run = fake
    return seen


real_run = subprocess.run

# ---- 1. codex 分支 ----
seen = capture()
ok, out = cli_agent.run_cli(CODEX, "只回复 OK")
cmd = seen["cmd"]
check("codex argv 顺序", cmd[:6] == [CODEX, "exec", "--skip-git-repo-check", "-C", str(ROOT), "只回复 OK"], repr(cmd))
check("codex cwd 落到项目根", seen["kw"].get("cwd") == str(ROOT), repr(seen["kw"].get("cwd")))
check("codex stdin=DEVNULL", seen["kw"].get("stdin") is subprocess.DEVNULL)
check("codex shell=False", seen["kw"].get("shell") is False)
check("codex 成功返回", ok and out == "OK")

# ---- 2. 显式 cwd 优先 ----
seen = capture()
cli_agent.run_cli(CODEX, "hi", cwd=ROOT / "app")
check("显式 cwd 优先", seen["cmd"][4] == str(ROOT / "app") and seen["kw"]["cwd"] == str(ROOT / "app"), repr(seen["cmd"]))

# ---- 3. claude 分支行为不变 ----
seen = capture()
cli_agent.run_cli(CLAUDE, "hi")
check("claude argv 不变", seen["cmd"] == [CLAUDE, "-p", "hi", "--output-format", "text"], repr(seen["cmd"]))
check("claude stdin=DEVNULL", seen["kw"].get("stdin") is subprocess.DEVNULL)
check("claude shell=True(.cmd)", seen["kw"].get("shell") is True)

# ---- 4. 失败文本保留 stderr 尾部 ----
long_err = "x" * 1200 + "REAL-ERROR-TAIL"
fake = SimpleNamespace(returncode=7, stdout="", stderr=long_err)
capture(fake)
ok, msg = cli_agent.run_cli(CODEX, "hi")
check("非零退出判失败", ok is False)
check("保留 stderr 最后 800 字符", "REAL-ERROR-TAIL" in msg and len(msg) < 1000, str(len(msg)))
check("上层 out[-120:] 仍含原始错误", "REAL-ERROR-TAIL" in msg[-120:])

# ---- 5. probe 超时上限 ----
seen = capture()
cli_agent.probe_cli(CODEX)
check("probe codex 带 --skip-git-repo-check", "--skip-git-repo-check" in seen["cmd"], repr(seen["cmd"]))
check("probe codex 带 -C", "-C" in seen["cmd"], repr(seen["cmd"]))
check("probe codex 超时<=20", seen["kw"].get("timeout", 99) <= 20, repr(seen["kw"].get("timeout")))
check("probe stdin=DEVNULL", seen["kw"].get("stdin") is subprocess.DEVNULL)

# ---- 6. 真实子进程：stderr 尾部保留 ----
import tempfile  # noqa: E402

bad = Path(tempfile.gettempdir()) / "codex_bad_selftest.cmd"
bad.write_text("@echo off\r\n" + ("echo " + "x" * 900 + " 1>&2\r\n")
               + "echo REAL-ERROR-TAIL 1>&2\r\nexit /b 3\r\n", encoding="ascii")
cli_agent.subprocess.run = real_run
ok, msg = cli_agent.run_cli(str(bad), "hi", timeout=30)
check("真实子进程非零退出判失败", ok is False)
check("真实 stderr 尾部在返回文本里", "REAL-ERROR-TAIL" in msg)
check("真实错误通过 out[-120:] 仍可见", "REAL-ERROR-TAIL" in msg[-120:], repr(msg[-120:]))
bad.unlink(missing_ok=True)

# ---- 7. 真实探测 ----
if "--live" in sys.argv:
    ok, msg = cli_agent.probe_cli(CODEX)
    print("LIVE probe_cli ->", ok, repr(msg))
    ok2, out2 = cli_agent.run_cli(CODEX, "只回复 OK", timeout=90)
    print("LIVE run_cli  ->", ok2, repr(out2[-300:]))

print("\n%d failed" % len(fails))
sys.exit(1 if fails else 0)
