"""Fine-tune a YOLO object detector on the synthetic chess piece dataset."""

from __future__ import annotations

import argparse
from pathlib import Path

from ultralytics import YOLO

from constants import DATASET_DIR, RUNS_DIR


def train(
    model_name: str = "yolo11n.pt",
    data_yaml: Path = DATASET_DIR / "data.yaml",
    epochs: int = 25,
    imgsz: int = 416,
    batch: int = 16,
    device: str = "cpu",
    workers: int = 4,
    name: str = "chess_yolo11n",
    resume: bool = False,
) -> Path:
    if resume:
        last_pt = RUNS_DIR / name / "weights" / "last.pt"
        if not last_pt.exists():
            raise FileNotFoundError(f"Checkpoint to resume not found: {last_pt}")
        print(f"[train] Resuming from checkpoint: {last_pt}")
        model = YOLO(str(last_pt))
        results = model.train(resume=True)
        best_pt = Path(results.save_dir) / "weights" / "best.pt"
        print(f"[train] Training complete! Best checkpoint: {best_pt}")
        return best_pt

    if not data_yaml.exists():
        raise FileNotFoundError(f"Dataset YAML not found: {data_yaml}. Run generate_dataset.py first.")

    print(f"[train] Loading base weights: {model_name}")
    model = YOLO(model_name)

    results = model.train(
        data=str(data_yaml.resolve()),
        epochs=epochs,
        imgsz=imgsz,
        batch=batch,
        device=device,
        workers=workers,
        project=str(RUNS_DIR.resolve()),
        name=name,
        exist_ok=True,
        pretrained=True,
        # Avoid horizontal flip? Actually horizontal flip changes piece color/left-right!
        # Wait: standard chess pieces are mostly symmetric, EXCEPT bishops/knights/kings/queens
        # which face a direction. Keep fliplr small (0.2) and flipud=0.0 (pieces never stand upside down).
        fliplr=0.0,
        flipud=0.0,
        degrees=2.0,
        scale=0.18,
        translate=0.08,
        hsv_h=0.015,
        hsv_s=0.35,
        hsv_v=0.25,
        mosaic=0.0,  # Disable mosaic so 8x8 board geometry stays realistic!
        mixup=0.0,
        close_mosaic=0,
        plots=True,
        verbose=True,
    )

    best_pt = Path(results.save_dir) / "weights" / "best.pt"
    print(f"[train] Training complete! Best checkpoint: {best_pt}")
    return best_pt


def main() -> None:
    parser = argparse.ArgumentParser(description="Fine-tune YOLO for chess piece detection.")
    parser.add_argument("--model", type=str, default="yolo11n.pt", help="Base YOLO checkpoint")
    parser.add_argument("--data", type=Path, default=DATASET_DIR / "data.yaml")
    parser.add_argument("--epochs", type=int, default=25)
    parser.add_argument("--imgsz", type=int, default=416)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--device", type=str, default="cpu")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--name", type=str, default="chess_yolo11n")
    parser.add_argument("--resume", action="store_true", help="Resume from last.pt checkpoint")
    args = parser.parse_args()

    train(
        model_name=args.model,
        data_yaml=args.data,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        workers=args.workers,
        name=args.name,
        resume=args.resume,
    )


if __name__ == "__main__":
    main()
