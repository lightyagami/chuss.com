"""Download and rasterize diverse open-source SVG chess piece themes.

Sources piece SVGs from lichess-org/lila on GitHub (raw.githubusercontent.com)
and renders crisp 256x256 RGBA PNG sprites using rsvg-convert so synthetic
boards match real online chess screenshots across multiple piece families.
"""

from __future__ import annotations

import shutil
import subprocess
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from constants import CLASS_NAMES, PIECES_DIR, PIECE_THEMES

LILA_RAW_BASE = "https://raw.githubusercontent.com/lichess-org/lila/master/public/piece"
SPRITE_SIZE = 256


def _fetch_and_rasterize(theme: str, piece: str, rsvg_bin: str) -> tuple[str, str, bool, str]:
    svg_dir = PIECES_DIR / "_svg" / theme
    png_dir = PIECES_DIR / theme
    svg_dir.mkdir(parents=True, exist_ok=True)
    png_dir.mkdir(parents=True, exist_ok=True)

    svg_path = svg_dir / f"{piece}.svg"
    png_path = png_dir / f"{piece}.png"

    if png_path.exists() and png_path.stat().st_size > 200:
        return theme, piece, True, "cached"

    url = f"{LILA_RAW_BASE}/{theme}/{piece}.svg"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "chuss-vision-asset-fetcher/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read()
        if not data or b"<svg" not in data:
            return theme, piece, False, "invalid svg"
        svg_path.write_bytes(data)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return theme, piece, False, f"download failed: {exc}"

    try:
        subprocess.run(
            [rsvg_bin, "-w", str(SPRITE_SIZE), "-h", str(SPRITE_SIZE), str(svg_path), "-o", str(png_path)],
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        return theme, piece, False, f"rsvg-convert failed: {exc.stderr.decode(errors='ignore')}"

    return theme, piece, True, "ok"


def fetch_all_themes(themes: list[str] | None = None, max_workers: int = 8) -> dict[str, Path]:
    rsvg_bin = shutil.which("rsvg-convert")
    if not rsvg_bin:
        raise RuntimeError("rsvg-convert not found on PATH. Install librsvg to rasterize chess piece SVGs.")

    target_themes = themes or PIECE_THEMES
    jobs = [(theme, piece) for theme in target_themes for piece in CLASS_NAMES]
    results: dict[str, int] = {t: 0 for t in target_themes}
    failures: list[str] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_fetch_and_rasterize, t, p, rsvg_bin) for t, p in jobs]
        for fut in as_completed(futs):
            theme, piece, ok, msg = fut.result()
            if ok:
                results[theme] += 1
            else:
                failures.append(f"{theme}/{piece}: {msg}")

    ready: dict[str, Path] = {}
    for theme, count in results.items():
        if count == len(CLASS_NAMES):
            ready[theme] = PIECES_DIR / theme
        else:
            print(f"[warn] theme '{theme}' incomplete ({count}/{len(CLASS_NAMES)})")

    if failures:
        print(f"[warn] {len(failures)} asset failures (first 5):")
        for line in failures[:5]:
            print(f"  - {line}")

    print(f"[assets] {len(ready)}/{len(target_themes)} piece themes ready at {PIECES_DIR}")
    if len(ready) < 2:
        raise RuntimeError("Too few piece themes downloaded successfully.")
    return ready


if __name__ == "__main__":
    fetch_all_themes()
