"""
libmeta.py — library metadata (genre, runtime, rating, director, franchise) + collections.

No GUI code here.  Per-movie details are cached in  <movie folder>/metamedia/info.json
(so they travel with the USB drive); franchises in ~/.movie_organizer/collections.json.
"""
import json, re, time
from datetime import date
from pathlib import Path

import paths
import tmdb as T

VERSION   = 2
COLL_FILE = paths.data_dir() / "collections.json"
COLL_POST = paths.data_dir() / "collection_posters"
COLL_TTL  = 14 * 86400          # re-check franchises every 2 weeks (new sequels appear)
POSTER_W  = "https://image.tmdb.org/t/p/w185"


# ------------------------------------------------------------------ info.json

def read_info(folder):
    try:
        return json.loads((Path(folder) / "metamedia" / "info.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def write_info(folder, data):
    """Best effort - a read-only drive must never break anything."""
    try:
        d = Path(folder) / "metamedia"
        d.mkdir(exist_ok=True)
        (d / "info.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def write_details(folder, data):
    try:
        d = Path(folder) / "metamedia"
        d.mkdir(exist_ok=True)
        (d / "details.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def read_details(folder):
    try:
        return json.loads((Path(folder) / "metamedia" / "details.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def needs_update(meta, omdb_key=""):
    """True when this movie's cached info is missing or incomplete."""
    if not has_details(meta):
        return True
    return bool(omdb_key and meta.get("imdb_id") and "rt_checked" not in meta and not _omdb_dead)


def has_details(meta):
    return bool(meta) and meta.get("v") == VERSION and "genres" in meta


# ------------------------------------------------------------------ thumbnails
# Tiny pre-shrunk copies live in <movie>/metamedia/thumbs/ (NOT in posters/ or logos/, so the
# Media page never lists them).  The Library reads these instead of the big originals.

POSTER_SZ = (160, 240)
LOGO_SZ   = (120, 36)
_DARK     = (13, 17, 23)


def thumb_path(src, kind):
    src = Path(src)
    return src.parent.parent / "thumbs" / (f"poster_{src.stem}.jpg" if kind == "poster"
                                           else f"logo_{src.stem}.png")


def make_thumb(src, kind):
    """Render the small version from the original and save it.  -> PIL image | None"""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        pw, ph = POSTER_SZ
        lw0, lh0 = LOGO_SZ
        if kind == "poster":
            im = Image.open(src)
            try:    im.draft("RGB", (pw * 2, ph * 2))
            except Exception: pass
            img = im.convert("RGB").resize((pw, ph), Image.LANCZOS)
        else:
            im    = Image.open(src).convert("RGBA")
            ratio = im.width / max(im.height, 1)
            lw    = max(1, min(lw0, int(lh0 * ratio)))
            lhh   = max(1, min(lh0, int(lw0 / max(ratio, 0.01))))
            im    = im.resize((lw, lhh), Image.LANCZOS)
            bg    = Image.new("RGBA", (lw0, lh0), _DARK + (255,))
            bg.paste(im, ((lw0 - lw) // 2, (lh0 - lhh) // 2), im)
            img   = bg.convert("RGB")
    except Exception:
        return None
    try:
        tp = thumb_path(src, kind)
        tp.parent.mkdir(exist_ok=True)
        img.save(tp, "JPEG", quality=88) if kind == "poster" else img.save(tp, "PNG")
    except Exception:
        pass                                     # read-only drive: still usable this session
    return img


def load_thumb(src, kind):
    """Cached small image if it is present, readable and not older than the original;
    otherwise (re)create it.  -> RGB PIL image | None"""
    try:
        from PIL import Image
    except ImportError:
        return None
    src = Path(src)
    tp  = thumb_path(src, kind)
    try:
        if tp.exists() and tp.stat().st_mtime >= src.stat().st_mtime:
            im = Image.open(tp); im.load()
            want = POSTER_SZ if kind == "poster" else LOGO_SZ
            if im.size == want:
                return im.convert("RGB")
    except Exception:
        pass                                     # corrupt thumb -> rebuild below
    return make_thumb(src, kind)


def ensure_thumbs(folder):
    """Make sure every poster (and the first logo) has a valid thumbnail; drop orphans.
    -> number of thumbnails (re)created."""
    made = 0
    srcs = [(p, "poster") for p in sorted((Path(folder) / "metamedia" / "posters").glob("*.*"))[:8]]
    logos = sorted((Path(folder) / "metamedia" / "logos").glob("*.*"))
    if logos:
        srcs.append((logos[0], "logo"))
    keep = set()
    for src, kind in srcs:
        tp = thumb_path(src, kind)
        keep.add(tp.name)
        ok = False
        try:
            from PIL import Image
            if tp.exists() and tp.stat().st_mtime >= src.stat().st_mtime:
                im = Image.open(tp); im.load()
                ok = im.size == (POSTER_SZ if kind == "poster" else LOGO_SZ)
        except Exception:
            ok = False
        if not ok and make_thumb(src, kind) is not None:
            made += 1
    tdir = Path(folder) / "metamedia" / "thumbs"
    if tdir.exists():
        for f in tdir.iterdir():
            if f.name not in keep:
                try: f.unlink()
                except OSError: pass
    return made


# ------------------------------------------------------------------ TMDB

def _get(path, key, session, **params):
    params["api_key"] = key
    r = session.get(f"{T.BASE}{path}", params=params, timeout=T.TIMEOUT)
    r.raise_for_status()
    return r.json()


_omdb_dead = False        # set once OMDb says the daily limit / key is bad: stop asking this session


def fetch_omdb(imdb_id, key, session):
    """Rotten Tomatoes %, IMDb rating, Metascore via OMDb (free key: omdbapi.com).
    -> dict | {} when the film has no such data | None when OMDb could not be asked."""
    global _omdb_dead
    if not (imdb_id and key) or _omdb_dead:
        return None
    try:
        r = session.get("https://www.omdbapi.com/", params={"i": imdb_id, "apikey": key},
                        timeout=T.TIMEOUT)
        d = r.json()
    except Exception:
        return None
    if d.get("Response") == "False":
        if re.search(r"limit|invalid api key|no api key", str(d.get("Error", "")), re.I):
            _omdb_dead = True
        return None if _omdb_dead else {}
    out = {}
    for rt in d.get("Ratings", []):
        if rt.get("Source") == "Rotten Tomatoes":
            m = re.match(r"(\d+)%", rt.get("Value", ""))
            if m:
                out["rt"] = int(m.group(1))
    try:    out["imdb_rating"] = float(d["imdbRating"])
    except Exception: pass
    try:    out["metascore"] = int(d["Metascore"])
    except Exception: pass
    return out


def _certification(d, media):
    try:
        if media == "movie":
            for c in d["release_dates"]["results"]:
                if c["iso_3166_1"] in ("US", "GB"):
                    for rd in c["release_dates"]:
                        if rd.get("certification"):
                            return rd["certification"]
        else:
            for c in d["content_ratings"]["results"]:
                if c["iso_3166_1"] in ("US", "GB") and c.get("rating"):
                    return c["rating"]
    except Exception:
        pass
    return ""


def fetch_details(tmdb_id, media, key, session):
    """-> (info, details).  info = what the Library shows/sorts by (info.json);
    details = description, cast, etc. stored for later use (details.json)."""
    media = "tv" if media == "tv" else "movie"
    extra = "credits,external_ids," + ("release_dates" if media == "movie" else "content_ratings")
    d = _get(f"/{media}/{tmdb_id}", key, session, language="en-US", append_to_response=extra)
    crew = (d.get("credits") or {}).get("crew") or []
    if media == "movie":
        director = ", ".join(dict.fromkeys(c["name"] for c in crew if c.get("job") == "Director"))
        runtime  = d.get("runtime") or None
        date_s   = d.get("release_date") or ""
        title    = d.get("title")
    else:
        director = ", ".join(c["name"] for c in (d.get("created_by") or []))
        rts      = d.get("episode_run_time") or []
        runtime  = (rts[0] if rts else (d.get("last_episode_to_air") or {}).get("runtime")) or None
        date_s   = d.get("first_air_date") or ""
        title    = d.get("name")
    col  = d.get("belongs_to_collection") or None
    imdb = (d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id") or ""
    info = {
        "v": VERSION, "tmdb_id": d["id"], "imdb_id": imdb, "media": media, "title": title,
        "year": date_s[:4], "genres": [g["name"] for g in d.get("genres", [])],
        "runtime": runtime, "rating": round(d.get("vote_average") or 0, 1) or None,
        "votes": d.get("vote_count") or 0, "director": director,
        "language": d.get("original_language"),
        "collection": ({"id": col["id"], "name": col["name"]} if col else None),
    }
    details = {
        "v": 1, "tmdb_id": d["id"], "imdb_id": imdb, "title": title,
        "original_title": d.get("original_title") or d.get("original_name"),
        "tagline": d.get("tagline") or "", "overview": d.get("overview") or "",
        "release_date": date_s, "status": d.get("status"),
        "certification": _certification(d, media),
        "cast": [{"name": c["name"], "character": c.get("character", "")}
                 for c in ((d.get("credits") or {}).get("cast") or [])[:12]],
        "directors": director,
        "countries": [c.get("name") for c in d.get("production_countries", [])],
        "languages": [l.get("english_name") for l in d.get("spoken_languages", [])],
        "companies": [c.get("name") for c in d.get("production_companies", [])][:6],
        "budget": d.get("budget"), "revenue": d.get("revenue"),
        "homepage": d.get("homepage") or "",
    }
    return info, details


def _imdb_from_shortcut(folder):
    for name in ("Open on IMDB.url", "Open on IMDB.html"):
        try:
            m = re.search(r"tt\d{6,}", (Path(folder) / name).read_text(encoding="utf-8", errors="ignore"))
            if m:
                return m.group(0)
        except Exception:
            pass
    return None


def resolve_id(folder, title, year, key, session, matcher=None):
    """-> (tmdb_id, media) or None.  info.json -> IMDB shortcut -> confident title match."""
    info = read_info(folder)
    if info and info.get("tmdb_id"):
        return info["tmdb_id"], info.get("media", "movie")
    imdb = _imdb_from_shortcut(folder)
    if imdb:
        try:
            r = _get(f"/find/{imdb}", key, session, external_source="imdb_id")
            if r.get("movie_results"):
                return r["movie_results"][0]["id"], "movie"
            if r.get("tv_results"):
                return r["tv_results"][0]["id"], "tv"
        except Exception:
            pass
    if matcher is not None:
        try:
            res, _note = matcher.match([title], year or None, deep=False)
        except Exception:
            res = None
        if res:
            return res["id"], res.get("media_type", "movie")
    return None


def meta_valid(folder, tmdb_id):
    i, d = read_info(folder), read_details(folder)
    return bool(has_details(i) and i.get("tmdb_id") == tmdb_id and d and d.get("tmdb_id") == tmdb_id)


def ensure_meta(folder, tmdb_id, media, key, session, omdb_key=""):
    """Used by the organizer run: (re)create info.json + details.json when they are missing,
    unreadable, outdated or belong to another film.  -> "ok" | "written" | "failed" """
    if meta_valid(folder, tmdb_id):
        i = read_info(folder)
        if omdb_key and i.get("imdb_id") and "rt_checked" not in i and not _omdb_dead:
            o = fetch_omdb(i["imdb_id"], omdb_key, session)
            if o is not None:
                i.update(o); i["rt_checked"] = True; write_info(folder, i)
                return "written"
        return "ok"
    try:
        meta, details = fetch_details(tmdb_id, media, key, session)
    except Exception:
        return "failed"
    o = fetch_omdb(meta.get("imdb_id"), omdb_key, session)
    if o is not None:
        meta.update(o); meta["rt_checked"] = True
    write_info(folder, meta)
    write_details(folder, details)
    return "written"


def get_meta(folder, title, year, key, session, matcher=None, refresh=False, omdb_key=""):
    """Cached details for one folder, fetching + caching when needed."""
    info = read_info(folder)
    if has_details(info) and not refresh:
        if omdb_key and info.get("imdb_id") and "rt_checked" not in info and not _omdb_dead:
            o = fetch_omdb(info["imdb_id"], omdb_key, session)      # add Tomatometer only
            if o is not None:
                info.update(o); info["rt_checked"] = True
                write_info(folder, info)
        return info
    rid = (info["tmdb_id"], info.get("media", "movie")) if info and info.get("tmdb_id") \
          else resolve_id(folder, title, year, key, session, matcher)
    if not rid:
        return info if has_details(info) else None
    try:
        meta, details = fetch_details(rid[0], rid[1], key, session)
    except Exception:
        return info if has_details(info) else None
    o = fetch_omdb(meta.get("imdb_id"), omdb_key, session)
    if o is not None:
        meta.update(o); meta["rt_checked"] = True
    write_info(folder, meta)
    write_details(folder, details)
    return meta


# ------------------------------------------------------------------ collections

def _load_colls():
    try:
        return json.loads(COLL_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_colls(d):
    try:
        COLL_FILE.parent.mkdir(parents=True, exist_ok=True)
        COLL_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def get_collections(cids, key, session, force=False):
    """{cid: {"id","name","parts":[{id,title,year,release,poster_path}]}} (cached 14 days)."""
    cache, out, dirty = _load_colls(), {}, False
    for cid in cids:
        hit = cache.get(str(cid))
        if hit and not force and time.time() - hit.get("t", 0) < COLL_TTL:
            out[cid] = hit
            continue
        try:
            d = _get(f"/collection/{cid}", key, session, language="en-US")
        except Exception:
            if hit:
                out[cid] = hit              # offline: stale data beats none
            continue
        parts = [{"id": p["id"], "title": p.get("title") or p.get("original_title") or "?",
                  "year": (p.get("release_date") or "")[:4], "release": p.get("release_date") or "",
                  "poster_path": p.get("poster_path")} for p in d.get("parts", [])]
        parts.sort(key=lambda p: (p["release"] or "9999", p["id"]))
        out[cid] = cache[str(cid)] = {"id": cid, "name": d.get("name") or "Collection",
                                      "parts": parts, "t": time.time()}
        dirty = True
    if dirty:
        _save_colls(cache)
    return out


def missing_parts(coll, owned_ids, today=None):
    """Released films of a franchise that are not in the library."""
    today = today or date.today().isoformat()
    return [p for p in coll["parts"]
            if p["id"] not in owned_ids and p["release"] and p["release"] <= today]


def ensure_poster(part, session):
    """Greyed-out, dimmed poster for a missing film (cached).  -> Path | None"""
    if not part.get("poster_path"):
        return None
    dest = COLL_POST / f"{part['id']}.jpg"
    if dest.exists():
        return dest
    try:
        from PIL import Image, ImageEnhance
        import io
        r = session.get(POSTER_W + part["poster_path"], timeout=T.TIMEOUT)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("L").convert("RGB")
        im = ImageEnhance.Brightness(im).enhance(0.45)
        COLL_POST.mkdir(parents=True, exist_ok=True)
        im.save(dest, "JPEG", quality=85)
        return dest
    except Exception:
        return None


# ------------------------------------------------------------------ suggestions
# "Suggested for you": TMDB's own "if you liked X" lists for a sample of the films you have,
# merged and ranked (films that come up for several of your films rise to the top).

REC_FILE = paths.data_dir() / "recommendations.json"
REC_POST = paths.data_dir() / "suggest_posters"
REC_TTL  = 21 * 86400
REC_POSTER_W = "https://image.tmdb.org/t/p/w342"


def _norm_title(t):
    return re.sub(r"[^a-z0-9]+", "", (t or "").lower())


def pick_seeds(movies, mark_fn=None, n=36, today=None):
    """The films whose recommendations are used: My List and Watched first, then your best rated.
    Near-ties rotate week by week so the row stays fresh."""
    week = (today or date.today()).isocalendar()[1]
    scored = []
    for m in movies:
        meta = m.get("meta") or {}
        if not meta.get("tmdb_id") or meta.get("media") == "tv":
            continue
        w = 1.0
        if mark_fn:
            w += 2.0 * bool(mark_fn(m, "list")) + 1.5 * bool(mark_fn(m, "watched"))
        r = meta.get("imdb_rating") or meta.get("rating") or 0
        w += 0.8 if r >= 7.5 else 0.3 if r >= 7 else 0
        w += ((meta["tmdb_id"] * 2654435761 + week * 40503) % 1000) / 1000 * 1.2
        scored.append((w, m))
    scored.sort(key=lambda t: -t[0])
    return [(m, round(w, 3)) for w, m in scored[:n]]


def fetch_recommendations(tmdb_id, key, session, cache, force=False):
    """TMDB 'recommendations' for one film (cached 3 weeks).  -> list of dicts, or None if offline."""
    hit = cache.get(str(tmdb_id))
    if hit and not force and time.time() - hit.get("t", 0) < REC_TTL:
        return hit["r"]
    try:
        d = _get(f"/movie/{tmdb_id}/recommendations", key, session, language="en-US")
    except Exception:
        return hit["r"] if hit else None
    rows = [{"id": r["id"], "title": r.get("title") or r.get("original_title") or "?",
             "release": r.get("release_date") or "", "poster_path": r.get("poster_path"),
             "vote": r.get("vote_average") or 0, "votes": r.get("vote_count") or 0,
             "adult": bool(r.get("adult"))} for r in d.get("results", [])[:20]]
    cache[str(tmdb_id)] = {"t": time.time(), "r": rows}
    return rows


def suggestions(movies, key, session, mark_fn=None, exclude_ids=(), limit=40, workers=4, today=None):
    """Films you don't have, best first.  Each: {kind, title, year, tmdb_id, poster_path, vote, because}."""
    from concurrent.futures import ThreadPoolExecutor
    today_s = (today or date.today()).isoformat()
    owned = {(m.get("meta") or {}).get("tmdb_id") for m in movies if m.get("meta")} | set(exclude_ids)
    owned_titles = set()
    for m in movies:
        owned_titles.add((_norm_title((m.get("meta") or {}).get("title") or m.get("title")), str(m.get("year") or "")))
    seeds = pick_seeds(movies, mark_fn, today=today)
    try:
        cache = json.loads(REC_FILE.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(lambda sw: fetch_recommendations(sw[0]["meta"]["tmdb_id"], key, session, cache), seeds))
    try:
        REC_FILE.parent.mkdir(parents=True, exist_ok=True)
        REC_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    score, best, info = {}, {}, {}
    for (m, w), rows in zip(seeds, results):
        for rank, r in enumerate(rows or []):
            rid = r["id"]
            if (rid in owned or r["adult"] or not r["poster_path"] or r["votes"] < 200
                    or r["vote"] < 6.0 or not r["release"] or r["release"] > today_s):
                continue
            if (_norm_title(r["title"]), r["release"][:4]) in owned_titles:
                continue                                   # same film, just not matched to a TMDB id yet
            c = w * (1 - rank / 25)
            score[rid] = score.get(rid, 0) + c
            info[rid] = r
            if c > best.get(rid, (0, ""))[0]:
                best[rid] = (c, (m.get("meta") or {}).get("title") or m["title"])
    ranked = sorted(score, key=lambda i: -score[i] * (0.7 + info[i]["vote"] / 10))
    return [{"kind": "suggest", "title": info[i]["title"], "year": info[i]["release"][:4], "tmdb_id": i,
             "poster_path": info[i]["poster_path"], "vote": info[i]["vote"], "because": best[i][1]}
            for i in ranked[:limit]]


def ensure_suggest_poster(item, session):
    """Normal-colour poster for a suggested film (cached).  -> Path | None"""
    dest = REC_POST / f"{item['tmdb_id']}.jpg"
    if dest.exists():
        return dest
    try:
        r = session.get(REC_POSTER_W + item["poster_path"], timeout=T.TIMEOUT)
        r.raise_for_status()
        REC_POST.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)
        return dest
    except Exception:
        return None


# ------------------------------------------------------------------ view building

def build_collections_view(movies, colls, standalone_sorted, passes, only_incomplete,
                           posters=None, today=None):
    """Flat list of grid items: headers, owned movies, greyed 'missing' placeholders.

    movies            every movie in the library (meta attached where known)
    colls             {cid: collection}
    standalone_sorted movies (already filtered + sorted) used for the 'Standalone' section
    passes            fn(movie) -> bool, the user's current filters
    """
    posters = posters or {}
    owned_ids = {m["meta"]["tmdb_id"] for m in movies if m.get("meta")}
    groups = {}
    for m in movies:
        c = (m.get("meta") or {}).get("collection")
        if c and c["id"] in colls and len(colls[c["id"]]["parts"]) > 1:
            groups.setdefault(c["id"], []).append(m)

    items, in_group = [], set()
    for cid in sorted(groups, key=lambda i: re.sub(r"^the ", "", colls[i]["name"].lower())):
        coll, owned = colls[cid], groups[cid]
        miss = missing_parts(coll, owned_ids, today)
        for m in owned:
            in_group.add(id(m))
        if not any(passes(m) for m in owned):
            continue
        if only_incomplete and not miss:
            continue
        have, total = len(owned), len(owned) + len(miss)
        entries = [(m["year"] or "9999", 0, m) for m in owned]
        for p in miss:
            entries.append((p["year"] or "9999", 1, {
                "kind": "missing", "title": p["title"], "year": p["year"], "folder": None,
                "poster": posters.get(p["id"]), "logo": None, "tmdb_id": p["id"]}))
        entries.sort(key=lambda e: (e[0], e[1]))
        items.append({"kind": "header", "title": coll["name"], "have": have, "total": total,
                      "complete": not miss,
                      "missing": ", ".join(f"{p['title']} ({p['year']})" if p["year"] else p["title"]
                                           for p in miss)})
        items.extend(e[2] for e in entries)

    return items


def missing_report(movies, colls, today=None):
    """Rows for export: [(collection, title, year, tmdb_url)] for every incomplete franchise."""
    owned_ids = {m["meta"]["tmdb_id"] for m in movies if m.get("meta")}
    seen, rows = set(), []
    for m in movies:
        c = (m.get("meta") or {}).get("collection")
        if not c or c["id"] in seen or c["id"] not in colls:
            continue
        seen.add(c["id"])
        for p in missing_parts(colls[c["id"]], owned_ids, today):
            rows.append((colls[c["id"]]["name"], p["title"], p["year"],
                         f"https://www.themoviedb.org/movie/{p['id']}"))
    rows.sort(key=lambda r: (r[0].lower(), r[2]))
    return rows
