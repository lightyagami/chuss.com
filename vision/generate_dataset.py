"""Generate a synthetic YOLO chess piece detection dataset from public PGN files.

Reads real chess games from PGN archives, deduplicates sampled positions by
piece-placement FEN (with strict game-level train/val/test separation to prevent
position leakage), renders realistic boards across diverse themes & orientations,
and writes YOLO bounding-box labels plus ground-truth FEN metadata.
"""

from __future__ import annotations

import argparse
import io
import json
import random
from pathlib import Path
from typing import Iterator

import chess
import chess.pgn
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from constants import (
    BG_COLORS,
    BOARD_THEMES,
    CLASS_NAMES,
    DATASET_DIR,
    DEFAULT_PGN_DIR,
    FEN_CHAR_TO_CODE,
    PIECE_CODE_TO_ID,
    PIECES_DIR,
    TRAIN_THEMES,
    UNSEEN_BOARD_THEMES,
    UNSEEN_EVAL_THEMES,
)


def _find_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _load_piece_sprites(themes: list[str]) -> dict[str, dict[str, Image.Image]]:
    loaded: dict[str, dict[str, Image.Image]] = {}
    for theme in themes:
        tdir = PIECES_DIR / theme
        if not tdir.is_dir():
            continue
        sprites: dict[str, Image.Image] = {}
        ok = True
        for code in CLASS_NAMES:
            p = tdir / f"{code}.png"
            if not p.exists():
                ok = False
                break
            sprites[code] = Image.open(p).convert("RGBA")
        if ok:
            loaded[theme] = sprites
    if not loaded:
        raise RuntimeError(f"No piece themes found in {PIECES_DIR}. Run fetch_assets.py first.")
    return loaded


def _iter_pgn_games(pgn_files: list[Path], max_games: int) -> Iterator[chess.pgn.Game]:
    count = 0
    for pgn_path in pgn_files:
        if not pgn_path.exists():
            continue
        with pgn_path.open("r", encoding="utf-8", errors="ignore") as fh:
            while count < max_games:
                game = chess.pgn.read_game(fh)
                if game is None:
                    break
                yield game
                count += 1


def _sample_positions_from_pgns(
    pgn_files: list[Path],
    total_needed: dict[str, int],
    rng: random.Random,
    max_games: int = 2500,
) -> dict[str, list[dict]]:
    """Sample unique positions split strictly by game index (zero leakage)."""
    seen_placements: set[str] = set()
    buckets: dict[str, list[dict]] = {"train": [], "val": [], "test": []}

    target_sum = sum(total_needed.values())
    game_records: list[tuple[int, list[dict]]] = []

    for game_idx, game in enumerate(_iter_pgn_games(pgn_files, max_games=max_games)):
        board = game.board()
        moves = list(game.mainline_moves())
        if len(moves) < 8:
            continue

        # Sample diverse plies across opening / middlegame / endgame
        sample_plies = set()
        if len(moves) <= 12:
            sample_plies = set(range(len(moves)))
        else:
            # Bias slightly toward middlegame/endgame so positions vary more
            sample_plies.add(rng.randint(1, min(8, len(moves) - 1)))
            sample_plies.add(rng.randint(len(moves) // 4, max(len(moves) // 4, len(moves) // 2)))
            sample_plies.add(rng.randint(len(moves) // 2, len(moves) - 1))
            if len(moves) > 30:
                sample_plies.add(rng.randint(int(len(moves) * 0.7), len(moves) - 1))

        game_positions: list[dict] = []
        last_move: chess.Move | None = None
        for ply, move in enumerate(moves):
            board.push(move)
            last_move = move
            if ply in sample_plies:
                placement = board.board_fen()
                if placement in seen_placements:
                    continue
                seen_placements.add(placement)
                game_positions.append({
                    "fen": board.fen(),
                    "placement": placement,
                    "last_move": last_move.uci() if last_move else None,
                    "in_check": board.is_check(),
                    "turn": "w" if board.turn == chess.WHITE else "b",
                    "ply": ply + 1,
                })

        if game_positions:
            game_records.append((game_idx, game_positions))

        if sum(len(v) for _, v in game_records) >= int(target_sum * 1.25):
            break

    rng.shuffle(game_records)

    # Strictly assign entire games to train / val / test
    for _, pos_list in game_records:
        if len(buckets["train"]) < total_needed["train"]:
            for pos in pos_list:
                if len(buckets["train"]) < total_needed["train"]:
                    buckets["train"].append(pos)
        elif len(buckets["val"]) < total_needed["val"]:
            for pos in pos_list:
                if len(buckets["val"]) < total_needed["val"]:
                    buckets["val"].append(pos)
        elif len(buckets["test"]) < total_needed["test"]:
            for pos in pos_list:
                if len(buckets["test"]) < total_needed["test"]:
                    buckets["test"].append(pos)
        else:
            break

    # Ensure we always include a few standard/opening boards in train
    if buckets["train"]:
        start_board = chess.Board()
        buckets["train"][0] = {
            "fen": start_board.fen(),
            "placement": start_board.board_fen(),
            "last_move": None,
            "in_check": False,
            "turn": "w",
            "ply": 0,
        }

    return buckets


def _alpha_tight_bbox(sprite: Image.Image) -> tuple[int, int, int, int]:
    """Return tight non-transparent pixel bbox inside a sprite."""
    alpha = np.array(sprite.getchannel("A"))
    ys, xs = np.where(alpha > 16)
    if len(xs) == 0:
        w, h = sprite.size
        return 0, 0, w, h
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _blend_rgb(base: tuple[int, int, int], overlay: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return (
        int(round(base[0] * (1 - alpha) + overlay[0] * alpha)),
        int(round(base[1] * (1 - alpha) + overlay[1] * alpha)),
        int(round(base[2] * (1 - alpha) + overlay[2] * alpha)),
    )


def _render_sample(
    pos: dict,
    sprites: dict[str, Image.Image],
    sprite_bboxes: dict[str, tuple[int, int, int, int]],
    board_theme: tuple[str, tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]],
    rng: random.Random,
    output_size: int = 640,
    screenshot_mode_prob: float = 0.45,
) -> tuple[Image.Image, list[tuple[int, float, float, float, float]], dict]:
    """Render one synthetic chess board image with exact YOLO labels."""
    theme_name, light_rgb, dark_rgb, hi_rgb = board_theme
    flipped = rng.random() < 0.35

    # Choose whether to fill the canvas with the board (cropped screenshot) or add UI margins
    use_margins = rng.random() < screenshot_mode_prob
    if use_margins:
        board_px = rng.randint(int(output_size * 0.62), int(output_size * 0.88))
        # Ensure clean multiple of 8
        board_px = (board_px // 8) * 8
        left = rng.randint(0, output_size - board_px)
        top = rng.randint(0, output_size - board_px)
        bg_color = rng.choice(BG_COLORS)
        canvas = Image.new("RGB", (output_size, output_size), bg_color)
        # Optionally draw minimal fake player bars above/below board to mimic browser UI
        draw_bg = ImageDraw.Draw(canvas)
        if rng.random() < 0.65 and top >= 28:
            bar_color = _blend_rgb(bg_color, (128, 128, 128), 0.14)
            draw_bg.rectangle([left, top - 24, left + min(board_px, 160), top - 6], fill=bar_color)
            draw_bg.ellipse([left + board_px - 44, top - 24, left + board_px - 26, top - 6], fill=bar_color)
        if rng.random() < 0.65 and (output_size - (top + board_px)) >= 28:
            bar_color = _blend_rgb(bg_color, (128, 128, 128), 0.14)
            y0 = top + board_px + 6
            draw_bg.rectangle([left, y0, left + min(board_px, 180), y0 + 18], fill=bar_color)
    else:
        board_px = (output_size // 8) * 8
        left = (output_size - board_px) // 2
        top = (output_size - board_px) // 2
        canvas = Image.new("RGB", (output_size, output_size), rng.choice(BG_COLORS))

    sq = board_px / 8.0
    board_img = Image.new("RGBA", (board_px, board_px), (*light_rgb, 255))
    draw = ImageDraw.Draw(board_img)

    # Parse last move highlight squares
    hi_squares: set[int] = set()
    if pos.get("last_move") and rng.random() < 0.85:
        try:
            mv = chess.Move.from_uci(pos["last_move"])
            hi_squares.add(mv.from_square)
            hi_squares.add(mv.to_square)
        except ValueError:
            pass

    board = chess.Board(pos["fen"])
    checked_king_sq: int | None = None
    if pos.get("in_check") and rng.random() < 0.8:
        checked_king_sq = board.king(board.turn)

    # Slight square color jitter for theme robustness
    jitter = rng.randint(-8, 8)
    def _jit(c: tuple[int, int, int]) -> tuple[int, int, int]:
        return (
            max(0, min(255, c[0] + jitter)),
            max(0, min(255, c[1] + jitter)),
            max(0, min(255, c[2] + jitter)),
        )

    l_col = _jit(light_rgb)
    d_col = _jit(dark_rgb)

    for row in range(8):
        for col in range(8):
            file_idx = 7 - col if flipped else col
            rank_idx = row if flipped else 7 - row
            square = chess.square(file_idx, rank_idx)

            is_light = (file_idx + rank_idx) % 2 == 1
            color = l_col if is_light else d_col
            if square in hi_squares:
                color = _blend_rgb(color, hi_rgb, 0.52)
            if checked_king_sq is not None and square == checked_king_sq:
                color = _blend_rgb(color, (235, 64, 52), 0.58)

            x0 = int(round(col * sq))
            y0 = int(round(row * sq))
            x1 = int(round((col + 1) * sq))
            y1 = int(round((row + 1) * sq))
            draw.rectangle([x0, y0, x1, y1], fill=(*color, 255))

    # Optional subtle coordinate labels inside board edge (just like Chess.com / Lichess)
    if rng.random() < 0.78:
        font_sz = max(9, int(sq * 0.21))
        font = _find_font(font_sz)
        files = "hgfedcba" if flipped else "abcdefgh"
        ranks = "12345678" if flipped else "87654321"
        for row in range(8):
            file_idx = 7 if flipped else 0
            rank_idx = row if flipped else 7 - row
            is_light = (file_idx + rank_idx) % 2 == 1
            txt_col = d_col if is_light else l_col
            draw.text((int(sq * 0.06), int(row * sq + sq * 0.04)), ranks[row], fill=(*txt_col, 235), font=font)
        for col in range(8):
            file_idx = 7 - col if flipped else col
            rank_idx = 7 if flipped else 0
            is_light = (file_idx + rank_idx) % 2 == 1
            txt_col = d_col if is_light else l_col
            draw.text((int((col + 1) * sq - font_sz * 0.72), int(8 * sq - font_sz * 1.18)), files[col], fill=(*txt_col, 235), font=font)

    # Optional subtle grid border
    if rng.random() < 0.4:
        draw.rectangle([0, 0, board_px - 1, board_px - 1], outline=(0, 0, 0, 90), width=1)

    # Paste pieces and record exact tight YOLO bounding boxes
    labels: list[tuple[int, float, float, float, float]] = []
    # Scale pieces realistically (84% - 98% of square size, matching real chess sites)
    piece_scale = rng.uniform(0.86, 0.99)
    render_sq = max(16, int(round(sq * piece_scale)))

    resized_cache: dict[str, Image.Image] = {}
    for square, piece in board.piece_map().items():
        code = FEN_CHAR_TO_CODE[piece.symbol()]
        cls_id = PIECE_CODE_TO_ID[code]

        file_idx = chess.square_file(square)
        rank_idx = chess.square_rank(square)
        col = 7 - file_idx if flipped else file_idx
        row = rank_idx if flipped else 7 - rank_idx

        if code not in resized_cache:
            resized_cache[code] = sprites[code].resize((render_sq, render_sq), Image.Resampling.LANCZOS)
        sp = resized_cache[code]
        orig_w, orig_h = sprites[code].size
        tx0, ty0, tx1, ty1 = sprite_bboxes[code]

        px = int(round(col * sq + (sq - render_sq) / 2.0))
        py = int(round(row * sq + (sq - render_sq) / 2.0))
        board_img.alpha_composite(sp, (px, py))

        # Tight bounding box in final canvas coordinates
        sx = render_sq / orig_w
        sy = render_sq / orig_h
        bx0 = left + px + tx0 * sx
        by0 = top + py + ty0 * sy
        bx1 = left + px + tx1 * sx
        by1 = top + py + ty1 * sy

        # Add tiny padding (1-2 px) so piece strokes are never clipped
        pad = 1.0
        bx0 = max(0.0, bx0 - pad)
        by0 = max(0.0, by0 - pad)
        bx1 = min(float(output_size), bx1 + pad)
        by1 = min(float(output_size), by1 + pad)

        cx = ((bx0 + bx1) / 2.0) / output_size
        cy = ((by0 + by1) / 2.0) / output_size
        bw = (bx1 - bx0) / output_size
        bh = (by1 - by0) / output_size
        if bw > 0.005 and bh > 0.005:
            labels.append((cls_id, cx, cy, bw, bh))

    canvas.paste(board_img.convert("RGB"), (left, top))

    # Realistic screenshot degradations (mild — preserves crisp piece edges)
    if rng.random() < 0.35:
        canvas = ImageEnhance.Brightness(canvas).enhance(rng.uniform(0.88, 1.12))
    if rng.random() < 0.35:
        canvas = ImageEnhance.Contrast(canvas).enhance(rng.uniform(0.90, 1.14))
    if rng.random() < 0.18:
        canvas = canvas.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.3, 0.7)))
    if rng.random() < 0.40:
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=rng.randint(60, 92))
        buf.seek(0)
        canvas = Image.open(buf).convert("RGB")

    meta = {
        "fen": pos["fen"],
        "placement": pos["placement"],
        "flipped": flipped,
        "board_theme": theme_name,
        "board_box": [left, top, left + board_px, top + board_px],
    }
    return canvas, labels, meta


def generate_dataset(
    n_train: int = 800,
    n_val: int = 160,
    n_test: int = 160,
    img_size: int = 640,
    seed: int = 42,
    pgn_dir: Path = DEFAULT_PGN_DIR,
    out_dir: Path = DATASET_DIR,
) -> None:
    rng = random.Random(seed)
    np.random.seed(seed)

    # Prefer curated GM games + combined real test archive
    candidate_pgns = [
        pgn_dir / "hikaru_gm_games.pgn",
        pgn_dir / "all_combined_test_games.pgn",
        pgn_dir / "ccobb09_all_games.pgn",
    ]
    pgn_files = [p for p in candidate_pgns if p.exists()]
    if not pgn_files:
        pgn_files = sorted(pgn_dir.glob("*.pgn"))
    if not pgn_files:
        raise FileNotFoundError(f"No PGN files found in {pgn_dir}")

    print(f"[dataset] Using PGN sources: {[p.name for p in pgn_files]}")
    all_train_sprites = _load_piece_sprites(TRAIN_THEMES)
    unseen_sprites = _load_piece_sprites(UNSEEN_EVAL_THEMES)

    # Cache tight bboxes once per theme/piece
    bbox_cache: dict[str, dict[str, tuple[int, int, int, int]]] = {}
    for theme, sdict in {**all_train_sprites, **unseen_sprites}.items():
        bbox_cache[theme] = {code: _alpha_tight_bbox(img) for code, img in sdict.items()}

    counts = {"train": n_train, "val": n_val, "test": n_test}
    buckets = _sample_positions_from_pgns(pgn_files, counts, rng=rng)

    for split in ("train", "val", "test"):
        img_dir = out_dir / "images" / split
        lbl_dir = out_dir / "labels" / split
        meta_dir = out_dir / "meta"
        img_dir.mkdir(parents=True, exist_ok=True)
        lbl_dir.mkdir(parents=True, exist_ok=True)
        meta_dir.mkdir(parents=True, exist_ok=True)

        # Clean old files in split
        for old in img_dir.glob("*"):
            old.unlink()
        for old in lbl_dir.glob("*"):
            old.unlink()

        meta_lines: list[str] = []
        positions = buckets[split]
        print(f"[dataset] Rendering {split}: {len(positions)} images...")

        for idx, pos in enumerate(positions):
            # Test split intentionally mixes 50% unseen themes/boards to measure real generalization!
            if split == "test" and idx % 2 == 0 and unseen_sprites:
                piece_theme = rng.choice(list(unseen_sprites.keys()))
                sprites = unseen_sprites[piece_theme]
                b_theme = rng.choice(UNSEEN_BOARD_THEMES + BOARD_THEMES)
                domain = "unseen_theme"
            else:
                piece_theme = rng.choice(list(all_train_sprites.keys()))
                sprites = all_train_sprites[piece_theme]
                b_theme = rng.choice(BOARD_THEMES)
                domain = "in_domain"

            canvas, labels, meta = _render_sample(
                pos=pos,
                sprites=sprites,
                sprite_bboxes=bbox_cache[piece_theme],
                board_theme=b_theme,
                rng=rng,
                output_size=img_size,
                screenshot_mode_prob=0.50 if split == "test" else 0.42,
            )

            stem = f"{split}_{idx:05d}"
            img_path = img_dir / f"{stem}.jpg"
            lbl_path = lbl_dir / f"{stem}.txt"
            canvas.save(img_path, format="JPEG", quality=92)
            with lbl_path.open("w", encoding="utf-8") as lf:
                for cls_id, cx, cy, bw, bh in labels:
                    lf.write(f"{cls_id} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}\n")

            meta.update({
                "id": stem,
                "image": str(img_path),
                "label": str(lbl_path),
                "piece_theme": piece_theme,
                "domain": domain,
                "num_pieces": len(labels),
            })
            meta_lines.append(json.dumps(meta))

        (meta_dir / f"{split}.jsonl").write_text("\n".join(meta_lines) + "\n", encoding="utf-8")

    # Write Ultralytics data.yaml
    data_yaml = out_dir / "data.yaml"
    names_block = "\n".join(f"  {i}: {name}" for i, name in enumerate(CLASS_NAMES))
    data_yaml.write_text(
        f"path: {out_dir.resolve()}\n"
        f"train: images/train\n"
        f"val: images/val\n"
        f"test: images/test\n\n"
        f"nc: {len(CLASS_NAMES)}\n"
        f"names:\n{names_block}\n",
        encoding="utf-8",
    )

    print(f"[dataset] Done! data.yaml written to {data_yaml}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic YOLO chess piece dataset from PGNs.")
    parser.add_argument("--train", type=int, default=800, help="Number of training images")
    parser.add_argument("--val", type=int, default=160, help="Number of validation images")
    parser.add_argument("--test", type=int, default=160, help="Number of held-out test images")
    parser.add_argument("--img-size", type=int, default=640, help="Output image resolution")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    parser.add_argument("--pgn-dir", type=Path, default=DEFAULT_PGN_DIR)
    parser.add_argument("--out-dir", type=Path, default=DATASET_DIR)
    args = parser.parse_args()

    generate_dataset(
        n_train=args.train,
        n_val=args.val,
        n_test=args.test,
        img_size=args.img_size,
        seed=args.seed,
        pgn_dir=args.pgn_dir,
        out_dir=args.out_dir,
    )


if __name__ == "__main__":
    main()
