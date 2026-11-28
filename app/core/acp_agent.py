# -*- coding: utf-8 -*-
"""ACP 客户端 —— 像 ChatCut 那样直接跟本地 Codex 对话。

ChatCut 的逆向包里写得很清楚（02-ACP/acp-agent.js + 06-运行时/project-runtime.js:62660）：

    const cli = { ...args: ["acp"] }      // 每个 Agent 都是 ACP 子进程
    codex-acp  →  @zed-industries/codex-acp（把 codex 包成 ACP 适配器）

ACP = Agent Client Protocol，JSON-RPC over stdio（一行一条 JSON）。
好处正是我们要的：逐字流式、工具调用可见、进程常驻不用每次冷启动。
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

_TOOL_HEAD = re.compile(r"^\s*(?:TOOL|工具)\s*[:：]")

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
PROTOCOL_VERSION = 1


def _content_text(blocks):
    """把 ACP 的 content 数组压成一行字。

    tool_call_update 里可能是 [{type:"content", content:{type:"text", text:"..."}}]
    也可能直接是字符串 / rawOutput 对象。只取文本，别把结构丢给界面。
    """
    if not blocks:
        return ""
    if isinstance(blocks, str):
        return blocks
    if isinstance(blocks, dict):
        for key in ("text", "output", "stdout", "stderr", "message"):
            v = blocks.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        blocks = [blocks]
    out = []
    try:
        for b in blocks:
            if isinstance(b, str):
                out.append(b)
                continue
            if not isinstance(b, dict):
                continue
            inner = b.get("content")
            if isinstance(inner, dict):
                t = inner.get("text")
                if isinstance(t, str):
                    out.append(t)
            elif isinstance(b.get("text"), str):
                out.append(b["text"])
            elif isinstance(b.get("type"), str) and b.get("type") not in ("text", "content"):
                out.append(str(b.get("type")))
    except Exception:
        return ""
    return "\n".join(s for s in (x.strip() for x in out) if s)


def _tool_name(title, kind=""):
    """把 ACP 的标题压成工具名。

    Codex 给的是 "Tool: refcut/read_project"（MCP 工具带服务器前缀）。
    界面按 toolcatalog 的名字做人话映射，这里先归一，原样标题另存 raw。
    """
    s = str(title or "").strip()
    s = re.sub(r"^Tool\s*:\s*", "", s, flags=re.I)
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    return s.strip() or str(kind or "").strip() or "工具"


def _npx():
    for name in ("npx.cmd", "npx"):
        p = shutil.which(name)
        if p:
            return p
    return None


def codex_home():
    """ACP 用 RefCut 自己的 CODEX_HOME。

    不能直接用用户的 ~/.codex：里面 model_reasoning_effort = "max"，
    codex-acp 适配器只认 none/minimal/low/medium/high/xhigh，直接报错不启动。
    ChatCut 也是这么干的（它自己建了 acp-agents/provider-config/codex-acp/codex-home）。
    """
    forced = os.environ.get("REFCUT_CODEX_HOME")
    if forced:
        return forced
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    cand = os.path.join(local, "RefCut", "acp-codex-home")
    if os.path.isdir(cand):
        return cand
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


class AcpAgent:
    """一个常驻的 ACP 会话。用 prompt() 发一句话，回调里收流式片段。"""

    def __init__(self, cwd=None, on_event=None, timeout=900,
                 package="@zed-industries/codex-acp", mcp_servers=None):
        self.cwd = cwd or os.getcwd()
        self.on_event = on_event or (lambda e: None)
        self.timeout = timeout
        self.package = package
        # ACP 的 session/new 支持客户端自带 MCP server（stdio）。
        # 给 Codex 原生工具，模型就会走真正的 tool call，而不是我们
        # 在提示词里教它写 "TOOL: xxx" 文本。
        self.mcp_servers = list(mcp_servers or [])
        self.proc = None
        self.session_id = None
        self._id = 0
        self._waiters = {}
        self._lock = threading.Lock()
        self._prompt_lock = threading.Lock()
        self._reader = None
        self._stderr = []
        self.text = ""
        self._pending = ""
        self.tool_log = []
        self.tools_supported = bool(self.mcp_servers)

    # ---------------------------------------------------------------- 进程
    def start(self):
        if self.proc:
            return True
        npx = _npx()
        if not npx:
            raise RuntimeError("找不到 npx，ACP 需要 Node.js")
        env = dict(os.environ)
        env.setdefault("CODEX_HOME", codex_home())
        cmd = [npx, "--yes", self.package]
        self.proc = subprocess.Popen(
            cmd, cwd=self.cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        threading.Thread(target=self._err_loop, daemon=True).start()
        return self._handshake()

    def _err_loop(self):
        for line in self.proc.stderr:
            self._stderr.append(line.rstrip())
            if len(self._stderr) > 80:
                self._stderr.pop(0)

    def _read_loop(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                with self._lock:
                    q = self._waiters.pop(msg["id"], None)
                if q:
                    q.put(msg)
                continue
            method = msg.get("method")
            if method == "session/update":
                self._on_update(msg.get("params") or {})
            elif method == "session/request_permission":
                self._answer_permission(msg)
            elif method:
                # 未知的 Agent→Client 请求：一律给个空结果，别让它卡住
                if "id" in msg:
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})

    def _send(self, obj):
        data = json.dumps(obj, ensure_ascii=False) + "\n"
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def _call(self, method, params, timeout=60):
        self._id += 1
        rid = self._id
        q = queue.Queue(maxsize=1)
        with self._lock:
            self._waiters[rid] = q
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"{method} 没回（{timeout}s）")
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg.get("result") or {}

    # ---------------------------------------------------------------- 协议
    def _handshake(self):
        self._call("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}},
        }, timeout=90)
        res = self._call("session/new", {
            "cwd": self.cwd,
            "mcpServers": self.mcp_servers,
        }, timeout=90)
        self.session_id = res.get("sessionId") or res.get("session_id")
        if not self.session_id:
            raise RuntimeError(f"session/new 没给 sessionId: {res}")
        return True

    def _on_update(self, params):
        upd = params.get("update") or {}
        kind = upd.get("sessionUpdate") or upd.get("session_update")
        content = upd.get("content") or {}
        if kind in ("agent_message_chunk", "agent_message"):
            piece = content.get("text") or ""
            if piece:
                self._feed(piece)
        elif kind in ("agent_thought_chunk", "agent_thought"):
            # 外部 Agent 的思考过程多半是英文、还夹着内部 id。
            # 界面只要一个「在想事」的信号，原文一律不上屏；同一句话
            # 每 6 秒最多推一次，不然一次推理刷几十条，看着像卡住。
            now = time.time()
            if now - getattr(self, "_last_think", 0.0) > 6.0:
                self._last_think = now
                self.on_event({"type": "status", "text": "正在想这一步怎么剪"})
        elif kind == "tool_call":
            # title 是给人看的动作描述（Codex/Claude 会塞整条 shell 命令进来）。
            # 截到 40 字会把命令切一半，前端没法判断这是读文件还是搜索 —— 给全，前端负责说人话。
            raw = upd.get("title") or upd.get("kind") or "工具"
            tid = str(upd.get("toolCallId") or upd.get("tool_call_id") or "")
            name = _tool_name(raw, upd.get("kind"))
            self.tool_log.append({"id": tid, "name": name, "status": "running"})
            self.on_event({
                "type": "tool",
                "id": tid,
                "name": name,
                "title": str(raw)[:200],
                "kind": str(upd.get("kind") or ""),
                "status": str(upd.get("status") or "running"),
            })
        elif kind == "tool_call_update":
            tid = str(upd.get("toolCallId") or upd.get("tool_call_id") or "")
            status = str(upd.get("status") or "")
            title = str(upd.get("title") or "")
            rec = next((r for r in self.tool_log if r.get("id") == tid), None)
            # codex-acp 的 update 有时不带 title：别把名字退化成 "other"，
            # 用 tool_call 那一次记下来的工具名。
            name = _tool_name(title, upd.get("kind")) if title else (
                rec.get("name") if rec else "工具")
            brief = _content_text(upd.get("content") or upd.get("rawOutput"))
            if rec:
                rec["status"] = status or rec.get("status")
                if title:
                    rec["name"] = name
            if status in ("completed", "failed", "cancelled", "error"):
                self.on_event({
                    "type": "tool_done",
                    "id": tid,
                    "name": name,
                    "title": title[:200],
                    "ok": status == "completed",
                    "brief": brief[:300],
                })
            else:
                self.on_event({
                    "type": "tool_progress",
                    "id": tid,
                    "name": name,
                    "status": status,
                    "brief": brief[:200],
                })
        elif kind in ("agent_plan", "plan"):
            entries = upd.get("entries") or upd.get("plan") or []
            if entries:
                self.on_event({"type": "plan", "entries": entries})

    def _feed(self, piece):
        """行缓冲：凑满一整行再决定要不要推给界面。

        流式片段是按字符来的，直接推会把 `TOOL: xxx` 一个字一个字刷出来。
        这里按行判断，命中工具指令的行整行丢掉，人话照常逐字推。
        """
        self.text += piece
        self._pending += piece
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            if _TOOL_HEAD.match(line):
                continue
            self.on_event({"type": "delta", "text": line + "\n"})

    def _flush_pending(self):
        rest, self._pending = self._pending, ""
        if rest and not _TOOL_HEAD.match(rest):
            self.on_event({"type": "delta", "text": rest})

    def _answer_permission(self, msg):
        params = msg.get("params") or {}
        options = params.get("options") or []
        pick = None
        for o in options:
            if (o.get("kind") or "").startswith("allow"):
                pick = o.get("optionId") or o.get("id")
                break
        if not pick and options:
            pick = options[0].get("optionId") or options[0].get("id")
        self._send({"jsonrpc": "2.0", "id": msg.get("id"),
                    "result": {"outcome": {"outcome": "selected", "optionId": pick}}})

    # ---------------------------------------------------------------- 对话
    def prompt(self, text, timeout=None):
        if not self.proc and not self.start():
            return False, ""
        # 一个 session 同时只能跑一条 prompt；前端连点两下时排队，
        # 不要两个 session/prompt 抢同一个 sessionId。
        with self._prompt_lock:
            self.text = ""
            self._pending = ""
            self.tool_log = []
            res = self._call("session/prompt", {
                "sessionId": self.session_id,
                "prompt": [{"type": "text", "text": text}],
            }, timeout=timeout or self.timeout)
            self._flush_pending()
            return True, self.text, res

    def cancel_turn(self):
        """取消当前这一轮，但保留进程和 session（下一句还能接着聊）。"""
        if not (self.proc and self.session_id):
            return False
        try:
            self._send({"jsonrpc": "2.0", "method": "session/cancel",
                        "params": {"sessionId": self.session_id}})
            return True
        except Exception:
            return False

    def close(self):
        try:
            if self.proc:
                # npx → node → codex-acp → MCP server 是一棵树。只 terminate
                # npx 会留下 codex-acp 和 MCP 子进程，切几次模型就攒一堆。
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                        capture_output=True, creationflags=CREATE_NO_WINDOW)
                else:
                    self.proc.terminate()
        except Exception:
            pass
        self.proc = None
        self.session_id = None


if __name__ == "__main__":
    msg = sys.argv[1] if len(sys.argv) > 1 else "只回四个字：收到测试"
    t0 = time.time()
    ag = AcpAgent(cwd=r"C:\CLuda\RefCut\app",
                  on_event=lambda e: print("EVENT", json.dumps(e, ensure_ascii=False)[:120]))
    ag.start()
    print("handshake %.1fs" % (time.time() - t0))
    ok, out, res = ag.prompt(msg)
    print("stopReason", res.get("stopReason"))
    print("TEXT:", out[:300])
    print("total %.1fs" % (time.time() - t0))
    ag.close()

# ---------------------------------------------------------------- 接进 RefCut

def ensure_home():
    """把用户 ~/.codex 里的 magpie 配置拄一份到 RefCut 自己的家目录（只拄一次）。"""
    import re
    import shutil
    from pathlib import Path

    dst = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RefCut" / "acp-codex-home"
    src = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    if (dst / "config.toml").exists():
        return str(dst)
    dst.mkdir(parents=True, exist_ok=True)
    text = ""
    try:
        text = (src / "config.toml").read_text(encoding="utf-8", errors="replace")
    except Exception:
        pass

    def pick(key):
        m = re.search(r'^\s*%s\s*=\s*"([^"]*)"' % re.escape(key), text, re.M)
        return m.group(1) if m else ""

    provider = pick("model_provider") or "magpie"
    model = pick("model")
    base = pick("openai_base_url")
    mprov = re.search(r'\[model_providers\.%s\](.*?)(?=\n\[|\Z)' % re.escape(provider), text, re.S)
    body = (mprov.group(1).strip() if mprov else
            'name = "magpie"\nbase_url = "http://127.0.0.1:3425/v1"\nwire_api = "responses"')
    (dst / "config.toml").write_text(
        f'# RefCut 自己的 Codex 家目录（ACP 用）\n'
        f'model_provider = "{provider}"\nmodel = "{model}"\n'
        f'model_catalog_json = "magpie-models.json"\nopenai_base_url = "{base}"\n'
        f'model_reasoning_effort = "high"\napproval_policy = "never"\n'
        f'sandbox_mode = "danger-full-access"\n\n'
        f'[model_providers.{provider}]\n{body}\n',
        encoding="utf-8")
    for name in ("magpie-models.json", "auth.json"):
        s2 = src / name
        if s2.exists():
            shutil.copy2(s2, dst / name)
    cat = dst / "magpie-models.json"
    if cat.exists():
        t = cat.read_text(encoding="utf-8")
        for bad in ('"max"', '"ultra"', '"persistent"'):
            t = t.replace(bad, '"high"')
        cat.write_text(t, encoding="utf-8")
    return str(dst)


def set_model(model):
    """把选中的路由写进 RefCut 的 config.toml（下次启动生效）。"""
    import re
    from pathlib import Path
    home = Path(codex_home())
    cfg = home / "config.toml"
    if not cfg.exists() or not model:
        return False
    t = cfg.read_text(encoding="utf-8")
    t2 = re.sub(r'^\s*model\s*=\s*"[^"]*"', 'model = "%s"' % model, t, count=1, flags=re.M)
    if t2 != t:
        cfg.write_text(t2, encoding="utf-8")
        return True
    return False


class AcpChat:
    """和 core.agent.Agent 一个形状，只是传输层换成 ACP。

    工具协议、TOOL 行解析、时间线操作全部沿用 core.agent，不重写。
    """

    def __init__(self, doc, model=None, cwd=None, on_event=None, max_rounds=3,
                 timeout=900, use_mcp=True):
        from core.agent import Agent, describe_tools, parse_calls, rule_edit, run_tool, event_targets
        self._Agent = Agent
        self.describe_tools = describe_tools
        self.parse_calls = parse_calls
        self.rule_edit = rule_edit
        self.run_tool = run_tool
        self.event_targets = event_targets
        self.doc = doc
        self.model = model or ""
        self.cwd = cwd or str(__import__("pathlib").Path(__file__).resolve().parent.parent)
        self.on_event = on_event or (lambda e: None)
        self.max_rounds = max_rounds
        self.timeout = timeout
        self.session = None
        self.history = []
        self.context = {}
        self.use_mcp = bool(use_mcp)
        self.native = False
        self._prompt_builder = Agent(doc, cli_path="acp", who="acp", timeout=timeout)

    # ---------------------------------------------------------------- MCP
    def _mcp_servers(self):
        """把 RefCut 自己的 MCP server 交给 ACP。

        codex-acp 的 session/new 支持客户端自带的 stdio MCP server
        （README: Client MCP servers）。这样 Codex 拿到的是**原生工具**，
        走真正的 function call 事件，不需要提示词里教它写 TOOL 行。
        """
        if not self.use_mcp:
            return []
        try:
            import mcp_register
            import sys as _sys
            launch = mcp_register.get_server_launch()
            exe = str(launch.get("command") or _sys.executable)
            # pythonw 也能跑 stdio，但优先用同目录的 python.exe：
            # 某些环境下 pythonw 的 stdout 不是可写管道。
            low = exe.lower()
            if low.endswith("pythonw.exe"):
                cand = exe[:-len("pythonw.exe")] + "python.exe"
                if os.path.exists(cand):
                    exe = cand
            env = dict(launch.get("env") or {})
            env["REFCUT_MCP_CLIENT"] = "refcut_builtin_agent"
            return [{
                "name": "refcut",
                "command": exe,
                "args": [str(a) for a in (launch.get("args") or [])],
                "env": [{"name": str(k), "value": str(v)} for k, v in env.items()],
            }]
        except Exception:
            return []

    def _session(self):
        if self.session:
            return self.session
        ensure_home()
        if self.model:
            set_model(self.model)
        servers = self._mcp_servers()
        self.session = AcpAgent(cwd=self.cwd, on_event=self.on_event,
                                timeout=self.timeout, mcp_servers=servers)
        try:
            self.session.start()
            self.native = bool(servers)
        except Exception:
            # 客户端 MCP 没被这个 ACP 版本接受时，退回不带 MCP 的会话，
            # 老的工具行走法还能用，不能因为升级适配器就整条挂掉。
            self.session.close()
            self.session = AcpAgent(cwd=self.cwd, on_event=self.on_event,
                                    timeout=self.timeout, mcp_servers=[])
            self.session.start()
            self.native = False
        if self.model:
            try:
                self.session._call("session/set_model",
                                   {"sessionId": self.session.session_id, "modelId": self.model},
                                   timeout=10)
            except Exception:
                pass
        return self.session

    def cancel(self):
        """取消当前这一轮；进程留着，下一句还能接着同一个 session。"""
        if self.session:
            try:
                self.session.cancel_turn()
            except Exception:
                pass

    def close(self):
        """换模型 / 关软件时真正释放 ACP 进程和它拉起的 MCP 子进程。"""
        if self.session:
            try:
                self.session.close()
            except Exception:
                pass
            self.session = None

    def chat(self, text, context_extra="", rounds=None):
        if self.use_mcp:
            return self._chat_native(text, context_extra)
        rounds = rounds or self.max_rounds
        ops, reply = [], ""
        convo = self._prompt_builder._prompt(text, context_extra)
        for step in range(rounds):
            self.on_event({"type": "status", "text": "正在调用本机 Agent"})
            try:
                sess = self._session()
                ok, out, _res = sess.prompt(convo, timeout=self.timeout)
            except Exception as exc:
                ok, out = False, f"ACP 没起来：{type(exc).__name__}: {exc}"
                self.session = None
            if not ok:
                if re.search(r"429|too many requests|rate[_ ]?limit|quota", out or "", re.I):
                    self.on_event({"type": "status",
                                   "text": "被限流了，稍等一会儿再发一次"})
                fb_ok, note = self.rule_edit(self.doc, text)
                if fb_ok:
                    return {"ok": True,
                            "reply": f"AI 这条走不通（{out[-160:]}），先用本地规则改好了：{note}",
                            "ops": ops + [{"name": "rule_edit", "note": note}],
                            "revision": self.doc.revision}
                return {"ok": False, "reply": out[-500:], "ops": ops,
                        "hint": "检查 Node.js / npx 是否可用；首次会下载 @zed-industries/codex-acp。"}
            reply = (out or "").strip()
            calls = self.parse_calls(reply)
            if not calls:
                break
            results = []
            for name, args in calls:
                self.on_event({"type": "tool", "name": name, "args": args})
                ctx = {"agent": self, **(self.context or {})}
                res = self.run_tool(self.doc, name, args, ctx)
                self.on_event({"type": "tool_done", "name": name,
                               **self.event_targets(name, args, res)})
                ops.append({"name": name, "args": args, "result": res})
                brief = res.get("text") or res.get("error") or ""
                results.append(f"{name} → {'成功' if res.get('ok') else '失败'}：{brief}")
                if res.get("ok") and name not in ("read_timeline", "find_clips"):
                    self.on_event({"type": "changed", "revision": self.doc.revision})
            convo += ("\n\n你刚才调的工具已经执行了，结果如下：\n" + "\n".join(results)
                      + "\n\n还需要的话就继续写 TOOL 行；否则用一句话告诉用户你做了什么。")
        if not reply:
            reply = "模型没有返回内容，再发一次试试。"
        from core.agent import strip_tool_lines
        reply = strip_tool_lines(reply) or "改好了。"
        self.history.append({"user": text, "assistant": reply})
        return {"ok": True, "reply": reply, "ops": ops, "revision": self.doc.revision}

    def _chat_native(self, text, context_extra=""):
        """原生工具路径：一轮 prompt 跑到底，工具由 MCP 真调。"""
        ops, reply = [], ""
        convo = self._prompt_builder._prompt(text, context_extra, native=True)
        self.on_event({"type": "thinking"})
        try:
            sess = self._session()
            ok, out, res = sess.prompt(convo, timeout=self.timeout)
        except Exception as exc:
            ok, out, res = False, f"ACP 没起来：{type(exc).__name__}: {exc}", {}
            self.session = None
        if not ok:
            if re.search(r"429|too many requests|rate[_ ]?limit|quota", out or "", re.I):
                self.on_event({"type": "status",
                               "text": "被限流了，稍等一会儿再发一次"})
            return {"ok": False, "reply": (out or "")[-500:], "ops": [],
                    "hint": "检查 Node.js / npx；Codex 首次会下载 @zed-industries/codex-acp。"}
        for rec in (sess.tool_log or []):
            if rec.get("name"):
                ops.append({"name": rec.get("name"),
                            "status": rec.get("status")})
        reply = (out or "").strip()
        stop = (res or {}).get("stopReason")
        if stop == "cancelled":
            from core.agent import strip_tool_lines
            reply = strip_tool_lines(reply)
            return {"ok": True,
                    "reply": (reply + "\n\n" if reply else "")
                             + "停在这一步了。已经改过的都留在工程里，可以撤销。",
                    "ops": ops, "revision": self.doc.revision,
                    "cancelled": True, "stopReason": stop}
        if not reply:
            reply = "模型没有返回内容，再发一次试试。"
        from core.agent import strip_tool_lines
        reply = strip_tool_lines(reply) or "改好了。"
        self.history.append({"user": text, "assistant": reply})
        return {"ok": True, "reply": reply, "ops": ops,
                "revision": self.doc.revision,
                "stopReason": (res or {}).get("stopReason")}
