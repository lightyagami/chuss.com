"""Export trained YOLO chess detector to ONNX for in-browser inference in chuss.com."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from ultralytics import YOLO

from constants import CLASS_NAMES, PUBLIC_MODELS_DIR, RUNS_DIR


def export_to_onnx(
    weights: Path = RUNS_DIR / "chess_yolo11n" / "weights" / "best.pt",
    imgsz: int = 416,
    out_dir: Path = PUBLIC_MODELS_DIR,
    half: bool = False,
) -> Path:
    if not weights.exists():
        raise FileNotFoundError(f"Weights not found: {weights}")

    model = YOLO(str(weights))
    exported = Path(
        model.export(
            format="onnx",
            imgsz=imgsz,
            opset=17,
            simplify=False,
            dynamic=False,
            half=half,
        )
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "chess_yolo.onnx"
    shutil.copy2(exported, target)

    meta = {
        "model": target.name,
        "imgsz": imgsz,
        "classes": CLASS_NAMES,
        "format": "yolov8/yolo11-onnx-cxcywh",
    }
    (out_dir / "chess_yolo_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    size_mb = target.stat().st_size / (1024 * 1024)
    print(f"[export] Copied ONNX model to {target} ({size_mb:.2f} MB)")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Export trained chess YOLO model to ONNX.")
    parser.add_argument("--weights", type=Path, default=RUNS_DIR / "chess_yolo11n" / "weights" / "best.pt")
    parser.add_argument("--imgsz", type=int, default=416)
    parser.add_argument("--out-dir", type=Path, default=PUBLIC_MODELS_DIR)
    parser.add_argument("--half", action="store_true")
    args = parser.parse_args()
    export_to_onnx(weights=args.weights, imgsz=args.imgsz, out_dir=args.out_dir, half=args.half)


if __name__ == "__main__":
    main()
