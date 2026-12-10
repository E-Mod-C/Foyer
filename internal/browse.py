"""
artsrc.py — everything fanart.tv and TMDB offer for one title, what is already saved, and downloads.

No GUI code here (artbrowser.py is the popup).

  fetch_all()      -> every image either service lists, grouped by category
  local_index()    -> perceptual hashes of the images already in <movie>/metamedia/<category>/
  find_saved()     -> is this remote image already one of those files?
  download()       -> save one remote image as metamedia/<category>/<category>N.ext
  record()         -> remember which URL a saved file came from (also called by the Organizer)

Saved files get a recorded source URL in metamedia/sources.json, so images saved from now on are
recognised exactly.  Files saved before that existed are recognised by what they look like (a small
perceptual hash), which works across sizes and sources.
"""
import hashlib, json, os, threading
from pathlib import Path

import requests

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:                       # pragma: no cover
    HAS_PIL = False

TMDB_API   = "https://api.themoviedb.org/3"
TMDB_IMG   = "https://image.tmdb.org/t/p/"
FANART_API = "https://webservice.fanart.tv/v3/movies"
TIMEOUT    = 12
IMG_EXT    = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# key (= folder name inside metamedia/), label.   "thumbs" is NOT used: libmeta keeps its own there.
CATS = (("posters", "Posters"), ("backgrounds", "Backdrops"), ("logos", "Logos"),
        ("banners", "Banners"), ("clearart", "Clear art"), ("discs", "Discs"))
CAT_LABEL = dict(CATS)

_FANART_MAP = (("hdmovielogo", "logos"), ("movielogo", "logos"), ("movieposter", "posters"),
               ("moviebackground", "backgrounds"), ("moviebanner", "banners"),
               ("moviethumb", "backgrounds"), ("hdmovieclearart", "clearart"),
               ("movieart", "clearart"), ("moviedisc", "discs"))
_TMDB_MAP = (("posters", "posters", "w342"), ("backdrops", "backgrounds", "w300"),
             ("logos", "logos", "w300"))

_lock = threading.Lock()


def _https(u):
    return "https://" + u[7:] if u.startswith("http://") else u


def _norm(u):
    """Key for comparing URLs (scheme and case don't matter)."""
    return (u or "").split("://", 1)[-1].split("?")[0].lower()


# --------------------------------------------------------------------------- fetching
def fetch_all(tmdb_id, tmdb_key="", fanart_key="", media="movie", session=None):
    """-> {"items": {category: [item, ...]}, "notes": [str]}

    item = {"id", "src": "fanart"|"tmdb", "cat", "url", "preview", "lang" ('' = no language),
            "likes", "w", "h", "score"}
    """
    s = session or requests
    items = {c: [] for c, _ in CATS}
    notes = []

    # ---- fanart.tv (keyed by TMDB movie id; no TV support in this endpoint) ----
    if media == "tv":
        notes.append("fanart.tv has no artwork for TV entries here - showing TMDB only.")
    elif not fanart_key:
        notes.append("Add a fanart.tv API key in Settings to see its artwork.")
    else:
        try:
            r = s.get(f"{FANART_API}/{tmdb_id}", params={"api_key": fanart_key}, timeout=TIMEOUT)
            if r.status_code == 404:
                notes.append("fanart.tv has no artwork for this title.")
            else:
                r.raise_for_status()
                data, seen = r.json(), set()
                for key, cat in _FANART_MAP:
                    for x in data.get(key) or []:
                        url = _https(x.get("url") or "")
                        if not url or url in seen:
                            continue
                        seen.add(url)
                        lang = x.get("lang") or ""
                        items[cat].append({
                            "id": "f:" + str(x.get("id") or url), "src": "fanart", "cat": cat,
                            "url": url, "preview": url.replace("/fanart/", "/preview/", 1),
                            "lang": "" if lang in ("00", "") else lang,
                            "likes": int(x.get("likes", 0) or 0), "w": 0, "h": 0, "score": 0.0})
                for cat in items:
                    items[cat].sort(key=lambda i: (i["src"] != "fanart", -i["likes"]))
        except Exception as e:
            notes.append(f"fanart.tv request failed ({type(e).__name__}).")

    # ---- TMDB (all languages) ----
    if not tmdb_key:
        notes.append("Add a TMDB API key in Settings to see TMDB artwork.")
    else:
        try:
            r = s.get(f"{TMDB_API}/{'tv' if media == 'tv' else 'movie'}/{tmdb_id}/images",
                      params={"api_key": tmdb_key}, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()
            for key, cat, size in _TMDB_MAP:
                rows = [x for x in data.get(key) or []
                        if x.get("file_path") and not x["file_path"].lower().endswith(".svg")]
                rows.sort(key=lambda x: (-(x.get("vote_average") or 0), -(x.get("vote_count") or 0)))
                for x in rows:
                    fp = x["file_path"]
                    items[cat].append({
                        "id": "t:" + fp, "src": "tmdb", "cat": cat,
                        "url": TMDB_IMG + "original" + fp, "preview": TMDB_IMG + size + fp,
                        "lang": x.get("iso_639_1") or "", "likes": 0,
                        "w": int(x.get("width") or 0), "h": int(x.get("height") or 0),
                        "score": float(x.get("vote_average") or 0)})
        except Exception as e:
            notes.append(f"TMDB request failed ({type(e).__name__}).")
    return {"items": items, "notes": notes}


# --------------------------------------------------------------------------- what's saved
def meta_dir(folder):
    return Path(folder) / "metamedia"


def local_files(folder):
    """{category: [Path, ...]} for the images already in metamedia/."""
    out = {}
    for cat, _ in CATS:
        out[cat] = []
        # "landscape" was a separate folder in an earlier version: it counts as backdrops now
        for sub in (cat, "landscape") if cat == "backgrounds" else (cat,):
            try:
                out[cat] += sorted(p for p in (meta_dir(folder) / sub).iterdir()
                                   if p.is_file() and p.suffix.lower() in IMG_EXT and not p.name.startswith("."))
            except OSError:
                pass
    return out


def dhash(im, n=16):
    """n*n-bit difference hash: survives resizing, re-compression and a different source."""
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        base = Image.new("RGBA", im.size, (128, 128, 128, 255))
        im = Image.alpha_composite(base, im)
    g = im.convert("L").resize((n + 1, n), Image.BILINEAR)
    px = list(g.getdata())
    bits = 0
    for y in range(n):
        row = px[y * (n + 1): (y + 1) * (n + 1)]
        for x in range(n):
            bits = (bits << 1) | (1 if row[x] > row[x + 1] else 0)
    return bits


def _dist(a, b):
    return bin(a ^ b).count("1")


def local_index(folder):
    """[(category, Path, hash)] for every saved image (can take a moment: run off the UI thread)."""
    out = []
    if not HAS_PIL:
        return out
    for cat, files in local_files(folder).items():
        for p in files:
            try:
                with Image.open(p) as im:
                    try: im.draft("RGB", (128, 128))
                    except Exception: pass
                    out.append((cat, p, dhash(im)))
            except Exception:
                continue
    return out


def _sources_path(folder):
    return meta_dir(folder) / "sources.json"


def load_sources(folder):
    """{"posters/posters2.jpg": url, ...} (only entries whose file still exists)."""
    try:
        d = json.loads(_sources_path(folder).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {k: v for k, v in d.items() if (meta_dir(folder) / k).exists()}


def record(folder_or_meta, cat, filename, url):
    """Remember where a saved file came from.  Accepts the movie folder or its metamedia folder."""
    try:
        base = Path(folder_or_meta)
        if base.name != "metamedia":
            base = base / "metamedia"
        p = base / "sources.json"
        with _lock:
            try: d = json.loads(p.read_text(encoding="utf-8"))
            except Exception: d = {}
            d[f"{cat}/{filename}"] = url
            p.write_text(json.dumps(d, indent=1), encoding="utf-8")
    except Exception:
        pass


def find_saved(item, folder, index, sources, preview_img=None, max_dist=8):
    """The saved file this remote image corresponds to, or None."""
    want = _norm(item["url"])
    for rel, url in sources.items():
        if _norm(url) == want:
            return meta_dir(folder) / rel
    if preview_img is not None and HAS_PIL:
        try:
            h = dhash(preview_img)
        except Exception:
            return None
        best = None
        for cat, p, ph in index:
            if cat != item["cat"]:
                continue
            d = _dist(h, ph)
            if d <= max_dist and (best is None or d < best[0]):
                best = (d, p)
        if best:
            return best[1]
    return None


# --------------------------------------------------------------------------- downloading
def _md5(p):
    try:
        return hashlib.md5(Path(p).read_bytes()).hexdigest()
    except OSError:
        return None


def download(item, folder, session=None):
    """Save one remote image into metamedia/<category>/.  -> (status, Path|None)
    status: "saved" | "exists" (identical file already there) | "failed"."""
    s = session or requests
    cat = item["cat"]
    d = meta_dir(folder) / cat
    tmp = d / ".tmp_dl"
    try:
        d.mkdir(parents=True, exist_ok=True)
        r = s.get(item["url"], timeout=25, stream=True)
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(16384):
                if chunk:
                    f.write(chunk)
        if tmp.stat().st_size < 200:
            raise ValueError("empty download")
        if HAS_PIL:
            with Image.open(tmp) as im:
                im.verify()
        h = _md5(tmp)
        for p in d.iterdir():
            if p.is_file() and not p.name.startswith(".") and _md5(p) == h:
                tmp.unlink(missing_ok=True)
                record(folder, cat, p.name, item["url"])
                return "exists", p
        ext = Path(item["url"].split("?")[0]).suffix.lower()
        ext = ext if ext in IMG_EXT else ".jpg"
        used = {p.stem for p in d.iterdir() if p.is_file()}
        i = 1
        while f"{cat}{i}" in used:
            i += 1
        dest = d / f"{cat}{i}{ext}"
        os.replace(tmp, dest)
        record(folder, cat, dest.name, item["url"])
        return "saved", dest
    except Exception:
        try: tmp.unlink()
        except OSError: pass
        return "failed", None
