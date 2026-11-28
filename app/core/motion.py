#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
.motion 格式支持
================

照 adudir-open 的 `docs/motion-format.md`（MIT）实现。

一个 `.motion` 是 ZIP，根目录必须有 `motion.json`，分两种：

    模板  "format": "motiongit-template"      写好的动效代码 + 参数 + 指南
    工程  "format": "adudir-motion-project"   你这一期的片子，带 composition.html

核心约定（这是整个格式的灵魂）：

    页面在 window.film 上声明自己：
        window.film = {
          duration: 8,
          ready: document.fonts.ready,
          frame(t) { ... }        ← 给定 t，画出确定的那一帧
          params: { accent: { type: 'color', default: '#2FD3B4' } }
        }

    **同一个 t，无论画几次、在哪台机器上画，画面都一样。**

    片段画第 T 秒时调用 frame(in + (T − at))。

所以我们能做到：
    · 动效是网页代码，能改
    · 每一帧确定，能分段并行渲染、断点续导
    · 模板永不被改，所有修改落在工程里
"""

from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from pathlib import Path

TEMPLATE_FORMAT = "motiongit-template"
PROJECT_FORMAT = "adudir-motion-project"
SPEC_VERSION = "0.1.0-draft.1"


class MotionError(Exception):
    pass


# ---------------------------------------------------------------- 读

def read_manifest(path):
    """读 .motion 的 motion.json。path 可以是 .motion 文件或解压后的目录。"""
    p = Path(path)
    if p.is_dir():
        mf = p / "motion.json"
        if not mf.exists():
            raise MotionError(f"这个目录里没有 motion.json：{p}")
        return json.loads(mf.read_text(encoding="utf-8"))

    if not zipfile.is_zipfile(p):
        raise MotionError(f"不是有效的 .motion 包（不是 ZIP）：{p}")

    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        if "motion.json" not in names:
            raise MotionError("包根目录没有 motion.json")
        return json.loads(z.read("motion.json").decode("utf-8"))


def kind_of(manifest):
    """返回 'template' / 'project' / None。"""
    fmt = (manifest or {}).get("format")
    if fmt == TEMPLATE_FORMAT:
        return "template"
    if fmt == PROJECT_FORMAT:
        return "project"
    return None


def verify_integrity(path, manifest=None):
    """核对 integrity.json 里的 SHA-256。返回 (ok, 问题列表)。"""
    p = Path(path)
    if not p.exists():
        return False, ["文件不存在"]

    issues = []
    mf = manifest or read_manifest(p)
    integ_name = (mf.get("integrity") or "integrity.json")

    if p.is_dir():
        integ = p / integ_name
        if not integ.exists():
            return True, []          # 没有清单就跳过
        try:
            data = json.loads(integ.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, [f"integrity.json 读不了：{exc}"]
        files = data.get("files") or {}
        for rel, expect in files.items():
            f = p / rel
            if not f.exists():
                issues.append(f"缺文件：{rel}")
                continue
            got = hashlib.sha256(f.read_bytes()).hexdigest()
            if got != expect:
                issues.append(f"校验不符：{rel}")
        return (not issues), issues

    with zipfile.ZipFile(p) as z:
        if integ_name not in z.namelist():
            return True, []
        try:
            data = json.loads(z.read(integ_name).decode("utf-8"))
        except Exception as exc:
            return False, [f"integrity.json 读不了：{exc}"]
        files = data.get("files") or {}
        for rel, expect in files.items():
            if rel not in z.namelist():
                issues.append(f"缺文件：{rel}")
                continue
            got = hashlib.sha256(z.read(rel)).hexdigest()
            if got != expect:
                issues.append(f"校验不符：{rel}")
    return (not issues), issues


def unpack(path, dest):
    """把 .motion 解到一个新目录。模板本身不动。"""
    p = Path(path)
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    if p.is_dir():
        shutil.copytree(p, dest, dirs_exist_ok=True)
    else:
        with zipfile.ZipFile(p) as z:
            for name in z.namelist():
                # 防目录穿越
                if name.startswith("/") or ".." in Path(name).parts:
                    continue
                z.extract(name, dest)
    return dest


def find_entry(root, manifest):
    """按 runtime.entry 找入口页面。"""
    root = Path(root)
    entry = ((manifest.get("runtime") or {}).get("entry") or "").strip()
    if entry:
        f = root / entry
        if f.exists():
            return f
    for cand in ("src/index.html", "index.html", "composition.html"):
        f = root / cand
        if f.exists():
            return f
    # 兜底：找第一个 html
    hits = list(root.rglob("*.html"))
    return hits[0] if hits else None


# ---------------------------------------------------------------- 模板 → 工程

def template_to_project(template_path, out_dir, name="未命名工程"):
    """打开一个模板 = 新建一个工程。模板本身不被改动。

    照文档第 9.1 节：
      1. 确认是 ZIP，根目录有 motion.json，必填字段齐全
      2. 有 integrity.json 的，逐个文件核对 SHA-256
      3. 把模板解到一个新的工作目录，不改模板本身
      4. 按 runtime.entry 找入口页面
      5. 写一个新工程
    """
    mf = read_manifest(template_path)
    if kind_of(mf) != "template":
        raise MotionError("这不是一个模板包（format 不是 motiongit-template）")

    for field in ("specVersion", "template", "output"):
        if field not in mf:
            raise MotionError(f"模板缺少必填字段：{field}")

    ok, issues = verify_integrity(template_path, mf)
    if not ok:
        raise MotionError("模板校验失败：\n" + "\n".join(issues[:5]))

    out = Path(out_dir)
    unpack(template_path, out)

    entry = find_entry(out, mf)
    if not entry:
        raise MotionError("模板里找不到入口页面")

    tpl = mf.get("template") or {}
    out_mf = {
        "format": PROJECT_FORMAT,
        "specVersion": "2.0.0",
        "packageProfile": "adudir-motion-project/2",
        "project": {
            "id": _new_id(),
            "name": name,
            "revision": 0,
            "source": {
                "kind": TEMPLATE_FORMAT,
                "template": tpl.get("id"),
                "version": tpl.get("version"),
                "entry": str(entry.relative_to(out)).replace("\\", "/"),
            },
        },
        "output": mf.get("output") or {"width": 1920, "height": 1080,
                                       "fps": {"num": 60, "den": 1}},
        "runtime": {"profile": "adudir.composition/1"},
    }
    (out / "motion.json").write_text(
        json.dumps(out_mf, ensure_ascii=False, indent=2), encoding="utf-8")

    # 空的 composition.html（工程的剪辑本体）
    comp = out / "composition.html"
    if not comp.exists():
        comp.write_text(_empty_composition(name), encoding="utf-8")

    return {"ok": True, "dir": str(out), "entry": str(entry),
            "manifest": out_mf, "template": tpl}


def _empty_composition(name):
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{name}</title>
<style>
  html, body {{ margin:0; padding:0; background:#000; overflow:hidden; }}
  #stage {{ position:relative; width:1920px; height:1080px; }}
  iframe {{ position:absolute; border:0; }}
</style>
</head>
<body>
<div id="stage"></div>
<script type="module">
// 这个文件就是"整部片子的剪辑"。
// 每个片段一行：用哪个页面、截哪一段、放在第几秒。
// 页面必须实现 window.film = {{ frame(t) {{...}} }}。
window.composition = {{
  clips: [],
}};
</script>
</body>
</html>
"""


def _new_id():
    import uuid
    return str(uuid.uuid4())


# ---------------------------------------------------------------- 参数

def read_params_schema(root, manifest):
    """读参数合同（JSON Schema）。"""
    rel = ((manifest.get("parameters") or {}).get("schema") or "").strip()
    if not rel:
        return None
    f = Path(root) / rel
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return None


def read_guide(root, manifest):
    """读给 AI 助手的 guide.json。"""
    ai = manifest.get("ai") or {}
    rel = (ai.get("guide") or ai.get("entry") or "guide.json").strip()
    f = Path(root) / rel
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return None


def default_preset(root, manifest):
    """读默认参数预设。"""
    rel = ((manifest.get("parameters") or {}).get("defaultPreset") or "").strip()
    if not rel:
        return {}
    f = Path(root) / rel
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def diff_params(values, defaults):
    """只记和默认值不同的部分（文档第 5.1 节）。"""
    out = {}
    for k, v in (values or {}).items():
        if defaults.get(k) != v:
            out[k] = v
    return out


# ---------------------------------------------------------------- 写

def pack(src_dir, out_path, manifest=None):
    """把一个工程目录打回 .motion（ZIP）。"""
    src = Path(src_dir)
    out = Path(out_path)
    if manifest:
        (src / "motion.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in src.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(src)
            if rel.parts and rel.parts[0] in ("__pycache__", ".git"):
                continue
            z.write(f, rel)
    return str(out)


# ---------------------------------------------------------------- 页面信息

def page_info(html_path):
    """从一个页面里抽出 film 声明（duration / params / 是否有 frame）。

    用正则粗读——不执行代码，安全。
    """
    p = Path(html_path)
    if not p.exists():
        return {}
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return {}

    import re
    info = {"hasFrame": bool(re.search(r"\bframe\s*\(", text)),
            "hasSeek": bool(re.search(r"\b(seek|renderAt)\s*\(", text)),
            "duration": None,
            "params": {}}

    m = re.search(r"duration\s*:\s*([0-9.]+)", text)
    if m:
        try:
            info["duration"] = float(m.group(1))
        except ValueError:
            pass

    # 粗读 params 声明
    for pm in re.finditer(
            r"(\w+)\s*:\s*\{\s*type\s*:\s*['\"](\w+)['\"]\s*,\s*default\s*:\s*"
            r"('[^']*'|\"[^\"]*\"|[0-9.]+|true|false)", text):
        name, typ, default = pm.group(1), pm.group(2), pm.group(3)
        if default.startswith(("'", '"')):
            default = default[1:-1]
        elif default in ("true", "false"):
            default = default == "true"
        else:
            try:
                default = float(default)
            except ValueError:
                pass
        info["params"][name] = {"type": typ, "default": default}

    return info


def list_pages(root):
    """列出包里所有页面及其信息。"""
    root = Path(root)
    out = []
    for f in sorted(root.rglob("*.html")):
        if f.name == "composition.html":
            continue
        info = page_info(f)
        out.append({
            "path": str(f.relative_to(root)).replace("\\", "/"),
            "abs": str(f),
            "name": f.stem,
            **info,
        })
    return out
