# -*- coding: utf-8 -*-
"""第100轮自动化验收：剪辑决策层 + 多轨落地 + 9 项失败场景。

全程真实 Doc / 真实 ffmpeg 生成的小视频，不使用 Mock 时间线。
不理解结果由脚本按 understanding.json 的真实结构合成，注入独立 store 根，
不污染用户 %LOCALAPPDATA%\\RefCut\\understanding。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

TMP = Path(tempfile.mkdtemp(prefix="refcut100-"))
os.environ["LOCALAPPDATA"] = str(TMP)          # 隔离 understanding store
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

from core.doc import Doc                     # noqa: E402
from core import decide, decide_apply        # noqa: E402
from core import understanding as U          # noqa: E402
import engine                                # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name + ("  | " + str(detail)[:160] if detail else ""))
    return bool(cond)


def make_video(path, seconds=240):
    if Path(path).exists():
        return str(path)
    cmd = [engine.FFMPEG, "-y", "-v", "error",
           "-f", "lavfi", "-i", "testsrc=size=320x180:rate=15",
           "-f", "lavfi", "-i", "sine=frequency=440",
           "-t", str(seconds), "-shortest",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
           "-c:a", "aac", "-b:a", "48k", str(path)]
    subprocess.run(cmd, check=True)
    return str(path)


def synth_understanding(video):
    """按真实 understanding.json 字段合成一份，只用于规则层验证。"""
    segs = []
    t = 0.0
    i = 0
    while t < 230:
        d = 3.0 if i % 3 else 5.0
        segs.append({"i": i, "start": round(t, 2), "end": round(t + d, 2),
                     "text": "第%d句台词内容" % i, "speaker": "S1" if i % 2 else "S2",
                     "personId": "P1" if i % 2 else "P2", "f0": 120 + i,
                     "emotionType": "unknown"})
        t += d + 0.4
        i += 1
    events = [
        {"id": "e1", "groupId": "g1", "type": "解释", "typeRaw": "解释",
         "start": 0.0, "end": 20.0, "confidence": 0.9, "summary": "铺垫背景",
         "quotes": ["我先说一下这个事情是怎么开始的"], "personIds": ["P1"],
         "emotionType": "unknown", "emotionIntensity": 0.2, "needsContext": False},
        {"id": "e2", "groupId": "g2", "type": "冲突", "typeRaw": "现场冲突",
         "start": 20.5, "end": 95.0, "confidence": 0.92, "summary": "两人当场吵起来",
         "quotes": ["你凭什么这么说", "我凭什么不能这么说"],
         "personIds": ["P1", "P2"], "emotionType": "愤怒",
         "emotionIntensity": 0.8, "needsContext": True,
         "emotionEvidenceText": ["提高音量"]},
        {"id": "e3", "groupId": "g2", "type": "调侃", "typeRaw": "调侃",
         "start": 30.0, "end": 40.0, "confidence": 0.8, "summary": "夹杂玩笑",
         "quotes": ["行了行了别演了"], "personIds": ["P1"],
         "emotionType": "调侃", "emotionIntensity": 0.4},
        {"id": "e4", "groupId": "g4", "type": "冲突", "typeRaw": "冲突",
         "start": 500.0, "end": 520.0, "confidence": 0.9, "summary": "越界事件"},
        {"id": "e5", "groupId": "g5", "type": "笑点", "typeRaw": "笑点",
         "start": 60.0, "end": 55.0, "confidence": 0.9, "summary": "时间倒挂"},
        {"id": "e6", "groupId": "g6", "type": "反转", "typeRaw": "反转",
         "start": 150.0, "end": 190.0, "confidence": 0.88, "summary": "最后反转",
         "quotes": ["结果根本不是你们想的那样"], "personIds": ["P2"],
         "emotionType": "惊讶", "emotionIntensity": 0.6, "needsContext": True},
    ]
    mater = U.material_info(video)
    d = U.store_dir(mater)
    u = {
        "schema": "refcut.understanding/1",
        "material": mater,
        "version": 1,
        "scan": {},
        "windows": [{"index": i, "start": i * 30.0, "end": min(240, i * 30.0 + 30)}
                    for i in range(8)],
        "speakers": [{"id": "S1"}, {"id": "S2"}],
        "speakerMethod": "f0+mfcc",
        "speakerPersonMap": {},
        "persons": [{"personId": "P1"}, {"personId": "P2"}],
        "windowPersonMap": {},
        "utterances": segs,
        "events": events,
        "eventGroups": [{"groupId": "g1", "eventIds": ["e1"], "start": 0, "end": 20},
                        {"groupId": "g2", "eventIds": ["e2", "e3"], "start": 20.5, "end": 95}],
        "deep": {},
        "threads": [{"topic": "现场争执", "events": [2, 6], "arc": [], "confidence": 0.7}],
        "threadCoverage": {},
        "repeats": [],
        "people": [],
        "peopleSkipped": [],
        "shots": [],
        "coverage": {},
    }
    (d / "understanding.json").write_text(
        json.dumps(u, ensure_ascii=False, indent=1), encoding="utf-8")
    return u, d


def main():
    t0 = time.time()
    video = make_video(TMP / "synth_240.mp4")
    u, store = synth_understanding(video)
    dur = u["material"]["duration"]
    print("素材 %.1fs  %s" % (dur, video))

    # ---------------- 规则层 ----------------
    units, bad = decide._units(u, dur)
    ids = [x["eventId"] for x in units]
    check("规则: 非法事件被剔除", {b["eventId"] for b in bad} == {"e4", "e5"}, bad)
    g2 = [x for x in units if "e2" in x["eventIds"]]
    check("规则: 长事件拆分不越出事件边界（回归）",
          all(x["start"] >= 20.49 and x["end"] <= 95.01 for x in g2),
          [(x["start"], x["end"]) for x in g2])
    check("规则: 拆分时间递增且不重叠",
          all(a["end"] <= b["start"] + 1e-6 for a, b in zip(g2, g2[1:])))
    check("规则: 同一 groupId 合并成一个实际事件",
          len({x["groupId"] for x in units}) == 3, [x["groupId"] for x in units])

    r1 = decide.build(video, target=90, style="variety", use_llm=False)
    r2 = decide.build(video, target=90, style="variety", use_llm=False)
    check("决策: 规则模式出方案", r1.get("ok"), r1.get("error"))
    p1 = r1.get("plan") or {}
    check("决策: 片段全部带 eventId",
          bool(p1.get("segments")) and all(s.get("eventId") for s in p1["segments"]),
          [s.get("eventId") for s in p1.get("segments") or []])
    check("决策: 同一输入 planId 稳定", p1.get("planId") == (r2.get("plan") or {}).get("planId"),
          p1.get("planId"))
    check("决策: 时间线从 0 起、连续不重叠",
          p1["segments"][0]["timelineStart"] == 0 and all(
              abs(a["timelineEnd"] - b["timelineStart"]) < 1e-6
              for a, b in zip(p1["segments"], p1["segments"][1:])))
    check("决策: 时长接近目标", abs(p1["summary"]["duration"] - 90) <= 90 * 0.25,
          p1["summary"]["duration"])
    check("决策: 证据链带原话/人物",
          any((s["evidence"].get("quotes") or s["evidence"].get("persons"))
              for s in p1["segments"]))

    r3 = decide.build(video, target=25, style="punchy", use_llm=False)
    check("决策: 小预算不会超太多",
          r3["plan"]["summary"]["duration"] <= 25 * 1.18 + 8.5,
          r3["plan"]["summary"]["duration"])
    check("决策: 超预算丢弃有记录",
          any("丢弃" in w or "低于目标" in w for w in r3["plan"]["warnings"])
          or r3["plan"]["summary"]["duration"] <= 25 * 1.18,
          r3["plan"]["warnings"])

    cap = decide._caption({"quotes": ["那我觉得的话就是那其他店经是不是也可以说你们水谷电竞全是剧本"]})
    check("决策: 花字不带语气词开头", not cap.startswith("那我觉得"), cap)

    # 失败1：素材在、但没跑过理解
    orphan = TMP / "orphan.mp4"
    if not orphan.exists():
        orphan.write_bytes(Path(video).read_bytes())
    r4 = decide.build(str(orphan), target=60, use_llm=False)
    check("失败1: 没有理解结果就报错", (not r4.get("ok")) and "理解" in (r4.get("error") or ""),
          r4.get("error"))
    r4b = decide.build(str(TMP / "nope.mp4"), target=60, use_llm=False)
    check("失败1b: 素材不存在就报错", (not r4b.get("ok")) and "找不到" in (r4b.get("error") or ""),
          r4b.get("error"))

    # ---------------- 落地层 ----------------
    def fresh_doc(with_asset=True):
        d = Doc()
        if with_asset:
            d.add_asset(video, engine.probe(video))
        return d

    plan = p1
    d = fresh_doc()
    asset, pdur, errs = decide_apply.validate(d, plan)
    check("落地: 正常方案通过校验", not errs, errs)
    check("落地: 找到源素材且时长正确", asset and abs(pdur - dur) < 0.5, (asset or {}).get("id"))

    # 失败2：片段缺 eventId
    bad_plan = json.loads(json.dumps(plan))
    bad_plan["segments"][0]["eventId"] = ""
    _a, _d, e2 = decide_apply.validate(d, bad_plan)
    check("失败2: 缺 eventId 被拒", any("eventId" in x for x in e2), e2)

    # 失败3：工程里没有该素材
    d_noasset = fresh_doc(with_asset=False)
    _a, _d, e3 = decide_apply.validate(d_noasset, plan)
    check("失败3: 找不到源素材被拒", any("素材" in x for x in e3), e3)

    # 失败4：片段时间越界
    bad2 = json.loads(json.dumps(plan))
    bad2["segments"][0]["sourceEnd"] = dur + 30
    _a, _d, e4 = decide_apply.validate(d, bad2)
    check("失败4: 时间越界被拒", any("超出素材" in x for x in e4), e4)

    # 时间线重叠
    bad3 = json.loads(json.dumps(plan))
    if len(bad3["segments"]) > 1:
        bad3["segments"][1]["timelineStart"] = 0.0
    _a, _d, e5 = decide_apply.validate(d, bad3)
    check("落地: 时间线重叠被拒", any("重叠" in x for x in e5), e5)

    # schema 不对
    bad4 = json.loads(json.dumps(plan))
    bad4["schema"] = "x/0"
    _a, _d, e6 = decide_apply.validate(d, bad4)
    check("落地: schema 不对被拒", any("schema" in x for x in e6), e6)

    # 正常落地
    d = fresh_doc()
    before_rev = d.revision
    res = decide_apply.apply(d, plan)
    check("落地: 应用成功", res.get("ok"), res)
    check("落地: V1 段数等于方案段数",
          len(d.clips_on("V1")) == len(plan["segments"]), len(d.clips_on("V1")))
    check("落地: 片段带 planId/eventId 可追溯",
          all(c.get("planId") == plan["planId"] and c.get("eventId")
              for c in d.clips_on("V1")))
    check("落地: 有推拉轨", res.get("punchIns", 0) >= 1 and d.track("V2") is not None,
          res.get("punchIns"))
    check("落地: 有花字", res.get("captions", 0) >= 1, res.get("captions"))
    check("落地: 写入幂等标记",
          any(str(m.get("label") or "").endswith(":applied") for m in d.markers))
    check("落地: 只产生一步撤销", len(d._undo) == 1, len(d._undo))
    snap = d.snapshot()
    d.undo()
    check("落地: 撤销一次整回退", not d.clips and not d.markers, len(d.clips))
    d = Doc(snap)
    check("落地: 重开工程后片段/标记仍在",
          len(d.clips_on("V1")) == len(plan["segments"])
          and any(c.get("planId") == plan["planId"] for c in d.clips))

    # 失败7：重复应用
    again = decide_apply.apply(d, plan)
    check("失败7: 重复应用幂等", again.get("ok") and again.get("alreadyApplied"), again)
    check("失败7: 重复应用不新增片段", len(d.clips_on("V1")) == len(plan["segments"]))

    # 失败(V1 有手工内容)
    d2 = fresh_doc()
    d2.add_clips([{"assetId": list(d2.assets)[0], "srcStart": 0, "srcEnd": 3}], track="V1")
    r = decide_apply.apply(d2, plan)
    check("落地: V1 有手工内容时拒绝覆盖", (not r.get("ok")) and "已有内容" in r["error"],
          r.get("error"))

    # overwrite：只替换 AI 片段，手工片段保留
    d3 = fresh_doc()
    decide_apply.apply(d3, plan)
    manual = d3.add_clips([{"assetId": list(d3.assets)[0], "srcStart": 200,
                            "srcEnd": 203, "start": 300}], track="T1")[0]
    r2 = decide_apply.apply(d3, plan, overwrite=True)
    check("落地: overwrite 重放成功", r2.get("ok") and not r2.get("alreadyApplied"), r2)
    check("落地: overwrite 不碰手工片段",
          any(c["id"] == manual["id"] for c in d3.clips), manual["id"])
    check("落地: overwrite 不重复堆 AI 片段",
          len(d3.clips_on("V1")) == len(plan["segments"]), len(d3.clips_on("V1")))

    # 失败8：中途异常必须回滚
    d4 = fresh_doc()
    state_before = json.dumps(d4.snapshot(), sort_keys=True, ensure_ascii=False)
    real_marker = d4.add_marker
    calls = {"n": 0}

    def boom(t, label=""):
        calls["n"] += 1
        if calls["n"] >= 1:
            raise KeyboardInterrupt("用户取消")
        return real_marker(t, label)

    d4.add_marker = boom
    r3 = decide_apply.apply(d4, plan)
    d4.add_marker = real_marker
    check("失败8: 中途取消返回失败", not r3.get("ok"), r3.get("error"))
    check("失败8: 中途取消工程原样",
          json.dumps(d4.snapshot(), sort_keys=True, ensure_ascii=False) == state_before)

    # 失败9：保存路径不可写
    d5 = Doc(snap)
    blocker = TMP / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    saved_err = ""
    try:
        d5.save(str(blocker / "x.refcut"))
    except Exception as exc:  # noqa: BLE001
        saved_err = "%s" % exc
    check("失败9: 保存到不可写路径会抛错（由桥接层兜住）", bool(saved_err), saved_err[:120])
    check("失败9: 保存失败不影响内存工程",
          len(d5.clips_on("V1")) == len(plan["segments"]))

    # 失败5：LLM 返回垃圾 → 回退规则，不崩
    real_post = decide._post
    decide._post = lambda *a, **k: "这不是 JSON，抱歉我不能帮你"
    try:
        r5 = decide.build(video, target=60, style="talk", use_llm=True)
    finally:
        decide._post = real_post
    check("失败5: 模型返回垃圾自动回退规则",
          r5.get("ok") and (r5["plan"]["engine"] == "rules"),
          (r5.get("plan") or {}).get("engine"))

    # 失败6：目标时长不可满足
    r6 = decide.build(video, target=1800, style="variety", use_llm=False)
    check("失败6: 内容不足仍出方案并给出警告",
          r6.get("ok") and any("低于目标" in w or "内容不足" in w
                               for w in r6["plan"]["warnings"]),
          (r6.get("plan") or {}).get("warnings"))

    ok = sum(1 for x in RESULTS if x["ok"])
    total = len(RESULTS)
    print("\n%d/%d PASS  %.1fs" % (ok, total, time.time() - t0))
    out = ROOT / "docs" / "verification" / "round100"
    out.mkdir(parents=True, exist_ok=True)
    (out / "test-round100.json").write_text(
        json.dumps({"pass": ok, "total": total, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "results": RESULTS}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return 0 if ok == total else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
