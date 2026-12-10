"""
enginesetup.py — one-click setup of the built-in player's engine (Windows, 64-bit).

The player needs two small things that Python doesn't ship with:

    mpv.py          (python-mpv: the Python side, a single file, from PyPI)
    libmpv-2.dll    (the mpv engine itself, ~120 MB on disk, ~30 MB to download)

Foyer fetches both into  ~/.movie_organizer/engine  on this PC (not onto the movie drive: it is native
code, so it isn't run from a drive that might belong to someone else).  Everything is verified
before it is used:

  * python-mpv  - the wheel from pypi.org, checked against the SHA-256 PyPI publishes for it
  * libmpv      - the "mpv-dev" build from github.com/shinchiro/mpv-winbuild-cmake (one of the Windows
                  builds mpv.io itself links to), checked against the SHA-256 GitHub publishes for the
                  release file.  If GitHub's API can't be reached, a pinned known-good release is used.

The release is a .7z.  It is unpacked with what Windows already has (tar.exe), or an installed
7-Zip, or - as a last resort - the official 7zr.exe from 7-zip.org's GitHub (pinned + checksummed).

Nothing here touches the registry, PATH, or anything outside the engine folder.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import zipfile
from pathlib import Path

import requests

import paths
import theme
from theme import Pill, Switch

# --------------------------------------------------------------------------- sources
LIBMPV_RELEASES_API = "https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/releases?per_page=8"
LIBMPV_ASSET = re.compile(r"^mpv-dev-x86_64-\d{8}-git-[0-9a-f]+\.7z$")      # (not the -v3 / lgpl / i686 ones)
LIBMPV_PINNED = {                                                              # used if the API can't be reached
    "name": "mpv-dev-x86_64-20261111-git-bcde6b93cc.7z",
    "url": "https://github.com/shinchiro/mpv-winbuild-cmake/releases/download/20261111/"
           "mpv-dev-x86_64-20261111-git-bcde6b93cc.7z",
    "sha256": "273c079b11ea5575822f972756f4c9a71149a5c10130353abeb8586738938452",
    "size": 31776374,
}
SEVENZR = {                                                                    # official standalone 7-Zip, v24.09
    "url": "https://github.com/ip7z/7zip/releases/download/24.09/7zr.exe",
    "sha256": "d2c0045523cf053a6b43f9315e9672fc2535f06aeadd4ffa53c729cd8b2b6dfe",
    "size": 593408,
}
PYPI_JSON = "https://pypi.org/pypi/python-mpv/json"
DLL_NAMES = ("libmpv-2.dll", "mpv-2.dll")
SOURCE_PAGE = "https://github.com/shinchiro/mpv-winbuild-cmake/releases"
HEADERS = {"User-Agent": "Foyer-engine-setup", "Accept": "application/vnd.github+json, application/json, */*"}

NO_WINDOW = 0x08000000 if sys.platform.startswith("win") else 0               # CREATE_NO_WINDOW


class Cancelled(Exception):
    pass


class SetupError(Exception):
    """A problem with a message a person can read."""


# --------------------------------------------------------------------------- what is where
def supported():
    """(ok, why-not).  Automatic set-up is for 64-bit Windows; elsewhere use the package manager."""
    if not sys.platform.startswith("win"):
        return False, "Automatic engine set-up is for Windows. On Linux install libmpv with your package manager."
    import platform
    if sys.maxsize <= 2 ** 32 or platform.machine().upper() not in ("AMD64", "X86_64"):
        return False, "Automatic engine set-up needs 64-bit Python on a 64-bit Intel/AMD PC."
    return True, ""


def engine_dir():
    """On this PC (~/.movie_organizer/engine): the engine is native code, so it isn't run from a movie drive
    that might have been tampered with, and a 120 MB DLL doesn't take space on the USB stick."""
    return paths.LOCAL / "engine"


def have_dll():
    import player
    names = set(DLL_NAMES) | {"mpv-1.dll"}
    for d in player._engine_dirs():
        if any((d / n).is_file() for n in names):
            return True
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if d and any(os.path.isfile(os.path.join(d, n)) for n in names):
            return True
    return False


def have_module():
    import importlib
    import importlib.util
    import player
    player._prepare_search_path()
    importlib.invalidate_caches()
    try:
        return importlib.util.find_spec("mpv") is not None
    except (ImportError, ValueError):
        return False


def missing():
    """What still has to be fetched: a list of "python-mpv" and/or "libmpv"."""
    out = []
    if not have_module():
        out.append("python-mpv")
    if not have_dll():
        out.append("libmpv")
    return out


# --------------------------------------------------------------------------- downloading
def _get(url, **kw):
    try:
        r = requests.get(url, headers=HEADERS, timeout=kw.pop("timeout", (10, 30)), **kw)
        r.raise_for_status()
        return r
    except requests.RequestException as ex:
        raise SetupError(f"Couldn't reach {url.split('/')[2]} ({ex.__class__.__name__}). "
                         "Check the internet connection and try again.") from ex


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, dest, sha256=None, size=None, progress=None, cancel=None):
    """Stream url -> dest (via dest.part).  Verifies the SHA-256 / size when known."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    r = _get(url, stream=True)
    total = int(r.headers.get("Content-Length") or size or 0)
    got = 0
    h = hashlib.sha256()
    try:
        with open(part, "wb") as f:
            for chunk in r.iter_content(256 * 1024):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                if not chunk:
                    continue
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if progress and total:
                    progress(got / total, got, total)
    except requests.RequestException as ex:
        part.unlink(missing_ok=True)
        raise SetupError(f"The download was interrupted ({ex.__class__.__name__}). Try again.") from ex
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    finally:
        r.close()
    if size and got != size:
        part.unlink(missing_ok=True)
        raise SetupError(f"The download is the wrong size ({got:,} bytes, expected {size:,}).")
    if sha256 and h.hexdigest().lower() != sha256.lower():
        part.unlink(missing_ok=True)
        raise SetupError("The download failed its checksum, so it was thrown away. Try again; "
                         "if it keeps happening, the file may have been tampered with in transit.")
    os.replace(part, dest)
    return dest


# --------------------------------------------------------------------------- step 1: python-mpv
def install_module(report, cancel):
    """Fetch mpv.py out of the python-mpv wheel on PyPI (no pip needed)."""
    report("Getting python-mpv …", None)
    info = _get(PYPI_JSON).json()
    wheel = next((u for u in info.get("urls", []) if u.get("packagetype") == "bdist_wheel"
                  and u.get("filename", "").endswith("-none-any.whl")), None)
    if not wheel:
        raise SetupError("Couldn't find python-mpv on PyPI.")
    ed = engine_dir()
    ed.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="foyer-pymp-", dir=str(ed)))
    try:
        whl = download(wheel["url"], tmp / wheel["filename"], sha256=(wheel.get("digests") or {}).get("sha256"),
                       size=wheel.get("size"), cancel=cancel)
        with zipfile.ZipFile(whl) as z:
            src = next((n for n in z.namelist() if n == "mpv.py"), None)
            if not src:
                raise SetupError("python-mpv's package has an unexpected layout.")
            data = z.read(src)
        out = ed / "mpv.py"
        out.with_suffix(".tmp").write_bytes(data)
        os.replace(out.with_suffix(".tmp"), out)
        return info.get("info", {}).get("version", "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- step 2: libmpv
def pick_libmpv():
    """The newest mpv-dev (x86_64) release file, with the checksum GitHub publishes for it."""
    try:
        for rel in _get(LIBMPV_RELEASES_API).json():
            if rel.get("draft") or rel.get("prerelease"):
                continue
            for a in rel.get("assets", []):
                if LIBMPV_ASSET.match(a.get("name", "")):
                    dg = (a.get("digest") or "")
                    return {"name": a["name"], "url": a["browser_download_url"], "size": a.get("size"),
                            "sha256": dg.split(":", 1)[1] if dg.startswith("sha256:") else None}
    except (SetupError, ValueError, KeyError, TypeError):
        pass
    return dict(LIBMPV_PINNED)                                      # API unreachable / changed: known-good build


def _tar_programs():
    out = []
    root = os.environ.get("SystemRoot")
    if root:
        out.append(Path(root) / "System32" / "tar.exe")              # Windows' own bsdtar (reads .7z)
    w = shutil.which("bsdtar")
    if w:
        out.append(Path(w))
    return [p for p in out if p.is_file()]


def _sevenzip_programs():
    out = []
    for n in ("7z", "7za", "7zr"):
        w = shutil.which(n)
        if w:
            out.append(Path(w))
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env)
        if base:
            out.append(Path(base) / "7-Zip" / "7z.exe")
    seen, res = set(), []
    for p in out:
        if p.is_file() and str(p).lower() not in seen:
            seen.add(str(p).lower())
            res.append(p)
    return res


def _run(cmd):
    try:
        return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, errors="replace",
                              timeout=600, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as ex:
        return subprocess.CompletedProcess(cmd, 1, "", str(ex))


def _plausible_dll(p):
    try:
        if p.stat().st_size < 5_000_000:
            return False
        with open(p, "rb") as f:
            return f.read(2) == b"MZ"
    except OSError:
        return False


def _fetch_7zr(tools, cancel):
    exe = tools / "7zr.exe"
    download(SEVENZR["url"], exe, sha256=SEVENZR["sha256"], size=SEVENZR["size"], cancel=cancel)
    return exe


def extract_dll(archive, outdir, tools, cancel, log=lambda s: None):
    """Pull the libmpv DLL out of the .7z.  Tries tar.exe, an installed 7-Zip, then the official 7zr.exe."""
    attempts = []
    for tar in _tar_programs():
        attempts.append((f"tar ({tar.name})", lambda n, t=tar: [t, "-xf", archive, "-C", outdir, n]))
    for sz in _sevenzip_programs():
        attempts.append((f"7-Zip ({sz.name})", lambda n, t=sz: [t, "e", "-y", f"-o{outdir}", archive, n]))
    tried_7zr = False
    problems = []
    i = 0
    while True:
        if i >= len(attempts):
            if tried_7zr:
                break
            tried_7zr = True
            log("Fetching the 7-Zip unpacker …")
            try:
                exe = _fetch_7zr(tools, cancel)
            except SetupError as ex:
                problems.append(str(ex))
                break
            attempts.append(("7zr.exe", lambda n, t=exe: [t, "e", "-y", f"-o{outdir}", archive, n]))
        label, mk = attempts[i]
        i += 1
        for name in DLL_NAMES:
            if cancel.is_set():
                raise Cancelled()
            for stale in Path(outdir).glob("*.dll"):
                stale.unlink(missing_ok=True)
            res = _run(mk(name))
            found = Path(outdir) / name
            if res.returncode == 0 and _plausible_dll(found):
                return found
            lines = (res.stderr or res.stdout or "no output").strip().splitlines()
            problems.append(f"{label}: {lines[-1] if lines else 'no output'}")
    raise SetupError("Couldn't unpack the engine download (" + "; ".join(str(p) for p in problems[-3:]) + ").")


def install_libmpv(report, cancel):
    ed = engine_dir()
    ed.mkdir(parents=True, exist_ok=True)
    report("Finding the latest engine …", None)
    pick = pick_libmpv()
    tmp = Path(tempfile.mkdtemp(prefix="foyer-libmpv-", dir=str(ed)))
    try:
        mb = (pick.get("size") or 0) / 1e6

        def prog(frac, got, total):
            report(f"Downloading the engine …  {got / 1e6:.0f} of {total / 1e6:.0f} MB", frac)

        arch = download(pick["url"], tmp / pick["name"], sha256=pick.get("sha256"), size=pick.get("size"),
                        progress=prog, cancel=cancel)
        report("Checking and unpacking …", None)
        out = tmp / "out"
        out.mkdir()
        dll = extract_dll(arch, out, tmp / "tools", cancel, log=lambda s: report(s, None))
        final = ed / dll.name
        os.replace(dll, final)
        (ed / "engine.json").write_text(json.dumps({"libmpv": pick["name"], "sha256": pick.get("sha256"),
                                                    "source": SOURCE_PAGE, "installed": int(time.time())}, indent=1),
                                        encoding="utf-8")
        return pick["name"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- the whole thing
def run(report, cancel):
    """Fetch whatever is missing.  Returns a one-line summary; raises SetupError / Cancelled."""
    todo = missing()
    done = []
    if "python-mpv" in todo:
        v = install_module(report, cancel)
        done.append(f"python-mpv {v}".strip())
    if "libmpv" in todo:
        n = install_libmpv(report, cancel)
        done.append(n)
    return ", ".join(done) or "already installed"


# --------------------------------------------------------------------------- the window
class EngineDialog(tk.Toplevel):
    """Ask first, then show progress.  on_done(ok) runs after the window closes."""

    def __init__(self, parent, on_done=None, intro=None, alt_label=None, alt_cmd=None):
        super().__init__(parent)
        self.parent, self.on_done, self.alt_cmd = parent, on_done, alt_cmd
        self.cancel = threading.Event()
        self._alt_label = alt_label
        self.ok = False
        self._busy = False
        self._prev_grab = None
        try:
            self._prev_grab = self.parent.grab_current()
        except tk.TclError:
            pass
        self.title("Get the player engine")
        self.configure(bg=theme.BG)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        W = 520
        body = tk.Frame(self, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=26, pady=(22, 8))
        tk.Frame(body, width=W, height=1, bg=theme.BG).pack()                 # keeps the window one width throughout
        self.h = tk.Label(body, text="Get the player engine", bg=theme.BG, fg=theme.TEXT,
                          font=theme.font(16, True), anchor="w")
        self.h.pack(fill="x")
        what = missing()
        parts = []
        if "libmpv" in what:
            parts.append("•  the mpv engine (libmpv) - about 30 MB to download, ~120 MB on disk")
        if "python-mpv" in what:
            parts.append("•  python-mpv - a tiny Python file that talks to it")
        self.msg = tk.Label(body, bg=theme.BG, fg=theme.DIM, font=theme.font(10), justify="left", anchor="w",
                            wraplength=W, text=(intro + "\n\n" if intro else "") +
                            "Foyer can download what its built-in player needs, once:\n\n" + "\n".join(parts) +
                            f"\n\nThey go into this folder on this PC, and nothing else changes:\n{engine_dir()}\n\n"
                            "The engine is a build of mpv from github.com/shinchiro/mpv-winbuild-cmake (one of the "
                            "Windows builds mpv.io links to). It is checked against its published checksum "
                            "before it's used.")
        self.msg.pack(fill="x", pady=(8, 0))
        self.bar = None
        self.stat = tk.Label(body, text="", bg=theme.BG, fg=theme.TEXT2, font=theme.font(10), anchor="w",
                             justify="left", wraplength=W)
        self.foot = tk.Frame(self, bg=theme.BG)
        self.foot.pack(fill="x", padx=26, pady=(10, 20))
        self._ask_buttons()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(60, lambda: theme.style_titlebar(self))
        self.update_idletasks()
        self._center()
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.focus_set()

    def _center(self):
        try:
            p = self.parent.winfo_toplevel()
            x = p.winfo_rootx() + (p.winfo_width() - self.winfo_reqwidth()) // 2
            y = p.winfo_rooty() + (p.winfo_height() - self.winfo_reqheight()) // 3
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass

    def _clear_foot(self):
        for c in self.foot.winfo_children():
            c.destroy()

    def _ask_buttons(self):
        self._clear_foot()
        Pill(self.foot, "Download", self._start, kind="primary", width=130).pack(side="right")
        if self.alt_cmd is not None:
            Pill(self.foot, self._alt_label or "Use my usual player", self._alt, kind="dark", width=190).pack(
                side="right", padx=(0, 8))
        else:
            Pill(self.foot, "Not now", self._close, kind="dark", width=110).pack(side="right", padx=(0, 8))

    def _alt(self):
        cmd = self.alt_cmd
        self._finish(False, run_cb=False)
        if cmd:
            cmd()

    # -- running ------------------------------------------------------------------------
    def _start(self):
        import healthui
        healthui._start_pump(self.parent.winfo_toplevel())
        self._busy = True
        self.h.config(text="Setting up the player …")
        self.msg.pack_forget()
        if self.bar is not None:
            self.bar.destroy()
        self.bar = healthui.usage_bar(self.msg.master, [], height=12, bg=theme.BG)
        self.bar.pack(fill="x", pady=(14, 8))
        self.stat.pack(fill="x")
        self._clear_foot()
        Pill(self.foot, "Cancel", self._cancel, kind="dark", width=110).pack(side="right")
        self.stat.config(text="Starting …")
        threading.Thread(target=self._work, daemon=True).start()

    def _report(self, text, frac):
        def ui():
            if not self.winfo_exists():
                return
            self.stat.config(text=text)
            if frac is not None and self.bar is not None:
                self.bar.set([(max(0.02, frac), theme.BRAND)])
        import healthui
        healthui.post(ui)

    def _work(self):
        import healthui
        try:
            summary = run(self._report, self.cancel)
            import player
            name, _mod, detail = player.detect(force=True)
            if not name:
                raise SetupError("The engine was downloaded but couldn't be loaded: " + str(detail)[:200])
            healthui.post(lambda: self._success(summary))
        except Cancelled:
            healthui.post(lambda: self._finish(False))
        except SetupError as ex:
            healthui.post(lambda ex=ex: self._failed(str(ex)))
        except Exception as ex:                                       # never leave the window hanging
            healthui.post(lambda ex=ex: self._failed(f"Something went wrong ({ex.__class__.__name__}: {ex})"))

    def _cancel(self):
        self.cancel.set()
        self.stat.config(text="Cancelling …")

    def _success(self, summary):
        if not self.winfo_exists():
            return
        self._busy = False
        self.ok = True
        self.h.config(text="The player is ready")
        if self.bar is not None:
            self.bar.set([(1.0, theme.GOOD)])
        self.stat.config(text="Installed. Foyer will now play films in its own window.")
        self._clear_foot()
        Pill(self.foot, "Done", lambda: self._finish(True), kind="primary", width=110).pack(side="right")

    def _failed(self, why):
        if not self.winfo_exists():
            return
        self._busy = False
        self.h.config(text="That didn't work")
        if self.bar is not None:
            self.bar.set([])
        self.stat.config(text=why + "\n\nYou can try again, or set it up by hand (README → Built-in player).")
        self._clear_foot()
        Pill(self.foot, "Close", lambda: self._finish(False), kind="dark", width=100).pack(side="right")
        Pill(self.foot, "Try again", self._start, kind="primary", width=120).pack(side="right", padx=(0, 8))
        Pill(self.foot, "Open engine folder", self._open_folder, kind="dark", width=170).pack(side="left")

    def _open_folder(self):
        import moviedialog
        d = engine_dir()
        d.mkdir(parents=True, exist_ok=True)
        moviedialog.open_path(d)

    def _close(self):
        if self._busy:
            return self._cancel()
        self._finish(self.ok)

    def _finish(self, ok, run_cb=True):
        cb, self.on_done = self.on_done, None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
        try:
            if self._prev_grab is not None and self._prev_grab.winfo_exists():
                self._prev_grab.grab_set()
        except tk.TclError:
            pass
        if cb and run_cb:
            cb(ok)


def offer(parent, on_done=None, **kw):
    """Open the set-up window (a no-op that reports False where automatic set-up isn't available)."""
    ok, why = supported()
    if not ok:
        if on_done:
            on_done(False)
        return None
    return EngineDialog(parent, on_done=on_done, **kw)
