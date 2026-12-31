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
| **CPU Inference (PyTorch, `imgsz=416`)** | **`13.3 ms / image`** |
| **Browser Latency (`1920×1080` wide, 2-pass, Web Worker)** | **`396 ms` warm** (`254 ms` ONNX model + `142 ms` integral-image grid search & preprocessing, down from `1,761 ms` before optimization; zero UI freeze) |

### 2. Ablation: Single-Pass vs Two-Pass Crop-and-Redetect
Letterboxing a wide desktop screenshot (1080p / 1440p with sidebars or margins) directly to `416×416` shrinks pieces and drops recall. Localizing the board via **multi-scale 2D checkerboard search** (up to 640px working width, combining top-K Sobel edge peaks with per-row/column checkerboard border verification) and running a second YOLO pass on the tightly cropped board restores full `416×416` resolution on the 8×8 grid.

#### Held-out Synthetic Test (`evaluate.py --split test` — both columns verified on current localizer)
| Split | Single-Pass Exact FEN | Two-Pass Exact FEN | Single-Pass Square Acc | Two-Pass Square Acc |
| --- | --- | --- | --- | --- |
| Overall (`n=160`) | 96.2% (154/160) | **99.4% (159/160)** | 99.94% | **99.99%** |
| In-Domain (`n=80`) | 97.5% (78/80) | **98.8% (79/80)** | 99.96% | **99.98%** |
| Unseen Themes (`n=80`) | 95.0% (76/80) | **100.0% (80/80)** | 99.92% | **100.00%** |

#### Unseen Real-World Screenshots — Zero Tuning (`benchmark_margins.py --unseen --backend onnx`)
Strictly separate from the 3 Lichess dev screenshots (`real_screenshots/`). Captured across **Chess.com** (`neo` piece set — never seen in training), **Lichess desktop** (normal & flipped, endgames, promotion, check), **Lichess mobile (`390×844`)**, and **`chuss.com`** (light/dark, flipped, best-move arrows), evaluated in a single shot without tuning:

| Platform / Subset | Count | Exact FEN | Square Acc |
| --- | --- | --- | --- |
| **Chess.com Desktop** (`1280×800`, unseen `neo` pieces) | 3 | **3/3 (100.0%)** | 192/192 (100.00%) |
| **Lichess Desktop** (`1280×800`, incl. 2 flipped + endgames) | 6 | **6/6 (100.0%)** | 384/384 (100.00%) |
| **Lichess Mobile** (`390×844`, incl. flipped + endgame) | 3 | **3/3 (100.0%)** | 192/192 (100.00%) |
| **`chuss.com`** (light + dark, flipped, move arrows) | 2 | **2/2 (100.0%)** | 128/128 (100.00%) |
| **Total Unseen Real Set** | **14** | **14/14 (100.0%)** | **896/896 (100.00%)** |

#### Margin & Resolution Stress Test on Dev Set (`benchmark_margins.py --backend onnx`)
Reproduce directly with `.venv/bin/python benchmark_margins.py --backend onnx` (uses the 3 dev screenshots in `real_screenshots/`):

| Scenario | 1-Pass Exact | **2-Pass Exact** | 1-Pass Sq% | **2-Pass Sq%** | Per-Image (2-pass) |
| --- | --- | --- | --- | --- | --- |
| `original` | 3/3 (100.0%) | **3/3 (100.0%)** | 100.00% | **100.00%** | `opening:64/64, middlegame:64/64, endgame:64/64` |
| `1080p_center` (1920×1080) | 0/3 (0.0%) | **3/3 (100.0%)** | 60.42% | **100.00%** | `opening:64/64, middlegame:64/64, endgame:64/64` |
| `1080p_top_left` (1920×1080) | 0/3 (0.0%) | **3/3 (100.0%)** | 64.06% | **100.00%** | `opening:64/64, middlegame:64/64, endgame:64/64` |
| `1080p_bottom_right` (1920×1080) | 0/3 (0.0%) | **3/3 (100.0%)** | 64.06% | **100.00%** | `opening:64/64, middlegame:64/64, endgame:64/64` |
| `1440p_center` (2560×1440) | 0/3 (0.0%) | **3/3 (100.0%)** | 60.42% | **100.00%** | `opening:64/64, middlegame:64/64, endgame:64/64` |
| `1440p_top_left` (2560×1440) | 0/3 (0.0%) | **3/3 (100.0%)** | 59.90% | **100.00%** | `opening:64/64, middlegame:64/64, endgame:64/64` |

> Want to expand the real-world benchmark? Drop additional Chess.com or mobile screenshots into `vision/real_screenshots/` with their ground-truth placements in `ground_truth.json` and re-run `evaluate.py` and `benchmark_margins.py`.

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

- **Repository License ([LICENSE](../LICENSE)):** Licensed under **GNU AGPL-3.0** to match [Ultralytics](https://github.com/ultralytics/ultralytics) YOLO11 and its trained weights (`public/models/chess_yolo.onnx`). If you later want a permissive MIT/Apache-2.0 license for the repository, swap the detector backbone to an Apache-2.0 / MIT model such as RT-DETR or YOLOX.
- **Synthetic Training Piece Themes (`fetch_assets.py`):** Fetched dynamically at dataset-generation time from [lichess-org/lila](https://github.com/lichess-org/lila/tree/master/public/piece) and **not** committed to this repo. Individual themes carry their respective open-source licenses (e.g. `cburnett` CC BY-SA 3.0 / GPLv2+, `merida`/`alpha`/`leipzig` GPLv2+ / free-use — see `lila`'s `COPYING.md`).
