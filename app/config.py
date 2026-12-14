from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
SEED_SOURCES_DIR = DATA_DIR / "seed_sources"
STATIC_DIR = BASE_DIR / "static"

DEFAULT_DB_PATH = DATA_DIR / "nihongo_hub.db"
DB_PATH = Path(os.getenv("NIHONGO_DB_PATH", str(DEFAULT_DB_PATH))).expanduser()
if not DB_PATH.is_absolute():
    DB_PATH = (BASE_DIR / DB_PATH).resolve()

HOST = os.getenv("NIHONGO_HOST", "0.0.0.0")
PORT = int(os.getenv("NIHONGO_PORT", "8765"))
PUBLIC_URL = os.getenv("NIHONGO_PUBLIC_URL", f"http://localhost:{PORT}").rstrip("/")
API_KEY = os.getenv("NIHONGO_API_KEY", "").strip()
REMOTE_API_URL = os.getenv("NIHONGO_API_URL", "").strip().rstrip("/")

# Optional personal seed JSON (gitignored) & optional extra markdown memory bank
PERSONAL_SEED_PATH = Path(
    os.getenv("NIHONGO_PERSONAL_SEED_PATH", str(DATA_DIR / "personal_seed.json"))
).expanduser()
EXTRA_DOC_PATH = Path(os.getenv("NIHONGO_EXTRA_DOC_PATH", "")).expanduser() if os.getenv("NIHONGO_EXTRA_DOC_PATH") else None

DEFAULT_MASTERY_SETTINGS: dict[str, float | int] = {
    "graduation_streak": 4,
    "graduation_distinct_days": 3,
    "graduation_stability_days": 21.0,
    "graduation_min_accuracy": 0.80,
    "desired_retention": 0.90,
    "mastered_spot_check_ratio": 0.10,
    "daily_exam_default_size": 15,
}
