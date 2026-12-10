"""
fanart.py — Fanart.tv artwork, language-aware.
Always includes English and language-neutral (00) as fallbacks.
"""
import requests

BASE    = "https://webservice.fanart.tv/v3/movies"
TIMEOUT = 10


def get_artwork(tmdb_id: int, api_key: str,
                movie_language: str = "en") -> dict:
    """
    Fetch artwork. For non-English movies, prefer the movie's own language
    then fall back to English and neutral (00).
    Always fetches up to 10 per category so organizer can slice as needed.
    """
    empty = {"logos": [], "posters": [], "backgrounds": [], "banners": []}
    if not api_key:
        return empty
    try:
        r = requests.get(f"{BASE}/{tmdb_id}",
                         params={"api_key": api_key}, timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
    except Exception:
        return empty

    # Languages to accept for text-carrying artwork (posters, banners)
    # Use movie language + English; for neutral/logo also include "00"
    text_langs   = {movie_language, "en"}
    all_langs    = text_langs | {"00"}

    def top_urls(key: str, limit: int, langs: set) -> list[str]:
        items  = data.get(key) or []
        items  = [x for x in items if x.get("lang", "en") in langs]
        ranked = sorted(items, key=lambda x: int(x.get("likes", 0) or 0), reverse=True)
        return [item["url"] for item in ranked[:limit]]

    # Logos: include language-neutral (00) since they're transparent overlays
    logos = top_urls("hdmovielogo", 10, all_langs) or top_urls("movielogo", 10, all_langs)

    # Posters & banners: movie language preferred, English as fallback
    posters     = top_urls("movieposter",    10, text_langs)
    banners     = top_urls("moviebanner",    10, text_langs)
    backgrounds = top_urls("moviebackground", 10, all_langs)

    return {"logos": logos, "posters": posters,
            "backgrounds": backgrounds, "banners": banners}
