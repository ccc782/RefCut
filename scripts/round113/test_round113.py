# -*- coding: utf-8 -*-
"""第113轮测试：字幕与音频强绑定。

重点不是「有字幕」，而是：
  - 字幕文本有稳定 ID，能追到 utterance / 源时间；
  - 花字按真实句位摆，不再按片段起点；
  - 剪、删、合并、变速、重排后，字幕跟着自己的音频走；
  - 保存重开后这些绑定还在。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import decide as D  # noqa: E402
from core import decide_apply as DA  # noqa: E402
from core import subtitles as SUB  # noqa: E402
from core import subsync  # noqa: E402
from core.doc import Doc, clip_duration  # noqa: E402

RES, SKIP = [], []
SRC = r"D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4"
PLAN = ROOT / "docs/verification/round113/real-piaorou/plan.json"


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:500]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:200] if detail else ""), flush=True)
    return bool(cond)


def skip(name, why):
    SKIP.append({"name": name, "reason": why})
    print("SKIP " + name + "  | " + why, flush=True)


def seg(text, s, e):
    n = max(1, len(text))
    step = (e - s) / n
    return {"start": s, "end": e, "text": text,
            "words": [{"word": ch, "start": round(s + i * step, 4),
                       "end": round(s + (i + 1) * step, 4)}
                      for i, ch in enumerate(text)]}


def make_doc(transcript, clips):
    d = Doc()
    a = d.add_asset(r"C:\fake\round113.mp4",
                    {"duration": 60.0, "width": 1920, "height": 1080})
    a["transcript"] = transcript
    items = [{"assetId": a["id"], "srcStart": x[0], "srcEnd": x[1],
              "start": x[2], "speed": x[3] if len(x) > 3 else 1.0}
             for x in clips]
    d.add_clips(items, track="V1")
    return d, a


# ------------------------------------------------------------ 定位与时间
def test_locate_exact():
    segs = [seg("明天也不走还是那句话", 5.0, 9.0)]
    m = SUB.locate(segs, "还是那句话", 0, 30)
    check("定位: 精确包含命中", m and m["status"] == "exact", m)
    check("定位: 精确命中时间在句内",
          m and 5.0 <= m["sourceStart"] < m["sourceEnd"] <= 9.0, m)
    check("定位: 给出稳定 utteranceId",
          m and m["utteranceId"] == "asr:0", m and m["utteranceId"])


def test_locate_homophone():
    segs = [seg("还是那句话已经乐不私属了", 6.9, 10.0)]
    m = SUB.locate(segs, "已经乐不思蜀了", 6.9, 10.0)
    check("定位: 同音字可模糊命中",
          m and m["status"] == "fuzzy" and m["matchScore"] >= 0.7, m)
    check("定位: 模糊命中锚在源句内",
          m and 6.9 <= m["sourceStart"] < m["sourceEnd"] <= 10.0, m)


def test_locate_unresolved():
    segs = [seg("明天也不走还是那句话", 5.0, 9.0)]
    m = SUB.locate(segs, "这是一句素材里根本没有的台词", 0, 30)
    check("定位: 找不到返回 None（不硬塞起点）", m is None, m)


def test_subtitle_id():
    a = SUB.subtitle_id("a1", 7.7, 8.78, "已经乐不思蜀了")
    b = SUB.subtitle_id("a1", 7.7, 8.78, "已经乐不思蜀了")
    c = SUB.subtitle_id("a1", 7.8, 8.78, "已经乐不思蜀了")
    check("ID: 同素材同时间同文本稳定", a == b, a)
    check("ID: 时间变化 ID 变化", a != c, (a, c))
    check("ID: 带前缀便于追溯", a.startswith("sub_"), a)


def test_caption_timing():
    s = {"sourceStart": 0.0, "sourceEnd": 30.6, "timelineStart": 0.0,
         "speed": 1.0}
    m = {"status": "fuzzy", "sourceStart": 7.7, "sourceEnd": 8.78}
    t = SUB.caption_timing(s, m)
    check("时间: 花字按真实句位而不是片段起点",
          t and abs(t[0] - 7.7) < 0.01 and abs(t[1] - 1.08) < 0.01, t)
    check("时间: 不会平移到 0", not (t and t[0] < 0.5), t)
    t2 = SUB.caption_timing(dict(s, speed=2.0), m)
    check("时间: 变速片段按速度换算",
          t2 and abs(t2[0] - 3.85) < 0.01, t2)
    check("时间: unresolved 不显示", SUB.caption_timing(s, {"status": "unresolved"}) is None)
    out = SUB.caption_timing(s, {"status": "exact", "sourceStart": 40,
                                 "sourceEnd": 41})
    check("时间: 锚点落在片段外返回 None", out is None, out)
    near = SUB.caption_timing(
        {"sourceStart": 0, "sourceEnd": 10, "timelineStart": 0, "speed": 1},
        {"status": "exact", "sourceStart": 9.6, "sourceEnd": 9.9})
    check("时间: 句尾 clamp 不越过片段",
          near and near[0] + near[1] <= 10.001, near)


# ------------------------------------------------------------ 字幕重排
def test_subsync_create_and_bind():
    tr = [seg("哎呦我兄弟兄弟来了来了来了", 0.0, 6.9)]
    d, a = make_doc(tr, [(0.0, 6.9, 0.0)])
    r = subsync.rebuild_captions(d, asset_id=a["id"], track="T1",
                                 create=True, push_undo=False)
    cues = d.clips_on("T1")
    check("字幕: 空轨 create=True 也能生成", r.get("ok") and r["count"] > 0, r)
    check("字幕: 首条文本对应真实语音",
          cues and cues[0]["text"].startswith("哎呦我兄弟"), cues and cues[0]["text"])
    check("字幕: 每条都有 subtitleId",
          cues and all(c.get("subtitleId") for c in cues),
          [c.get("subtitleId") for c in cues[:3]])
    check("字幕: 每条都有 utteranceId",
          cues and all(c.get("utteranceId") for c in cues),
          [c.get("utteranceId") for c in cues[:3]])
    check("字幕: 源时间/时间线时间成对写入",
          cues and all(c.get("sourceStart") is not None
                       and c.get("timelineStart") is not None for c in cues))
    check("字幕: 不把工程时长撑长",
          abs(d.duration() - 6.9) < 0.05, d.duration())


def test_subsync_preserves_huazi_and_manual():
    tr = [seg("哎呦我兄弟兄弟来了来了来了", 0.0, 6.9)]
    d, a = make_doc(tr, [(0.0, 6.9, 0.0)])
    d.add_track("text", "T2 · AI花字")
    d.add_clips([{"assetId": a["id"], "srcStart": 1.0, "srcEnd": 2.0,
                  "start": 1.0, "text": "花字不许动", "style": "huazi"}],
                track="T2")
    d.add_clips([{"assetId": a["id"], "srcStart": 3.0, "srcEnd": 3.5,
                  "start": 3.0, "text": "手改字幕", "style": "subtitle",
                  "manual": True}], track="T1")
    subsync.rebuild_captions(d, asset_id=a["id"], track="T1",
                             create=True, push_undo=False)
    t1 = d.clips_on("T1")
    t2 = d.clips_on("T2")
    check("字幕: 花字不被重排冲掉",
          t2 and t2[0]["text"] == "花字不许动", t2)
    check("字幕: 手工字幕保留",
          any(c.get("manual") and c["text"] == "手改字幕" for c in t1),
          [(c.get("manual"), c["text"][:6]) for c in t1])


def test_subsync_delete_trim_merge():
    tr = [seg("第一段内容", 0.0, 5.0), seg("被删掉的一段", 5.0, 10.0),
          seg("第三段内容", 10.0, 15.0)]
    d, a = make_doc(tr, [(0.0, 5.0, 0.0), (10.0, 15.0, 5.0)])
    subsync.rebuild_captions(d, asset_id=a["id"], track="T1",
                             create=True, push_undo=False)
    cues = d.clips_on("T1")
    texts = "".join(c["text"] for c in cues)
    check("重排: 删除片段后字幕不再出现被删内容",
          "被删掉" not in texts, texts)
    check("重排: 删除后剩余内容按新时间线接上",
          cues and abs(cues[-1]["start"] + clip_duration(cues[-1]) - 10.0) < 0.1,
          (cues[-1]["start"], clip_duration(cues[-1])) if cues else None)
    # 两段来自不同素材位置但时间线相邻：字幕必须在接缝处断开
    d2, a2 = make_doc([seg("前一句在甲处", 0.0, 4.0),
                       seg("后一句在乙处", 20.0, 24.0)],
                      [(0.0, 4.0, 0.0), (20.0, 24.0, 4.0)])
    subsync.rebuild_captions(d2, asset_id=a2["id"], track="T1",
                             create=True, push_undo=False)
    c2 = d2.clips_on("T1")
    check("重排: 跨剪接点字幕断行不串句",
          all(not ("甲" in c["text"] and "乙" in c["text"]) for c in c2),
          [c["text"] for c in c2])


def test_subsync_speed():
    tr = [seg("一二三四五六七八", 0.0, 8.0)]
    d, a = make_doc(tr, [(0.0, 8.0, 0.0, 2.0)])
    subsync.rebuild_captions(d, asset_id=a["id"], track="T1",
                             create=True, push_undo=False)
    cues = d.clips_on("T1")
    check("重排: 2 倍速片段字幕落在 0-4s",
          cues and max(c["start"] + clip_duration(c) for c in cues) <= 4.01,
          [(c["start"], clip_duration(c)) for c in cues])


# ------------------------------------------------------------ 方案应用
def test_apply_caption_anchor():
    tr = [seg("哎呦我兄弟兄弟来了来了来了", 0.0, 6.9),
          seg("还是那句话已经乐不私属了", 6.9, 10.0)]
    d, a = make_doc(tr, [])
    plan = {
        "schema": DA.SCHEMA, "planId": "p_test113", "sourceId": a["id"],
        "sourcePath": a["path"], "sourceDuration": 60.0,
        "segments": [{
            "segmentId": "s1", "eventId": "e1",
            "sourceStart": 0.0, "sourceEnd": 10.0,
            "timelineStart": 0.0, "timelineEnd": 10.0,
            "speed": 1.0,
            "packagingHints": {"caption": "已经乐不思蜀了",
                               "captionMeta": {"status": "fuzzy",
                                               "matchScore": 0.8,
                                               "utteranceId": "asr:1",
                                               "segmentIndex": 1,
                                               "sourceStart": 7.7,
                                               "sourceEnd": 8.78}},
        }],
    }
    r = DA.apply(d, plan)
    check("应用: 方案成功落地", r.get("ok"), r)
    t2 = d.clips_on("T2")
    check("应用: 花字落在真实句位 7.7s",
          t2 and abs(t2[0]["start"] - 7.7) < 0.01,
          t2 and t2[0]["start"])
    check("应用: 花字不再从 0 秒开始",
          t2 and t2[0]["start"] > 1.0, t2 and t2[0]["start"])
    check("应用: 花字带 utteranceId/源时间",
          t2 and t2[0].get("utteranceId") == "asr:1"
          and abs(t2[0].get("sourceStart") - 7.7) < 0.01, t2 and t2[0])
    t1 = d.clips_on("T1")
    check("应用: 逐句字幕自动生成", t1 and r.get("subtitles", 0) > 0, r)
    check("应用: 0 秒处字幕是兄弟们不是乐不思蜀",
          t1 and t1[0]["start"] < 0.01 and "乐不思蜀" not in t1[0]["text"],
          t1 and (t1[0]["start"], t1[0]["text"]))
    check("应用: 花字与字幕分轨",
          r.get("subtitleTrack") != r.get("huaziTrack"),
          (r.get("subtitleTrack"), r.get("huaziTrack")))


def test_apply_unresolved_caption():
    tr = [seg("哎呦我兄弟兄弟来了", 0.0, 6.9)]
    d, a = make_doc(tr, [])
    plan = {
        "schema": DA.SCHEMA, "planId": "p_test_unres", "sourceId": a["id"],
        "sourcePath": a["path"], "sourceDuration": 60.0,
        "segments": [{
            "segmentId": "s1", "eventId": "e1",
            "sourceStart": 0.0, "sourceEnd": 6.9,
            "timelineStart": 0.0, "timelineEnd": 6.9,
            "packagingHints": {"caption": "素材里没有这句",
                               "captionMeta": {"status": "unresolved"}},
        }],
    }
    r = DA.apply(d, plan)
    check("应用: 定位失败的花字不写入",
          r.get("ok") and not d.clips_on("T2"),
          (r.get("ok"), len(d.clips_on("T2"))))
    check("应用: 定位失败有可读告警",
          any("找不到原句位置" in w for w in (r.get("warnings") or [])),
          r.get("warnings"))


def test_save_reopen_fields():
    tr = [seg("哎呦我兄弟兄弟来了来了来了", 0.0, 6.9),
          seg("还是那句话已经乐不私属了", 6.9, 10.0)]
    d, a = make_doc(tr, [])
    plan = {
        "schema": DA.SCHEMA, "planId": "p_test_save", "sourceId": a["id"],
        "sourcePath": a["path"], "sourceDuration": 60.0,
        "segments": [{
            "segmentId": "s1", "eventId": "e1",
            "sourceStart": 0.0, "sourceEnd": 10.0,
            "timelineStart": 0.0, "timelineEnd": 10.0,
            "packagingHints": {"caption": "已经乐不思蜀了",
                               "captionMeta": {"status": "fuzzy",
                                               "matchScore": 0.8,
                                               "utteranceId": "asr:1",
                                               "segmentIndex": 1,
                                               "sourceStart": 7.7,
                                               "sourceEnd": 8.78}},
        }],
    }
    DA.apply(d, plan)
    p = Path(tempfile.gettempdir()) / "refcut113-roundtrip.refcut"
    d.save(p)
    d2 = Doc.from_file(p)
    t2 = d2.clips_on("T2")
    t1 = d2.clips_on("T1")
    check("保存: 花字 ID/源时间/锚点都在",
          t2 and t2[0].get("subtitleId") and t2[0].get("utteranceId")
          and t2[0].get("captionAnchor", {}).get("status") == "fuzzy",
          t2 and t2[0].get("captionAnchor"))
    check("保存: 字幕 ID/时间映射都在",
          t1 and all(c.get("subtitleId") and c.get("sourceStart") is not None
                     and c.get("timelineStart") is not None for c in t1),
          t1 and t1[0])
    check("保存: 重开时长不变", abs(d2.duration() - d.duration()) < 0.01,
          (d2.duration(), d.duration()))


# ------------------------------------------------------------ 真实数据
def test_real_plan_anchor():
    if not PLAN.exists():
        skip("真实: 第113轮方案存在", "plan.json 不存在")
        return
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    audit = plan.get("captionAudit") or []
    ok = [x for x in audit if x.get("status") in ("exact", "fuzzy")]
    check("真实: 4 条花字全部锚定到原句", len(audit) == 4 and len(ok) == 4,
          audit)
    first = next((x for x in audit if x.get("eventId") == "e1"), None)
    check("真实: 乐不思蜀锚在 7.7s 而不是 0s",
          first and abs(float(first["sourceStart"]) - 7.7) < 0.2,
          first)


def test_real_plan_apply():
    if not PLAN.exists() or not Path(SRC).exists():
        skip("真实: 方案可落到多轨工程", "素材或方案缺失")
        return
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    d = Doc()
    a = d.add_asset(SRC, {"duration": 220.451, "width": 3840, "height": 2160})
    r = DA.apply(d, plan)
    if not r.get("ok"):
        check("真实: 方案落地", False, r)
        return
    t2 = d.clips_on("T2")
    t1 = d.clips_on("T1")
    check("真实: 花字第一条 7.7s", t2 and abs(t2[0]["start"] - 7.7) < 0.01,
          t2 and t2[0]["start"])
    check("真实: 字幕首条是兄弟们",
          t1 and t1[0]["start"] < 0.01 and "兄弟" in t1[0]["text"],
          t1 and (t1[0]["start"], t1[0]["text"]))
    check("真实: 0-4s 没有乐不思蜀花字",
          all(c["start"] > 4.0 for c in t2 if "乐不思蜀" in c["text"]),
          [(c["start"], c["text"]) for c in t2])
    check("真实: 工程时长=方案时长",
          abs(d.duration() - float(plan["summary"]["duration"])) < 0.06,
          (d.duration(), plan["summary"]["duration"]))
    check("真实: 字幕数 > 20", len(t1) > 20, len(t1))


def test_real_anchor_function():
    if not PLAN.exists() or not Path(SRC).exists():
        skip("真实: _anchor_captions 直接算锚点", "素材缺失")
        return
    segs = [{"segmentId": "s1", "eventId": "e1", "sourceStart": 0.0,
             "sourceEnd": 30.6,
             "packagingHints": {"caption": "已经乐不思蜀了"}}]
    audit = D._anchor_captions(segs, SRC, [])
    meta = segs[0]["packagingHints"].get("captionMeta") or {}
    check("真实: 决策层写入 captionMeta",
          audit and meta.get("status") in ("exact", "fuzzy"), meta)
    check("真实: 决策层锚点 7.7s",
          abs(float(meta.get("sourceStart", 0)) - 7.7) < 0.2, meta)


def test_homophone_fix():
    tr = [seg("还是那句话已经乐不私属了", 6.9, 10.0)]
    d, a = make_doc(tr, [(0.0, 10.0, 0.0)])
    d.add_track("text", "T2 · AI花字")
    d.add_clips([{"assetId": a["id"], "srcStart": 7.7, "srcEnd": 8.78,
                  "start": 7.7, "text": "已经乐不思蜀了", "style": "huazi",
                  "utteranceId": "asr:0",
                  "captionAnchor": {"status": "fuzzy", "segmentIndex": 0,
                                    "charStart": 5, "charEnd": 12}}],
                track="T2")
    subsync.rebuild_captions(d, asset_id=a["id"], track="T1",
                             create=True, push_undo=False)
    n = DA._correct_subtitles_from_huazi(d, "T1", d.clips_on("T2"))
    texts = "".join(c["text"] for c in d.clips_on("T1"))
    check("同音: 字幕被花字校正为乐不思蜀", "乐不思蜀" in texts, texts)
    check("同音: 校正有计数与来源",
          n >= 1 and all(c.get("textCorrectedFrom") or "乐不思蜀" not in c["text"]
                         for c in d.clips_on("T1")), n)


def main():
    for fn in [
        test_locate_exact, test_locate_homophone, test_locate_unresolved,
        test_subtitle_id, test_caption_timing,
        test_subsync_create_and_bind, test_subsync_preserves_huazi_and_manual,
        test_subsync_delete_trim_merge, test_subsync_speed,
        test_apply_caption_anchor, test_apply_unresolved_caption,
        test_save_reopen_fields,
        test_real_plan_anchor, test_real_plan_apply, test_real_anchor_function,
        test_homophone_fix,
    ]:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            check(fn.__name__ + " 未抛异常", False,
                  "%s: %s" % (type(exc).__name__, exc))
    passed = sum(1 for r in RES if r["ok"])
    out = {"total": len(RES), "passed": passed, "failed": len(RES) - passed,
           "skipped": len(SKIP), "results": RES, "skips": SKIP}
    p = ROOT / "docs/verification/round113"
    p.mkdir(parents=True, exist_ok=True)
    (p / "tests.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
    print("\n%d/%d PASS, %d SKIP" % (passed, len(RES), len(SKIP)))
    return 0 if passed == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
