# Chess Board Piece Detection (YOLO11n + OpenCV)

End-to-end computer vision pipeline that fine-tunes a **YOLO11n** object detector on synthetic chess board images generated from real public PGN games, reconstructs **FEN** positions with **two-pass crop-and-redetect** + OpenCV 2D grid localization, evaluates **mAP** and **FEN accuracy**, and exports to **ONNX** for client-side inference inside `chuss.com`.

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
        ├──▶ evaluate.py    → mAP@0.5, mAP@0.5:0.95, Precision, Recall, Exact FEN %, Square %
        │                     (in-domain vs unseen-theme split + real_screenshots/)
        ├──▶ predict.py     → CLI screenshot → 2-pass FEN + castling + debug overlay
        └──▶ export_onnx.py → public/models/chess_yolo.onnx (runs in browser via onnxruntime-web)
```

---

## Evaluation Results

### 1. Held-Out Test Set (`n = 160` unseen games, `3,734` pieces, zero position overlap)
Half of the test split uses **unseen piece themes** (`kosal`, `tatiana`) and **unseen board palettes** (`tournament_green`, `sandstone`).

| Metric | Result |
| --- | --- |
| **mAP@0.5** | **`1.0000`** (`0.9996+` across all 12 piece classes) |
| **mAP@0.5:0.95** | **`0.9779`** |
| **Precision / Recall** | **`0.9954` / `0.9952`** |
| **CPU Inference (PyTorch, `imgsz=416`)** | **`13.0 ms / image`** |
| **Browser Inference (`onnxruntime-web` WASM)** | **`~155 ms / pass`** |

### 2. Ablation: Single-Pass vs Two-Pass Crop-and-Redetect
Letterboxing a wide desktop screenshot (with sidebars/margins) directly to `416×416` shrinks pieces and drops recall. Adding a second YOLO pass on the localized board crop restores full `416×416` resolution on the 8×8 grid:

| Benchmark | Single-Pass Exact FEN | Two-Pass Exact FEN | Single-Pass Square Acc | Two-Pass Square Acc |
| --- | --- | --- | --- | --- |
| Synthetic Test — Overall (`n=160`) | 95.6% (153/160) | **99.4% (159/160)** | 99.93% | **99.99%** |
| Synthetic Test — In-Domain (`n=80`) | 97.5% (78/80) | **98.8% (79/80)** | 99.96% | **99.98%** |
| Synthetic Test — Unseen Themes (`n=80`) | 93.8% (75/80) | **100.0% (80/80)** | 99.90% | **100.00%** |
| Real Lichess Full-Page Screenshots (`n=3`) | 100.0% (3/3) | **100.0% (3/3)** | 100.00% | **100.00%** |
| Real Lichess + 1920×1080 Dark Margin (`n=3`) | **0.0% (0/3)** | **100.0% (3/3)** | 61.98% | **100.00%** |

Per-screenshot breakdown on wide-margined (1920×1080) real Lichess screenshots:

| Screenshot | Original (1-pass) | 1920×1080 Margin (1-pass) | 1920×1080 Margin (2-pass) |
| --- | --- | --- | --- |
| `lichess_opening.png` | 64/64 | 33/64 | **64/64** |
| `lichess_middlegame.png` | 64/64 | 34/64 | **64/64** |
| `lichess_endgame.png` | 64/64 | 52/64 | **64/64** |

> Want to expand the real-world benchmark? Drop additional Chess.com or mobile screenshots into `vision/real_screenshots/` with their ground-truth placements in `ground_truth.json` and re-run `evaluate.py`.

---

## Quickstart

```bash
cd vision

# 1. Create venv & install deps (uv + Python 3.12)
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python torch torchvision --index-url https://download.pytorch.org/whl/cpu
uv pip install --python .venv/bin/python ultralytics opencv-python-headless python-chess pillow numpy onnx onnxruntime

# 2. Download & rasterize 10 open-source chess piece themes (requires rsvg-convert)
.venv/bin/python fetch_assets.py

# 3. Generate synthetic YOLO dataset from ../test_pgns
.venv/bin/python generate_dataset.py --train 800 --val 160 --test 160 --img-size 416

# 4. Fine-tune YOLO11n (supports --resume)
.venv/bin/python train.py --model yolo11n.pt --epochs 20 --imgsz 416 --batch 16

# 5. Evaluate mAP + 2-pass FEN accuracy (pass --single-pass for 1-pass ablation)
.venv/bin/python evaluate.py --split test

# 6. Export ONNX to ../public/models/chess_yolo.onnx for chuss.com
.venv/bin/python export_onnx.py --imgsz 416
```

## Single-Image Prediction

```bash
.venv/bin/python predict.py path/to/screenshot.png --auto-orient --save out_overlay.jpg
```

---

## Design Notes

- **Zero leakage:** Entire games are assigned to `train`, `val`, or `test`, and sampled positions are deduplicated by piece-placement FEN.
- **Two-pass crop-and-redetect:** If Pass 1 finds a board covering `< 78%` of either image dimension, the board region (with 3% padding) is cropped and fed to Pass 2 at full `416×416` resolution.
- **OpenCV 2D Grid Localization (`board_to_fen.py`):** Jointly searches square step size across Sobel projections with outlier-robust high-confidence piece centering + strict per-row/column checkerboard border alternation, rejecting navbar/UI false positives via a `>= 0.35` board-overlap filter.
- **Castling & Position Validation:** Infers initial castling rights (`KQkq`) from kings/rooks on home squares (toggleable in the UI), validates king counts / rank-1/8 pawns / opponent-already-in-check before sending FENs to Stockfish, and guards async Stockfish evaluations with monotonic request IDs to prevent stale results.
- **12 Canonical Classes:** `wP, wN, wB, wR, wQ, wK, bP, bN, bB, bR, bQ, bK`.

---

## Licensing & Third-Party Assets

- **YOLO11n & Trained Weights (`public/models/chess_yolo.onnx`):** Trained with [Ultralytics](https://github.com/ultralytics/ultralytics), which is licensed under **AGPL-3.0** (their terms apply to models trained with Ultralytics unless a separate commercial license is obtained). If you distribute this repository or deployed weights publicly, ensure your root repository license is AGPL-3.0 compatible (or swap the detector backbone to an Apache-2.0 / MIT model such as RT-DETR or YOLOX).
- **Synthetic Training Piece Themes (`fetch_assets.py`):** Fetched dynamically at dataset-generation time from [lichess-org/lila](https://github.com/lichess-org/lila/tree/master/public/piece) and **not** committed to this repo. Individual themes carry their respective open-source licenses (e.g. `cburnett` CC BY-SA 3.0 / GPLv2+, `merida`/`alpha`/`leipzig` GPLv2+ / free-use — see `lila`'s `COPYING.md`).
