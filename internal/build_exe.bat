"""
browse.py — Browse / Discover page  (YTS API)

Horizontal-scrolling poster rows like the Home page, populated from the YTS
public API.  The rows are built from your library's taste profile:

  * "Recommended for you" — searches for films similar to your favourites
  * Per-genre rows for your top 3-4 genres
  * "Top 100 · most seeded" — the 100 films with the most seeds on YTS (see _seed_rank)
  * Per-director rows for your top 2-3 directors
  * "Top rated", "Fan favourites", "Best in 4K", "New releases"
  * "Because you watched [film]" rows — the YTS equivalent of TMDB recs:
    we search for films that share the same genre+decade as your best films

Films you already own are left out of these rows (they only appear, greyed, in search results).
Each row asks YTS for as many pages as it takes to find ROW_MORE + its old size films you do NOT own.

The API base URL is configurable in Settings.
"""
import io, math, queue, random, re, threading, time, traceback, tkinter as tk, webbrowser
from collections import Counter
from tkinter import ttk

import requests

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

import theme, moviedialog, userdata, ytsapi, franchises, ytssheet

try:
    import paths
    ytsapi.use_cache_dir(paths.data_dir())
except Exception:
    pass

BG    = theme.BG
CARD  = theme.CARD
TEXT  = theme.TEXT
DIM   = theme.DIM
FAINT = theme.FAINT
BRAND = theme.BRAND

DEFAULT_API = "https://yts.pw/api/v2"

PAGE       = 50        # YTS's biggest page
ROW_MORE   = 30        # every row shows this many more films than it used to
MAX_PAGES  = 5         # most pages one row may ask for while it looks for films you don't own

GAP, PADX  = 10, 36
HEAD_H     = 46
ROW_GAP    = 38
RADIUS     = 6

GENRES = [
    "Action", "Adventure", "Animation", "Biography", "Comedy", "Crime",
    "Documentary", "Drama", "Family", "Fantasy", "Film-Noir", "History",
    "Horror", "Music", "Musical", "Mystery", "Romance", "Sci-Fi",
    "Sport", "Thriller", "War", "Western",
]

# ── helpers ─────────────────────────────────────────────────────────────

class _NeedNet(Exception):
    """A row can't be answered from the cache alone."""


class _Pool:
    """Worker threads that never keep the program alive when the window closes."""

    def __init__(self, workers, name):
        self._q = queue.PriorityQueue()
        self._n = 0
        for i in range(workers):
            threading.Thread(target=self._run, name=f"{name}{i}", daemon=True).start()

    def _run(self):
        while True:
            _prio, _n, fn, args = self._q.get()
            try:
                fn(*args)
            except Exception:
                pass

    def submit(self, fn, *args, prio=0):
        """Lower prio runs first; equal prios run in the order they were submitted."""
        self._n += 1
        self._q.put((prio, self._n, fn, args))


def _edge_color():
    t, k = ((0, 0, 0), 0.16) if theme.LIGHT else ((255, 255, 255), 0.20)
    return tuple(int(c + (x - c) * k) for c, x in zip(theme.BG_RGB, t))


def _add_edge(im, r):
    w, h = im.size
    S = 4
    m = Image.new("L", (w * S, h * S), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=r * S, fill=255)
    d.rounded_rectangle([S, S, w * S - 1 - S, h * S - 1 - S], radius=max(r - 1, 0) * S, fill=0)
    m = m.resize((w, h), Image.LANCZOS)
    return Image.composite(Image.new("RGB", (w, h), _edge_color()), im, m)


def _smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


# ── taste profile ───────────────────────────────────────────────────────

def _build_profile(movies):
    """Analyse the user's library to work out what they like."""
    genres = Counter()
    directors = Counter()
    decades = Counter()
    titles = []        # (title, year, genres, rating) for "because you watched" rows

    for m in movies:
        meta = m.get("meta") or {}
        for g in meta.get("genres") or []:
            genres[g] += 1
        d = meta.get("director") or ""
        if d:
            for one in re.split(r"[,/&]", d):
                one = one.strip()
                if one:
                    directors[one] += 1
        yr = m.get("year") or meta.get("year")
        if yr:
            try:
                decades[int(yr) // 10 * 10] += 1
            except (ValueError, TypeError):
                pass
        rating = meta.get("imdb_rating") or meta.get("rating") or 0
        scored = rating
        if userdata.has("list", m):
            scored += 2
        if userdata.has("watched", m):
            scored += 1
        title = meta.get("title") or m.get("title", "")
        gs = meta.get("genres") or []
        titles.append((title, yr, gs, scored))

    top_genres = [g for g, _c in genres.most_common(6)]
    top_directors = [d for d, _c in directors.most_common(4)]
    top_decades = [d for d, _c in decades.most_common(3)]

    # pick the best 6 films for "because you watched" rows
    titles.sort(key=lambda t: -t[3])
    seed_films = titles[:6]

    return {
        "genres": top_genres,
        "directors": top_directors,
        "decades": top_decades,
        "seeds": seed_films,
        "all_titles": {t[0].lower() for t in titles},
    }


# ══════════════════════════════════════════════════════════════════════ #
#  BrowsePage                                                            #
# ══════════════════════════════════════════════════════════════════════ #

class BrowsePage(tk.Frame):
    """Horizontal scrolling poster rows, populated from the YTS API and
    personalised to the user's library."""

    SPEED, GLIDE_MS = 0.4, 40.0

    def __init__(self, parent, library=None, get_cfg=None):
        super().__init__(parent, bg=BG)
        self._lib = library
        self._get_cfg = get_cfg or (lambda: {})
        self.on_download = None        # set by the app: called after a film was sent to qBittorrent

        # row data
        self._rows = []
        self._rows_built = False
        self._display = []
        self._own_ids, self._own_titles, self._own_cache = set(), {}, {}   # what the library already has
        self._own_gen = 0                                                   # counts library changes

        # images
        self.PW, self.PH = 160, 240
        self._photos = {}           # (url, pw) -> PhotoImage
        self._pil    = {}           # (url, pw) -> PIL Image
        self._grey   = {}           # (url, pw) -> PhotoImage, the greyed copy used for films you own
        self._gpil   = {}           # (url, pw) -> PIL Image of the same
        self._own_pill = None
        self._pending = set()
        self._failed = set()        # posters that would not download - not retried
        self._done = queue.Queue()
        self._ex = _Pool(6, "yts_img")
        self._rows_refs = []

        # layout
        self._W = self._H = 0
        self._total_h = 0
        self._target = 0.0
        self._anim_job = None
        self._anim_t = 0.0
        self._layout_job = None
        self._rows_job = None

        # hover
        self._hover = None          # (ri, i)
        self._hover_row = None
        self._pop_job = None
        self._pop_ref = None
        self._chevs = []
        self._poster_boxes = []

        # search
        self._search_var = tk.StringVar()
        self._search_job = None
        self._search_rows = []
        self._search_seq = 0
        self._sres = None                       # the running / finished search (None = not searching)
        self._searching = threading.Event()     # while set, the Browse rows wait their turn behind the search
        self._sheet = None                      # the open film sheet

        # API: rows are fetched strictly one after another (YTS rate-limits bursts);
        # a second single worker keeps searches from waiting behind the rows
        self._api_ex = _Pool(1, "yts_rows")
        self._srch_ex = _Pool(1, "yts_search")
        self._fetch_active = set()
        self._owner = {}                        # film id -> index of the row that shows it (see _claim)
        self._seen_lock = threading.Lock()

        self._build()
        self.after(20, self._pump)

    @property
    def _api_base(self):
        return (self._get_cfg().get("yts_api_url") or "").strip() or DEFAULT_API

    # ── UI ──────────────────────────────────────────────────────────────
    def _build(self):
        head = tk.Frame(self, bg=BG, padx=36); head.pack(fill="x", pady=(24, 0))
        tk.Label(head, text="Browse", bg=BG, fg=TEXT,
                 font=theme.font(26, True)).pack(side="left")
        self._status = tk.Label(head, text="", bg=BG, fg=FAINT,
                                font=theme.font(10))
        self._status.pack(side="left", padx=18, pady=(10, 0))
        ref = tk.Label(head, text="\u21bb Refresh", bg=BG, fg=DIM, cursor="hand2",
                       font=theme.font(10))
        ref.pack(side="right", pady=(10, 0))
        ref.bind("<Button-1>", lambda e: self._refresh())
        ref.bind("<Enter>", lambda e: ref.config(fg=TEXT))
        ref.bind("<Leave>", lambda e: ref.config(fg=DIM))

        ctrl = tk.Frame(self, bg=BG, padx=36, pady=10); ctrl.pack(fill="x")
        self._search_pe = theme.PillEntry(ctrl, textvariable=self._search_var,
                                           width=22, height=36)
        self._search_pe.pack(side="right", padx=(10, 0))
        tk.Label(ctrl, text="Search a title, actor or franchise  (Marvel, DC, Bond\u2026)", bg=BG, fg=DIM,
                 font=theme.font(9)).pack(side="right", padx=(14, 6))
        self._search_var.trace_add("write", lambda *_: self._search_changed())
        self._search_pe.entry.bind("<Return>", self._search_now)

        self.cv = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)

        self.cv.bind("<Configure>", self._on_configure)
        self.cv.bind("<Motion>", self._motion)
        self.cv.bind("<Leave>", self._leave)
        self.cv.bind("<Button-1>", self._click)
        self.bind("<Map>", lambda e: self._shown())
        self._install_wheel()

    # ── data: build rows from library profile ───────────────────────────
    def source_changed(self):
        """Called when the library data changes — rebuild the rows."""
        try:
            self._index_library()                       # greyed-out films follow the library
            self._queue_layout()
            self._rows_built = False
            if self._on_screen():
                self._ensure_rows()
        except Exception:
            pass  # never break the listener chain

    def _on_screen(self):
        """Really shown to the user?  (The app builds every page once at startup, parked at x=-20000 - that
        must not send a dozen requests to YTS for a page nobody has opened.)"""
        try:
            return bool(self.winfo_viewable()) and self.winfo_x() > -1000
        except tk.TclError:
            return False

    def _shown(self):
        if self._on_screen():
            self._ensure_rows()
            self._retry_failed()

    def _ensure_rows(self):
        if self._rows_built:
            return
        self._rows_built = True
        self._build_rows()

    def _build_rows(self):
        """Decide which rows to show, then kick off API fetches for each."""
        movies = list(self._lib._movies) if self._lib else []
        self._index_library()
        profile = _build_profile(movies) if movies else {}
        genres = profile.get("genres") or ["Action", "Comedy", "Drama", "Sci-Fi"]
        rows, used = [], set()

        def add(title, key, limit=20, **api):
            """One row - skipped when another row already asks YTS the very same question.  `limit` is how many
            films the row used to hold; it now holds ROW_MORE more (fetched in pages of PAGE)."""
            api = dict(api, limit=PAGE)
            sig = tuple(sorted(self._params(api).items()))
            if sig in used:
                return False
            used.add(sig)
            rows.append(self._make_row(title, key, want=limit + ROW_MORE, **api))
            return True

        # the 100 best-seeded films.  YTS is said to ignore sort_by=seeds on some mirrors, so that sort is only half of
        # the pool; the other half is the all-time most downloaded.  Every film in the pool is ranked here by the seeds
        # its torrents report, so the row is right whichever of them the server honours (see _seed_rank).
        rows.append(self._make_row(
            "Top 100 \u00b7 most seeded", "most_seeded", want=100, rank="seeds",
            sources=[(dict(sort_by="seeds", limit=PAGE), 3),
                     (dict(sort_by="download_count", limit=PAGE), 3)]))

        # the library's favourite genre, but the best-liked films rather than the most downloaded
        if profile.get("genres"):
            add("Recommended for you", "recommended", genre=genres[0],
                sort_by="like_count", minimum_rating=7, limit=30)

        for g in genres[:4]:
            add(g, f"genre_{g}", genre=g, sort_by="download_count", minimum_rating=5, limit=20)

        # "Because you watched ...": each favourite film gets its own genre (its second one first,
        # since the first is usually covered by a genre row above) so the rows don't repeat each other
        because_genres = set()
        for title, _year, gs, _score in (profile.get("seeds") or []):
            if len([r for r in rows if r["key"].startswith("because_")]) >= 3:
                break
            for g in list(gs[1:]) + list(gs[:1]):
                if g in because_genres:
                    continue
                if add(f"Because you watched {title}", f"because_{title[:30]}_{g}", genre=g,
                       sort_by="rating", minimum_rating=7, limit=20):
                    because_genres.add(g)
                    break

        for d in (profile.get("directors") or [])[:2]:
            add(f"More from {d}", f"director_{d}", query_term=d, sort_by="rating", limit=15)

        add("Top rated", "top_rated", sort_by="rating", minimum_rating=8, limit=30)
        add("Best in 4K", "best_4k", quality="2160p", sort_by="like_count", minimum_rating=6.5, limit=20)
        add("Fan favourites", "fan_favourites", sort_by="like_count", minimum_rating=7, limit=20)
        add("New releases", "new_releases", sort_by="year", minimum_rating=0, limit=20)

        # a rebuild (the library just finished scanning, say) keeps what is already on screen
        old = {r["key"]: r for r in self._rows}
        with self._seen_lock:
            self._owner = {}
        for r in rows:
            o = old.get(r["key"])
            if o and o.get("items"):
                r["items"], r["off"], r["target"] = o["items"], o["off"], o["target"]
        self._rows = rows
        self._queue_layout()

        # rows load top to bottom, one request at a time (cached ones appear at once)
        for r in rows:
            self._fetch_row(r)

    # ── what you already own ────────────────────────────────────────────
    @staticmethod
    def _title_keys(t):
        """'The Dark Knight' -> {'the dark knight', 'dark knight'} (so 'Dark Knight, The' style names still match)."""
        n = franchises.normalize(t or "")
        if not n:
            return ()
        out = {n}
        for art in ("the ", "a ", "an "):
            if n.startswith(art):
                out.add(n[len(art):])
        return out

    def _index_library(self):
        """Remember the library's IMDb ids and titles (+years) so a YTS film can be recognised as owned."""
        ids, titles = set(), {}
        for lm in (list(self._lib._movies) if self._lib else []):
            meta = lm.get("meta") or {}
            iid = str(meta.get("imdb_id") or "").strip().lower()
            if iid:
                ids.add(iid)
            years = set()
            for y in (lm.get("year"), meta.get("year")):
                try:
                    if y:
                        years.add(int(y))
                except (TypeError, ValueError):
                    pass
            for t in (lm.get("title"), meta.get("title"), meta.get("original_title")):
                for k in self._title_keys(t):
                    titles.setdefault(k, set()).update(years or {0})        # 0 = year unknown: any year will do
        self._own_ids, self._own_titles, self._own_cache = ids, titles, {}
        self._own_gen += 1

    @classmethod
    def _owned_in(cls, m, ids, titles):
        """Is this YTS film in a library described by (imdb ids, {title key: years})?  IMDb id first, else the same
        title within a year.  Pure, so the row loader thread can use it on a snapshot of the library."""
        if not (ids or titles) or not isinstance(m, dict):
            return False
        code = str(m.get("imdb_code") or "").strip().lower()
        if code and code in ids:
            return True
        try:
            yr = int(m.get("year") or 0)
        except (TypeError, ValueError):
            yr = 0
        for name in (m.get("title_english"), m.get("title")):
            for k in cls._title_keys(name):
                ys = titles.get(k)
                if ys and (0 in ys or not yr or any(abs(y - yr) <= 1 for y in ys)):
                    return True
        return False

    def _is_owned(self, m):
        """Is this YTS film already in the library?  (Remembered per film until the library changes.)"""
        if not (self._own_ids or self._own_titles) or not isinstance(m, dict):
            return False
        mid = m.get("id")
        if mid is not None and mid in self._own_cache:
            return self._own_cache[mid]
        res = self._owned_in(m, self._own_ids, self._own_titles)
        if mid is not None:
            self._own_cache[mid] = res
        return res

    def _make_row(self, title, key, want=None, sources=None, rank=None, **api_kwargs):
        """sources: [(query, pages)] for a row built from several questions (pages None = as many as it takes)."""
        return {
            "title": title, "key": key,
            "items": [], "api": api_kwargs,
            "want": want, "sources": sources, "rank": rank,
            "off": 0.0, "target": 0.0,
            "y": 0, "xs": [], "total": 0, "maxoff": 0,
        }

    # ── API fetching ────────────────────────────────────────────────────
    @staticmethod
    def _params(api, page=1):
        p = {"limit": api.get("limit", 20), "page": page,
             "order_by": api.get("order_by", "desc")}
        for k in ("sort_by", "genre", "quality", "minimum_rating", "query_term"):
            if api.get(k):
                p[k] = api[k]
        return p

    @staticmethod
    def _sources(row):
        """The questions a row asks YTS: [(query, fixed page count or None)]."""
        return row.get("sources") or [(row["api"], None)]

    def _retry_failed(self):
        """Rows that could not load earlier get another go each time the page is opened."""
        for r in self._rows:
            if r.get("_error") and not r.get("items"):
                r.pop("_error", None)
                self._fetch_row(r)

    def _refresh(self):
        """Throw the cached answers away and ask YTS again."""
        base = self._api_base
        for r in self._rows:
            for api, pages in self._sources(r):
                for pg in range(1, (pages or MAX_PAGES) + 1):
                    ytsapi.CLIENT.forget(base, self._params(api, pg))
            r.pop("_error", None)
        with self._seen_lock:
            self._owner = {}
        self._status.config(text="Refreshing\u2026")
        for r in self._rows:
            self._fetch_row(r)

    def _sig(self, row):
        """What a row is asking, and of which library.  An answer that comes back for a different question (the
        library was rescanned and 'Recommended for you' now means another genre) is thrown away, not shown."""
        return (repr(self._sources(row)), row.get("want"), self._own_gen)

    def _fetch_row(self, row):
        """Get a row on screen as fast as possible:
          1. everything it needs is cached and fresh -> shown at once, no request
          2. otherwise an older cached answer (if any) is shown at once while the new one is fetched
          3. stage 1 = page one of every row, top to bottom (a row appears when ITS first page arrives, so the top
             of the page is there in a second or two); stage 2 = the extra pages that fill each row up to 45-60
             films, quietly afterwards."""
        key, sig = row["key"], self._sig(row)
        if any((key, sig, st) in self._fetch_active for st in (1, 2)):
            return
        base = self._api_base
        plan = {"sources": self._sources(row), "want": row.get("want") or 20, "rank": row.get("rank"), "depth": 0}
        own = (self._own_ids, self._own_titles)
        try:
            movies = self._gather(base, plan, own, self._seen_snapshot(key), cache_only=True)
        except _NeedNet:
            pass
        else:
            self._on_row_data(key, self._claim(key, sig, movies, own), sig, 0)
            return
        if not row["items"]:                                     # an expired answer beats a blank row
            for depth in (0, 1):
                try:
                    movies = self._gather(base, dict(plan, depth=depth), own, self._seen_snapshot(key),
                                          cache_only=True, stale_ok=True)
                except _NeedNet:
                    continue
                picked = self._claim(key, sig, movies, own)
                if picked:
                    row["items"] = picked
                    self._queue_layout()
                break
        self._fetch_active.add((key, sig, 1))
        self._fetch_active.add((key, sig, 2))
        self._api_ex.submit(self._row_worker, key, sig, base, dict(plan, depth=1), own, 1, prio=0)
        self._api_ex.submit(self._row_worker, key, sig, base, plan, own, 2, prio=1)
        self._update_status()

    def _row_worker(self, key, sig, base, plan, own, stage):
        waited = 0.0
        while self._searching.is_set() and waited < 120:        # a search in progress goes first
            time.sleep(0.25)
            waited += 0.25
        try:
            movies = self._gather(base, plan, own, self._seen_snapshot(key))
            self._done.put(("rows", key, self._claim(key, sig, movies, own), sig, stage))
        except Exception as exc:
            self._done.put(("rowerr", key, str(exc) or type(exc).__name__, sig, stage))

    def _seen_snapshot(self, key=None):
        """The films that rows ABOVE this one show - those are not available to it.  (Films a row below shows are:
        a higher row always has first pick, see _claim.)"""
        with self._seen_lock:
            idx = next((i for i, r in enumerate(self._rows) if r["key"] == key), len(self._rows))
            return {fid for fid, o in self._owner.items() if o < idx}

    def _claim(self, key, sig, movies, own):
        """Choose a row's films and mark them as shown, so no other row shows them too.  The row nearest the top of
        the page has first pick: a film a row BELOW already took is taken over (that row loses it and refills later),
        so the order the answers arrive in never matters.  A row that is filled in again (more pages, a refresh)
        hands back what it took before and picks afresh.
        Returns None when the answer is for an old question (see _sig) - nothing is claimed then."""
        with self._seen_lock:
            rows = self._rows
            idx = next((i for i, r in enumerate(rows) if r["key"] == key), None)
            if idx is None or sig != self._sig(rows[idx]):
                return None
            row = rows[idx]
            for fid in row.get("claimed", ()):
                if self._owner.get(fid) == idx:
                    del self._owner[fid]
            want = row.get("want") or 20
            picked = []
            for m in movies:
                if len(picked) >= want:
                    break
                o = self._owner.get(m.get("id"))
                if (o is not None and o < idx) or self._owned_in(m, *own):
                    continue
                picked.append(m)
            if len(picked) < 4:                                  # under four: nothing to offer
                picked = []
            lost = {}
            for m in picked:
                fid = m.get("id")
                o = self._owner.get(fid)
                if o is not None and o > idx:
                    lost.setdefault(o, set()).add(fid)
                self._owner[fid] = idx
            for o, fids in lost.items():                         # taken from rows below
                other = rows[o]
                other["claimed"] = set(other.get("claimed", ())) - fids
                other["items"] = [m for m in other["items"] if m.get("id") not in fids]
            row["claimed"] = {m.get("id") for m in picked}
        return picked

    def _gather(self, base, plan, own, seen, cache_only=False, stale_ok=False):
        """Fetch what one row needs: page after page until it has plan['want'] films you don't own (and that no row
        above shows), at most MAX_PAGES per question - or, with plan['depth'] == 1, just the first page of each question.
        Returns every film found, best first.  Runs on the loader thread (or, with cache_only, on the UI thread - then it
        raises _NeedNet at the first page that isn't cached; stale_ok accepts answers that have expired)."""
        ids, titles = own
        raw, got, err = [], set(), None
        for api, fixed in plan["sources"]:
            for page in range(1, (1 if plan.get("depth") == 1 else (fixed or MAX_PAGES)) + 1):
                params = self._params(api, page)
                data = ytsapi.CLIENT.cached(base, params, stale_ok=stale_ok)
                if data is None:
                    if cache_only:
                        raise _NeedNet()
                    try:
                        data = ytsapi.CLIENT.fetch(base, params)
                    except Exception as exc:            # keep what the other pages / questions gave
                        err = exc
                        break
                movies = data.get("movies") or []
                for m in movies:
                    if isinstance(m, dict) and m.get("id") not in got:
                        got.add(m.get("id"))
                        raw.append(m)
                if len(movies) < params["limit"]:       # that was the last page
                    break
                if fixed is None and plan["rank"] is None:
                    fresh = sum(1 for m in raw if m.get("id") not in seen and not self._owned_in(m, ids, titles))
                    if fresh >= plan["want"]:
                        break
        if not raw and err is not None:                 # nothing at all came back: that's an error
            raise err
        if plan["rank"] == "seeds":
            raw = self._seed_rank(raw)
        return raw

    @staticmethod
    def _seed_total(m):
        """The seeds a film has: its torrents' seeders added up (720p + 1080p + 2160p ...)."""
        total = 0
        for t in (m.get("torrents") or []):
            try:
                total += int(t.get("seeds") or 0)
            except (AttributeError, TypeError, ValueError):
                pass
        return total

    @classmethod
    def _seed_rank(cls, movies):
        """Most seeds first.  (Films with the same number keep the order YTS gave them.)"""
        return sorted(movies, key=lambda m: -cls._seed_total(m))

    def _on_row_data(self, key, picked, sig=None, stage=0):
        """`picked` is the row's final list (see _claim): films you own and films a row above shows are already out."""
        self._fetch_active.discard((key, sig, stage))
        if picked is None:                          # an answer to an old question: ignore it
            self._update_status()
            return
        for r in self._rows:
            if r["key"] == key:
                r["items"] = picked
                r.pop("_error", None)
        self._queue_layout()
        self._update_status()

    def _on_row_error(self, key, msg, sig=None, stage=0):
        self._fetch_active.discard((key, sig, stage))
        for r in self._rows:
            if r["key"] == key and (sig is None or sig == self._sig(r)):
                if stage == 2 and r.get("items"):
                    continue                        # the extra pages failed; the row keeps its first page
                r["_error"] = msg[:60]
        self._last_err = msg
        self._update_status()

    def _update_status(self):
        loading = sum(1 for k in self._fetch_active if k[2] == 1)      # (the quiet top-up pages don't count)
        if loading:
            self._status.config(text=f"Loading\u2026 ({loading} left)")
            return
        errors = sum(1 for r in self._rows if r.get("_error"))
        ok = sum(1 for r in self._rows if r.get("items"))
        if ok == 0 and errors:
            self._status.config(
                text=f"Could not reach YTS ({getattr(self, '_last_err', '')[:40]}). "
                     f"Check the API URL in Settings.")
        elif errors:
            self._status.config(text=f"{errors} rows could not load")
        else:
            self._status.config(text="")

    # ── search ──────────────────────────────────────────────────────────
    # YTS only matches titles, actors and directors.  So a search is several questions, asked one after
    # another through the throttled client, with the answers shown as they arrive:
    #   * the typed text itself (title / cast / crew)
    #   * for a known franchise ("marvel", "dc", "bond"...) one question per film series in it
    #   * for a genre word ("horror") that genre's best-liked films
    def _search_changed(self):
        if self._search_job:
            self.after_cancel(self._search_job)
        self._search_job = self.after(450, self._do_search)

    def _search_now(self, _e=None):
        if self._search_job:
            self.after_cancel(self._search_job)
        self._do_search()

    def _do_search(self):
        self._search_job = None
        q = self._search_var.get().strip()
        self._search_seq += 1                   # anything still running for an older text is stale now
        self._searching.clear()
        self._search_rows = []
        if not q:
            self._sres = None
            self._status.config(text="")
            self._update_status()
            self._queue_layout()
            return
        self._sres = {"seq": self._search_seq, "q": q, "rank": franchises.redirect(q) or (franchises.core(q) if (franchises.match(q) or franchises.genre_of(q)) else q),
                      "label": "",
                      "genre_name": "", "genre": {}, "fran": {}, "direct": {}, "done": 0, "total": 1,
                      "fails": 0, "err": "", "finished": False}
        self._status.config(text="Searching…")
        self._searching.set()
        self._srch_ex.submit(self._search_worker, self._search_seq, q, self._api_base)
        self._queue_layout()

    def _search_worker(self, seq, q, base):
        def live():
            return seq == self._search_seq

        def params(**kw):
            p = {"limit": 50, "sort_by": "download_count", "order_by": "desc", "page": 1}
            p.update(kw)
            return p

        fr = franchises.match(q)
        genre = franchises.genre_of(q)
        term = franchises.redirect(q) or (franchises.core(q) if (fr or genre) else q)
        jobs = []
        if genre:
            jobs.append({"kind": "genre", "params": params(genre=genre, sort_by="like_count", minimum_rating=6)})
        jobs.append({"kind": "direct", "params": params(query_term=term)})
        if fr:
            for i, spec in enumerate(fr["searches"]):
                jobs.append({"kind": "fran", "idx": i, "spec": spec, "params": params(query_term=spec["term"])})
        self._done.put(("sbegin", seq, fr["label"] if fr else "", genre or "", len(jobs)))
        try:
            done, fails, err, page2 = 0, 0, "", False
            i = 0
            while i < len(jobs):
                if not live():
                    return
                job = jobs[i]
                i += 1
                try:
                    data = ytsapi.CLIENT.fetch(base, job["params"])
                except Exception as exc:
                    fails += 1
                    err = str(exc) or type(exc).__name__
                    done += 1
                    self._done.put(("spart", seq, job["kind"], 0, [], done, len(jobs), 0))
                    if "rate limited" in err:            # YTS said stop: keep what we have
                        break
                    continue
                movies = data.get("movies") or []
                count = data.get("movie_count", 0) or 0
                if job["kind"] == "direct" and not fr and not page2 and len(movies) >= 50 and count > 50:
                    page2 = True                         # a plain title search with plenty of hits: take page 2 too
                    jobs.append({"kind": "direct", "params": params(query_term=term, page=2)})
                if job["kind"] == "fran":
                    movies = [m for m in movies if franchises.accepts(job["spec"], m)]
                    word = job["spec"]["term"]
                    if not movies and not job.get("retry") and re.search(r"[-'.:!&]", word):
                        # YTS may tokenise "Spider-Man" differently: ask once more with spaces instead
                        jobs.append({"kind": "fran", "idx": job["idx"], "spec": job["spec"], "retry": True,
                                     "params": params(query_term=re.sub(r"[-'.:!&]+", " ", word).strip())})
                done += 1
                self._done.put(("spart", seq, job["kind"], job.get("idx", 0), movies, done, len(jobs), count))
            self._done.put(("sdone", seq, fails, err))
        except Exception as exc:                         # a bug must not leave the page on "Searching..."
            self._done.put(("sdone", seq, 1, str(exc) or type(exc).__name__))
        finally:
            if live():
                self._searching.clear()

    def _on_search_begin(self, label, genre, total):
        s = self._sres
        s["label"], s["genre_name"], s["total"] = label, genre, total
        self._search_status()

    def _on_search_part(self, kind, idx, movies, done, total):
        s = self._sres
        s["done"], s["total"] = done, total
        for m in movies:
            mid = m.get("id")
            if mid is None:
                continue
            if kind == "fran":
                prev = s["fran"].get(mid)
                if prev is None or idx < prev[0]:
                    s["fran"][mid] = (idx, int(m.get("year") or 0), m)
            elif kind == "genre":
                s["genre"].setdefault(mid, m)
            else:
                s["direct"].setdefault(mid, m)
        self._render_search()
        self._search_status()

    def _on_search_done(self, fails, err):
        s = self._sres
        s["finished"] = True
        s["fails"], s["err"] = fails, err
        self._render_search()
        self._search_status()

    @staticmethod
    def _tier(m, q):
        """How well a film's title matches the typed text: 0 exact, 1 whole words, 2 every word, 3 only as
        part of a longer word (Marvellous), 4 not in the title at all (matched on cast or crew)."""
        nq = franchises.normalize(q)
        names = {franchises.normalize(m.get("title_english") or ""), franchises.normalize(m.get("title") or "")}
        names.discard("")
        if not nq or not names:
            return 4
        if nq in names:
            return 0
        if any(re.search(r"(?<![a-z0-9])" + re.escape(nq) + r"(?![a-z0-9])", n) for n in names):
            return 1
        words = nq.split()
        if len(words) > 1 and all(any(re.search(r"(?<![a-z0-9])" + re.escape(w), n) for n in names) for w in words):
            return 2
        if any(nq in n for n in names):
            return 3
        return 4

    def _render_search(self):
        s = self._sres
        if not s:
            return
        q, rank = s["q"], s["rank"]
        old = {r["key"]: r for r in self._search_rows}
        rows, used = [], set()

        def add(title, key, items):
            items = [m for m in items if m.get("id") not in used]
            if not items:
                return
            used.update(m.get("id") for m in items)
            r = self._make_row(title, key)
            r["items"] = items
            o = old.get(key)
            if o:                                           # keep the row's scroll position as it grows
                r["off"], r["target"] = o["off"], o["target"]
            rows.append(r)

        if s["genre"]:
            add(f"{s['genre_name']}  ·  most liked", "s_genre", list(s["genre"].values()))
        if s["fran"]:
            ordered = sorted(s["fran"].values(), key=lambda t: (t[0], t[1], t[2].get("title", "")))
            add(f"{s['label']} movies", "s_fran", [t[2] for t in ordered])
        direct = sorted(s["direct"].values(), key=lambda m: (self._tier(m, rank), -(m.get("download_count") or 0)))
        titled = [m for m in direct if self._tier(m, rank) <= 3]
        people = [m for m in direct if self._tier(m, rank) == 4]
        more = bool(rows)
        add(f"More results for “{q}”" if more else f"Results for “{q}”", "s_direct", titled)
        add(f"Featuring “{q}”" if (titled or more) else f"Films with “{q}”", "s_people", people)
        self._search_rows = rows
        self._queue_layout()

    def _search_status(self):
        s = self._sres
        if not s:
            return
        n = sum(len(r["items"]) for r in self._search_rows)
        if not s["finished"]:
            what = s["label"] or s["genre_name"] or s["q"]
            more = f"  ·  {s['done']}/{s['total']}" if s["total"] > 2 else ""
            self._status.config(text=f"Searching {what}…{more}   ({n} found)" if n else f"Searching {what}…{more}")
            return
        if "rate limited" in s["err"]:
            msg = f"YTS asked us to slow down - showing {n} films. Search again in a minute for the rest."
        elif n:
            msg = f"{n} films"
            if s["fails"]:
                msg += f"  ·  {s['fails']} lookups failed ({s['err'][:40]})"
        elif s["fails"]:
            msg = f"Search failed: {s['err'][:60]}"
        else:
            msg = f"No films found for “{s['q']}”"
        self._status.config(text=msg)

    # ── layout ──────────────────────────────────────────────────────────
    def _on_configure(self, e):
        if (e.width, e.height) != (self._W, self._H):
            if self._on_screen():              # no YTS requests until the page is really on screen
                self._ensure_rows()
            self._queue_layout()

    def _queue_layout(self):
        if self._layout_job is None:
            self._layout_job = self.after(30, self._layout)

    def _layout(self):
        self._layout_job = None
        cv = self.cv
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 200 or H < 100:
            return
        changed = (W, H) != (self._W, self._H)
        self._W, self._H = W, H

        n = max(4, min(8, int((W - 2 * PADX) / 165)))
        pw = int((W - 2 * PADX - GAP * (n - 1)) / (n + 0.3))
        ph = int(pw * 1.5)
        if (pw, ph) != (self.PW, self.PH):
            self.PW, self.PH = pw, ph
            self._photos.clear()
            self._pil.clear()
            self._grey.clear()
            self._gpil.clear()
            self._pending.clear()
            self._failed.clear()

        # which rows to show
        display = self._search_rows if self._sres is not None else self._rows
        display = [r for r in display if r.get("items")]

        y = 12
        for r in display:
            r["y"] = y
            xs, x = [], 0
            for i in range(len(r["items"])):
                xs.append(x)
                x += pw + GAP
            r["xs"] = xs
            r["total"] = PADX * 2 + x - GAP
            y += HEAD_H + ph + ROW_GAP
        self._total_h = y + 10
        self._display = display

        cv.delete("all")
        self._poster_boxes = []
        self._chevs = []
        self._rows_refs = []
        self._draw_rows()
        if not display and self._sres is not None:        # nothing to show (yet): say so instead of a blank page
            s = self._sres
            msg = (f"No films found for \u201c{s['q']}\u201d.\nTry a title, an actor, a director or a franchise like Marvel or DC."
                   if s["finished"] else "Searching\u2026")
            cv.create_text(W // 2, 150, text=msg, fill=DIM, font=theme.font(12), justify="center", tags="rows")
        cv.configure(scrollregion=(0, 0, W, max(self._total_h, H)))

    # ── rendering ───────────────────────────────────────────────────────
    def _draw_rows(self):
        for ri, r in enumerate(self._display):
            self._draw_row(ri, full=False)

    def _draw_row(self, ri, full=True):
        display = getattr(self, "_display", [])
        if ri >= len(display):
            return
        cv, r, W = self.cv, display[ri], self._W
        if "y" not in r:
            return
        cv.delete(f"row{ri}")
        tag = ("rows", f"row{ri}")
        PW, PH = self.PW, self.PH
        cv.create_text(PADX, r["y"] + 6, anchor="nw", text=r["title"], fill=TEXT,
                       font=theme.font(16, True), tags=tag)
        py = r["y"] + HEAD_H
        maxoff = max(0.0, r["total"] - W)
        r["maxoff"] = maxoff
        off = r["off"]

        self._poster_boxes = [b for b in self._poster_boxes if b[4] != ri]
        self._chevs = [c for c in self._chevs if c[4] != ri]

        for i, m in enumerate(r["items"]):
            if i >= len(r["xs"]):              # the row just grew (more films arrived); the next layout positions them
                break
            x = PADX + r["xs"][i] - off
            if x > W:
                break
            if x + PW < 0:
                continue
            self._draw_poster(m, x, py, tag)
            self._poster_boxes.append((x, py, x + PW, py + PH, ri, i))

        if self._hover_row == ri:
            if off < maxoff - 1:
                self._chev(W - 56, py, ri, +1, tag)
            if off > 1:
                self._chev(0, py, ri, -1, tag)
        if full:
            self._raise_pop()

    def _draw_poster(self, m, x, y, tag):
        cv, PW, PH = self.cv, self.PW, self.PH
        url = m.get("medium_cover_image", "")
        key = (url, PW)
        own = self._is_owned(m)
        ph = self._photo_for(key, own)
        if ph:
            cv.create_image(x, y, anchor="nw", image=ph, tags=tag)
        elif url and key not in self._pending and key not in self._failed:
            # placeholder
            if HAS_PIL:
                k = theme.rr_photo(PW, PH, RADIUS, CARD, theme.BORDER)
                self._rows_refs.append(k)
                cv.create_image(x, y, anchor="nw", image=k, tags=tag)
            cv.create_text(x + PW // 2, y + PH // 2, text=m.get("title", "")[:20],
                           fill=FAINT, font=theme.font(9), width=PW - 24,
                           justify="center", tags=tag)
            self._pending.add(key)
            self._ex.submit(self._load_poster, url, PW, PH)
        else:
            if HAS_PIL:
                k = theme.rr_photo(PW, PH, RADIUS, CARD, theme.BORDER)
                self._rows_refs.append(k)
                cv.create_image(x, y, anchor="nw", image=k, tags=tag)
            cv.create_text(x + PW // 2, y + PH // 2, text=m.get("title", "")[:20],
                           fill=FAINT, font=theme.font(9), width=PW - 24,
                           justify="center", tags=tag)

        if own and HAS_PIL:                              # already in the library: a small green tag, no rating
            if self._own_pill is None:
                self._own_pill = theme.rr_photo(82, 20, 10, (16, 16, 16, 225), "#2e9d57")
            cv.create_image(x + 6, y + 6, anchor="nw", image=self._own_pill, tags=tag)
            cv.create_text(x + 6 + 41, y + 16, text="\u2713 In library", fill=theme.GOOD,
                           font=theme.font(8, True), tags=tag)
            return

        # rating badge
        rating = m.get("rating", 0)
        if rating and HAS_PIL:
            col = (76, 175, 80) if rating >= 7 else (255, 193, 7) if rating >= 5 else (244, 67, 54)
            badge = theme.rr_photo(42, 18, 3, col)
            self._rows_refs.append(badge)
            cv.create_image(x + PW - 48, y + 6, anchor="nw", image=badge, tags=tag)
            cv.create_text(x + PW - 27, y + 15, text=f"★{rating}", fill="white",
                           font=theme.font(8, True), tags=tag)

    def _photo_for(self, key, own):
        """The poster's PhotoImage - the greyed-out copy (built once, on demand) for films you own."""
        ph = self._photos.get(key)
        if not own or ph is None:
            return ph
        g = self._grey.get(key)
        if g is None:
            gp = self._grey_pil(key)
            if gp is None:
                return ph
            g = self._grey[key] = ImageTk.PhotoImage(gp)
        return g

    def _grey_pil(self, key):
        g = self._gpil.get(key)
        if g is None and key in self._pil:
            g = self._gpil[key] = ytssheet.greyed(self._pil[key], theme.BG_RGB)
        return g

    def _chev(self, x, py, ri, d, tag):
        cv = self.cv
        if HAS_PIL:
            k = theme.rr_photo(56, self.PH, RADIUS, (20, 20, 20, 175))
            self._rows_refs.append(k)
            cv.create_image(x, py, anchor="nw", image=k, tags=tag)
        cx, cy = x + 28, py + self.PH // 2
        s = 6 * d
        cv.create_line(cx - s, cy - 11, cx + s, cy, cx - s, cy + 11, fill="white", width=3,
                       capstyle="round", joinstyle="round", tags=tag)
        self._chevs.append((x, py, x + 56, py + self.PH, ri, d))

    # ── images ──────────────────────────────────────────────────────────
    def _load_poster(self, url, pw, ph):
        try:
            r = requests.get(url, timeout=12, headers=ytsapi.HEADERS)
            r.raise_for_status()
            pil = Image.open(io.BytesIO(r.content)).convert("RGB")
            pil = pil.resize((pw, ph), Image.LANCZOS)
            pil = _add_edge(theme.round_corners(pil, RADIUS, theme.BG), RADIUS)
            self._done.put(("poster", url, pw, pil))
        except Exception:
            self._done.put(("poster", url, pw, None))

    def _pump(self):
        dirty = False
        try:
            for _ in range(8):
                msg = self._done.get_nowait()
                if msg[0] == "rows":
                    self._on_row_data(msg[1], msg[2], msg[3], msg[4])
                elif msg[0] == "rowerr":
                    self._on_row_error(msg[1], msg[2], msg[3], msg[4])
                elif msg[0] in ("sbegin", "spart", "sdone"):
                    if self._sres is not None and msg[1] == self._search_seq:
                        if msg[0] == "sbegin":
                            self._on_search_begin(msg[2], msg[3], msg[4])
                        elif msg[0] == "spart":
                            self._on_search_part(msg[2], msg[3], msg[4], msg[5], msg[6])
                        else:
                            self._on_search_done(msg[2], msg[3])
                elif msg[0] == "poster":
                    _k, url, pw, im = msg
                    key = (url, pw)
                    self._pending.discard(key)
                    if pw != self.PW:
                        continue
                    if im is not None:
                        self._photos[key] = ImageTk.PhotoImage(im)
                        self._pil[key] = im
                    else:
                        self._failed.add(key)
                    dirty = True
        except queue.Empty:
            pass
        if dirty and self._rows_job is None:
            self._rows_job = self.after(30, self._redraw_rows)
        try:
            self.after(25, self._pump)
        except tk.TclError:
            pass

    def _redraw_rows(self):
        self._rows_job = None
        self.cv.delete("rows")
        self._poster_boxes = []
        self._chevs = []
        self._rows_refs = []
        self._draw_rows()

    # ── hover pop ───────────────────────────────────────────────────────
    def _pop_key(self, ri, i):
        display = getattr(self, "_display", [])
        m = display[ri]["items"][i]
        url = m.get("medium_cover_image", "")
        return (url, self.PW), m

    def _start_pop(self):
        self._pop_step(0)

    def _pop_step(self, n):
        self._pop_job = None
        if not self._hover:
            return
        ri, i = self._hover
        try:
            key, m = self._pop_key(ri, i)
        except (IndexError, KeyError):
            return
        own = self._is_owned(m)
        pil = (self._grey_pil(key) if own else None) or self._pil.get(key)
        box = next((b for b in self._poster_boxes if b[4] == ri and b[5] == i), None)
        if pil is None or box is None:
            return
        scales = (1.03, 1.065, 1.10)
        s = scales[n]
        ph, pad = self._pop_image(pil, s, n == len(scales) - 1, m)
        self._pop_ref = ph
        x1, y1, x2, y2 = box[:4]
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        w, h = pil.size[0] * s, pil.size[1] * s
        cx = min(max(cx, w / 2 + 6), self._W - w / 2 - 6)
        self.cv.delete("pop")
        self.cv.create_image(cx - w / 2 - pad, cy - h / 2 - pad, anchor="nw", image=ph, tags="pop")
        if n == len(scales) - 1:
            F = theme.font
            title = m.get("title_english") or m.get("title", "")
            bits = ["\u2713 In your library"] if own else []
            yr = m.get("year")
            if yr:
                bits.append(str(yr))
            rt = m.get("runtime")
            if rt:
                bits.append(f"{rt} min")
            rating = m.get("rating")
            if rating:
                bits.append(f"★ {rating}")
            self.cv.create_text(cx - w / 2 + 12, cy + h / 2 - 40, anchor="nw", text=title,
                                fill="white", font=F(10, True), width=int(w - 24), tags="pop")
            if bits:
                self.cv.create_text(cx - w / 2 + 12, cy + h / 2 - 20, anchor="nw",
                                    text="  ·  ".join(bits), fill="#cfcfcf",
                                    font=F(8), width=int(w - 24), tags="pop")
        else:
            self._pop_job = self.after(18, lambda: self._pop_step(n + 1))

    def _pop_image(self, pil, s, final, m):
        w, h = pil.size
        nw, nh = int(w * s), int(h * s)
        im = pil.resize((nw, nh), Image.LANCZOS if final else Image.BILINEAR)
        if final:
            g = Image.linear_gradient("L").resize((nw, nh))
            g = g.point(lambda v: int(215 * _smooth((v / 255 - 0.58) / 0.42)))
            im = Image.composite(Image.new("RGB", (nw, nh), (0, 0, 0)), im, g)
        pad = 30
        size = (nw + 2 * pad, nh + 2 * pad)
        sh = Image.new("L", size, 0)
        ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 10, pad + nw, pad + nh + 10], radius=8, fill=210)
        sh = sh.filter(ImageFilter.GaussianBlur(12))
        out = Image.new("RGBA", size, (0, 0, 0, 0))
        out.putalpha(sh)
        mk = Image.new("L", (nw * 3, nh * 3), 0)
        ImageDraw.Draw(mk).rounded_rectangle([0, 0, nw * 3 - 1, nh * 3 - 1], radius=RADIUS * 3 + 3, fill=255)
        mk = mk.resize((nw, nh), Image.LANCZOS)
        out.paste(im, (pad, pad), mk)
        return ImageTk.PhotoImage(out), pad

    def _raise_pop(self):
        self.cv.tag_raise("pop")

    # ── interaction ─────────────────────────────────────────────────────
    def _hit(self, x, y):
        for x1, y1, x2, y2, ri, d in self._chevs:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return ("chev", ri, d)
        for x1, y1, x2, y2, ri, i in self._poster_boxes:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return ("poster", ri, i)
        return None

    def _row_at(self, cy):
        for ri, r in enumerate(getattr(self, "_display", [])):
            if "y" in r and r["y"] <= cy <= r["y"] + HEAD_H + self.PH:
                return ri
        return None

    def _motion(self, e):
        x, y = self.cv.canvasx(e.x), self.cv.canvasy(e.y)
        h = self._hit(x, y)
        self.cv.config(cursor="hand2" if h else "")
        row = self._row_at(y)
        if row != self._hover_row:
            old, self._hover_row = self._hover_row, row
            for r in (old, row):
                if r is not None:
                    self._draw_row(r)
        self._set_hover((h[1], h[2]) if h and h[0] == "poster" else None)

    def _leave(self, _e=None):
        self._set_hover(None)
        if self._hover_row is not None:
            old, self._hover_row = self._hover_row, None
            self._draw_row(old)

    def _set_hover(self, key):
        if key == self._hover:
            return
        self._hover = key
        self.cv.delete("pop")
        if self._pop_job:
            self.after_cancel(self._pop_job)
        self._pop_job = None
        if key:
            self._pop_job = self.after(60, self._start_pop)

    def _click(self, e):
        h = self._hit(self.cv.canvasx(e.x), self.cv.canvasy(e.y))
        if not h:
            return
        if h[0] == "chev":
            ri, d = h[1], h[2]
            display = getattr(self, "_display", [])
            if ri < len(display):
                r = display[ri]
                r["target"] = min(max(r["off"] + d * (self._W - 2 * PADX - 90), 0), r["maxoff"])
                self._animate_row(ri)
        elif h[0] == "poster":
            display = getattr(self, "_display", [])
            if h[1] < len(display):
                self._open_sheet(display[h[1]]["items"][h[2]])

    def _open_sheet(self, m):
        if self._sheet is not None:
            return
        self.cv.delete("pop")
        try:
            self._sheet = ytssheet.FilmSheet(self, m, self._api_base, on_close=self._sheet_closed,
                                            owned_fn=self._is_owned, on_pick=self._open_sheet,
                                            on_download=self.on_download)
        except Exception as ex:
            self._sheet = None
            traceback.print_exc()
            self._status.config(text=f"Could not open the film sheet ({type(ex).__name__}: {str(ex)[:70]})")

    def _sheet_closed(self):
        self._sheet = None

    def _animate_row(self, ri):
        display = getattr(self, "_display", [])
        if ri >= len(display):
            return
        r = display[ri]
        diff = r["target"] - r["off"]
        self.cv.delete("pop")
        if abs(diff) < 1:
            r["off"] = r["target"]
            self._draw_row(ri)
            return
        r["off"] += diff * 0.2
        self._draw_row(ri)
        self.after(14, lambda: self._animate_row(ri))

    # ── scrolling ───────────────────────────────────────────────────────
    def _install_wheel(self):
        r = self.winfo_toplevel()
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            r.bind_all(seq, self._on_wheel, add="+")
        try:
            r.bind_all("<TouchpadScroll>", self._on_touchpad, add="+")
        except tk.TclError:
            pass

    def _inside(self):
        if not self.winfo_viewable() or moviedialog.ACTIVE is not None:
            return None
        try:
            g = self.grab_current()
            if g is not None and g.winfo_toplevel() is not self.winfo_toplevel():
                return None
            px, py = self.winfo_pointerxy()
            x, y = px - self.cv.winfo_rootx(), py - self.cv.winfo_rooty()
            if 0 <= x < self.cv.winfo_width() and 0 <= y < self.cv.winfo_height():
                return x, self.cv.canvasy(y)
        except tk.TclError:
            pass
        return None

    def _on_wheel(self, e):
        pos = self._inside()
        if pos is None:
            return
        num = getattr(e, "num", None)
        d = -120 if num == 4 else 120 if num == 5 else -(getattr(e, "delta", 0) or 0)
        if (e.state & 1) and self._row_at(pos[1]) is not None:
            self._scroll_row(self._row_at(pos[1]), d * 0.8)
        else:
            self._scroll_by(d * self.SPEED)
        return "break"

    def _on_touchpad(self, e):
        pos = self._inside()
        if pos is None:
            return
        try:
            dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
            dx, dy = float(dx), float(dy)
        except Exception:
            return "break"
        ri = self._row_at(pos[1])
        if ri is not None and abs(dx) > abs(dy):
            self._scroll_row(ri, -dx)
        elif dy:
            self._scroll_by(-dy * self.SPEED)
        return "break"

    def _scroll_row(self, ri, dx):
        display = getattr(self, "_display", [])
        if ri is None or ri >= len(display):
            return
        r = display[ri]
        r["off"] = r["target"] = min(max(r["off"] + dx, 0), r.get("maxoff", 0))
        self.cv.delete("pop")
        self._draw_row(ri)

    def _scroll_by(self, dy):
        cv = self.cv
        ch = cv.winfo_height()
        max_y = max(0, self._total_h - ch)
        if max_y <= 0:
            return
        if abs(dy) > 24:
            dy = math.copysign(24 + (abs(dy) - 24) ** 0.8, dy)
        cur = cv.canvasy(0)
        base = self._target if self._anim_job else cur
        self._target = min(max(base + dy, cur - 2 * ch, 0), min(cur + 2 * ch, max_y))
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _anim(self):
        self._anim_job = None
        cv = self.cv
        if self._total_h <= 0:
            return
        ch = cv.winfo_height()
        cur = cv.canvasy(0)
        diff = self._target - cur
        now = time.perf_counter()
        dt = min(now - self._anim_t, 0.06)
        self._anim_t = now
        step = diff * min(1.0, dt / (self.GLIDE_MS / 1000.0))
        nxt = cur + step
        if abs(diff) < 0.6:
            nxt = self._target
        cv.yview_moveto(nxt / max(1, self._total_h))
        self._poster_boxes = []
        self._chevs = []
        self._rows_refs = []
        self.cv.delete("rows")
        self._draw_rows()
        if abs(nxt - self._target) > 0.5:
            self._anim_job = self.after(8, self._anim)
