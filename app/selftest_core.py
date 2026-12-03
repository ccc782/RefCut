#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自检
====

不开界面，直接验证内核能不能干活。

用法：
    python app/selftest_core.py                  # 快速自检（不渲染）
    python app/selftest_core.py --render         # 加上真实渲染
    python app/selftest_core.py --video 素材.mp4  # 指定素材

出货前跑一遍。全部 ✓ 才算能发。
"""

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

if not os.environ.get("LOCALAPPDATA"):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    mark = "✓" if cond else "✗"
    print(f"  {mark} {name}" + (f"  {detail}" if detail and not cond else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--render", action="store_true", help="跑真实渲染")
    ap.add_argument("--video", default="", help="测试素材")
    args = ap.parse_args()

    t0 = time.time()
    print("\nRefCut 自检")
    print("=" * 52)

    # ---------------------------------------------------------- 基础
    print("\n[1] 内核")
    from core.doc import Doc, clip_duration
    from core import media, render, asr, music, persist, agent
    import version

    d = Doc()
    check("工程创建", d.revision == 0)
    check("默认三轨 V1/A1/T1", [t["id"] for t in d.tracks] == ["V1", "A1", "T1"])
    check("版本号", bool(version.APP_VERSION), version.APP_VERSION)

    print("\n[2] ffmpeg")
    import engine
    ok, msg = engine.check_tools()
    check("ffmpeg / ffprobe", ok, msg)
    if not ok:
        return summary(t0)

    print("\n[2b] GPU")
    try:
        from core import gpu
        st = gpu.status()
        names = "、".join(g["name"] for g in st["gpus"]) or "未识别"
        check("GPU 探测", bool(st["gpus"]), f"{st['vendor']} / {names}")
        check("硬件编码器", bool(st["ffmpeg"]["hardwareEncoders"]) or not st["enabled"],
              str(st["ffmpeg"]["hardwareEncoders"]))
        check("导出编码策略", bool(st["policy"]["videoEncoder"]),
              f"{st['policy']['videoEncoder']}（{st['policy']['videoEncoderReason']}）")
        check("ASR 执行设备", bool(st["policy"]["asr"]["device"]),
              f"{st['policy']['asr']['device']}/{st['policy']['asr']['computeType']}"
              f"（{st['policy']['asr'].get('reason') or 'GPU'}）")
    except Exception as exc:
        check("GPU 模块", False, str(exc))

    # ---------------------------------------------------------- 素材
    video = args.video
    if not video:
        cand = [
            r"D:\BaiduNetdiskDownload\1.飘柔直接宣告倒闭？.mp4",
        ]
        video = next((c for c in cand if Path(c).exists()), "")

    if video and Path(video).exists():
        print("\n[3] 素材")
        info = media.info(video)
        check("探测时长", info.get("duration", 0) > 0,
              f"{info.get('duration')}")
        check("探测分辨率", info.get("width", 0) > 0,
              f"{info.get('width')}x{info.get('height')}")

        print("\n[4] 尺寸保持")
        aid = d.add_asset(video, info)["id"]
        check("工程跟随素材", d.width == info["width"] and d.height == info["height"],
              f"工程 {d.width}x{d.height} vs 素材 {info['width']}x{info['height']}")

        print("\n[5] 编辑")
        clips = d.add_clips([
            {"assetId": aid, "srcStart": 0, "srcEnd": 5.0},
            {"assetId": aid, "srcStart": 10.0, "srcEnd": 14.0},
        ], track="V1")
        check("加片段", len(clips) == 2)
        n0 = len(d.clips_on("V1"))
        d.split_at(2.0, track="V1")
        check("切开", len(d.clips_on("V1")) == n0 + 1)
        d.undo()
        check("撤销", len(d.clips_on("V1")) == n0)
        d.redo()
        check("重做", len(d.clips_on("V1")) == n0 + 1)

        print("\n[6] 字幕与花字")
        d.add_clips([{"srcStart": 0, "srcEnd": 2, "text": "钩子",
                      "style": "hook"}], track="T1")
        d.add_clips([{"srcStart": 0, "srcEnd": 2, "text": "字幕"}], track="T1")
        t1 = d.clips_on("T1")
        check("花字样式保留", t1[0].get("style") == "hook")
        check("字幕默认样式", t1[1].get("style") == "subtitle")
        ass = render.build_ass(d, Path(tempfile.mkdtemp()) / "t.ass")
        text = Path(ass).read_text(encoding="utf-8") if ass else ""
        check("ASS 含 hook 样式", "Style: hook" in text)
        check("ASS 含两条对话", text.count("Dialogue:") == 2)

        print("\n[7] 转场")
        d.clips[1]["transitionIn"] = "flash"
        d.clips[1]["transitionDuration"] = 0.1
        check("转场字段", d.clips[1].get("transitionIn") == "flash")

        print("\n[8] 转写")
        tr = asr.transcribe(video, size="tiny")
        check("转写", tr.get("ok"), tr.get("error", ""))
        segs = tr.get("segments", [])
        if segs:
            check("有台词", len(segs) > 5, f"{len(segs)} 句")
            hits = asr.search(segs, segs[0]["text"][:4])
            check("搜台词", len(hits) > 0)
            cues = asr.to_captions(segs[:20])
            check("切字幕条", len(cues) > 0, f"{len(cues)} 条")
        else:
            check("有台词", False, "转写返回空")

        print("\n[9] 情绪")
        m = music.analyze_mood(video)
        check("情绪分析", m.get("ok"), m.get("label", ""))

        print("\n[10] 持久化")
        saver = persist.AutoSave(lambda: d.snapshot(), "自检", interval=0)
        check("自动保存", saver.write_now())
        found = persist.find_recoverable()
        check("可恢复点", len(found) > 0, f"{len(found)} 个")
        if found:
            back = persist.load_recoverable(found[0]["path"])
            check("恢复数据", back and len(back.get("clips", [])) > 0)
        check("备份", persist.make_backup(d.snapshot(), "自检") is not None)

        print("\n[11] 渲染检查")
        issues = render.check(d)
        check("无阻塞问题", not issues or all("空" in str(i) for i in issues),
              str(issues))

        print("\n[12] AI 方案落轨（替换手工 + 一步撤销）")
        try:
            import types
            import webapp as _webapp
            from core import decide as _decide, decide_apply as _da

            src = str(Path(tempfile.gettempdir()) / "refcut-selftest-src.mp4")

            def _fresh_doc():
                doc = Doc()
                doc.add_asset({"id": "a1", "path": src, "duration": 60.0,
                               "width": 1920, "height": 1080, "fps": 25})
                doc.add_clips([{"assetId": "a1", "srcStart": 0.0,
                                "srcEnd": 10.0, "start": 0.0}], track="V1")
                return doc

            plan = {
                "schema": _da.SCHEMA, "planId": "p_selftest", "sourceId": "a1",
                "sourcePath": src, "sourceDuration": 60.0,
                "segments": [
                    {"segmentId": "s1", "eventId": "e1", "role": "开场",
                     "sourceStart": 2.0, "sourceEnd": 8.0,
                     "timelineStart": 0.0, "timelineEnd": 6.0},
                    {"segmentId": "s2", "eventId": "e2", "role": "收尾",
                     "sourceStart": 20.0, "sourceEnd": 25.0,
                     "timelineStart": 6.0, "timelineEnd": 11.0},
                ],
            }

            def _run_apply(doc, the_plan):
                calls = []
                fake = types.SimpleNamespace(
                    doc=doc,
                    _js=lambda s: calls.append(s),
                    _push=lambda: None,
                    _autosave_now=lambda: None,
                    _err=lambda *a: calls.append("ERR" + str(a)),
                )
                orig = _decide.load
                _decide.load = lambda pid, path="": (
                    the_plan if str(pid) == str(the_plan.get("planId")) else None)
                try:
                    out = _webapp.Bridge.apply_ai_plan(
                        fake, the_plan["planId"], overwrite=False,
                        replace_manual=True)
                    deadline = time.time() + 5
                    while not calls and time.time() < deadline:
                        time.sleep(0.02)
                finally:
                    _decide.load = orig
                return out, calls

            ad = _fresh_doc()
            check("V1 有手工片段时拒绝覆盖",
                  _da.apply(ad, plan, overwrite=False).get("ok") is False)
            out, calls = _run_apply(ad, plan)
            v1 = ad.clips_on("V1")
            check("替换后 V1 为方案片段",
                  out.get("pending") and len(v1) == 2, f"{len(v1)} 段")
            check("手工片段已移除",
                  all(c.get("planId") == "p_selftest" for c in v1))
            check("方案回调返回 ok",
                  bool(calls) and '"ok": true' in calls[0],
                  calls[0][:80] if calls else "无回调")
            ad.undo()
            v1b = ad.clips_on("V1")
            check("一步撤销回到手工片段",
                  len(v1b) == 1 and not v1b[0].get("planId"), f"{len(v1b)} 段")

            bad = dict(plan, planId="p_selftest_bad",
                       segments=[{"segmentId": "s1", "eventId": "e1",
                                  "sourceStart": 9.0, "sourceEnd": 3.0,
                                  "timelineStart": 0.0, "timelineEnd": 6.0}])
            bd = _fresh_doc()
            out2, calls2 = _run_apply(bd, bad)
            bv1 = bd.clips_on("V1")
            check("方案非法时不动时间线",
                  '"ok": false' in (calls2[0] if calls2 else "")
                  and len(bv1) == 1 and not bv1[0].get("planId"),
                  (calls2[0][:80] if calls2 else "无回调"))

            # 第114轮实测缺陷：对已有方案的时间线再点「应用」（覆盖），
            # Ctrl+Z 会回到一条被清空的 V1——因为旧片段在快照之前就被删了。
            # 这里锁住两件事：撤销回到上一版方案；拒绝覆盖时旧方案不丢。
            def _seg(i, a, b, t0):
                return {"segmentId": f"s{i}", "eventId": f"e{i}", "role": "r",
                        "sourceStart": float(a), "sourceEnd": float(b),
                        "timelineStart": float(t0), "timelineEnd": float(t0 + b - a)}

            def _mk_plan(pid, segs):
                return dict(plan, planId=pid, segments=segs)

            od = _fresh_doc()
            od.remove_clips([c["id"] for c in od.clips_on("V1")])
            r1 = _da.apply(od, _mk_plan("p_ovr1", [_seg(1, 0, 10, 0),
                                                    _seg(2, 20, 30, 10)]),
                           overwrite=True)
            r2 = _da.apply(od, _mk_plan("p_ovr2", [_seg(3, 50, 60, 0)]),
                           overwrite=True)
            od.undo()
            back = od.clips_on("V1")
            check("覆盖后撤销回到上一版方案",
                  r1.get("ok") and r2.get("ok") and len(back) == 2
                  and all(c.get("planId") == "p_ovr1" for c in back),
                  f"{len(back)} 段 / {sorted({str(c.get('planId')) for c in back})}")

            od.add_clips([{"assetId": "a1", "srcStart": 100.0,
                           "srcEnd": 110.0, "start": 20.0}], track="V1")
            n_before = len(od.clips_on("V1"))
            r3 = _da.apply(od, _mk_plan("p_ovr3", [_seg(4, 60, 70, 0)]),
                           overwrite=True)
            n_after = len(od.clips_on("V1"))
            kept = sorted({str(c.get("planId")) for c in od.clips_on("V1")})
            check("拒绝覆盖时旧方案原样保留",
                  r3.get("ok") is False and n_after == n_before
                  and "p_ovr1" in kept,
                  f"{n_before}→{n_after} / {kept}")
        except Exception as exc:
            check("AI 方案落轨", False, f"{type(exc).__name__}: {exc}"[:120])

        # 第114轮：界面上原来写死 90 秒，用户从没要求过。留空 = 不预设，
        # 由素材里真正有分量的内容算。这里锁住「0 不被悄悄换成 180/90」。
        print("\n[13] 时长不预设")
        try:
            from core import decide as _decide
            from core import content_function as _cf

            def _u(uid, start, dur, imp, ops=False):
                u = {"unitId": uid, "eventId": uid, "start": start,
                     "end": start + dur, "importance": imp, "type": "对话",
                     "quotes": ["x"]}
                if ops:
                    u["ops"] = {"function": "gift_thanks", "opsRatio": 0.9}
                return u

            pool = [_u("a", 0, 40, 0.90), _u("b", 40, 30, 0.80),
                    _u("c", 70, 20, 0.20),
                    _u("g", 90, 60, 0.95, ops=True)]
            info = _decide.auto_target(pool, 120)
            check("自动时长有值", info.get("target", 0) > 0, str(info))
            check("来源标成 content", info.get("source") == "content")
            check("运营互动不计入", info.get("usedUnits") == 2, str(info))
            check("时长夹在素材一半以内",
                  info["target"] <= 120 * _decide.AUTO_TARGET_SHARE + 0.01,
                  str(info))
            big = _decide.auto_target([_u("h", 0, 5000, 0.9)], 5000)
            check("超长素材有上限",
                  big["target"] <= _decide.AUTO_TARGET_MAX + 0.01, str(big))
            none = _decide.auto_target(
                [_u("z", 0, 60, 0.9, ops=True)], 300)
            check("全是运营互动时不硬凑", none.get("target") == 0.0, str(none))
            check("0 不会被缓存键换成 180",
                  _decide._cache_params(0, "variety", "")["target"] == 0.0)
            # 下限不能超过「够格内容」总量：否则目标又是凭空多要的
            thin = [_u("t1", 0, 12, 0.90), _u("t2", 12, 8, 0.20)]
            ti = _decide.auto_target(thin, 600)
            check("下限不越过够格内容",
                  ti["target"] <= ti["qualifyingSeconds"] + 0.01, str(ti))
        except Exception as exc:
            check("时长不预设", False, f"{type(exc).__name__}: {exc}"[:120])

        if args.render:
            print("\n[14] 真实渲染")
            out = Path(tempfile.mkdtemp()) / "selftest.mp4"
            small = {"width": 640, "height": 360}
            try:
                ts = time.time()
                render.render(d, str(out), crf=30, preset="ultrafast", **small)
                dt = time.time() - ts
                check("渲染出文件", out.exists() and out.stat().st_size > 10000,
                      f"{out.stat().st_size if out.exists() else 0} bytes")
                if out.exists():
                    probe = engine.probe(out)
                    check("输出时长对得上",
                          abs(probe["duration"] - d.duration()) < 1.0,
                          f"{probe['duration']} vs {d.duration()}")
                check("渲染耗时合理", dt < 120, f"{dt:.1f}s")
            except Exception as exc:
                check("渲染", False, str(exc)[:120])

    return summary(t0)


def summary(t0):
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("\n" + "=" * 52)
    print(f"通过 {passed}/{total}   用时 {time.time() - t0:.1f}s")
    if passed == total:
        print("全部通过，可以出货。")
        return 0
    print("\n失败项：")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  ✗ {name}  {detail}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
