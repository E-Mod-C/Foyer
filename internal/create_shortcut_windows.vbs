"""
corrections.py — "teach it once".

When a file name is too messy for Foyer (or Foyer picked the wrong film) you tell it which film it
really is - once.  The answer is remembered in the data folder (corrections.json, so it travels with
the drive) and used on every later run: the same file, another release of it, or a re-download by the
same release group are all recognised without another look-up.

Also keeps the list of "things to check" the last run left behind (pending.json), which the
"Fix matches" window works through.   No GUI code here.
"""
import json
import os
import re
import threading
import time
import unicodedata

import paths

_lock = threading.Lock()
_mem = {}                                   # file -> (mtime, data)


def _file(name):
    return paths.data_dir() / name


def _read(name, default):
    f = _file(name)
    try:
        st = f.stat().st_mtime
    except OSError:
        return default
    hit = _mem.get(str(f))
    if hit and hit[0] == st:
        return hit[1]
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return default
    _mem[str(f)] = (st, data)
    return data


def _write(name, data):
    f = _file(name)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)
        _mem.pop(str(f), None)
        return True
    except OSError:
        return False


# ------------------------------------------------------------------ keys
def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def key_for(title, year=None):
    y = str(year) if year and str(year).isdigit() else ""
    return f"{norm(title)}|{y}"


# ------------------------------------------------------------------ taught matches
def items():
    d = _read("corrections.json", {})
    return list((d.get("items") or {}).values())


def find(title, year=None):
    """The taught entry for this (cleaned) title, or None.  A name that carried a year matches
    exactly first; a taught name without a year matches any year."""
    t = norm(title)
    if not t:
        return None
    d = (_read("corrections.json", {}).get("items") or {})
    y = str(year) if year and str(year).isdigit() else ""
    hit = d.get(f"{t}|{y}")
    if hit:
        return hit
    hit = d.get(f"{t}|")
    if hit and y:                                    # a remake with another year is not the same film
        ry = str((hit.get("result") or {}).get("year") or "")
        if ry.isdigit() and abs(int(ry) - int(y)) > 1:
            return None
    return hit


def teach(title, year, result, name=""):
    """Remember: files called `title` (+year) are `result` (a TMDB match dict)."""
    if not norm(title) or not result:
        return None
    with _lock:
        d = dict(_read("corrections.json", {}) or {})
        its = dict(d.get("items") or {})
        k = key_for(title, year)
        its[k] = {"key": k, "title": title, "year": str(year or ""), "name": name or title,
                  "result": {x: v for x, v in result.items() if not str(x).startswith("_")},
                  "added": time.strftime("%Y-%m-%d")}
        d["v"], d["items"] = 1, its
        _write("corrections.json", d)
    return its[k]


def forget(key):
    with _lock:
        d = dict(_read("corrections.json", {}) or {})
        its = dict(d.get("items") or {})
        if its.pop(key, None) is not None:
            d["items"] = its
            _write("corrections.json", d)
            return True
    return False


# ------------------------------------------------------------------ things the last run flagged
def pending():
    return list(_read("pending.json", {}).get("items") or [])


def set_pending(items_, dry_run=False):
    return _write("pending.json", {"v": 1, "time": time.strftime("%Y-%m-%d %H:%M"),
                                   "dry_run": bool(dry_run), "items": list(items_)})


def resolve_pending(path):
    """Drop the pending entry for this file (after the user fixed it)."""
    with _lock:
        d = dict(_read("pending.json", {}) or {})
        keep = [i for i in (d.get("items") or []) if i.get("path") != path]
        if len(keep) != len(d.get("items") or []):
            d["items"] = keep
            _write("pending.json", d)


# ------------------------------------------------------------------ where a film came from
# "The Rage (2026) [720p] [BluRay] [YTS.GG]" becomes "Wrath (2026)" when the match is wrong - so the Fix
# match window keeps the names a film arrived with and searches for those, not for the wrong title.
def note_origins(items_):
    """items_: {folder name: {"file": original file name, "folder": original folder name or ""}}"""
    if not items_:
        return
    with _lock:
        d = dict(_read("origins.json", {}) or {})
        its = dict(d.get("items") or {})
        for name, v in items_.items():
            its[norm(name)] = {"name": name, "file": v.get("file", ""), "folder": v.get("folder", ""),
                               "added": time.strftime("%Y-%m-%d")}
        d["v"], d["items"] = 1, its
        _write("origins.json", d)


def origin_of(folder_name):
    """{"file":..., "folder":...} the folder was called before Foyer renamed it, or None."""
    return ((_read("origins.json", {}).get("items") or {}).get(norm(folder_name)))


def move_origin(old_name, new_name):
    """A film's folder was renamed (by Fix match): its origin follows it."""
    with _lock:
        d = dict(_read("origins.json", {}) or {})
        its = dict(d.get("items") or {})
        v = its.pop(norm(old_name), None)
        if v is None:
            return
        v["name"] = new_name
        its[norm(new_name)] = v
        d["v"], d["items"] = 1, its
        _write("origins.json", d)
