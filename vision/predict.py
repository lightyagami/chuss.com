"""Run single-image chess screenshot -> FEN prediction using the trained YOLO model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
from ultralytics import YOLO

from board_to_fen import Detection, detect_board_two_pass, draw_debug_overlay
from constants import RUNS_DIR


def predict_image(
    image_path: Path,
    weights: Path = RUNS_DIR / "chess_yolo11n" / "weights" / "best.pt",
    imgsz: int = 416,
    conf: float = 0.25,
    flipped: bool | None = None,
    two_pass: bool = True,
    save_overlay: Path | None = None,
) -> dict:
    img = cv2.imread(str(image_path))
    if img is None:
        raise FileNotFoundError(f"Could not read image: {image_path}")

    model = YOLO(str(weights))

    def _detect(bgr):
        preds = model.predict(source=bgr, imgsz=imgsz, conf=conf, iou=0.5, verbose=False)
        dets: list[Detection] = []
        if preds and preds[0].boxes is not None:
            boxes = preds[0].boxes
            for (x1, y1, x2, y2), c, k in zip(
                boxes.xyxy.cpu().numpy(),
                boxes.conf.cpu().numpy(),
                boxes.cls.cpu().numpy(),
            ):
                dets.append(Detection(int(k), float(c), float(x1), float(y1), float(x2), float(y2)))
        return dets

    result = detect_board_two_pass(
        img,
        detect_fn=_detect,
        flipped=flipped,
        conf_thresh=conf,
        two_pass=two_pass,
    )
    if save_overlay is not None:
        vis = draw_debug_overlay(img, result)
        save_overlay.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(save_overlay), vis)

    return {
        "image": str(image_path),
        "fen": result.fen,
        "placement": result.placement,
        "flipped": result.flipped,
        "grid_method": result.grid_method,
        "grid_score": round(result.grid_score, 3),
        "num_detections": len(result.detections),
        "warnings": result.warnings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Predict FEN from a chess board screenshot.")
    parser.add_argument("image", type=Path, help="Path to input screenshot")
    parser.add_argument("--weights", type=Path, default=RUNS_DIR / "chess_yolo11n" / "weights" / "best.pt")
    parser.add_argument("--imgsz", type=int, default=416)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--flipped", action="store_true", help="Force Black-on-bottom orientation")
    parser.add_argument("--auto-orient", action="store_true", help="Auto-detect board orientation")
    parser.add_argument("--single-pass", action="store_true", help="Disable two-pass crop-and-redetect")
    parser.add_argument("--save", type=Path, default=None, help="Save annotated overlay image")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    args = parser.parse_args()

    flipped = None if args.auto_orient else (True if args.flipped else False)
    out = predict_image(
        image_path=args.image,
        weights=args.weights,
        imgsz=args.imgsz,
        conf=args.conf,
        flipped=flipped,
        two_pass=not args.single_pass,
        save_overlay=args.save,
    )
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"FEN: {out['fen']}")
        print(f"Detected: {out['num_detections']} pieces | Grid: {out['grid_method']} ({out['grid_score']})")
        if out["warnings"]:
            for w in out["warnings"]:
                print(f"[warn] {w}")
        if args.save:
            print(f"Overlay saved to {args.save}")


if __name__ == "__main__":
    main()
