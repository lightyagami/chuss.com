"""OpenCV board localization and YOLO detections -> FEN reconstruction.

Converts raw YOLO piece detections [(cls_id, conf, x1, y1, x2, y2), ...] on a
chess board image or screenshot into a FEN placement string.

Strategy:
1. Detect the square 8x8 chessboard region via OpenCV Sobel gradient
   profiles + autocorrelation/grid-line scoring (works on cropped boards AND
   screenshots with UI margins).
2. Fall back to clustering detected piece boxes when grid contrast is weak.
3. Map each piece center to its (row, col) cell, resolving collisions by
   highest confidence, and encode into standard FEN placement notation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import cv2
import numpy as np

from constants import CLASS_NAMES, CODE_TO_FEN_CHAR


@dataclass
class Detection:
    cls_id: int
    conf: float
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def code(self) -> str:
        return CLASS_NAMES[self.cls_id]

    @property
    def fen_char(self) -> str:
        return CODE_TO_FEN_CHAR[self.code]

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) / 2.0

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) / 2.0

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1


@dataclass
class BoardResult:
    placement: str
    fen: str
    board_box: tuple[float, float, float, float]  # (x1, y1, x2, y2)
    grid_method: str
    grid_score: float
    grid_chars: list[list[str | None]]
    grid_confs: list[list[float]]
    detections: list[Detection]
    flipped: bool
    warnings: list[str]


def _line_strength(profile: np.ndarray) -> np.ndarray:
    """Normalize a 1D gradient projection into [0, 1] with local peak pooling."""
    p = profile.astype(np.float64)
    p = np.maximum(0.0, p - np.percentile(p, 50))
    mx = p.max()
    if mx <= 1e-6:
        return np.zeros_like(p)
    p /= mx
    pooled = np.maximum.reduce([p, np.roll(p, -1), np.roll(p, 1)])
    pooled[0] = p[0]
    pooled[-1] = p[-1]
    return pooled


def _axis_candidates(
    pooled: np.ndarray,
    step: int,
    det_centers: np.ndarray | None = None,
    image_size: int = 0,
    scale: float = 1.0,
) -> tuple[int, float]:
    """Return best (start, score) for a fixed square step along one axis."""
    span = step * 8
    n = len(pooled)
    if span >= n:
        return 0, -1.0

    # Vectorize across all valid starting positions
    starts = np.arange(0, n - span, dtype=np.int32)
    # 7 inner boundaries + weighted outer 2 boundaries
    line_scores = np.zeros(len(starts), dtype=np.float64)
    for k in range(1, 8):
        line_scores += pooled[starts + k * step]
    line_scores += 0.65 * (pooled[starts] + pooled[starts + span])
    line_scores /= 8.3

    # Also penalize putting strong edge lines halfway between our grid lines (half-step shift)
    mid_scores = np.zeros(len(starts), dtype=np.float64)
    half = step // 2
    for k in range(8):
        mid_scores += pooled[starts + k * step + half]
    mid_scores /= 8.0
    score = line_scores - 0.35 * mid_scores

    if det_centers is not None and len(det_centers) > 0:
        # Score how well detected pieces fall inside [start, start + span] and near cell centers.
        # Outlier-robust: uses soft inlier fraction so 1-3 UI icons outside the board
        # (e.g., Lichess logo / navbar buttons) never pull the board box off the real grid.
        scaled_c = det_centers * scale
        rel = scaled_c[None, :] - starts[:, None]
        inside = (rel >= 0.0) & (rel <= span)
        frac_inside = inside.mean(axis=1)
        phase = np.abs(((rel / step) % 1.0) - 0.5)  # 0 = centered, 0.5 = on line
        centering = 1.0 - 2.0 * np.mean(np.where(inside, phase, 0.5), axis=1)
        score = score + 0.85 * centering + 1.10 * frac_inside

    best_idx = int(np.argmax(score))
    return int(starts[best_idx]), float(score[best_idx])


def _checkerboard_score(gray: np.ndarray, x0: int, y0: int, step: int) -> float:
    """Score alternating light/dark square intensity consistency inside an 8x8 candidate.

    Uses per-row and per-column minimum contrast so a shifted box that includes a
    solid background margin row/column is strongly penalized.
    """
    h, w = gray.shape[:2]
    if x0 < 0 or y0 < 0 or x0 + 8 * step > w or y0 + 8 * step > h or step < 6:
        return 0.0
    m = max(1, step // 4)
    grid = np.zeros((8, 8), dtype=np.float64)
    for r in range(8):
        for c in range(8):
            sy0 = y0 + r * step + m
            sy1 = y0 + (r + 1) * step - m
            sx0 = x0 + c * step + m
            sx1 = x0 + (c + 1) * step - m
            if sy1 > sy0 and sx1 > sx0:
                grid[r, c] = float(np.median(gray[sy0:sy1, sx0:sx1]))

    even_vals = grid[(np.arange(8)[:, None] + np.arange(8)[None, :]) % 2 == 0]
    odd_vals = grid[(np.arange(8)[:, None] + np.arange(8)[None, :]) % 2 == 1]
    global_diff = abs(float(np.median(even_vals)) - float(np.median(odd_vals)))

    # Signed alternation along every row and every column (strictly rejects background rows/cols!)
    sign = 1.0 if float(np.median(even_vals)) >= float(np.median(odd_vals)) else -1.0
    row_diffs = []
    col_diffs = []
    for i in range(8):
        re = grid[i, 0::2] if i % 2 == 0 else grid[i, 1::2]
        ro = grid[i, 1::2] if i % 2 == 0 else grid[i, 0::2]
        row_diffs.append(sign * (float(np.median(re)) - float(np.median(ro))))
        ce = grid[0::2, i] if i % 2 == 0 else grid[1::2, i]
        co = grid[1::2, i] if i % 2 == 0 else grid[0::2, i]
        col_diffs.append(sign * (float(np.median(ce)) - float(np.median(co))))

    min_edge_diff = min(row_diffs[0], row_diffs[-1], col_diffs[0], col_diffs[-1])
    min_all_diff = min(min(row_diffs), min(col_diffs))
    # Combine global contrast + strict border-row/col alternation check
    return float(
        0.35 * min(1.0, max(0.0, global_diff) / 40.0)
        + 0.45 * min(1.0, max(-1.0, min_edge_diff) / 25.0)
        + 0.20 * min(1.0, max(-1.0, min_all_diff) / 20.0)
    )


def detect_board_box(
    image_bgr: np.ndarray,
    detections: Sequence[Detection] | None = None,
) -> tuple[tuple[float, float, float, float], str, float]:
    """Locate the chessboard square (x1, y1, x2, y2) via joint 2D grid + piece alignment."""
    h, w = image_bgr.shape[:2]

    scale = min(1.0, 320.0 / max(h, w))
    small = cv2.resize(image_bgr, (int(round(w * scale)), int(round(h * scale)))) if scale < 1.0 else image_bgr
    sh, sw = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)

    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)).mean(axis=0)
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)).mean(axis=1)
    px = _line_strength(gx)
    py = _line_strength(gy)

    # Use high-confidence detections when available to ignore faint UI false positives
    hi_dets = [d for d in detections if d.conf >= 0.60] if detections else []
    grid_dets = hi_dets if len(hi_dets) >= 4 else (list(detections) if detections else [])
    det_xs = np.array([d.cx for d in grid_dets], dtype=np.float64) if grid_dets else None
    det_ys = np.array([d.y1 + d.height * 0.56 for d in grid_dets], dtype=np.float64) if grid_dets else None

    min_dim = min(sh, sw)
    min_step = max(12, int(min_dim * 0.045))
    max_step = max(min_step + 1, int(min_dim * 0.125))

    best_total = -1e9
    best_box = (0.0, 0.0, float(w), float(h))
    best_checker = 0.0

    # Jointly search square step size (enforces exact 1:1 grid spacing across X and Y!)
    # Check small +/- 1-square shifts around the peak against the strict 2D checkerboard border score.
    for step in range(min_step, max_step + 1):
        span = step * 8
        if span >= sw or span >= sh:
            if span == sw or span == sh:
                pass
            else:
                continue
        x0, sx = _axis_candidates(px, step, det_xs, w, scale)
        y0, sy = _axis_candidates(py, step, det_ys, h, scale)
        if sx < -1.0 or sy < -1.0:
            continue
        best_local = (-1e9, x0, y0, 0.0)
        for dx in (-step, 0, step):
            cx0 = x0 + dx
            if cx0 < 0 or cx0 + span > sw:
                continue
            for dy in (-step, 0, step):
                cy0 = y0 + dy
                if cy0 < 0 or cy0 + span > sh:
                    continue
                inlier_bonus = 0.0
                if det_xs is not None and len(det_xs) > 0:
                    in_x = (det_xs * scale >= cx0 - 4.0) & (det_xs * scale <= cx0 + span + 4.0)
                    in_y = (det_ys * scale >= cy0 - 4.0) & (det_ys * scale <= cy0 + span + 4.0)
                    inlier_frac = float(np.mean(in_x & in_y))
                    if inlier_frac < 0.70:
                        continue
                    inlier_bonus = 0.90 * inlier_frac
                chk = _checkerboard_score(gray, cx0, cy0, step)
                shift_pen = 0.0 if (dx == 0 and dy == 0) else 0.02
                local_score = 0.5 * (sx + sy) + 1.15 * chk + inlier_bonus - shift_pen
                if local_score > best_local[0]:
                    best_local = (local_score, cx0, cy0, chk)
        total, bx0_s, by0_s, chk = best_local
        if total > best_total:
            best_total = total
            best_checker = chk
            best_box = (bx0_s / scale, by0_s / scale, (bx0_s + span) / scale, (by0_s + span) / scale)

    # Also evaluate exact full-square candidate for tightly cropped boards
    if max(w, h) / max(1, min(w, h)) <= 1.05:
        side = min(sw, sh)
        full_step = side / 8.0
        full_chk = _checkerboard_score(gray, 0, 0, int(full_step))
        full_score = 0.55 * full_chk
        if det_xs is not None and len(det_xs) > 0:
            phx = np.abs((((det_xs * scale) / full_step) % 1.0) - 0.5)
            phy = np.abs((((det_ys * scale) / full_step) % 1.0) - 0.5)
            full_center = 1.0 - float(np.mean(phx) + np.mean(phy))
            # Check edge line strength too
            inner_x = np.mean([px[min(sw - 1, int(round(k * full_step)))] for k in range(1, 8)])
            inner_y = np.mean([py[min(sh - 1, int(round(k * full_step)))] for k in range(1, 8)])
            full_score = 0.5 * (inner_x + inner_y) + 0.85 * full_center + 0.55 * full_chk
        if full_score > best_total:
            return (0.0, 0.0, float(w), float(h)), "full_square", float(full_score)

    if best_total > 0.35 and best_checker >= 0.20:
        return best_box, "opencv_grid", float(best_total)

    # Fallback: Infer board extent from detected pieces + median square size
    if detections and len(detections) >= 2:
        med_size = float(np.median([max(d.width, d.height) for d in detections]))
        est_sq = max(16.0, med_size / 0.82)
        min_cx = min(d.cx for d in detections)
        max_cx = max(d.cx for d in detections)
        min_cy = min(d.cy for d in detections)
        max_cy = max(d.cy for d in detections)
        board_size = max(est_sq * 8.0, max_cx - min_cx + est_sq, max_cy - min_cy + est_sq)
        center_x = (min_cx + max_cx) / 2.0
        center_y = (min_cy + max_cy) / 2.0
        bx0 = max(0.0, center_x - board_size / 2.0)
        by0 = max(0.0, center_y - board_size / 2.0)
        return (bx0, by0, min(float(w), bx0 + board_size), min(float(h), by0 + board_size)), "piece_cluster", 0.35

    side_f = float(min(w, h))
    bx0 = (w - side_f) / 2.0
    by0 = (h - side_f) / 2.0
    return (bx0, by0, bx0 + side_f, by0 + side_f), "center_square", 0.1


def grid_to_placement(grid: list[list[str | None]]) -> str:
    """Convert an 8x8 matrix (top rank first) into FEN piece-placement string."""
    rows: list[str] = []
    for row in grid:
        empty = 0
        parts: list[str] = []
        for cell in row:
            if cell is None:
                empty += 1
            else:
                if empty > 0:
                    parts.append(str(empty))
                    empty = 0
                parts.append(cell)
        if empty > 0:
            parts.append(str(empty))
        rows.append("".join(parts))
    return "/".join(rows)


def _auto_detect_flipped(grid: list[list[str | None]]) -> bool:
    """Heuristic: if White pieces sit predominantly near the top rows, board is flipped."""
    white_rows = []
    black_rows = []
    for r in range(8):
        for c in range(8):
            ch = grid[r][c]
            if ch is None:
                continue
            if ch.isupper():
                white_rows.append(r)
            else:
                black_rows.append(r)
    if not white_rows or not black_rows:
        return False
    return (sum(white_rows) / len(white_rows)) < (sum(black_rows) / len(black_rows))


def infer_castling_rights(grid: list[list[str | None]]) -> str:
    """Infer plausible castling rights from kings and rooks sitting on home squares."""
    rights: list[str] = []
    if grid[7][4] == "K":
        if grid[7][7] == "R":
            rights.append("K")
        if grid[7][0] == "R":
            rights.append("Q")
    if grid[0][4] == "k":
        if grid[0][7] == "r":
            rights.append("k")
        if grid[0][0] == "r":
            rights.append("q")
    return "".join(rights) or "-"


def detections_to_board(
    image_bgr: np.ndarray,
    detections: Sequence[Detection],
    board_box: tuple[float, float, float, float] | None = None,
    flipped: bool | None = None,
    conf_thresh: float = 0.25,
    side_to_move: str = "w",
    castling: str | None = None,
) -> BoardResult:
    """Map YOLO piece detections onto an 8x8 grid and produce a FEN string."""
    filtered = [d for d in detections if d.conf >= conf_thresh]
    if board_box is None:
        bbox, method, score = detect_board_box(image_bgr, filtered)
    else:
        bbox, method, score = board_box, "provided", 1.0

    bx0, by0, bx1, by1 = bbox
    sq_w = max(1e-6, (bx1 - bx0) / 8.0)
    sq_h = max(1e-6, (by1 - by0) / 8.0)

    grid: list[list[str | None]] = [[None for _ in range(8)] for _ in range(8)]
    confs: list[list[float]] = [[0.0 for _ in range(8)] for _ in range(8)]

    # Sort descending so highest-confidence detection claims each square
    for d in sorted(filtered, key=lambda item: item.conf, reverse=True):
        # Reject UI icons outside the board whose box barely grazes the board border
        ix0 = max(d.x1, bx0)
        iy0 = max(d.y1, by0)
        ix1 = min(d.x2, bx1)
        iy1 = min(d.y2, by1)
        inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
        area = max(1e-6, d.width * d.height)
        if inter / area < 0.35:
            continue

        # Use slight downward bias on tall pieces (base sits near square center)
        px = d.cx
        py = d.y1 + d.height * 0.56
        col = int((px - bx0) / sq_w)
        row = int((py - by0) / sq_h)
        if not (0 <= row < 8 and 0 <= col < 8):
            continue
        if grid[row][col] is None:
            grid[row][col] = d.fen_char
            confs[row][col] = d.conf

    is_flipped = _auto_detect_flipped(grid) if flipped is None else flipped
    if is_flipped:
        # Rotate 180° so rank 8 is at top and file 'a' is on the left
        grid = [list(reversed(r)) for r in reversed(grid)]
        confs = [list(reversed(r)) for r in reversed(confs)]

    placement = grid_to_placement(grid)
    castling_str = infer_castling_rights(grid) if castling is None else (castling or "-")
    fen = f"{placement} {side_to_move} {castling_str} - 0 1"

    warnings: list[str] = []
    flat = [c for r in grid for c in r if c is not None]
    if flat.count("K") != 1:
        warnings.append(f"Expected 1 white king (K), found {flat.count('K')}.")
    if flat.count("k") != 1:
        warnings.append(f"Expected 1 black king (k), found {flat.count('k')}.")
    if any(ch in ("P", "p") for ch in (grid[0] + grid[7]) if ch is not None):
        warnings.append("Pawn detected on rank 1 or 8.")

    return BoardResult(
        placement=placement,
        fen=fen,
        board_box=bbox,
        grid_method=method,
        grid_score=score,
        grid_chars=grid,
        grid_confs=confs,
        detections=filtered,
        flipped=is_flipped,
        warnings=warnings,
    )


def detect_board_two_pass(
    image_bgr: np.ndarray,
    detect_fn,
    flipped: bool | None = None,
    conf_thresh: float = 0.25,
    side_to_move: str = "w",
    two_pass: bool = True,
    crop_trigger_ratio: float = 0.78,
) -> BoardResult:
    """Run 1-pass or 2-pass (detect -> localize board -> crop -> re-detect) FEN extraction.

    When a screenshot has wide monitor margins or surrounding browser UI, letterboxing
    the full frame to 416px shrinks chess pieces and hurts recall. Running a second
    YOLO pass on the tightly cropped board restores full 416px resolution on the 8x8 grid.
    """
    h, w = image_bgr.shape[:2]
    dets1: list[Detection] = detect_fn(image_bgr)
    filtered1 = [d for d in dets1 if d.conf >= conf_thresh]
    bbox1, method1, score1 = detect_board_box(image_bgr, filtered1)

    bx0, by0, bx1, by1 = bbox1
    bw = bx1 - bx0
    bh = by1 - by0
    coverage = min(bw / max(1, w), bh / max(1, h))

    if two_pass and bw >= 64 and bh >= 64 and coverage < crop_trigger_ratio:
        pad_x = bw * 0.03
        pad_y = bh * 0.03
        cx0 = max(0, int(round(bx0 - pad_x)))
        cy0 = max(0, int(round(by0 - pad_y)))
        cx1 = min(w, int(round(bx1 + pad_x)))
        cy1 = min(h, int(round(by1 + pad_y)))
        crop = image_bgr[cy0:cy1, cx0:cx1]
        if crop.size > 0 and crop.shape[0] >= 64 and crop.shape[1] >= 64:
            dets2_crop: list[Detection] = detect_fn(crop)
            dets2_full = [
                Detection(
                    cls_id=d.cls_id,
                    conf=d.conf,
                    x1=d.x1 + cx0,
                    y1=d.y1 + cy0,
                    x2=d.x2 + cx0,
                    y2=d.y2 + cy0,
                )
                for d in dets2_crop
            ]
            # Refine board box on the high-res crop using Pass-2 detections
            filtered2_crop = [d for d in dets2_crop if d.conf >= conf_thresh]
            cbbox, cmethod, cscore = detect_board_box(crop, filtered2_crop)
            refined_box = (
                cbbox[0] + cx0,
                cbbox[1] + cy0,
                cbbox[2] + cx0,
                cbbox[3] + cy0,
            )
            res = detections_to_board(
                image_bgr,
                dets2_full,
                board_box=refined_box,
                flipped=flipped,
                conf_thresh=conf_thresh,
                side_to_move=side_to_move,
            )
            res.grid_method = f"{cmethod}+2pass"
            res.grid_score = cscore
            return res

    res = detections_to_board(
        image_bgr,
        dets1,
        board_box=bbox1,
        flipped=flipped,
        conf_thresh=conf_thresh,
        side_to_move=side_to_move,
    )
    res.grid_method = method1
    res.grid_score = score1
    return res


def square_accuracy(pred_placement: str, gt_placement: str) -> tuple[int, int]:
    """Return (matching_squares, 64) comparing two FEN piece-placement strings."""
    def _expand(placement: str) -> list[str]:
        cells: list[str] = []
        for rank in placement.split("/"):
            for ch in rank:
                if ch.isdigit():
                    cells.extend(["."] * int(ch))
                else:
                    cells.append(ch)
        return cells if len(cells) == 64 else (cells + ["."] * 64)[:64]

    a = _expand(pred_placement)
    b = _expand(gt_placement)
    return sum(1 for x, y in zip(a, b) if x == y), 64


def draw_debug_overlay(
    image_bgr: np.ndarray,
    result: BoardResult,
    gt_placement: str | None = None,
) -> np.ndarray:
    """Render detected board grid, YOLO boxes, and reconstructed FEN banner."""
    vis = image_bgr.copy()
    bx0, by0, bx1, by1 = map(int, map(round, result.board_box))

    # Draw 8x8 grid
    cv2.rectangle(vis, (bx0, by0), (bx1, by1), (0, 220, 255), 2)
    sq_w = (bx1 - bx0) / 8.0
    sq_h = (by1 - by0) / 8.0
    for i in range(1, 8):
        x = int(round(bx0 + i * sq_w))
        y = int(round(by0 + i * sq_h))
        cv2.line(vis, (x, by0), (x, by1), (0, 220, 255), 1)
        cv2.line(vis, (bx0, y), (bx1, y), (0, 220, 255), 1)

    # Draw piece detections
    for d in result.detections:
        color = (80, 230, 120) if d.code.startswith("w") else (255, 165, 60)
        p1 = (int(round(d.x1)), int(round(d.y1)))
        p2 = (int(round(d.x2)), int(round(d.y2)))
        cv2.rectangle(vis, p1, p2, color, 2)
        tag = f"{d.code} {d.conf:.2f}"
        cv2.putText(vis, tag, (p1[0], max(12, p1[1] - 3)), cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1, cv2.LINE_AA)

    # Bottom banner showing predicted FEN (and GT match if provided)
    banner_h = 54 if gt_placement else 32
    canvas = np.zeros((vis.shape[0] + banner_h, vis.shape[1], 3), dtype=np.uint8)
    canvas[: vis.shape[0]] = vis
    cv2.putText(
        canvas,
        f"PRED: {result.placement}",
        (8, vis.shape[0] + 20),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.42,
        (240, 240, 240),
        1,
        cv2.LINE_AA,
    )
    if gt_placement is not None:
        matched, total = square_accuracy(result.placement, gt_placement)
        col = (80, 240, 120) if matched == total else (80, 180, 255)
        cv2.putText(
            canvas,
            f"GT:   {gt_placement}  ({matched}/{total})",
            (8, vis.shape[0] + 42),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            col,
            1,
            cv2.LINE_AA,
        )
    return canvas
