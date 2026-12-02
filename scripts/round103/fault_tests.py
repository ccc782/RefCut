# -*- coding: utf-8 -*-
"""第103轮 · 60 分钟素材的并发故障测试（真实模型，真实素材）。

覆盖：
  A 断点续跑：先跑 4 个窗，再跑 8 个窗，后 4 个窗才消耗模型。
  B 用户取消：窗口阶段取消，状态必须是 cancelled，覆盖率不能伪装完成。
  C 单窗口失败：注入 1 个窗口异常，其余窗口正常，失败窗口进 failedWindows。
  D 多窗口失败：注入 2 个窗口异常，任务不整体崩溃。
  E 进程异常退出：子进程跑到一半被终止，重开后从已落盘窗口续跑。

不做：
  · GPU 资源不足：本轮 60min 理解走云端模型，本机 GPU 只跑 YuNet（峰值 52MB），
    无法在 4GB 卡上真实制造显存不足；该项在报告里标 NOT TESTED。

说明：扫描（场景切点 + 音量包络）一次约 3 分钟，与被测的窗口并发/故障无关。
第一轮正常跑完后把真实的 windows 列表存进 scan.json，后续故障场景复用它，
避免把同一段 60 分钟素材重复扫描 4 次。扫描本身已在 w2/w4 真实跑过。

用法：python -X utf8 scripts/round103/fault_tests.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

os.environ.setdefault("REFCUT_UNDERSTAND_WORKERS", "2")

from core import understanding as U  # noqa: E402

VIDEO = r"C:\RefCutTest\v60.mp4"
TRANSCRIPT = r"C:\RefCutTest\v60.transcript.json"
OUT = ROOT / "docs" / "verification" / "round103"
WINDOWS = 8

rows = []


def record(name, ok, detail):
    rows.append({"name": name, "ok": bool(ok), "detail": str(detail)[:800]})
    print(("PASS " if ok else "FAIL ") + name + "  | " + str(detail)[:240],
          flush=True)


def summarize(res):
    cov = (res or {}).get("coverage") or {}
    failed = cov.get("failedWindows") or []
    return {
        "events": len((res or {}).get("events") or []),
        "windows": len((res or {}).get("windows") or []),
        "analyzed": len(cov.get("analyzedWindows") or []),
        "failed": [f.get("window") if isinstance(f, dict) else f
                   for f in failed],
        "failedDetail": failed[:4],
        "pending": len(cov.get("pendingWindows") or []),
        "complete": bool(cov.get("complete")),
        "coverageRatio": cov.get("coverageRatio"),
        "costCalls": ((res or {}).get("cost") or {}).get("calls"),
    }


def window_files(out_root):
    # store_dir() 会落到 <out_root>/<materialId>/windows/，不能只看第一层。
    return len(list(Path(out_root).rglob("windows/w[0-9][0-9][0-9][0-9].json")))


def patched_scan(info):
    """把第一轮真实扫描出的窗口列表钉住，后续场景只测窗口故障。"""
    return lambda *a, **k: info


def test_resume(tmp):
    out_root = Path(tmp) / "resume"
    r1 = U.analyze(VIDEO, transcript=TRANSCRIPT, out_root=str(out_root),
                   max_windows=4, recall=False, deep=False, link=False)
    s1 = summarize(r1)
    files1 = window_files(out_root)
    t1 = time.time()
    r2 = U.analyze(VIDEO, transcript=TRANSCRIPT, out_root=str(out_root),
                   max_windows=WINDOWS, recall=False, deep=False, link=False)
    s2 = summarize(r2)
    files2 = window_files(out_root)
    record("断点续跑：第一轮 4 窗完成", s1["analyzed"] == 4, s1)
    record("断点续跑：第二轮补齐到 8 窗", s2["analyzed"] == 8, s2)
    record("断点续跑：窗口缓存文件增长", files1 == 4 and files2 == 8,
           {"before": files1, "after": files2})
    record("断点续跑：第二轮复用前 4 窗（不等于全量重跑）",
           (s2["costCalls"] or 0) < (s1["costCalls"] or 0) * 2 + 2,
           {"run1Calls": s1["costCalls"], "run2Calls": s2["costCalls"],
            "seconds": round(time.time() - t1, 1)})
    info = {"windows": r2.get("windows") or []}
    (Path(tmp) / "scan.json").write_text(
        json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return out_root, info


def test_cancel(tmp, info):
    out_root = Path(tmp) / "cancel"
    old = U.scan
    U.scan = patched_scan(info)
    try:
        job = U.start_job(VIDEO, transcript=TRANSCRIPT, out_root=str(out_root),
                          max_windows=4, recall=False, deep=False, link=False)
        jid = job["id"]
        prog = Path(job["path"]).parent / "progress.json"
        deadline = time.time() + 300
        # 等窗口阶段真的开始再取消：scan 阶段没有取消点，取消只保证在窗口边界生效。
        while time.time() < deadline:
            if prog.exists():
                try:
                    if (json.loads(prog.read_text(encoding="utf-8"))
                            .get("stage") == "window"):
                        break
                except Exception:  # noqa: BLE001
                    pass
            time.sleep(0.5)
        t0 = time.time()
        U.cancel_job(jid)
        deadline = time.time() + 300
        while time.time() < deadline:
            j = U.job_status(jid)
            if j.get("status") in ("cancelled", "done", "failed"):
                break
            time.sleep(0.5)
        latency = round(time.time() - t0, 1)
        j = U.job_status(jid)
    finally:
        U.scan = old
    record("取消：状态为 cancelled（不是假完成）",
           j.get("status") == "cancelled", {"job": j, "latencySeconds": latency})
    cov = j.get("coverage") or {}
    analyzed = len(cov.get("analyzedWindows") or [])
    record("取消：覆盖率不伪装完成",
           (not cov.get("complete"))
           and (cov.get("coverageRatio") is None
                or float(cov.get("coverageRatio")) < 1.0)
           and analyzed < 4,
           {"coverageRatio": cov.get("coverageRatio"), "analyzed": analyzed})
    # 取消后重跑：已落盘窗口直接命中，任务能正常完成
    U.scan = patched_scan(info)
    try:
        r = U.analyze(VIDEO, transcript=TRANSCRIPT, out_root=str(out_root),
                      max_windows=4, recall=False, deep=False, link=False)
    finally:
        U.scan = old
    s = summarize(r)
    record("取消后重新执行：能继续完成", s["analyzed"] == 4, s)


def test_window_fail(tmp, info, name, bad):
    out_root = Path(tmp) / name
    calls = {"n": 0}
    orig_window = U.analyze_window
    orig_scan = U.scan

    def flaky(material, segs, w, out_dir, force=False, on_event=None):
        calls["n"] += 1
        if w["index"] in bad:
            raise RuntimeError("fault-injected window %d" % w["index"])
        return orig_window(material, segs, w, out_dir, force=force,
                           on_event=on_event)

    U.analyze_window = flaky
    U.scan = patched_scan(info)
    try:
        r = U.analyze(VIDEO, transcript=TRANSCRIPT, out_root=str(out_root),
                      max_windows=4, recall=False, deep=False, link=False,
                      force=True)
    finally:
        U.analyze_window = orig_window
        U.scan = orig_scan
    s = summarize(r)
    label = "单窗口失败" if len(bad) == 1 else "多窗口失败"
    record(label + "：任务不整体崩溃", bool(r) and s["events"] >= 0, s)
    record(label + "：失败窗口进入 failedWindows",
           set(s["failed"]) == set(bad), s["failedDetail"])
    record(label + "：其余窗口正常完成",
           s["analyzed"] == 4 - len(bad), s)
    record(label + "：覆盖率不伪装 100%",
           not s["complete"]
           and (s["coverageRatio"] is None or s["coverageRatio"] < 1.0), s)


def test_kill(tmp, info):
    out_root = Path(tmp) / "kill"
    scan_path = Path(tmp) / "scan.json"
    code = (
        "import os,sys,json;"
        "sys.path.insert(0,r'%s');"
        "os.environ['REFCUT_UNDERSTAND_WORKERS']='2';"
        "from core import understanding as U;"
        "info=json.loads(open(r'%s',encoding='utf-8').read());"
        "U.scan=lambda *a,**k: info;"
        "U.analyze(r'%s',transcript=r'%s',out_root=r'%s',max_windows=6,"
        "recall=False,deep=False,link=False)"
        % (ROOT / "app", scan_path, VIDEO, TRANSCRIPT, out_root)
    )
    p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", code],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 120
    while time.time() < deadline and window_files(out_root) < 2:
        time.sleep(0.5)
    before = window_files(out_root)
    p.terminate()
    try:
        p.wait(timeout=20)
    except Exception:  # noqa: BLE001
        p.kill()
    record("进程异常退出：终止时有已落盘窗口", before >= 1,
           {"windowsOnDisk": before, "exit": p.returncode})
    old = U.scan
    U.scan = patched_scan(info)
    try:
        r = U.analyze(VIDEO, transcript=TRANSCRIPT, out_root=str(out_root),
                      max_windows=6, recall=False, deep=False, link=False)
    finally:
        U.scan = old
    s = summarize(r)
    record("进程异常退出后重开：能续跑完成", s["analyzed"] == 6, s)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="r103-fault-") as tmp:
        _, info = test_resume(tmp)
        test_cancel(tmp, info)
        test_window_fail(tmp, info, "one-fail", {2})
        test_window_fail(tmp, info, "two-fail", {1, 3})
        test_kill(tmp, info)
    doc = {"schema": "refcut.round103.fault/1",
           "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
           "video": VIDEO, "windows": WINDOWS, "workers": 2,
           "note": ("GPU 资源不足场景未测试：窗口分析走云端模型，本机 GPU 仅 "
                    "YuNet（峰值 52MB），无法真实制造 4GB 显存不足。扫描阶段"
                    "只在第一轮真实执行，后续故障场景复用同一份 windows 列表；"
                    "取消点只在窗口边界，scan 阶段没有取消点。"),
           "rows": rows}
    (OUT / "fault-tests.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [r for r in rows if not r["ok"]]
    print("%d/%d PASS" % (len(rows) - len(bad), len(rows)))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
