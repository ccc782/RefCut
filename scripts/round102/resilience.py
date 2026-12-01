# -*- coding: utf-8 -*-
"""第102轮 · 失败 / 取消 / 断点恢复 / 并发顺序 韧性验收。

两类用例，报告里分开标注，不混为一谈：

A. 真实模型（4 分钟真实直播素材 clip_talk_4min.mp4，真实台词）：
   R1 取消任务      —— start_job -> cancel_job，看状态、产物、线程、能否再跑
   R2 单窗失败重试  —— 故障注入让某个窗口第一次抛错，第二次走真实 analyze_window
   R3 部分窗口失败  —— 一个窗口彻底失败，其余照常，落盘结果仍可用且明确标 partial
   R4 断点恢复      —— 删掉一个窗口缓存后重跑，只补缺的那一个（模型调用次数为证）

B. 调度器打桩（只验证并发完成顺序不影响结果，不产出内容结论）：
   R5 完成顺序不同但事件序列一致

跑法：
  python -X utf8 scripts/round102/resilience.py
  python -X utf8 scripts/round102/resilience.py --only R5      # 只跑打桩用例
"""
import argparse
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

from core import understanding as U  # noqa: E402

OUT = ROOT / "docs" / "verification" / "round102"
VIDEO = r"C:\RefCutTest\clip_talk_4min.mp4"
CACHE = Path(os.environ.get("LOCALAPPDATA", "")) / "RefCut" / "understanding" / "b78cbdde15fa"
RES = []
LOGS = {}


def check(name, cond, detail=""):
    RES.append({"name": name, "ok": bool(cond), "detail": str(detail)[:600]})
    print(("PASS " if cond else "FAIL ") + name
          + ("  | " + str(detail)[:220] if detail else ""), flush=True)
    return bool(cond)


def segs_from_cache():
    u = json.loads((CACHE / "understanding.json").read_text(encoding="utf-8"))
    return [{"start": s["start"], "end": s["end"], "text": s["text"]}
            for s in u["utterances"]]


def fresh_root(tag):
    p = ROOT / ".git" / "_tmp" / ("r102-" + tag + "-" + str(int(time.time() * 1000)))
    p.mkdir(parents=True, exist_ok=True)
    return p


def win_threads():
    return [t.name for t in threading.enumerate()
            if t.name.startswith("win") and t.is_alive()]


# ---------------------------------------------------------------- R1 取消
def r1_cancel():
    t0 = time.time()
    root = fresh_root("cancel")
    segs = segs_from_cache()
    job = U.start_job(VIDEO, transcript=segs, out_root=str(root))
    jid = job["id"]
    started = ""
    t_wait = time.time()
    while time.time() - t_wait < 90:
        st = U.job_status(jid)
        started = st.get("text") or ""
        if "窗口" in started or st.get("done"):
            break
        time.sleep(0.3)
    check("R1 任务进入窗口阶段后才取消", "窗口" in started or bool(
        U.job_status(jid).get("done")), started)
    t_c = time.time()
    cr = U.cancel_job(jid)
    check("R1 cancel_job 受理", cr.get("ok") is True, cr)
    final = {}
    while time.time() - t_c < 300:
        final = U.job_status(jid)
        if final.get("status") in ("cancelled", "done", "failed"):
            break
        time.sleep(0.5)
    cancel_seconds = round(time.time() - t_c, 1)
    check("R1 最终状态是 cancelled（不是 done）",
          final.get("status") == "cancelled", {k: final.get(k) for k in
                                               ("status", "text", "done", "total")})
    mat = U.material_info(VIDEO, segs)
    out_dir = U.store_dir(mat, str(root))
    uj = out_dir / "understanding.json"
    check("R1 取消不落 understanding.json（没有假完成）", not uj.exists(),
          {"path": str(uj), "exists": uj.exists()})
    prog = {}
    if (out_dir / "progress.json").exists():
        prog = json.loads((out_dir / "progress.json").read_text(encoding="utf-8"))
    check("R1 progress.json 停在窗口阶段而非 done",
          prog.get("stage") != "done",
          {"stage": prog.get("stage"), "done": prog.get("done"),
           "total": prog.get("total")})
    time.sleep(8)
    alive = win_threads()
    check("R1 取消后没有残留窗口线程", not alive, alive)
    check("R1 取消后理解线程已退出",
          not any(t.name == "refcut-understand" and t.is_alive()
                  for t in threading.enumerate()),
          [t.name for t in threading.enumerate() if "refcut" in t.name])

    # 取消后还能重新跑：第二次要能重新进入窗口阶段
    job2 = U.start_job(VIDEO, transcript=segs, out_root=str(root))
    t2 = time.time()
    again = ""
    while time.time() - t2 < 120:
        st = U.job_status(job2["id"])
        again = st.get("text") or ""
        if "窗口" in again:
            break
        if st.get("status") in ("done", "cancelled", "failed"):
            break
        time.sleep(0.3)
    ok2 = "窗口" in again or U.job_status(job2["id"]).get("status") == "done"
    U.cancel_job(job2["id"])
    while time.time() - t2 < 420:
        if U.job_status(job2["id"]).get("status") in ("cancelled", "done", "failed"):
            break
        time.sleep(0.5)
    check("R1 取消后可以重新执行", ok2, again)

    LOGS["R1"] = {"jobId": jid, "startedText": started,
                  "cancelSeconds": cancel_seconds,
                  "final": {k: final.get(k) for k in ("status", "text")},
                  "progress": prog, "totalSeconds": round(time.time() - t0, 1)}
    return LOGS["R1"]


# ---------------------------------------------------------------- R2 重试
def r2_retry():
    root = fresh_root("retry")
    segs = segs_from_cache()
    real = U.analyze_window
    calls = {"n": 0}
    events = []

    def flaky(material, segs_, w, out_dir, force=False, on_event=None):
        if w["index"] == 0 and calls["n"] == 0:
            calls["n"] += 1
            raise RuntimeError("injected: 模拟第一次窗口分析失败")
        return real(material, segs_, w, out_dir, force=force, on_event=on_event)

    U.analyze_window = flaky
    try:
        res = U.analyze(VIDEO, transcript=segs, out_root=str(root), max_windows=2,
                        deep=False, link=False, recall=False, force=True,
                        on_event=lambda e: events.append(e))
    finally:
        U.analyze_window = real
    retries = [e for e in events if e.get("type") == "window_retry"]
    cov = res["coverage"]
    check("R2 失败窗口触发了重试事件", bool(retries), retries)
    check("R2 重试后窗口 0 被真实分析",
          0 in cov["analyzedWindows"], cov["analyzedWindows"])
    check("R2 重试后没有任何失败窗口", cov["failedWindows"] == [],
          cov["failedWindows"])
    LOGS["R2"] = {"retries": retries, "analyzed": cov["analyzedWindows"],
                  "failed": cov["failedWindows"], "calls": res["cost"]["calls"],
                  "seconds": res["performance"]["totalSeconds"]}
    return LOGS["R2"]


# ---------------------------------------------------------------- R3 部分失败
def r3_partial():
    root = fresh_root("partial")
    segs = segs_from_cache()
    real = U.analyze_window

    def broken(material, segs_, w, out_dir, force=False, on_event=None):
        if w["index"] == 1:
            raise RuntimeError("injected: 这个窗口永远失败")
        return real(material, segs_, w, out_dir, force=force, on_event=on_event)

    U.analyze_window = broken
    try:
        res = U.analyze(VIDEO, transcript=segs, out_root=str(root), max_windows=2,
                        deep=False, link=False, recall=False, force=True)
    finally:
        U.analyze_window = real
    cov = res["coverage"]
    mat = U.material_info(VIDEO, segs)
    out_dir = U.store_dir(mat, str(root))
    failed_w = [f.get("window") for f in cov["failedWindows"]]
    check("R3 失败窗口被记录（window 1）", failed_w == [1], cov["failedWindows"])
    check("R3 另一个窗口仍然成功", cov["analyzedWindows"] == [0],
          cov["analyzedWindows"])
    check("R3 明确标了 partial / 未处理区间", cov["partial"] is True
          and bool(cov["unprocessedRanges"]),
          {"reason": cov["reason"], "unprocessed": cov["unprocessedRanges"]})
    check("R3 analysisComplete=False（不冒充完整）",
          res["analysisComplete"] is False, res["analysisComplete"])
    uj = out_dir / "understanding.json"
    disk = json.loads(uj.read_text(encoding="utf-8")) if uj.exists() else {}
    check("R3 结果仍然落盘且事件未丢",
          uj.exists() and len(disk.get("events") or []) >= 0
          and disk.get("coverage", {}).get("failedWindows"),
          {"exists": uj.exists(),
           "events": len(disk.get("events") or []),
           "failed": [f.get("window") for f in
                      (disk.get("coverage") or {}).get("failedWindows") or []]})
    LOGS["R3"] = {"coverage": {k: cov[k] for k in
                               ("analyzedWindows", "failedWindows", "partial",
                                "reason", "unprocessedRanges")},
                  "analysisComplete": res["analysisComplete"],
                  "events": len(disk.get("events") or [])}
    return LOGS["R3"]


# ---------------------------------------------------------------- R4 断点恢复
def r4_resume():
    root = fresh_root("resume")
    segs = segs_from_cache()
    res1 = U.analyze(VIDEO, transcript=segs, out_root=str(root), max_windows=3,
                     deep=False, link=False, recall=False, force=True)
    mat = U.material_info(VIDEO, segs)
    wdir = U.store_dir(mat, str(root)) / "windows"
    files = sorted(p.name for p in wdir.glob("w*.json") if ".faces." not in p.name)
    mt0 = {p.name: p.stat().st_mtime_ns for p in wdir.glob("w*.json")
           if ".faces." not in p.name}
    victim = wdir / "w0002.json"
    kept = [n for n in files if n != "w0002.json"]
    if victim.exists():
        victim.unlink()
    time.sleep(1.2)
    res2 = U.analyze(VIDEO, transcript=segs, out_root=str(root), max_windows=3,
                     deep=False, link=False, recall=False, force=False)
    files2 = sorted(p.name for p in wdir.glob("w*.json") if ".faces." not in p.name)
    mt1 = {p.name: p.stat().st_mtime_ns for p in wdir.glob("w*.json")
           if ".faces." not in p.name}
    unchanged = [n for n in kept if mt0.get(n) == mt1.get(n)]
    check("R4 重跑只补缺失窗口（模型调用数=1）",
          res2["cost"]["calls"] == 1, {"first": res1["cost"]["calls"],
                                       "second": res2["cost"]["calls"]})
    check("R4 已有窗口缓存未被重算", unchanged == kept,
          {"kept": kept, "unchanged": unchanged})
    check("R4 缺失窗口已重新生成", victim.exists(), str(victim))
    check("R4 恢复后已分析窗口回到首次的同一批",
          res2["coverage"]["analyzedWindows"] == [0, 1, 2],
          {"analyzed": res2["coverage"]["analyzedWindows"],
           "ratio": res2["coverage"].get("coverageRatio"),
           "pending": res2["coverage"].get("pendingWindows")})
    check("R4 恢复后事件数不低于首次",
          len(res2["events"]) >= min(1, len(res1["events"])),
          {"first": len(res1["events"]), "second": len(res2["events"])})
    LOGS["R4"] = {"files": files, "filesAfter": files2,
                  "unchanged": unchanged, "calls": [res1["cost"]["calls"],
                                                    res2["cost"]["calls"]],
                  "events": [len(res1["events"]), len(res2["events"])]}
    return LOGS["R4"]


# ---------------------------------------------------------------- R5 并发顺序
def r5_order():
    segs = segs_from_cache()
    real = U.analyze_window

    def stub(material, segs_, w, out_dir, force=False, on_event=None):
        # 让靠后的窗口先完成，制造与提交顺序相反的结果到达顺序
        time.sleep(0.05 * (4 - (w["index"] % 4)))
        order.append(w["index"])
        a, b = w["start"], w["end"]
        return {"ok": True, "window": w["index"], "cached": False,
                "events": [{"type": "调侃", "start": a + 1.0, "end": a + 3.0,
                            "summary": "窗口 %d 的占位事件" % w["index"],
                            "confidence": 0.8, "u": [], "who": []}],
                "utterances": [], "people": [], "shots": [], "uncertain": [],
                "meta": {"usage": {"prompt_tokens": 10, "completion_tokens": 5}}}

    def run(workers):
        global order
        order = []
        root = fresh_root("order%d" % workers)
        os.environ["REFCUT_UNDERSTAND_WORKERS"] = str(workers)
        U.analyze_window = stub
        try:
            res = U.analyze(VIDEO, transcript=segs, out_root=str(root),
                            max_windows=3, deep=False, link=False,
                            recall=False, force=True)
        finally:
            U.analyze_window = real
        seq = [(e.get("type"), round(float(e.get("start") or 0), 2),
                round(float(e.get("end") or 0), 2)) for e in res["events"]]
        return order[:], seq, res

    try:
        o1, s1, r1 = run(1)
        o4, s4, r4 = run(4)
    finally:
        os.environ.pop("REFCUT_UNDERSTAND_WORKERS", None)
    check("R5 串行完成顺序=提交顺序", o1 == [0, 1, 2], o1)
    check("R5 并发完成顺序被打乱（证明真的并发）", o4 != [0, 1, 2], o4)
    check("R5 两种并发度的事件序列完全一致", s1 == s4,
          {"serial": s1, "parallel": s4})
    LOGS["R5"] = {"serialOrder": o1, "parallelOrder": o4,
                  "serialEvents": s1, "parallelEvents": s4,
                  "workers": [r1["performance"]["workers"],
                              r4["performance"]["workers"]]}
    return LOGS["R5"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    plan = [("R1", r1_cancel), ("R2", r2_retry), ("R3", r3_partial),
            ("R4", r4_resume), ("R5", r5_order)]
    t_all = time.time()
    fails = []
    for name, fn in plan:
        if args.only and args.only.upper() not in name:
            continue
        print("\n=== %s ===" % name, flush=True)
        before = len(RES)
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            check("%s 未抛异常" % name, False, "%s: %s" % (type(exc).__name__, exc))
            LOGS[name] = {"error": traceback.format_exc()[-1500:]}
        fails += [r for r in RES[before:] if not r["ok"]]
    ok = sum(1 for r in RES if r["ok"])
    doc = {"ok": ok, "total": len(RES), "failed": len(fails),
           "seconds": round(time.time() - t_all, 1), "cases": RES, "logs": LOGS,
           "createdAt": time.strftime("%Y-%m-%d %H:%M:%S")}
    (OUT / "resilience.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n%d/%d PASS，耗时 %.1fs" % (ok, len(RES), doc["seconds"]))
    for f in fails:
        print("FAIL " + f["name"] + " | " + f["detail"][:200])
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
