"""Evaluate fine-tuned YOLO weights on held-out test images (mAP + FEN accuracy).

Computes:
1. Standard Ultralytics detection metrics: mAP@0.5, mAP@0.5:0.95, Precision, Recall, per-class AP.
2. End-to-end chess board reconstruction metrics:
   - Exact FEN match rate (all 64 squares correct)
   - Per-square accuracy (%)
   - Breakdown by in-domain vs unseen piece/board themes
   - Optional evaluation on user-provided real screenshots in vision/real_screenshots/
     (with optional ground-truth labels in vision/real_screenshots/ground_truth.json).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
from ultralytics import YOLO

from board_to_fen import Detection, detect_board_two_pass, draw_debug_overlay, square_accuracy
from constants import (
    CLASS_NAMES,
    DATASET_DIR,
    EVAL_OUTPUTS_DIR,
    REAL_SCREENSHOTS_DIR,
    RUNS_DIR,
)


def _run_yolo_detections(model: YOLO, image_bgr, imgsz: int, conf: float) -> list[Detection]:
    preds = model.predict(source=image_bgr, imgsz=imgsz, conf=conf, iou=0.5, verbose=False)
    dets: list[Detection] = []
    if preds and preds[0].boxes is not None:
        boxes = preds[0].boxes
        xyxy = boxes.xyxy.cpu().numpy()
        confs = boxes.conf.cpu().numpy()
        clss = boxes.cls.cpu().numpy()
        for (x1, y1, x2, y2), c, k in zip(xyxy, confs, clss):
            dets.append(Detection(cls_id=int(k), conf=float(c), x1=float(x1), y1=float(y1), x2=float(x2), y2=float(y2)))
    return dets


def evaluate(
    weights: Path,
    data_yaml: Path = DATASET_DIR / "data.yaml",
    imgsz: int = 416,
    conf: float = 0.25,
    split: str = "test",
    save_vis: int = 12,
    two_pass: bool = True,
) -> dict:
    if not weights.exists():
        raise FileNotFoundError(f"Weights not found: {weights}")

    EVAL_OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    model = YOLO(str(weights))

    print(f"[eval] Running YOLO detection validation on split='{split}'...")
    val_metrics = model.val(
        data=str(data_yaml.resolve()),
        split=split,
        imgsz=imgsz,
        conf=0.001,
        iou=0.6,
        plots=True,
        project=str(EVAL_OUTPUTS_DIR.resolve()),
        name=f"val_{split}",
        exist_ok=True,
        verbose=False,
    )

    per_class_map50 = {}
    if hasattr(val_metrics.box, "ap50") and val_metrics.box.ap50 is not None:
        for i, ap in enumerate(val_metrics.box.ap50):
            if i < len(CLASS_NAMES):
                per_class_map50[CLASS_NAMES[i]] = round(float(ap), 4)

    summary: dict = {
        "weights": str(weights),
        "split": split,
        "imgsz": imgsz,
        "detection": {
            "mAP50": round(float(val_metrics.box.map50), 4),
            "mAP50_95": round(float(val_metrics.box.map), 4),
            "precision": round(float(val_metrics.box.mp), 4),
            "recall": round(float(val_metrics.box.mr), 4),
            "per_class_AP50": per_class_map50,
        },
        "fen_reconstruction": {},
    }

    # End-to-end FEN reconstruction accuracy using metadata JSONL
    meta_path = DATASET_DIR / "meta" / f"{split}.jsonl"
    if meta_path.exists():
        records = [json.loads(line) for line in meta_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        vis_dir = EVAL_OUTPUTS_DIR / f"overlays_{split}"
        vis_dir.mkdir(parents=True, exist_ok=True)

        stats: dict[str, dict[str, int]] = {
            "overall": {"boards": 0, "exact": 0, "sq_ok": 0, "sq_total": 0},
            "in_domain": {"boards": 0, "exact": 0, "sq_ok": 0, "sq_total": 0},
            "unseen_theme": {"boards": 0, "exact": 0, "sq_ok": 0, "sq_total": 0},
        }
        grid_methods: dict[str, int] = {}

        for idx, rec in enumerate(records):
            img_path = Path(rec["image"])
            img = cv2.imread(str(img_path))
            if img is None:
                continue
            board_res = detect_board_two_pass(
                img,
                detect_fn=lambda bgr: _run_yolo_detections(model, bgr, imgsz=imgsz, conf=conf),
                flipped=rec.get("flipped"),
                conf_thresh=conf,
                two_pass=two_pass,
            )
            gt_placement = rec["placement"]
            matched, total = square_accuracy(board_res.placement, gt_placement)
            exact = int(matched == total)
            domain = rec.get("domain", "in_domain")

            grid_methods[board_res.grid_method] = grid_methods.get(board_res.grid_method, 0) + 1
            for bucket_name in ("overall", domain):
                if bucket_name not in stats:
                    stats[bucket_name] = {"boards": 0, "exact": 0, "sq_ok": 0, "sq_total": 0}
                stats[bucket_name]["boards"] += 1
                stats[bucket_name]["exact"] += exact
                stats[bucket_name]["sq_ok"] += matched
                stats[bucket_name]["sq_total"] += total

            # Save sample overlays (prioritize failures after a few successes)
            if idx < save_vis or (not exact and len(list(vis_dir.glob("*.jpg"))) < save_vis + 8):
                overlay = draw_debug_overlay(img, board_res, gt_placement=gt_placement)
                status = "ok" if exact else "miss"
                cv2.imwrite(str(vis_dir / f"{idx:03d}_{domain}_{status}.jpg"), overlay)

        for key, s in stats.items():
            if s["boards"] > 0:
                summary["fen_reconstruction"][key] = {
                    "boards": s["boards"],
                    "exact_fen_acc": round(s["exact"] / s["boards"], 4),
                    "square_acc": round(s["sq_ok"] / max(1, s["sq_total"]), 4),
                }
        summary["fen_reconstruction"]["grid_methods"] = grid_methods

    # Optional real screenshots evaluation
    if REAL_SCREENSHOTS_DIR.is_dir():
        real_imgs = sorted(
            p for p in REAL_SCREENSHOTS_DIR.iterdir()
            if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
        )
        if real_imgs:
            gt_file = REAL_SCREENSHOTS_DIR / "ground_truth.json"
            gt_map = json.loads(gt_file.read_text(encoding="utf-8")) if gt_file.exists() else {}
            real_vis_dir = EVAL_OUTPUTS_DIR / "overlays_real"
            real_vis_dir.mkdir(parents=True, exist_ok=True)
            real_results = []
            exact_cnt = 0
            gt_cnt = 0
            for rp in real_imgs:
                img = cv2.imread(str(rp))
                if img is None:
                    continue
                res = detect_board_two_pass(
                    img,
                    detect_fn=lambda bgr: _run_yolo_detections(model, bgr, imgsz=imgsz, conf=conf),
                    flipped=None,
                    conf_thresh=conf,
                    two_pass=two_pass,
                )
                gt_p = gt_map.get(rp.name)
                entry = {
                    "file": rp.name,
                    "pred_placement": res.placement,
                    "num_detections": len(res.detections),
                    "grid_method": res.grid_method,
                    "warnings": res.warnings,
                }
                if gt_p:
                    gt_placement_only = gt_p.split()[0]
                    m, t = square_accuracy(res.placement, gt_placement_only)
                    entry["gt_placement"] = gt_placement_only
                    entry["square_acc"] = round(m / t, 4)
                    gt_cnt += 1
                    exact_cnt += int(m == t)
                    overlay = draw_debug_overlay(img, res, gt_placement=gt_placement_only)
                else:
                    overlay = draw_debug_overlay(img, res)
                cv2.imwrite(str(real_vis_dir / f"{rp.stem}_pred.jpg"), overlay)
                real_results.append(entry)
            summary["real_screenshots"] = {
                "count": len(real_results),
                "labeled_count": gt_cnt,
                "exact_fen_acc": round(exact_cnt / gt_cnt, 4) if gt_cnt else None,
                "items": real_results,
            }

    out_json = EVAL_OUTPUTS_DIR / f"metrics_{split}.json"
    out_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("\n=== EVALUATION SUMMARY ===")
    det = summary["detection"]
    print(f"mAP@0.5:     {det['mAP50']:.4f}")
    print(f"mAP@0.5:0.95:{det['mAP50_95']:.4f}")
    print(f"Precision:   {det['precision']:.4f}")
    print(f"Recall:      {det['recall']:.4f}")
    for key, val in summary["fen_reconstruction"].items():
        if isinstance(val, dict) and "exact_fen_acc" in val:
            print(f"FEN [{key:12s}]: exact={val['exact_fen_acc']*100:.1f}%  sq={val['square_acc']*100:.2f}%  (n={val['boards']})")
    print(f"\nSaved full metrics to {out_json}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate fine-tuned chess YOLO model.")
    parser.add_argument("--weights", type=Path, default=RUNS_DIR / "chess_yolo11n" / "weights" / "best.pt")
    parser.add_argument("--data", type=Path, default=DATASET_DIR / "data.yaml")
    parser.add_argument("--imgsz", type=int, default=416)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--split", type=str, default="test", choices=["val", "test"])
    parser.add_argument("--save-vis", type=int, default=12)
    parser.add_argument("--single-pass", action="store_true", help="Disable two-pass crop-and-redetect")
    args = parser.parse_args()

    evaluate(
        weights=args.weights,
        data_yaml=args.data,
        imgsz=args.imgsz,
        conf=args.conf,
        split=args.split,
        save_vis=args.save_vis,
        two_pass=not args.single_pass,
    )


if __name__ == "__main__":
    main()
