"""
qbt.py — Foyer's link to qBittorrent.  No GUI code here.

It speaks qBittorrent's Web API (v2) - the same API the `python-qbittorrent` package wraps - directly over
`requests`, so there is nothing extra to install.  (That package's last release is from 2022; qBittorrent 5
renamed pause/resume to stop/start, so this client tries whichever name the running qBittorrent knows.)

What is deliberately NOT here: any way to delete a torrent's FILES.  The only removal there is,
`Client.remove_keep_files`, always sends deleteFiles=false and refuses anything that is not an explicit
torrent hash - "remove the old torrent so it stops seeding" can never touch a film.

Your qBittorrent address / user name / password are kept on THIS computer (~/.movie_organizer/qbittorrent.json),
never copied onto the movie drive with the rest of Foyer's settings.
"""
import base64
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit, quote

import requests

import cleaner
import paths

DEFAULTS = {"enabled": False, "url": "http://localhost:8080", "user": "", "password": "",
            "save_path": "", "tag": "Foyer", "move_to_library": True}

_lock = threading.Lock()


# ================================================================== #
#  Settings (this computer only)                                       #
# ================================================================== #
def settings_file():
    return paths.LOCAL / "qbittorrent.json"


def load_settings():
    d = dict(DEFAULTS)
    try:
        raw = json.loads(settings_file().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            d.update({k: raw[k] for k in DEFAULTS if k in raw})
    except Exception:
        pass
    return d


def save_settings(s):
    out = {k: s.get(k, DEFAULTS[k]) for k in DEFAULTS}
    out["enabled"] = bool(out["enabled"])
    out["move_to_library"] = bool(out["move_to_library"])
    f = settings_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
    os.replace(tmp, f)
    try:
        os.chmod(f, 0o600)                       # holds a password: only you
    except OSError:
        pass
    return out


def configured(s=None):
    s = s or load_settings()
    return bool(s.get("enabled") and (s.get("url") or "").strip())


def normalize_url(url):
    """'localhost:8080' / 'http://192.168.1.5:8080/' / 'http://pi:8080/qbt/' -> 'http://host:port[/prefix]'."""
    u = (url or "").strip()
    if not u:
        return ""
    if "://" not in u:
        u = "http://" + u
    p = urlsplit(u)
    path = p.path.rstrip("/")
    if path.endswith("/api/v2"):
        path = path[:-len("/api/v2")]
    return f"{p.scheme}://{p.netloc}{path}"


# ================================================================== #
#  The Web API                                                         #
# ================================================================== #
class QbtError(Exception):
    """kind: unreachable | auth | banned | api"""
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


_HASH_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")


def _hashes(hs, allow_all=False):
    """'h1|h2' for a list of torrent hashes; ValueError for anything that is not a plain hash."""
    if isinstance(hs, str):
        hs = [hs]
    hs = [h for h in (hs or [])]
    if allow_all and hs == ["all"]:
        return "all"
    if not hs or not all(isinstance(h, str) and _HASH_RE.match(h) for h in hs):
        raise ValueError("expected explicit torrent hashes")
    return "|".join(h.lower() for h in hs)


class Client:
    def __init__(self, url, user="", password="", timeout=8, session=None):
        self.base = normalize_url(url)
        self.user, self.password = user or "", password or ""
        self.timeout = timeout
        self.s = session or requests.Session()
        self._origin = "{0.scheme}://{0.netloc}".format(urlsplit(self.base)) if self.base else ""
        self._stop_names = None            # ("stop", "start") on qBittorrent 5, ("pause", "resume") before
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, s=None, **kw):
        s = s or load_settings()
        return cls(s.get("url"), s.get("user"), s.get("password"), **kw)

    # -- plumbing ---------------------------------------------------------------------------
    def _req(self, method, path, _retry=True, **kw):
        if not self.base:
            raise QbtError("unreachable", "No qBittorrent address is set.")
        url = f"{self.base}/api/v2{path}"
        headers = {"Referer": self.base + "/", "Origin": self._origin}
        try:
            r = self.s.request(method, url, headers=headers, timeout=self.timeout, **kw)
        except requests.exceptions.SSLError:
            raise QbtError("unreachable", f"{self.base} answered with a certificate this computer doesn't trust. "
                                          "Use http:// if qBittorrent's Web UI isn't set up for https.")
        except requests.exceptions.Timeout:
            raise QbtError("unreachable", f"{self.base} didn't answer in time.")
        except requests.exceptions.RequestException:
            raise QbtError("unreachable", f"Can't reach qBittorrent at {self.base}. Is it running, with the Web "
                                          "UI switched on (Tools ▸ Options ▸ Web UI)?")
        if r.status_code in (401, 403) and not path.startswith("/auth/login"):
            if _retry and self.user:                      # the session expired / first call: log in, once
                self.login()
                return self._req(method, path, _retry=False, **kw)
            raise QbtError("auth", "qBittorrent wants a user name and password (Settings ▸ Downloads).")
        if r.status_code >= 400 and not path.startswith("/auth/login"):
            raise QbtError("api", f"qBittorrent said HTTP {r.status_code} for {path}")
        return r

    def login(self):
        r = self._req("POST", "/auth/login", data={"username": self.user, "password": self.password})
        # 200 "Ok." / 204 = in.  "Fails." (200 before 5.2) or 401 = wrong.  403 = this computer is banned.
        if r.status_code == 403:
            raise QbtError("banned", "qBittorrent has temporarily blocked this computer after too many wrong "
                                     "passwords. It lifts by itself after a while (or restart qBittorrent).")
        if r.status_code == 401 or (r.status_code == 200 and r.text.strip().lower().startswith("fail")):
            raise QbtError("auth", "qBittorrent refused that user name / password.")
        return True

    # -- reads -------------------------------------------------------------------------------
    def version(self):
        return self._req("GET", "/app/version").text.strip()

    def webapi_version(self):
        try:
            return self._req("GET", "/app/webapiVersion").text.strip()
        except QbtError:
            return ""

    def torrents(self, **params):
        return self._req("GET", "/torrents/info", params=params).json()

    def transfer(self):
        return self._req("GET", "/transfer/info").json()

    # -- actions -----------------------------------------------------------------------------
    def add_magnet(self, magnet, savepath="", tag="", paused=False):
        """Add one magnet link.  -> True when qBittorrent took it (False: it refused, e.g. a duplicate)."""
        fields = {"urls": (None, magnet)}
        if savepath:
            fields["savepath"] = (None, savepath)
        if tag:
            fields["tags"] = (None, tag)
        if paused:
            fields["paused"] = (None, "true")
            fields["stopped"] = (None, "true")          # (qBittorrent 5 spells it this way)
        r = self._req("POST", "/torrents/add", files=fields)
        return not r.text.strip().lower().startswith("fail")

    def _stopstart(self, which, hashes):
        h = _hashes(hashes, allow_all=True)
        names = [self._stop_names] if self._stop_names else [("stop", "start"), ("pause", "resume")]
        err = None
        for pair in names:
            try:
                self._req("POST", f"/torrents/{pair[0 if which == 'stop' else 1]}", data={"hashes": h})
                self._stop_names = pair
                return True
            except QbtError as e:
                if e.kind != "api" or "404" not in str(e):
                    raise
                err = e
        raise err

    def pause(self, hashes):
        return self._stopstart("stop", hashes)

    def resume(self, hashes):
        return self._stopstart("start", hashes)

    def recheck(self, hashes):
        self._req("POST", "/torrents/recheck", data={"hashes": _hashes(hashes)})

    def reannounce(self, hashes):
        self._req("POST", "/torrents/reannounce", data={"hashes": _hashes(hashes)})

    def remove_keep_files(self, hashes):
        """Remove torrents from qBittorrent so they stop seeding - the downloaded FILES STAY EXACTLY WHERE THEY
        ARE.  Explicit hashes only (never "all"); deleteFiles is always false."""
        h = _hashes(hashes)                                # raises on "all" / empty / junk
        self._req("POST", "/torrents/delete", data={"hashes": h, "deleteFiles": "false"})
        return True


def test_connection(s=None):
    """-> (ok, message, version).  Used by the Settings 'Test connection' button."""
    s = s or load_settings()
    if not normalize_url(s.get("url")):
        return False, "Type qBittorrent's address first (e.g. http://localhost:8080).", ""
    c = Client.from_settings(s, timeout=6)
    try:
        v = c.version()
        return True, f"Connected to qBittorrent {v.lstrip('v')}.", v
    except QbtError as e:
        return False, str(e), ""
    except Exception as e:                                  # noqa: BLE001 - never crash the Settings card
        return False, f"{e.__class__.__name__}: {e}", ""


# ================================================================== #
#  Reading a torrent                                                   #
# ================================================================== #
_UP = {"uploading", "stalledUP", "pausedUP", "stoppedUP", "queuedUP", "checkingUP", "forcedUP"}
_NO_ETA = 8640000


def is_complete(t):
    return (t.get("progress") or 0) >= 0.9999 or t.get("state") in _UP


def classify(t):
    """-> (kind, label).  kind: downloading | stalled | queued | paused | checking | error | missing |
    seeding | done | moving | meta"""
    st = t.get("state") or ""
    done = is_complete(t)
    if st == "error":
        return "error", "Error"
    if st == "missingFiles":
        return "missing", "Files missing"
    if st == "moving":
        return "moving", "Moving"
    if done:
        if st in ("pausedUP", "stoppedUP") or st.startswith(("paused", "stopped")):
            return "done", "Complete"
        if st == "checkingUP":
            return "checking", "Checking"
        if st in ("uploading", "forcedUP", "stalledUP", "queuedUP"):
            return "seeding", "Seeding"
        return "done", "Complete"
    if st in ("downloading", "forcedDL"):
        return "downloading", "Downloading"
    if st in ("metaDL", "forcedMetaDL"):
        return "meta", "Getting info"
    if st == "stalledDL":
        return "stalled", "Stalled"
    if st == "queuedDL":
        return "queued", "Queued"
    if st in ("pausedDL", "stoppedDL"):
        return "paused", "Paused"
    if st in ("checkingDL", "checkingResumeData", "allocating"):
        return "checking", "Checking"
    return "paused" if st.startswith(("paused", "stopped")) else "stalled", st or "Unknown"


def can_remove_old(t):
    """The 'Remove old torrent' button: only for a fully downloaded film (seeding, stopped, or whose files
    Foyer has since renamed)."""
    return classify(t)[0] in ("seeding", "done", "missing") and (t.get("progress") or 0) >= 0.9999


def fmt_size(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            if u == "B":
                return f"{int(n)} B"
            return f"{n:.0f} {u}" if (u == "KB" or n >= 100) else f"{n:.1f} {u}"
        n /= 1024.0


def fmt_speed(n):
    return f"{fmt_size(n)}/s"


def fmt_eta(sec, speed=0):
    sec = int(sec or 0)
    if sec >= _NO_ETA or sec <= 0:
        return "" if not speed else "…"
    m = (sec + 59) // 60
    if m < 60:
        return f"{m} min" if m > 1 else "1 min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m:02d} min"
    return f"{h // 24} days"


def parse_name(name):
    """'The Rage (2026) [720p] [BluRay] [YTS.MX]' -> ('The Rage', '2026', '720p')."""
    t, y, q = cleaner.rough_clean(name or "")
    return t or (name or ""), y or "", q or ""


# ================================================================== #
#  Magnets and what Foyer knows about each download                   #
# ================================================================== #
def hash_from_magnet(m):
    mm = re.search(r"xt=urn:btih:([0-9A-Za-z]+)", m or "")
    if not mm:
        return ""
    h = mm.group(1)
    if len(h) == 40:
        return h.lower()
    if len(h) == 32:                                      # base32 form
        try:
            return base64.b32decode(h.upper()).hex()
        except Exception:
            return ""
    return ""


def _meta_file():
    return paths.LOCAL / "downloads.json"                    # tied to THIS computer's qBittorrent, so not on the drive


def _meta_all():
    try:
        d = json.loads(_meta_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def meta_get(h):
    return (_meta_all().get("items") or {}).get((h or "").lower())


def meta_put(h, **kw):
    """Remember title / year / cover for a download (so its card shows the right poster at once)."""
    h = (h or "").lower()
    if not h:
        return
    with _lock:
        d = _meta_all()
        its = dict(d.get("items") or {})
        cur = dict(its.get(h) or {})
        cur.update({k: v for k, v in kw.items() if v not in (None, "")})
        cur.setdefault("t", int(time.time()))
        its[h] = cur
        if len(its) > 400:                                # keep it small: drop the oldest-added extras
            for k in sorted(its, key=lambda x: its[x].get("t", 0))[:len(its) - 400]:
                its.pop(k, None)
        f = _meta_file()
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_name(f.name + ".tmp")
            tmp.write_text(json.dumps({"v": 1, "items": its}, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, f)
        except OSError:
            pass


def cover_for(title, year, tmdb_key="", yts_base="", session=None):
    """A poster URL for a download called `title` (year): TMDB when there is a key, else YTS.  None if unknown."""
    if not (title or "").strip():
        return None
    s = session or requests
    if tmdb_key:
        try:
            import tmdb
            for r in tmdb.search_many(title, year or None, tmdb_key, s, limit=3):
                if r.get("thumb_url"):
                    return r["thumb_url"]
        except Exception:
            pass
    if yts_base:
        try:
            import ytsapi
            data = ytsapi.CLIENT.fetch(yts_base, {"query_term": title, "limit": 5})
            movies = data.get("movies") or []
            best = [m for m in movies if year and str(m.get("year")) == str(year)] or movies
            for m in best:
                if m.get("medium_cover_image"):
                    return m["medium_cover_image"]
        except Exception:
            pass
    return None


def send_magnet(magnet, title="", year="", cover="", quality="", settings=None, session=None):
    """Hand a magnet link to qBittorrent and remember what it is.  -> (ok, message, hash)"""
    s = settings or load_settings()
    if not configured(s):
        return False, "qBittorrent isn't set up (Settings ▸ Downloads).", ""
    h = hash_from_magnet(magnet)
    try:
        c = Client.from_settings(s, session=session)
        if h:
            have = [t for t in c.torrents(hashes=h) if (t.get("hash") or "").lower() == h]
            if have:
                meta_put(h, title=title, year=year, cover=cover, quality=quality)
                return True, "Already in qBittorrent.", h
        ok = c.add_magnet(magnet, savepath=(s.get("save_path") or "").strip(), tag=(s.get("tag") or "").strip())
    except QbtError as e:
        return False, str(e), h
    if not ok:
        return False, "qBittorrent didn't accept that link.", h
    if h:
        meta_put(h, title=title, year=year, cover=cover, quality=quality)
    return True, "Sent to qBittorrent.", h
