"""
tmdb.py — TMDB API with local cache and session support.
"""
import difflib, json, re, unicodedata, requests
from pathlib import Path

import paths

BASE     = "https://api.themoviedb.org/3"
IMG_BASE = "https://image.tmdb.org/t/p/original"
THUMB    = "https://image.tmdb.org/t/p/w185"
BACK_SM  = "https://image.tmdb.org/t/p/w780"
TIMEOUT  = 10
CACHE_FILE = paths.data_dir() / "tmdb_cache.json"

# --- Cache -------------------------------------------------------- #

def load_cache() -> dict:
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_cache(cache: dict):
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2)

def cache_key(title: str, year: str | None, kind: str = "") -> str:
    # "v4|" prefix: older cache entries held wrong matches (e.g. Two Santas ->
    # The Magic Snowflake) and must not be reused.
    return f"v4|{kind}|{title.lower().strip()}_{year or ''}"

# --- Title similarity (accent / punctuation insensitive) ----------- #

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()

def title_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()

# --- Search ------------------------------------------------------- #

def _search(title: str, year: str | None, api_key: str,
            session: requests.Session | None = None) -> dict | None:
    if not api_key:
        return None
    s      = session or requests
    params = {"api_key": api_key, "query": title,
               "language": "en-US", "page": 1, "include_adult": False}
    if year:
        params["year"] = year
    try:
        r = s.get(f"{BASE}/search/movie", params=params, timeout=TIMEOUT)
        r.raise_for_status()
        results = r.json().get("results", [])
        if results:
            top  = results[0]
            date = top.get("release_date", "")
            pp   = top.get("poster_path")
            bp   = top.get("backdrop_path")
            return {
                "id":                top["id"],
                "title":             top["title"],
                "original_title":    top.get("original_title", ""),
                "year":              date[:4] if date else year,
                "thumb_url":         f"{THUMB}{pp}"   if pp else None,
                "backdrop_url":      f"{BACK_SM}{bp}" if bp else None,
                "original_language": top.get("original_language", "en"),
            }
    except Exception:
        pass
    return None

_VOL_RE = re.compile(
    r'\bvol(?:ume)?\.?\s*(\d+)\b|\bpart\s+(\d+)\b',
    re.IGNORECASE)

def _vol_num(text: str) -> int | None:
    """Return the volume/part number from a title string, or None."""
    m = _VOL_RE.search(text or "")
    if m:
        return int(m.group(1) or m.group(2))
    return None

def _normalize_vol(title: str) -> str:
    """Canonicalise 'Vol 2' → 'Vol. 2' (TMDB's preferred format)."""
    return re.sub(r'\bvol(?:ume)?\s+(\d+)\b', r'Vol. \1', title,
                  flags=re.IGNORECASE)

def search_movie_candidates(title: str, year: str | None, api_key: str,
                            session: requests.Session | None = None) -> list[dict]:
    """Top-5 TMDB *movie* candidates (not just the first hit)."""
    if not api_key:
        return []
    s      = session or requests
    params = {"api_key": api_key, "query": title,
              "language": "en-US", "page": 1, "include_adult": False}
    if year:
        params["year"] = year
    try:
        r = s.get(f"{BASE}/search/movie", params=params, timeout=TIMEOUT)
        r.raise_for_status()
        out = []
        for top in r.json().get("results", [])[:5]:
            date = top.get("release_date", "")
            pp, bp = top.get("poster_path"), top.get("backdrop_path")
            out.append({
                "id": top["id"], "title": top["title"],
                "original_title": top.get("original_title", ""),
                "year": date[:4] if date else year,
                "thumb_url":    f"{THUMB}{pp}"   if pp else None,
                "backdrop_url": f"{BACK_SM}{bp}" if bp else None,
                "original_language": top.get("original_language", "en"),
                "media_type": "movie",
            })
        return out
    except Exception:
        return []

def search_movie_flexible(title: str, year: str | None, api_key: str,
                           session: requests.Session | None = None) -> dict | None:
    """Search TMDB with multiple fallback strategies.

    If the query title contains a volume/part number (e.g. "Vol 2"),
    any result whose title contains a *different* volume number is
    rejected — preventing Guardians Vol 2 → Vol 3 mismatches.
    """
    q_vol = _vol_num(title)
    norm  = _normalize_vol(title)

    # Build ordered search strategies: normalised title first, then raw,
    # then 4-word prefix as a last resort.
    strategies: list[tuple[str, str | None]] = [
        (norm, year), (norm, None),
        (title, year), (title, None),
    ]
    if len(title.split()) > 4:
        strategies.append((" ".join(title.split()[:4]), None))

    seen: set[int] = set()
    for t, y in strategies:
        if not t:
            continue
        r = _search(t, y, api_key, session)
        if not r:
            continue
        # De-duplicate by TMDB id
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        # Volume guard: reject if result has a *different* vol number
        if q_vol is not None:
            r_vol = _vol_num(r["title"])
            if r_vol is not None and r_vol != q_vol:
                continue   # wrong volume — try next strategy
        return r
    return None


def _search_tv(title: str, year: str | None, api_key: str,
               session: requests.Session | None = None) -> list[dict]:
    """Top TV-show candidates for a title (TMDB lists some 2-part TV films only here)."""
    if not api_key:
        return []
    s      = session or requests
    params = {"api_key": api_key, "query": title, "language": "en-US",
              "page": 1, "include_adult": False}
    if year:
        params["first_air_date_year"] = year
    try:
        r = s.get(f"{BASE}/search/tv", params=params, timeout=TIMEOUT)
        r.raise_for_status()
        out = []
        for top in r.json().get("results", [])[:5]:
            date = top.get("first_air_date", "")
            pp, bp = top.get("poster_path"), top.get("backdrop_path")
            out.append({
                "id": top["id"], "title": top["name"],
                "original_title": top.get("original_name", ""),
                "year": date[:4] if date else year,
                "thumb_url":    f"{THUMB}{pp}"   if pp else None,
                "backdrop_url": f"{BACK_SM}{bp}" if bp else None,
                "original_language": top.get("original_language", "en"),
                "media_type": "tv",
            })
        return out
    except Exception:
        return []

def search_series(titles: list[str], year: str | None, api_key: str,
                  session: requests.Session | None = None,
                  min_sim: float = 0.78) -> dict | None:
    """Best TV match across several candidate titles.  A result is only
    accepted if its (original) name actually resembles a candidate title, so
    a popular-but-unrelated show/film can never win."""
    best, best_s = None, 0.0
    for t in titles:
        for y in ([year, None] if year else [None]):
            for c in _search_tv(t, y, api_key, session):
                sim = max(title_similarity(t, c["title"]),
                          title_similarity(t, c["original_title"]))
                if sim > best_s:
                    best, best_s = c, sim
            if best_s >= 0.95:
                return best
    return best if best_s >= min_sim else None

def get_imdb_id(tmdb_id: int, api_key: str,
                session: requests.Session | None = None,
                media: str = "movie") -> str | None:
    if not api_key:
        return None
    s = session or requests
    try:
        url = (f"{BASE}/tv/{tmdb_id}/external_ids" if media == "tv"
               else f"{BASE}/movie/{tmdb_id}")
        r = s.get(url, params={"api_key": api_key}, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json().get("imdb_id")
    except Exception:
        return None

def get_runtime(tmdb_id: int, api_key: str, session: requests.Session | None = None,
                media: str = "movie") -> int | None:
    """A film's runtime in minutes (None for TV entries / when TMDB doesn't know)."""
    if not api_key or media == "tv":
        return None
    try:
        r = (session or requests).get(f"{BASE}/movie/{tmdb_id}", params={"api_key": api_key},
                                      timeout=TIMEOUT)
        r.raise_for_status()
        return int(r.json().get("runtime") or 0) or None
    except Exception:
        return None

def get_tv_runtime(tmdb_id: int, api_key: str,
                   session: requests.Session | None = None) -> dict | None:
    """{"episode": minutes, "episodes": how many} for a TV entry, or None when TMDB doesn't know.  Used to
    tell a standalone FILM from the TV show it was mistaken for: a 100-minute file is not a 54-minute episode."""
    if not api_key:
        return None
    try:
        r = (session or requests).get(f"{BASE}/tv/{tmdb_id}", params={"api_key": api_key}, timeout=TIMEOUT)
        r.raise_for_status()
        d = r.json()
        ep = [int(x) for x in (d.get("episode_run_time") or []) if x]
        mins = ep[0] if ep else int((d.get("last_episode_to_air") or {}).get("runtime") or 0)
        if not mins:
            return None
        return {"episode": mins, "episodes": int(d.get("number_of_episodes") or 0)}
    except Exception:
        return None


def _row(top: dict, media: str) -> dict:
    """One TMDB search / detail hit as the result dict the rest of Foyer passes around."""
    tv = media == "tv"
    date = (top.get("first_air_date") if tv else top.get("release_date")) or ""
    pp, bp = top.get("poster_path"), top.get("backdrop_path")
    return {
        "id": top["id"],
        "title": (top.get("name") if tv else top.get("title")) or "",
        "original_title": (top.get("original_name") if tv else top.get("original_title")) or "",
        "year": date[:4] if date else "",
        "thumb_url":    f"{THUMB}{pp}"   if pp else None,
        "backdrop_url": f"{BACK_SM}{bp}" if bp else None,
        "original_language": top.get("original_language", "en"),
        "media_type": media, "overview": top.get("overview", ""),
    }


def get_entry(tmdb_id: int, media: str, api_key: str,
              session: requests.Session | None = None) -> dict | None:
    """The result dict for one known TMDB id (a pasted link / id in the Fix match window), or None."""
    if not api_key:
        return None
    media = "tv" if media == "tv" else "movie"
    try:
        r = (session or requests).get(f"{BASE}/{media}/{int(tmdb_id)}",
                                      params={"api_key": api_key, "language": "en-US"}, timeout=TIMEOUT)
        r.raise_for_status()
        d = r.json()
        if not d.get("id"):
            return None
        out = _row(d, media)
        if media == "movie" and d.get("runtime"):
            out["runtime"] = int(d["runtime"])
        return out
    except Exception:
        return None


def find_imdb(imdb_id: str, api_key: str,
              session: requests.Session | None = None) -> dict | None:
    """The TMDB entry for an IMDb id (tt1234567); the movie when both exist."""
    if not api_key or not re.fullmatch(r"tt\d{5,}", imdb_id or ""):
        return None
    try:
        r = (session or requests).get(f"{BASE}/find/{imdb_id}", params={
            "api_key": api_key, "external_source": "imdb_id", "language": "en-US"}, timeout=TIMEOUT)
        r.raise_for_status()
        d = r.json()
        for key, media in (("movie_results", "movie"), ("tv_results", "tv")):
            for top in d.get(key) or []:
                if top.get("id"):
                    return _row(top, media)
    except Exception:
        pass
    return None


def search_many(query: str, year: str | None, api_key: str,
                session: requests.Session | None = None, limit: int = 10,
                include_tv: bool = False) -> list[dict]:
    """Up to `limit` movie matches for a free-text search (the 'Fix matches' window).  With include_tv the
    TV shows that match follow the films (the Fix match window offers them on request - TMDB files a few
    TV films only there)."""
    if not api_key or not (query or "").strip():
        return []
    s = session or requests
    out, seen = [], set()
    for y in ([year, None] if year else [None]):
        params = {"api_key": api_key, "query": query, "language": "en-US", "page": 1,
                  "include_adult": False}
        if y:
            params["year"] = y
        try:
            r = s.get(f"{BASE}/search/movie", params=params, timeout=TIMEOUT)
            r.raise_for_status()
            for top in r.json().get("results", []):
                if top["id"] in seen:
                    continue
                seen.add(top["id"])
                date = top.get("release_date", "")
                pp, bp = top.get("poster_path"), top.get("backdrop_path")
                out.append({
                    "id": top["id"], "title": top["title"],
                    "original_title": top.get("original_title", ""),
                    "year": date[:4] if date else "",
                    "thumb_url":    f"{THUMB}{pp}"   if pp else None,
                    "backdrop_url": f"{BACK_SM}{bp}" if bp else None,
                    "original_language": top.get("original_language", "en"),
                    "media_type": "movie", "overview": top.get("overview", ""),
                })
        except Exception:
            pass
        if len(out) >= limit:
            break
    out = out[:limit]
    if include_tv:
        seen_tv = set()
        for y in ([year, None] if year else [None]):
            params = {"api_key": api_key, "query": query, "language": "en-US", "page": 1,
                      "include_adult": False}
            if y:
                params["first_air_date_year"] = y
            try:
                r = s.get(f"{BASE}/search/tv", params=params, timeout=TIMEOUT)
                r.raise_for_status()
                for top in r.json().get("results", []):
                    if top["id"] not in seen_tv:
                        seen_tv.add(top["id"])
                        out.append(_row(top, "tv"))
            except Exception:
                pass
            if len(seen_tv) >= 5:
                break
    return out

def get_images(tmdb_id: int, api_key: str, movie_language: str = "en",
               session: requests.Session | None = None) -> tuple[list, list]:
    if not api_key:
        return [], []
    s          = session or requests
    lang_param = (f"{movie_language},en,null"
                  if movie_language not in ("en", "") else "en,null")
    try:
        r = s.get(f"{BASE}/movie/{tmdb_id}/images",
                  params={"api_key": api_key, "include_image_language": lang_param},
                  timeout=TIMEOUT)
        r.raise_for_status()
        data      = r.json()
        backdrops = [IMG_BASE + img["file_path"] for img in data.get("backdrops",[])[:2]]
        posters   = [IMG_BASE + img["file_path"] for img in data.get("posters",[])
                     if img.get("iso_639_1") in (movie_language,"en",None)]
        return backdrops, posters
    except Exception:
        return [], []


def get_images_full(tmdb_id: int, api_key: str, movie_language: str = "en",
                    session: requests.Session | None = None,
                    media: str = "movie") -> dict:
    """Backdrops, posters AND logos for a movie or TV show."""
    out = {"backdrops": [], "posters": [], "logos": []}
    if not api_key:
        return out
    s          = session or requests
    lang_param = (f"{movie_language},en,null"
                  if movie_language not in ("en", "") else "en,null")
    try:
        r = s.get(f"{BASE}/{'tv' if media == 'tv' else 'movie'}/{tmdb_id}/images",
                  params={"api_key": api_key, "include_image_language": lang_param},
                  timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        ok   = (movie_language, "en", None)
        out["backdrops"] = [IMG_BASE + i["file_path"] for i in data.get("backdrops", [])[:2]]
        out["posters"]   = [IMG_BASE + i["file_path"] for i in data.get("posters", [])
                            if i.get("iso_639_1") in ok]
        out["logos"]     = [IMG_BASE + i["file_path"] for i in data.get("logos", [])
                            if i.get("iso_639_1") in ok][:10]
    except Exception:
        pass
    return out


def alternative_titles(tmdb_id: int, api_key: str,
                       session: requests.Session | None = None,
                       media: str = "movie") -> list[str]:
    """Every alternative / translated title TMDB knows for this entry."""
    if not api_key:
        return []
    s = session or requests
    try:
        r = s.get(f"{BASE}/{'tv' if media == 'tv' else 'movie'}/{tmdb_id}/alternative_titles",
                  params={"api_key": api_key}, timeout=TIMEOUT)
        r.raise_for_status()
        d = r.json()
        rows = d.get("results") or d.get("titles") or []
        return [x["title"] for x in rows if x.get("title")]
    except Exception:
        return []
