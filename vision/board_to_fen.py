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


def _top_axis_candidates(
    pooled: np.ndarray,
    step: int,
    det_centers: np.ndarray | None = None,
    scale: float = 1.0,
    top_k: int = 3,
) -> list[tuple[int, float]]:
    """Return top-K well-separated (start, score) candidates for a fixed square step."""
    span = step * 8
    n = len(pooled)
    if span > n:
        return []
    if span == n:
        starts = np.array([0], dtype=np.int32)
    else:
        starts = np.arange(0, n - span + 1, dtype=np.int32)

    line_scores = np.zeros(len(starts), dtype=np.float64)
    for k in range(1, 8):
        line_scores += pooled[starts + k * step]
    outer_end = np.minimum(n - 1, starts + span)
    line_scores += 0.65 * (pooled[starts] + pooled[outer_end])
    line_scores /= 8.3

    mid_scores = np.zeros(len(starts), dtype=np.float64)
    half = max(1, step // 2)
    for k in range(8):
        mid_scores += pooled[np.minimum(n - 1, starts + k * step + half)]
    mid_scores /= 8.0
    score = line_scores - 0.35 * mid_scores

    if det_centers is not None and len(det_centers) > 0:
        scaled_c = det_centers * scale
        rel = scaled_c[None, :] - starts[:, None]
        inside = (rel >= 0.0) & (rel <= span)
        frac_inside = inside.mean(axis=1)
        phase = np.abs(((rel / step) % 1.0) - 0.5)
        centering = 1.0 - 2.0 * np.mean(np.where(inside, phase, 0.5), axis=1)
        # Keep piece weight moderate so strong checkerboard edges still win even
        # when Pass-1 YOLO misses pieces on small 1080p/1440p boards.
        score = score + 0.55 * centering + 0.65 * frac_inside

    order = np.argsort(score)[::-1]
    picked: list[tuple[int, float]] = []
    min_sep = max(4, step // 2)
    for idx in order:
        st = int(starts[idx])
        if all(abs(st - prev_st) >= min_sep for prev_st, _ in picked):
            picked.append((st, float(score[idx])))
            if len(picked) >= top_k:
                break
    return picked


def _checkerboard_score(gray: np.ndarray, x0: int, y0: int, step: int) -> float:
    """Score alternating light/dark square intensity consistency inside an 8x8 candidate.

    Vectorized over the 8x8 grid; uses per-row and per-column minimum contrast so a
    shifted box that includes a solid background margin row/column is strongly penalized.
    """
    h, w = gray.shape[:2]
    span = 8 * step
    if x0 < 0 or y0 < 0 or x0 + span > w or y0 + span > h or step < 6:
        return 0.0
    m = max(1, step // 4)
    # Vectorized 8x8 inner-square medians in one NumPy operation (~30x faster than nested loops)
    patch = gray[y0 : y0 + span, x0 : x0 + span].reshape(8, step, 8, step)[:, m : step - m, :, m : step - m]
    grid = np.median(patch.transpose(0, 2, 1, 3).reshape(8, 8, -1), axis=2)

    parity = (np.arange(8)[:, None] + np.arange(8)[None, :]) % 2
    med_even = float(np.median(grid[parity == 0]))
    med_odd = float(np.median(grid[parity == 1]))
    global_diff = abs(med_even - med_odd)
    sign = 1.0 if med_even >= med_odd else -1.0

    # Signed alternation along every row and every column (rejects solid background rows/cols!)
    even_rows_e = np.median(grid[0::2, 0::2], axis=1)
    even_rows_o = np.median(grid[0::2, 1::2], axis=1)
    odd_rows_e = np.median(grid[1::2, 1::2], axis=1)
    odd_rows_o = np.median(grid[1::2, 0::2], axis=1)
    row_diffs = np.empty(8, dtype=np.float64)
    row_diffs[0::2] = sign * (even_rows_e - even_rows_o)
    row_diffs[1::2] = sign * (odd_rows_e - odd_rows_o)

    even_cols_e = np.median(grid[0::2, 0::2], axis=0)
    even_cols_o = np.median(grid[1::2, 0::2], axis=0)
    odd_cols_e = np.median(grid[1::2, 1::2], axis=0)
    odd_cols_o = np.median(grid[0::2, 1::2], axis=0)
    col_diffs = np.empty(8, dtype=np.float64)
    col_diffs[0::2] = sign * (even_cols_e - even_cols_o)
    col_diffs[1::2] = sign * (odd_cols_e - odd_cols_o)

    min_edge_diff = float(min(row_diffs[0], row_diffs[-1], col_diffs[0], col_diffs[-1]))
    min_all_diff = float(min(row_diffs.min(), col_diffs.min()))
    return float(
        0.35 * min(1.0, max(0.0, global_diff) / 40.0)
        + 0.45 * min(1.0, max(-1.0, min_edge_diff) / 25.0)
        + 0.20 * min(1.0, max(-1.0, min_all_diff) / 20.0)
    )


def detect_board_box(
    image_bgr: np.ndarray,
    detections: Sequence[Detection] | None = None,
) -> tuple[tuple[float, float, float, float], str, float]:
    """Locate the chessboard square (x1, y1, x2, y2) via multi-scale 2D checkerboard search."""
    h, w = image_bgr.shape[:2]

    # Use up to 640px max dimension so even a 500px board on a 2560x1440 monitor
    # retains ~16px/square for crisp Sobel grid lines and checkerboard sampling.
    scale = min(1.0, 640.0 / max(h, w))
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
    min_step = max(10, int(min_dim * 0.032))
    max_step = max(min_step + 1, min_dim // 8)

    best_total = -1e9
    best_box = (0.0, 0.0, float(w), float(h))
    best_checker = 0.0
    best_step = min_step
    best_xy = (0, 0)

    # Jointly search square step size across top-K X/Y edge peaks (handles 1080p/1440p & any placement!)
    for step in range(min_step, max_step + 1):
        span = step * 8
        if span > sw or span > sh:
            break
        # Combine pure edge-only top peaks + detection-guided top peaks so missing Pass-1
        # detections on small boards never hide the true checkerboard.
        x_cands = _top_axis_candidates(px, step, det_xs, scale, top_k=3)
        y_cands = _top_axis_candidates(py, step, det_ys, scale, top_k=3)
        if det_xs is not None and len(det_xs) > 0:
            for st, sc in _top_axis_candidates(px, step, None, scale, top_k=2):
                if all(abs(st - p[0]) >= max(4, step // 2) for p in x_cands):
                    x_cands.append((st, sc))
            for st, sc in _top_axis_candidates(py, step, None, scale, top_k=2):
                if all(abs(st - p[0]) >= max(4, step // 2) for p in y_cands):
                    y_cands.append((st, sc))

        for x0, sx in x_cands:
            for y0, sy in y_cands:
                chk = _checkerboard_score(gray, x0, y0, step)
                if chk < 0.25:
                    continue
                inlier_bonus = 0.0
                if det_xs is not None and len(det_xs) > 0:
                    in_x = (det_xs * scale >= x0 - 4.0) & (det_xs * scale <= x0 + span + 4.0)
                    in_y = (det_ys * scale >= y0 - 4.0) & (det_ys * scale <= y0 + span + 4.0)
                    inlier_bonus = 0.70 * float(np.mean(in_x & in_y))
                total = 0.45 * (sx + sy) + 1.45 * chk + inlier_bonus
                if total > best_total:
                    best_total = total
                    best_checker = chk
                    best_step = step
                    best_xy = (x0, y0)
                    best_box = (x0 / scale, y0 / scale, (x0 + span) / scale, (y0 + span) / scale)

    # Local +/- 1-square refinement around the best checkerboard candidate (fixes empty rank/file shift)
    if best_total > -1e8:
        span = best_step * 8
        rx0, ry0 = best_xy
        for dx in (-best_step, 0, best_step):
            cx0 = rx0 + dx
            if cx0 < 0 or cx0 + span > sw:
                continue
            for dy in (-best_step, 0, best_step):
                cy0 = ry0 + dy
                if cy0 < 0 or cy0 + span > sh:
                    continue
                if dx == 0 and dy == 0:
                    continue
                chk = _checkerboard_score(gray, cx0, cy0, best_step)
                if chk < 0.30:
                    continue
                inlier_bonus = 0.0
                if det_xs is not None and len(det_xs) > 0:
                    in_x = (det_xs * scale >= cx0 - 4.0) & (det_xs * scale <= cx0 + span + 4.0)
                    in_y = (det_ys * scale >= cy0 - 4.0) & (det_ys * scale <= cy0 + span + 4.0)
                    inlier_bonus = 0.70 * float(np.mean(in_x & in_y))
                # Recompute line scores at shifted box
                sx = float(np.mean([px[cx0 + k * best_step] for k in range(1, 8)]))
                sy = float(np.mean([py[cy0 + k * best_step] for k in range(1, 8)]))
                total = 0.45 * (sx + sy) + 1.45 * chk + inlier_bonus - 0.01
                if total > best_total:
                    best_total = total
                    best_checker = chk
                    best_box = (cx0 / scale, cy0 / scale, (cx0 + span) / scale, (cy0 + span) / scale)

    # Also evaluate exact full-square candidate for tightly cropped boards
    if max(w, h) / max(1, min(w, h)) <= 1.05:
        side = min(sw, sh)
        full_step = side / 8.0
        full_chk = _checkerboard_score(gray, 0, 0, int(full_step))
        full_score = 1.45 * full_chk
        if det_xs is not None and len(det_xs) > 0:
            phx = np.abs((((det_xs * scale) / full_step) % 1.0) - 0.5)
            phy = np.abs((((det_ys * scale) / full_step) % 1.0) - 0.5)
            full_center = 1.0 - float(np.mean(phx) + np.mean(phy))
            inner_x = np.mean([px[min(sw - 1, int(round(k * full_step)))] for k in range(1, 8)])
            inner_y = np.mean([py[min(sh - 1, int(round(k * full_step)))] for k in range(1, 8)])
            full_score = 0.45 * (inner_x + inner_y) + 0.55 * full_center + 1.45 * full_chk + 0.70
        if full_score > best_total:
            return (0.0, 0.0, float(w), float(h)), "full_square", float(full_score)

    if best_total > 0.35 and best_checker >= 0.25:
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
