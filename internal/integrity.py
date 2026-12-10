"""
intake.py - bring a finished download into the movie folder.

This is a MOVE and nothing else: afterwards the film is in the movie folder and no longer in the download folder.
No GUI in here, so the rules can be tested on their own.  The rules:

  * It never overwrites or merges into anything that exists.  A name clash gets " (2)", " (3)", ...
  * Same drive: one plain rename.  Nothing is copied, so nothing can end up half done.
  * Another drive: it copies into a hidden ".foyer-incoming-..." folder inside the movie folder (the Library
    ignores dot-folders), checks the copy against the original file by file (names and sizes), renames it into
    place, and ONLY THEN removes the original.  If anything fails before that, the original is untouched and the
    partial copy is cleaned up.
  * It refuses anything that looks like "the whole download folder": a drive root, the movie folder itself, a
    folder that contains the movie folder, or qBittorrent's save folder itself.
  * A single video file gets a folder of its own in the movie folder (that is how Foyer's Library lists films).
"""
import errno
import os
import shutil
import time
from pathlib import Path

CHUNK = 8 * 1024 * 1024
STAGE_PREFIX = ".foyer-incoming-"
SPACE_MARGIN = 64 * 1024 * 1024


class MoveError(Exception):
    """The move could not be done.  The message is written for the person (what happened, where the files are)."""


class Plan:
    """What would happen to one download.  kind: move | inside | missing | nolib | unsafe | nospace | unknown."""
    __slots__ = ("kind", "src", "lib", "reason", "size", "save")

    def __init__(self, kind, src="", lib="", reason="", size=0, save=""):
        self.kind, self.src, self.lib, self.reason, self.size, self.save = kind, src, lib, reason, size, save

    def __repr__(self):                                              # pragma: no cover
        return f"Plan({self.kind!r}, {self.src!r} -> {self.lib!r})"


class Result:
    __slots__ = ("dest", "copied", "leftover")

    def __init__(self, dest, copied=False, leftover=None):
        self.dest, self.copied, self.leftover = dest, copied, leftover


# ------------------------------------------------------------------ #
#  Planning (cheap: a few stat calls, no folder walking)               #
# ------------------------------------------------------------------ #
def _n(p):
    """A comparable form of a path (case-folded on Windows, symlinks resolved)."""
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(str(p)))))


def _inside(child, parent):
    return child != parent and child.startswith(parent.rstrip(os.sep) + os.sep)


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024.0


def tree_size(path):
    p = Path(path)
    try:
        if p.is_file():
            return p.stat().st_size
    except OSError:
        return 0
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.stat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def _device(path):
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def plan(content_path, library_dir, save_path="", check_space=False):
    """Decide what moving this download into `library_dir` would do.  Never changes anything.

    content_path - where qBittorrent says the files are (a file for a single-file torrent, else the folder)
    save_path    - qBittorrent's download folder for it (used to refuse "the whole download folder")
    check_space  - also walk the files and compare with the free space (only needed right before moving)
    """
    cp = (content_path or "").strip()
    lib = (library_dir or "").strip()
    if not cp:
        return Plan("unknown", reason="qBittorrent didn't say where the files are.")
    if not lib or not os.path.isdir(lib):
        return Plan("nolib", cp, lib, "No movie folder is set (or it can't be reached right now).")
    if not os.path.exists(cp):
        return Plan("missing", cp, lib, "The files aren't at the place qBittorrent reports "
                                        "(they were moved, or they're on another computer).")
    s, l = _n(cp), _n(lib)
    sv = _n(save_path) if (save_path or "").strip() else ""
    if s == l or _inside(l, s) or os.path.dirname(s) == s or (sv and (s == sv or _inside(sv, s))):
        return Plan("unsafe", cp, lib, "Its files aren't in a folder of their own, so Foyer won't move them "
                                       "(that could pull in your whole download folder).", 0, save_path)
    if _inside(s, l):
        return Plan("inside", cp, lib, "It's already in your movie folder.")
    size = 0
    if check_space:
        a, b = _device(cp), _device(lib)
        if not a or not b or a != b:                                 # a copy is needed: is there room?
            size = tree_size(cp)
            try:
                free = shutil.disk_usage(lib).free
            except OSError:
                free = None
            if free is not None and free < size + SPACE_MARGIN:
                return Plan("nospace", cp, lib, f"Not enough free space in your movie folder's drive "
                                                f"({human(size)} needed, {human(free)} free). Nothing was changed.",
                            size)
    return Plan("move", cp, lib, "", size, save_path)


# ------------------------------------------------------------------ #
#  Moving                                                              #
# ------------------------------------------------------------------ #
def _unique(path):
    p = Path(path)
    if not p.exists():
        return p
    for i in range(2, 1000):
        q = p.with_name(f"{p.name} ({i})")
        if not q.exists():
            return q
    raise MoveError("Couldn't find a free name for it in your movie folder.")


def _targets(src, lib):
    """(wrap_dir or None, final path).  A loose file gets a folder named after it; a folder keeps its name."""
    src, lib = Path(src), Path(lib)
    if src.is_dir():
        return None, _unique(lib / src.name)
    wrap = _unique(lib / (src.stem or src.name))
    return wrap, wrap / src.name


def _manifest(path):
    """{relative file name: size} - what 'the same files' means when checking a copy."""
    p = Path(path)
    if p.is_file():
        return {p.name: p.stat().st_size}
    out = {}
    for root, _dirs, files in os.walk(p):
        for f in files:
            full = os.path.join(root, f)
            out[os.path.relpath(full, p).replace(os.sep, "/")] = os.stat(full).st_size
    return out


def _cross_device(e):
    return e.errno == errno.EXDEV or getattr(e, "winerror", None) == 17


def _rename(src, wrap, dest, tries, wait, sleep):
    """Same-drive move.  Raises _CrossDevice if it turns out to be another drive.  A file still held open
    (qBittorrent letting go of it) is retried for a few seconds."""
    last = None
    for i in range(tries):
        made = False
        try:
            if wrap is not None:
                wrap.mkdir()
                made = True
            os.rename(src, dest)
            return
        except OSError as e:
            if made:
                try:
                    wrap.rmdir()                                    # (the empty folder we just made)
                except OSError:
                    pass
            if _cross_device(e):
                raise _CrossDevice()
            last = e
            if isinstance(e, PermissionError) or getattr(e, "winerror", None) in (5, 32, 33):
                sleep(wait)                                         # in use for the moment: try again
                continue
            break
    raise MoveError(f"Couldn't move it into your movie folder ({last}). Nothing was changed - "
                    f"the files are still at {src}.")


class _CrossDevice(Exception):
    pass


def _copy_file(src, dst, tick):
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            b = fi.read(CHUNK)
            if not b:
                break
            fo.write(b)
            tick(len(b))
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass


def move(pl, progress=None, tries=8, wait=0.6, sleep=time.sleep):
    """Carry out a plan whose kind is 'move'.  Returns a Result; raises MoveError (the original is then still
    where it was).  progress(done_bytes, total_bytes) is called now and then during a cross-drive copy."""
    if pl.kind != "move":
        raise MoveError(pl.reason or "Nothing to move.")
    src, lib = Path(pl.src), Path(pl.lib)
    if not src.exists():
        raise MoveError(f"The files are no longer at {src}.")
    if not lib.is_dir():
        raise MoveError("Your movie folder can't be reached right now.")
    # re-check the guards: the plan may be a little old
    again = plan(str(src), str(lib), pl.save)
    if again.kind != "move":
        raise MoveError(again.reason)
    wrap, dest = _targets(src, lib)
    try:
        _rename(src, wrap, dest, tries, wait, sleep)
        return Result(dest)
    except _CrossDevice:
        pass
    return _copy_swap_remove(src, lib, wrap, dest, progress)


def _copy_swap_remove(src, lib, wrap, dest, progress):
    before = _manifest(src)
    total = sum(before.values())
    stage = lib / f"{STAGE_PREFIX}{os.getpid()}-{int(time.time())}"
    state = {"done": 0, "last": 0.0}
    made_wrap = False

    def tick(n):
        state["done"] += n
        now = time.monotonic()
        if progress and now - state["last"] >= 0.25:
            state["last"] = now
            progress(state["done"], total)

    try:
        stage.mkdir()
        target = stage / src.name
        if src.is_dir():
            for root, dirs, files in os.walk(src):
                rel = os.path.relpath(root, src)
                out = target if rel == "." else target / rel
                out.mkdir(parents=True, exist_ok=True)
                for f in files:
                    _copy_file(os.path.join(root, f), out / f, tick)
        else:
            _copy_file(src, target, tick)
        if _manifest(target) != before:
            raise MoveError("The copy didn't match the original, so nothing was moved. The files are still "
                            f"at {src}.")
        if wrap is not None:
            wrap.mkdir()
            made_wrap = True
        os.rename(target, dest)                                     # same drive as the stage folder: instant
        made_wrap = False                                           # (it now holds the film)
    except MoveError:
        _cleanup(stage, wrap if made_wrap else None)
        raise
    except OSError as e:
        _cleanup(stage, wrap if made_wrap else None)
        raise MoveError(f"Couldn't copy it into your movie folder ({e}). Nothing was changed - the files are "
                        f"still at {src}.")
    except BaseException:
        _cleanup(stage, wrap if made_wrap else None)
        raise
    _cleanup(stage, None)
    if progress:
        progress(total, total)
    # ---- the copy is in place and verified: only now does the original go ---------------------------------
    try:
        if _manifest(src) != before:
            return Result(dest, True, src)                          # it changed while copying: keep it, say so
        if src.is_dir():
            shutil.rmtree(src)
        else:
            os.remove(src)
    except OSError:
        return Result(dest, True, src)                              # couldn't clear the original: tell the person
    return Result(dest, True, None)


def _cleanup(stage, wrap):
    """Remove OUR partial copy (the hidden staging folder, and the empty film folder we made)."""
    shutil.rmtree(stage, ignore_errors=True)
    if wrap is not None:
        try:
            wrap.rmdir()
        except OSError:
            pass
