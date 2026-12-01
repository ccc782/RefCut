#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
人脸检测 · YuNet + DirectML
===========================

为什么单独一层：
    人物分析的第一步是"这一帧有没有人、人在哪"。OpenCV 自带的人脸
    检测器只能吃 CPU，AMD 显卡上等于白放着。YuNet 是 OpenCV Zoo 的
    轻量 ONNX 模型（232 KB），输入 640×640，输出 12 个张量；换成
    onnxruntime-directml 之后同一份权重直接跑在 DX12 上。

约定：
    - 输入是 BGR（和 cv2.FaceDetectorYN 一致），不是 RGB。
    - letterbox 左上对齐、右下补零；坐标按同一比例映射回原图。
    - 分数 sqrt(cls * obj)，阈值默认 0.6，NMS 默认 0.3。
    - 模型每个阶段真实执行设备写进 gpu 任务记录；DML 建立不了会话
      就明确退回 CPU，不静默。

模型文件：app/models/face/yunet.onnx（随安装包）
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core import gpu  # noqa: E402

INPUT_SIZE = 640
DEFAULT_SCORE = 0.6
DEFAULT_NMS = 0.3

_MODEL_CANDIDATES = (
    APP_DIR / "models" / "face" / "yunet.onnx",
    APP_DIR.parent / "models" / "face" / "yunet.onnx",
    APP_DIR.parent / "models" / "dmltest" / "yunet.onnx",
)

_DETECTORS = {}


def model_path():
    for p in _MODEL_CANDIDATES:
        if p.exists() and p.stat().st_size > 10240:
            return p
    return None


def available():
    if model_path() is None:
        return False, "缺少 YuNet 模型（app/models/face/yunet.onnx）"
    ok, why = gpu.onnx_available("dml")
    if not ok:
        ort = gpu._ort_module()
        if ort is None:
            return False, why
    return True, ""


def _letterbox(image, size=INPUT_SIZE):
    h, w = image.shape[:2]
    scale = min(size / float(w), size / float(h))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.zeros((size, size, 3), np.uint8)
    canvas[:nh, :nw] = resized
    blob = canvas.astype(np.float32).transpose(2, 0, 1)[None]
    return blob, scale


def _nms(boxes, scores, thresh):
    if not len(boxes):
        return []
    b = np.asarray(boxes, np.float32)
    s = np.asarray(scores, np.float32)
    x1, y1, x2, y2 = b[:, 0], b[:, 1], b[:, 0] + b[:, 2], b[:, 1] + b[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = s.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        iou = inter / np.maximum(1e-9, areas[i] + areas[order[1:]] - inter)
        order = order[1:][iou <= thresh]
    return keep


def _decode(outputs, size, score_thresh, nms_thresh, scale):
    """YuNet 三段特征图解码。outputs 是 {name: ndarray}。"""
    boxes, scores, landmarks = [], [], []
    for stride in (8, 16, 32):
        cls = outputs[f"cls_{stride}"][0, :, 0]
        obj = outputs[f"obj_{stride}"][0, :, 0]
        score = np.sqrt(np.clip(cls, 0.0, 1.0) * np.clip(obj, 0.0, 1.0))
        idx = np.where(score > score_thresh)[0]
        if not idx.size:
            continue
        grid = size // stride
        cols = (idx % grid).astype(np.float32)
        rows = (idx // grid).astype(np.float32)
        bbox = outputs[f"bbox_{stride}"][0]
        kps = outputs[f"kps_{stride}"][0]
        cx = (cols + bbox[idx, 0]) * stride
        cy = (rows + bbox[idx, 1]) * stride
        bw = np.exp(np.clip(bbox[idx, 2], -8, 8)) * stride
        bh = np.exp(np.clip(bbox[idx, 3], -8, 8)) * stride
        for n, i in enumerate(idx):
            x1 = (cx[n] - bw[n] / 2.0) / scale
            y1 = (cy[n] - bh[n] / 2.0) / scale
            boxes.append([x1, y1, bw[n] / scale, bh[n] / scale])
            scores.append(float(score[i]))
            pts = np.array(kps[i], np.float32).reshape(5, 2)
            pts[:, 0] = (cols[n] + pts[:, 0]) * stride / scale
            pts[:, 1] = (rows[n] + pts[:, 1]) * stride / scale
            landmarks.append(pts.round(1).tolist())
    keep = _nms(boxes, scores, nms_thresh)
    return [{"box": [round(float(v), 1) for v in boxes[i]],
             "score": round(scores[i], 4),
             "landmarks": landmarks[i]} for i in keep]


class FaceDetector:
    """一个进程里复用一个会话；统计按批写一条任务记录。"""

    def __init__(self, model=None, prefer="dml", warmup=True):
        self.model = Path(model) if model else model_path()
        if self.model is None or not Path(self.model).exists():
            raise FileNotFoundError("YuNet 模型不存在")
        info = gpu.make_onnx_session(self.model, prefer=prefer,
                                     task="face.model")
        self.session = info["session"]
        self.requested = info["requested"]
        self.actual = info["actual"]
        self.fallback = info["fallback"]
        self.provider = self.session.get_providers()[0] \
            if self.session.get_providers() else "?"
        self.input_name = self.session.get_inputs()[0].name
        self.output_names = [o.name for o in self.session.get_outputs()]
        self.times = []
        self.faces = 0
        self.frames = 0
        if warmup:
            # DML 首次运行会做算子编译，不能算进统计
            dummy = np.zeros((1, 3, INPUT_SIZE, INPUT_SIZE), np.float32)
            for _ in range(2):
                self.session.run(self.output_names, {self.input_name: dummy})

    def detect(self, image, score=DEFAULT_SCORE, nms=DEFAULT_NMS):
        if image is None or getattr(image, "size", 0) == 0:
            return []
        blob, scale = _letterbox(image)
        t0 = time.perf_counter()
        raw = self.session.run(self.output_names, {self.input_name: blob})
        self.times.append(time.perf_counter() - t0)
        self.frames += 1
        out = dict(zip(self.output_names, raw))
        faces = _decode(out, INPUT_SIZE, float(score), float(nms), scale)
        self.faces += len(faces)
        return faces

    def detect_file(self, path, score=DEFAULT_SCORE):
        img = cv2.imread(str(path))
        if img is None:
            return []
        return self.detect(img, score=score)

    def summary(self):
        arr = np.array(self.times, np.float64) if self.times else np.zeros(1)
        return {
            "provider": self.provider,
            "actualDevice": self.actual,
            "frames": self.frames,
            "faces": self.faces,
            "meanMs": round(float(arr.mean()) * 1000, 2) if self.times else 0.0,
            "p95Ms": round(float(np.percentile(arr, 95)) * 1000, 2)
            if self.times else 0.0,
            "totalSeconds": round(float(arr.sum()), 3) if self.times else 0.0,
            "fallbackReason": self.fallback,
        }

    def flush(self, task="face.detect"):
        s = self.summary()
        if not s["frames"]:
            return s
        vram = gpu.process_memory_mb()
        gpu.record(task, self.requested, self.actual, s["totalSeconds"],
                   s["fallbackReason"], vram_mb=vram if vram >= 0 else None,
                   vram_source="process", model=Path(self.model).name,
                   provider=s["provider"], frames=s["frames"],
                   faces=s["faces"], meanMs=s["meanMs"], p95Ms=s["p95Ms"])
        return s

    def close(self):
        try:
            self.flush()
        finally:
            self.session = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def detector(prefer="dml"):
    """按 provider 复用检测器；切换 provider 时才重建。"""
    key = str(prefer).lower()
    hit = _DETECTORS.get(key)
    if hit is None:
        hit = FaceDetector(prefer=prefer)
        _DETECTORS[key] = hit
    return hit


def detect(image, prefer="dml", score=DEFAULT_SCORE):
    return detector(prefer).detect(image, score=score)


def scan_frames(folder, prefer="dml", score=DEFAULT_SCORE, limit=None,
                progress=None):
    """扫一个帧目录，返回 {frames, faces, perFrame, summary}。"""
    files = sorted(Path(folder).glob("*.jpg")) + sorted(Path(folder).glob("*.png"))
    if limit:
        files = files[:int(limit)]
    det = detector(prefer)
    before_frames, before_faces = det.frames, det.faces
    per = []
    for i, f in enumerate(files):
        faces = det.detect_file(f, score=score)
        per.append({"file": f.name, "faces": len(faces),
                    "boxes": [x["box"] for x in faces]})
        if progress and (i + 1) % 20 == 0:
            progress(i + 1, len(files))
    return {"frames": len(files), "faces": det.faces - before_faces,
            "perFrame": per, "summary": det.flush(),
            "sessionFrames": det.frames - before_frames}


def probe_media(path, samples=3, long_edge=640, prefer="dml",
                score=DEFAULT_SCORE, task="asset.face"):
    """素材导入时的快速人脸抽样：抽头/中/尾几帧，不扫全片。

    为什么要放进产品路径：素材池里如果一眼就能看到“有没有人、几个人”，
    后面的智能剪口播 / 人物分析才有起点；只放在测试脚本里等于没做。

    返回 {ok, seconds, provider, faceCount, uniqueFaces, frames:[{t, faces}]}
    失败不抛异常：导入不能被一张坏图卡住。
    """
    import tempfile

    import engine  # noqa: F401  延迟导入，避免模块级循环
    from core import frames as _frames
    from core import track as _track

    p = Path(str(path))
    if not p.exists():
        return {"ok": False, "error": "找不到文件"}
    try:
        info = engine.probe(str(p))
        dur = float(info.get("duration") or 0)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"probe 失败：{exc}"}
    if dur <= 0:
        return {"ok": False, "error": "读不出时长"}

    n = max(1, int(samples))
    times = [dur * (i + 0.5) / n for i in range(n)]
    det = detector(prefer)
    frames_out = []
    t0 = time.perf_counter()
    tmp = Path(tempfile.mkdtemp(prefix="refcut-face-"))
    try:
        for t in times:
            out = tmp / ("p_%07.2f.jpg" % t)
            try:
                _frames.grab(str(p), t, out=out, long_edge=long_edge)
            except Exception:  # noqa: BLE001
                continue
            faces = det.detect_file(out, score=score) if out.exists() else []
            frames_out.append({"t": round(t, 2),
                               "faces": [{"box": f["box"],
                                          "score": f["score"]} for f in faces]})
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    if not frames_out:
        return {"ok": False, "error": "一帧也没取到"}
    tracks = _track.link_boxes(
        [{"t": f["t"], "boxes": [x["box"] for x in f["faces"]]}
         for f in frames_out])
    # 采样帧间隔大（几百毫秒到几秒），IoU 串轨迹只能当参考；
    # “这一窗有几个人”用峰值同框数更诚实，track 数单独给。
    peak = max([len(f["faces"]) for f in frames_out] or [0])
    elapsed = round(time.perf_counter() - t0, 3)
    face_total = sum(len(f["faces"]) for f in frames_out)
    try:
        from core import gpu as _gpu
        _gpu.record(task, "gpu:dml", det.actual, elapsed,
                    det.fallback,
                    vram_mb=_gpu.process_memory_mb(), vram_source="process",
                    model=Path(det.model).name, frames=len(frames_out),
                    faces=face_total, peakFaces=peak, tracks=len(tracks),
                    provider=det.provider)
    except Exception:  # noqa: BLE001
        pass
    return {
        "ok": True,
        "seconds": elapsed,
        "provider": det.provider,
        "sampleFrames": len(frames_out),
        "faceCount": face_total,
        "peakFaces": peak,
        "uniqueFaces": peak,
        "tracks": tracks[:8],
        "frames": frames_out,
    }


def main(argv=None):
    import argparse
    import json
    ap = argparse.ArgumentParser(description="YuNet 人脸检测（DirectML 优先）")
    ap.add_argument("path", help="图片或帧目录")
    ap.add_argument("--provider", default="dml", choices=["dml", "cpu"])
    ap.add_argument("--score", type=float, default=DEFAULT_SCORE)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    p = Path(args.path)
    det = FaceDetector(prefer=args.provider)
    if p.is_dir():
        files = sorted(p.glob("*.jpg")) + sorted(p.glob("*.png"))
        result = []
        for f in files:
            faces = det.detect_file(f, score=args.score)
            result.append({"file": f.name, "faces": faces})
        payload = {"provider": det.provider, "summary": det.summary(),
                   "frames": result}
    else:
        faces = det.detect_file(p, score=args.score)
        payload = {"provider": det.provider, "summary": det.summary(),
                   "file": p.name, "faces": faces}
    det.flush()
    if args.out:
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
    print(json.dumps({"provider": payload["provider"],
                      "summary": payload["summary"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
