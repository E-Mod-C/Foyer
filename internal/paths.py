"""
packaged.py — what Foyer needs when it runs as a packaged program (Foyer.exe, built by build_exe.bat).

  * a log file       a windowed .exe has no console, so print()s and tracebacks go to
                     ~/.movie_organizer/foyer.log instead (kept small: 1 MB, then one old copy)
  * a crash dialog   if Foyer dies while starting up you get a message with the log's location
                     instead of a window that silently never appears
  * restart_command  "Restart to apply the new look" must relaunch Foyer.exe, not "python main.py"
  * app_dir          the folder Foyer.exe lives in (a hand-placed libmpv-2.dll next to it is found)
  * selftest         `Foyer.exe --selftest` checks that the build is complete (every module, Pillow,
                     HTTPS certificates, Tk, the standard-library pieces the player engine loads
                     at run time) and writes the verdict to ~/.movie_organizer/selftest.txt

Everything here is a no-op when Foyer runs from source (python main.py), except selftest, which works
in both so it can be tried without building anything.  Standard library only.
"""
import os
import sys
import time
import traceback
from pathlib import Path

import paths

LOG = paths.LOCAL / "foyer.log"
SELFTEST_OUT = paths.LOCAL / "selftest.txt"
LOG_MAX = 1024 * 1024

# Every module of the program except main.py (the entry point) and this one.  build_exe.bat's spec lists
# the same names; check_packaged.py in the test-suite keeps the two in step with the folder.
MODULES = ("ai", "artbrowser", "artsrc", "browse", "cleaner", "config", "corrections", "downloads",
           "enginesetup", "fanart", "franchises", "healthui", "home", "integrity", "intake", "libmeta",
           "matcher", "media_info", "moviedialog", "organizer", "paths", "player", "qbt", "rematch",
           "theme", "tmdb", "userdata", "verify", "ytsapi", "ytssheet")

# What python-mpv (mpv.py) and python-vlc (vlc.py) import.  They are downloaded AFTER the program is built,
# so PyInstaller can't see them; the spec bundles these and the self-test proves they are really there.
ENGINE_STDLIB = ("collections", "concurrent.futures", "contextlib", "ctypes", "ctypes.util", "functools",
                 "inspect", "locale", "logging", "os.path", "platform", "queue", "re", "threading",
                 "traceback", "warnings")
ENGINE_STDLIB_WIN = ("msvcrt", "winreg")

_logf = None


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def app_dir():
    """The folder holding Foyer.exe (frozen) or the source files (python main.py)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def restart_command():
    """The command line that starts Foyer again.  Frozen: sys.argv[0] IS the exe, so it must not be repeated."""
    if is_frozen():
        return [sys.executable] + sys.argv[1:]
    return [sys.executable] + sys.argv


def restart_env():
    env = dict(os.environ)
    if is_frozen():
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"      # the new process must not reuse this one's unpacked state
    return env


# ------------------------------------------------------------------------------ the log file
def start_log():
    """Send stdout, stderr, Tk callback errors and hard crashes (faulthandler) to foyer.log."""
    global _logf
    if _logf is not None:
        return _logf
    try:
        paths.LOCAL.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > LOG_MAX:
            old = LOG.with_name(LOG.name + ".1")
            try:
                old.unlink()
            except OSError:
                pass
            LOG.replace(old)
        _logf = open(LOG, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return None
    sys.stdout = sys.stderr = _logf
    try:
        import theme
        ver = f"{theme.APP_NAME} {theme.APP_VERSION}"
    except Exception:
        ver = "Foyer"
    print(f"\n=== {ver} started {time.strftime('%Y-%m-%d %H:%M:%S')}  python {sys.version.split()[0]}"
          f"  {'frozen' if is_frozen() else 'source'}  {sys.executable} ===", flush=True)
    try:
        import faulthandler
        faulthandler.enable(file=_logf, all_threads=True)
    except Exception:
        pass
    return _logf


def _show_crash(text):
    if os.environ.get("FOYER_NO_CRASH_DIALOG"):
        return
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        last = text.strip().splitlines()[-1] if text.strip() else "unknown error"
        messagebox.showerror("Foyer has stopped",
                             f"Foyer hit an unexpected error and had to close.\n\n{last[:300]}\n\n"
                             f"The details are saved in:\n{LOG}")
        root.destroy()
    except Exception:
        pass


def install_hooks():
    """Log uncaught errors; tell the person when start-up itself fails."""
    def _main_hook(et, ev, tb):
        text = "".join(traceback.format_exception(et, ev, tb))
        print("UNCAUGHT ERROR\n" + text, file=sys.stderr, flush=True)
        if not issubclass(et, (KeyboardInterrupt, SystemExit)):
            _show_crash(text)

    def _thread_hook(args):
        if args.exc_type is SystemExit:
            return
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        print(f"ERROR in thread {getattr(args.thread, 'name', '?')}\n{text}", file=sys.stderr, flush=True)

    import threading
    sys.excepthook = _main_hook
    threading.excepthook = _thread_hook


def setup():
    """Called once at start-up from main.py."""
    if is_frozen() or os.environ.get("FOYER_LOG"):
        start_log()
        install_hooks()


# ------------------------------------------------------------------------------ the self-test
def selftest(write=True):
    """Check the build.  -> 0 when nothing FAILed.  Lines: OK / INFO / SKIP / FAIL."""
    import importlib
    lines, bad = [], []

    def rec(kind, msg):
        lines.append(f"{kind:<5} {msg}")
        if kind == "FAIL":
            bad.append(msg)

    try:
        import theme
        rec("INFO", f"{theme.APP_NAME} {theme.APP_VERSION}   python {sys.version.split()[0]}   "
                    f"{'packaged build' if is_frozen() else 'running from source'}   {app_dir()}")
    except Exception as ex:
        rec("FAIL", f"theme: {ex!r}")

    missing = []
    for name in MODULES:
        try:
            importlib.import_module(name)
        except Exception as ex:
            missing.append(name)
            rec("FAIL", f"module {name}: {ex.__class__.__name__}: {ex}")
    if not missing:
        rec("OK", f"all {len(MODULES)} Foyer modules load")

    # libraries
    try:
        import PIL
        from PIL import Image, ImageTk
        rec("OK", f"Pillow {PIL.__version__} (with ImageTk)")
    except Exception as ex:
        rec("FAIL", f"Pillow: {ex!r}")
    try:
        import requests
        import requests.certs
        cert = requests.certs.where()
        if cert and os.path.exists(cert):
            rec("OK", f"requests {requests.__version__}, HTTPS certificates present")
        else:
            rec("FAIL", f"requests has no certificate bundle ({cert}) - every https:// call would fail")
    except Exception as ex:
        rec("FAIL", f"requests: {ex!r}")

    # the standard-library pieces mpv.py / vlc.py pull in once the player engine is installed
    names = ENGINE_STDLIB + (ENGINE_STDLIB_WIN if sys.platform.startswith("win") else ())
    gone = []
    for name in names:
        try:
            importlib.import_module(name)
        except Exception as ex:
            gone.append(name)
            rec("FAIL", f"player engine needs '{name}' but this build has no copy of it ({ex.__class__.__name__})")
    if not gone:
        rec("OK", f"the {len(names)} standard-library modules the player engine loads are bundled")

    # Tk + the icon (the same path the app takes at start-up)
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        try:
            import theme
            from PIL import ImageTk
            img = ImageTk.PhotoImage(theme.app_icon(64, None), master=root)
            root.update_idletasks()
            rec("OK", f"Tk {root.tk.call('info', 'patchlevel')} opens and draws the Foyer icon ({img.width()}px)")
        finally:
            root.destroy()
    except Exception as ex:
        if "display" in str(ex).lower() or ex.__class__.__name__ == "TclError":
            rec("SKIP", f"Tk window not tested here: {ex}")
        else:
            rec("FAIL", f"Tk: {ex.__class__.__name__}: {ex}")

    # the data folder
    try:
        paths.LOCAL.mkdir(parents=True, exist_ok=True)
        probe = paths.LOCAL / ".selftest_probe"
        probe.write_text("x")
        probe.unlink()
        rec("OK", f"data folder is writable ({paths.LOCAL})")
    except Exception as ex:
        rec("FAIL", f"cannot write to {paths.LOCAL}: {ex!r}")

    # the player (informational: the engine itself is downloaded later from Settings > Player)
    try:
        import player
        name, _mod, detail = player.detect(force=True)
        if name:
            rec("OK", f"player engine found: {detail}")
        else:
            rec("INFO", "player engine not installed yet (Settings > Player sets it up): " + str(detail)[:200])
    except Exception as ex:
        rec("FAIL", f"player.detect crashed: {ex!r}")
    # If mpv.py / vlc.py is already installed, importing it must get past ITS imports.  (Failing later because
    # the libmpv DLL isn't there is a different, normal situation - only a missing Python module is a build fault.)
    for eng in ("mpv", "vlc"):
        try:
            importlib.import_module(eng)
            rec("OK", f"{eng}.py imports fine inside this build")
        except ModuleNotFoundError as ex:
            if ex.name not in (eng, "distro"):
                rec("FAIL", f"{eng}.py is installed but needs the module '{ex.name}', which this build lacks")
        except Exception:
            pass

    # "Restart to apply the new look" must relaunch Foyer.exe once, with the program's own arguments only
    cmd = restart_command()
    if is_frozen():
        if cmd[0] == sys.executable and cmd.count(sys.executable) == 1 and cmd[1:] == sys.argv[1:]:
            rec("OK", "restart command relaunches Foyer.exe itself")
        else:
            rec("FAIL", f"restart command is wrong: {cmd}")

    rec("INFO", "RESULT: " + ("FAILED - " + "; ".join(bad)[:400] if bad else "everything needed is in this build"))
    text = "\n".join(lines) + "\n"
    if write:
        try:
            paths.LOCAL.mkdir(parents=True, exist_ok=True)
            SELFTEST_OUT.write_text(text, encoding="utf-8")
        except OSError:
            pass
    try:
        sys.__stdout__.write(text)
    except Exception:
        pass
    return 1 if bad else 0
