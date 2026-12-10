"""
paths.py — where Foyer keeps its own data (API keys, settings, My List, caches, undo journal).

By default the data lives in a hidden ".foyer" folder INSIDE your movie folder, so it travels with
the USB drive: plug the drive into another computer, pick the movie folder, and everything is back.
Turn that off in Settings -> About to keep the data on this computer (~/.movie_organizer) instead.

A tiny pointer stays on each computer (~/.movie_organizer/boot.json: the last movie folder and the
choice above) so the app knows where to look on start-up.  Standard library only (theme.py uses it).
"""
import json
import shutil
import sys
from pathlib import Path

LOCAL = Path.home() / ".movie_organizer"
BOOT = LOCAL / "boot.json"
NAME = ".foyer"
API_KEYS = ("tmdb_api_key", "fanart_api_key", "omdb_api_key", "gemini_api_key")
_FILES = ("config.json", "userdata.json", "collections.json", "recommendations.json", "tmdb_cache.json",
          "corrections.json", "pending.json", "origins.json", "manifest.json")
_DIRS = ("collection_posters", "suggest_posters", "undo")
_MAX_COPY_DIR = 50 * 1024 * 1024            # undo backups bigger than this stay behind


# -- the pointer on this computer ------------------------------------------------------------
def boot():
    try:
        return json.loads(BOOT.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_boot(**kw):
    d = boot()
    d.update(kw)
    try:
        LOCAL.mkdir(parents=True, exist_ok=True)
        BOOT.write_text(json.dumps(d, indent=1), encoding="utf-8")
    except Exception:
        pass


def last_path():
    """The movie folder used last on THIS computer (falls back to the old local config)."""
    p = boot().get("last_path")
    if p:
        return p
    try:
        return json.loads((LOCAL / "config.json").read_text(encoding="utf-8")).get("last_path", "")
    except Exception:
        return ""


def wants_portable():
    return bool(boot().get("portable", True))


def portable_dir(movie_path):
    """<movie folder>/.foyer (may not exist yet), or None when the folder isn't there."""
    try:
        p = Path(movie_path)
        return p / NAME if movie_path and p.is_dir() else None
    except Exception:
        return None


def _resolve():
    if wants_portable():
        d = portable_dir(last_path())
        if d is not None and d.is_dir():
            return d
    return LOCAL


_dir = _resolve()                            # where the data is right now


def data_dir():
    return _dir


def is_portable():
    return _dir != LOCAL


# -- moving between places --------------------------------------------------------------------
def _dir_size(p):
    return sum(f.stat().st_size for f in Path(p).rglob("*") if f.is_file())


def _copy_data(src, dst):
    """Copy the data files and small folders across (existing files at the target are replaced)."""
    src, dst = Path(src), Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for n in _FILES:
        if (src / n).is_file():
            shutil.copy2(src / n, dst / n)
    for n in _DIRS:
        s = src / n
        if s.is_dir():
            try:
                if _dir_size(s) <= _MAX_COPY_DIR:
                    shutil.copytree(s, dst / n, dirs_exist_ok=True)
            except Exception:
                pass


def _fill_missing_keys(src, dst):
    """The drive's settings win, but an API key it lacks is filled in from this computer's."""
    try:
        a = json.loads((Path(src) / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return
    f = Path(dst) / "config.json"
    try:
        b = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        b = {}
    changed = False
    for k in API_KEYS:
        if not (b.get(k) or "").strip() and (a.get(k) or "").strip():
            b[k] = a[k]
            changed = True
    if changed:
        try:
            f.write_text(json.dumps(b, indent=2), encoding="utf-8")
        except Exception:
            pass


def _hide(p):
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x2)      # FILE_ATTRIBUTE_HIDDEN
        except Exception:
            pass


def activate(d):
    """Make `d` the data folder: re-point every module that keeps files there."""
    global _dir
    _dir = Path(d)
    g = sys.modules.get
    m = g("config")
    if m:
        m.CONFIG_DIR, m.CONFIG_FILE = _dir, _dir / "config.json"
    m = g("userdata")
    if m:
        m.FILE, m._data = _dir / "userdata.json", None
    m = g("tmdb")
    if m:
        m.CACHE_FILE = _dir / "tmdb_cache.json"
    m = g("libmeta")
    if m:
        m.COLL_FILE, m.COLL_POST = _dir / "collections.json", _dir / "collection_posters"
        m.REC_FILE, m.REC_POST = _dir / "recommendations.json", _dir / "suggest_posters"
    m = g("organizer")
    if m:
        m.UNDO_DIR = _dir / "undo"
        m.UNDO_FILE = m.UNDO_DIR / "last_run.json"


def switch(movie_path, portable=None, create=True):
    """Point the data at the right place for `movie_path`.  Returns one of
         "same"    already there            "found"   the drive already had settings -> loaded them
         "created" settings now saved on the drive (copied from this computer)
         "local"   data moved back to this computer        "nopath"  no such folder
         "failed"  the drive can't be written (read-only?) - data stays where it was
         "none"    create=False and the drive has no settings yet (nothing changed)"""
    if portable is None:
        portable = wants_portable()
    save_boot(portable=bool(portable))
    if not portable:
        if _dir == LOCAL:
            return "same"
        try:
            _copy_data(_dir, LOCAL)
        except Exception:
            return "failed"
        activate(LOCAL)
        return "local"
    target = portable_dir(movie_path)
    if target is None:
        return "nopath"
    if target == _dir:
        return "same"
    if target.is_dir():                                   # the drive has its own settings: use them
        _fill_missing_keys(_dir, target)
        activate(target)
        return "found"
    if not create:
        return "none"
    try:
        _copy_data(_dir, target)
        _hide(target)
    except Exception:
        return "failed"
    activate(target)
    return "created"
