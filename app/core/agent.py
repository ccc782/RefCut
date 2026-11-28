#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent 内核
==========

把用户的话变成时间线上的改动。

- 用本机已登录的 CLI（Codex / Claude Code / 豆包），走用户自己的订阅，不另买 API。
- Agent 不直接改文件，只能调这里的工具；工具改的是同一份文档，界面立刻能看到。
- 每次工具调用都能撤销，改错了 Ctrl+Z 就回来。

Agent 回复里这么写就会被执行：

    TOOL: split_item {"ids": ["c3"], "at": 12.5}
    TOOL: edit_item {"deletes": ["c7"]}

也接受 ```json {"tool": "...", "args": {...}} ``` 的写法。
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.doc import Doc  # noqa: E402
from toolcatalog import catalog_describe, call_tool, tool_names as catalog_tool_names  # noqa: E402


_RATE_LIMIT = re.compile(
    r"429|too many requests|rate[_ ]?limit|quota|overload|capacity", re.I)


def rate_limited(text):
    """这条失败是不是被限流 / 额度打满（不是没登录、不是没装）。"""
    return bool(_RATE_LIMIT.search(text or ""))


# ---------------------------------------------------------------- 工具

def event_targets(name, args, res):
    """给界面光标用的真实落点：只回传工具自己报的 id / 时间 / 轨道，不猜。

    界面拿这些字段去查真实 DOM 元素；查不到就不动光标，不编位置。
    """
    a = args or {}
    out = {}
    r = res or {}
    ids = a.get("ids") or ([a["id"]] if a.get("id") else [])
    # 工具执行后报回来的 id（新切出来的段、新加的字幕）才是真正的落点，优先用
    made = r.get("ids") or ([r["id"]] if r.get("id") else [])
    if made:
        ids = list(made)
    if ids:
        out["ids"] = [str(i) for i in ids][:8]
    at = a.get("at") if a.get("at") is not None else r.get("at")
    if at is not None:
        out["at"] = at
    trk = a.get("track") or r.get("track")
    if trk:
        out["track"] = trk
    text = r.get("text") or r.get("error") or ""
    out["ok"] = bool(r.get("ok"))
    out["brief"] = str(text).strip().splitlines()[0][:60] if str(text).strip() else ""
    return out


def run_tool(doc, name, args, ctx=None):
    """所有工具都走 toolcatalog，内置 Agent 不再维护第二份注册表。"""
    res = call_tool(name, doc, args or {}, ctx or {})
    res.setdefault("revision", doc.revision)
    return res


# 这一轮要带进提示词的技能块。由 webapp 每轮写入，读的时候不用加锁：
# 同一个进程里 Agent 是串行跑的。
_SKILL_BLOCK = ""
_BASE_BLOCK = ""
_MEMORY_BLOCK = ""


def set_skill_block(text):
    global _SKILL_BLOCK
    _SKILL_BLOCK = (text or "").strip()


def get_skill_block():
    return _SKILL_BLOCK


def set_base_block(text):
    """封印规则。每轮由 webapp 写入，永远排在技能前面。"""
    global _BASE_BLOCK
    _BASE_BLOCK = (text or "").strip()


def set_memory_block(text):
    """最近的经验。没有就空着。"""
    global _MEMORY_BLOCK
    _MEMORY_BLOCK = (text or "").strip()


def describe_tools():
    """给提示词用的工具清单（唯一来源：toolcatalog）。"""
    lines = []
    for t in catalog_describe():
        schema = t.get("inputSchema") or {}
        props = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        sig = ", ".join(
            f"{k}{'*' if k in required else ''}" for k in props
        ) or "无"
        lines.append(f"- {t['name']}({sig})：{t['description']}")
    return "\n".join(lines)


def _accepted_tool_names():
    return catalog_tool_names()


# ---------------------------------------------------------------- 解析

TOOL_LINE = re.compile(r"^\s*(?:TOOL|工具)\s*[:：]\s*([A-Za-z_]+)\s*(.*)$")
FENCE = re.compile(r"```(?:json|tool)?\s*(\{.*?\})\s*```", re.S)
BARE_FENCE = re.compile(r"^\s*```[A-Za-z]*\s*$")


def parse_calls(text):
    """从回复里找出工具调用，返回 [(name, args), ...]。"""
    calls = []
    for raw in (text or "").splitlines():
        m = TOOL_LINE.match(raw.strip())
        if not m:
            continue
        name, rest = m.group(1), (m.group(2) or "").strip()
        args = _loads(rest) if rest else {}
        if name in _accepted_tool_names():
            calls.append((name, args))
    for block in FENCE.findall(text or ""):
        data = _loads(block)
        if isinstance(data, dict) and data.get("tool") in _accepted_tool_names():
            calls.append((data["tool"], data.get("args") or data.get("arguments") or {}))
    seen, out = set(), []
    for name, args in calls:
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key not in seen:
            seen.add(key)
            out.append((name, args))
    return out


def _loads(text):
    try:
        return json.loads(text)
    except Exception:
        return {}


def strip_tool_lines(text):
    """把给模型看的 TOOL 行 / 工具 JSON 从给用户看的文本里拿掉。

    模型有时候会一边写 TOOL 行一边写解释，直接把原文上屏就会露出
    `TOOL: add_clip {...}` 这种东西。这里只清掉"机器指令"那部分，
    人话原样留着；如果清完什么都不剩，就返回空串由调用方兜底。
    """
    if not text:
        return ""
    kept = []
    for raw in text.splitlines():
        s = raw.strip()
        if TOOL_LINE.match(s):
            continue
        if BARE_FENCE.match(s):
            continue
        if s.startswith("{") and s.endswith("}") and ('"tool"' in s or '"name"' in s):
            continue
        kept.append(raw)
    out = "\n".join(kept)
    out = FENCE.sub("", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


# ---------------------------------------------------------------- Agent

class Agent:
    """一个跑在本机 CLI 上的剪辑师。"""

    def __init__(self, doc, cli_path=None, who="", cwd=None, on_event=None,
                 max_rounds=3, timeout=240, model=None):
        self.doc = doc
        self.model = model or ""
        self.cli_path = cli_path or self._default_cli()[0]
        self.who = who or self._default_cli()[1]
        self.cwd = str(cwd or APP_DIR)
        self.on_event = on_event or (lambda e: None)
        self.max_rounds = max_rounds
        self.timeout = timeout
        self._cancel = threading.Event()
        self.history = []

    @staticmethod
    def _default_cli():
        try:
            import cli_agent
            clis = cli_agent.find_cli()
            if clis:
                name = next(iter(clis))
                return clis[name], name
        except Exception:
            pass
        return None, ""

    def available(self):
        return bool(self.cli_path)

    def cancel(self):
        self._cancel.set()

    # ------------------------------------------------------------ 一轮对话

    def chat(self, text, context_extra="", rounds=None):
        if not self.cli_path:
            return {"ok": False, "reply": "没找到本机 Agent（Codex / Claude Code / 豆包）。",
                    "ops": []}
        import cli_agent
        rounds = rounds or self.max_rounds
        ops, reply = [], ""
        convo = self._prompt(text, context_extra)
        for step in range(rounds):
            if self._cancel.is_set():
                break
            self.on_event({"type": "status", "text": "正在看你的要求和工程状态"})
            ok, out = False, ""
            for attempt in range(2):
                ok, out = cli_agent.run_cli(self.cli_path, convo, cwd=self.cwd,
                                            timeout=self.timeout,
                                            model=self.model or None)
                if ok or self._cancel.is_set():
                    break
                if rate_limited(out) and attempt == 0:
                    self.on_event({"type": "status",
                                   "text": "被限流了，等 8 秒自动重试"})
                    if self._cancel.wait(8.0):
                        break
            if not ok:
                # 空输出是最坑的一种失败：界面会一个字都不显示，看起来像"没回复"
                if not (out or "").strip():
                    out = ("Agent 没有返回任何内容（可能没登录、没额度、被安全策略拦了，"
                           "或者这一轮超时）。")
                # Agent 不可用（没钱 / 没登录 / 断网）→ 用本地规则兜底，
                # 至少能听懂"清空""接上""2 倍速"这类简单指令
                fallback_ok, note = rule_edit(self.doc, text)
                if fallback_ok:
                    return {"ok": True,
                            "reply": f"AI 暂时用不了（{out[-120:]}）。\n"
                                     f"不过本地规则帮你做了：{note}",
                            "ops": ops + [{"name": "rule_edit", "note": note}],
                            "revision": self.doc.revision}
                return {"ok": False, "reply": out[-500:], "ops": ops,
                        "hint": "Agent 不可用。可以去「关于」页查看日志，"
                                "或者检查 Claude Code / Codex 是否登录、有没有余额。"}
            reply = (out or "").strip()
            calls = parse_calls(reply)
            if not calls:
                break
            results = []
            for name, args in calls:
                self.on_event({"type": "tool", "name": name, "args": args,
                               "text": "正在动手改工程"})
                ctx = {"agent": self, **(getattr(self, "context", None) or {})}
                res = run_tool(self.doc, name, args, ctx)
                self.on_event({"type": "tool_done", "name": name,
                               **event_targets(name, args, res)})
                ops.append({"name": name, "args": args, "result": res})
                brief = res.get("text") or res.get("error") or ""
                results.append(f"{name} → {'成功' if res.get('ok') else '失败'}：{brief}")
                if res.get("ok") and name not in ("read_timeline", "find_clips"):
                    self.on_event({"type": "changed", "revision": self.doc.revision})
            convo += (
                f"\n\n（你刚才调用了工具，软件已经执行，结果如下）\n"
                + "\n".join(results)
                + "\n\n如果还要改就继续写 TOOL 行；改完了用一两句中文告诉用户你做了什么。"
                  "不要复述时间线。")
        if not reply:
            reply = "这次没拿到回复，再试一次。"
        reply = strip_tool_lines(reply) or "改好了。"
        self.history.append({"user": text, "assistant": reply})
        return {"ok": True, "reply": reply, "ops": ops,
                "revision": self.doc.revision}

    def _prompt(self, text, context_extra="", native=False):
        recent = ""
        for h in self.history[-4:]:
            recent += f"用户：{h['user']}\n你：{h['assistant']}\n"
        recent_block = ("之前的对话：\n" + recent) if recent else ""
        base_block = ("【底层规则 · 封印在软件里】\n" + _BASE_BLOCK + "\n\n") if _BASE_BLOCK else ""
        memory_block = (_MEMORY_BLOCK + "\n\n") if _MEMORY_BLOCK else ""
        if native:
            # 外部 Codex 走 ACP + 客户端 MCP：工具是**原生 function call**，
            # 工具清单由 MCP server 直接下发给模型。这里不能再教它写
            # "TOOL: xxx" 文本，也不能把 34 个工具的描述再贴一遍。
            return f"""你是 RefCut 里的剪辑师，直接改时间线，不要写代码。

你现在接的是 RefCut 的原生工具（MCP 已注册）。直接调用工具，不要输出
「TOOL: 工具名」这种文本，也不要用文字假装调用；工具失败就按返回的错误改参数重试。

优先级：用户当轮明确要求 > 用户偏好 > 这个项目的记忆 > 底层规则 > 技能。
用户说「这次不要这样」就按用户说的改，并写一行「记住：…」把它记成长期偏好。

记忆怎么用（<memory> 里只有索引，一行一条「名字 — 说明」）：
- 用户提到他的东西、习惯、以前做过的片子，先看 <memory>，需要细节就调 manage_memory 读，别凭名字猜。
- 他随口说的事只要以后还成立，当场用 manage_memory 记下来，不用他开口。
- 只记跨视频成立的事；这一条片子的临时要求不记；别人的隐私和密钥不记。

现在的时间线：
{self.doc.summary()}

{base_block}{memory_block}
{_SKILL_BLOCK}

{context_extra}

怎么干：
- 动手前先 read_project(scope=overview) 看规模；要看片段再 read_project(scope=timeline) 或 find_clips；只看某一段用 scope=local + from/to。长片不要一次把所有片段拉进来。
- 一次任务可以连续调用很多工具：读 → 改 → 再看 → 修。做完为止，不要调一次就停。
- 主轨（V1）是一条没有空隙的链：move_clips 平移主轨等于在链里换位置，不会出现「整体右移 1 秒」。要换顺序就把它移到目标片段的前/后；要留空隙或缩短，用 edit_item 改时长，再用 close_gaps。
- 叠加轨（V2/V3）可以自由挪：move_clips(ids=[...], delta=秒) 或 to=绝对秒。
- 改字幕文字/位置/大小用 edit_item 的 updates（text / x / y / scale / fontSize / style）；新字幕用 add_text；贴纸用 add_clips(assetId, track="V2", start=秒)；音效用 add_music 或 add_clips 到音频轨。
- 不确定工程有没有硬伤就先 lint_check；改完再 lint_check 一次，clean 了才算完。检查画面用 preview_frames，检查用户正看哪一帧用 read_view，把播放头挪过去用 set_playhead。
- 改完用 preview_frames 抽一两帧，或 read_project 复查；发现不对就自己修。
- 只改用户要求的地方，不要顺手重排整条时间线；除非用户明确要挪，否则别动其他片段。
- 用户中途喊停就立刻停手；已经改过的留在工程里，不要偷偷撤销。
- 时间用秒说，不要报帧号、片段 id、轨道代号。
- 回复中文、简短，第一句就是结果；不要复述用户的问题，不要报流水账。
- 不要提「模型 / 提示词 / 工具调用 / MCP」这些词；用户问的是软件行为，就按软件行为回答。
- 收尾写一行「经验：…」（40 字以内，没有就不写）。用户立了新规矩就写「记住：…」。

{recent_block}
用户说：{text}
"""
        return f"""你是 RefCut 里的剪辑师，直接改时间线，不要写代码。

优先级：用户当轮明确要求 > 用户偏好 > 这个项目的记忆 > 底层规则 > 技能。
用户说「这次不要这样」就按用户说的改，并写一行「记住：…」把它记成长期偏好。

记忆怎么用（<memory> 里只有索引，一行一条「名字 — 说明」）：
- 用户提到他的东西、习惯、以前做过的片子，先看 <memory>，需要细节就调 TOOL: manage_memory {{"action":"read","name":"…"}}，别凭名字猜。
- 他随口说的事只要以后还成立（他是谁、做什么内容、片子怎么剪、素材放哪、常用风格），当场用 manage_memory write 记下来，不用他开口。
- 只记跨视频成立的事；这一条片子的临时要求不记；时间线里已经有的东西不记；别人的隐私和密钥不记。
- 记的时候按主题建名（「口癖」「片头」「出片时长」），同名就覆盖更新，别堆近似重复；正文写结论 + Why（他的原话）+ 什么时候用。
- 他说忘掉就 delete。记忆是背景，用户当轮的话和工程设置永远优先。

现在的时间线：
{self.doc.summary()}

{base_block}{memory_block}
{_SKILL_BLOCK}

{context_extra}

你能用的工具（每次调用写一行，参数是 JSON）：
{describe_tools()}

写法示例：
TOOL: split_item {{"at": 12.5, "track": "V1"}}
TOOL: edit_item {{"deletes": ["c4"]}}

规则：
- 语音识别模型已经装在本机（随软件一起落地），转写是纯本地的，不联网、不下载、不用等。
  绝对不要说「第一次要下模型」「会慢」这类话，那是错的。
- 用户导入视频后软件已经在自动转写；除非用户明确要求重转，不要自己调 transcribe。
- 只改用户要求的地方，不要顺手重排整条时间线。
- 工具清单就是全部能力，改时间线永远有对应工具。任何时候都不要说「没有工具 / 缺少工具 /
  无法实际删除」——那是错的，直接写 TOOL 行。
- 用户给了几段秒数说「剪掉 / 删掉」→ TOOL: cut_ranges {{"ranges": [[30.99,35.39], [36.02,43.02]]}}，
  一次把几段一起传，别拆成 split + delete。
- 不确定时间点就先 TOOL: find_clips 或 read_project 看一眼，再动手。
- 用户说"找某句话/某段话"→ 直接 TOOL: find_transcript（导入时已经自动转好了）。
- 台词每句都标了（男）/（女）/(混)：用户说「删掉女声说的」「保留男的」就 TOOL: find_transcript，query 直接写「女声」「男声」；混在一起的长句带 genderSpans，能定位到具体秒数。
- 用户说要字幕 → TOOL: add_captions。
- 用户说要音乐/配乐 → 先 TOOL: analyze_mood 看情绪，再 TOOL: add_music。
  没有给音乐文件就问用户要，别瞎猜路径。
- 回复用中文，简短，说清楚改了哪几段。不要输出整条时间线。
- 只说结果和下一步，第一句就是结论。不要复述用户的问题（不许出现「用户问我…」「他想要…」这种第三人称转述）。
- 说内容，不说实现：工具名、参数、片段 id（c3/c7/c10）、轨道名（V1/T1）、JSON、代码，全部留在内部，一个字都不要出现在回复里。
- 讲时间就用秒（「从 12 秒开始」「剪掉 3 秒」），不要用帧号或时间码。
- 不要报流水账：不说「我先读了工程，然后切了片段，现在正在改」。要写就写「删掉了 6 段感谢语，片子从 220 秒压到 96 秒」。
- 不要向用户解释你是怎么工作的，不许出现「模型」「幻觉」「编的」「我不是真的」「后台」「提示词」这类词；用户问的是软件行为，你就按软件行为回答。
- 不许说「要下载模型」「第一次会慢」「需要联网」——识别模型就在本机，说这话就是错的。
- 收尾写一行「经验：…」（这次学到 / 下次注意，40 字以内）。没有就不写。
- 用户立了新规矩（「以后都…」「别再…」）→ 额外写一行「记住：…」，会存成长期偏好。

{recent_block}
用户说：{text}
"""


# ---------------------------------------------------------------- 无 Agent 时的兜底

_RANGE_PAIR = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:-|–|—|~|到|至)\s*(\d{1,3}(?:\.\d+)?)")


def rule_cut_ranges(doc, text):
    """兜底：模型不动手时，直接从用户原话里取「起-止」秒数把内容剪掉。

    只认明确的删除意图 + 数字区间；带「保留 / 留下 / 别删」一律不碰。
    返回 {"ok","text","at","count"} 或 None。
    """
    t = (text or "").strip()
    if not t:
        return None
    if not any(k in t for k in ("删", "剪掉", "剪了", "去掉", "不要")):
        return None
    if any(k in t for k in ("保留", "留下", "别删", "先不删")):
        return None
    dur = doc.duration()
    rs = []
    for a, b in _RANGE_PAIR.findall(t):
        a, b = float(a), float(b)
        if b - a > 0.2 and a <= dur + 1:
            rs.append([a, min(b, dur)])
    if not rs:
        return None
    n = doc.cut_ranges(rs)
    if not n:
        return None
    return {"ok": True, "count": n, "at": rs[0][0], "ranges": rs[:20],
            "text": f"按你说的秒数剪掉 {len(rs)} 段，时长 {dur:.1f}s → {doc.duration():.1f}s"}


def rule_edit(doc, text):
    """
    没接 Agent 也能做点事：删光、接上、统一变速、加标记。
    返回 (ok, 说明)。
    """
    t = (text or "").strip()
    if not t:
        return False, ""
    if any(k in t for k in ("清空", "全删", "删光")):
        doc.remove_clips([c["id"] for c in doc.clips])
        return True, "时间线清空了"
    if "接上" in t or "去空白" in t or "去空隙" in t:
        doc.close_gaps()
        return True, "片段接上了"
    m = re.search(r"(\d+(?:\.\d+)?)\s*倍速", t)
    if m:
        speed = float(m.group(1))
        doc.set_props([c["id"] for c in doc.clips], speed=speed)
        return True, f"全部改成 {speed:g} 倍速"
    m = re.search(r"(?:在|第)\s*(\d+(?:\.\d+)?)\s*秒", t)
    if m and ("标记" in t or "打点" in t):
        doc.add_marker(float(m.group(1)), "标记")
        return True, f"在 {m.group(1)} 秒打了标记"
    return False, ""
