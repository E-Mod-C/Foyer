"""
userdata.py — your personal marks: My List and Watched, and where you stopped watching.

Stored in Foyer's data folder (see paths.py), not in the film folders, keyed by TMDB id
(or the folder name when a film has no id yet), so renames don't lose them.
"""
import json
import time
from pathlib import Path

import paths

FILE = paths.data_dir() / "userdata.json"
KINDS = ("list", "watched")

_data = None
_listeners = []


def _load():
    global _data
    if _data is None:
        _data = {k: set() for k in KINDS}
        _data["progress"] = {}
        try:
            raw = json.loads(FILE.read_text(encoding="utf-8"))
            for k in KINDS:
                _data[k] = set(map(str, raw.get(k, [])))
            if isinstance(raw.get("progress"), dict):
                _data["progress"] = raw["progress"]
        except Exception:
            pass
    return _data


def key(movie):
    meta = movie.get("meta") or {}
    return str(meta.get("tmdb_id") or Path(str(movie.get("folder", ""))).name)


def has(kind, movie):
    return key(movie) in _load()[kind]


def toggle(kind, movie):
    """Flip a mark; returns the new state."""
    d = _load()
    k = key(movie)
    if k in d[kind]:
        d[kind].discard(k)
        state = False
    else:
        d[kind].add(k)
        state = True
    _save()
    for cb in list(_listeners):
        try:
            cb()
        except Exception:
            pass
    return state


def mark(kind, movie, state):
    """Set a mark explicitly (toggle() flips)."""
    if has(kind, movie) != bool(state):
        toggle(kind, movie)


# -- where you stopped (the built-in player) -------------------------------------------------
FINISH_SECS = 15 * 60               # less than this left = you've seen the film (it's the credits)


def finished(pos, dur, part=0, parts=None):
    """True when what's left of the film is credits-length: under 15 minutes (never more than a fifth of a short
    film).  For a film split into parts only the last part counts."""
    try:
        pos, dur = float(pos or 0), float(dur or 0)
    except (TypeError, ValueError):
        return False
    if dur <= 0 or (parts and int(part) < int(parts) - 1):
        return False
    return dur - pos < min(FINISH_SECS, 0.2 * dur)


def _alive(v):
    return not finished(v.get("pos", 0), v.get("dur", 0), v.get("part", 0), v.get("parts"))


def keys(movie):
    """Every spelling of a film's key: its TMDB id once the info is loaded, always its folder name.  A film can be
    played before its info arrives (or after it is reloaded) so progress may sit under either."""
    k = key(movie)
    alt = Path(str(movie.get("folder", ""))).name
    return [k] if (not alt or alt == k) else [k, alt]


def progress(movie):
    """{"pos": seconds, "dur": seconds, "part": file index, "t": when} - or None if you haven't started it or
    have less than 15 minutes left (that counts as finished, so it isn't offered for resuming)."""
    d = _load()["progress"]
    for k in keys(movie):
        v = d.get(k)
        if v and _alive(v):
            return v
    return None


def set_progress(movie, pos, dur, part=0, parts=None):
    d = _load()["progress"]
    ks = keys(movie)
    for alt in ks[1:]:
        d.pop(alt, None)                                  # one entry per film, under its best key
    d[ks[0]] = {"pos": round(float(pos), 1), "dur": round(float(dur or 0), 1), "part": int(part),
                "t": int(time.time())}
    if parts:
        d[ks[0]]["parts"] = int(parts)
    _save()


def clear_progress(movie):
    d = _load()["progress"]
    if any([d.pop(k, None) is not None for k in keys(movie)]):
        _save()
        for cb in list(_listeners):
            try:
                cb()
            except Exception:
                pass


def in_progress():
    """Keys of films you started and didn't finish, most recent first.  Started = a minute in (or 2 %), so a
    quick look at the first scene doesn't count but a real sit-down always does."""
    d = _load()["progress"]
    def started(v):
        pos, dur = v.get("pos", 0), v.get("dur") or 0
        return bool(dur) and (pos >= 60 or pos / dur > 0.02) and pos / dur < 0.95 or v.get("part", 0) > 0
    return [k for k, v in sorted(d.items(), key=lambda kv: -kv[1].get("t", 0)) if started(v) and _alive(v)]


def rekey(old_keys, new_key):
    """A film turned out to be another film (Fix match): its My List / Watched marks and where you stopped
    follow it to the new key instead of being left behind on the wrong one."""
    d = _load()
    new_key = str(new_key)
    old_keys = [str(k) for k in old_keys if k and str(k) != new_key]
    moved = False
    for kind in KINDS:
        for k in old_keys:
            if k in d[kind]:
                d[kind].discard(k)
                d[kind].add(new_key)
                moved = True
    for k in old_keys:
        v = d["progress"].pop(k, None)
        if v is not None:
            moved = True
            d["progress"].setdefault(new_key, v)
    if moved:
        _save()
        notify()
    return moved


def notify():
    for cb in list(_listeners):
        try:
            cb()
        except Exception:
            pass


def on_change(cb):
    _listeners.append(cb)


def count(kind):
    return len(_load()[kind])


def _save():
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        d = _load()
        out = {k: sorted(d[k]) for k in KINDS}
        out["progress"] = d["progress"]
        FILE.write_text(json.dumps(out, indent=1), encoding="utf-8")
    except Exception:
        pass
