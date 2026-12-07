import json
import sys
from pathlib import Path


def catalog_path() -> Path:
    # Inside the packaged exe, bundled data files live under sys._MEIPASS.
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return base / "recommended_sources.json"


def load_catalog() -> list[dict]:
    try:
        return json.loads(catalog_path().read_text("utf-8"))
    except (OSError, ValueError):
        return []     # the wizard shows "no recommendations" instead of crashing