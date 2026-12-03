# -*- coding: utf-8 -*-
"""RefCut 第109轮 · 自主剪辑质量审计引擎。

设计边界
--------
1. 只读：不修改方案、决策、工程、素材和成片。
2. 证据优先：所有结论必须能回到 understanding 事件、决策快照、
   工程时间线或真实成片帧/音频。
3. 不把“工程跑通”当成“剪得好”。工程正确性和观看质量分开报告。
4. 不自动改剪辑规则。审计只输出问题、证据、原因、修复方向，
   是否采纳由人确认。

五个维度
--------
- narrative     叙事完整性：前置、问答、关系顺序、线索收束
- humor_conflict 笑点与冲突：高价值删除、上下文缺失、重复代表失效
- pacing        剪辑节奏：过长/过短、静音、话题硬跳、源区间重叠
- deletion      删减合理性：删除分类、预算、漏答、take 代表
- av            画面与声音：成片元数据、抽帧、音轨、花字、推拉层

审计快照
--------
`audit()` 返回的 snapshot 含输入文件 SHA256、参数、映射、问题和
结果指纹。`replay()` 用同一快照重新计算并比较指纹，不依赖模型。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

try:  # 允许 `python -m core.quality_audit`
    import engine  # type: ignore
except Exception:  # pragma: no cover - 测试会先注入 app 路径
    engine = None  # type: ignore


AUDIT_VERSION = "refcut.quality-audit/1"
SEVERITIES = ("P0", "P1", "P2", "P3")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}
DIMENSIONS = ("narrative", "humor_conflict", "pacing", "deletion", "av")
DIMENSION_CN = {
    "narrative": "叙事完整性",
    "humor_conflict": "笑点与冲突",
    "pacing": "剪辑节奏",
    "deletion": "删减合理性",
    "av": "画面与声音",
}

FIX_DIRECTIONS = {
    "narrative_missing_prerequisite": "改善提问与回答关系保护 / 前置事件补齐",
    "narrative_relation_order": "改善事件关系排序，避免回应先于铺垫",
    "narrative_source_overlap": "改善跨片段源区间去重与顺序校验",
    "narrative_event_truncated": "改善事件级边界，避免截断关键表达",
    "narrative_dialogue_incomplete": "改善提问/回答、质疑/回应的成对保护",
    "narrative_thread_unclosed": "改善线索级收束，保留必要结果事件",
    "humor_high_value_deleted": "改善笑点价值保护，避免高 humor 事件被误删",
    "conflict_high_value_deleted": "改善冲突价值保护，避免高 conflict 事件被误删",
    "importance_high_value_deleted": "改善重要度与上下文联合判断，不只看单一分数",
    "humor_context_missing": "改善笑点铺垫与反应镜头补齐",
    "conflict_context_missing": "改善冲突起因、升级、结果的组接",
    "budget_high_value_drop": "改善预算优先级，先压缩上下文再牺牲高价值事件",
    "deletion_replacement_missing": "改善 take 组代表版本保护：删除重复前必须确认代表已保留",
    "deletion_attribution_mismatch": "修复删除单元与事件 ID 的归属一致性",
    "deletion_model_omitted": "保留漏答定向补齐，禁止把漏答当删除",
    "deletion_uncovered": "修复候选覆盖，禁止未决定候选进入成片",
    "deletion_incomplete_analysis": "修复素材理解覆盖，未分析区间不得当作已判断",
    "pacing_segment_too_long": "改善事件级压缩与内部停顿处理",
    "pacing_segment_too_short": "改善短片段上下文，避免孤立笑点/反应",
    "pacing_silence_high": "改善静音/停顿检测与片段边界",
    "pacing_topic_jump": "改善跨话题转场与必要过渡",
    "pacing_fragmented_thread": "改善同一线索的片段组接，减少机械切碎",
    "av_black_frame": "检查片段边界与黑帧补齐",
    "av_audio_missing": "检查音轨映射与导出音频",
    "av_duration_mismatch": "检查时间线/导出时长与音画同步",
    "av_metadata_mismatch": "检查工程分辨率、帧率与导出设置",
    "av_caption_outside": "检查花字时间与片段边界",
    "av_v2_unmatched": "检查推拉层与 V1 源区间对应关系",
    "av_probe_failed": "检查成片可解码性与 ffprobe 环境",
}


# ------------------------------------------------------------------ 基础工具
def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if math.isfinite(out) else default
    except Exception:
        return default


def _round(value: Any, ndigits: int = 3) -> float:
    return round(_num(value), ndigits)


def _read_json(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fingerprint(obj: Any) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def _clip_duration(clip: dict) -> float:
    speed = _num(clip.get("speed"), 1.0) or 1.0
    return max(0.0, (_num(clip.get("srcEnd")) - _num(clip.get("srcStart"))) / speed)


def _event_ids(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(x) for x in value if str(x).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _event_id_set(*values: Any) -> set[str]:
    out: set[str] = set()
    for value in values:
        out.update(_event_ids(value))
    return out


def _short(text: Any, limit: int = 180) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:limit]


# ------------------------------------------------------------------ 输入装载
def load_inputs(
    plan_path: str | Path,
    decision_path: str | Path,
    project_path: str | Path | None = None,
    understanding_path: str | Path | None = None,
) -> dict:
    plan_path = Path(plan_path).resolve()
    decision_path = Path(decision_path).resolve()
    plan = _read_json(plan_path)
    decision = _read_json(decision_path)
    if understanding_path is None:
        understanding_path = (decision.get("understanding") or {}).get("path")
    understanding_path = Path(str(understanding_path)).resolve() if understanding_path else None
    understanding = _read_json(understanding_path) if understanding_path and understanding_path.exists() else {}
    project_path = Path(project_path).resolve() if project_path else None
    project = _read_json(project_path) if project_path and project_path.exists() else {}
    return {
        "plan": plan,
        "decision": decision,
        "understanding": understanding,
        "project": project,
        "paths": {
            "plan": str(plan_path),
            "decision": str(decision_path),
            "understanding": str(understanding_path) if understanding_path else "",
            "project": str(project_path) if project_path else "",
        },
    }


def _source_text(utterances: list[dict], start: float, end: float, limit: int = 700) -> tuple[str, list]:
    hits = [
        u for u in utterances
        if _num(u.get("end")) > start and _num(u.get("start")) < end and str(u.get("text") or "").strip()
    ]
    text = " ".join(str(u.get("text")).strip() for u in hits)
    return text[:limit], [u.get("i") for u in hits]


def _context_text(utterances: list[dict], start: float, end: float, pad: float = 10.0,
                  limit: int = 500) -> dict:
    before = [
        u for u in utterances
        if _num(u.get("end")) <= start and _num(u.get("end")) >= start - pad
    ][-4:]
    after = [
        u for u in utterances
        if _num(u.get("start")) >= end and _num(u.get("start")) <= end + pad
    ][:4]
    return {
        "before": _short(" ".join(str(u.get("text") or "") for u in before), limit),
        "after": _short(" ".join(str(u.get("text") or "") for u in after), limit),
    }


# ------------------------------------------------------------------ 映射构建
def build_mapping(plan: dict, decision: dict, understanding: dict,
                  project: dict | None = None) -> dict:
    """建立原素材事件 ↔ 成片片段 ↔ 删除记录的双向索引。"""
    project = project or {}
    events = {str(e.get("id")): e for e in (understanding.get("events") or []) if e.get("id")}
    utterances = understanding.get("utterances") or []
    event_thread: dict[str, str] = {}
    for thread in understanding.get("threads") or []:
        topic = str(thread.get("topic") or "")
        for raw in thread.get("events") or []:
            eid = "e%s" % raw if str(raw).isdigit() else str(raw)
            event_thread[eid] = topic
    clips = project.get("clips") or []
    v1 = [c for c in clips if str(c.get("track")) == "V1"]
    t1 = [c for c in clips if str(c.get("track")) == "T1"]
    v2 = [c for c in clips if str(c.get("track")) == "V2"]

    snapshot = ((decision.get("input") or {}).get("snapshot") or {}).get("candidates") or []
    units = snapshot or decision.get("candidates") or []
    unit_by_id = {str(u.get("unitId")): u for u in units if u.get("unitId")}
    selected_units = set(str(x) for x in ((decision.get("selection") or {}).get("chosen") or []))

    segments: list[dict] = []
    used_clip_ids: set[str] = set()
    for seg in plan.get("segments") or []:
        primary = str(seg.get("eventId") or "")
        seg_event_ids = _event_ids(seg.get("eventIds")) or ([primary] if primary else [])
        event = events.get(primary, {})
        timeline_start = _num(seg.get("timelineStart"))
        timeline_end = _num(seg.get("timelineEnd"))
        candidates = [c for c in v1 if str(c.get("eventId")) == primary]
        if not candidates:
            candidates = [
                c for c in v1
                if _event_id_set(c.get("eventIds")) & set(seg_event_ids)
            ]
        clip = min(candidates, key=lambda c: abs(_num(c.get("start")) - timeline_start)) if candidates else None
        if clip is not None:
            output_start = _num(clip.get("start"))
            output_end = output_start + _clip_duration(clip)
            used_clip_ids.add(str(clip.get("id")))
        else:
            output_start, output_end = timeline_start, timeline_end
        source_start = _num(seg.get("sourceStart"))
        source_end = _num(seg.get("sourceEnd"))
        event_duration = max(0.0, _num(event.get("end")) - _num(event.get("start")))
        source_duration = max(0.0, source_end - source_start)
        coverage = min(1.0, source_duration / event_duration) if event_duration > 0 else 0.0
        related = sorted(_event_id_set(
            seg.get("linkedEvents"),
            event.get("relatedEventIds"),
        ))
        unit_id = ""
        for uid, unit in unit_by_id.items():
            if str(unit.get("eventId")) == primary and uid in selected_units:
                if abs(_num(unit.get("start")) - source_start) <= max(1.0, source_duration * 0.1):
                    unit_id = uid
                    break
        if not unit_id:
            for uid in selected_units:
                unit = unit_by_id.get(uid) or {}
                if str(unit.get("eventId")) == primary:
                    unit_id = uid
                    break
        text, utterance_ids = _source_text(utterances, source_start, source_end)
        segments.append({
            "segmentId": str(seg.get("segmentId") or ""),
            "clipId": str(clip.get("id")) if clip else "",
            "unitId": unit_id,
            "sourceEventId": primary,
            "sourceEventIds": seg_event_ids,
            "sourceStart": _round(source_start),
            "sourceEnd": _round(source_end),
            "sourceDuration": _round(source_duration),
            "outputStart": _round(output_start),
            "outputEnd": _round(output_end),
            "outputDuration": _round(max(0.0, output_end - output_start)),
            "decision": str((clip or {}).get("decision") or seg.get("decision") or "keep"),
            "decisionReason": _short((clip or {}).get("reason") or seg.get("reason"), 260),
            "importance": _round((clip or {}).get("importance", seg.get("importance")), 4),
            "narrativeRole": str(event.get("arcRole") or seg.get("role") or ""),
            "eventType": str(event.get("type") or ""),
            "eventForm": str(event.get("eventForm") or ""),
            "thread": _short(event.get("thread") or event_thread.get(primary) or "", 80),
            "relatedEventIds": related,
            "parentEventId": str(event.get("parentEventId") or ""),
            "groupId": str(seg.get("groupId") or event.get("groupId") or ""),
            "eventDuration": _round(event_duration),
            "coverageRatio": _round(coverage, 4),
            "sourceText": text,
            "utteranceIds": utterance_ids,
            "auditStatus": "mapped" if clip is not None and event else ("partial" if event or clip else "unmapped"),
            "hasT1": any(str(c.get("eventId")) == primary for c in t1),
            "hasV2": any(str(c.get("eventId")) == primary for c in v2),
        })
    segments.sort(key=lambda x: (x["outputStart"], x["segmentId"]))

    # 删除记录：方案 cut + 覆盖审计 + 决策 notChosen 合并
    merged: dict[str, dict] = {}

    def _ensure(uid: str) -> dict:
        if uid not in merged:
            unit = unit_by_id.get(uid) or {}
            merged[uid] = {
                "unitId": uid,
                "eventId": str(unit.get("eventId") or ""),
                "eventIdCandidates": set(),
                "sourceStart": _round(unit.get("start")),
                "sourceEnd": _round(unit.get("end")),
                "type": str(unit.get("type") or ""),
                "importance": _round(unit.get("importance"), 4),
                "contextTier": str(unit.get("contextTier") or ""),
                "kind": "other",
                "status": "cut",
                "reason": "",
                "detail": "",
                "replaceWith": "",
                "takeGroupId": str(unit.get("takeGroupId") or ""),
                "takeGroupRole": str(unit.get("takeGroupRole") or ""),
                "attributionMismatch": False,
            }
        return merged[uid]

    for row in plan.get("cut") or []:
        uid = str(row.get("id") or "")
        if not uid:
            continue
        item = _ensure(uid)
        item["eventIdCandidates"].add(str(row.get("eventId") or ""))
        item["sourceStart"] = _round(row.get("start", item["sourceStart"]))
        item["sourceEnd"] = _round(row.get("end", item["sourceEnd"]))
        item["kind"] = str(row.get("kind") or item["kind"])
        item["status"] = "cut"
        item["reason"] = _short(row.get("reason") or item["reason"], 260)
        item["replaceWith"] = str(row.get("replaceWith") or item["replaceWith"] or "")

    coverage = plan.get("coverageAudit") or {}
    for row in coverage.get("rows") or []:
        uid = str(row.get("unitId") or "")
        if not uid:
            continue
        item = _ensure(uid)
        item["eventIdCandidates"].add(str(row.get("eventId") or ""))
        item["sourceStart"] = _round(row.get("start", item["sourceStart"]))
        item["sourceEnd"] = _round(row.get("end", item["sourceEnd"]))
        item["type"] = str(row.get("type") or item["type"])
        item["importance"] = _round(row.get("importance", item["importance"]), 4)
        item["contextTier"] = str(row.get("contextTier") or item["contextTier"])
        reason = str(row.get("reason") or "")
        detail = str(row.get("detail") or "")
        item["detail"] = _short(detail or item["detail"], 300)
        if reason.startswith("llm_cut:"):
            item["kind"] = reason.split(":", 1)[1] or item["kind"]
            item["status"] = "llm_cut"
        elif reason:
            item["kind"] = reason
            item["status"] = reason
        if detail and not item["reason"]:
            item["reason"] = _short(detail, 260)

    for row in ((decision.get("selection") or {}).get("notChosen") or []):
        uid = str(row.get("unitId") or "")
        if not uid:
            continue
        item = _ensure(uid)
        item["eventIdCandidates"].add(str(row.get("eventId") or ""))
        item["sourceStart"] = _round(row.get("start", item["sourceStart"]))
        item["sourceEnd"] = _round(row.get("end", item["sourceEnd"]))
        item["type"] = str(row.get("type") or item["type"])
        item["importance"] = _round(row.get("importance", item["importance"]), 4)
        if item["status"] == "cut" and item["kind"] == "other":
            item["status"] = "not_selected"
            item["kind"] = "not_selected"
        if not item["reason"]:
            item["reason"] = _short(row.get("reason") or "模型未选", 260)

    cuts: list[dict] = []
    for item in merged.values():
        if item["unitId"] in selected_units:
            continue
        event_ids = sorted(x for x in item["eventIdCandidates"] if x)

        def _event_score(eid: str) -> float:
            value = (events.get(eid) or {}).get("value") or {}
            return max(_num(value.get("humor")), _num(value.get("conflict")),
                       _num(value.get("narrative")), _num(value.get("info")))

        primary = max(event_ids, key=_event_score) if event_ids else item["eventId"]
        event = events.get(primary, {})
        value = event.get("value") or {}
        replacement_kept = None
        if item["replaceWith"]:
            replacement_kept = item["replaceWith"] in selected_units
        item.update({
            "eventId": primary,
            "eventIds": event_ids,
            "attributionMismatch": len(event_ids) > 1,
            "eventType": str(event.get("type") or item["type"] or ""),
            "eventForm": str(event.get("eventForm") or ""),
            "arcRole": str(event.get("arcRole") or ""),
            "summary": _short(event.get("summary"), 220),
            "value": value,
            "replacementKept": replacement_kept,
        })
        item.pop("eventIdCandidates", None)
        cuts.append(item)
    cuts.sort(key=lambda x: (_num(x.get("sourceStart")), str(x.get("unitId"))))

    by_source_event: dict[str, list[dict]] = {}
    for seg in segments:
        for eid in seg["sourceEventIds"] or [seg["sourceEventId"]]:
            by_source_event.setdefault(str(eid), []).append({"type": "segment", "segmentId": seg["segmentId"]})
    for cut in cuts:
        for eid in cut["eventIds"] or [cut["eventId"]]:
            by_source_event.setdefault(str(eid), []).append({"type": "cut", "unitId": cut["unitId"]})
    by_output = {seg["clipId"]: seg for seg in segments if seg["clipId"]}
    by_unit = {seg["unitId"]: seg for seg in segments if seg["unitId"]}

    mapped_v1 = sum(1 for c in v1 if str(c.get("id")) in used_clip_ids)
    mapping_ok = (
        bool(segments)
        and mapped_v1 == len(v1)
        and all(seg["clipId"] for seg in segments)
        and all(seg["sourceEventId"] for seg in segments)
    )
    stats = {
        "segments": len(segments),
        "mappedSegments": sum(1 for s in segments if s["clipId"]),
        "v1Clips": len(v1),
        "mappedV1Clips": mapped_v1,
        "t1Clips": len(t1),
        "v2Clips": len(v2),
        "cutUnits": len(cuts),
        "cutEvents": len({c["eventId"] for c in cuts if c["eventId"]}),
        "keptEvents": len({s["sourceEventId"] for s in segments if s["sourceEventId"]}),
        "understandingEvents": len(events),
        "mappingOk": bool(mapping_ok),
        "roundTripOk": bool(
            all(by_output.get(s["clipId"]) is s for s in segments if s["clipId"])
            and all(s["segmentId"] in {x.get("segmentId") for x in by_source_event.get(s["sourceEventId"], [])} for s in segments)
        ),
    }
    return {
        "segments": segments,
        "cuts": cuts,
        "bySourceEvent": by_source_event,
        "byOutput": by_output,
        "byUnit": by_unit,
        "stats": stats,
        "units": unit_by_id,
        "selectedUnits": sorted(selected_units),
        "events": events,
        "utterances": utterances,
        "project": project,
        "sourcePath": str(plan.get("sourcePath") or (decision.get("source") or {}).get("path") or ""),
    }


# ------------------------------------------------------------------ 问题对象
def _issue(
    code: str,
    level: str,
    dimension: str,
    title: str,
    description: str,
    *,
    evidence: dict | None = None,
    cause: str = "",
    fix: str = "",
    confidence: float = 0.8,
    source: str = "rule",
    event_ids: list[str] | None = None,
    unit_ids: list[str] | None = None,
    source_range: tuple[float, float] | None = None,
    output_range: tuple[float, float] | None = None,
    status: str = "open",
) -> dict:
    event_ids = [str(x) for x in (event_ids or []) if str(x)]
    unit_ids = [str(x) for x in (unit_ids or []) if str(x)]
    return {
        "issueId": "",
        "code": code,
        "level": level,
        "dimension": dimension,
        "dimensionCn": DIMENSION_CN.get(dimension, dimension),
        "title": title,
        "description": _short(description, 700),
        "evidence": evidence or {},
        "cause": _short(cause, 400),
        "fixSuggestion": fix or FIX_DIRECTIONS.get(code, "人工复核后决定"),
        "fixDirection": FIX_DIRECTIONS.get(code, "人工复核后决定"),
        "confidence": round(max(0.0, min(1.0, confidence)), 3),
        "source": source,
        "eventIds": event_ids,
        "unitIds": unit_ids,
        "sourceStart": _round(source_range[0]) if source_range else None,
        "sourceEnd": _round(source_range[1]) if source_range else None,
        "outputStart": _round(output_range[0]) if output_range else None,
        "outputEnd": _round(output_range[1]) if output_range else None,
        "status": status,
    }


def _dedupe_issues(issues: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for issue in issues:
        key = "|".join([
            issue["code"],
            ",".join(sorted(issue.get("unitIds") or [])),
            ",".join(sorted(issue.get("eventIds") or [])),
            str(issue.get("sourceStart")),
        ])
        if key not in seen:
            seen[key] = issue
        else:
            old = seen[key]
            # 保留更高等级、更高置信度的版本，合并证据
            if (SEVERITY_RANK[issue["level"]], -issue["confidence"]) < (
                SEVERITY_RANK[old["level"]], -old["confidence"]
            ):
                merged_evidence = dict(old.get("evidence") or {})
                merged_evidence.update(issue.get("evidence") or {})
                issue["evidence"] = merged_evidence
                seen[key] = issue
    out = list(seen.values())
    out.sort(key=lambda x: (
        SEVERITY_RANK.get(x["level"], 9),
        DIMENSIONS.index(x["dimension"]) if x["dimension"] in DIMENSIONS else 9,
        x["code"],
        x.get("sourceStart") if x.get("sourceStart") is not None else 1e18,
    ))
    for idx, issue in enumerate(out, 1):
        issue["issueId"] = "Q%03d" % idx
    return out


# ------------------------------------------------------------------ 五个维度
def _check_narrative(mapping: dict) -> list[dict]:
    issues: list[dict] = []
    segments = mapping["segments"]
    events = mapping["events"]
    selected_units = set(mapping["selectedUnits"])
    unit_by_id = mapping["units"]
    selected_events: set[str] = set()
    for seg in segments:
        selected_events.update(seg["sourceEventIds"] or [seg["sourceEventId"]])
    out_by_event: dict[str, list[dict]] = {}
    for seg in segments:
        for eid in seg["sourceEventIds"] or [seg["sourceEventId"]]:
            out_by_event.setdefault(str(eid), []).append(seg)

    # 1) requires 缺失 -> P0
    for uid in sorted(selected_units):
        unit = unit_by_id.get(uid) or {}
        requires = [str(x) for x in (unit.get("requires") or []) if str(x)]
        missing = [x for x in requires if x not in selected_units]
        if missing:
            seg = mapping["byUnit"].get(uid) or {}
            issues.append(_issue(
                "narrative_missing_prerequisite", "P0", "narrative",
                "保留片段缺少必要前置",
                "片段 %s 依赖的前置单元 %s 未被保留，观众可能看不懂当前内容。" % (uid, ", ".join(missing)),
                evidence={"requires": requires, "missing": missing, "segment": seg.get("segmentId")},
                cause="预算/模型取舍破坏了事件前置关系",
                confidence=0.95,
                event_ids=[seg.get("sourceEventId")] if seg.get("sourceEventId") else [],
                unit_ids=[uid],
                source_range=(seg.get("sourceStart"), seg.get("sourceEnd")) if seg else None,
                output_range=(seg.get("outputStart"), seg.get("outputEnd")) if seg else None,
            ))

    # 2) 关系顺序倒置（父事件/回应出现在后面）
    for seg in segments:
        event = events.get(seg["sourceEventId"]) or {}
        parent = str(event.get("parentEventId") or "")
        if parent and parent in selected_events and parent != seg["sourceEventId"]:
            parent_seg = (out_by_event.get(parent) or [None])[0]
            if parent_seg and parent_seg["outputStart"] > seg["outputStart"] + 0.5:
                issues.append(_issue(
                    "narrative_relation_order", "P2", "narrative",
                    "回应/结果先于铺垫出现",
                    "事件 %s 是 %s 的回应/结果，但在成片中先出现（%.2fs < %.2fs）。可能是冷开场，也可能造成观众理解断层。"
                    % (seg["sourceEventId"], parent, seg["outputStart"], parent_seg["outputStart"]),
                    evidence={
                        "event": seg["sourceEventId"], "parent": parent,
                        "eventArcRole": event.get("arcRole"),
                        "eventSummary": _short(event.get("summary"), 160),
                        "parentSummary": _short((events.get(parent) or {}).get("summary"), 160),
                    },
                    cause="成片顺序按价值/节奏重排，但未校验事件关系方向",
                    confidence=0.55,
                    event_ids=[seg["sourceEventId"], parent],
                    source_range=(seg["sourceStart"], seg["sourceEnd"]),
                    output_range=(seg["outputStart"], seg["outputEnd"]),
                    status="UNVERIFIED",
                ))

    # 3) 源区间重叠 / 倒置
    for i, left in enumerate(segments):
        for right in segments[i + 1:]:
            overlap = min(left["sourceEnd"], right["sourceEnd"]) - max(left["sourceStart"], right["sourceStart"])
            if overlap > 0.5:
                issues.append(_issue(
                    "narrative_source_overlap", "P2", "narrative",
                    "两个成片片段使用了重叠的原素材区间",
                    "片段 %s 与 %s 的源区间重叠 %.2fs，可能造成重复表达或前后倒置。"
                    % (left["segmentId"], right["segmentId"], overlap),
                    evidence={
                        "left": {"segment": left["segmentId"], "source": [left["sourceStart"], left["sourceEnd"]],
                                 "output": [left["outputStart"], left["outputEnd"]]},
                        "right": {"segment": right["segmentId"], "source": [right["sourceStart"], right["sourceEnd"]],
                                  "output": [right["outputStart"], right["outputEnd"]]},
                        "overlapSeconds": round(overlap, 3),
                    },
                    cause="跨事件边界/叙事组接未做源区间去重",
                    confidence=0.9,
                    event_ids=[left["sourceEventId"], right["sourceEventId"]],
                    source_range=(max(left["sourceStart"], right["sourceStart"]),
                                  min(left["sourceEnd"], right["sourceEnd"])),
                    output_range=(min(left["outputStart"], right["outputStart"]),
                                  max(left["outputEnd"], right["outputEnd"])),
                ))

    # 4) 事件覆盖不足
    for seg in segments:
        if seg["eventDuration"] >= 8 and seg["coverageRatio"] < 0.7:
            issues.append(_issue(
                "narrative_event_truncated", "P2", "narrative",
                "事件只保留了一部分",
                "事件 %s 原长 %.2fs，片段只覆盖 %.2fs（%.0f%%）。可能截断关键表达或结果。"
                % (seg["sourceEventId"], seg["eventDuration"], seg["sourceDuration"],
                   seg["coverageRatio"] * 100),
                evidence={
                    "segment": seg["segmentId"], "eventDuration": seg["eventDuration"],
                    "segmentDuration": seg["sourceDuration"], "coverageRatio": seg["coverageRatio"],
                    "eventSummary": _short((events.get(seg["sourceEventId"]) or {}).get("summary"), 180),
                },
                cause="片段边界按预算/清理裁剪，未校验事件完整性",
                confidence=0.7,
                event_ids=[seg["sourceEventId"]],
                source_range=(seg["sourceStart"], seg["sourceEnd"]),
                output_range=(seg["outputStart"], seg["outputEnd"]),
            ))

    # 5) 可能问答不完整（单方质疑/冲突，无关联事件，摘要无回应词）
    response_words = ("回应", "回答", "解释", "否认", "反问", "澄清", "道歉", "承认")
    for seg in segments:
        event = events.get(seg["sourceEventId"]) or {}
        if str(event.get("eventForm")) != "单方":
            continue
        if str(event.get("type")) not in ("质疑", "提问", "争论", "现场冲突"):
            continue
        related_selected = [x for x in (event.get("relatedEventIds") or []) if str(x) in selected_events]
        summary = str(event.get("summary") or "")
        if related_selected or any(w in summary for w in response_words):
            continue
        issues.append(_issue(
            "narrative_dialogue_incomplete", "P2", "narrative",
            "单方质疑/冲突可能缺少回应",
            "事件 %s 是单方%s，未关联到已保留的回应事件；摘要中也没有明确回应。需要人工确认是否问答不完整。"
            % (seg["sourceEventId"], event.get("type")),
            evidence={
                "segment": seg["segmentId"], "eventType": event.get("type"),
                "eventForm": event.get("eventForm"), "summary": _short(summary, 200),
                "relatedEventIds": event.get("relatedEventIds") or [],
            },
            cause="事件关系未识别或回应事件被删除",
            confidence=0.45,
            event_ids=[seg["sourceEventId"]],
            source_range=(seg["sourceStart"], seg["sourceEnd"]),
            output_range=(seg["outputStart"], seg["outputEnd"]),
            status="UNVERIFIED",
        ))

    # 6) 线索有始无终
    for thread in mapping.get("threads") or []:
        thread_events = ["e%s" % x if str(x).isdigit() else str(x) for x in (thread.get("events") or [])]
        kept = [x for x in thread_events if x in selected_events]
        if len(kept) < 2:
            continue
        result_events = []
        for eid in thread_events:
            event = events.get(eid) or {}
            if str(event.get("type")) in ("结果", "收尾") or str(event.get("arcRole")) in ("结果", "收尾"):
                result_events.append(eid)
        if result_events and not any(x in selected_events for x in result_events):
            related_segments = [s for s in segments if s["sourceEventId"] in kept]
            src_start = min((s["sourceStart"] for s in related_segments), default=None)
            src_end = max((s["sourceEnd"] for s in related_segments), default=None)
            out_start = min((s["outputStart"] for s in related_segments), default=None)
            out_end = max((s["outputEnd"] for s in related_segments), default=None)
            issues.append(_issue(
                "narrative_thread_unclosed", "P2", "narrative",
                "叙事线索有始无终",
                "线索“%s”保留了 %d 个事件（%s），但结果事件 %s 未保留。"
                % (_short(thread.get("topic"), 40), len(kept), ", ".join(kept), ", ".join(result_events)),
                evidence={
                    "thread": _short(thread.get("topic"), 80),
                    "kept": kept, "resultEvents": result_events,
                    "note": _short(thread.get("note"), 260),
                },
                cause="按片段价值取舍，没有按线索闭环检查",
                confidence=0.55,
                event_ids=kept + result_events,
                source_range=(src_start, src_end) if src_start is not None else None,
                output_range=(out_start, out_end) if out_start is not None else None,
                status="UNVERIFIED",
            ))
    return issues


def _check_humor_conflict(mapping: dict) -> list[dict]:
    issues: list[dict] = []
    events = mapping["events"]
    selected_units = set(mapping.get("selectedUnits") or [])
    selected_events: set[str] = set()
    for seg in mapping["segments"]:
        selected_events.update(seg["sourceEventIds"] or [seg["sourceEventId"]])
    seen_units: set[str] = set()
    seen_events: set[str] = set()
    seen_replacements: set[tuple[str, str]] = set()

    for cut in mapping["cuts"]:
        uid = cut["unitId"]
        event = events.get(cut["eventId"]) or {}
        value = event.get("value") or {}
        humor = _num(value.get("humor"))
        conflict = _num(value.get("conflict"))
        importance = _num(cut.get("importance"), _num(value.get("narrative")))
        range_src = (cut.get("sourceStart"), cut.get("sourceEnd"))
        common = {
            "evidence": {
                "unitId": uid, "eventId": cut["eventId"], "kind": cut["kind"],
                "status": cut["status"], "reason": cut.get("reason"),
                "importance": importance, "humor": humor, "conflict": conflict,
                "summary": _short(event.get("summary"), 220),
                "replaceWith": cut.get("replaceWith") or "",
                "replacementKept": cut.get("replacementKept"),
            },
            "event_ids": cut.get("eventIds") or [cut["eventId"]],
            "unit_ids": [uid],
            "source_range": range_src,
        }
        replacement = str(cut.get("replaceWith") or "")
        if not replacement and cut.get("kind") == "duplicate":
            found = re.findall(r"(?<![0-9A-Za-z])u[0-9a-f]{8,}", "%s %s" % (cut.get("reason"), cut.get("detail")))
            replacement = found[0] if found else ""
        replacement_kept = (replacement in selected_units) if replacement else None
        common["evidence"]["replaceWith"] = replacement
        common["evidence"]["replacementKept"] = replacement_kept
        if replacement and replacement_kept is False:
            rep_key = (cut["eventId"], replacement)
            if rep_key in seen_replacements:
                continue
            seen_replacements.add(rep_key)
            strong = bool(cut.get("replaceWith")) or any(
                word in "%s %s" % (cut.get("reason"), cut.get("detail"))
                for word in ("代表", "保留其一", "替代", "同结果", "同组")
            )
            issues.append(_issue(
                "deletion_replacement_missing", "P1" if strong else "P2", "humor_conflict",
                "重复删除指向的代表版本也未保留" if strong else "重复删除声称的替代片段未保留",
                "单元 %s（事件 %s）按重复删除，指向代表 %s，但该代表同样未进入成片，导致整组内容全部丢失。"
                % (uid, cut["eventId"], replacement),
                cause="take 组代表选择与最终保留集合脱节",
                confidence=0.95 if strong else 0.7,
                **common,
            ))
            seen_units.add(uid)
            seen_events.add(cut["eventId"])
            continue
        if cut.get("kind") == "duplicate" and not replacement:
            issues.append(_issue(
                "deletion_replacement_missing", "P2", "humor_conflict",
                "重复删除缺少可验证的代表版本",
                "单元 %s（事件 %s）被标记为重复，但没有可验证的替代单元。"
                % (uid, cut["eventId"]),
                cause="重复判断没有绑定已保留的代表版本",
                confidence=0.6,
                **common,
            ))
            seen_units.add(uid)
            continue
        if humor >= 0.8:
            issues.append(_issue(
                "humor_high_value_deleted", "P1", "humor_conflict",
                "高价值笑点被删除",
                "事件 %s 的 humor=%.2f，但以 %s 删除：%s"
                % (cut["eventId"], humor, cut["kind"], _short(cut.get("reason"), 160)),
                cause="笑点价值没有进入删除决策，或被“时长/主线”单一规则压过",
                confidence=0.8,
                **common,
            ))
            seen_units.add(uid)
            seen_events.add(cut["eventId"])
        elif conflict >= 0.75:
            issues.append(_issue(
                "conflict_high_value_deleted", "P1", "humor_conflict",
                "高价值冲突被删除",
                "事件 %s 的 conflict=%.2f，但以 %s 删除：%s"
                % (cut["eventId"], conflict, cut["kind"], _short(cut.get("reason"), 160)),
                cause="冲突价值没有进入删除决策，或被“重复/上下文”规则误伤",
                confidence=0.8,
                **common,
            ))
            seen_units.add(uid)
            seen_events.add(cut["eventId"])
        elif importance >= 0.75:
            if cut["eventId"] in seen_events:
                continue
            issues.append(_issue(
                "importance_high_value_deleted", "P2", "humor_conflict",
                "高重要度事件被删除",
                "事件 %s 的重要度为 %.2f，但以 %s 删除：%s"
                % (cut["eventId"], importance, cut["kind"], _short(cut.get("reason"), 160)),
                cause="重要度与上下文/预算的联合判断不足",
                confidence=0.65,
                **common,
            ))
            seen_units.add(uid)

    # 保留的高价值事件缺少上下文
    for seg in mapping["segments"]:
        event = events.get(seg["sourceEventId"]) or {}
        value = event.get("value") or {}
        related = [str(x) for x in (event.get("relatedEventIds") or []) if str(x)]
        related_selected = [x for x in related if x in selected_events]
        humor = _num(value.get("humor"))
        conflict = _num(value.get("conflict"))
        if humor >= 0.6 and related and not related_selected:
            issues.append(_issue(
                "humor_context_missing", "P2", "humor_conflict",
                "保留的笑点缺少铺垫/反应",
                "事件 %s（humor=%.2f）已保留，但关联事件 %s 均未保留。"
                % (seg["sourceEventId"], humor, ", ".join(related[:6])),
                evidence={"segment": seg["segmentId"], "related": related,
                          "summary": _short(event.get("summary"), 180)},
                cause="笑点按单事件保留，未补齐上下文",
                confidence=0.6,
                event_ids=[seg["sourceEventId"]] + related[:6],
                source_range=(seg["sourceStart"], seg["sourceEnd"]),
                output_range=(seg["outputStart"], seg["outputEnd"]),
                status="UNVERIFIED",
            ))
        if conflict >= 0.6 and related and not related_selected:
            issues.append(_issue(
                "conflict_context_missing", "P2", "humor_conflict",
                "保留的冲突缺少升级/结果",
                "事件 %s（conflict=%.2f）已保留，但关联事件 %s 均未保留。"
                % (seg["sourceEventId"], conflict, ", ".join(related[:6])),
                evidence={"segment": seg["segmentId"], "related": related,
                          "summary": _short(event.get("summary"), 180)},
                cause="冲突按单事件保留，未补齐升级/结果",
                confidence=0.55,
                event_ids=[seg["sourceEventId"]] + related[:6],
                source_range=(seg["sourceStart"], seg["sourceEnd"]),
                output_range=(seg["outputStart"], seg["outputEnd"]),
                status="UNVERIFIED",
            ))
    return issues


def _check_pacing(mapping: dict, av: dict | None = None) -> list[dict]:
    issues: list[dict] = []
    segments = mapping["segments"]
    av_segments = {x.get("segmentId"): x for x in ((av or {}).get("segments") or [])}
    for seg in segments:
        duration = seg["outputDuration"]
        if duration > 45:
            issues.append(_issue(
                "pacing_segment_too_long", "P2", "pacing",
                "单段时长偏长",
                "片段 %s 时长 %.2fs，超过 45s。需要确认内部是否有可压缩停顿或重复表达。"
                % (seg["segmentId"], duration),
                evidence={"segment": seg["segmentId"], "duration": duration,
                          "role": seg["narrativeRole"], "summary": _short(seg["sourceText"], 180)},
                cause="事件级压缩不足或长事件未拆分",
                confidence=0.55,
                event_ids=[seg["sourceEventId"]],
                source_range=(seg["sourceStart"], seg["sourceEnd"]),
                output_range=(seg["outputStart"], seg["outputEnd"]),
                status="UNVERIFIED",
            ))
        if duration < 6:
            issues.append(_issue(
                "pacing_segment_too_short", "P2", "pacing",
                "单段时长偏短",
                "片段 %s 只有 %.2fs，可能不足以建立铺垫或反应。"
                % (seg["segmentId"], duration),
                evidence={"segment": seg["segmentId"], "duration": duration,
                          "role": seg["narrativeRole"], "summary": _short(seg["sourceText"], 180)},
                cause="短片段独立成段，上下文被切断",
                confidence=0.6,
                event_ids=[seg["sourceEventId"]],
                source_range=(seg["sourceStart"], seg["sourceEnd"]),
                output_range=(seg["outputStart"], seg["outputEnd"]),
                status="UNVERIFIED",
            ))
        avs = av_segments.get(seg["segmentId"]) or {}
        silence = _num((avs.get("audio") or {}).get("silenceRatio"), -1)
        if silence >= 0.45 and duration >= 5:
            issues.append(_issue(
                "pacing_silence_high", "P2", "pacing",
                "片段内静音占比偏高",
                "片段 %s 的静音占比约 %.0f%%，可能存在未压缩停顿。"
                % (seg["segmentId"], silence * 100),
                evidence={"segment": seg["segmentId"], "silenceRatio": silence,
                          "audio": avs.get("audio")},
                cause="停顿/静音检测未进入片段压缩",
                confidence=0.65,
                source="audio",
                event_ids=[seg["sourceEventId"]],
                source_range=(seg["sourceStart"], seg["sourceEnd"]),
                output_range=(seg["outputStart"], seg["outputEnd"]),
            ))

    # 话题硬跳：相邻片段源间隔 > 600s 且 thread 不同
    for left, right in zip(segments, segments[1:]):
        gap = right["sourceStart"] - left["sourceEnd"]
        if gap > 600 and left["thread"] != right["thread"]:
            issues.append(_issue(
                "pacing_topic_jump", "P3", "pacing",
                "相邻片段存在大跨度话题跳转",
                "片段 %s → %s 的源间隔 %.0fs，且线索不同（%s → %s）。需要确认转场是否可理解。"
                % (left["segmentId"], right["segmentId"], gap,
                   left["thread"] or "未标注", right["thread"] or "未标注"),
                evidence={"left": left["segmentId"], "right": right["segmentId"],
                          "sourceGap": round(gap, 2),
                          "leftThread": left["thread"], "rightThread": right["thread"]},
                cause="跨话题组接没有过渡/提示",
                confidence=0.5,
                event_ids=[left["sourceEventId"], right["sourceEventId"]],
                source_range=(left["sourceEnd"], right["sourceStart"]),
                output_range=(left["outputEnd"], right["outputStart"]),
                status="UNVERIFIED",
            ))
    return issues


def _check_deletion(mapping: dict, plan: dict, decision: dict) -> list[dict]:
    issues: list[dict] = []
    contract = plan.get("contract") or {}
    coverage = plan.get("coverage") or {}
    cuts = mapping["cuts"]
    counts: dict[str, int] = {}
    for cut in cuts:
        counts[cut["kind"]] = counts.get(cut["kind"], 0) + 1

    if int(contract.get("violations") or 0) > 0:
        issues.append(_issue(
            "deletion_uncovered", "P0", "deletion",
            "决策契约存在违规",
            "contract.violations=%s，说明保留/删除集合没有满足全量覆盖或替代版本约束。"
            % contract.get("violations"),
            evidence={"contract": contract},
            cause="模型输出未通过最终契约校验",
            confidence=0.95,
        ))
    if int(contract.get("uncoveredCount") or 0) > 0:
        issues.append(_issue(
            "deletion_uncovered", "P1", "deletion",
            "存在未决定候选",
            "uncoveredCount=%s，未决定候选不应进入成片。" % contract.get("uncoveredCount"),
            evidence={"uncovered": contract.get("uncovered"), "count": contract.get("uncoveredCount")},
            cause="模型漏答或分块覆盖不完整",
            confidence=0.95,
        ))
    if coverage and (not coverage.get("complete") or _num(coverage.get("coverageRatio")) < 0.98):
        issues.append(_issue(
            "deletion_incomplete_analysis", "P1", "deletion",
            "素材理解覆盖不完整",
            "coverageRatio=%s，complete=%s。未分析区间不能当作已判断。"
            % (coverage.get("coverageRatio"), coverage.get("complete")),
            evidence={"coverage": coverage},
            cause="长视频窗口失败/跳过",
            confidence=0.9,
        ))
    omitted = [c for c in cuts if c["kind"] == "model_omitted" or c["status"] == "model_omitted"]
    if omitted:
        issues.append(_issue(
            "deletion_model_omitted", "P1", "deletion",
            "存在模型漏答被当作删除",
            "有 %d 个单元标记为 model_omitted。" % len(omitted),
            evidence={"units": [c["unitId"] for c in omitted[:20]]},
            cause="漏答补齐失败或未执行",
            confidence=0.9,
            unit_ids=[c["unitId"] for c in omitted[:20]],
        ))
    mismatches = [c for c in cuts if c.get("attributionMismatch")]
    if mismatches:
        issues.append(_issue(
            "deletion_attribution_mismatch", "P3", "deletion",
            "部分删除单元的事件归属不一致",
            "%d 个删除单元在方案 cut 与决策 notChosen 中对应了不同 eventId，删除原因可能被记到相邻事件上。"
            % len(mismatches),
            evidence={
                "count": len(mismatches),
                "examples": [
                    {"unitId": c["unitId"], "eventIds": c.get("eventIds"),
                     "kind": c["kind"], "reason": _short(c.get("reason"), 120)}
                    for c in mismatches[:12]
                ],
            },
            cause="方案 cut 与决策 notChosen 的 eventId 映射不一致",
            confidence=0.9,
            event_ids=sorted({eid for c in mismatches for eid in (c.get("eventIds") or [])})[:30],
            unit_ids=[c["unitId"] for c in mismatches[:12]],
            source_range=(min(c["sourceStart"] for c in mismatches),
                          max(c["sourceEnd"] for c in mismatches)),
        ))
    # 预算删除高价值
    for cut in cuts:
        if cut["kind"] != "budget_drop":
            continue
        event = mapping["events"].get(cut["eventId"]) or {}
        value = event.get("value") or {}
        humor, conflict = _num(value.get("humor")), _num(value.get("conflict"))
        importance = _num(cut.get("importance"))
        high = humor >= 0.75 or conflict >= 0.75 or importance >= 0.75
        if humor >= 0.6 or conflict >= 0.6 or importance >= 0.7:
            issues.append(_issue(
                "budget_high_value_drop", "P1" if high else "P2", "deletion",
                "预算删除牺牲了高价值内容",
                "事件 %s（humor=%.2f, conflict=%.2f, importance=%.2f）被预算删除。"
                % (cut["eventId"], humor, conflict, importance),
                evidence={"unitId": cut["unitId"], "kind": cut["kind"],
                          "reason": cut.get("reason"), "value": value},
                cause="预算优先级只看价值分，未保护笑点/冲突",
                confidence=0.75,
                event_ids=[cut["eventId"]],
                unit_ids=[cut["unitId"]],
                source_range=(cut.get("sourceStart"), cut.get("sourceEnd")),
            ))
    return issues


# ------------------------------------------------------------------ A/V 检查
def _ffprobe(path: str | Path) -> dict:
    if engine is None:
        return {"ok": False, "error": "engine_not_loaded"}
    cmd = [engine.FFPROBE, "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or b"").decode("utf-8", "replace")[-400:]}
        data = json.loads((proc.stdout or b"{}").decode("utf-8", "replace"))
        video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
        audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
        fps_raw = str(video.get("r_frame_rate") or "0/1")
        try:
            num, den = fps_raw.split("/")
            fps = float(num) / float(den or 1)
        except Exception:
            fps = 0.0
        return {
            "ok": True,
            "duration": _round((data.get("format") or {}).get("duration")),
            "width": int(video.get("width") or 0),
            "height": int(video.get("height") or 0),
            "fps": _round(fps, 3),
            "videoCodec": str(video.get("codec_name") or ""),
            "hasVideo": bool(video),
            "hasAudio": bool(audio),
            "audioCodec": str(audio.get("codec_name") or ""),
            "audioDuration": _round(audio.get("duration")),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:400]}


def _frame_stats(path: str | Path, t: float, width: int = 160) -> dict:
    if engine is None:
        return {"ok": False, "error": "engine_not_loaded"}
    cmd = [engine.FFMPEG, "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(path),
           "-frames:v", "1", "-vf", f"scale={width}:-1", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        raw = proc.stdout or b""
        if proc.returncode != 0 or not raw:
            return {"ok": False, "error": (proc.stderr or b"").decode("utf-8", "replace")[-300:]}
        vals = list(raw)
        mean = sum(vals) / len(vals)
        black = sum(1 for v in vals if v < 16) / len(vals)
        return {"ok": True, "mean": round(mean, 2), "blackRatio": round(black, 4),
                "min": min(vals), "max": max(vals)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def _audio_stats(path: str | Path, start: float, dur: float, hop: float = 0.25) -> dict:
    if engine is None:
        return {"ok": False, "error": "engine_not_loaded"}
    cmd = [engine.FFMPEG, "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-i", str(path),
           "-t", f"{max(0.1, dur):.3f}", "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        raw = proc.stdout or b""
        if proc.returncode != 0 or not raw:
            return {"ok": False, "error": (proc.stderr or b"").decode("utf-8", "replace")[-300:]}
        try:
            import numpy as np
            pcm = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype("float32") / 32768.0
            win = max(1, int(8000 * hop))
            count = len(pcm) // win
            rms = np.sqrt(np.mean(pcm[: count * win].reshape(count, win) ** 2, axis=1)) if count else np.array([])
            if rms.size == 0:
                return {"ok": False, "error": "empty_audio"}
            return {
                "ok": True,
                "hop": hop,
                "windows": int(rms.size),
                "silenceRatio": round(float((rms < 0.005).mean()), 4),
                "mean": round(float(rms.mean()), 4),
                "max": round(float(rms.max()), 4),
                "startRms": round(float(rms[0]), 4),
                "endRms": round(float(rms[-1]), 4),
            }
        except Exception:
            # 无 numpy 时退回纯 Python
            from array import array
            pcm = array("h")
            pcm.frombytes(raw[: len(raw) // 2 * 2])
            win = max(1, int(8000 * hop))
            vals = []
            for i in range(0, len(pcm), win):
                chunk = pcm[i:i + win]
                if not chunk:
                    continue
                vals.append((sum(float(v) * float(v) for v in chunk) / len(chunk)) ** 0.5 / 32768.0)
            if not vals:
                return {"ok": False, "error": "empty_audio"}
            return {
                "ok": True, "hop": hop, "windows": len(vals),
                "silenceRatio": round(sum(1 for v in vals if v < 0.005) / len(vals), 4),
                "mean": round(sum(vals) / len(vals), 4),
                "max": round(max(vals), 4),
                "startRms": round(vals[0], 4),
                "endRms": round(vals[-1], 4),
            }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def _check_av(mapping: dict, video_path: str | Path | None,
              source_path: str | Path | None = None) -> tuple[dict, list[dict]]:
    issues: list[dict] = []
    project = mapping.get("project") or {}
    timeline_duration = _num(project.get("duration"), max(
        (_num(s.get("timelineEnd")) for s in []), default=0.0))
    if not timeline_duration:
        timeline_duration = max((s["outputEnd"] for s in mapping["segments"]), default=0.0)
    av: dict = {
        "checked": False,
        "video": str(video_path) if video_path else "",
        "source": str(source_path) if source_path else "",
        "metadata": {},
        "segments": [],
        "captions": [],
        "v2": [],
        "limitations": [],
    }
    if not video_path or not Path(video_path).exists():
        av["limitations"].append("成片不存在，画面/声音维度标记 UNVERIFIED")
        return av, issues
    meta = _ffprobe(video_path)
    av["metadata"] = meta
    av["checked"] = bool(meta.get("ok"))
    if not meta.get("ok"):
        issues.append(_issue(
            "av_probe_failed", "P2", "av",
            "成片无法探测",
            "ffprobe 失败：%s" % meta.get("error"),
            evidence={"video": str(video_path), "error": meta.get("error")},
            cause="成片损坏或 ffprobe 不可用",
            confidence=0.9,
            source="visual",
        ))
        return av, issues
    if not meta.get("hasVideo"):
        issues.append(_issue("av_probe_failed", "P1", "av", "成片没有视频流",
                             "ffprobe 未发现视频流。", evidence=meta, source="visual", confidence=0.95))
    if not meta.get("hasAudio"):
        issues.append(_issue("av_audio_missing", "P1", "av", "成片没有音频流",
                             "源素材/工程含音频，但成片未发现音频流。", evidence=meta,
                             source="audio", confidence=0.95))
    duration_diff = abs(_num(meta.get("duration")) - timeline_duration)
    if timeline_duration and duration_diff > max(0.5, timeline_duration * 0.005):
        issues.append(_issue(
            "av_duration_mismatch", "P1", "av",
            "成片时长与时间线不一致",
            "成片 %.3fs，时间线 %.3fs，差 %.3fs。" % (_num(meta.get("duration")), timeline_duration, duration_diff),
            evidence={"videoDuration": meta.get("duration"), "timelineDuration": timeline_duration},
            cause="渲染/导出时间基准不一致",
            confidence=0.9,
            source="visual",
        ))
    if meta.get("hasAudio") and meta.get("audioDuration") and abs(_num(meta.get("audioDuration")) - _num(meta.get("duration"))) > 0.5:
        issues.append(_issue(
            "av_duration_mismatch", "P1", "av",
            "音频与视频时长不一致",
            "音频 %.3fs，视频 %.3fs。" % (_num(meta.get("audioDuration")), _num(meta.get("duration"))),
            evidence={"audioDuration": meta.get("audioDuration"), "videoDuration": meta.get("duration")},
            cause="音轨映射或导出截断",
            confidence=0.85,
            source="audio",
        ))
    for key, want in (("width", 1920), ("height", 1080)):
        if meta.get(key) and project.get(key) and int(meta.get(key)) != int(project.get(key)):
            issues.append(_issue(
                "av_metadata_mismatch", "P1", "av",
                "成片%s与工程设置不一致" % ("分辨率" if key == "width" else "高度"),
                "成片 %s=%s，工程 %s=%s。" % (key, meta.get(key), key, project.get(key)),
                evidence={"actual": meta.get(key), "project": project.get(key)},
                source="visual", confidence=0.9,
            ))
    if meta.get("fps") and project.get("fps") and abs(_num(meta.get("fps")) - _num(project.get("fps"))) > 0.1:
        issues.append(_issue(
            "av_metadata_mismatch", "P2", "av",
            "成片帧率与工程设置不一致",
            "成片 %.3ffps，工程 %.3ffps。" % (_num(meta.get("fps")), _num(project.get("fps"))),
            evidence={"actual": meta.get("fps"), "project": project.get("fps")},
            source="visual", confidence=0.85,
        ))

    for seg in mapping["segments"]:
        start = seg["outputStart"]
        end = seg["outputEnd"]
        duration = max(0.1, end - start)
        first_t = start + min(0.2, duration * 0.1)
        last_t = max(start, end - min(0.2, duration * 0.1))
        first = _frame_stats(video_path, first_t)
        last = _frame_stats(video_path, last_t)
        audio = _audio_stats(video_path, start, duration) if meta.get("hasAudio") else {"ok": False, "error": "no_audio"}
        av["segments"].append({
            "segmentId": seg["segmentId"],
            "outputStart": start,
            "outputEnd": end,
            "firstFrame": first,
            "lastFrame": last,
            "audio": audio,
        })
        for label, frame in (("首帧", first), ("末帧", last)):
            if frame.get("ok") and _num(frame.get("mean")) < 8 and _num(frame.get("blackRatio")) > 0.9:
                issues.append(_issue(
                    "av_black_frame", "P2", "av",
                    "片段%s接近全黑" % label,
                    "片段 %s 的%s（t=%.2fs）平均亮度 %.1f，黑像素占比 %.0f%%。"
                    % (seg["segmentId"], label, first_t if label == "首帧" else last_t,
                       _num(frame.get("mean")), _num(frame.get("blackRatio")) * 100),
                    evidence={"segment": seg["segmentId"], "frame": frame},
                    cause="片段边界落在黑场/黑帧补齐区",
                    confidence=0.75,
                    source="visual",
                    event_ids=[seg["sourceEventId"]],
                    source_range=(seg["sourceStart"], seg["sourceEnd"]),
                    output_range=(seg["outputStart"], seg["outputEnd"]),
                ))

    # 花字：T1 必须落在某个 V1 片段内
    for cap in (project.get("clips") or []):
        if str(cap.get("track")) != "T1":
            continue
        start = _num(cap.get("start"))
        end = start + _clip_duration(cap)
        hosts = [s for s in mapping["segments"]
                 if s["outputStart"] - 0.05 <= start < s["outputEnd"] - 0.01]
        host = max(hosts, key=lambda s: s["outputStart"]) if hosts else None
        ok = bool(host and end <= host["outputEnd"] + 0.1 and str(cap.get("text") or "").strip())
        av["captions"].append({
            "clipId": cap.get("id"), "start": _round(start), "end": _round(end),
            "text": _short(cap.get("text"), 80), "host": host["segmentId"] if host else "",
            "ok": ok,
        })
        if not ok:
            issues.append(_issue(
                "av_caption_outside", "P3", "av",
                "花字超出片段边界或为空",
                "花字 %s（%s）没有完整落在 V1 片段内。" % (cap.get("id"), _short(cap.get("text"), 40)),
                evidence={"clipId": cap.get("id"), "start": start, "end": end,
                          "host": host["segmentId"] if host else ""},
                cause="花字时间与片段边界未对齐",
                confidence=0.8,
                source="visual",
            ))

    # 推拉层：V2 必须能找到同源 V1
    for layer in (project.get("clips") or []):
        if str(layer.get("track")) != "V2":
            continue
        match = [
            s for s in mapping["segments"]
            if abs(s["outputStart"] - _num(layer.get("start"))) < 0.2
            and abs(s["sourceStart"] - _num(layer.get("srcStart"))) < 0.2
            and abs(s["sourceEnd"] - _num(layer.get("srcEnd"))) < 0.2
        ]
        av["v2"].append({
            "clipId": layer.get("id"), "eventId": layer.get("eventId"),
            "start": _round(layer.get("start")), "matched": bool(match),
            "segment": match[0]["segmentId"] if match else "",
        })
        if not match:
            issues.append(_issue(
                "av_v2_unmatched", "P2", "av",
                "推拉层找不到对应 V1 片段",
                "V2 片段 %s（事件 %s）与任何 V1 的源区间/时间不一致。"
                % (layer.get("id"), layer.get("eventId")),
                evidence={"clipId": layer.get("id"), "eventId": layer.get("eventId"),
                          "src": [layer.get("srcStart"), layer.get("srcEnd")]},
                cause="推拉层生成时源区间/时间未对齐",
                confidence=0.8,
                source="visual",
            ))

    if not meta.get("hasAudio"):
        av["limitations"].append("成片无音轨，声音质量未验证")
    if not any(x.get("ok") for x in av["segments"] for x in (x.get("firstFrame"), x.get("lastFrame"))):
        av["limitations"].append("抽帧失败，画面质量未验证")
    return av, issues


# ------------------------------------------------------------------ 人工复核队列
def build_review_queue(issues: list[dict], mapping: dict, av: dict,
                       max_items: int = 24) -> list[dict]:
    events = mapping["events"]
    utterances = mapping["utterances"]
    rows: list[dict] = []
    used: set[str] = set()
    for issue in issues:
        if issue["level"] not in ("P0", "P1", "P2"):
            continue
        key = issue["issueId"]
        if key in used:
            continue
        used.add(key)
        src_range = (issue.get("sourceStart"), issue.get("sourceEnd"))
        out_range = (issue.get("outputStart"), issue.get("outputEnd"))
        context = {"before": "", "after": ""}
        if src_range[0] is not None and src_range[1] is not None:
            context = _context_text(utterances, src_range[0], src_range[1])
        rows.append({
            "reviewId": "R%03d" % (len(rows) + 1),
            "issueId": issue["issueId"],
            "level": issue["level"],
            "dimension": issue["dimension"],
            "title": issue["title"],
            "systemJudgment": issue["description"],
            "whyReview": issue["cause"],
            "question": "请确认：%s 是否确实影响观看？" % issue["title"],
            "sourceEventIds": issue["eventIds"],
            "sourceStart": src_range[0],
            "sourceEnd": src_range[1],
            "outputStart": out_range[0],
            "outputEnd": out_range[1],
            "contextBefore": context.get("before", ""),
            "contextAfter": context.get("after", ""),
            "confidence": issue["confidence"],
            "status": issue["status"],
            "playback": {
                "source": {"path": mapping.get("sourcePath", ""),
                           "t": src_range[0]},
                "output": {"path": av.get("video", ""), "t": out_range[0]},
            },
        })
        if len(rows) >= max_items:
            break
    return rows


def build_fix_map(issues: list[dict]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for issue in issues:
        code = issue["code"]
        item = grouped.setdefault(code, {
            "code": code,
            "dimension": issue["dimension"],
            "dimensionCn": issue["dimensionCn"],
            "direction": issue["fixDirection"],
            "count": 0,
            "levels": {},
            "examples": [],
        })
        item["count"] += 1
        item["levels"][issue["level"]] = item["levels"].get(issue["level"], 0) + 1
        if len(item["examples"]) < 5:
            item["examples"].append({
                "issueId": issue["issueId"], "level": issue["level"],
                "eventIds": issue["eventIds"], "title": issue["title"],
            })
    out = list(grouped.values())
    out.sort(key=lambda x: (
        min(SEVERITY_RANK.get(k, 9) for k in x["levels"]),
        -x["count"], x["code"],
    ))
    return out


# ------------------------------------------------------------------ 汇总
def _dimension_status(issues: list[dict], dimension: str) -> str:
    levels = {x["level"] for x in issues if x["dimension"] == dimension}
    if "P0" in levels or "P1" in levels:
        return "PARTIAL"
    if "P2" in levels or "P3" in levels:
        return "PARTIAL"
    return "PASS"


def _summary(issues: list[dict], mapping: dict, av: dict) -> dict:
    counts = {level: sum(1 for x in issues if x["level"] == level) for level in SEVERITIES}
    by_dimension = {
        dim: {
            "issues": sum(1 for x in issues if x["dimension"] == dim),
            "levels": {level: sum(1 for x in issues if x["dimension"] == dim and x["level"] == level)
                       for level in SEVERITIES},
            "status": ("PARTIAL" if dim == "av" and not av.get("checked")
                       else _dimension_status(issues, dim)),
        }
        for dim in DIMENSIONS
    }
    return {
        "counts": counts,
        "total": len(issues),
        "byDimension": by_dimension,
        "mapping": mapping["stats"],
        "av": {
            "checked": av.get("checked"),
            "duration": (av.get("metadata") or {}).get("duration"),
            "width": (av.get("metadata") or {}).get("width"),
            "height": (av.get("metadata") or {}).get("height"),
            "fps": (av.get("metadata") or {}).get("fps"),
            "hasAudio": (av.get("metadata") or {}).get("hasAudio"),
            "segmentsChecked": len(av.get("segments") or []),
            "captions": len(av.get("captions") or []),
            "v2Layers": len(av.get("v2") or []),
        },
    }


def audit(
    plan_path: str | Path,
    decision_path: str | Path,
    project_path: str | Path | None = None,
    understanding_path: str | Path | None = None,
    video_path: str | Path | None = None,
    source_path: str | Path | None = None,
    *,
    options: dict | None = None,
) -> dict:
    options = dict(options or {})
    inputs = load_inputs(plan_path, decision_path, project_path, understanding_path)
    plan, decision, understanding, project = (
        inputs["plan"], inputs["decision"], inputs["understanding"], inputs["project"]
    )
    mapping = build_mapping(plan, decision, understanding, project)
    mapping["threads"] = understanding.get("threads") or []

    issues: list[dict] = []
    issues += _check_narrative(mapping)
    issues += _check_humor_conflict(mapping)
    issues += _check_deletion(mapping, plan, decision)
    av, av_issues = _check_av(mapping, video_path, source_path)
    issues += av_issues
    issues += _check_pacing(mapping, av)
    issues = _dedupe_issues(issues)
    p1_events = {
        eid for issue in issues if issue["level"] == "P1"
        for eid in (issue.get("eventIds") or [])
    }
    issues = [
        issue for issue in issues
        if not (
            issue["code"] in ("importance_high_value_deleted", "deletion_replacement_missing")
            and issue["level"] == "P2"
            and set(issue.get("eventIds") or []) & p1_events
        )
    ]
    for idx, issue in enumerate(issues, 1):
        issue["issueId"] = "Q%03d" % idx

    review = build_review_queue(issues, mapping, av, int(options.get("maxReview") or 24))
    fix_map = build_fix_map(issues)
    summary = _summary(issues, mapping, av)
    input_hashes = {}
    for name, path in inputs["paths"].items():
        if path and Path(path).exists():
            input_hashes[name] = {"path": path, "sha256": _sha256_file(path)}
        elif path:
            input_hashes[name] = {"path": path, "sha256": "", "missing": True}
    if video_path and Path(video_path).exists():
        input_hashes["video"] = {"path": str(Path(video_path).resolve()),
                                 "sha256": _sha256_file(video_path)}
    if source_path and Path(source_path).exists():
        input_hashes["source"] = {"path": str(Path(source_path).resolve()),
                                  "sha256": _sha256_file(source_path)}
    result_core = {
        "version": AUDIT_VERSION,
        "summary": summary,
        "issues": issues,
        "mappingStats": mapping["stats"],
        "fixMap": fix_map,
    }
    result_fingerprint = _fingerprint(result_core)
    snapshot = {
        "schema": "refcut.quality-audit.snapshot/1",
        "version": AUDIT_VERSION,
        "inputs": input_hashes,
        "options": options,
        "mappingStats": mapping["stats"],
        "resultFingerprint": result_fingerprint,
    }
    return {
        "schema": "refcut.quality-audit/1",
        "version": AUDIT_VERSION,
        "inputs": input_hashes,
        "options": options,
        "mapping": mapping,
        "issues": issues,
        "summary": summary,
        "review": review,
        "fixMap": fix_map,
        "av": av,
        "snapshot": snapshot,
        "resultFingerprint": result_fingerprint,
        "modelCalls": 0,
        "semanticEngine": "event-evidence-rules",
    }


def replay(snapshot_path: str | Path) -> dict:
    snapshot = _read_json(snapshot_path)
    inputs = snapshot.get("inputs") or {}
    opts = snapshot.get("options") or {}
    paths = {k: (v or {}).get("path") for k, v in inputs.items()}
    for key in ("plan", "decision"):
        if not paths.get(key):
            raise ValueError("snapshot missing %s path" % key)
    for key, meta in inputs.items():
        path = (meta or {}).get("path")
        if path and Path(path).exists() and meta.get("sha256"):
            actual = _sha256_file(path)
            if actual != meta["sha256"]:
                return {
                    "ok": False,
                    "reason": "input_changed",
                    "file": key,
                    "expected": meta["sha256"],
                    "actual": actual,
                }
    result = audit(
        paths["plan"], paths["decision"],
        project_path=paths.get("project"),
        understanding_path=paths.get("understanding"),
        video_path=paths.get("video"),
        source_path=paths.get("source"),
        options=opts,
    )
    ok = result["resultFingerprint"] == snapshot.get("resultFingerprint")
    return {
        "ok": ok,
        "expected": snapshot.get("resultFingerprint"),
        "actual": result["resultFingerprint"],
        "summary": result["summary"],
        "issues": len(result["issues"]),
    }


# ------------------------------------------------------------------ 报告
def _fmt_range(start, end) -> str:
    if start is None or end is None:
        return "—"
    return "%.2f–%.2fs" % (_num(start), _num(end))


def write_report(result: dict, path: str | Path, title: str = "剪辑质量审计") -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    s = result["summary"]
    lines = [
        "# %s" % title,
        "",
        "- 审计版本：`%s`" % result["version"],
        "- 结果指纹：`%s`" % result["resultFingerprint"],
        "- 模型调用：%d（本轮语义判断来自已有事件字段，未新增模型调用）" % result["modelCalls"],
        "- 语义引擎：`%s`" % result["semanticEngine"],
        "",
        "## 一、总体结论",
        "",
        "| 维度 | P0 | P1 | P2 | P3 | 状态 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for dim in DIMENSIONS:
        d = s["byDimension"][dim]
        lines.append("| %s | %d | %d | %d | %d | %s |" % (
            DIMENSION_CN[dim],
            d["levels"]["P0"], d["levels"]["P1"], d["levels"]["P2"], d["levels"]["P3"],
            d["status"],
        ))
    lines += [
        "",
        "- 问题总数：%d（P0=%d / P1=%d / P2=%d / P3=%d）" % (
            s["total"], s["counts"]["P0"], s["counts"]["P1"], s["counts"]["P2"], s["counts"]["P3"]),
        "- 映射：%d 个片段，%d 个 V1，%d 个删除单元；mappingOk=%s，roundTripOk=%s" % (
            s["mapping"]["segments"], s["mapping"]["v1Clips"], s["mapping"]["cutUnits"],
            s["mapping"]["mappingOk"], s["mapping"]["roundTripOk"]),
        "- 成片：%s×%s @ %sfps，%ss；抽检 %d 段，花字 %d 条，推拉 %d 层" % (
            s["av"]["width"], s["av"]["height"], s["av"]["fps"], s["av"]["duration"],
            s["av"]["segmentsChecked"], s["av"]["captions"], s["av"]["v2Layers"]),
        "",
        "## 二、问题清单",
        "",
    ]
    if not result["issues"]:
        lines.append("本轮没有自动发现问题。没有发现问题不等于观看质量优秀，仍需人工评审。")
    for issue in result["issues"]:
        lines += [
            "### %s [%s] %s" % (issue["issueId"], issue["level"], issue["title"]),
            "",
            "- 维度：%s" % issue["dimensionCn"],
            "- 原素材：%s；成片：%s" % (
                _fmt_range(issue.get("sourceStart"), issue.get("sourceEnd")),
                _fmt_range(issue.get("outputStart"), issue.get("outputEnd"))),
            "- 事件：%s；单元：%s" % (
                ", ".join(issue["eventIds"]) or "—", ", ".join(issue["unitIds"]) or "—"),
            "- 描述：%s" % issue["description"],
            "- 原因：%s" % issue["cause"],
            "- 修复方向：%s" % issue["fixSuggestion"],
            "- 置信度：%.2f；状态：%s；来源：%s" % (
                issue["confidence"], issue["status"], issue["source"]),
            "",
        ]
    lines += ["## 三、人工重点观看清单", ""]
    if result["review"]:
        lines += [
            "| 编号 | 等级 | 问题 | 原素材位置 | 成片位置 | 需要确认 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for row in result["review"]:
            lines.append("| %s | %s | %s | %s | %s | %s |" % (
                row["reviewId"], row["level"], row["title"],
                _fmt_range(row.get("sourceStart"), row.get("sourceEnd")),
                _fmt_range(row.get("outputStart"), row.get("outputEnd")),
                row["question"],
            ))
        lines += ["", "配套播放页：`review.html`（可直接跳转原素材/成片时间）。", ""]
    else:
        lines += ["本轮没有需要人工重点观看的条目。", ""]
    lines += ["## 四、问题到修复方向的映射", "",
              "| 代码 | 维度 | 次数 | 方向 |", "| --- | --- | ---: | --- |"]
    for item in result["fixMap"]:
        lines.append("| `%s` | %s | %d | %s |" % (
            item["code"], item["dimensionCn"], item["count"], item["direction"]))
    lines += [
        "",
        "## 五、限制与未验证项",
        "",
    ]
    limits = list((result.get("av") or {}).get("limitations") or [])
    if not result["av"].get("checked"):
        limits.append("成片未探测，画面/声音维度为 UNVERIFIED")
    if not result["mapping"]["stats"].get("mappingOk"):
        limits.append("原素材与成片映射不完整")
    if not limits:
        limits.append("无")
    lines += ["- " + x for x in limits]
    lines += [
        "",
        "> 本报告只给出证据支持的问题和修复方向，不自动修改剪辑规则。"
        "工程链路通过不等于观看质量通过；主观质量仍需人工评审。",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def write_review_html(result: dict, path: str | Path, title: str = "人工重点观看清单") -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    source_path = ((result.get("av") or {}).get("source") or "")
    video_path = ((result.get("av") or {}).get("video") or "")
    rows = result.get("review") or []
    html = [
        "<!doctype html><meta charset='utf-8'><title>%s</title>" % title,
        "<style>body{font-family:system-ui,'Microsoft YaHei',sans-serif;margin:24px;background:#111;color:#eee}"
        "table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #333;padding:8px;vertical-align:top}"
        "button{background:#2d7;border:0;padding:6px 10px;border-radius:4px;cursor:pointer;margin:2px}"
        "video{width:48%;background:#000;margin:8px 1%}.muted{color:#999;font-size:12px}"
        "tr:hover{background:#1b1b1b}</style>",
        "<h1>%s</h1>" % title,
        "<p class='muted'>点击“看原素材/看成片”跳转对应时间。审计结果只读，不改工程。</p>",
        "<video id='vsrc' controls src='%s'></video>" % Path(source_path).as_uri() if source_path and Path(source_path).exists() else "<p class='muted'>原素材未提供</p>",
        "<video id='vout' controls src='%s'></video>" % Path(video_path).as_uri() if video_path and Path(video_path).exists() else "<p class='muted'>成片未提供</p>",
        "<table><tr><th>编号</th><th>等级</th><th>问题</th><th>位置</th><th>系统判断</th><th>需要确认</th><th>播放</th></tr>",
    ]
    for row in rows:
        st = row.get("sourceStart")
        ot = row.get("outputStart")
        html.append(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>原 %s<br>成 %s</td><td>%s</td><td>%s</td>"
            "<td><button onclick=\"seek('vsrc',%s)\">看原素材</button>"
            "<button onclick=\"seek('vout',%s)\">看成片</button></td></tr>" % (
                row["reviewId"], row["level"], row["title"],
                _fmt_range(row.get("sourceStart"), row.get("sourceEnd")),
                _fmt_range(row.get("outputStart"), row.get("outputEnd")),
                row["systemJudgment"], row["question"],
                "null" if st is None else st, "null" if ot is None else ot,
            )
        )
    html += [
        "</table>",
        "<script>function seek(id,t){if(t===null)return;var v=document.getElementById(id);if(!v)return;"
        "v.currentTime=Math.max(0,t);v.play();}</script>",
    ]
    path.write_text("\n".join(html), encoding="utf-8")
    return str(path)


# ------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RefCut 剪辑质量审计")
    parser.add_argument("--plan", required=False)
    parser.add_argument("--decision", required=False)
    parser.add_argument("--project")
    parser.add_argument("--understanding")
    parser.add_argument("--video")
    parser.add_argument("--source")
    parser.add_argument("--outdir", required=False)
    parser.add_argument("--replay")
    args = parser.parse_args(argv)
    if args.replay:
        out = replay(args.replay)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out.get("ok") else 1
    if not args.plan or not args.decision or not args.outdir:
        parser.error("--plan/--decision/--outdir are required unless --replay")
    result = audit(args.plan, args.decision, args.project, args.understanding,
                   args.video, args.source)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (outdir / "snapshot.json").write_text(json.dumps(result["snapshot"], ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(result, outdir / "report.md")
    write_review_html(result, outdir / "review.html")
    print(json.dumps({
        "ok": True,
        "fingerprint": result["resultFingerprint"],
        "issues": result["summary"]["counts"],
        "total": result["summary"]["total"],
        "outdir": str(outdir),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
