# -*- coding: utf-8 -*-
"""逐帧跟踪：模板匹配 + 平滑防抖。

用途：贴纸 / 马赛克 / 跟随裁剪要知道「那个东西现在在哪」。
不加载任何模型，OpenCV 就够：起始帧抠一块模板，后面每帧在上一位置的
小窗口里找它，再用指数平滑压掉抖动。

坐标一律归一化（0~1），换分辨率不用改数据。
"""

from __future__ import annotations

import numpy as np
from pathlib import Path


def _cv():
    import cv2  # 延迟导入：不跟踪的机器不付这份内存
    return cv2


def _open(path):
    cv2 = _cv()
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return None, 0.0, 0, 0, 0.0
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
    total = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / fps if fps else 0.0
    return cap, total, w, h, fps


def _frame_at(cap, t, fps):
    cv2 = _cv()
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000.0)
    ok, frame = cap.read()
    return frame if ok else None


def track_box(path, box, t0=0.0, t1=None, sample_fps=15.0, search=0.45,
              smooth=0.55, min_score=0.30):
    """从 t0 的 box 开始，跟到 t1。

    box: (x, y, w, h) 像素，坐标系是原视频。
    返回 {ok, points:[{t,x,y,w,h,score}], width, height, fps, samples}
    其中 x/y/w/h 是归一化值；score 是模板匹配相似度（0~1）。

    逐帧顺序读，不做随机 seek：seek 在长 GOP 的素材上会回到关键帧，
    画面和真实时间对不上，跟踪会越跑越偏。
    """
    cv2 = _cv()
    cap, total, W, H, fps = _open(path)
    if cap is None:
        return {"ok": False, "error": "打不开这个视频"}

    import os
    import time as _time

    # matchTemplate 的执行设备。这台机器没有 CUDA 版 OpenCV，但有 OpenCL
    # （AMD gfx1102）：cv2.UMat 能把 matchTemplate 放到核显上跑。是否真的
    # 更快取决于 ROI 大小和上传开销，所以现场做一次 8 次迭代的微基准，
    # 谁快用谁，并把两边的毫秒数写进任务记录，不靠猜。
    use_ocl = False
    bench = {}
    # 默认不启用 OpenCL：跟踪是解码主导，UMat 每次都要上传 ROI，且首次
    # 调用要编译内核（本机实测 4.4 秒），综合下来没有收益。需要复测时用
    # REFCUT_TRACK_OCL=1 强制跑微基准。
    ocl_allowed = False
    try:
        from core import gpu
        mode = str(os.environ.get("REFCUT_TRACK_OCL", "auto")).strip().lower()
        ocl_allowed = mode in ("1", "on", "true", "force")
        ocv = gpu.opencv_cuda()
        reason = ocv["reason"]
        if not ocl_allowed:
            gpu.record("track.matchTemplate", "cpu", "cpu", 0.0,
                       "默认 CPU：跟踪以解码为主，OpenCL 需逐帧上传且首次"
                       "编译内核；REFCUT_TRACK_OCL=1 可强制复测",
                       opencvCuda=bool(ocv["available"]))
        if ocl_allowed and not ocv["available"]:
            try:
                if ocl_allowed and cv2.ocl.haveOpenCL():
                    cv2.ocl.setUseOpenCL(True)
                    probe_roi = cv2.UMat(np.zeros((120, 120, 3), np.uint8))
                    probe_tpl = cv2.UMat(np.zeros((40, 40, 3), np.uint8))
                    for _ in range(2):
                        cv2.matchTemplate(probe_roi, probe_tpl,
                                          cv2.TM_CCOEFF_NORMED)
            except Exception:  # noqa: BLE001
                pass
        # 真正的设备结论在拿到首帧、跑完 8 次微基准之后才写
        _ = reason
    except Exception:  # noqa: BLE001
        pass
    try:
        if not fps:
            fps = 30.0
        t0 = max(0.0, float(t0))
        t1 = float(t1) if t1 is not None else (total or t0 + 3.0)
        if total:
            t1 = min(t1, total)

        cap.set(cv2.CAP_PROP_POS_MSEC, t0 * 1000.0)
        ok, first = cap.read()
        if not ok or first is None:
            return {"ok": False, "error": "这个时间点没有画面"}

        x, y, w, h = [float(v) for v in box]
        if w < 6 or h < 6:
            return {"ok": False, "error": "框太小了"}
        xi, yi = int(round(x)), int(round(y))
        wi, hi = max(6, int(round(w))), max(6, int(round(h)))
        tpl = first[yi:yi + hi, xi:xi + wi]
        if tpl.size == 0 or float(tpl.std()) < 1.0:
            return {"ok": False, "error": "框里没有可跟的纹理，换个位置再框"}

        # 微基准：拿首帧的真实 ROI/模板比 CPU 与 OpenCL(UMat) 的单次耗时
        try:
            if not ocl_allowed:
                raise LookupError("OpenCL 默认关闭")
            sx0 = int(max(0, x - max(wi, hi) * 0.2))
            sy0 = int(max(0, y - max(wi, hi) * 0.2))
            sx1 = int(min(W, x + w + max(wi, hi) * 0.2))
            sy1 = int(min(H, y + h + max(wi, hi) * 0.2))
            roi0 = first[sy0:sy1, sx0:sx1]
            if roi0.size and roi0.shape[0] >= hi and roi0.shape[1] >= wi:
                def _bench(fn, n=8):
                    fn()
                    t = _time.perf_counter()
                    for _ in range(n):
                        fn()
                    return (_time.perf_counter() - t) / n * 1000.0
                cpu_ms = _bench(lambda: cv2.matchTemplate(
                    roi0, tpl, cv2.TM_CCOEFF_NORMED))
                ocl_ms = None
                if ocl_allowed and cv2.ocl.haveOpenCL():
                    try:
                        ru = cv2.UMat(roi0)
                        tu = cv2.UMat(tpl)
                        ocl_ms = _bench(lambda: cv2.matchTemplate(
                            ru, tu, cv2.TM_CCOEFF_NORMED))
                    except Exception:  # noqa: BLE001
                        ocl_ms = None
                bench = {"cpuMs": round(cpu_ms, 3),
                         "oclMs": round(ocl_ms, 3) if ocl_ms else None}
                # 只有明确快 10% 才切；否则保留 CPU，避免小 ROI 上的抖动
                use_ocl = bool(ocl_ms and ocl_ms < cpu_ms * 0.9)
                try:
                    from core import gpu as _gpu2
                    _gpu2.record(
                        "track.matchTemplate", "gpu:opencl" if ocl_ms else "cpu",
                        "gpu:opencl" if use_ocl else "cpu", 0.0,
                        "" if use_ocl else (
                            f"OpenCL 未明显更快（{ocl_ms:.2f}ms vs CPU "
                            f"{cpu_ms:.2f}ms），按 CPU 执行" if ocl_ms
                            else "本机 OpenCV 无 OpenCL 设备"),
                        cpuMs=round(cpu_ms, 3),
                        oclMs=round(ocl_ms, 3) if ocl_ms else None,
                        roi=[roi0.shape[1], roi0.shape[0]])
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

        step = 1.0 / max(1.0, float(sample_fps))
        pad = max(wi, hi) * max(0.15, float(search))
        cx, cy = x + w / 2.0, y + h / 2.0
        pts = [{"t": round(t0, 3),
                "x": round(max(0.0, min(1.0, (cx - w / 2) / W)), 5),
                "y": round(max(0.0, min(1.0, (cy - h / 2) / H)), 5),
                "w": round(w / W, 5), "h": round(h / H, 5), "score": 1.0}]

        next_t = t0 + step
        idx = 0
        misses = 0
        a = max(0.05, min(1.0, float(smooth)))
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            idx += 1
            now = t0 + idx / fps
            if now + 1e-9 < next_t:
                continue
            next_t += step
            if now > t1 + 1e-6:
                break

            sx0 = int(max(0, cx - w / 2 - pad))
            sy0 = int(max(0, cy - h / 2 - pad))
            sx1 = int(min(W, cx + w / 2 + pad))
            sy1 = int(min(H, cy + h / 2 + pad))
            roi = frame[sy0:sy1, sx0:sx1]
            score = 0.0
            if roi.shape[0] >= hi and roi.shape[1] >= wi and float(roi.std()) >= 1.0:
                if use_ocl:
                    res = cv2.matchTemplate(cv2.UMat(roi), cv2.UMat(tpl),
                                            cv2.TM_CCOEFF_NORMED)
                else:
                    res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
                _, mx, _, loc = cv2.minMaxLoc(res)
                score = float(mx)
                if score >= min_score:
                    mx_c = sx0 + loc[0] + wi / 2.0
                    my_c = sy0 + loc[1] + hi / 2.0
                    cx = a * mx_c + (1 - a) * cx
                    cy = a * my_c + (1 - a) * cy
                    misses = 0
                else:
                    misses += 1
            else:
                misses += 1
            if misses >= 3:
                # 连续找不到就扩大搜索半径，别一路漂走
                pad = min(max(W, H) * 0.12, pad * 1.35)

            pts.append({"t": round(now, 3),
                        "x": round(max(0.0, min(1.0, (cx - w / 2) / W)), 5),
                        "y": round(max(0.0, min(1.0, (cy - h / 2) / H)), 5),
                        "w": round(w / W, 5), "h": round(h / H, 5),
                        "score": round(max(0.0, min(1.0, score)), 3)})

        return {"ok": True, "points": pts, "width": W, "height": H,
                "fps": round(fps, 3), "samples": len(pts),
                "device": "gpu:opencl" if use_ocl else "cpu",
                "matchBench": bench,
                "avg_score": round(sum(p["score"] for p in pts) / len(pts), 3)}
    finally:
        cap.release()


def keyframes(points, min_gap=0.2, tol=0.002):
    """把逐样本点压成少量关键帧：线段能近似就删掉中间点。

    tol 是归一化误差（0.002 ≈ 1080p 上的 2 像素）。
    """
    pts = list(points or [])
    if len(pts) <= 2:
        return pts
    keep = [pts[0]]
    for i in range(1, len(pts) - 1):
        prev = keep[-1]
        cur, nxt = pts[i], pts[i + 1]
        span = max(1e-6, nxt["t"] - prev["t"])
        k = (cur["t"] - prev["t"]) / span
        ex = prev["x"] + (nxt["x"] - prev["x"]) * k
        ey = prev["y"] + (nxt["y"] - prev["y"]) * k
        if abs(cur["x"] - ex) > tol or abs(cur["y"] - ey) > tol:
            keep.append(cur)
    if keep[-1] is not pts[-1]:
        keep.append(pts[-1])
    return keep


# ---------------------------------------------------------------- 人脸框跨帧关联

def _iou(a, b):
    """a/b = [x, y, w, h]（像素或归一化都行，IoU 与缩放无关）。"""
    ax1, ay1, aw, ah = [float(v) for v in a[:4]]
    bx1, by1, bw, bh = [float(v) for v in b[:4]]
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = ix * iy
    union = max(1e-9, aw * ah + bw * bh - inter)
    return inter / union


def link_boxes(frames, iou_thresh=0.3, max_gap=2):
    """把人脸框按 IoU 串成轨迹，返回稳定的“这窗里有几个不同的人”。

    frames: [{"t": float, "boxes": [[x, y, w, h], ...]}, ...]，按时间排序。

    为什么要做：YuNet 每帧独立检测，同一个人 12 帧会得到 12 个框，
    直接数框会把 2 个人算成 24。这里用最简单也最稳的 IoU 贪心关联，
    轨迹允许断 max_gap 帧（有人低头 / 短暂遮挡）；超过这个间隔就当作
    新的人，不做“强行合并”。不引入光流或特征模型：那是 CPU 上的
    另一份开销，而人脸框在 0.5 秒间隔下 IoU 关联已经足够。
    """
    tracks = []
    boxes = [f.get("boxes") or [] for f in (frames or [])]
    for fi, frame in enumerate(frames or []):
        cur = boxes[fi]
        used = set()
        # 先按 IoU 从高到低贪心匹配
        pairs = []
        for ti, tr in enumerate(tracks):
            if tr["lastFrame"] < fi - int(max_gap):
                continue
            for bi, box in enumerate(cur):
                pairs.append((_iou(tr["box"], box), ti, bi))
        pairs.sort(reverse=True)
        for score, ti, bi in pairs:
            if score < iou_thresh or ti in used or bi in used:
                continue
            tr = tracks[ti]
            tr["box"] = [float(v) for v in cur[bi][:4]]
            tr["lastFrame"] = fi
            tr["hits"] += 1
            used.add(ti)
            used.add(bi)
        for bi, box in enumerate(cur):
            if bi in used:
                continue
            tracks.append({"id": len(tracks) + 1,
                           "firstFrame": fi, "lastFrame": fi,
                           "t": float(frame.get("t") or 0.0),
                           "box": [float(v) for v in box[:4]], "hits": 1})
    out = []
    for tr in tracks:
        out.append({"id": tr["id"], "t": round(tr["t"], 2),
                    "box": [round(v, 1) for v in tr["box"]],
                    "frames": tr["hits"],
                    "span": tr["lastFrame"] - tr["firstFrame"] + 1})
    # 只出现过 1 帧且不是最后一帧的，多半是误检；保留但标出来由调用方决定
    return out
