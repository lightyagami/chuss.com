"""Reproducible stress-test benchmark for 1-pass vs 2-pass chess board detection.

Tests real screenshots across multiple resolutions and placements:
- original (as captured)
- 1920x1080 centered, top-left, bottom-right
- 2560x1440 centered

Supports both PyTorch (.pt) and exported ONNX (.onnx) runtimes so published
README numbers can be independently reproduced.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
from ultralytics import YOLO

from board_to_fen import Detection, detect_board_two_pass, square_accuracy
from constants import PUBLIC_MODELS_DIR, REAL_SCREENSHOTS_DIR, RUNS_DIR


def _make_onnx_detector(onnx_path: Path, imgsz: int = 416, conf: float = 0.25):
    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    in_name = sess.get_inputs()[0].name
    out_name = sess.get_outputs()[0].name

    def _nms(boxes: list[Detection], iou_thresh: float = 0.5) -> list[Detection]:
        boxes = sorted(boxes, key=lambda d: d.conf, reverse=True)
        kept: list[Detection] = []
        for cand in boxes:
            ok = True
            for k in kept:
                ix1 = max(cand.x1, k.x1)
                iy1 = max(cand.y1, k.y1)
                ix2 = min(cand.x2, k.x2)
                iy2 = min(cand.y2, k.y2)
                inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
                if inter <= 0:
                    continue
                union = cand.width * cand.height + k.width * k.height - inter
                if inter / max(1e-6, union) >= iou_thresh:
                    ok = False
                    break
            if ok:
                kept.append(cand)
        return kept

    def _detect(bgr: np.ndarray) -> list[Detection]:
        oh, ow = bgr.shape[:2]
        ratio = min(imgsz / ow, imgsz / oh)
        nw, nh = int(round(ow * ratio)), int(round(oh * ratio))
        pad_x = (imgsz - nw) / 2.0
        pad_y = (imgsz - nh) / 2.0

        resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((imgsz, imgsz, 3), 114, dtype=np.uint8)
        px0, py0 = int(round(pad_x)), int(round(pad_y))
        canvas[py0 : py0 + nh, px0 : px0 + nw] = resized

        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        inp = np.transpose(rgb, (2, 0, 1))[None, ...]
        out = sess.run([out_name], {in_name: inp})[0][0]  # (4 + C, N)
        cls_scores = out[4:, :]
        cls_ids = np.argmax(cls_scores, axis=0)
        confs = cls_scores[cls_ids, np.arange(out.shape[1])]
        mask = confs >= conf
        if not np.any(mask):
            return []

        cx = out[0, mask]
        cy = out[1, mask]
        bw = out[2, mask]
        bh = out[3, mask]
        x1 = np.clip((cx - bw / 2.0 - pad_x) / ratio, 0, ow)
        y1 = np.clip((cy - bh / 2.0 - pad_y) / ratio, 0, oh)
        x2 = np.clip((cx + bw / 2.0 - pad_x) / ratio, 0, ow)
        y2 = np.clip((cy + bh / 2.0 - pad_y) / ratio, 0, oh)

        dets = [
            Detection(int(k), float(c), float(a), float(b), float(d), float(e))
            for k, c, a, b, d, e in zip(cls_ids[mask], confs[mask], x1, y1, x2, y2)
        ]
        return _nms(dets, 0.5)

    return _detect


def _make_pt_detector(pt_path: Path, imgsz: int = 416, conf: float = 0.25):
    model = YOLO(str(pt_path))

    def _detect(bgr: np.ndarray) -> list[Detection]:
        preds = model.predict(source=bgr, imgsz=imgsz, conf=conf, iou=0.5, verbose=False)
        dets: list[Detection] = []
        if preds and preds[0].boxes is not None:
            b = preds[0].boxes
            for (x1, y1, x2, y2), c, k in zip(
                b.xyxy.cpu().numpy(), b.conf.cpu().numpy(), b.cls.cpu().numpy()
            ):
                dets.append(Detection(int(k), float(c), float(x1), float(y1), float(x2), float(y2)))
        return dets

    return _detect


def place_on_canvas(img: np.ndarray, width: int, height: int, pos: str) -> np.ndarray:
    """Place a screenshot onto a dark desktop canvas at center, top-left, or bottom-right."""
    ih, iw = img.shape[:2]
    # Fit if screenshot is larger than target canvas
    if iw > width or ih > height:
        s = min(width / iw, height / ih)
        img = cv2.resize(img, (int(round(iw * s)), int(round(ih * s))), interpolation=cv2.INTER_AREA)
        ih, iw = img.shape[:2]
    canvas = np.full((height, width, 3), (24, 24, 28), dtype=np.uint8)
    if pos == "center":
        x0 = (width - iw) // 2
        y0 = (height - ih) // 2
    elif pos == "top-left":
        x0, y0 = 0, 0
    elif pos == "bottom-right":
        x0 = width - iw
        y0 = height - ih
    else:
        raise ValueError(f"Unknown placement: {pos}")
    canvas[y0 : y0 + ih, x0 : x0 + iw] = img
    return canvas


SCENARIOS: list[tuple[str, tuple[int, int] | None, str]] = [
    ("original", None, "center"),
    ("1080p_center", (1920, 1080), "center"),
    ("1080p_top_left", (1920, 1080), "top-left"),
    ("1080p_bottom_right", (1920, 1080), "bottom-right"),
    ("1440p_center", (2560, 1440), "center"),
    ("1440p_top_left", (2560, 1440), "top-left"),
]


def run_benchmark(backend: str = "onnx", imgsz: int = 416, conf: float = 0.25) -> dict:
    gt_path = REAL_SCREENSHOTS_DIR / "ground_truth.json"
    gt = json.loads(gt_path.read_text(encoding="utf-8"))

    if backend == "onnx":
        detect_fn = _make_onnx_detector(PUBLIC_MODELS_DIR / "chess_yolo.onnx", imgsz=imgsz, conf=conf)
    else:
        detect_fn = _make_pt_detector(RUNS_DIR / "chess_yolo11n" / "weights" / "best.pt", imgsz=imgsz, conf=conf)

    report: dict = {"backend": backend, "scenarios": {}}
    print(f"\n=== MARGIN & RESOLUTION BENCHMARK ({backend.upper()}) ===")
    header = f"{'Scenario':20s} | {'1-Pass Exact':12s} | {'2-Pass Exact':12s} | {'1-Pass Sq%':10s} | {'2-Pass Sq%':10s} | Per-Image (2-pass)"
    print(header)
    print("-" * len(header))

    for scen_name, size, pos in SCENARIOS:
        exact_1, exact_2 = 0, 0
        sq_1, sq_2, sq_tot = 0, 0, 0
        per_img = []
        for fname, gt_fen in sorted(gt.items()):
            img = cv2.imread(str(REAL_SCREENSHOTS_DIR / fname))
            if img is None:
                continue
            test_img = img if size is None else place_on_canvas(img, size[0], size[1], pos)
            r1 = detect_board_two_pass(test_img, detect_fn, conf_thresh=conf, two_pass=False)
            r2 = detect_board_two_pass(test_img, detect_fn, conf_thresh=conf, two_pass=True)
            m1, t1 = square_accuracy(r1.placement, gt_fen)
            m2, t2 = square_accuracy(r2.placement, gt_fen)
            exact_1 += int(m1 == t1)
            exact_2 += int(m2 == t2)
            sq_1 += m1
            sq_2 += m2
            sq_tot += t2
            per_img.append(f"{fname.replace('lichess_', '').replace('.png', '')}:{m2}/64")

        n = len(gt)
        report["scenarios"][scen_name] = {
            "boards": n,
            "one_pass_exact": exact_1,
            "two_pass_exact": exact_2,
            "one_pass_sq_acc": round(sq_1 / max(1, sq_tot), 4),
            "two_pass_sq_acc": round(sq_2 / max(1, sq_tot), 4),
            "per_image_two_pass": per_img,
        }
        print(
            f"{scen_name:20s} | {exact_1}/{n} ({exact_1/n*100:5.1f}%) | "
            f"{exact_2}/{n} ({exact_2/n*100:5.1f}%) | "
            f"{sq_1/sq_tot*100:9.2f}% | {sq_2/sq_tot*100:9.2f}% | {', '.join(per_img)}"
        )

    return report


def run_unseen_eval(
    unseen_dir: Path,
    backend: str = "onnx",
    imgsz: int = 416,
    conf: float = 0.25,
) -> dict:
    gt_path = unseen_dir / "ground_truth.json"
    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    if backend == "onnx":
        detect_fn = _make_onnx_detector(PUBLIC_MODELS_DIR / "chess_yolo.onnx", imgsz=imgsz, conf=conf)
    else:
        detect_fn = _make_pt_detector(RUNS_DIR / "chess_yolo11n" / "weights" / "best.pt", imgsz=imgsz, conf=conf)

    exact = 0
    sq_ok = 0
    sq_tot = 0
    print(f"\n=== UNSEEN REAL SCREENSHOTS BENCHMARK ({backend.upper()}, {unseen_dir.name}) ===")
    print(f"{'File':30s} | {'Sq':6s} | {'Exact':5s} | {'Flip':5s} | {'Method':20s}")
    print("-" * 76)
    for fname, gt_fen in gt.items():
        img = cv2.imread(str(unseen_dir / fname))
        if img is None:
            continue
        res = detect_board_two_pass(img, detect_fn, flipped=None, conf_thresh=conf, two_pass=True)
        m, t = square_accuracy(res.placement, gt_fen)
        ok = m == t
        exact += int(ok)
        sq_ok += m
        sq_tot += t
        print(f"{fname:30s} | {m:2d}/{t} | {'YES' if ok else 'NO':5s} | {str(res.flipped):5s} | {res.grid_method:20s}")
    print("-" * 76)
    print(f"TOTAL: Exact={exact}/{len(gt)} ({exact/len(gt)*100:.1f}%) | Square={sq_ok}/{sq_tot} ({sq_ok/sq_tot*100:.2f}%)")
    return {"exact": exact, "total": len(gt), "sq_ok": sq_ok, "sq_tot": sq_tot}


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark 1-pass vs 2-pass across resolutions and placements.")
    parser.add_argument("--backend", choices=["onnx", "pt"], default="onnx")
    parser.add_argument("--imgsz", type=int, default=416)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--unseen", action="store_true", help="Evaluate held-out real_screenshots_unseen/ set")
    args = parser.parse_args()
    if args.unseen:
        run_unseen_eval(REAL_SCREENSHOTS_DIR.parent / "real_screenshots_unseen", backend=args.backend, imgsz=args.imgsz, conf=args.conf)
    else:
        run_benchmark(backend=args.backend, imgsz=args.imgsz, conf=args.conf)


if __name__ == "__main__":
    main()
