# -*- coding: utf-8 -*-
"""把 edit_decision 落到真实 Doc 时间线。

只做三件事：
  1. 严格校验（schema / 素材 / 时间 / 轨道 / 重叠）。
  2. 用现有 Doc API 生成 V1 + V2 + 文字轨 + marker。
  3. 失败回滚；重复应用幂等；整次应用合并成一步撤销。
"""
from __future__ import annotations

from pathlib import Path

SCHEMA = "refcut.edit-decision/1"


def _err(msg, **extra):
    out = {"ok": False, "error": str(msg)}
    out.update(extra)
    return out


def _f(v, default=0.0):
    try:
        return float(v)
    except Exception:  # noqa: BLE001
        return float(default)


def _same_path(a, b):
    try:
        pa = Path(str(a or "")).resolve()
        pb = Path(str(b or "")).resolve()
        return str(pa).lower() == str(pb).lower()
    except Exception:  # noqa: BLE001
        return str(a or "").lower() == str(b or "").lower()


def _find_asset(doc, plan):
    aid = str(plan.get("sourceId") or "")
    if aid and doc.asset(aid):
        return doc.asset(aid)
    path = str(plan.get("sourcePath") or "")
    for a in (doc.assets or {}).values():
        if _same_path(a.get("path"), path):
            return a
    return None


def validate(doc, plan):
    """返回 (asset, duration, errors)。不改工程。"""
    errors = []
    if not isinstance(plan, dict):
        return None, 0.0, ["方案不是对象"]
    if plan.get("schema") != SCHEMA:
        errors.append("方案 schema 不对：%s" % plan.get("schema"))
    if not plan.get("planId"):
        errors.append("缺 planId")
    segs = plan.get("segments") or []
    if not segs:
        errors.append("方案里没有片段")
    asset = _find_asset(doc, plan)
    if not asset:
        errors.append("工程里找不到源素材：%s" % (plan.get("sourcePath") or plan.get("sourceId")))
    duration = _f((asset or {}).get("duration")) or _f(plan.get("sourceDuration"))
    if duration <= 0:
        errors.append("源素材时长无效")
    prev_end = 0.0
    seen = set()
    for i, s in enumerate(segs):
        sid = str(s.get("segmentId") or ("s%d" % i))
        if sid in seen:
            errors.append("segmentId 重复：%s" % sid)
        seen.add(sid)
        a, b = _f(s.get("sourceStart"), -1), _f(s.get("sourceEnd"), -1)
        ts, te = _f(s.get("timelineStart"), -1), _f(s.get("timelineEnd"), -1)
        if a < 0 or b <= a:
            errors.append("%s 源时间非法：%.3f-%.3f" % (sid, a, b))
        if duration > 0 and (b > duration + 0.05 or a > duration):
            errors.append("%s 超出素材时长 %.3f" % (sid, duration))
        if ts < -0.001 or te <= ts:
            errors.append("%s 时间线时间非法：%.3f-%.3f" % (sid, ts, te))
        if ts + 0.05 < prev_end:
            errors.append("%s 与上一段时间线重叠（%.3f < %.3f）" % (sid, ts, prev_end))
        prev_end = max(prev_end, te)
        if not s.get("eventId"):
            errors.append("%s 缺 eventId，无法追溯" % sid)
    return asset, duration, errors


def _plan_markers(doc, plan_id):
    prefix = "plan:%s:applied" % plan_id
    return [m for m in doc.markers if str(m.get("label") or "").startswith(prefix)]


def apply(doc, plan, overwrite=False, on_event=None):
    """把方案应用到当前 Doc。成功返回统计；失败不改工程。"""
    ev = on_event or (lambda m: None)
    asset, duration, errors = validate(doc, plan)
    if errors:
        return _err("方案校验失败：" + "；".join(errors[:8]),
                    errors=errors[:40])

    plan_id = str(plan["planId"])
    segs = plan["segments"]
    if _plan_markers(doc, plan_id) and not overwrite:
        return {"ok": True, "alreadyApplied": True, "applied": 0,
                "planId": plan_id,
                "message": "这个方案已经应用过；要重来请 overwrite=true。"}

    # 目标轨道：V1 主轨；V2 推拉；T1 花字（被占用就新建文字轨）
    v1 = doc.clips_on("V1")
    if v1 and not overwrite:
        return _err("时间线 V1 已有内容。先清空，或传 overwrite=true 替换 AI 方案。",
                    existing=len(v1))
    if overwrite:
        old = [c["id"] for c in doc.clips if c.get("planId")]
        if old:
            ev("移除上一版 AI 片段 %d 个" % len(old))
            doc.remove_clips(old)
        left = doc.clips_on("V1")
        if left:
            return _err("V1 还有 %d 个手工片段，拒绝自动覆盖。请新建工程或先清空 V1。"
                        % len(left), existing=len(left))

    before = doc._state()
    n_undo = len(doc._undo)
    rev = doc.revision
    try:
        t1 = doc.track("T1")
        text_track = t1 if not doc.clips_on("T1") else doc.add_track("text", "T2 · AI花字")

        warn = []
        # 1) V1 主片段
        items = []
        for s in segs:
            items.append({
                "assetId": asset["id"],
                "srcStart": round(_f(s["sourceStart"]), 3),
                "srcEnd": round(_f(s["sourceEnd"]), 3),
                "start": round(_f(s["timelineStart"]), 3),
                "planId": plan_id,
                "sourceId": plan.get("sourceId") or asset["id"],
                "eventId": s.get("eventId") or "",
                "eventIds": list(s.get("eventIds") or []),
                "role": s.get("role") or "",
                "decision": s.get("decision") or "keep",
                "importance": _f(s.get("importance"), 0.0),
                "reason": s.get("reason") or "",
                "transitionIn": (s.get("transition") or {}).get("in") or "cut",
                "transitionDuration": _f((s.get("transition") or {}).get("duration"), 0.0),
            })
        clips = doc.add_clips(items, track="V1", start=None)
        ev("V1 写入 %d 段" % len(clips))

        # 2) V2 推拉（同一源、放大裁切，覆盖对应时间窗）
        punch = [s for s in segs if _f((s.get("packagingHints") or {}).get("zoom"), 1.0) > 1.01]
        v2_clips = []
        if punch:
            # 只有真的有推拉片段才建 V2，避免空轨道污染时间线
            v2 = doc.track("V2") or doc.add_track("video", "V2 · AI推拉")
            v2_items = []
            for s in punch:
                z = min(1.6, max(1.02, _f((s.get("packagingHints") or {}).get("zoom"), 1.1)))
                v2_items.append({
                    "assetId": asset["id"],
                    "srcStart": round(_f(s["sourceStart"]), 3),
                    "srcEnd": round(_f(s["sourceEnd"]), 3),
                    "start": round(_f(s["timelineStart"]), 3),
                    "planId": plan_id,
                    "sourceId": plan.get("sourceId") or asset["id"],
                    "eventId": s.get("eventId") or "",
                    "scale": z, "x": 0.5, "y": 0.5,
                    "reason": "AI 推拉",
                })
            v2_clips = doc.add_clips(v2_items, track=v2["id"], start=None)
            ev("V2 推拉 %d 段" % len(v2_clips))

        # 3) 文字轨：只在有 caption 时加，避免空文字片段
        caps = []
        cap_items = []
        for s in segs:
            cap = str((s.get("packagingHints") or {}).get("caption") or "").strip()
            if not cap:
                continue
            dur = max(0.6, min(4.0, _f(s["timelineEnd"]) - _f(s["timelineStart"])))
            cap_items.append({
                "assetId": asset["id"],
                "srcStart": 0.0, "srcEnd": round(dur, 3),
                "start": round(_f(s["timelineStart"]), 3),
                "text": cap,
                "style": "huazi",
                "planId": plan_id,
                "eventId": s.get("eventId") or "",
                "reason": "AI 重点字幕",
            })
        if cap_items:
            caps = doc.add_clips(cap_items, track=text_track["id"], start=None)
            ev("文字轨写入 %d 条" % len(caps))

        # 4) marker：每段可追溯 + 幂等标记
        for s in segs:
            doc.add_marker(_f(s["timelineStart"]),
                           "plan:%s %s %s" % (plan_id, s.get("eventId") or "", s.get("role") or ""))
        doc.add_marker(0.0, "plan:%s:applied" % plan_id)

        # 5) 整次应用合并成一步撤销
        doc._undo = doc._undo[:n_undo] + [before]
        doc._redo = []
        doc._touch()

        sfx = [s for s in segs if (s.get("packagingHints") or {}).get("sfx")]
        if sfx:
            warn.append("%d 段带音效提示，但本轮没有音效素材，未写入 A2" % len(sfx))
        return {
            "ok": True,
            "planId": plan_id,
            "applied": len(clips),
            "punchIns": len(v2_clips),
            "captions": len(caps),
            "tracks": sorted({c["track"] for c in clips + v2_clips + caps}),
            "duration": doc.duration(),
            "warnings": warn,
        }
    # KeyboardInterrupt 也算中途取消：必须回滚，不能留半条时间线。
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001
        doc._restore(before)
        doc._undo = doc._undo[:n_undo]
        doc._redo = []
        # 回滚要连 revision 一起回到原位：中途取消不该在界面上留下一次"改动"。
        doc.revision = rev
        return _err("%s: %s" % (type(exc).__name__, exc),
                    cancelled=isinstance(exc, KeyboardInterrupt))
