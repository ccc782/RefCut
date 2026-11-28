#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
工作区：让本地 Agent 直接剪你的时间线
=====================================

界面是给人看的，文件夹是给 AI 的。

软件把工程写成一个文件夹：

    <工程名>.refcut/
      mep.json          协议版本、能力清单、口令
      state.json        当前时间线 + 版本号（只读，软件写）
      README.md         给助手读的入口，一页
      schema/           每个操作的参数和结果格式
      requests/         助手往这里投单子
      results/          软件写回执
      frames/           助手要看的成片画面
      assets/           助手带来的素材

助手不用装插件、不用接 MCP、不用截屏点鼠标。它只要会读写文件，
就能：读 state.json 知道现在剪成什么样，往 requests/ 扔一个 JSON
说"把这 3 段复制到最前面"，软件校验版本号、执行、写回执。

为什么这么做：
  - 一单可以是一批操作，不用一条指令一次往返，省 token
  - 每单带 baseRevision，不会覆盖你刚改的东西
  - 每单有回执，能整单撤销
  - 执行完全按确定规则，不调用模型，不会"跑偏"
"""

import json
import os
import shutil
import time
import uuid
from pathlib import Path

MEP_VERSION = 1
SOFTWARE = "RefCut"
SOFTWARE_VERSION = "0.1.0"


# ---------------------------------------------------------------- 能力清单

# 每个操作：名字、说明、参数、是否需要写权限
OPS = {
    "set_timeline": {
        "desc": "整条替换时间线（首次生成时用）",
        "args": {"clips": "片段数组，每项 {srcStart, srcEnd, duration}"},
    },
    "add_clips": {
        "desc": "在指定位置插入片段",
        "args": {"at": "插入到第几段之前（0 = 最前）",
                 "clips": "片段数组"},
    },
    "remove_clips": {
        "desc": "删掉指定的片段",
        "args": {"indexes": "要删的段序号数组（从 0 开始）"},
    },
    "move_clips": {
        "desc": "把某些段挪到别的位置",
        "args": {"indexes": "要挪的段序号数组",
                 "to": "挪到第几段之前"},
    },
    "duplicate_clips": {
        "desc": "复制某些段到别的位置",
        "args": {"indexes": "要复制的段序号数组",
                 "to": "复制到第几段之前"},
    },
    "trim_clip": {
        "desc": "裁一段的头或尾",
        "args": {"index": "段序号",
                 "head": "头部裁掉几秒（可选）",
                 "tail": "尾部裁掉几秒（可选）"},
    },
    "undo": {
        "desc": "撤销最近一次修改",
        "args": {},
    },
}


# ---------------------------------------------------------------- 工作区

class Workspace:
    def __init__(self, root, project_name="未命名工程"):
        self.root = Path(root)
        self.name = project_name
        self._revision = 0
        self._history = []
        self._seen = set()

    # ------------------------------------------------------------ 建立

    def create(self, source_path, timeline=None, ref_path=None):
        """建立工作区，写清单和入口文档。"""
        self.root.mkdir(parents=True, exist_ok=True)
        for sub in ("requests", "results", "frames", "assets", "schema"):
            (self.root / sub).mkdir(exist_ok=True)

        self._write_json(self.root / "mep.json", {
            "mep": MEP_VERSION,
            "software": SOFTWARE,
            "softwareVersion": SOFTWARE_VERSION,
            "sessionId": f"s-{uuid.uuid4().hex[:12]}",
            "workspaceId": f"w-{uuid.uuid4().hex[:12]}",
            "createdAt": int(time.time() * 1000),
            "expiresAt": int((time.time() + 86400 * 7) * 1000),
            "domain": "video-editing",
            "actions": {name: spec for name, spec in OPS.items()},
            "paths": {
                "state": "state.json",
                "requests": "requests/",
                "results": "results/",
                "frames": "frames/",
                "assets": "assets/",
            },
        })

        self._write_schemas()
        self._write_readme(source_path, ref_path)
        self.publish(source_path, timeline or {"clips": [], "duration": 0,
                                               "source": source_path})
        return self.root

    def _write_schemas(self):
        for name, spec in OPS.items():
            self._write_json(self.root / "schema" / f"{name}.json", {
                "action": name,
                "description": spec["desc"],
                "arguments": spec["args"],
            })
        self._write_json(self.root / "schema" / "clip.json", {
            "description": "一个时间线片段",
            "fields": {
                "srcStart": "从原片第几秒开始（秒，小数）",
                "srcEnd": "到原片第几秒结束（秒，小数）",
                "duration": "在成片里占多长（秒，小数）",
            },
            "note": "srcEnd - srcStart 必须等于 duration；不相等时以 duration 为准。",
        })

    def _write_readme(self, source_path, ref_path):
        text = f"""# 给助手的入口

你正在剪一条视频。**不要截图，不要点鼠标，不要调 MCP。**
读这个文件夹里的文件，往 `requests/` 写 JSON，就完事了。

## 一分钟流程

1. 读 `state.json` —— 当前时间线长什么样，记下 `revision`。
2. 决定要改什么，往 `requests/<任意id>.json` 写一个单子。
3. 等 `results/<同一个id>.json` 出现，读它确认成功还是被拒。
4. 需要下一步就回到第 1 步，**重新读 state.json**（别用旧版本写）。

## 单子长这样

```json
{{
  "mep": 1,
  "who": "Codex",
  "baseRevision": 3,
  "ops": [
    {{"op": "duplicate_clips", "indexes": [12, 13], "to": 0}},
    {{"op": "remove_clips", "indexes": [20]}}
  ]
}}
```

- `baseRevision` 必须是 `state.json` 里的 `revision`。对不上会被拒（说明用户改过了）。
- 一个单子可以放多个操作，**一次提交、一次回执**，比一条一条发省很多 token。
- 单子里的操作按顺序执行；任何一个失败，整单不生效。

## 回执长这样

```json
{{"mep": 1, "id": "abc", "ok": true, "revision": 4,
 "applied": ["duplicate_clips", "remove_clips"],
 "timeline": {{"clipCount": 34, "duration": 85.4}}}}
```

失败时 `ok: false`，`error` 里有人话，`code` 里是机器码（`stale_revision` / `bad_op` / `bad_args`）。

## 能做的操作

| 操作 | 干什么 |
|---|---|
| `set_timeline` | 整条替换（首次生成） |
| `add_clips` | 在某段前插入 |
| `remove_clips` | 删掉几段 |
| `move_clips` | 挪位置 |
| `duplicate_clips` | 复制几段到别处 |
| `trim_clip` | 裁一段的头尾 |
| `undo` | 撤销上一单 |

详细参数见 `schema/` 下每个文件。

## 素材

- 原片：`{source_path}`
- 参考片：`{ref_path or "（没有）"}`
- 成片画面：`frames/`（软件按你的要求抽帧放这里，你看图判断）
- 你要用的素材：放进 `assets/`

## 规矩

- **不要直接改 `state.json`**，它由软件写。
- 一次改一大步，别一单一小步。
- 用户可能在同时手动改，`baseRevision` 对不上就重读。
"""
        (self.root / "README.md").write_text(text, encoding="utf-8")

    # ------------------------------------------------------------ 状态

    def publish(self, source_path, timeline):
        """把当前时间线写成 state.json。"""
        self._write_json(self.root / "state.json", {
            "mep": MEP_VERSION,
            "revision": self._revision,
            "updatedAt": int(time.time() * 1000),
            "source": str(source_path),
            "data": {
                "duration": round(timeline.get("duration", 0), 2),
                "clipCount": len(timeline.get("clips", [])),
                "clips": [
                    {"index": i,
                     "srcStart": c.get("srcStart", 0),
                     "srcEnd": c.get("srcEnd", 0),
                     "duration": c.get("duration", 0),
                     "start": c.get("start", 0)}
                    for i, c in enumerate(timeline.get("clips", []))
                ],
            },
        })

    def bump(self, source_path, timeline):
        self._revision += 1
        self.publish(source_path, timeline)

    # ------------------------------------------------------------ 收单

    def poll(self, source_path, timeline):
        """看看有没有新单子。返回 (新时间线, 已处理的单子说明列表)。"""
        req_dir = self.root / "requests"
        if not req_dir.exists():
            return timeline, []

        handled = []
        for path in sorted(req_dir.glob("*.json")):
            if path.name in self._seen:
                continue
            try:
                text = path.read_text(encoding="utf-8")
                req = json.loads(text)
            except Exception:
                self._seen.add(path.name)
                self._receipt(path.stem, False, "bad_json", "单子不是合法 JSON",
                              timeline)
                handled.append({"id": path.stem, "ok": False, "error": "bad_json"})
                continue

            self._seen.add(path.name)
            timeline, result = self._apply(req, source_path, timeline)
            self._receipt(path.stem, result["ok"], result.get("code", ""),
                          result.get("error", ""), timeline,
                          result.get("applied"))
            handled.append({"id": path.stem, **result})
        return timeline, handled

    def _apply(self, req, source_path, timeline):
        """校验并执行一单。任何一个操作失败，整单不生效。"""
        if req.get("mep") != MEP_VERSION:
            return timeline, {"ok": False, "code": "bad_version",
                              "error": "协议版本不对"}

        base = req.get("baseRevision")
        if base is not None and base != self._revision:
            return timeline, {
                "ok": False, "code": "stale_revision",
                "error": f"你基于版本 {base} 提交，但当前是 {self._revision}。"
                         f"说明用户刚改过，请重新读 state.json 再来。"}

        ops = req.get("ops") or []
        if not isinstance(ops, list) or not ops:
            return timeline, {"ok": False, "code": "bad_op", "error": "没有操作"}

        # 先备份，整单失败可以还原
        backup = json.loads(json.dumps(timeline))
        applied = []

        for op in ops:
            name = op.get("op")
            if name not in OPS:
                return backup, {"ok": False, "code": "bad_op",
                                "error": f"不认识的操作：{name}"}
            try:
                timeline = self._do(name, op, timeline, source_path)
                applied.append(name)
            except Exception as exc:
                return backup, {"ok": False, "code": "bad_args",
                                "error": f"{name} 失败：{exc}"}

        self._history.append(backup)
        self._reflow(timeline)
        self._revision += 1
        self.publish(source_path, timeline)
        return timeline, {"ok": True, "applied": applied}

    def _do(self, name, op, timeline, source_path):
        clips = timeline.get("clips", [])

        if name == "set_timeline":
            new = []
            for c in op["clips"]:
                new.append(self._clip(c))
            return {"clips": new, "duration": 0, "source": source_path}

        if name == "add_clips":
            at = max(0, min(int(op.get("at", len(clips))), len(clips)))
            added = [self._clip(c) for c in op["clips"]]
            return {**timeline, "clips": clips[:at] + added + clips[at:]}

        if name == "remove_clips":
            drop = {int(i) for i in op["indexes"]}
            if any(i < 0 or i >= len(clips) for i in drop):
                raise ValueError("段序号越界")
            return {**timeline, "clips": [c for i, c in enumerate(clips)
                                          if i not in drop]}

        if name == "move_clips":
            idx = [int(i) for i in op["indexes"]]
            to = max(0, min(int(op["to"]), len(clips)))
            moving = [clips[i] for i in idx]
            rest = [c for i, c in enumerate(clips) if i not in set(idx)]
            # 目标位置要按"被挪走的段在它前面"来修正
            shift = sum(1 for i in idx if i < to)
            at = max(0, min(to - shift, len(rest)))
            return {**timeline, "clips": rest[:at] + moving + rest[at:]}

        if name == "duplicate_clips":
            idx = [int(i) for i in op["indexes"]]
            to = max(0, min(int(op["to"]), len(clips)))
            copies = [json.loads(json.dumps(clips[i])) for i in idx]
            return {**timeline, "clips": clips[:to] + copies + clips[to:]}

        if name == "trim_clip":
            i = int(op["index"])
            if i < 0 or i >= len(clips):
                raise ValueError("段序号越界")
            c = dict(clips[i])
            head = float(op.get("head", 0))
            tail = float(op.get("tail", 0))
            dur = c["duration"] - head - tail
            if dur <= 0.2:
                raise ValueError("裁太短了")
            c["srcStart"] = round(c["srcStart"] + head, 2)
            c["srcEnd"] = round(c["srcEnd"] - tail, 2)
            c["duration"] = round(dur, 2)
            new = list(clips)
            new[i] = c
            return {**timeline, "clips": new}

        if name == "undo":
            if not self._history:
                raise ValueError("没有可撤销的修改")
            prev = self._history.pop()
            return prev

        raise ValueError(f"未实现：{name}")

    def _clip(self, c):
        start = float(c.get("srcStart", 0))
        end = float(c.get("srcEnd", start))
        dur = float(c.get("duration", end - start))
        return {"srcStart": round(start, 2),
                "srcEnd": round(start + dur, 2),
                "duration": round(dur, 2),
                "start": 0}

    def _reflow(self, timeline):
        cursor = 0.0
        for c in timeline.get("clips", []):
            c["start"] = round(cursor, 2)
            cursor += c["duration"]
        timeline["duration"] = round(cursor, 2)

    # ------------------------------------------------------------ 回执

    def _receipt(self, req_id, ok, code, error, timeline, applied=None):
        body = {
            "mep": MEP_VERSION,
            "id": req_id,
            "ok": ok,
            "at": int(time.time() * 1000),
            "revision": self._revision,
            "timeline": {
                "clipCount": len(timeline.get("clips", [])),
                "duration": round(timeline.get("duration", 0), 2),
            },
        }
        if ok:
            body["applied"] = applied or []
        else:
            body["code"] = code
            body["error"] = (error or "")[:1200]
        self._write_json(self.root / "results" / f"{req_id}.json", body)

    # ------------------------------------------------------------ 抽帧

    def grab_frame(self, source, seconds, tag="frame"):
        """按助手要求抽一帧，放 frames/ 给它看。"""
        import engine
        out = self.root / "frames" / f"{tag}_{seconds:.1f}s.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        engine.run([engine.FFMPEG, "-y", "-v", "error", "-ss", f"{seconds:.3f}",
                    "-i", str(source), "-frames:v", "1",
                    "-vf", "scale=960:-2", str(out)])
        return out

    # ------------------------------------------------------------ 工具

    @staticmethod
    def _write_json(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, path)


def default_root(base_dir, name):
    safe = "".join(ch for ch in name if ch not in r'\/:*?"<>|').strip() or "工程"
    return Path(base_dir) / f"{safe}.refcut"
