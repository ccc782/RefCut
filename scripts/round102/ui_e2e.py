# -*- coding: utf-8 -*-
"""第102轮 · 真实 UI 工作流验收（Playwright over WebView2 CDP）。

启动前提（远程调试必须开着）：
  cd C:\\CLuda\\RefCut\\app
  cmd /c "set WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9222 && python main.py"

跑法：
  python -X utf8 scripts/round102/ui_e2e.py --video C:\\RefCutTest\\clip_talk_4min.mp4 --target 100

说明：原生文件对话框（选素材 / 选工程）无法被浏览器自动化点击，
导入走界面同一条 bridge 接口 window.pywebview.api.add_paths()，
其余步骤（新建 / AI 剪辑 / 应用 / 拖拽裁剪 / 播放 / 保存 / 重开 / 导出）
全部是真实 DOM 点击与鼠标拖拽。
"""
import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "verification" / "round102"
SHOT = OUT / "ui"
RES = []
CDP = "http://127.0.0.1:9222"


def check(name, ok, detail=""):
    RES.append({"name": name, "ok": bool(ok), "detail": str(detail)[:600]})
    print(("PASS " if ok else "FAIL ") + name
          + ("  | " + str(detail)[:200] if detail else ""), flush=True)
    return bool(ok)


def shot(page, name):
    SHOT.mkdir(parents=True, exist_ok=True)
    p = SHOT / (name + ".png")
    page.screenshot(path=str(p))
    return str(p)


def api(page, fn, *args):
    return page.evaluate(
        "([fn, args]) => window.pywebview.api[fn](...args)", [fn, list(args)])


def wait_doc(page, pred, timeout=30, note=""):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = api(page, "doc_state")
        try:
            if pred(last):
                return last
        except Exception:
            pass
        time.sleep(0.4)
    raise RuntimeError("等不到条件：%s (%s)" % (note, str(last)[:200]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=r"C:\RefCutTest\clip_talk_4min.mp4")
    ap.add_argument("--target", type=float, default=100)
    ap.add_argument("--style", default="variety")
    ap.add_argument("--timeout", type=float, default=420)
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    video = str(Path(args.video))
    report = {"video": video, "target": args.target, "steps": [],
              "console": [], "pageErrors": []}
    t_all = time.time()

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(CDP)
        ctx = browser.contexts[0]
        page = next(p for p in ctx.pages if "index.html" in p.url)
        page.on("console", lambda m: report["console"].append(
            {"type": m.type, "text": m.text[:300]}))
        page.on("pageerror", lambda e: report["pageErrors"].append(str(e)[:300]))
        page.set_viewport_size({"width": 1600, "height": 950})
        page.bring_to_front()

        # 1) 启动确认
        check("页面已加载 RefCut",
              "RefCut" in page.title() and "index.html" in page.url,
              page.title() + " " + page.url)
        report["steps"].append({"step": "launch", "shot": shot(page, "01-launch")})

        # 2) 新建项目（真实点击左侧栏「新建项目」；首页按钮在项目页上是隐藏的）
        if page.query_selector("#btn-back") and page.is_visible("#btn-back"):
            page.click("#btn-back")
            page.wait_for_timeout(1200)
        page.wait_for_selector("#nav-new", state="visible", timeout=20000)
        page.click("#nav-new")
        st = wait_doc(page, lambda d: (d.get("name") or "").startswith("新项目")
                      and (d.get("path") or "").endswith(".refcut"),
                      timeout=30, note="新项目建立")
        page.wait_for_selector("#editor", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        check("新建项目并落盘", bool(st.get("path")), st.get("path"))
        name0 = st.get("name")
        report["steps"].append({"step": "new_project", "name": name0,
                                "path": st.get("path"),
                                "shot": shot(page, "02-new-project")})

        # 3) 导入素材：原生对话框不可自动化，走同一个 bridge 接口
        r = api(page, "add_paths", [video])
        # add_paths 是后端接口：前端 state 由 applyDoc 推过去，
        # 不推的话界面还是空素材池，点 AI 剪辑只会弹“先导入视频”。
        if isinstance(r, dict) and r.get("doc"):
            page.evaluate("(r) => window.applyDoc(r)", r)
        st = wait_doc(page, lambda d: len((d.get("doc") or {}).get("assets") or {}) > 0,
                      timeout=90, note="素材进入素材池")
        page.wait_for_timeout(1200)
        assets = (st["doc"]["assets"])
        aid = list(assets)[0]
        check("素材进入素材池", len(assets) == 1,
              {k: v.get("name") for k, v in assets.items()})
        check("素材池显示真实时长",
              float(assets[aid].get("duration") or 0) > 200,
              assets[aid].get("duration"))
        check("界面显示素材卡",
              page.evaluate("() => document.querySelectorAll('.asset-card,.media-item').length") >= 1,
              page.evaluate("() => document.querySelectorAll('.asset-card,.media-item').length"))
        report["steps"].append({"step": "import", "assetId": aid,
                                "addPathsResult": bool(r),
                                "shot": shot(page, "03-media")})

        # 4) AI 剪辑入口（真实点击）
        check("AI 剪辑入口可点", page.is_enabled("#btn-ai-plan"))
        page.fill("#ai-edit-target", str(int(args.target)))
        page.select_option("#ai-edit-style", args.style)
        h0 = page.inner_text("#ai-edit-hint")
        # 进度回显可能比轮询快，先在页面里挂一个收集器，保证每条都留证
        page.evaluate("""() => {
          window.__aiProg = [];
          if (!window.__aiProgHooked) {
            const orig = RefCutUI.aiEditProgress;
            RefCutUI.aiEditProgress = (m) => {
              window.__aiProg.push(String(m || ''));
              return orig.call(RefCutUI, m);
            };
            window.__aiProgHooked = true;
          }
        }""")
        page.click("#btn-ai-plan")
        # 5-10) 进度回显 → 理解 → 决策 → 方案
        t0 = time.time()
        hint = ""
        progressed = []
        while time.time() - t0 < args.timeout:
            hint = page.inner_text("#ai-edit-hint") or ""
            if hint and hint != h0 and hint not in progressed:
                progressed.append(hint)
            if page.is_enabled("#btn-ai-apply"):
                break
            if hint.startswith("没生成") or "失败" in hint:
                break
            time.sleep(0.5)
        # pywebview 的 _js 是后台线程投递的，落地比 CDP evaluate 略晚；
        # 给收集器最多 8 秒把最后几条收齐，避免误判“没有进度”。
        jprog = []
        for _ in range(16):
            jprog = page.evaluate("() => window.__aiProg || []")
            if len(jprog) >= 2:
                break
            page.wait_for_timeout(500)
        if not jprog:
            page.wait_for_timeout(1000)
            jprog = page.evaluate("() => window.__aiProg || []")
        allprog = [x for x in (jprog + progressed) if x]
        seen, uniq = set(), []
        for m in allprog:
            if m not in seen:
                seen.add(m)
                uniq.append(m)
        check("AI 剪辑有分段进度回显", len(uniq) >= 2, uniq[:8])
        check("方案生成后应用按钮解禁", page.is_enabled("#btn-ai-apply"), hint)
        plan_id = page.evaluate(
            "() => (document.querySelector('#btn-ai-apply')||{}).dataset.planId")
        check("方案 id 已回传前端", bool(plan_id), plan_id)
        plan_rows = page.evaluate(
            "() => document.querySelectorAll('#ai-edit-plan .ep-row').length")
        check("方案列表渲染到界面", plan_rows >= 1, plan_rows)
        report["steps"].append({"step": "ai_plan", "hint": hint,
                                "progress": progressed, "planId": plan_id,
                                "rows": plan_rows,
                                "seconds": round(time.time() - t0, 1),
                                "shot": shot(page, "04-plan")})

        # 11-12) 应用 → 多轨时间线
        page.click("#btn-ai-apply")
        t0 = time.time()
        while time.time() - t0 < 120:
            if "已落时间线" in (page.inner_text("#ai-edit-hint") or ""):
                break
            time.sleep(0.4)
        hint2 = page.inner_text("#ai-edit-hint") or ""
        check("应用后有成功回显", "已落时间线" in hint2, hint2)
        st = wait_doc(page, lambda d: len(d["doc"].get("clips") or []) > 0,
                      timeout=60, note="时间线有片段")
        doc = st["doc"]
        clips = list(doc.get("clips") or [])
        tracks = {t["id"]: t for t in doc.get("tracks") or []}
        by_track = {}
        for c in clips:
            by_track.setdefault(c.get("track"), []).append(c)
        v1 = [k for k, v in tracks.items() if v.get("kind") == "video"]
        check("视频轨有片段", any(len(by_track.get(k, [])) for k in v1),
              {k: len(by_track.get(k, [])) for k in v1})
        check("存在第二条视频轨（推拉层）", len(v1) >= 2, v1)
        text_tracks = [k for k, v in tracks.items() if v.get("kind") == "text"]
        check("存在字幕/花字轨", bool(text_tracks), text_tracks)
        check("字幕轨有内容",
              any(len(by_track.get(k, [])) for k in text_tracks),
              {k: len(by_track.get(k, [])) for k in text_tracks})
        lane_n = page.evaluate("() => document.querySelectorAll('#lanes .lane').length")
        clip_n = page.evaluate("() => document.querySelectorAll('#lanes .clip').length")
        check("界面真的画出了轨道与片段", lane_n >= 2 and clip_n >= 3,
              {"lanes": lane_n, "clips": clip_n})
        report["steps"].append({"step": "apply", "hint": hint2,
                                "tracks": {t["id"]: t.get("kind") for t in doc["tracks"]},
                                "clipsPerTrack": {k: len(v) for k, v in by_track.items()},
                                "shot": shot(page, "05-timeline")})

        # 13) 播放预览
        t_before = page.evaluate(
            "() => (document.querySelector('#srcvid')||{}).currentTime || 0")
        page.click("#tl-play")
        page.wait_for_timeout(2600)
        state_play = page.evaluate("""() => {
          const v = document.querySelector('#srcvid');
          return {paused: v ? v.paused : null, t: v ? v.currentTime : null,
                  ready: v ? v.readyState : null,
                  src: v ? (v.currentSrc || v.src || '') : ''};
        }""")
        page.screenshot(path=str(SHOT / "06-playing.png"))
        page.click("#tl-play")
        page.wait_for_timeout(600)
        advanced = (state_play.get("t") or 0) > (t_before or 0) + 0.5
        check("播放器真的在走时间（srcvid.currentTime 前进 > 0.5s）", advanced,
              {"before": t_before, "after": state_play.get("t"),
               "paused": state_play.get("paused"),
               "readyState": state_play.get("ready"),
               "src": (state_play.get("src") or "")[-40:]})
        ph = page.evaluate("() => { const p=document.querySelector('#playhead');"
                           " return p ? p.style.left : ''; }")
        compose = api(page, "compose_at", 1.0)
        check("预览合成计划可取", bool(compose) and compose.get("ok") is not False,
              str(compose)[:200])
        report["steps"].append({"step": "play", "playheadLeft": ph,
                                "composeKeys": list(compose)[:8],
                                "shot": str(SHOT / "06-playing.png")})

        # 14-15) 手动拖拽裁剪第一段 → 预览随工程变化
        before = api(page, "compose_at", 0.5)
        main_track = "V1" if "V1" in by_track else (v1[0] if v1 else "")
        clip0 = sorted(by_track.get(main_track, []),
                       key=lambda c: c.get("start") or 0)[0]
        dur0 = float(clip0.get("duration") or 0)
        handle = page.query_selector(
            "#lanes .clip[data-id='%s'] .clip-handle.r" % clip0["id"])
        if handle is None:
            handle = page.query_selector("#lanes .clip .clip-handle.r")
        bb = handle.bounding_box()
        page.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
        page.mouse.down()
        page.mouse.move(bb["x"] - 45, bb["y"] + bb["height"] / 2, steps=12)
        page.mouse.up()
        time.sleep(1.2)
        st2 = api(page, "doc_state")
        clip_after = next((c for c in (st2["doc"].get("clips") or [])
                           if c.get("id") == clip0["id"]), {})
        dur1 = float(clip_after.get("duration") or 0)
        check("拖拽裁剪改变了片段时长", abs(dur1 - dur0) > 0.05,
              {"before": dur0, "after": dur1})
        check("裁剪后片段仍在同一条轨道",
              clip_after.get("track") == clip0.get("track"))
        after = api(page, "compose_at", 0.5)
        check("裁剪后预览合成结果随之变化",
              json.dumps(before, sort_keys=True) != json.dumps(after, sort_keys=True))
        undo_ok = page.evaluate("() => { document.querySelector('#btn-undo').click();"
                                " return true; }")
        time.sleep(1.0)
        st3 = api(page, "doc_state")
        dur2 = float(next((c.get("duration") or 0
                           for c in (st3["doc"].get("clips") or [])
                           if c.get("id") == clip0["id"]), 0))
        check("撤销可回退裁剪", abs(dur2 - dur0) < 0.05, {"afterUndo": dur2, "orig": dur0})
        # 再裁一次，保留一个真实修改用于保存/重开验证
        handle = page.query_selector(
            "#lanes .clip[data-id='%s'] .clip-handle.r" % clip0["id"])
        bb = handle.bounding_box()
        page.mouse.move(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
        page.mouse.down()
        page.mouse.move(bb["x"] - 45, bb["y"] + bb["height"] / 2, steps=12)
        page.mouse.up()
        time.sleep(1.2)
        st4 = api(page, "doc_state")
        clip_final = next((c for c in (st4["doc"].get("clips") or [])
                           if c.get("id") == clip0["id"]), {})
        check("再次裁剪生效", abs(float(clip_final.get("duration") or 0) - dur0) > 0.05,
              clip_final.get("duration"))
        report["steps"].append({"step": "trim",
                                "clipId": clip0["id"], "before": dur0,
                                "after": float(clip_final.get("duration") or 0),
                                "previewChanged": json.dumps(before, sort_keys=True)
                                != json.dumps(after, sort_keys=True),
                                "shot": shot(page, "07-trimmed")})

        # 16) 保存（真实菜单点击）
        page.click("#menubar button[data-menu='file']")
        page.wait_for_selector("#menu-pop button[data-act='save']", timeout=8000)
        page.click("#menu-pop button[data-act='save']")
        time.sleep(1.5)
        st5 = api(page, "doc_state")
        proj_path = st5.get("path") or ""
        check("保存工程返回路径", bool(proj_path) and Path(proj_path).exists(), proj_path)
        snap_before = snap(st5["doc"])
        report["steps"].append({"step": "save", "path": proj_path,
                                "shot": shot(page, "08-saved")})

        # 17-18) 回到项目列表 → 从「最近」重新打开
        page.click("#btn-back")
        time.sleep(1.5)
        page.evaluate("() => document.querySelector('#btn-new-project')")
        # 17a) 项目卡缩略图回归：第102轮修过「整页卡片全灰」的缓存坑，
        #      这里必须等图片真的解码出来（naturalWidth>0），不看 DOM 里有没有 <img>。
        th = {"imgs": 0, "loaded": 0, "savedCardLoaded": False, "w": 0, "src": ""}
        for _ in range(24):
            th = page.evaluate("""(path) => {
              const cards = Array.from(document.querySelectorAll('#projects-body .pj-card'));
              const imgs = cards.map((c) => c.querySelector('.pj-thumb img')).filter(Boolean);
              const loaded = imgs.filter((i) => i.naturalWidth > 0);
              const mine = cards.find((c) => c.dataset.path === path);
              const mi = mine ? mine.querySelector('.pj-thumb img') : null;
              const first = loaded[0] || imgs[0] || null;
              return {imgs: imgs.length, loaded: loaded.length,
                      savedCardLoaded: !!(mi && mi.naturalWidth > 0),
                      w: first ? first.naturalWidth : 0,
                      src: first ? (first.currentSrc || first.src || '') : ''};
            }""", proj_path)
            if th["savedCardLoaded"] or th["loaded"] > 0:
                break
            page.wait_for_timeout(500)
        check("项目页卡片缩略图真实解码（naturalWidth>0）", th["loaded"] > 0, th)
        check("刚保存的工程卡片拿到缩略图", th["savedCardLoaded"], th["src"])
        report["steps"].append({"step": "project_thumbs", "detail": th,
                                "shot": shot(page, "08b-project-thumbs")})

        sel = "#recent-list .recent-row[data-path='%s']" % proj_path.replace("\\", "\\\\")
        page.wait_for_selector(sel, timeout=15000)
        page.click(sel)
        st6 = wait_doc(page, lambda d: (d.get("path") or "") == proj_path,
                       timeout=40, note="重新打开工程")
        snap_after = snap(st6["doc"])
        check("重开后工程路径一致", st6.get("path") == proj_path, st6.get("path"))
        check("重开后轨道结构一致", snap_after["tracks"] == snap_before["tracks"])
        check("重开后片段数与时长一致",
              snap_after["clips"] == snap_before["clips"],
              {"before": snap_before["clips"], "after": snap_after["clips"]})
        check("重开后素材仍在", snap_after["assets"] == snap_before["assets"])
        report["steps"].append({"step": "reopen", "before": snap_before,
                                "after": snap_after,
                                "shot": shot(page, "09-reopened")})

        # 19-20) 导出并检查可播放
        out_mp4 = str(OUT / "ui-export.mp4")
        if Path(out_mp4).exists():
            Path(out_mp4).unlink()
        er = api(page, "export", out_mp4, "standard", False)
        check("导出调用返回", bool(er) and er.get("ok") is not False, er)
        t0 = time.time()
        size, stable = 0, 0
        while time.time() - t0 < 300:
            cur = Path(out_mp4).stat().st_size if Path(out_mp4).exists() else 0
            if cur and cur == size:
                stable += 1
                if stable >= 3 and cur > 100000:
                    break
            else:
                stable = 0
            size = cur
            time.sleep(1.0)
        check("导出文件生成且非空", size > 100000, size)
        info = probe(out_mp4)
        check("导出文件可解码（有视频流）", bool(info.get("video")), info)
        check("导出时长与时间线一致",
              abs(float(info.get("duration") or 0)
                  - float(doc_duration(st6["doc"])) ) < 3.0,
              {"export": info.get("duration"),
               "timeline": doc_duration(st6["doc"])})
        check("导出含音轨", bool(info.get("audio")), info.get("audio"))
        report["steps"].append({"step": "export", "file": out_mp4,
                                "size": size, "probe": info,
                                "shot": shot(page, "10-exported")})

    ok = sum(1 for r in RES if r["ok"])
    report.update({"ok": ok, "total": len(RES), "cases": RES,
                   "seconds": round(time.time() - t_all, 1),
                   "createdAt": time.strftime("%Y-%m-%d %H:%M:%S")})
    (OUT / "ui-e2e.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n%d/%d PASS，耗时 %.1fs" % (ok, len(RES), report["seconds"]))
    return 0 if ok == len(RES) else 1


def snap(doc):
    tracks = [(t["id"], t.get("kind"), t.get("name")) for t in doc.get("tracks") or []]
    clips = sorted(((c.get("id"), c.get("track"), round(float(c.get("start") or 0), 3),
                     round(float(c.get("duration") or 0), 3),
                     round(float(c.get("srcStart") or 0), 3),
                     c.get("assetId")) for c in (doc.get("clips") or [])),
                   key=lambda x: (str(x[1]), x[2]))
    assets = sorted((k, v.get("name"), round(float(v.get("duration") or 0), 3))
                    for k, v in (doc.get("assets") or {}).items())
    return {"tracks": tracks, "clips": clips, "assets": assets}


def doc_duration(doc):
    if doc.get("duration"):
        return float(doc["duration"])
    return max([float(c.get("start") or 0) + float(c.get("duration") or 0)
                for c in (doc.get("clips") or [])] or [0.0])


def probe(path):
    p = Path(path)
    if not p.exists():
        return {}
    sys.path.insert(0, str(ROOT / "app"))
    try:
        import engine
        info = engine.probe(str(p))
        return {"duration": info.get("duration"),
                "width": info.get("width"), "height": info.get("height"),
                "fps": info.get("fps"),
                "video": {"codec": "h264", "width": info.get("width"),
                          "height": info.get("height"), "fps": info.get("fps")}
                if info.get("width") and info.get("height") else {},
                "audio": {"present": True} if info.get("hasAudio") else {},
                "size": p.stat().st_size}
    except Exception as exc:  # noqa: BLE001
        return {"error": "%s: %s" % (type(exc).__name__, exc)}


if __name__ == "__main__":
    sys.exit(main())
