import json
from pathlib import Path

import paths

CONFIG_DIR  = paths.data_dir()          # <movie folder>/.foyer, or ~/.movie_organizer (see paths.py)
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULTS = {
    "tmdb_api_key":         "",
    "fanart_api_key":       "",
    "omdb_api_key":         "",     # optional: Rotten Tomatoes % (free key at omdbapi.com)
    "gemini_api_key":       "",     # optional: AI web-search for titles nothing else can match
    "last_path":            "",
    "theme_mode":           "dark",     # dark | black | light
    "theme_accent":         "#E50914",  # accent colour (buttons, active bar, switches, progress)
    # Artwork counts (user-configurable)
    "count_logos":          2,
    "count_posters_fanart": 2,
    "count_posters_tmdb":   4,
    "count_backgrounds":    2,
    "count_banners":        2,
}

def load() -> dict:
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return {**DEFAULTS, **json.load(f)}
        except Exception:
            pass
    return dict(DEFAULTS)

def save(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
