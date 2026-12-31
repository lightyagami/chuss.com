"""Shared constants for the Chess Board Piece Detection YOLO pipeline."""

from pathlib import Path

VISION_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = VISION_ROOT.parent
DEFAULT_PGN_DIR = PROJECT_ROOT / "test_pgns"
ASSETS_DIR = VISION_ROOT / "assets"
PIECES_DIR = ASSETS_DIR / "pieces"
DATASET_DIR = VISION_ROOT / "dataset"
RUNS_DIR = VISION_ROOT / "runs"
REAL_SCREENSHOTS_DIR = VISION_ROOT / "real_screenshots"
EVAL_OUTPUTS_DIR = VISION_ROOT / "eval_outputs"
PUBLIC_MODELS_DIR = PROJECT_ROOT / "public" / "models"

# Canonical 12 piece classes (order must stay synced with web inference!)
CLASS_NAMES: list[str] = [
    "wP", "wN", "wB", "wR", "wQ", "wK",
    "bP", "bN", "bB", "bR", "bQ", "bK",
]

PIECE_CODE_TO_ID: dict[str, int] = {code: i for i, code in enumerate(CLASS_NAMES)}

FEN_CHAR_TO_CODE: dict[str, str] = {
    "P": "wP", "N": "wN", "B": "wB", "R": "wR", "Q": "wQ", "K": "wK",
    "p": "bP", "n": "bN", "b": "bB", "r": "bR", "q": "bQ", "k": "bK",
}

CODE_TO_FEN_CHAR: dict[str, str] = {v: k for k, v in FEN_CHAR_TO_CODE.items()}

# Open-source piece themes available in lichess-org/lila (MIT/GPL/CC assets)
# Diverse silhouettes help the detector generalize to Chess.com, Lichess, and other sites.
PIECE_THEMES: list[str] = [
    "cburnett",
    "merida",
    "alpha",
    "staunty",
    "maestro",
    "california",
    "companion",
    "kosal",
    "tatiana",
    "leipzig",
]

# Hold out a couple of themes specifically for cross-theme generalization eval!
TRAIN_THEMES: list[str] = [
    "cburnett",
    "merida",
    "alpha",
    "staunty",
    "maestro",
    "california",
    "companion",
    "leipzig",
]

UNSEEN_EVAL_THEMES: list[str] = [
    "kosal",
    "tatiana",
]

# Board color themes (light_rgb, dark_rgb, highlight_rgb) modeled after popular chess UIs
BOARD_THEMES: list[tuple[str, tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = [
    ("chesscom_green", (235, 236, 208), (115, 149, 82), (245, 246, 130)),
    ("lichess_brown", (240, 217, 181), (181, 136, 99), (205, 210, 106)),
    ("chesscom_blue", (234, 233, 210), (75, 115, 153), (120, 175, 215)),
    ("icy_sea", (240, 244, 248), (123, 158, 184), (165, 205, 235)),
    ("slate_gray", (222, 227, 230), (140, 162, 173), (180, 200, 110)),
    ("walnut", (224, 202, 171), (138, 97, 66), (225, 198, 90)),
    ("purple_classic", (239, 239, 239), (136, 119, 183), (220, 200, 110)),
    ("dark_olive", (196, 200, 180), (96, 110, 82), (186, 190, 85)),
    ("coral", (245, 232, 218), (190, 105, 88), (240, 210, 100)),
    ("dark_mode", (130, 140, 152), (62, 71, 82), (165, 168, 72)),
    ("emerald", (222, 237, 226), (72, 142, 104), (218, 224, 108)),
    ("maple", (242, 219, 174), (179, 121, 66), (235, 205, 95)),
]

# Held-out board themes to test out-of-distribution generalization
UNSEEN_BOARD_THEMES: list[tuple[str, tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]] = [
    ("tournament_green", (238, 238, 210), (79, 122, 68), (246, 246, 105)),
    ("sandstone", (232, 220, 197), (168, 134, 98), (215, 205, 100)),
]

# Realistic page background colors when padding boards to simulate screenshots
BG_COLORS: list[tuple[int, int, int]] = [
    (18, 18, 20),     # dark mode app
    (38, 36, 33),     # chess.com dark
    (22, 21, 18),     # lichess dark
    (244, 244, 246),  # light mode web
    (255, 255, 255),  # pure white
    (28, 33, 40),     # github/slate dark
    (234, 237, 240),  # soft gray web
]
