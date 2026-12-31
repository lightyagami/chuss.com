# Real Chess Screenshots (Held-out Evaluation)

Drop real Chess.com / Lichess / mobile chess board screenshots (`.png`, `.jpg`, `.webp`) into this folder to evaluate real-world generalization with `evaluate.py`.

To compute **exact FEN match %** and **per-square accuracy %** on real screenshots, create `ground_truth.json` in this folder:

```json
{
  "chesscom_game1.png": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR",
  "lichess_puzzle1.png": "6k1/5ppp/8/8/8/8/5PPP/4R1K1"
}
```

Then run:

```bash
./.venv/bin/python evaluate.py --split test
```

Annotated predictions are written to `../eval_outputs/overlays_real/`.
