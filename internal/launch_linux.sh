"""
integrity.py — is every film still on the drive, and still intact?   (no GUI code)

Foyer keeps a manifest of the video files on the drive (<data folder>/manifest.json: size, date, a quick
fingerprint and, after a deep verify, a full SHA-256).  From that it can tell you

    check()        which films have VANISHED (deleted, drive swapped, folder moved) - a few seconds,
                   it only looks at names and sizes.  Renamed / moved films are recognised by their
                   fingerprint, so tidying with the Organizer never raises a false alarm.
    deep_verify()  which files have been silently DAMAGED (a failing USB stick flips bits without
                   changing the date).  Reads every byte, so it is slow: it can be stopped any time and
                   carries on where it left off, oldest-verified files first.
    disk(), biggest(), duplicates()   the "Space view".
"""
import hashlib
import json
import os
import shutil
import time
from pathlib import Path

import cleaner
import paths

MIN_TRACK = 20 * 1024 * 1024          # videos smaller than this (samples, trailers) aren't tracked...
CHUNK = 64 * 1024                     # ...unless a film has nothing bigger
MAX_DEPTH = 2                         # <film folder>/<one level of sub-folders>
MAX_ENTRIES = 250_000                 # a folder bigger than this is not a movie folder
SKIP = {"metamedia"}
SYSTEM = {"system volume information", "lost+found", "recycler", "recycled", "found.000"}
MTIME_SLACK = 3                       # FAT stores dates in 2-second steps


# ------------------------------------------------------------------ manifest file
def manifest_file(root):
    d = paths.data_dir()
    if paths.is_portable():
        return d / "manifest.json"
    key = os.path.normcase(os.path.abspath(str(root))).rstrip("\\/")
    return d / ("manifest_%s.json" % hashlib.md5(key.encode()).hexdigest()[:8])


def load(root):
    try:
        m = json.loads(manifest_file(root).read_text(encoding="utf-8"))
        if isinstance(m.get("files"), dict):
            return m
    except Exception:
        pass
    return {"v": 1, "files": {}, "created": "", "checked": "", "deep": ""}


def save(root, m):
    f = manifest_file(root)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(m, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)
        return True
    except OSError:
        return False


def _stamp():
    return time.strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ looking at the drive
def _walk(path, rel, depth, out, budget):
    try:
        entries = list(os.scandir(path))
    except OSError:
        return
    budget[0] -= len(entries)
    for e in entries:
        if budget[0] < 0:
            return
        try:
            if e.is_file(follow_symlinks=False):
                if cleaner.is_video(e.name):
                    st = e.stat()
                    out.append((rel + "/" + e.name, st.st_size, int(st.st_mtime)))
            elif e.is_dir(follow_symlinks=False) and depth < MAX_DEPTH \
                    and not e.name.startswith(".") and e.name.lower() not in SKIP:
                _walk(e.path, rel + "/" + e.name, depth + 1, out, budget)
        except OSError:
            continue


def scan(root):
    """{relpath: (size, mtime)} of the video files that matter, or None when the folder isn't readable."""
    try:
        top = list(os.scandir(root))
    except OSError:
        return None
    out, budget = {}, [MAX_ENTRIES]
    for e in top:
        if e.name.startswith((".", "$")) or e.name.lower() in SYSTEM:
            continue
        if budget[0] < 0:
            return None                                           # far too big to be a movie folder
        try:
            if e.is_file(follow_symlinks=False):
                if cleaner.is_video(e.name):
                    st = e.stat()
                    out[e.name] = (st.st_size, int(st.st_mtime))
            elif e.is_dir(follow_symlinks=False) and e.name.lower() not in SKIP:
                found = []
                _walk(e.path, e.name, 1, found, budget)
                keep = [f for f in found if f[1] >= MIN_TRACK]
                if not keep and found:
                    keep = [max(found, key=lambda f: f[1])]
                for rel, size, mt in keep:
                    out[rel] = (size, mt)
        except OSError:
            continue
    return out


def film_of(rel):
    """A film is its top-level folder (or the loose file itself)."""
    return rel.split("/", 1)[0] if "/" in rel else Path(rel).stem


def fingerprint(path, size=None):
    """Cheap identity: the size plus three 64 KB samples (start, middle, end).  Reads ~200 KB."""
    size = os.path.getsize(path) if size is None else size
    h = hashlib.sha1(str(size).encode())
    with open(path, "rb") as f:
        for off in (0, max(0, size // 2 - CHUNK // 2), max(0, size - CHUNK)):
            f.seek(off)
            h.update(f.read(CHUNK))
    return h.hexdigest()[:20]


def _fp(root, rel, size):
    try:
        return fingerprint(Path(root) / rel, size)
    except OSError:
        return ""


def _same_time(a, b):
    """Same modification date?  Tolerates FAT's 2-second rounding and the whole-quarter-hour jump FAT32
    sticks show when the time zone / daylight saving differs between two computers."""
    d = abs(int(a) - int(b))
    if d <= MTIME_SLACK:
        return True
    r = d % 900
    return d <= 14 * 3600 + 900 and min(r, 900 - r) <= MTIME_SLACK


# ------------------------------------------------------------------ the quick check
class Report:
    def __init__(self):
        self.offline = False        # the movie folder can't be read (drive not plugged in)
        self.baseline = False       # first look at this drive: nothing to compare with yet
        self.missing = []           # [{"film", "files": [rel], "size", "whole"}]
        self.damaged = []           # [{"rel", "film", "why", "size"}]
        self.changed = []           # rel paths that were edited on purpose (baseline refreshed)
        self.moved = []             # (old rel, new rel)
        self.new = 0
        self.total = 0
        self.drive_mismatch = False

    @property
    def problems(self):
        return len(self.missing) + len(self.damaged)

    def signature(self):
        """Stable text for 'has anything new gone wrong since the user last saw this?'"""
        return "|".join(sorted([m["film"] for m in self.missing] + [d["rel"] for d in self.damaged]))


def check(root, stop=None, progress=None):
    """Compare the drive with the manifest.  Cheap: names, sizes and dates (+ a few KB per new file).
    Missing entries stay in the manifest - and keep being reported - until you Forget them."""
    rep = Report()
    now = scan(root)
    if now is None:
        rep.offline = True
        return rep
    m = load(root)
    files = m["files"]
    rep.total = len(now)
    first = not files

    gone = [r for r in files if r not in now]
    fresh = [r for r in now if r not in files]

    # renamed / moved (the Organizer does this all the time): same size + same fingerprint
    by_size = {}
    for r in gone:
        by_size.setdefault(files[r]["size"], []).append(r)
    taken = set()
    for r in fresh:
        cands = [g for g in by_size.get(now[r][0], []) if g not in taken]
        if not cands:
            continue
        fp = _fp(root, r, now[r][0])
        for g in cands:
            if fp and files[g].get("fp") == fp:
                rec = files.pop(g)
                rec["mtime"] = now[r][1]
                files[r] = rec
                taken.add(g)
                rep.moved.append((g, r))
                break
    gone = [r for r in gone if r not in taken]
    fresh = [r for r in fresh if r not in files]

    # new files get a baseline
    n = 0
    for r in fresh:
        if stop is not None and stop.is_set():
            break
        size, mt = now[r]
        files[r] = {"size": size, "mtime": mt, "fp": _fp(root, r, size), "sha": "", "sha_t": "",
                    "added": _stamp()}
        rep.new += 1
        n += 1
        if progress and n % 20 == 0:
            progress(n, len(fresh))

    # files that are still there: same as before?
    for r, (size, mt) in now.items():
        rec = files.get(r)
        if not rec or r in fresh:
            continue
        if rec["size"] == size and _same_time(rec["mtime"], mt):
            rec["mtime"] = mt                                  # (zone / daylight-saving shift: just follow it)
            continue
        if _same_time(rec["mtime"], mt):                      # size moved, date didn't: that is damage
            if rec.get("bad") != "truncated":
                rec["bad"] = "truncated"
        else:                                                  # edited on purpose: take the new state
            rec.update(size=size, mtime=mt, fp=_fp(root, r, size), sha="", sha_t="")
            rec.pop("bad", None)
            rep.changed.append(r)

    # report
    byfilm = {}
    for r in gone:
        byfilm.setdefault(film_of(r), []).append(r)
    for film, rels in sorted(byfilm.items(), key=lambda kv: kv[0].lower()):
        allrels = [r for r in files if film_of(r) == film]
        rep.missing.append({"film": film, "files": sorted(rels),
                            "size": sum(files[r]["size"] for r in rels),
                            "whole": len(rels) == len(allrels)})
    for r, rec in files.items():
        if rec.get("bad") and r in now:
            rep.damaged.append({"rel": r, "film": film_of(r), "why": rec["bad"], "size": rec["size"]})
    rep.damaged.sort(key=lambda d: d["rel"].lower())
    rep.baseline = first and bool(now)
    if len(gone) >= 5 and len(gone) > 0.5 * max(1, len(files)):
        rep.drive_mismatch = True

    if not (stop is not None and stop.is_set()):
        m["checked"] = _stamp()
        if not m.get("created"):
            m["created"] = _stamp()
    save(root, m)
    return rep


def forget(root, films=None, rels=None):
    """'I removed that on purpose' - stop reporting these."""
    m = load(root)
    films, rels = set(films or ()), set(rels or ())
    for r in list(m["files"]):
        if film_of(r) in films or r in rels:
            del m["files"][r]
    save(root, m)


def accept(root, rel):
    """'That file is fine as it is' - take its current state as the new baseline."""
    m = load(root)
    rec = m["files"].get(rel)
    p = Path(root) / rel
    if rec and p.exists():
        st = p.stat()
        rec.update(size=st.st_size, mtime=int(st.st_mtime), fp=_fp(root, rel, st.st_size), sha="", sha_t="")
        rec.pop("bad", None)
        save(root, m)


def status(root):
    """One-line facts for the Organizer page, read from the manifest only (instant)."""
    m = load(root)
    n = len(m["files"])
    done = sum(1 for r in m["files"].values() if r.get("sha"))
    return {"files": n, "hashed": done, "checked": m.get("checked", ""), "deep": m.get("deep", ""),
            "bytes": sum(r["size"] for r in m["files"].values())}


# ------------------------------------------------------------------ deep verify
def deep_verify(root, stop, progress=None, save_every=20.0):
    """Read every file in full and compare with the SHA-256 stored last time.
    Never-hashed files go first, then the ones verified longest ago.  Stop any time: progress is kept.
    Returns {"verified", "bytes", "corrupt": [rel], "unreadable": [rel], "changed": int,
             "stopped", "left"}."""
    m = load(root)
    now = scan(root)
    out = {"verified": 0, "bytes": 0, "corrupt": [], "unreadable": [], "changed": 0,
           "stopped": False, "left": 0}
    if now is None:
        out["stopped"] = True
        return out
    files = m["files"]
    todo = [r for r in files if r in now]
    todo.sort(key=lambda r: (bool(files[r].get("sha")), files[r].get("sha_t", ""), r.lower()))
    total_b = sum(files[r]["size"] for r in todo)
    done_b = 0
    t0 = last_save = last_ui = time.time()
    for i, r in enumerate(todo):
        if stop.is_set():
            out["stopped"] = True
            out["left"] = len(todo) - i
            break
        rec, (size, mt) = files[r], now[r]
        if progress:
            progress(i, len(todo), done_b, total_b, r, done_b / max(1e-6, time.time() - t0))
        if rec.get("bad") in ("corrupt", "truncated", "unreadable") and rec.get("sha"):
            done_b += rec["size"]
            continue                                           # already known bad: waits for the user
        h = hashlib.sha256()
        try:
            with open(Path(root) / r, "rb") as f:
                while True:
                    if stop.is_set():
                        raise InterruptedError
                    b = f.read(4 * 1024 * 1024)
                    if not b:
                        break
                    h.update(b)
                    done_b += len(b)
                    if progress and time.time() - last_ui > 0.25:
                        last_ui = time.time()
                        progress(i, len(todo), done_b, total_b, r, done_b / max(1e-6, time.time() - t0))
        except InterruptedError:
            out["stopped"] = True
            out["left"] = len(todo) - i
            break
        except FileNotFoundError:
            continue                                            # vanished meanwhile: check() reports that
        except OSError:
            rec["bad"] = "unreadable"
            out["unreadable"].append(r)
            continue
        digest = h.hexdigest()
        if rec["size"] != size and _same_time(rec["mtime"], mt):
            rec["bad"] = "truncated"
            out["corrupt"].append(r)
        elif rec.get("sha") and rec["size"] == size and _same_time(rec["mtime"], mt):
            if digest == rec["sha"]:
                rec["sha_t"], rec["mtime"] = _stamp(), mt
                out["verified"] += 1
            else:
                rec["bad"] = "corrupt"                          # same size, same date, different bytes
                out["corrupt"].append(r)
        else:                                                   # first hash, or edited on purpose
            if rec.get("sha"):
                out["changed"] += 1
            rec.update(size=size, mtime=mt, sha=digest, sha_t=_stamp(), fp=_fp(root, r, size))
            rec.pop("bad", None)
            out["verified"] += 1
        out["bytes"] += size
        if time.time() - last_save > save_every:
            save(root, m)
            last_save = time.time()
    if not out["stopped"]:
        m["deep"] = _stamp()
    save(root, m)
    if progress:
        progress(len(todo), len(todo), done_b, total_b, "", 0.0)
    return out


# ------------------------------------------------------------------ Space view
def disk(root):
    """(total, used, free) bytes of the drive holding `root`, or None."""
    try:
        u = shutil.disk_usage(str(root))
        return u.total, u.used, u.free
    except (OSError, ValueError):
        return None


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else (f"{n:.1f} {unit}" if n < 100 else f"{n:.0f} {unit}")
        n /= 1024


def _films(files):
    out = {}
    for r, rec in files.items():
        out.setdefault(film_of(r), []).append(r)
    return out


def biggest(root, n=25, now=None):
    """The n largest tracked files: [{"rel", "film", "size"}]."""
    now = scan(root) if now is None else now
    rows = [{"rel": r, "film": film_of(r), "size": s} for r, (s, _m) in (now or {}).items()]
    rows.sort(key=lambda d: -d["size"])
    return rows[:n]


def _keeper(rels):
    """Which of several copies to keep: a properly named folder beats '(copy)', then the shorter path."""
    return sorted(rels, key=lambda r: ("(copy" in r.lower(), len(r), r.lower()))[0]


def _name_key(film):
    t, y, _q = cleaner.rough_clean(film)
    t = t or film
    import corrections
    return corrections.key_for(t, y)


def _tmdb_id(root, film):
    try:
        import libmeta
        d = libmeta.read_info(Path(root) / film) or {}
        return d.get("tmdb_id") or d.get("id")
    except Exception:
        return None


def duplicates(root, now=None):
    """Find wasted space.
       exact    - files with the very same content in two places  (safe to remove any but one)
       versions - the same film in two folders (e.g. 720p and 1080p)  (you choose which to keep)
       -> {"exact": [{"size", "keep", "files": [rel]}], "versions": [{"title", "keep", "films": [{film,size}]}],
           "save_exact": bytes, "save_versions": bytes}"""
    now = scan(root) if now is None else now
    now = now or {}
    m = load(root)
    files = m["files"]
    out = {"exact": [], "versions": [], "save_exact": 0, "save_versions": 0}

    # exact copies: same size + same fingerprint (full hash when we have it)
    groups = {}
    sizes = {}
    for _r, (size, _mt) in now.items():
        sizes[size] = sizes.get(size, 0) + 1
    for r, (size, _mt) in now.items():
        if sizes[size] < 2:
            continue                                            # nothing else is that big: can't be a copy
        rec = files.get(r)
        ident = (rec.get("sha") or rec.get("fp")) if rec else ""
        if not ident:
            ident = _fp(root, r, size)
        if ident:
            groups.setdefault((size, ident), []).append(r)
    in_exact = set()
    for (size, _i), rels in groups.items():
        if len(rels) > 1:
            keep = _keeper(rels)
            out["exact"].append({"size": size, "keep": keep, "files": sorted(rels)})
            out["save_exact"] += size * (len(rels) - 1)
            in_exact.update(rels)
    out["exact"].sort(key=lambda g: -g["size"] * (len(g["files"]) - 1))

    # the same film in several folders
    fsize = {}
    for r, (size, _mt) in now.items():
        fsize[film_of(r)] = fsize.get(film_of(r), 0) + size
    parent = {f: f for f in fsize}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_by = {}
    for f in fsize:
        for k in ("n:" + _name_key(f), ("i:%s" % _tmdb_id(root, f)) if _tmdb_id(root, f) else None):
            if not k:
                continue
            if k in first_by:
                parent[find(f)] = find(first_by[k])
            else:
                first_by[k] = f
    clusters = {}
    for f in fsize:
        clusters.setdefault(find(f), []).append(f)
    for fl in clusters.values():
        if len(fl) < 2:
            continue
        rels = [r for r in now if film_of(r) in fl]
        if all(r in in_exact for r in rels):
            continue                                            # already listed as exact copies
        keep = max(fl, key=lambda f: fsize[f])                  # suggestion: the biggest (usually best quality)
        rows = sorted(({"film": f, "size": fsize[f]} for f in fl), key=lambda d: -d["size"])
        out["versions"].append({"title": keep, "keep": keep, "films": rows})
        out["save_versions"] += sum(fsize[f] for f in fl if f != keep)
    out["versions"].sort(key=lambda g: -sum(r["size"] for r in g["films"] if r["film"] != g["keep"]))
    return out
