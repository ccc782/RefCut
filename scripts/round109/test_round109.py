# -*- coding: utf-8 -*-
"""第109轮单元/回归测试：质量审计引擎。

覆盖：
- 原素材事件 ↔ 成片片段 ↔ 删除单元双向映射
- 五维检查的关键判定（P0/P1/P2/P3）
- 审计快照与离线重放（含输入被篡改的检测）
- 真实 ffmpeg 小素材上的画面/声音检查
- 报告与人工复核清单输出
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

import engine  # noqa: E402
from core import quality_audit as qa  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="refcut109-"))
RES = []


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:200] if detail else ""), flush=True)
    return bool(cond)


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def make_fixture():
    """默认用例：2 个保留事件 + 1 个被删除的高价值笑点。"""
    understanding = {
        "events": [
            {"id": "e1", "start": 0, "end": 20, "type": "开场", "arcRole": "开场",
             "summary": "开场介绍双方立场", "thread": "主线",
             "value": {"humor": 0.1, "conflict": 0.1, "narrative": 0.5, "info": 0.5}},
            {"id": "e2", "start": 30, "end": 50, "type": "互怼", "arcRole": "冲突升级",
             "summary": "两人互怼逐步升级", "thread": "主线", "relatedEventIds": ["e1"],
             "value": {"humor": 0.3, "conflict": 0.85, "narrative": 0.6, "info": 0.3}},
            {"id": "e3", "start": 60, "end": 70, "type": "笑点", "arcRole": "笑点",
             "summary": "突然反转引发爆笑", "thread": "主线", "relatedEventIds": ["e2"],
             "value": {"humor": 0.92, "conflict": 0.2, "narrative": 0.4, "info": 0.2}},
            {"id": "e4", "start": 80, "end": 95, "type": "提问", "arcRole": "提问",
             "eventForm": "单方", "summary": "单方质疑对方动机", "thread": "副线",
             "value": {"humor": 0.1, "conflict": 0.4, "narrative": 0.5, "info": 0.4}},
        ],
        "utterances": [
            {"i": 0, "start": 0, "end": 5, "text": "大家好，今天聊一下这个事"},
            {"i": 1, "start": 30, "end": 35, "text": "你这话就不对了"},
            {"i": 2, "start": 60, "end": 65, "text": "结果他突然来了一句"},
        ],
        "threads": [],
    }
    plan = {
        "schema": "refcut.plan/1", "planId": "p_test", "sourcePath": "C:/tmp/src.mp4",
        "sourceDuration": 300, "targetDuration": 120, "style": "variety",
        "segments": [
            {"segmentId": "s1", "eventId": "e1", "eventIds": ["e1"], "sourceStart": 0,
             "sourceEnd": 20, "timelineStart": 0, "timelineEnd": 20, "decision": "keep",
             "role": "开场", "importance": 0.5},
            {"segmentId": "s2", "eventId": "e2", "eventIds": ["e2"], "sourceStart": 30,
             "sourceEnd": 50, "timelineStart": 20, "timelineEnd": 40, "decision": "keep",
             "role": "冲突升级", "importance": 0.7},
        ],
        "cut": [
            {"id": "u3", "eventId": "e3", "start": 60, "end": 70, "kind": "model_cut",
             "reason": "模型判断为普通闲聊"},
        ],
        "contract": {"violations": 0, "uncoveredCount": 0},
        "coverage": {"complete": True, "coverageRatio": 1.0},
        "coverageAudit": {"rows": []},
    }
    decision = {
        "schema": "refcut.decision/1",
        "input": {"snapshot": {"candidates": [
            {"unitId": "u1", "eventId": "e1", "start": 0, "end": 20,
             "importance": 0.5, "type": "开场"},
            {"unitId": "u2", "eventId": "e2", "start": 30, "end": 50,
             "importance": 0.7, "type": "互怼"},
            {"unitId": "u3", "eventId": "e3", "start": 60, "end": 70,
             "importance": 0.6, "type": "笑点"},
            {"unitId": "u4", "eventId": "e4", "start": 80, "end": 95,
             "importance": 0.4, "type": "提问"},
        ]}},
        "selection": {"chosen": ["u1", "u2"], "notChosen": []},
    }
    project = {
        "version": 1, "name": "t", "fps": 30, "width": 1920, "height": 1080,
        "duration": 40,
        "clips": [
            {"id": "c1", "track": "V1", "start": 0, "srcStart": 0, "srcEnd": 20,
             "eventId": "e1", "eventIds": ["e1"], "duration": 20},
            {"id": "c2", "track": "V1", "start": 20, "srcStart": 30, "srcEnd": 50,
             "eventId": "e2", "eventIds": ["e2"], "duration": 20},
        ],
    }
    return plan, decision, understanding, project


def write_case(name, plan, decision, understanding, project):
    base = TMP / name
    base.mkdir(parents=True, exist_ok=True)
    up = write_json(base / "understanding.json", understanding)
    decision = json.loads(json.dumps(decision))
    decision.setdefault("understanding", {})["path"] = str(up)
    return {
        "plan": write_json(base / "plan.json", plan),
        "decision": write_json(base / "decision.json", decision),
        "understanding": up,
        "project": write_json(base / "project.refcut", project),
        "dir": base,
    }


# ------------------------------------------------------------------ 映射
def test_mapping():
    plan, decision, understanding, project = make_fixture()
    paths = write_case("mapping", plan, decision, understanding, project)
    mapping = qa.build_mapping(plan, decision, understanding, project)
    stats = mapping["stats"]
    check("映射：2 段全部对齐 V1", stats["segments"] == 2
          and stats["mappedV1Clips"] == stats["v1Clips"] == 2, stats)
    check("映射：mappingOk / roundTripOk", stats["mappingOk"] and stats["roundTripOk"])
    check("映射：成片片段反查原素材",
          mapping["byOutput"]["c1"]["sourceEventId"] == "e1"
          and mapping["byUnit"]["u2"]["sourceEventId"] == "e2")
    check("映射：原素材事件定位到成片",
          mapping["bySourceEvent"]["e1"][0]["type"] == "segment"
          and mapping["bySourceEvent"]["e3"][0]["type"] == "cut")
    check("映射：删除单元含原因与分类",
          mapping["cuts"][0]["unitId"] == "u3"
          and mapping["cuts"][0]["kind"] == "model_cut"
          and "普通闲聊" in mapping["cuts"][0]["reason"])
    return paths, mapping


def test_attribution_mismatch():
    plan, decision, understanding, project = make_fixture()
    plan["coverageAudit"]["rows"].append({
        "unitId": "u3", "eventId": "e3", "start": 60, "end": 70, "type": "笑点",
        "importance": 0.6, "reason": "model_cut",
    })
    # 方案 cut 把同一单元记到了 e2 上
    plan["cut"][0]["eventId"] = "e2"
    mapping = qa.build_mapping(plan, decision, understanding, project)
    cut = next(c for c in mapping["cuts"] if c["unitId"] == "u3")
    check("映射：归属不一致被识别",
          cut["attributionMismatch"] and set(cut["eventIds"]) == {"e2", "e3"},
          cut["eventIds"])
    issues = qa._check_deletion(mapping, plan, decision)
    mism = [x for x in issues if x["code"] == "deletion_attribution_mismatch"]
    check("删减：归属不一致聚合为一条 P3",
          len(mism) == 1 and mism[0]["level"] == "P3", len(mism))


def test_narrative():
    # P0：保留单元缺少必要前置
    plan, decision, understanding, project = make_fixture()
    decision["selection"]["chosen"] = ["u2"]
    decision["input"]["snapshot"]["candidates"][1]["requires"] = ["u1"]
    plan["segments"] = [plan["segments"][1]]
    plan["segments"][0]["timelineStart"] = 0
    plan["segments"][0]["timelineEnd"] = 20
    project["clips"] = [project["clips"][1]]
    project["clips"][0]["start"] = 0
    project["duration"] = 20
    plan["cut"] = []
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_narrative(mapping)
    p0 = [x for x in issues if x["code"] == "narrative_missing_prerequisite"]
    check("叙事：缺前置判 P0", len(p0) == 1 and p0[0]["level"] == "P0", len(p0))

    # P2：回应先于铺垫
    plan, decision, understanding, project = make_fixture()
    understanding["events"][1]["parentEventId"] = "e1"  # e2 是 e1 的回应
    plan["segments"][1]["timelineStart"] = 0
    plan["segments"][1]["timelineEnd"] = 20
    plan["segments"][0]["timelineStart"] = 20
    plan["segments"][0]["timelineEnd"] = 40
    project["clips"][1]["start"] = 0
    project["clips"][0]["start"] = 20
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_narrative(mapping)
    order = [x for x in issues if x["code"] == "narrative_relation_order"]
    check("叙事：回应先于铺垫判 P2", len(order) == 1 and order[0]["level"] == "P2",
          len(order))

    # P2：线索有始无终
    plan, decision, understanding, project = make_fixture()
    understanding["events"][3]["type"] = "结果"
    understanding["events"][3]["arcRole"] = "结果"
    understanding["threads"] = [{"topic": "账号租赁争议", "events": ["e1", "e2", "e4"]}]
    mapping = qa.build_mapping(plan, decision, understanding, project)
    mapping["threads"] = understanding["threads"]
    issues = qa._check_narrative(mapping)
    thread = [x for x in issues if x["code"] == "narrative_thread_unclosed"]
    check("叙事：线索未收束判 P2", len(thread) == 1 and thread[0]["level"] == "P2",
          len(thread))

    # P2：事件只保留一部分
    plan, decision, understanding, project = make_fixture()
    plan["segments"][0]["sourceEnd"] = 10
    project["clips"][0]["srcEnd"] = 10
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_narrative(mapping)
    trunc = [x for x in issues if x["code"] == "narrative_event_truncated"]
    check("叙事：覆盖不足判 P2", len(trunc) == 1 and trunc[0]["level"] == "P2",
          len(trunc))


def test_humor_conflict():
    plan, decision, understanding, project = make_fixture()
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_humor_conflict(mapping)
    humor = [x for x in issues if x["code"] == "humor_high_value_deleted"]
    check("笑点：humor=0.92 被删判 P1",
          len(humor) == 1 and humor[0]["level"] == "P1"
          and "e3" in humor[0]["eventIds"], len(humor))

    # 高价值冲突被删
    plan, decision, understanding, project = make_fixture()
    plan["cut"] = [{"id": "u4", "eventId": "e4", "start": 80, "end": 95,
                    "kind": "model_cut", "reason": "模型判断为主线无关"}]
    understanding["events"][3]["value"]["conflict"] = 0.8
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_humor_conflict(mapping)
    conflict = [x for x in issues if x["code"] == "conflict_high_value_deleted"]
    check("冲突：conflict=0.8 被删判 P1",
          len(conflict) == 1 and conflict[0]["level"] == "P1", len(conflict))

    # 重复删除指向的代表也未保留 -> P1
    plan, decision, understanding, project = make_fixture()
    understanding["events"].append({
        "id": "e5", "start": 100, "end": 110, "type": "笑点", "summary": "同组重复笑点",
        "value": {"humor": 0.9, "conflict": 0.1},
    })
    plan["cut"] = [{"id": "u5", "eventId": "e5", "start": 100, "end": 110,
                    "kind": "duplicate", "reason": "同组重复，保留代表",
                    "replaceWith": "u99"}]
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_humor_conflict(mapping)
    repl = [x for x in issues if x["code"] == "deletion_replacement_missing"]
    check("笑点：重复删除代表未保留判 P1",
          len(repl) == 1 and repl[0]["level"] == "P1"
          and not [x for x in issues if x["code"] == "humor_high_value_deleted"],
          len(repl))


def test_deletion():
    # 契约违规 P0 / 未决定候选 P1
    plan, decision, understanding, project = make_fixture()
    plan["contract"] = {"violations": 1, "uncoveredCount": 2}
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_deletion(mapping, plan, decision)
    levels = sorted(x["level"] for x in issues if x["code"] == "deletion_uncovered")
    check("删减：契约违规 P0 + 未决定 P1", levels == ["P0", "P1"], levels)

    # 模型漏答
    plan, decision, understanding, project = make_fixture()
    understanding["events"].append({"id": "e6", "start": 120, "end": 130,
                                    "type": "闲聊", "value": {}})
    plan["cut"] = []
    plan["coverageAudit"]["rows"] = [{
        "unitId": "u6", "eventId": "e6", "start": 120, "end": 130,
        "type": "闲聊", "importance": 0.2, "reason": "model_omitted",
    }]
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_deletion(mapping, plan, decision)
    omitted = [x for x in issues if x["code"] == "deletion_model_omitted"]
    check("删减：model_omitted 判 P1", len(omitted) == 1 and omitted[0]["level"] == "P1",
          len(omitted))

    # 预算删除高重要度
    plan, decision, understanding, project = make_fixture()
    understanding["events"].append({
        "id": "e7", "start": 140, "end": 160, "type": "铺垫",
        "value": {"humor": 0.2, "conflict": 0.2, "narrative": 0.8},
    })
    plan["cut"] = []
    plan["coverageAudit"]["rows"] = [{
        "unitId": "u7", "eventId": "e7", "start": 140, "end": 160,
        "type": "铺垫", "importance": 0.8, "reason": "budget_drop",
    }]
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_deletion(mapping, plan, decision)
    budget = [x for x in issues if x["code"] == "budget_high_value_drop"]
    check("删减：预算删除高价值判 P1", len(budget) == 1 and budget[0]["level"] == "P1",
          len(budget))


def test_pacing():
    plan, decision, understanding, project = make_fixture()
    understanding["events"][0]["end"] = 50
    plan["segments"][0]["sourceEnd"] = 50
    plan["segments"][0]["timelineEnd"] = 50
    project["clips"][0]["srcEnd"] = 50
    plan["segments"][1]["sourceStart"] = 55
    plan["segments"][1]["sourceEnd"] = 60
    plan["segments"][1]["timelineStart"] = 50
    plan["segments"][1]["timelineEnd"] = 55
    project["clips"][1]["start"] = 50
    project["clips"][1]["srcStart"] = 55
    project["clips"][1]["srcEnd"] = 60
    project["duration"] = 55
    understanding["events"][1]["start"] = 55
    understanding["events"][1]["end"] = 60
    mapping = qa.build_mapping(plan, decision, understanding, project)
    issues = qa._check_pacing(mapping, None)
    long_ = [x for x in issues if x["code"] == "pacing_segment_too_long"]
    short = [x for x in issues if x["code"] == "pacing_segment_too_short"]
    check("节奏：单段 >45s 判 P2", len(long_) == 1 and long_[0]["level"] == "P2",
          len(long_))
    check("节奏：单段 <6s 判 P2", len(short) == 1 and short[0]["level"] == "P2",
          len(short))


# ------------------------------------------------------------------ 重放 / 报告
def test_replay_and_reports():
    plan, decision, understanding, project = make_fixture()
    paths = write_case("replay", plan, decision, understanding, project)
    result = qa.audit(paths["plan"], paths["decision"], paths["project"],
                      paths["understanding"])
    snap = write_json(paths["dir"] / "snapshot.json", result["snapshot"])
    replay = qa.replay(snap)
    check("重放：同输入指纹一致", replay["ok"] and replay["issues"] == len(result["issues"]),
          replay.get("issues"))
    # 篡改 plan 后重放必须拒绝
    plan2 = json.loads(paths["plan"].read_text(encoding="utf-8"))
    plan2["targetDuration"] = 999
    write_json(paths["plan"], plan2)
    replay2 = qa.replay(snap)
    check("重放：输入被篡改时拒绝",
          (not replay2["ok"]) and replay2.get("reason") == "input_changed",
          replay2.get("reason"))

    # 报告与人工复核清单
    report = qa.write_report(result, paths["dir"] / "report.md", title="测试审计")
    html = qa.write_review_html(result, paths["dir"] / "review.html", title="测试观看清单")
    report_text = Path(report).read_text(encoding="utf-8")
    html_text = Path(html).read_text(encoding="utf-8")
    check("输出：Markdown 报告含问题编号",
          "Q001" in report_text and "测试审计" in report_text
          and "问题清单" in report_text)
    check("输出：复核页含原片/成片定位",
          "<!doctype html>" in html_text.lower() and "原素材" in html_text
          and "成片" in html_text)
    check("汇总：问题分级统计完整",
          set(result["summary"]["counts"]) == {"P0", "P1", "P2", "P3"}
          and result["summary"]["total"] == len(result["issues"]))
    check("复核队列：只收 P0-P2 且带播放位置",
          all(x["level"] in ("P0", "P1", "P2") for x in result["review"])
          and all("playback" in x for x in result["review"]))
    check("修复映射：问题代码有对应方向",
          result["fixMap"] and all(x["direction"] for x in result["fixMap"]))


# ------------------------------------------------------------------ 画面/声音
def run(cmd, timeout=120):
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def make_video(path, seconds=4, source="testsrc2", size="320x180", rate=30):
    if "=" in source:
        lavfi = f"{source}:size={size}:rate={rate}:duration={seconds}"
    else:
        lavfi = f"{source}=size={size}:rate={rate}:duration={seconds}"
    p = run([engine.FFMPEG, "-y", "-v", "error",
             "-f", "lavfi", "-i", lavfi,
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
             "-shortest", str(path)])
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[:500])
    return str(path)


def av_fixture(video_seconds=4):
    plan, decision, understanding, project = make_fixture()
    plan["segments"] = [{
        "segmentId": "s1", "eventId": "e1", "eventIds": ["e1"], "sourceStart": 0,
        "sourceEnd": video_seconds, "timelineStart": 0, "timelineEnd": video_seconds,
        "decision": "keep", "role": "开场", "importance": 0.5,
    }]
    plan["cut"] = []
    decision["selection"]["chosen"] = ["u1"]
    understanding["events"] = [understanding["events"][0]]
    understanding["events"][0]["end"] = video_seconds
    project["width"], project["height"], project["fps"] = 320, 180, 30
    project["duration"] = video_seconds
    project["clips"] = [
        {"id": "c1", "track": "V1", "start": 0, "srcStart": 0,
         "srcEnd": video_seconds, "eventId": "e1", "eventIds": ["e1"]},
        {"id": "t1", "track": "T1", "start": 0.5, "srcStart": 0.5, "srcEnd": 1.5,
         "text": "测试花字", "eventId": "e1"},
        {"id": "v2", "track": "V2", "start": 0, "srcStart": 0,
         "srcEnd": video_seconds, "eventId": "e1"},
    ]
    return plan, decision, understanding, project


def test_av():
    video = make_video(TMP / "good.mp4", seconds=4)
    plan, decision, understanding, project = av_fixture(4)
    mapping = qa.build_mapping(plan, decision, understanding, project)
    av, issues = qa._check_av(mapping, video)
    check("画面：ffprobe 读取成功且无 AV 问题",
          av["checked"] and not issues
          and av["metadata"]["width"] == 320 and av["metadata"]["fps"] == 30.0,
          {"issues": [x["code"] for x in issues], "meta": av["metadata"]})
    check("画面：音轨/花字/推拉层证据齐全",
          av["metadata"]["hasAudio"] and len(av["captions"]) == 1
          and av["captions"][0]["ok"] and len(av["v2"]) == 1 and av["v2"][0]["matched"],
          {"captions": av["captions"], "v2": av["v2"]})

    # 工程分辨率与成片不一致 -> P1
    project2 = json.loads(json.dumps(project))
    project2["width"] = 1920
    mapping2 = qa.build_mapping(plan, decision, understanding, project2)
    _, issues2 = qa._check_av(mapping2, video)
    meta = [x for x in issues2 if x["code"] == "av_metadata_mismatch"]
    check("画面：分辨率不一致判 P1",
          len(meta) == 1 and meta[0]["level"] == "P1", len(meta))

    # 花字越界 -> P3
    project3 = json.loads(json.dumps(project))
    project3["clips"][1]["start"] = 3.5
    project3["clips"][1]["srcStart"] = 3.5
    project3["clips"][1]["srcEnd"] = 4.5
    mapping3 = qa.build_mapping(plan, decision, understanding, project3)
    _, issues3 = qa._check_av(mapping3, video)
    cap = [x for x in issues3 if x["code"] == "av_caption_outside"]
    check("画面：花字越界判 P3", len(cap) == 1 and cap[0]["level"] == "P3", len(cap))

    # 推拉层找不到 V1 -> P2
    project4 = json.loads(json.dumps(project))
    project4["clips"][2]["srcStart"] = 2
    project4["clips"][2]["srcEnd"] = 6
    mapping4 = qa.build_mapping(plan, decision, understanding, project4)
    _, issues4 = qa._check_av(mapping4, video)
    v2 = [x for x in issues4 if x["code"] == "av_v2_unmatched"]
    check("画面：推拉层失配判 P2", len(v2) == 1 and v2[0]["level"] == "P2", len(v2))

    # 黑帧 -> P2
    black = make_video(TMP / "black.mp4", seconds=2, source="color=black")
    plan_b, decision_b, understanding_b, project_b = av_fixture(2)
    mapping_b = qa.build_mapping(plan_b, decision_b, understanding_b, project_b)
    _, issues_b = qa._check_av(mapping_b, black)
    black_issues = [x for x in issues_b if x["code"] == "av_black_frame"]
    check("画面：片段首末帧全黑判 P2",
          black_issues and all(x["level"] == "P2" for x in black_issues),
          [x["level"] for x in black_issues])

    # 成片不存在 -> UNVERIFIED
    av_missing, issues_missing = qa._check_av(mapping, TMP / "nope.mp4")
    check("画面：成片缺失标记 UNVERIFIED",
          (not av_missing["checked"]) and av_missing["limitations"]
          and not [x for x in issues_missing if x["code"] == "av_probe_failed"],
          av_missing["limitations"])


def test_degraded_inputs():
    plan, decision, understanding, project = make_fixture()
    plan["contract"] = {"violations": 1, "uncoveredCount": 0}
    decision.pop("understanding", None)
    paths = write_case("degraded", plan, decision, understanding, project)
    # 不存在的工程/理解/视频路径不应崩溃
    result = qa.audit(paths["plan"], paths["decision"],
                      project_path=TMP / "missing.refcut",
                      understanding_path=TMP / "missing.json",
                      video_path=TMP / "missing.mp4")
    check("降级：缺失输入不崩溃且 AV 未验证",
          result["summary"]["total"] >= 1
          and not result["av"]["checked"]
          and result["av"]["limitations"], result["summary"]["total"])


def main():
    test_mapping()
    test_attribution_mismatch()
    test_narrative()
    test_humor_conflict()
    test_deletion()
    test_pacing()
    test_replay_and_reports()
    test_av()
    test_degraded_inputs()
    ok = sum(1 for r in RES if r["ok"])
    print("\n%d/%d PASS" % (ok, len(RES)))
    out = ROOT / "docs" / "verification" / "round109" / "test-round109.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"total": len(RES), "pass": ok,
                               "results": RES}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    return 0 if ok == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
