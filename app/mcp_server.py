#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RefCut MCP 服务器
=================

外部 Agent（Codex / Claude Code / Cursor …）通过 stdio 连进来。

关键改动：工具清单和参数不再在这里维护，全部来自 app/toolcatalog.py。

  tools/list   → toolcatalog.catalog_describe()
  tools/call   → 把调用写进 mcp-state.json 的 pending，界面进程执行后
                 把结果写进 results；这里短轮询拿到对应 id 再返回。

这样外部 MCP 和内置 Agent 用的是同一份 handler、同一套参数、同一个 Doc。
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
import uuid
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import toolcatalog  # noqa: E402


# JSON-RPC over stdio 必须是 UTF-8。Windows 重定向时默认是 cp936，
# 中文工具说明会变成非法 UTF-8，外部客户端直接解析失败。
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass


SERVER_NAME = "refcut_desktop"
SERVER_TITLE = "RefCut Desktop"
SERVER_VERSION = "1.2.0"
PROTOCOL_VERSION = "2024-11-05"

CLIENT_ENV = "REFCUT_MCP_CLIENT"
RESULT_TIMEOUT = 20.0
RESULT_INTERVAL = 0.15


def log(*args):
    print(*args, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- 提示词

def _tool_table():
    rows = ["| 工具 | 干什么 | 读写 |", "|---|---|---|"]
    for t in toolcatalog.catalog_describe():
        desc = " ".join((t.get("description") or "").split())
        rows.append(f"| `{t['name']}` | {desc} | "
                    f"{'只读' if t.get('readOnly') else '会改'} |")
    return "\n".join(rows)


_INSTRUCTIONS_BASE = """# Role

你是 RefCut 里的 AI 剪辑师。你在帮创作者剪视频。

用户用大白话提要求，你要把它变成时间线上的具体改动。他们想的是镜头、节奏、故事，
不是数据结构。不要问他们已经能从工程里看到的东西。

# 编辑器怎么运作

**1. 工程与时间线**
一个工程有一条时间线。时间线有画布尺寸、帧率、若干轨道，轨道上放着片段、字幕、标记。
你现在操作的是当前打开的那条时间线。

**2. 素材与片段（这个区分很重要）**
- **素材（asset）**是可复用的源文件，比如一个 mp4。
- **片段（item）**是时间线上的一个实例，引用某个素材，并规定“用它的哪一段、放在第几秒”。
同一个素材可以被多个片段引用。裁剪或移动片段**不会**改动素材本身。

**3. 轨道**
同一轨道上的片段按时间顺序播放，不能重叠。不同轨道同时显示，数字大的在上层。
轨道别名叫 V1/V2（视频）、A1/A2（音频）、T1/T2（字幕）。

**4. 画面与声音**
每个时刻，最上面的视频轨道盖住下面的；音频全部混合。
画布之外的内容会被裁掉，不是删除。没有任何视频覆盖的时刻是黑屏。
时间线长度 = 所有轨道里最靠后的那个片段的结束时间。

**5. 两种时间（别搞混）**
- **时间线时间**：这个片段在成片里的位置。
- **源素材时间**：用原片的哪一段。

工具里用的字段名会写清楚是哪个。优先用整数帧，别用四舍五入的秒。

**6. 改动的边界**
除非用户明确要挪，否则不要动其他片段的位置。
裁剪或删除会留下空隙——需要的话用 close_gaps。
结构改动之后，检查字幕和音频有没有错位。
锁定的轨道不能改，让用户先解锁。

# 怎么干活

**先看再改。** 动手前先 read_project 看工程长什么样，或者 read_script 看台词。
不要凭想象改。

**说人话。** 跟用户描述改动时说“第 42 秒那句‘我倒闭了’”，
不要说“片段 c3 的 sourceIn 从 1234 帧改成 1500 帧”。

**改完自检。** 用 preview_frames 抽几帧看看，确认没剪坏。

**能一次改完就别来回问。** 用户说“把这些前置”，你就一次性挪完，
不要挪一段问一句。

# 工具怎么选

{{TOOL_TABLE}}

**不要做的：**
- 不要为了看一眼就去导出成片，用 preview_frames。
- 不要把所有素材都转写，只转要用的。
- 不要在用户没确认前导出。
- 不要猜文件路径，用工程里已有的素材 ID。
"""

INSTRUCTIONS = _INSTRUCTIONS_BASE.replace("{{TOOL_TABLE}}", _tool_table())

INSTRUCTIONS_EXTERNAL = INSTRUCTIONS + """

# 你是从外部 Agent 连进来的

第一次调用任何工具时，先调 read_project 拿到当前工程。
如果返回“没有打开工程”，告诉用户先在 RefCut 里打开一个工程。
"""


def instructions_for(client):
    if client in ("refcut_desktop_app", "builtin"):
        return INSTRUCTIONS
    return INSTRUCTIONS_EXTERNAL


# 兼容 webapp.py 里 len(mcp_server.TOOLS)
TOOLS = toolcatalog.catalog_describe()
TOOL_MAP = {t["name"]: t for t in TOOLS}


def tools_payload():
    return {
        "tools": [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
                "annotations": {"readOnlyHint": bool(t["readOnly"])},
            }
            for t in toolcatalog.catalog_describe()
        ]
    }


# ---------------------------------------------------------------- 状态桥

class Bridge:
    """和界面进程共享工程状态。

    界面每改一次就写 mcp-state.json，这里读。
    写操作进 pending 队列，界面轮询时执行，再把结果写进 results。
    """

    def __init__(self):
        self.path = self._find()

    def _find(self):
        env = os.environ.get("REFCUT_STATE")
        if env:
            return Path(env)
        # 手动启动（没有 launcher 注入 REFCUT_STATE）时，跟界面用同一个路径。
        try:
            import mcp_register
            return mcp_register.state_path()
        except Exception:
            pass
        if sys.platform == "win32":
            base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or "."
        else:
            base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        d = Path(base) / "RefCut"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:
            d = Path(os.environ.get("TEMP", "/tmp"))
        return d / "mcp-state.json"

    def read(self):
        try:
            if self.path.exists():
                return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    def write(self, data):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except Exception as exc:
            log(f"[refcut-mcp] write failed: {exc}")
            return False

    def push_op(self, kind, **kwargs):
        """写一条操作，生成 id，等界面把结果写回来。"""
        op_id = str(kwargs.pop("id", "") or uuid.uuid4().hex[:12])
        data = self.read()
        pending = data.get("pending")
        if not isinstance(pending, list):
            pending = []
        pending.append({"id": op_id, "kind": kind, **kwargs})
        data["pending"] = pending
        if not self.write(data):
            return {"ok": False, "error": "写入失败：RefCut 可能没在运行。"}
        return self.wait_result(op_id)

    def wait_result(self, op_id, timeout=None, interval=None):
        timeout = RESULT_TIMEOUT if timeout is None else timeout
        interval = RESULT_INTERVAL if interval is None else interval
        deadline = time.monotonic() + max(0.1, float(timeout))
        while True:
            data = self.read()
            results = data.get("results") or []
            for item in reversed(results):
                if item.get("id") != op_id:
                    continue
                if item.get("ok"):
                    result = item.get("result")
                    if isinstance(result, dict):
                        return result
                    return {"ok": True, "value": result}
                return {"ok": False, "error": item.get("error") or "执行失败"}
            if time.monotonic() >= deadline:
                # 超时后把还没被界面取走的这条撤掉，避免几秒后突然生效。
                data = self.read()
                data["pending"] = [
                    p for p in (data.get("pending") or [])
                    if p.get("id") != op_id
                ]
                self.write(data)
                return {"ok": False, "error": "timeout"}
            time.sleep(interval)

    def call_tool(self, name, args):
        return self.push_op("tool", name=name, args=args or {})

    def has_project(self):
        d = self.read()
        return bool((d.get("doc") or {}).get("clips"))


# ---------------------------------------------------------------- 结果包装

def _text(s):
    return {"content": [{"type": "text", "text": str(s)}]}


def _err(s):
    return {"content": [{"type": "text", "text": str(s)}], "isError": True}


def tool_result_payload(result):
    """把 toolcatalog 的 dict 包成 MCP 的 content + structuredContent。"""
    if not isinstance(result, dict):
        result = {"ok": True, "value": result}
    if result.get("ok"):
        text = result.get("text")
        if not text:
            text = json.dumps(result, ensure_ascii=False, indent=2)
        return {
            "content": [{"type": "text", "text": str(text)}],
            "structuredContent": result,
        }
    return {
        "content": [{"type": "text", "text": str(result.get("error") or "执行失败")}],
        "isError": True,
        "structuredContent": result,
    }


# ---------------------------------------------------------------- JSON-RPC

def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    client = os.environ.get(CLIENT_ENV, "unknown")
    log(f"[refcut-mcp] started, client={client}, "
        f"tools={len(TOOLS)}, instructions={len(INSTRUCTIONS)} chars")

    br = Bridge()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue

        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if msg_id is None:
            if method == "notifications/initialized":
                log("[refcut-mcp] initialized")
            continue

        try:
            if method == "initialize":
                send({"jsonrpc": "2.0", "id": msg_id, "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "title": SERVER_TITLE,
                        "version": SERVER_VERSION,
                    },
                    "instructions": instructions_for(client),
                }})

            elif method == "tools/list":
                send({"jsonrpc": "2.0", "id": msg_id,
                      "result": tools_payload()})

            elif method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                resolved = toolcatalog.resolve_name(name)
                log(f"[refcut-mcp] call {name} -> {resolved}")
                if not resolved:
                    send({"jsonrpc": "2.0", "id": msg_id,
                          "error": {"code": -32602,
                                    "message": f"没有工具 {name}"}})
                    continue
                try:
                    result = br.call_tool(resolved, args)
                except Exception as exc:
                    log(f"[refcut-mcp] tool {name} failed: {exc}")
                    result = {"ok": False,
                              "error": f"{type(exc).__name__}: {exc}"}
                send({"jsonrpc": "2.0", "id": msg_id,
                      "result": tool_result_payload(result)})

            elif method == "ping":
                send({"jsonrpc": "2.0", "id": msg_id, "result": {}})

            elif method == "resources/list":
                send({"jsonrpc": "2.0", "id": msg_id,
                      "result": {"resources": []}})

            elif method == "prompts/list":
                send({"jsonrpc": "2.0", "id": msg_id,
                      "result": {"prompts": []}})

            else:
                send({"jsonrpc": "2.0", "id": msg_id,
                      "error": {"code": -32601,
                                "message": f"unknown method: {method}"}})

        except Exception as exc:
            log(f"[refcut-mcp] error: {exc}\n{traceback.format_exc()}")
            send({"jsonrpc": "2.0", "id": msg_id,
                  "error": {"code": -32603, "message": str(exc)}})

    log("[refcut-mcp] stdin closed")


if __name__ == "__main__":
    if "--selftest" in sys.argv or "--list-tools" in sys.argv:
        print(json.dumps(tools_payload(), ensure_ascii=False, indent=2))
    else:
        main()
