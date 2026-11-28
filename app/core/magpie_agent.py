# -*- coding: utf-8 -*-
"""Magpie 直连 Agent —— 走本机 magpie 网关（127.0.0.1:3425），不依赖 CLI、不吃 CLI 余额。

为什么要有这一条：
- Codex / Claude Code 这些 CLI 走的是各自账号，账号没钱就 402，用户在 RefCut 里只会看到「Agent 没有可用」。
- 用户本机已经跑着 magpie（OpenAI 兼容 /v1），里面有一堆免费路由（deepseek-v4.1-flash-sg、agnes-3.0-flash…）。
- 所以给 RefCut 加一条 HTTP 直连：同一个工具循环、同一套 TOOL 行协议，只是把「调 CLI」换成「POST /v1/chat/completions」。

协议完全复用 core.agent：describe_tools / parse_calls / run_tool / rule_edit 一个不改。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.agent import Agent, describe_tools, parse_calls, rule_edit, run_tool, event_targets  # noqa: E402

_TOOL_HEAD = re.compile(r"^\s*(?:TOOL|工具)\s*[:：]")

DEFAULT_BASE = os.environ.get("REFCUT_MAGPIE", "http://127.0.0.1:3425/v1").rstrip("/")
# 用户截图里在用的那条免费路由，作为默认值；拿不到就用它
DEFAULT_MODEL = os.environ.get("REFCUT_MAGPIE_MODEL", "ag/agnes-3.0-flash")


def base_url():
    return (os.environ.get("REFCUT_MAGPIE") or DEFAULT_BASE).rstrip("/")


def _get(url, timeout=3):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def probe(timeout=2.5):
    """magpie 在不在听、有哪些模型。返回 (ok, models|error)。"""
    try:
        data = _get(base_url() + "/models", timeout=timeout)
    except Exception as exc:
        return False, str(exc)
    models = []
    for m in (data.get("data") or []):
        mid = m.get("id") or ""
        if not mid:
            continue
        models.append({
            "id": mid,
            "label": m.get("display_name") or mid,
            "reasoning": bool(m.get("reasoning")),
        })
    return True, models


def list_models():
    ok, data = probe()
    return data if ok else []


def pick_default_model(models=None):
    """挑一条能用的：优先 agnes flash（快、免费），其次第一个 group/*，再其次第一个。"""
    models = models if models is not None else list_models()
    ids = [m["id"] for m in models]
    for want in (DEFAULT_MODEL, "ag/agnes-3.0-flash", "group/never-stuck"):
        if want in ids:
            return want
    for m in models:
        if m["id"].startswith("group/"):
            return m["id"]
    return ids[0] if ids else DEFAULT_MODEL


class MagpieAgent(Agent):
    """和 CLI Agent 同一个壳，只是把一次「调用」换成一次 HTTP 流式请求。"""

    def __init__(self, doc, model=None, base=None, on_event=None, max_rounds=3, timeout=180):
        super().__init__(doc, cli_path="magpie", who="magpie", on_event=on_event,
                         max_rounds=max_rounds, timeout=timeout)
        self.model = model or pick_default_model()
        self.base = (base or base_url()).rstrip("/")
        self.who = "magpie:" + self.model
        self._pending = ""

    # ---------------------------------------------------------- 一次请求
    def _complete(self, prompt):
        """流式跑一轮，返回 (ok, text)。中途按 2.5s 发心跳，前端不会看起来卡死。"""
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "temperature": 0.3,
        }
        req = urllib.request.Request(
            self.base + "/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        chunks = []
        last_beat = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "event-stream" not in ctype:
                    raw = r.read().decode("utf-8", "replace")
                    try:
                        data = json.loads(raw)
                    except Exception:
                        return False, raw[-500:]
                    msg = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                    if msg:
                        shown = "\n".join(
                            row for row in msg.split("\n") if not _TOOL_HEAD.match(row)
                        ).strip()
                        if shown:
                            self.on_event({"type": "delta", "text": shown})
                    return True, msg
                for raw_line in r:
                    if self._cancel.is_set():
                        break
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        data = json.loads(payload)
                    except Exception:
                        continue
                    choice = (data.get("choices") or [{}])[0]
                    piece = ((choice.get("delta") or {}).get("content")) or ""
                    if piece:
                        chunks.append(piece)
                        self._pending += piece
                        while "\n" in self._pending:
                            row, self._pending = self._pending.split("\n", 1)
                            if _TOOL_HEAD.match(row):
                                continue
                            self.on_event({"type": "delta", "text": row + "\n"})
                        last_beat = time.time()
                    elif time.time() - last_beat > 2.5:
                        self.on_event({"type": "status", "text": "模型在写…"})
                        last_beat = time.time()
                rest, self._pending = self._pending, ""
                if rest and not _TOOL_HEAD.match(rest):
                    self.on_event({"type": "delta", "text": rest})
                return True, "".join(chunks)
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", "replace")
            except Exception:
                detail = ""
            return False, f"magpie {exc.code}: {detail[:400] or exc.reason}"
        except Exception as exc:
            return False, f"连不上 magpie（{self.base}）：{exc}"

    # ---------------------------------------------------------- 多轮工具
    def chat(self, text, context_extra="", rounds=None):
        rounds = rounds or self.max_rounds
        ops, reply = [], ""
        convo = self._prompt(text, context_extra)
        for step in range(rounds):
            if self._cancel.is_set():
                break
            self.on_event({"type": "thinking", "step": step + 1})
            ok, out = self._complete(convo)
            if not ok:
                fallback_ok, note = rule_edit(self.doc, text)
                if fallback_ok:
                    return {"ok": True,
                            "reply": f"AI 这条走不通（{out[-160:]}），先用本地规则改好了：{note}",
                            "ops": ops + [{"name": "rule_edit", "note": note}],
                            "revision": self.doc.revision}
                return {"ok": False, "reply": out[-500:], "ops": ops,
                        "hint": "magpie 网关没连上。确认 magpie 开着（127.0.0.1:3425），"
                                "或者在上面的 Agent 菜单里换回 Codex / Claude Code。"}
            reply = (out or "").strip()
            calls = parse_calls(reply)
            if not calls:
                break
            results = []
            for name, args in calls:
                self.on_event({"type": "tool", "name": name, "args": args})
                ctx = {"agent": self, **(getattr(self, "context", None) or {})}
                res = run_tool(self.doc, name, args, ctx)
                self.on_event({"type": "tool_done", "name": name,
                               **event_targets(name, args, res)})
                ops.append({"name": name, "args": args, "result": res})
                brief = res.get("text") or res.get("error") or ""
                results.append(f"{name} → {'成功' if res.get('ok') else '失败'}：{brief}")
                if res.get("ok") and name not in ("read_timeline", "find_clips"):
                    self.on_event({"type": "changed", "revision": self.doc.revision})
            convo += ("\n\n你刚才调的工具已经执行了，结果如下：\n" + "\n".join(results)
                      + "\n\n还需要的话就继续写 TOOL 行；否则用一句话告诉用户你做了什么、还要不要动时间线。")
        if not reply:
            reply = "模型没有返回内容，再发一次试试。"
        from core.agent import strip_tool_lines
        reply = strip_tool_lines(reply) or "改好了。"
        self.history.append({"user": text, "assistant": reply})
        return {"ok": True, "reply": reply, "ops": ops, "revision": self.doc.revision}


def self_test(model=None):
    """不开窗口也能验：给一句话，看能不能拿到流。"""
    from core.doc import Doc
    ag = MagpieAgent(Doc({}), model=model)
    print("model =", ag.model)
    ok, txt = ag._complete("只回四个字：收到测试")
    print("ok =", ok, "| text =", (txt or "")[:200])
    return ok


if __name__ == "__main__":
    self_test(sys.argv[1] if len(sys.argv) > 1 else None)
