"""
ytsapi.py - polite, cached client for the YTS ``list_movies.json`` endpoint.

YTS answers "429 Too Many Requests" when a client fires a burst of calls, so:

  * every request goes through ONE gate - calls are spaced GAP seconds apart,
    no matter how many threads ask at once
  * a 429 (or a timeout / 5xx) is retried with back-off, honouring Retry-After,
    and every thread backs off together (a shared cool-down)
  * answers are cached on disk for TTL seconds, so reopening the page - or
    restarting the app - costs no requests at all
  * if the site is down, the last cached answer (however old) is used instead
"""
import atexit, json, os, threading, time

import requests

DEFAULT_BASE = "https://yts.pw/api/v2"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Foyer/1.0",
           "Accept": "application/json"}


class YtsClient:
    GAP = 1.0                    # seconds between two requests
    TTL = 6 * 3600               # how long a cached answer counts as fresh
    TRIES = 4
    BACKOFF = (3.0, 7.0, 15.0)   # used when the server gives no Retry-After
    MAX_ENTRIES = 200            # (a Browse page is ~14 rows x 1-3 pages of 50 films)
    SAVE_EVERY = 2.0             # a burst of answers is written to disk once, not once per answer

    def __init__(self, cache_file=None):
        self.cache_file = cache_file
        self._gate = threading.Lock()
        self._flock = threading.Lock()
        self._last = 0.0
        self._cool = 0.0
        self._blocked_until = 0.0      # after repeated 429s: stop asking for a while
        self._mem = None
        self._tlock = threading.Lock()
        self._timer = None
        self._saved_at = 0.0
        self._dirty = False

    # -- cache ------------------------------------------------------------
    @staticmethod
    def key(base, params, endpoint="list_movies.json"):
        # list_movies keys stay exactly as they were, so an existing disk cache remains valid
        ep = "" if endpoint == "list_movies.json" else "/" + endpoint
        return base.rstrip("/") + ep + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))

    def _load(self):
        if self._mem is None:
            self._mem = {}
            try:
                if self.cache_file and os.path.isfile(self.cache_file):
                    with open(self.cache_file, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    if isinstance(d, dict):
                        self._mem = d
            except Exception:
                self._mem = {}
        return self._mem

    def _save(self):
        if not self.cache_file:
            return
        self._dirty = False
        with self._flock:
            try:
                mem = self._load()
                if len(mem) > self.MAX_ENTRIES:
                    for k, _e in sorted(mem.items(), key=lambda kv: kv[1].get("t", 0))[
                            :len(mem) - self.MAX_ENTRIES]:
                        mem.pop(k, None)
                tmp = f"{self.cache_file}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(mem, f, separators=(",", ":"))
                os.replace(tmp, self.cache_file)
                self._saved_at = time.time()
            except Exception:
                pass

    def flush(self):
        """Write any answer that is still waiting for its turn (also done when the program ends)."""
        with self._tlock:
            t, self._timer = self._timer, None
        if t is not None:
            t.cancel()
        if self._dirty:
            self._save()

    def _save_soon(self):
        """Write now if nothing was written lately, else once more shortly (the cache file is several MB once the
        Browse rows are in it, and may live on a USB stick - 40 rewrites in a row would be wasteful)."""
        self._dirty = True
        with self._tlock:
            if time.time() - self._saved_at >= self.SAVE_EVERY and self._timer is None:
                pass
            else:
                if self._timer is None:
                    self._timer = threading.Timer(self.SAVE_EVERY, self._flush)
                    self._timer.daemon = True
                    self._timer.start()
                return
        self._save()

    def _flush(self):
        with self._tlock:
            self._timer = None
        self._save()

    def cached(self, base, params, stale_ok=False, endpoint="list_movies.json"):
        """The cached ``data`` dict for this query, or None."""
        e = self._load().get(self.key(base, params, endpoint))
        if e and (stale_ok or time.time() - e.get("t", 0) < self.TTL):
            return e.get("data")
        return None

    # -- network ----------------------------------------------------------
    def _wait_turn(self):
        """Hold the gate until it is polite to send the next request."""
        now = time.time()
        wait = max(self.GAP - (now - self._last), self._cool - now)
        if wait > 0:
            time.sleep(wait)

    def fetch(self, base, params, endpoint="list_movies.json"):
        """Return the ``data`` dict ({"movies": [...], "movie_count": n, ...}).
        Raises RuntimeError when the site cannot be reached and nothing is cached."""
        hit = self.cached(base, params, endpoint=endpoint)
        if hit is not None:
            return hit
        if time.time() < self._blocked_until:                        # still cooling off: don't pile on
            stale = self.cached(base, params, stale_ok=True, endpoint=endpoint)
            if stale is not None:
                return stale
            raise RuntimeError("rate limited by YTS - wait a minute, then press Refresh")
        url = base.rstrip("/") + "/" + endpoint
        err = "no response"
        for attempt in range(self.TRIES):
            retry_after = None
            with self._gate:
                self._wait_turn()
                try:
                    r = requests.get(url, params=params, headers=HEADERS, timeout=15)
                    status = r.status_code
                except requests.RequestException as ex:
                    r, status, err = None, 0, f"{type(ex).__name__}"
                finally:
                    self._last = time.time()
            if status == 200:
                try:
                    body = r.json()
                    data = body.get("data") or {}
                except ValueError:
                    err = "not JSON (is the API URL right?)"
                    break
                if body.get("status") not in (None, "ok"):
                    err = str(body.get("status_message") or body.get("status"))[:60]
                    break
                with self._flock:
                    self._load()[self.key(base, params, endpoint)] = {"t": time.time(), "data": data}
                self._save_soon()
                return data
            if status == 429 or status >= 500 or status == 0:
                if status:
                    err = f"HTTP {status}"
                ra = r.headers.get("Retry-After") if r is not None else None
                try:
                    retry_after = float(ra) if ra else None
                except ValueError:
                    retry_after = None
                delay = retry_after if retry_after is not None else \
                    self.BACKOFF[min(attempt, len(self.BACKOFF) - 1)]
                delay = min(delay, 30.0)
                self._cool = max(self._cool, time.time() + delay)    # every thread waits
                continue
            err = f"HTTP {status}"                                   # 4xx other than 429: give up
            break
        if err == "HTTP 429":
            self._blocked_until = time.time() + 60
            err = "rate limited by YTS - wait a minute, then press Refresh"
        stale = self.cached(base, params, stale_ok=True, endpoint=endpoint)
        if stale is not None:
            return stale
        raise RuntimeError(err)

    def fetch_details(self, base, movie_id):
        """Return full movie details dict from ``movie_details.json``.
        Includes cast, full synopsis and all torrent qualities."""
        params = {"movie_id": movie_id, "with_cast": "true", "with_images": "true"}
        data = self.fetch(base, params, endpoint="movie_details.json")
        return data.get("movie") or data

    def fetch_suggestions(self, base, movie_id):
        """Up to four related films from ``movie_suggestions.json`` (list of movie dicts)."""
        data = self.fetch(base, {"movie_id": movie_id}, endpoint="movie_suggestions.json")
        return list(data.get("movies") or [])

    def forget(self, base, params):
        """Drop one cached answer (the Refresh button) and lift any cool-down."""
        with self._flock:
            self._load().pop(self.key(base, params), None)
        self._blocked_until = 0.0


CLIENT = YtsClient()
atexit.register(lambda: CLIENT.flush())            # (CLIENT may have been swapped for another one by then)


def use_cache_dir(path):
    """Point the shared client's disk cache at <path>/yts_cache.json."""
    try:
        CLIENT.cache_file = os.path.join(str(path), "yts_cache.json")
        CLIENT._mem = None
    except Exception:
        pass
