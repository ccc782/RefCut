# -*- coding: utf-8 -*-
"""把 edit_decision 落到真实 Doc 时间线。

只做三件事：
  1. 严格校验（schema / 素材 / 时间 / 轨道 / 重叠）。
  2. 用现有 Doc API 生成 V1 + V2 + 文字轨 + marker。
  3. 失败回滚；重复应用幂等；整次应用合并成一步撤销。
"""
from __future__ import annotations

from pathlib import Path

try:
    from core import subtitles as SUB
    from core import subsync
except ImportError:  # 直接跑 app/core/decide_apply.py 时
    import subtitles as SUB  # type: ignore
    import subsync  # type: ignore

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


def _is_plain_text(clip):
    """普通字幕 / 空样式。花字、标题、贴纸不算，不能被字幕重排冲掉。"""
    return (clip.get("style") or "subtitle") in ("", "subtitle")


def _refresh_subtitle_id(clip):
    """改过文字后重算内容 ID。ID 是内容的函数，不能留着旧文本的哈希。"""
    try:
        s0 = clip.get("sourceStart")
        s1 = clip.get("sourceEnd")
        s0 = clip.get("start") if s0 is None else s0
        s1 = float(s0) + 0.1 if s1 is None else s1
        clip["subtitleId"] = SUB.subtitle_id(
            clip.get("sourceMediaId") or "", s0, s1, clip.get("text") or "")
    except Exception:  # noqa: BLE001
        pass


def _pick_text_track(doc, exclude=()):
    """找一条没有被花字/手工文字占用的文字轨。"""
    for t in doc.tracks:
        if t.get("kind") != "text" or t.get("id") in exclude:
            continue
        busy = any((c.get("text") or "").strip() and not _is_plain_text(c)
                   for c in doc.clips_on(t["id"]))
        if not busy:
            return t
    return doc.add_track("text", "T1 · 字幕")


def _correct_subtitles_from_huazi(doc, subtitle_track, huazi_clips):
    """用 AI 校正过的花字文本，修掉同一条语音上的 ASR 同音错字。

    只改文字，不改时间；只在时间重叠、且相似度足够高时动手。这样
    「乐不私属」会变成「乐不思蜀」，但不会把别的句子改坏。
    """
    try:
        from difflib import SequenceMatcher
    except Exception:  # noqa: BLE001
        return 0
    subs = [c for c in doc.clips_on(subtitle_track) if (c.get("text") or "").strip()]
    fixed = 0
    for hz in huazi_clips:
        text = str(hz.get("text") or "").strip()
        if not text:
            continue
        h0 = _f(hz.get("start"))
        h1 = h0 + max(0.1, _f(hz.get("srcEnd")) - _f(hz.get("srcStart")))
        for sub in subs:
            s0 = _f(sub.get("start"))
            s1 = s0 + max(0.1, _f(sub.get("srcEnd")) - _f(sub.get("srcStart")))
            if s1 <= h0 + 0.02 or s0 >= h1 - 0.02:
                continue
            # 花字跨了两条字幕时，只在当前条里改前缀会把后半句挤乱。
            # 保守起见，整条花字落在这一条字幕里才改字。
            if not (h0 >= s0 - 0.05 and h1 <= s1 + 0.05):
                continue
            cue = str(sub.get("text") or "")
            best = None
            for w in range(min(len(text), len(cue)), 3, -1):
                best_k = None
                for k in range(0, len(cue) - w + 1):
                    r = SequenceMatcher(None, text[:w], cue[k:k + w],
                                        autojunk=False).ratio()
                    if best_k is None or r > best_k[0]:
                        best_k = (r, k)
                # 先取最长的可接受窗口；否则 4 个字的完全命中会盖住
                # 7 个字里只错两个同音字的正确匹配。
                if best_k and best_k[0] >= 0.70:
                    best = (best_k[0], best_k[1], w)
                    break
            if not best or best[0] < 0.70 or best[2] < 4:
                continue
            _r, k, w = best
            new = cue[:k] + text[:w] + cue[k + w:]
            if new != cue:
                sub["text"] = new
                sub["textCorrectedFrom"] = hz.get("subtitleId") or "huazi"
                _refresh_subtitle_id(sub)
                fixed += 1
    return fixed


def _derive_text_fixes(huazi_clips, transcript):
    """从「ASR 原文 vs AI 校正花字」的差异里提取同音字修正对。

    例：ASR「已经乐不私属了」、花字「已经乐不思蜀了」→
        「乐不私属」→「乐不思蜀」。
    只提取有上下文的多字片段，避免单字全局替换误伤别的台词。
    """
    fixes = {}
    tr = transcript or []
    for hz in huazi_clips:
        ca = hz.get("captionAnchor") or {}
        if ca.get("status") not in ("exact", "fuzzy"):
            continue
        try:
            seg = tr[int(ca.get("segmentIndex"))]
            a = int(ca.get("charStart"))
            b = int(ca.get("charEnd"))
        except (IndexError, TypeError, ValueError):
            continue
        src = str(seg.get("text") or "")[a:b]
        dst = str(hz.get("text") or "")
        if not src or len(src) != len(dst):
            continue
        i = 0
        while i < len(src):
            if src[i] == dst[i]:
                i += 1
                continue
            j = i
            while j < len(src) and src[j] != dst[j]:
                j += 1
            x = max(0, i - 2)
            y = min(len(src), j + 2)
            if y - x >= 2:
                fixes[src[x:y]] = dst[x:y]
            i = j
    return fixes


def _apply_text_fixes(doc, subtitle_track, fixes):
    if not fixes:
        return 0
    order = sorted(fixes.items(), key=lambda kv: -len(kv[0]))
    n = 0
    for c in doc.clips_on(subtitle_track):
        text = str(c.get("text") or "")
        if not text:
            continue
        new = text
        for a, b in order:
            new = new.replace(a, b)
        if new != text:
            c["text"] = new
            c["textCorrectedFrom"] = "caption-fix"
            _refresh_subtitle_id(c)
            n += 1
    return n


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
    # 覆盖前先确认 V1 上没有手工片段。这一步必须在删旧方案之前判断：
    # 删完再查就查不出「拒绝覆盖」的原因了，还会把旧方案白删掉。
    if overwrite:
        manual = [c["id"] for c in v1 if not c.get("planId")]
        if manual:
            return _err("V1 还有 %d 个手工片段，拒绝自动覆盖。请新建工程或先清空 V1。"
                        % len(manual), existing=len(manual))

    # 第114轮修复：快照必须在删旧片段之前采。
    # 以前 overwrite=True 先 remove_clips(old) 再 _state()，撤销栈里存的是
    # 「旧方案已经删掉」的状态——用户点应用→Ctrl+Z，回到的是一条空 V1，
    # 字幕还留着（字幕没有 planId），看起来就像「撤销把方案剪没了」。
    # 现在的顺序：先快照 → 再删旧片段 → 落新方案；任何一步失败都整体回滚。
    before = doc._state()
    n_undo = len(doc._undo)
    rev = doc.revision
    try:
        if overwrite:
            old = [c["id"] for c in doc.clips if c.get("planId")]
            if old:
                ev("移除上一版 AI 片段 %d 个" % len(old))
                doc.remove_clips(old)
        # 花字固定走独立文字轨；T1 留给逐句字幕，避免两条文字在同一轨上
        # 互相顶位置（第 113 轮错配的另一半原因就是这里混用）。
        huazi_track = None
        for t in doc.tracks:
            if (t.get("kind") == "text" and t["id"] != "T1"
                    and "花字" in str(t.get("name") or "")):
                huazi_track = t
                break
        if huazi_track is None:
            t2 = doc.track("T2")
            huazi_track = (t2 if t2 and t2.get("kind") == "text"
                           else doc.add_track("text", "T2 · AI花字"))
        subtitle_track = _pick_text_track(doc, exclude={huazi_track["id"]})

        warn = []
        # 0) 把已经跑过的词级 ASR 挂到素材上，字幕重排要用它。
        #    只读现成结果，不重新识别，避免把绑定错误藏进新 ASR。
        if not (asset.get("transcript") or []):
            tr = SUB.load_transcript(asset.get("path") or plan.get("sourcePath"))
            if tr:
                asset["transcript"] = tr
                ev("字幕稿挂载 %d 句" % len(tr))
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

        # 3) 花字：按 ASR 里的真实句位摆，不再按片段起点摆
        caps = []
        cap_items = []
        for s in segs:
            pack = s.get("packagingHints") or {}
            cap = str(pack.get("caption") or "").strip()
            if not cap:
                continue
            meta = pack.get("captionMeta") or {}
            timing = SUB.caption_timing(s, meta)
            if not timing:
                # 旧方案没有 captionMeta：用素材上现成的 ASR 再找一次。
                tr = asset.get("transcript") or []
                if tr:
                    meta = SUB.locate(tr, cap, _f(s.get("sourceStart")),
                                      _f(s.get("sourceEnd"))) or meta
                    timing = SUB.caption_timing(s, meta)
            if timing:
                start, dur = timing
                src0 = _f(meta.get("sourceStart"), _f(s.get("sourceStart")))
                src1 = _f(meta.get("sourceEnd"), src0 + dur)
                anchor_status = meta.get("status") or "exact"
            elif meta.get("status") == "unresolved":
                # 找不到这句话真正的位置：宁可不显示，也不压到别人音频上。
                warn.append("%s 花字找不到原句位置，未写入：%s"
                            % (s.get("segmentId"), cap))
                continue
            else:
                # 极旧方案且素材没有 ASR：保留原行为，但明确标记 legacy。
                start = _f(s["timelineStart"])
                dur = max(0.6, min(4.0, _f(s["timelineEnd"]) - start))
                src0, src1 = _f(s.get("sourceStart")), _f(s.get("sourceStart")) + dur
                anchor_status = "legacy"
                warn.append("%s 花字缺 ASR 锚点，按旧版起点显示：%s"
                            % (s.get("segmentId"), cap))
            cap_items.append({
                "assetId": asset["id"],
                "srcStart": round(start, 3), "srcEnd": round(start + dur, 3),
                "start": round(start, 3),
                "text": cap,
                "style": "huazi",
                "planId": plan_id,
                "eventId": s.get("eventId") or "",
                "reason": "AI 重点字幕",
                "subtitleId": SUB.subtitle_id(asset["id"], src0, src1, cap),
                "utteranceId": meta.get("utteranceId") or "",
                "sourceMediaId": asset["id"],
                "sourceStart": round(src0, 3),
                "sourceEnd": round(src1, 3),
                "timelineStart": round(start, 3),
                "timelineEnd": round(start + dur, 3),
                "speed": 1.0,
                "outputStart": round(start, 3),
                "outputEnd": round(start + dur, 3),
                "captionAnchor": {
                    "status": anchor_status,
                    "matchScore": meta.get("matchScore"),
                    "segmentIndex": meta.get("segmentIndex"),
                    "charStart": meta.get("charStart"),
                    "charEnd": meta.get("charEnd"),
                },
            })
        if cap_items:
            caps = doc.add_clips(cap_items, track=huazi_track["id"], start=None)
            ev("花字写入 %d 条（按原句位置）" % len(caps))

        # 3b) 逐句字幕：按 V1 的素材→时间线映射重排，跨剪接点断行。
        #     必须放在 V1 写完之后，否则映射表还是空的。
        cap_res = {"ok": False, "count": 0}
        try:
            cap_res = subsync.rebuild_captions(
                doc, asset_id=asset["id"], track=subtitle_track["id"],
                create=True, push_undo=False)
        except Exception as exc:  # noqa: BLE001
            warn.append("字幕重排失败：%s: %s" % (type(exc).__name__, exc))
        if not cap_res.get("ok"):
            warn.append("字幕重排未完成：%s" % (cap_res.get("error") or
                                               cap_res.get("skipped") or ""))
        else:
            ev("字幕轨写入 %d 条" % int(cap_res.get("count") or 0))
            fixed = _correct_subtitles_from_huazi(
                doc, subtitle_track["id"], caps)
            if fixed:
                ev("按花字校正字幕同音字 %d 条" % fixed)
            fixes = _derive_text_fixes(caps, asset.get("transcript") or [])
            fixed2 = _apply_text_fixes(doc, subtitle_track["id"], fixes)
            if fixed2:
                ev("同音字修正 %d 条：%s" % (
                    fixed2, "；".join("%s→%s" % (a, b)
                                     for a, b in list(fixes.items())[:4])))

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
            "subtitles": int(cap_res.get("count") or 0),
            "subtitleTrack": subtitle_track["id"],
            "huaziTrack": huazi_track["id"],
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
