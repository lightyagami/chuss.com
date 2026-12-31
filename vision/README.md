# Chess Board Piece Detection (YOLO11n + OpenCV)

End-to-end computer vision pipeline that fine-tunes a **YOLO11n** object detector on synthetic chess board images generated from real public PGN games, reconstructs **FEN** positions with OpenCV board localization, evaluates **mAP** and **FEN accuracy**, and exports to **ONNX** for client-side inference inside `chuss.com`.

## Pipeline Architecture

```text
test_pgns/*.pgn (11,352+ real games)
        │
        ▼  generate_dataset.py (strict game-level split, zero position leakage)
Synthetic Chess Dataset (10 piece themes × 14 board palettes + UI margins/JPEG/blur/highlights)
        │
        ▼  train.py (Ultralytics YOLO11n fine-tuning, 12 piece classes, mosaic=0, flipud=0)
runs/chess_yolo11n/weights/best.pt
        │
        ├──▶ evaluate.py   → mAP@0.5, mAP@0.5:0.95, Precision, Recall, Exact FEN %, Square %
        │                    (includes in-domain vs unseen-theme test split + real_screenshots/)
        ├──▶ predict.py    → CLI screenshot → FEN + annotated debug overlay
        └──▶ export_onnx.py → public/models/chess_yolo.onnx (runs in browser via onnxruntime-web)
```

## Quickstart

```bash
cd vision

# 1. Create venv & install deps (already set up with uv + Python 3.12)
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python torch torchvision --index-url https://download.pytorch.org/whl/cpu
uv pip install --python .venv/bin/python ultralytics opencv-python-headless python-chess pillow numpy onnx onnxruntime

# 2. Download & rasterize 10 open-source chess piece themes (requires rsvg-convert)
.venv/bin/python fetch_assets.py

# 3. Generate synthetic YOLO dataset from ../test_pgns
.venv/bin/python generate_dataset.py --train 800 --val 160 --test 160 --img-size 416

# 4. Fine-tune YOLO11n
.venv/bin/python train.py --model yolo11n.pt --epochs 20 --imgsz 416 --batch 16

# 5. Evaluate mAP + end-to-end FEN accuracy (and any real screenshots in real_screenshots/)
.venv/bin/python evaluate.py --split test

# 6. Export ONNX to ../public/models/chess_yolo.onnx for chuss.com
.venv/bin/python export_onnx.py --imgsz 416
```

## Single-Image Prediction

```bash
.venv/bin/python predict.py path/to/screenshot.png --auto-orient --save out_overlay.jpg
```

## Real Screenshots Evaluation

Drop real Chess.com / Lichess / mobile screenshots into `vision/real_screenshots/` (see `real_screenshots/README.md` for optional `ground_truth.json` format), then re-run `evaluate.py`.

## Design Notes

- **Zero leakage:** Entire games are assigned to `train`, `val`, or `test`, and sampled positions are deduplicated by piece-placement FEN.
- **Cross-theme generalization:** 2 piece themes (`kosal`, `tatiana`) and 2 board palettes (`tournament_green`, `sandstone`) are strictly held out for half of the `test` split.
- **Why `mosaic=0` and `flipud=0`:** Chess boards have strict 8×8 geometry and upright pieces; disabling mosaic/vertical flip preserves realistic aspect ratios and piece orientations.
- **OpenCV Board Localization (`board_to_fen.py`):** Sobel gradient projections score periodic 9-line grids to locate the 8×8 board even inside screenshots with browser UI margins, with a piece-cluster fallback for low-contrast themes.
- **12 Canonical Classes:** `wP, wN, wB, wR, wQ, wK, bP, bN, bB, bR, bQ, bK` (synced across Python and `src/services/boardVisionService.ts`).
