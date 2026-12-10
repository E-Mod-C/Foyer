"""
player.py — Foyer's built-in player.

Play in Foyer turns the whole app into the player (like Netflix): a title screen with the film's backdrop and
clear logo, a thin red seek line, volume, audio + subtitle tracks, speed, fullscreen, hold Space for fast
playback, and "continue where you left off".  The pictures are drawn by a free playback engine that has to be present on
the computer - Foyer uses whichever it finds:

    mpv   (preferred)  needs  `pip install python-mpv`  and  libmpv-2.dll  (Windows) / libmpv (Linux, macOS)
                        - put the DLL next to main.py, in an `engine` folder there, or in `.foyer/engine`
                        on the movie drive (so the player travels with the USB stick)
    VLC                needs  `pip install python-vlc`  and VLC itself installed (same 64/32-bit as Python)

With neither, Play opens the film in your normal player exactly as before.
"""
import math
import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import cleaner
import healthui
import moviedialog
import paths
import theme
import userdata
from theme import Pill

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

CFG = lambda: {}                    # set by the app: returns the settings dict
EXTRA_MPV = {}                      # extra mpv options (power users / tests)
EXTRA_VLC = ()                      # extra libvlc command-line options (tests)
SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
RESUME_MIN = 30.0                   # seconds in before a film offers to continue where it stopped
_engine = None                      # cached detection: (name, module, detail)
_told = []                          # "no engine" explained once per session


# ================================================================== #
#  Finding an engine                                                   #
# ================================================================== #
def _engine_dirs():
    """Where the engine may live.  The one Foyer installs itself is on this PC (never run from a drive that
    might belong to someone else); the app's own folder and <data>/engine still work for hand-placed files."""
    here = Path(__file__).resolve().parent
    out = [paths.LOCAL / "engine", here, here / "engine"]
    try:
        import packaged                                            # packaged build: also next to Foyer.exe itself
        if packaged.is_frozen():
            out += [packaged.app_dir(), packaged.app_dir() / "engine"]
    except Exception:
        pass
    try:
        out.append(paths.data_dir() / "engine")
    except Exception:
        pass
    seen, res = set(), []
    for d in out:
        if str(d) not in seen and d.is_dir():
            seen.add(str(d))
            res.append(d)
    return res


def _prepare_search_path():
    import importlib
    for d in _engine_dirs():
        if str(d) not in sys.path:
            sys.path.append(str(d))                              # (mpv.py can live here; a pip-installed one wins)
        if str(d) not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(str(d))
            except OSError:
                pass
    importlib.invalidate_caches()


def detect(force=False):
    """-> (name | None, module | None, detail).  name is "mpv" or "vlc"."""
    global _engine
    if _engine and not force:
        return _engine
    _prepare_search_path()
    why = []
    pref = str(CFG().get("player_engine", "auto")).lower()
    order = ["mpv", "vlc"] if pref != "vlc" else ["vlc", "mpv"]
    for name in order:
        try:
            if name == "mpv":
                import mpv
                _engine = ("mpv", mpv, "mpv")
            else:
                import vlc
                vlc.Instance()                                   # fails when libvlc is missing
                _engine = ("vlc", vlc, "VLC")
            return _engine
        except ImportError:
            why.append(f"python-{name} is not installed (pip install python-{name})")
        except Exception as ex:
            why.append(f"{name}: {str(ex).splitlines()[0][:120] if str(ex) else ex.__class__.__name__}")
    _engine = (None, None, "; ".join(why))
    return _engine


def status_text():
    name, _m, detail = detect()
    if name:
        return f"Using {detail} for playback."
    try:
        import enginesetup
        auto = enginesetup.supported()[0]
    except Exception:
        auto = False
    if auto:
        return ("No playback engine yet, so films open in your normal player.\n"
                "Click “Get the player engine”: Foyer downloads it for you (about 30 MB) and checks it.\n(" + detail + ")")
    return ("No playback engine found. Foyer will open films in your normal player.\n"
            "To get the built-in player: install libmpv with your package manager (Linux: libmpv2) and "
            "pip install python-mpv - or install VLC and pip install python-vlc.\n(" + detail + ")")


# ================================================================== #
#  X11 only: keep Tk's error handler                                   #
# ================================================================== #
def _xerr_save():
    """libmpv and libvlc swap the process-wide X11 error handler and, when they shut down, leave the *default*
    one behind - which kills the whole app the next time Tk meets a harmless "window already gone" error.
    Remember Tk's handler before an engine starts so it can be put back afterwards.  No-op off Linux."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        import ctypes, ctypes.util
        lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        lib.XSetErrorHandler.restype = ctypes.c_void_p
        lib.XSetErrorHandler.argtypes = [ctypes.c_void_p]
        h = lib.XSetErrorHandler(None)
        lib.XSetErrorHandler(h)
        return lib, h
    except Exception:
        return None


def _xerr_restore(token):
    if token:
        try:
            token[0].XSetErrorHandler(token[1])
        except Exception:
            pass


# ================================================================== #
#  Engines - one small interface over mpv and VLC                      #
# ================================================================== #
def _fmt_track(t):
    bits = [str(t.get("lang") or "").upper() or None, t.get("title"), t.get("codec")]
    if t.get("audio-channels"):
        bits.append(f"{t['audio-channels']}ch")
    if t.get("external"):
        bits.append("external")
    if t.get("forced"):
        bits.append("forced")
    return "  ·  ".join(str(b) for b in bits if b) or f"Track {t.get('id')}"


def _ass_rrect(w, h, r):
    """A rounded rectangle as an ASS drawing (so mpv can paint it, translucent, right on the picture)."""
    k = r * 0.5523
    return (f"m {r:.1f} 0 l {w - r:.1f} 0 b {w - r + k:.1f} 0 {w:.1f} {r - k:.1f} {w:.1f} {r:.1f} "
            f"l {w:.1f} {h - r:.1f} b {w:.1f} {h - r + k:.1f} {w - r + k:.1f} {h:.1f} {w - r:.1f} {h:.1f} "
            f"l {r:.1f} {h:.1f} b {r - k:.1f} {h:.1f} 0 {h - r + k:.1f} 0 {h - r:.1f} "
            f"l 0 {r:.1f} b 0 {r - k:.1f} {r - k:.1f} 0 {r:.1f} 0")


def _ass_text_w(text, fs):
    w = 0.0
    for ch in text:
        w += (0.30 if ch == " " else 0.30 if ch in ".,:;'!|il" else 0.60 if ch.isdigit() else
              0.72 if ch in "%mwMW" else 0.66 if ch.isupper() else 0.56)
    return w * fs


def _ass_pill(text, icon=None, W=1280):
    """Netflix-style HUD pill, centred near the top of a 1280x720 canvas (mpv scales it to the window): small, near-black
    glass with a faint edge, white text, optionally with a double-arrow (icon "ff" fast-forward / "rew" rewind)."""
    fs, hh, pad, gap = 15, 26, 15, 7
    iw = 18 if icon else 0
    w = pad + (iw + gap if icon else 0) + _ass_text_w(text, fs) + pad
    x, y = (W - w) / 2, 22
    ev = ["{\\an7\\pos(%.1f,%.1f)\\bord0.8\\3c&HFFFFFF&\\3a&HE6&\\shad0\\1c&H080808&\\1a&H14&\\p1}%s{\\p0}"
          % (x, y, _ass_rrect(w, hh, hh / 2))]
    tx = x + pad
    if icon:
        d = ("m 0 0 l 8.5 5.5 l 0 11 m 9.5 0 l 18 5.5 l 9.5 11" if icon == "ff"
             else "m 8.5 0 l 0 5.5 l 8.5 11 m 18 0 l 9.5 5.5 l 18 11")
        ev.append("{\\an7\\pos(%.1f,%.1f)\\bord0\\shad0\\1c&HFFFFFF&\\p1}%s{\\p0}" % (tx, y + hh / 2 - 5.5, d))
        tx += iw + gap
    ev.append("{\\an4\\pos(%.1f,%.1f)\\fs%d\\b1\\bord0\\shad0\\1c&HFFFFFF&}%s" % (tx, y + hh / 2 + 0.5, fs, text))
    return "\n".join(ev)


def _ass_poly(pts):
    """A polygon as an ASS drawing, always wound the same way (overlapping pieces must not cancel out)."""
    area = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))
    if area < 0:
        pts = pts[::-1]
    return "m " + " l ".join(f"{x:.2f} {y:.2f}" for x, y in pts)


def _ass_bar(x0, y0, x1, y1, t):
    dx, dy = x1 - x0, y1 - y0
    n = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / n * t / 2, dx / n * t / 2
    return [(x0 + nx, y0 + ny), (x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)]


def _ass_back(cx, cy, hover=False):
    """The back arrow, centred on (cx, cy): a white arrow inside a soft black halo.  mpv paints it, so it is
    translucent right on the film - nothing opaque (no black box) sits on the picture."""
    R = 40
    k = R * 0.5523
    disc = (f"m {R} 0 b {R + k:.1f} 0 {2 * R} {R - k:.1f} {2 * R} {R} b {2 * R} {R + k:.1f} {R + k:.1f} {2 * R} {R} {2 * R} "
            f"b {R - k:.1f} {2 * R} 0 {R + k:.1f} 0 {R} b 0 {R - k:.1f} {R - k:.1f} 0 {R} 0")
    ev = []
    for blur, alpha in ((26, "46" if hover else "5C"), (12, "5E" if hover else "70")):    # wide soft glow + a denser core
        ev.append("{\\an7\\pos(%.1f,%.1f)\\bord0\\shad0\\blur%d\\1c&H000000&\\1a&H%s&\\p1}%s{\\p0}"
                  % (cx - R, cy - R, blur, alpha, disc))
    t = 3.2
    shape = " ".join(_ass_poly(p) for p in (_ass_bar(2.5, 12, 27, 12, t),
                                            _ass_bar(2.0, 12, 13.2, 0.9, t), _ass_bar(2.0, 12, 13.2, 23.1, t)))
    col = "FFFFFF" if hover else "EBEBEB"
    ev.append("{\\an7\\pos(%.1f,%.1f)\\bord0\\shad0\\blur0.5\\1c&H%s&\\p1}%s{\\p0}" % (cx - 14.5, cy - 12, col, shape))
    return "\n".join(ev)


class MpvEngine:
    name = "mpv"

    def __init__(self, mod, wid, hwdec, emit):
        import locale
        try:
            locale.setlocale(locale.LC_NUMERIC, "C")            # libmpv insists on it
        except locale.Error:
            pass
        opts = dict(wid=str(wid), input_default_bindings=False, input_vo_keyboard=True, osc=False,
                    keep_open="yes", cursor_autohide=2000, sub_auto="no", slang="en,eng,en-US",
                    hwdec="auto-safe" if hwdec else "no", ytdl=False, load_scripts=False,
                    msg_level="all=error", force_window="yes", idle="yes")
        opts.update(EXTRA_MPV)
        self._xerr = _xerr_save()
        self.m = mod.MPV(**opts)
        self._emit = emit
        self._mod = mod
        self._subs = []

        @self.m.event_callback("file-loaded")
        def _loaded(_ev):                                       # subtitles can only join a loaded file
            subs, self._subs = self._subs, []
            for s in subs:
                try:
                    self.m.command("sub-add", s, "auto")
                except Exception:
                    pass

        @self.m.message_handler("foyer")
        def _h(*args):                                          # runs on mpv's thread
            a = [x.decode("utf-8", "replace") if isinstance(x, bytes) else str(x) for x in args]   # (bytes or str, by version)
            if a and a[0] == "click":                           # where the pointer was, in mpv's own pixels (for the back arrow)
                try:
                    mp = self._get("mouse_pos") or {}
                    a = ["click", str(mp.get("x", -1)), str(mp.get("y", -1)),
                         str(self._get("osd_width", 0)), str(self._get("osd_height", 0))]
                except Exception:
                    pass
            emit(a[0] if a else "", a[1:])
        try:                                                    # Space needs key-down AND key-up (hold = faster)
            @self.m.key_binding("SPACE")
            def _space(state, name, char, *rest):              # runs on mpv's thread; state: d- down, r- repeat, u- up
                emit("space", [(state or "d")[:1]])
        except Exception:
            self.m.command("keybind", "SPACE", "script-message foyer toggle")
        for key, act in (("p", "toggle"), ("LEFT", "back"), ("RIGHT", "fwd"),
                         ("Shift+LEFT", "back60"), ("Shift+RIGHT", "fwd60"), ("UP", "volup"),
                         ("DOWN", "voldown"), ("f", "full"), ("F11", "full"), ("ESC", "esc"),
                         ("m", "mute"), ("MBTN_LEFT", "click"), ("MBTN_LEFT_DBL", "dbl"),
                         ("WHEEL_UP", "volup"), ("WHEEL_DOWN", "voldown"), ("MOUSE_MOVE", "move"),
                         ("PGUP", "back300"), ("PGDWN", "fwd300"), ("HOME", "start")):
            try:
                self.m.command("keybind", key, f"script-message foyer {act}")
            except Exception:
                pass
        for prop, val in (("sub-bold", "yes"), ("sub-font-size", "46"), ("sub-color", "#FFFFFF"),   # Netflix-style subtitles:
                          ("sub-border-color", "#000000"), ("sub-border-size", "2.6"),              # bold, white, dark edge
                          ("sub-shadow-offset", "1.2"), ("sub-shadow-color", "#80000000")):
            try:
                self.m[prop] = val
            except Exception:
                pass

    def _get(self, name, default=None):
        try:
            v = getattr(self.m, name)
            return default if v is None else v
        except Exception:
            return default

    def load(self, path, start=0.0, subs=(), paused=False):
        self._subs = [str(s) for s in subs]
        try:
            self.m["start"] = f"{max(0.0, float(start)):.1f}" if start else "none"
        except Exception:
            pass
        self.m.pause = bool(paused)                             # (the title screen keeps the film waiting)
        self.m.command("loadfile", str(path))

    def set_sub_margin(self, px720):
        """Lift the subtitles by px720 (in 720p-high pixels) while the control bar is up."""
        try:
            self.m["sub-margin-y"] = str(22 + max(0, int(px720)))
        except Exception:
            pass

    def pos(self):
        return self._get("time_pos")

    def dur(self):
        return self._get("duration")

    def paused(self):
        return bool(self._get("pause", False))

    def set_pause(self, b):
        self.m.pause = bool(b)

    def seek(self, sec, rel=False):
        try:
            self.m.command("seek", str(sec), "relative+exact" if rel else "absolute")
        except Exception:
            pass

    def ended(self):
        return bool(self._get("eof_reached", False))

    def volume(self):
        return float(self._get("volume", 100))

    def set_volume(self, v):
        self.m.volume = max(0, min(130, float(v)))

    def muted(self):
        return bool(self._get("mute", False))

    def set_mute(self, b):
        self.m.mute = bool(b)

    def speed(self):
        return float(self._get("speed", 1.0))

    def set_speed(self, v):
        self.m.speed = float(v)

    def tracks(self):
        aud, sub, cur_a, cur_s = [], [], None, None
        for t in self._get("track_list", []) or []:
            if t.get("type") == "audio":
                aud.append((t["id"], _fmt_track(t)))
                cur_a = t["id"] if t.get("selected") else cur_a
            elif t.get("type") == "sub":
                sub.append((t["id"], _fmt_track(t)))
                cur_s = t["id"] if t.get("selected") else cur_s
        return {"audio": aud, "sub": sub, "cur_audio": cur_a, "cur_sub": cur_s}

    def set_audio(self, tid):
        self.m.aid = tid

    def set_sub(self, tid):
        self.m.sid = tid if tid else "no"

    def osd(self, text, ms=900):
        try:
            self.m.command("show-text", text, str(ms))
        except Exception:
            pass

    has_hud = True

    def hud(self, text, icon=None):
        """Draw a glass pill near the top of the picture (mpv paints it, so it is truly translucent)."""
        try:
            self.m.command("osd-overlay", 1, "ass-events", _ass_pill(text, icon), 1280, 720)
        except Exception:
            pass

    def hud_off(self):
        try:
            self.m.command("osd-overlay", 1, "none", "")
        except Exception:
            pass

    def back_arrow(self, cx, cy, W, H, hover=False):
        """Paint the back arrow (see _ass_back) on a canvas that is exactly the window's size in pixels."""
        try:
            self.m.command("osd-overlay", 2, "ass-events", _ass_back(cx, cy, hover), int(W), int(H))
        except Exception:
            pass

    def back_off(self):
        try:
            self.m.command("osd-overlay", 2, "none", "")
        except Exception:
            pass

    def size(self):
        w, h = self._get("dwidth"), self._get("dheight")
        return (w, h) if w and h else None

    def close(self):
        try:
            self.m.terminate()
        except Exception:
            pass
        _xerr_restore(self._xerr)


class VlcEngine:
    name = "vlc"

    def __init__(self, mod, wid, hwdec, emit):
        self.v = mod
        self._xerr = _xerr_save()
        self.inst = mod.Instance("--no-video-title-show", "--quiet",
                                 "--avcodec-hw=" + ("any" if hwdec else "none"), *EXTRA_VLC)
        self.p = self.inst.media_player_new()
        if sys.platform.startswith("win"):
            self.p.set_hwnd(int(wid))
        elif sys.platform == "darwin":
            self.p.set_nsobject(int(wid))
        else:
            self.p.set_xwindow(int(wid))
        for fn in ("video_set_mouse_input", "video_set_key_input"):   # let Tk see the mouse and keys
            try:
                getattr(self.p, fn)(False)
            except Exception:
                pass
        self._paused, self._emit, self._start = False, emit, 0.0
        self._vol, self._mute = 100.0, False
        self._subs = []

    def set_sub_margin(self, px720):
        pass

    def load(self, path, start=0.0, subs=(), paused=False):
        media = self.inst.media_new(str(path))
        if start:
            media.add_option(f"start-time={float(start):.1f}")
        if paused:
            media.add_option("start-paused")
        for s in subs:
            try:
                media.slaves_add(self.v.MediaSlaveType.subtitle, 4, Path(s).resolve().as_uri())
            except Exception:
                pass
        self.p.set_media(media)
        self.p.play()
        self._paused = bool(paused)

    def pos(self):
        t = self.p.get_time()
        return t / 1000.0 if t is not None and t >= 0 else None

    def dur(self):
        t = self.p.get_length()
        return t / 1000.0 if t and t > 0 else None

    def paused(self):
        return self._paused

    def set_pause(self, b):
        b = bool(b)
        if b != self._paused:
            self.p.set_pause(1 if b else 0)
            self._paused = b

    def seek(self, sec, rel=False):
        cur = (self.pos() or 0.0) if rel else 0.0
        self.p.set_time(int(max(0.0, cur + sec) * 1000))

    def ended(self):
        try:
            return self.p.get_state() == self.v.State.Ended
        except Exception:
            return False

    def volume(self):
        return self._vol                                       # (libvlc reports -1 until audio is up: keep our own)

    def set_volume(self, v):
        self._vol = float(max(0, min(130, v)))
        try:
            self.p.audio_set_volume(int(self._vol))
        except Exception:
            pass

    def muted(self):
        return self._mute

    def set_mute(self, b):
        self._mute = bool(b)
        try:
            self.p.audio_set_mute(self._mute)
        except Exception:
            pass

    def speed(self):
        return float(self.p.get_rate())

    def set_speed(self, v):
        self.p.set_rate(float(v))

    def tracks(self):
        dec = lambda n: n.decode("utf-8", "replace") if isinstance(n, bytes) else str(n)
        aud = [(i, dec(n)) for i, n in (self.p.audio_get_track_description() or []) if i >= 0]
        sub = [(i, dec(n)) for i, n in (self.p.video_get_spu_description() or []) if i >= 0]
        cs = self.p.video_get_spu()
        return {"audio": aud, "sub": sub, "cur_audio": self.p.audio_get_track(),
                "cur_sub": cs if cs is not None and cs >= 0 else None}

    def set_audio(self, tid):
        self.p.audio_set_track(int(tid))

    def set_sub(self, tid):
        self.p.video_set_spu(int(tid) if tid else -1)

    def osd(self, text, ms=900):
        pass

    has_hud = False                                            # (libvlc can't draw our pill: the player uses a Tk one)

    def hud(self, text, icon=None):
        pass

    def hud_off(self):
        pass

    def size(self):
        try:
            w, h = self.p.video_get_size(0)
            return (w, h) if w and h else None
        except Exception:
            return None

    def close(self):
        try:
            self.p.stop()
            self.p.release()
            self.inst.release()
        except Exception:
            pass
        _xerr_restore(self._xerr)


# ================================================================== #
#  Icons + small widgets                                               #
# ================================================================== #
_ICONS = {}                         # (kind, size, colour) -> PhotoImage


def _arrow_circle(d, u, c, w):
    """Open circle with an arrow head at the top-left: the 'replay' shape (anticlockwise)."""
    import math
    cx, cy, r = 12 * u, 13.2 * u, 8.2 * u
    box = [cx - r, cy - r, cx + r, cy + r]
    d.arc(box, 250, 360, fill=c, width=w)                       # clockwise from the head, round the right,
    d.arc(box, 0, 190, fill=c, width=w)                         # bottom and left, stopping short of the head
    th = math.radians(250)
    px, py = cx + r * math.cos(th), cy + r * math.sin(th)       # head sits here ...
    tx, ty = math.sin(th), -math.cos(th)                        # ... pointing anticlockwise
    nx, ny = -ty, tx
    tip = (px + tx * 3.4 * u, py + ty * 3.4 * u)
    a = (px - tx * 1.3 * u + nx * 3.0 * u, py - ty * 1.3 * u + ny * 3.0 * u)
    b = (px - tx * 1.3 * u - nx * 3.0 * u, py - ty * 1.3 * u - ny * 3.0 * u)
    d.polygon([tip, a, b], fill=c)


def _glyph(kind, size, color):
    """Anti-aliased icon (drawn at 4x, shrunk)."""
    k = 4
    s = size * k
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = color
    u = s / 24.0
    w2 = max(2, int(1.9 * u))
    P = lambda *pts: [(x * u, y * u) for x, y in pts]
    if kind == "play":
        d.polygon(P((6.5, 3.5), (20.5, 12), (6.5, 20.5)), fill=c)
        d.line(P((6.5, 3.5), (20.5, 12), (6.5, 20.5), (6.5, 3.5)), fill=c, width=int(1.2 * u), joint="curve")
    elif kind == "pause":
        d.rounded_rectangle([5.5 * u, 4 * u, 10 * u, 20 * u], 1.0 * u, fill=c)
        d.rounded_rectangle([14 * u, 4 * u, 18.5 * u, 20 * u], 1.0 * u, fill=c)
    elif kind in ("back", "fwd"):
        pts = ((12, 5), (12, 19), (3, 12)) if kind == "back" else ((12, 5), (12, 19), (21, 12))
        d.polygon(P(*pts), fill=c)
        sh = 9 if kind == "back" else -9
        d.polygon(P(*[(x + sh, y) for x, y in pts]), fill=c)
    elif kind in ("replay10", "forward10"):
        _arrow_circle(d, u, c, w2)
        if kind == "forward10":
            im = im.transpose(Image.FLIP_LEFT_RIGHT)
            d = ImageDraw.Draw(im)
        dw = max(2, int(1.55 * u))                              # the "10", drawn as strokes (no font needed)
        d.line(P((9.3, 11.6), (10.9, 10.3), (10.9, 15.9)), fill=c, width=dw, joint="curve")
        d.rounded_rectangle([12.7 * u, 10.3 * u, 16.3 * u, 15.9 * u], 1.7 * u, outline=c, width=dw)
    elif kind in ("vol", "mute", "vol_low"):
        d.polygon(P((3, 9), (7, 9), (12, 4.5), (12, 19.5), (7, 15), (3, 15)), fill=c)
        if kind == "mute":
            d.line(P((15.5, 9), (21, 15)), fill=c, width=int(2 * u))
            d.line(P((21, 9), (15.5, 15)), fill=c, width=int(2 * u))
        else:
            d.arc([9 * u, 7 * u, 19 * u, 17 * u], -50, 50, fill=c, width=int(1.8 * u))
            if kind == "vol":
                d.arc([6 * u, 3.5 * u, 23 * u, 20.5 * u], -50, 50, fill=c, width=int(1.8 * u))
    elif kind in ("full", "exitfull"):
        w = int(2 * u)
        if kind == "full":
            for (x, y, dx, dy) in ((4, 4, 1, 1), (20, 4, -1, 1), (4, 20, 1, -1), (20, 20, -1, -1)):
                d.line(P((x, y + 6 * dy), (x, y), (x + 6 * dx, y)), fill=c, width=w, joint="curve")
        else:
            for (x, y, dx, dy) in ((9, 9, -1, -1), (15, 9, 1, -1), (9, 15, -1, 1), (15, 15, 1, 1)):
                d.line(P((x + 6 * dx, y), (x, y), (x, y + 6 * dy)), fill=c, width=w, joint="curve")
    elif kind == "subs":                                        # speech bubble with lines of text
        d.rounded_rectangle([2.8 * u, 4 * u, 21.2 * u, 17 * u], 2.4 * u, outline=c, width=w2)
        d.line(P((7.5, 16.6), (7.5, 20.6), (12.2, 16.6)), fill=c, width=w2, joint="curve")
        d.line(P((6.6, 9), (10.4, 9)), fill=c, width=int(1.6 * u))
        d.line(P((12.4, 9), (17.4, 9)), fill=c, width=int(1.6 * u))
        d.line(P((6.6, 12.6), (13.6, 12.6)), fill=c, width=int(1.6 * u))
        d.line(P((15.4, 12.6), (17.4, 12.6)), fill=c, width=int(1.6 * u))
    elif kind == "speed":                                       # gauge with a needle
        cx, cy, r = 12 * u, 13.4 * u, 8.6 * u
        d.arc([cx - r, cy - r, cx + r, cy + r], 148, 360, fill=c, width=w2)
        d.arc([cx - r, cy - r, cx + r, cy + r], 0, 32, fill=c, width=w2)
        d.line(P((12, 13.4), (16.2, 8.9)), fill=c, width=int(2.2 * u))
        d.ellipse([9.6 * u, 11 * u, 14.4 * u, 15.8 * u], fill=c)
    elif kind == "arrow_left":
        d.line(P((4.5, 12), (20, 12)), fill=c, width=int(2.2 * u))
        d.line(P((11.2, 5), (4.2, 12), (11.2, 19)), fill=c, width=int(2.2 * u), joint="curve")
    elif kind == "close":
        d.line(P((6, 6), (18, 18)), fill=c, width=int(2.2 * u))
        d.line(P((18, 6), (6, 18)), fill=c, width=int(2.2 * u))
    return im.resize((size, size), Image.LANCZOS)


def _icon(kind, size, color):
    key = (kind, size, color)
    ph = _ICONS.get(key)
    if ph is None:
        ph = _ICONS[key] = ImageTk.PhotoImage(_glyph(kind, size, color))
    return ph


class Ico(tk.Canvas):
    """A bare white icon that swells and brightens under the mouse (like Netflix's).  `kind` can change later."""

    def __init__(self, parent, kind, command, tip="", size=54, glyph=34, bg="#000000"):
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.kind, self.cmd, self.sz, self.gs, self.hv = kind, command, size, glyph, False
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.bind("<ButtonRelease-1>", lambda e: self.cmd() if 0 <= e.x <= self.sz and 0 <= e.y <= self.sz else None)
        self._draw()

    def _hover(self, v):
        self.hv = v
        self._draw()

    def set_kind(self, kind, tip=None):
        if kind != self.kind:
            self.kind = kind
            self._draw()

    def _draw(self):
        self.delete("all")
        if HAS_PIL:
            g = int(self.gs * (1.14 if self.hv else 1.0))
            self.create_image(self.sz // 2, self.sz // 2, image=_icon(self.kind, g, "#ffffff" if self.hv else "#e6e6e6"))
        else:
            self.create_text(self.sz // 2, self.sz // 2, text=self.kind[:1].upper(), fill="#ffffff")


class Toast(tk.Canvas):
    """The message above the seek line ("Continuing from 2:00:07"  [Start over]): a dark rounded pill with a white
    pill button inside, drawn on the control panel's black so the corners are clean."""
    H = 46

    def __init__(self, parent, bg="#000000"):
        super().__init__(parent, height=self.H, bg=bg, highlightthickness=0, bd=0)
        self.text, self.btn, self.cmd, self._bx, self._hov = "", None, None, None, False
        self._refs = []
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._set_hov(False))
        self.bind("<ButtonRelease-1>", self._click)

    def set(self, text, btn=None, cmd=None):
        self.text, self.btn, self.cmd = text, btn, cmd
        self.redraw()

    def _in_btn(self, x, y):
        return bool(self.btn and self._bx and self._bx[0] <= x <= self._bx[1] and 5 <= y <= self.H - 5)

    def _motion(self, e):
        self._set_hov(self._in_btn(e.x, e.y))

    def _set_hov(self, v):
        if v != self._hov:
            self._hov = v
            self.redraw()

    def _click(self, e):
        if self._in_btn(e.x, e.y) and self.cmd:
            self.cmd()

    def redraw(self):
        from tkinter import font as tkfont
        self.delete("all")
        self._refs = []
        f, fb = tkfont.Font(font=theme.font(11)), tkfont.Font(font=theme.font(10, True))
        tw = f.measure(self.text)
        bw = fb.measure(self.btn) + 40 if self.btn else 0
        W = 24 + tw + ((22 + bw + 5) if self.btn else 24)
        self.configure(width=W)
        if HAS_PIL:
            k = theme.rr_photo(W, self.H, self.H // 2, "#1b1b1b", "#3b3b3b")
            self._refs.append(k)
            self.create_image(0, 0, anchor="nw", image=k)
        else:
            self.create_rectangle(0, 0, W, self.H, fill="#1b1b1b", outline="#3b3b3b")
        self.create_text(24, self.H // 2, anchor="w", text=self.text, fill="#ffffff", font=theme.font(11))
        self._bx = None
        if self.btn:
            x0 = W - 5 - bw
            self._bx = (x0, W - 5)
            fill = "#e6e6e6" if self._hov else "#ffffff"
            if HAS_PIL:
                k = theme.rr_photo(bw, self.H - 10, (self.H - 10) // 2, fill)
                self._refs.append(k)
                self.create_image(x0, 5, anchor="nw", image=k)
            else:
                self.create_rectangle(x0, 5, W - 5, self.H - 5, fill=fill, outline="")
            self.create_text(x0 + bw / 2, self.H // 2, text=self.btn, fill="#000000", font=theme.font(10, True))
        self.configure(cursor="hand2" if self._hov else "")


class HudBadge(tk.Frame):
    """Fallback for engines that can't draw the pill themselves (VLC): the same message in a small near-black chip."""

    def __init__(self, parent):
        super().__init__(parent, bg="#0a0a0a", highlightbackground="#2a2a2a", highlightthickness=1)
        self.ic = tk.Label(self, bg="#0a0a0a", bd=0)
        self.tx = tk.Label(self, bg="#0a0a0a", fg="#ffffff", font=theme.font(10, True))
        self.ic.pack(side="left", padx=(12, 6), pady=5)
        self.tx.pack(side="left", padx=(0, 13), pady=5)

    def show(self, text, icon=None):
        self.tx.config(text=text)
        if icon and HAS_PIL:
            self.ic.config(image=_icon("fwd" if icon == "ff" else "back", 16, "#ffffff"))
            self.ic.pack(side="left", padx=(12, 6), pady=5, before=self.tx)
        else:
            self.ic.pack_forget()
            self.tx.pack_configure(padx=13)
        self.place(relx=0.5, y=20, anchor="n")
        self.lift()


class NSeek(tk.Canvas):
    """Netflix's seek bar: a thin grey line, the part you've watched in red, a red dot at the playhead.  The line
    and dot swell under the mouse.  on_change(frac) while dragging, on_release(frac) at the end, on_hover(frac|None, x)."""
    PAD = 10

    def __init__(self, parent, on_change=None, on_release=None, on_hover=None, bg="#000000"):
        super().__init__(parent, height=30, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.val, self.drag, self.hover = 0.0, False, False
        self.on_change, self.on_release, self.on_hover = on_change, on_release, on_hover
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Enter>", lambda e: self._h(True))
        self.bind("<Leave>", lambda e: self._h(False))
        self.bind("<ButtonPress-1>", self._down)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._up)
        self.bind("<Motion>", self._motion)

    def _frac(self, x):
        w = max(1, self.winfo_width() - 2 * self.PAD)
        return min(1.0, max(0.0, (x - self.PAD) / w))

    def _h(self, v):
        self.hover = v
        if not v and not self.drag and self.on_hover:
            self.on_hover(None, 0)
        self.redraw()

    def _motion(self, e):
        if self.on_hover:
            self.on_hover(self._frac(e.x), e.x)

    def _down(self, e):
        self.drag = True
        self.val = self._frac(e.x)
        self.redraw()
        if self.on_change:
            self.on_change(self.val)

    def _move(self, e):
        if self.drag:
            self.val = self._frac(e.x)
            self.redraw()
            if self.on_change:
                self.on_change(self.val)
            if self.on_hover:
                self.on_hover(self.val, e.x)

    def _up(self, e):
        if self.drag:
            self.drag = False
            self.val = self._frac(e.x)
            self.redraw()
            if self.on_release:
                self.on_release(self.val)

    def set(self, v):
        if not self.drag:
            self.val = min(1.0, max(0.0, float(v)))
            self.redraw()

    def redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 30:
            return
        y, x0, x1 = h // 2, self.PAD, w - self.PAD
        big = self.hover or self.drag
        t = 7 if big else 4
        self.create_line(x0, y, x1, y, fill="#5b5b5b", width=t, capstyle="round")
        x = x0 + (x1 - x0) * self.val
        if x > x0:
            self.create_line(x0, y, x, y, fill=theme.BRAND, width=t, capstyle="round")
        r = 9 if big else 6
        self.create_oval(x - r, y - r, x + r, y + r, fill=theme.BRAND, outline="")


class Slider(tk.Canvas):
    """Small horizontal slider 0..1 (the volume): thin grey line, white fill, white dot."""

    def __init__(self, parent, on_change=None, on_release=None, on_hover=None, height=24, bg="#000000", thick=3):
        super().__init__(parent, height=height, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.val, self.drag, self.hover, self.thick = 0.0, False, False, thick
        self.on_change, self.on_release, self.on_hover = on_change, on_release, on_hover
        self.pad = 8
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Enter>", lambda e: self._h(True))
        self.bind("<Leave>", lambda e: self._h(False))
        self.bind("<ButtonPress-1>", self._down)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._up)

    def _frac(self, x):
        w = max(1, self.winfo_width() - 2 * self.pad)
        return min(1.0, max(0.0, (x - self.pad) / w))

    def _h(self, v):
        self.hover = v
        self.redraw()

    def _down(self, e):
        self.drag = True
        self.val = self._frac(e.x)
        self.redraw()
        if self.on_change:
            self.on_change(self.val)

    def _move(self, e):
        if self.drag:
            self.val = self._frac(e.x)
            self.redraw()
            if self.on_change:
                self.on_change(self.val)

    def _up(self, e):
        if self.drag:
            self.drag = False
            self.val = self._frac(e.x)
            self.redraw()
            if self.on_release:
                self.on_release(self.val)

    def set(self, v):
        if not self.drag:
            self.val = min(1.0, max(0.0, float(v)))
            self.redraw()

    def redraw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20:
            return
        y, x0, x1 = h // 2, self.pad, w - self.pad
        t = self.thick + (1 if (self.hover or self.drag) else 0)
        self.create_line(x0, y, x1, y, fill="#5b5b5b", width=t, capstyle="round")
        x = x0 + (x1 - x0) * self.val
        if x > x0:
            self.create_line(x0, y, x, y, fill="#ffffff", width=t, capstyle="round")
        r = 6 if (self.hover or self.drag) else 5
        self.create_oval(x - r, y - r, x + r, y + r, fill="#ffffff", outline="")


def _t(sec):
    if sec is None:
        return "–:––"
    sec = int(max(0, sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ================================================================== #
#  The way in: darken the app, the title screen emerges, then the film  #
# ================================================================== #
def _grab(root):
    """A picture of what the app window shows right now (None if the screen can't be grabbed)."""
    return theme.grab(root)


def _ease(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


class _Title:
    """The title screen, built away from the UI thread: the film's backdrop (dimmed, darker in the corners) and,
    in the middle, its clear logo on a soft halo - dark behind a light logo, light behind a dark one."""

    def __init__(self, back_path, logo_path, W, H):
        from PIL import ImageEnhance
        self.size, self.ov_rgb, self.ov_a, self.pos, self.has_logo = (W, H), None, None, (0, 0), False
        base = Image.new("RGB", (W, H), (0, 0, 0))
        if back_path:
            try:
                im = Image.open(back_path)
                im.draft("RGB", (W, H))
                base = ImageEnhance.Brightness(moviedialog.cover(im.convert("RGB"), W, H, ay=0.3)).enhance(0.62)
            except Exception:
                pass
        rg = Image.radial_gradient("L").resize((W, H), Image.BILINEAR)           # darker towards the corners
        vig = rg.point(lambda v: int(min(255, max(0, (v - 90) * 1.5)) * 0.8))
        self.bg = Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), base, vig)
        if not logo_path:
            return
        try:
            lg = Image.open(logo_path).convert("RGBA")
        except Exception:
            return
        r = min(W * 0.36 / lg.width, H * 0.22 / lg.height)
        lg = lg.resize((max(1, int(lg.width * r)), max(1, int(lg.height * r))), Image.LANCZOS)
        px = [p for p in lg.resize((48, 48)).getdata() if p[3] > 100]
        lum = (sum(0.299 * p[0] + 0.587 * p[1] + 0.114 * p[2] for p in px) / len(px)) if px else 255
        col, peak = ((0, 0, 0), 0.9) if lum > 118 else ((255, 255, 255), 0.72)  # pale logo -> dark halo, dark -> pale
        hw, hh = int(lg.width * 1.7) + 120, int(lg.height * 2.4) + 120
        g = Image.radial_gradient("L").resize((hw, hh), Image.BILINEAR)
        a = g.point(lambda v: int((max(0.0, 1.0 - min(255.0, v * 1.42) / 255.0) ** 1.5) * peak * 255))   # (nothing at the edge)
        ov = Image.new("RGBA", (hw, hh), col + (0,))
        ov.putalpha(a)
        ov.alpha_composite(lg, ((hw - lg.width) // 2, (hh - lg.height) // 2))
        self.ov_rgb, self.ov_a, self.has_logo = ov.convert("RGB"), ov.getchannel("A"), True
        self.pos = (W // 2 - hw // 2, int(H * 0.47) - hh // 2)

    def frame(self, a_bg, a_logo):
        f = self.bg.point(lambda v: int(v * a_bg)) if a_bg < 0.995 else self.bg.copy()
        if self.ov_rgb is not None and a_logo > 0.01:
            m = self.ov_a if a_logo > 0.995 else self.ov_a.point(lambda v: int(v * a_logo))
            f.paste(self.ov_rgb, self.pos, m)
        return f


class _Thumbs:
    """Little pictures of the film for the seek bar: a second, hidden mpv that never shows or plays anything, it
    only jumps to the spot under the pointer and hands back a small frame.  One worker thread, newest request wins
    (so sweeping the bar never builds a queue), and every picture is kept - going back over a stretch is instant.
    Seeks land on the nearest keyframe before the spot, which is what makes them quick."""
    W = 256                                                    # width of a preview, in pixels
    KEEP = 360                                                 # pictures kept (about 40 MB at most)

    def __init__(self, mod, path, dur, ready):
        self._mod, self.path, self.dur, self._ready = mod, str(path), float(dur or 0), ready
        self.step = 5.0 if self.dur < 3600 else 10.0
        self.cache = {}                                        # bucket -> PIL picture
        self.failed, self._want, self._dead = False, None, False
        self._cv = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def bucket(self, t):
        return int(max(0.0, float(t)) // self.step)

    def get(self, t):
        return self.cache.get(self.bucket(t))

    def nearest(self, t):
        """The closest picture already made (something to show while the exact one is being fetched)."""
        if not self.cache:
            return None
        b = self.bucket(t)
        k = min(self.cache, key=lambda x: abs(x - b))
        return self.cache[k] if abs(k - b) <= 12 else None

    def request(self, t):
        b = self.bucket(t)
        if b in self.cache:
            return
        with self._cv:
            self._want = b
            self._cv.notify()

    def idle(self):
        with self._cv:
            self._want = None

    def close(self):
        with self._cv:
            self._dead = True
            self._cv.notify()

    def _run(self):
        m = None
        try:
            import locale
            try:
                locale.setlocale(locale.LC_NUMERIC, "C")
            except locale.Error:
                pass
            m = self._mod.MPV(vo="null", ao="null", aid="no", sid="no", pause="yes", idle="yes", keep_open="yes",
                              hwdec="no", hr_seek="no", load_scripts=False, osc=False, ytdl=False,
                              input_default_bindings=False, input_vo_keyboard=False, msg_level="all=error",
                              vf=f"scale={self.W}:-2", sub_auto="no", audio_file_auto="no",
                              vd_lavc_skiploopfilter="all", vd_lavc_threads=2)
            ev = threading.Event()

            @m.event_callback("playback-restart")
            def _restart(_e):
                ev.set()

            @m.event_callback("file-loaded")
            def _loaded(_e):
                ev.set()
            m.play(self.path)
            if not ev.wait(15):
                raise RuntimeError("the film would not open")
            while True:
                with self._cv:
                    while self._want is None and not self._dead:
                        self._cv.wait(0.5)
                    if self._dead:
                        break
                    b, self._want = self._want, None
                if b in self.cache:
                    continue
                t = min(max(0.0, self.dur - 1.0) if self.dur else 1e9, (b + 0.5) * self.step)
                ev.clear()
                m.command("seek", t, "absolute")
                ev.wait(4)
                im = m.screenshot_raw()
                if im.mode != "RGB":
                    im = im.convert("RGB")
                if im.width != self.W:
                    im = im.resize((self.W, max(1, round(im.height * self.W / im.width))), Image.BILINEAR)
                if len(self.cache) >= self.KEEP:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[b] = im
                if not self._dead:
                    self._ready(b)
        except Exception:
            self.failed = True
            if not self._dead:
                try:
                    self._ready(None)
                except Exception:
                    pass
        finally:
            try:
                if m is not None:
                    m.terminate()
            except Exception:
                pass


# ================================================================== #
#  The player: a layer over the whole app                              #
# ================================================================== #
_ALPHA = []


def _alpha_ok():
    """Can this desktop show see-through windows?  Windows and macOS always can; an X11 desktop can when a
    compositing manager is running (it announces itself by owning the _NET_WM_CM_S<n> selection)."""
    if _ALPHA:
        return _ALPHA[0]
    ok = True
    if sys.platform.startswith("linux"):
        ok = False
        try:
            import ctypes, ctypes.util
            x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            x.XOpenDisplay.restype, x.XOpenDisplay.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
            x.XDefaultScreen.restype, x.XDefaultScreen.argtypes = ctypes.c_int, [ctypes.c_void_p]
            x.XInternAtom.restype, x.XInternAtom.argtypes = ctypes.c_ulong, [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
            x.XGetSelectionOwner.restype, x.XGetSelectionOwner.argtypes = ctypes.c_ulong, [ctypes.c_void_p, ctypes.c_ulong]
            x.XCloseDisplay.argtypes = [ctypes.c_void_p]
            d = x.XOpenDisplay(None)
            if d:
                try:
                    atom = x.XInternAtom(d, b"_NET_WM_CM_S%d" % x.XDefaultScreen(d), 0)
                    ok = bool(x.XGetSelectionOwner(d, atom))
                finally:
                    x.XCloseDisplay(d)
        except Exception:
            ok = False
    _ALPHA.append(ok)
    return ok


def _noactivate(win):
    """Windows: a click on this window must never take the keyboard away from the player."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = ctypes.c_long
        u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        u.SetWindowLongW.restype = ctypes.c_long
        u.GetParent.argtypes = [wintypes.HWND]
        u.GetParent.restype = wintypes.HWND
        hw = win.winfo_id()
        for h in {hw, u.GetParent(hw)}:
            if h:
                u.SetWindowLongW(h, -20, u.GetWindowLongW(h, -20) | 0x08000000 | 0x00000080)   # NOACTIVATE | TOOLWINDOW
    except Exception:
        pass


class _Fader(tk.Toplevel):
    """The fades around the title screen.  One borderless window over the app holds one picture, and a fade is
    nothing but that window's opacity changing: the desktop blends it, so there is no picture to rebuild per
    frame (doing that at full-window size was what made the old fades step along at a few frames a second).
    `ok` is False when the desktop can't do see-through windows - the old, redraw-it-yourself fade is used then."""

    def __init__(self, view):
        top = view.winfo_toplevel()
        super().__init__(top)
        self.withdraw()
        self.view, self.top = view, top
        self.shown, self._a, self._ph, self._styled, self.ok = False, 1.0, None, False, False
        self.overrideredirect(True)
        self.configure(bg="#000000")
        self.ok = _alpha_ok()
        try:
            self.attributes("-alpha", 0.0)
        except tk.TclError:
            self.ok = False
        self.cv = tk.Canvas(self, bg="#000000", highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        try:
            self.transient(top)
        except tk.TclError:
            pass
        self.bind("<FocusIn>", lambda e: self.after_idle(self._give_back_focus))

    def _give_back_focus(self):
        try:
            if self.shown:
                self.top.focus_force()
        except tk.TclError:
            pass

    def picture(self, pil, text=None):
        """Put a picture (and, optionally, a line of white text over it) in the window."""
        self.cv.delete("all")
        self._ph = ImageTk.PhotoImage(pil)
        self.cv.create_image(0, 0, anchor="nw", image=self._ph)
        if text:
            self.cv.create_text(pil.width // 2, int(pil.height * 0.47), text=text, fill="#ffffff", width=int(pil.width * 0.7),
                                font=theme.font(max(24, pil.width // 28), True), justify="center")

    def set(self, a):
        a = min(1.0, max(0.0, a))
        if abs(a - self._a) > 0.002 or a in (0.0, 1.0):
            self._a = a
            try:
                self.attributes("-alpha", a)
            except tk.TclError:
                pass

    def sync(self):
        v = self.view
        try:
            self.geometry(f"{v.winfo_width()}x{v.winfo_height()}+{v.winfo_rootx()}+{v.winfo_rooty()}")
        except tk.TclError:
            pass

    def show(self, a):
        try:
            self.set(a)
            self.sync()
            self.deiconify()
            self.attributes("-alpha", self._a)                # (X11 only takes the opacity once the window is up)
            self.update()                                     # painted (at this opacity) before any fade starts
            if not self._styled:
                self._styled = True
                _noactivate(self)
            self.lift()
            self.shown = True
        except tk.TclError:
            pass

    def hide(self):
        if self.shown:
            self.shown = False
            try:
                self.withdraw()
            except tk.TclError:
                pass


class _BackHit(tk.Toplevel):
    """The back arrow is mpv's picture, so on its own it has nothing to click and cannot change the mouse pointer.
    This is the part you can touch: a real, borderless window laid over the arrow - invisible (a hair of opacity,
    which keeps Windows treating it as solid so it receives the mouse) - with the pointing-hand cursor and a
    real click.  It is a window of its own because the video is painted by a different program-level window
    that nothing of Tk's can be drawn invisibly over.  Windows only (a bare X11 desktop has no transparency)."""
    ON = sys.platform == "win32" or bool(os.environ.get("FOYER_BACKHIT"))
    ALPHA = 0.02

    def __init__(self, view):
        top = view.winfo_toplevel()
        super().__init__(top)
        self.withdraw()
        self.view, self.top = view, top
        self.shown, self._geo, self._styled = False, None, False
        self.overrideredirect(True)
        self.configure(bg="#000000", cursor="hand2", highlightthickness=0, bd=0)
        self.ok = _alpha_ok()                                 # (never shown where it could only be an opaque black square)
        try:
            self.attributes("-alpha", self.ALPHA)
        except tk.TclError:
            self.ok = False
        self.ok = self.ok or os.environ.get("FOYER_BACKHIT") == "force"      # (tests on a desktop without transparency)
        try:
            self.transient(top)                               # (stays above the player, goes with it when minimised)
        except tk.TclError:
            pass
        self.bind("<Enter>", lambda e: self._poke())
        self.bind("<Leave>", lambda e: self._poke())
        self.bind("<Motion>", lambda e: self._poke(True))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<FocusIn>", lambda e: self.after_idle(self._give_back_focus))

    def _poke(self, activity=False):
        v = self.view
        try:
            if activity:
                v._activity()
            else:
                v._back_draw()
        except tk.TclError:
            pass

    def _release(self, e):
        if 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.after_idle(self.view.back_clicked)

    def _give_back_focus(self):
        try:
            if self.shown:
                self.top.focus_force()                         # (never keep the keyboard: Space / Esc belong to the player)
        except tk.TclError:
            pass

    def _style(self):
        if not self._styled:
            self._styled = True
            _noactivate(self)

    def show(self, x, y, w, h):
        if not self.ok:
            return
        geo = f"{w}x{h}+{x}+{y}"
        try:
            if not self.shown:
                self.geometry(geo)
                self.deiconify()
                try:
                    self.attributes("-alpha", self.ALPHA)       # (X11 only takes the opacity once the window is up)
                except tk.TclError:
                    pass
                self.update_idletasks()
                self._style()
                self.shown = True
                self.lift()
            elif geo != self._geo:
                self.geometry(geo)
            self._geo = geo
        except tk.TclError:
            pass

    def hide(self):
        if self.shown:
            self.shown = False
            try:
                self.withdraw()
            except tk.TclError:
                pass


class PlayerView(tk.Frame):
    """Laid over the entire Foyer window (rail and all) while a film plays - like Netflix, not a pop-up.
    Back arrow / Esc returns to whatever was open underneath.  Fullscreen makes the app window itself fullscreen."""
    ACTIVE = None
    TAG = "FoyerPlayerKeys"
    SPLASH_MIN = 1.0                # seconds the title screen stays up
    HOLD_MS = 300                   # hold Space this long for the temporary speed
    HIDE_MS = 3000                  # controls fade away after this long without the mouse moving
    PANEL_BG = "#000000"

    DARK_S = 0.45                   # the page darkens
    EMERGE_S = 0.75                 # the title screen emerges from the dark
    LEAVE_S = 0.40                  # ... and fades out into the film

    def __init__(self, app, movie, files, title, engine_mod, engine_name, on_fail=None):
        super().__init__(app, bg="#000000", highlightthickness=0, bd=0)
        self.app, self.movie, self.files, self.title_text = app, movie, list(files), title
        self.top = self.winfo_toplevel()
        self._engine_mod, self._engine_name, self._on_fail = engine_mod, engine_name, on_fail
        self.idx, self.dur_known = 0, None
        self.eng = None
        self._closing = False
        self._full = False
        self._hide_job = self._click_job = self._toast_job = self._intro_job = None
        self._dbl_t = 0.0
        self._last_save = 0.0
        self._remaining = True
        self._ui_on = False
        self._menu_open = False
        self._revealed = False
        self._splash_on = False
        self._ended_handled = False
        self._space_down = self._space_held = False
        self._space_job = self._space_rel = None
        self._space_t = 0.0
        self._prev_speed = 1.0
        self._vol_hide = None
        self._title = None
        self._title_done = False
        self._fx = None                                           # (the fader: see _Fader)
        self._start_note = ""
        app.update_idletasks()
        self._W, self._H = max(200, app.winfo_width()), max(150, app.winfo_height())     # (the real size, up front)
        snap = _grab(app)                                         # what the app looks like - before we cover it
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lift()
        self._build()
        PlayerView.ACTIVE = self
        self._bind_keys()
        self.bind("<Destroy>", self._on_destroy)
        self._intro_begin(snap)
        self.focus_force()

    # -- layout --------------------------------------------------------------------------------
    def _build(self):
        BG = self.PANEL_BG
        self.video = tk.Frame(self, bg="#000000", highlightthickness=0, bd=0)
        self.video.place(x=0, y=0, relwidth=1, relheight=1)
        self.splash = tk.Canvas(self, bg="#000000", highlightthickness=0, bd=0)       # (stacked above the video)

        # bottom panel: [toast] / seek line + time left / icon row
        self.panel = tk.Frame(self, bg=BG)
        self.toast = Toast(self.panel, bg=BG)

        self.seek_row = tk.Frame(self.panel, bg=BG)
        self.seek_row.pack(fill="x", padx=26, pady=(8, 0))
        self.t_right = tk.Label(self.seek_row, text="", bg=BG, fg="#dcdcdc", font=theme.font(12), width=7,
                                anchor="e", cursor="hand2")
        self.t_right.pack(side="right", padx=(12, 0))
        self.t_right.bind("<Button-1>", lambda e: self._toggle_remaining())
        self.seek = NSeek(self.seek_row, on_change=self._seek_drag, on_release=self._seek_done,
                          on_hover=self._seek_hover, bg=BG)
        self.seek.pack(side="left", fill="x", expand=True)
        self._bubble = tk.Frame(self, bg="#000000", highlightbackground="#3a3a3a", highlightthickness=1)
        self._bubble_t = tk.Label(self._bubble, text="", bg="#000000", fg="#ffffff", font=theme.font(10, True),
                                  padx=9, pady=3, bd=0)
        self._bubble_t.pack(side="bottom")                  # (the time, under the picture)
        self._pv_img = tk.Label(self._bubble, bg="#000000", bd=0, highlightthickness=0)
        self._pv_on, self._pv_ph, self._pv_h, self._pv_blank = False, {}, 0, None
        self._thumbs, self._hover_last = None, None

        self.row = tk.Frame(self.panel, bg=BG)
        self.row.pack(fill="x", padx=18, pady=(2, 14))
        left = tk.Frame(self.row, bg=BG)
        left.pack(side="left")
        self.b_play = Ico(left, "pause", lambda: self.act("toggle"), size=58, glyph=38)
        self.b_play.pack(side="left")
        Ico(left, "replay10", lambda: self.act("back"), size=58, glyph=38).pack(side="left")
        Ico(left, "forward10", lambda: self.act("fwd"), size=58, glyph=38).pack(side="left")
        volbox = tk.Frame(left, bg=BG)
        volbox.pack(side="left")
        self.b_vol = Ico(volbox, "vol", lambda: self.act("mute"), size=58, glyph=38)
        self.b_vol.pack(side="left")
        self.vol = Slider(volbox, on_change=self._vol_drag, height=24)
        self.vol.configure(width=100)
        for w in (volbox, self.b_vol, self.vol):                 # the volume line slides out while you point at it
            w.bind("<Enter>", lambda e: self._vol_show(True), "+")
            w.bind("<Leave>", lambda e: self._vol_show(False), "+")
        right = tk.Frame(self.row, bg=BG)
        right.pack(side="right")
        self.part_lbl = tk.Label(right, text="", bg=BG, fg="#9a9a9a", font=theme.font(10))
        self.part_lbl.pack(side="left", padx=(0, 10))
        self.b_subs = Ico(right, "subs", self._tracks_menu, size=58, glyph=38)
        self.b_subs.pack(side="left")
        self.b_speed = Ico(right, "speed", self._speed_menu, size=58, glyph=38)
        self.b_speed.pack(side="left")
        self.b_full = Ico(right, "full", lambda: self.act("full"), size=58, glyph=38)
        self.b_full.pack(side="left")
        self.tbox = tk.Frame(self.row, bg=BG)
        self.title_lbl = tk.Label(self.tbox, text="", bg=BG, fg="#ffffff", font=theme.font(13, True))
        self.title_lbl.pack(side="left")
        self.year_lbl = tk.Label(self.tbox, text="", bg=BG, fg="#9a9a9a", font=theme.font(12))
        self.year_lbl.pack(side="left")
        self.tbox.place(relx=0.5, rely=0.5, anchor="center")
        self.row.bind("<Configure>", lambda e: self._fit_title())
        self._left, self._right = left, right

        # top-left back arrow, hold-Space speed badge
        self.back_btn = Ico(self, "arrow_left", self.close, size=54, glyph=32, bg="#000000")   # (VLC only: mpv paints its own, below)
        self._back_on = self._back_hov = False; self._back_key = None
        self._hit = None                                     # (the clickable part of mpv's back arrow: see _BackHit)
        self.video.bind("<Configure>", lambda e: (self._back_draw(), self._hit_sync()), "+")
        self._top_cfg = self.top.bind("<Configure>", self._top_moved, "+")
        self.badge = HudBadge(self)
        self._hud_job = None
        self._set_title()

    def _set_title(self):
        yr = f"   {self.movie['year']}" if (self.movie and self.movie.get("year")) else ""
        self._title_full = (self.title_text, yr)
        self.year_lbl.config(text=yr)
        self._fit_title()

    def _fit_title(self):
        """Centre the title between the two icon groups, shortening it when the window is narrow."""
        try:
            from tkinter import font as tkfont
            W = self.row.winfo_width()
            if W < 200:
                return                                         # (not laid out yet: the <Configure> will call again)
            f = tkfont.Font(font=self.title_lbl.cget("font"))
            fy = tkfont.Font(font=self.year_lbl.cget("font"))
            t, yr = self._title_full
            room = W - (self._left.winfo_reqwidth() + self._right.winfo_reqwidth()) * 2 - 40 - fy.measure(yr)
            if room < 90:
                self.tbox.place_forget()
                return
            self.tbox.place(relx=0.5, rely=0.5, anchor="center")
            text = t
            if f.measure(t) > room:
                lo, hi = 1, len(t)                             # longest prefix of the title that still fits
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if f.measure(t[:mid].rstrip() + "…") <= room:
                        lo = mid
                    else:
                        hi = mid - 1
                text = t[:lo].rstrip() + "…"
            self.title_lbl.config(text=text)
        except tk.TclError:
            pass

    # -- the way in -----------------------------------------------------------------------------------
    def _art(self):
        folder = self.movie.get("folder") if self.movie else str(Path(self.files[0]).parent)
        back = (moviedialog.images_in(folder, "backgrounds") or moviedialog.images_in(folder, "banners") or [None])[0]
        logo = (moviedialog.images_in(folder, "logos") or [None])[0]
        return back, logo

    def _put(self, img):
        """Show a PIL picture on the cover canvas (reusing one PhotoImage, so it costs almost nothing)."""
        try:
            if self._cover_ph is None or self._cover_ph.width() != img.width or self._cover_ph.height() != img.height:
                self._cover_ph = ImageTk.PhotoImage(img)
                self.splash.itemconfig(self._cover_item, image=self._cover_ph)
            else:
                self._cover_ph.paste(img)
        except tk.TclError:
            pass

    def _txt_fade(self, a):
        if self._cover_txt is not None:
            c = int(255 * max(0.0, min(1.0, a)))
            self.splash.itemconfig(self._cover_txt, fill=f"#{c:02x}{c:02x}{c:02x}")

    def _intro_begin(self, snap):
        W, H = self._W, self._H
        self._splash_on = True
        self._want_title = bool(CFG().get("player_splash", True)) and HAS_PIL
        self._cover_ph, self._cover_txt = None, None
        self._fx = None
        if snap is not None and HAS_PIL:
            try:                                                                  # a see-through window carries the fades
                self.update_idletasks()
                fx = _Fader(self)
                if fx.ok:
                    fx.picture(snap)
                    fx.show(1.0)                                                  # looks exactly like the app: nothing jumps
                    self._fx = fx
                else:
                    fx.destroy()
            except tk.TclError:
                self._fx = None
        self.splash.place(x=0, y=0, relwidth=1, relheight=1)                      # (above the video, covers everything)
        self._cover_item = self.splash.create_image(0, 0, anchor="nw")
        self._intro = {"t0": time.time(), "snap": snap, "phase": "dark"}
        if snap is not None and self._fx is None:
            self._put(snap)                                                       # the very same picture: nothing jumps
        self.update_idletasks()
        if self._want_title:
            back, logo = self._art()
            import threading

            def work():
                try:
                    self._title = _Title(back, logo, W, H)
                except Exception:
                    self._title = None
                self._title_done = True
            threading.Thread(target=work, daemon=True).start()
        self._intro_job = self.after(5, self._intro_tick)

    def _intro_tick(self):
        self._intro_job = None
        if self._closing:
            return
        I, now, nxt = self._intro, time.time(), 10
        W, H = self._W, self._H
        ph = I["phase"]
        fx = self._fx
        if ph == "dark":                                                          # 1. the page darkens
            t = (now - I["t0"]) / self.DARK_S if I["snap"] is not None else 1.0
            if t < 1.0:
                f = 1.0 - _ease(t)
                if fx:
                    fx.set(f)
                    nxt = 2
                else:
                    self._put(I["snap"].point(lambda v: int(v * f)))
            else:
                if fx:
                    fx.hide()
                self.splash.itemconfig(self._cover_item, image="")
                self._cover_ph = None
                I["phase"], nxt = "boot", 1
        elif ph == "boot":                                                        # 2. in the dark: start the engine
            if not self._boot():
                return
            I["t_boot"], I["phase"], nxt = time.time(), "title", 1
        elif ph == "title":                                                       # 3. wait for the title screen
            if not self._want_title or (self._title_done and self._title is None) or now - I["t_boot"] > 5:
                I["phase"], I["t2"] = "hold", now - self.SPLASH_MIN                 # (no title screen: straight on)
            elif self._title_done:
                if fx:
                    fx.picture(self._title.frame(1, 1), None if self._title.has_logo else self.title_text)
                    fx.show(0.0)                                                  # (ready, and still invisible)
                    now = time.time()
                elif not self._title.has_logo:
                    self._cover_txt = self.splash.create_text(
                        W // 2, int(H * 0.47), text=self.title_text, fill="#000000", width=int(W * 0.7),
                        font=theme.font(max(24, W // 28), True), justify="center")
                I["phase"], I["t1"] = "emerge", now
            else:
                nxt = 15
        elif ph == "emerge":                                                      # 4. it emerges from the dark
            t = (now - I["t1"]) / self.EMERGE_S
            if fx:
                fx.set(_ease(t))
                nxt = 2
                if t >= 1.0:
                    fx.set(1.0)
                    I["final"], I["phase"], I["t2"] = True, "hold", now
            else:
                a_logo = _ease((t - 0.25) / 0.6)
                self._put(self._title.frame(_ease(t), a_logo))
                self._txt_fade(a_logo)
                if t >= 1.0:
                    I["final"], I["phase"], I["t2"] = self._title.frame(1, 1), "hold", now
        elif ph == "hold":                                                        # 5. a second with it
            ready = self._dur() is not None or now - I["t_boot"] > 8
            if now - I["t2"] >= self.SPLASH_MIN and ready:
                I["phase"], I["t3"] = "leave", now
                if "final" not in I:
                    return self._reveal()
                if fx:
                    self.splash.place_forget()                                    # the film shows through as the title fades
            else:
                nxt = 40
        elif ph == "leave":                                                       # 6. out into the film
            t = (now - I["t3"]) / self.LEAVE_S
            if t >= 1.0:
                return self._reveal()
            f = 1.0 - _ease(t)
            if fx:
                fx.set(f)
                nxt = 2
            else:
                self._put(I["final"].point(lambda v: int(v * f)))
                self._txt_fade(f)
        self._intro_job = self.after(nxt, self._intro_tick)

    def _boot(self):
        """Create the engine (this is the slow, jerky bit, so it happens while the screen is black)."""
        cfg = CFG()
        Eng = MpvEngine if self._engine_name == "mpv" else VlcEngine
        try:
            self.update_idletasks()
            self.eng = Eng(self._engine_mod, self.video.winfo_id(), cfg.get("player_hwdec", True), self._from_engine)
        except Exception as ex:
            self._abort(ex)
            return False
        vol = float(cfg.get("player_volume", 100))
        self.eng.set_volume(vol)
        self.vol.set(min(1.0, vol / 130.0))
        self._start()
        self.after(250, self._poll)
        self.after(250, self._space_watch)
        return True

    def _abort(self, ex):
        """The engine wouldn't start: hand back to the app (which falls back to the normal player)."""
        self._closing = True
        self._fx_off()
        if PlayerView.ACTIVE is self:
            PlayerView.ACTIVE = None
        try:
            self.place_forget()
            self.destroy()
        except tk.TclError:
            pass
        if self._on_fail:
            self._on_fail(ex)

    def _fx_off(self):
        fx, self._fx = self._fx, None
        if fx is not None:
            try:
                fx.destroy()
            except tk.TclError:
                pass

    def _reveal(self):
        if self._revealed or self._closing:
            return
        self._revealed = True
        self._splash_on = False
        self._fx_off()
        self.splash.place_forget()
        self._cover_ph = None
        if self.eng:
            self.eng.set_pause(False)
        if getattr(self, "_start_note", None):
            self._show_toast(self._start_note, "Start over", self._start_over)
        self._activity()
        self.focus_force()

    # -- keys, mouse wheel, activity: one shared bindtag on every widget in the player ------------------
    def _bind_keys(self):
        keys = {"<Left>": "back", "<Right>": "fwd", "<Shift-Left>": "back60", "<Shift-Right>": "fwd60",
                "<Up>": "volup", "<Down>": "voldown", "<f>": "full", "<F>": "full", "<F11>": "full", "<m>": "mute",
                "<M>": "mute", "<Escape>": "esc", "<Prior>": "back300", "<Next>": "fwd300", "<Home>": "start"}
        T = self.TAG
        for k, a in keys.items():
            self.bind_class(T, k, lambda e, a=a: (self.act(a), "break")[1])
        self.bind_class(T, "<KeyPress-space>", self._key_space_down)
        self.bind_class(T, "<KeyRelease-space>", self._key_space_up)
        self.bind_class(T, "<MouseWheel>", lambda e: (self.act("volup" if e.delta > 0 else "voldown"), "break")[1])
        self.bind_class(T, "<Button-4>", lambda e: (self.act("volup"), "break")[1])
        self.bind_class(T, "<Button-5>", lambda e: (self.act("voldown"), "break")[1])
        try:
            self.bind_class(T, "<TouchpadScroll>", lambda e: "break")
        except tk.TclError:
            pass                                                # (older Tk has no such event)
        self.bind_class(T, "<Motion>", lambda e: self._activity())
        self._tag_tree(self)

    def _tag_tree(self, w):
        try:
            if self.TAG not in w.bindtags():
                w.bindtags((self.TAG,) + tuple(w.bindtags()))
            for c in w.winfo_children():
                self._tag_tree(c)
        except tk.TclError:
            pass

    # -- engine events come from another thread: hop onto the UI thread ----------------------------
    def _from_engine(self, name, args=()):
        if name == "move":                                          # (arrives for every pixel: thin it out)
            t = time.time()
            if t - getattr(self, "_last_move", 0) < 0.12:
                return
            self._last_move = t
        if name == "space":                                         # mpv has the keyboard focus: ('d'own / 'u'p / 'r'epeat)
            st = args[0] if args else "d"
            healthui.post(lambda: self._space(True if st == "d" else False if st == "u" else None))
            return
        if name == "click":                                         # (mpv tells where the pointer was at that instant)
            try:
                self._click_at = (float(args[0]), float(args[1]), float(args[2]), float(args[3]))
            except (IndexError, ValueError, TypeError):
                self._click_at = None
        healthui.post(lambda: self.act(name))

    # -- starting / playlist ---------------------------------------------------------------------
    def _start(self):
        start, note = 0.0, ""
        pr = userdata.progress(self.movie) if (self.movie and CFG().get("player_resume", True)) else None
        if pr and pr.get("part", 0) < len(self.files):
            self.idx = int(pr.get("part", 0))
            if pr.get("pos", 0) > RESUME_MIN:
                start, note = float(pr["pos"]), f"Continuing from {_t(pr['pos'])}"
        self._start_note = note
        self._load(self.idx, start, paused=True)                  # (it waits, paused, until the title screen is done)

    def _load(self, i, start=0.0, paused=False):
        self.idx = i
        f = self.files[i]
        self.eng.load(f, start, self._subtitle_files(f), paused=paused)
        n = len(self.files)
        self.part_lbl.config(text=f"Part {i + 1} of {n}" if n > 1 else "")
        self.dur_known = None
        self._ended_handled = False

    @staticmethod
    def _subtitle_files(video):
        out = []
        base = Path(video)
        for d in (base.parent, base.parent / "Subs", base.parent / "subs", base.parent / "Subtitles"):
            try:
                for f in sorted(d.iterdir()):
                    if f.is_file() and cleaner.is_subtitle(f.name) and f.suffix.lower() in (".srt", ".ass", ".ssa", ".sub", ".vtt"):
                        out.append(f)
            except OSError:
                continue
        # in a folder holding several parts, only the subtitles that belong to this part's name
        stem = base.stem.lower()
        near = [f for f in out if f.stem.lower().startswith(stem[:max(6, len(stem) // 2)])]
        return (near or out)[:12]

    def _start_over(self):
        self.eng.seek(0)
        self._hide_toast()

    def _show_toast(self, text, btn=None, cmd=None, ms=9000):
        self.toast.set(text, btn, cmd)
        self.toast.pack(anchor="w", padx=26, pady=(0, 8), before=self.seek_row)
        self._tag_tree(self.toast)
        if self._toast_job:
            self.after_cancel(self._toast_job)
        self._toast_job = self.after(ms, self._hide_toast)
        self._activity()

    def _hide_toast(self):
        self.toast.pack_forget()
        self._toast_job = None

    # -- actions (from keys, mouse, buttons) ------------------------------------------------------
    def act(self, a):
        if self._closing or not self.eng:
            return
        if not self._revealed and a != "esc":                    # (during the title screen only Esc does anything)
            return
        e = self.eng
        if a == "toggle":
            e.set_pause(not e.paused())
            self._activity()
        elif a in ("back", "fwd", "back60", "fwd60", "back300", "fwd300"):
            step = {"back": -10, "fwd": 10, "back60": -60, "fwd60": 60, "back300": -300, "fwd300": 300}[a]
            e.seek(step, rel=True)
            self._hud(f"{abs(step)} s", "ff" if step > 0 else "rew")
            self._activity()
        elif a == "start":
            e.seek(0)
        elif a in ("volup", "voldown"):
            v = max(0.0, min(130.0, e.volume() + (5 if a == "volup" else -5)))
            e.set_volume(v)
            if v > 0 and e.muted():
                e.set_mute(False)
            self.vol.set(v / 130.0)
            self._hud(f"Volume {int(v)}%")
            CFG()["player_volume"] = v
        elif a == "mute":
            e.set_mute(not e.muted())
            self._hud("Muted" if e.muted() else f"Volume {int(e.volume())}%")
            self._activity()
        elif a == "full":
            self._set_full(not self._full)
        elif a == "esc":
            self._set_full(False) if self._full else self.close()
        elif a == "click":                                   # a double click is coming? wait a beat
            at, self._click_at = getattr(self, "_click_at", None), None
            if self._back_on and self._back_zone(at):        # (the arrow is mpv's picture, so it has no widget to click)
                self.close()
                return
            if time.time() - self._dbl_t < 0.5:              # (the release that ends a double click)
                return
            if self._click_job:
                self.after_cancel(self._click_job)
            self._click_job = self.after(230, lambda: (setattr(self, "_click_job", None), self.act("toggle")))
        elif a == "dbl":
            self._dbl_t = time.time()
            if self._click_job:
                self.after_cancel(self._click_job)
                self._click_job = None
            self._set_full(not self._full)
        elif a == "move":
            self._activity()
        self._sync_icons()

    # -- hold Space = faster, let go = back to normal; tap = play / pause -----------------------------
    def _key_space_down(self, e):
        if self._space_rel:                                   # X11 sends release+press pairs while a key repeats
            self.after_cancel(self._space_rel)
            self._space_rel = None
            self._space_t = time.time()
        elif not self._space_down:
            self._space(True)
        else:
            self._space_t = time.time()
        return "break"

    def _key_space_up(self, e):
        if self._space_rel:
            self.after_cancel(self._space_rel)
        self._space_rel = self.after(45, lambda: (setattr(self, "_space_rel", None), self._space(False)))
        return "break"

    def _space(self, down):
        """down True = pressed, False = released, None = still held (auto-repeat)."""
        if self._closing or not self.eng:
            return
        self._space_t = time.time()
        if down is None:
            return
        if down:
            if self._space_down:
                return
            self._space_down, self._space_held = True, False
            self._space_job = self.after(self.HOLD_MS, self._space_hold)
        else:
            if not self._space_down:
                return
            self._space_down = False
            if self._space_job:
                self.after_cancel(self._space_job)
                self._space_job = None
            if self._space_held:
                self._end_hold()
            elif self._revealed:
                self.act("toggle")

    def _hold_speed(self):
        try:
            return max(1.05, min(4.0, float(CFG().get("player_hold_speed", 1.5))))
        except (TypeError, ValueError):
            return 1.5

    # -- the little pill on the picture (speed, seek, volume ...) -----------------------------------------
    def _hud(self, text, icon=None, ms=1100):
        """Show a pill; ms=0 keeps it until _hud_clear() (used while Space is held)."""
        if self._closing or not self.eng:
            return
        if self._hud_job:
            self.after_cancel(self._hud_job)
            self._hud_job = None
        if getattr(self.eng, "has_hud", False):
            self.eng.hud(text, icon)
        else:
            self.badge.show(text, icon)
        if ms:
            self._hud_job = self.after(ms, self._hud_clear)

    def _hud_clear(self):
        self._hud_job = None
        try:
            if self.eng:
                self.eng.hud_off()
            self.badge.place_forget()
        except tk.TclError:
            pass

    def _space_hold(self):
        self._space_job = None
        if not self._space_down or self._closing or not self.eng or not self._revealed or self.eng.paused():
            return
        self._space_held = True
        self._prev_speed = self.eng.speed()
        sp = self._hold_speed()
        self.eng.set_speed(sp)
        self._hud(f"{sp:g}×", "ff", ms=0)

    def _end_hold(self):
        self._space_held = False
        if self.eng:
            self.eng.set_speed(self._prev_speed)
        self._hud_clear()

    def _space_watch(self):
        """Safety net: if the key-up never reaches us (focus left the window) don't stay fast forever."""
        if self._closing:
            return
        if self._space_down and time.time() - self._space_t > 1.5:
            self._space(False)
        self.after(250, self._space_watch)

    # -- fullscreen = the whole app window ------------------------------------------------------------
    def _set_full(self, on):
        self._full = bool(on)
        try:
            self.top.attributes("-fullscreen", self._full)
        except tk.TclError:
            pass
        self.b_full.set_kind("exitfull" if self._full else "full")
        self._activity()
        self.after(150, self._apply_sub_margin)
        if not self._full:
            self.top.after(150, lambda: theme.style_titlebar(self.top, nudge=False))   # (Windows drops the dark bar)

    # -- the controls come and go ---------------------------------------------------------------------
    def _activity(self):
        if self._closing or self._splash_on:
            return
        if not self._ui_on:
            self._ui_on = True
            self.panel.place(relx=0, rely=1.0, relwidth=1, anchor="sw")
            if self._own_back():
                self._back_on = True
                self._back_draw()
            else:
                self.back_btn.place(x=14, y=14)
            self._tag_tree(self.panel)
            self.panel.lift()
            if not self._own_back():
                self.tk.call("raise", self.back_btn._w)      # (Canvas.lift means something else)
            self.badge.lift()
            self.after(30, self._apply_sub_margin)
        elif self._back_on:
            self._back_draw()                                # (lights up while the pointer is over it)
        if self._hide_job:
            self.after_cancel(self._hide_job)
        self._hide_job = self.after(self.HIDE_MS + (3000 if self.toast.winfo_ismapped() else 0), self._maybe_hide)

    # -- the back arrow: with mpv it is painted ON the picture (soft black halo, nothing opaque on the film) -----
    BACK_AT, BACK_HIT = (46, 46), 42                         # centre (px from the top-left) and half-size of the click zone

    def _own_back(self):
        return bool(self.eng is not None and getattr(self.eng, "has_hud", False) and hasattr(self.eng, "back_arrow"))

    def _in_zone(self, x, y):
        cx, cy = self.BACK_AT
        return abs(x - cx) <= self.BACK_HIT and abs(y - cy) <= self.BACK_HIT

    def _back_zone(self, click=None):
        """Is the pointer over the back arrow?  mpv owns those pixels, so there is no widget to click: ask Tk
        where the pointer is, and (for a click) mpv where it was at that instant - either one saying yes counts,
        because the two can disagree by the display's scaling."""
        try:
            px, py = self.winfo_pointerxy()
            if self._in_zone(px - self.video.winfo_rootx(), py - self.video.winfo_rooty()):
                return True
            if click:
                x, y, ow, oh = click
                if ow > 0 and oh > 0 and x >= 0:
                    return self._in_zone(x * self.video.winfo_width() / ow, y * self.video.winfo_height() / oh)
        except tk.TclError:
            pass
        return False

    def _back_draw(self):
        if not self._back_on or self._closing or not self._own_back():
            return
        try:
            W, H = self.video.winfo_width(), self.video.winfo_height()
        except tk.TclError:
            return
        if W < 50 or H < 50:
            return
        self._back_hov = self._back_zone()
        key = (self._back_hov, W, H)
        if key != self._back_key:                            # (only when something changed: motion fires constantly)
            self._back_key = key
            self.eng.back_arrow(self.BACK_AT[0], self.BACK_AT[1], W, H, self._back_hov)
        self._hit_sync()

    def _top_moved(self, e):
        if e.widget is self.top:                             # (the window was moved or resized: the touch target follows)
            self._hit_sync()
            if self._fx is not None and self._fx.shown:
                self._fx.sync()

    def _hit_sync(self):
        """Keep the clickable window exactly over the arrow while the arrow is showing; withdraw it otherwise."""
        try:
            if not _BackHit.ON or self._closing or not self.winfo_exists():
                return self._hit_off()
            if not (self._back_on and self._own_back() and self.video.winfo_ismapped()):
                return self._hit_off()
            if self._hit is None:
                self._hit = _BackHit(self)
            r = self.BACK_HIT
            self._hit.show(self.video.winfo_rootx() + self.BACK_AT[0] - r, self.video.winfo_rooty() + self.BACK_AT[1] - r,
                           2 * r, 2 * r)
        except tk.TclError:
            pass

    def _hit_off(self, destroy=False):
        h = self._hit
        if h is None:
            return
        try:
            h.hide()
            if destroy:
                self._hit = None
                h.destroy()
        except tk.TclError:
            pass

    def back_clicked(self):
        if not self._closing:
            self.close()

    def _pointer_in_panel(self):
        try:
            px, py = self.winfo_pointerxy()
            x0, y0 = self.panel.winfo_rootx(), self.panel.winfo_rooty()
            return (x0 <= px <= x0 + self.panel.winfo_width() and y0 - 8 <= py <= y0 + self.panel.winfo_height()) or \
                   (self._back_on and self._back_zone()) or \
                   (not self._own_back() and self.back_btn.winfo_rootx() <= px <= self.back_btn.winfo_rootx() + 60 and
                    self.back_btn.winfo_rooty() <= py <= self.back_btn.winfo_rooty() + 60)
        except tk.TclError:
            return False

    def _maybe_hide(self):
        self._hide_job = None
        if self._closing:
            return
        if self._menu_open:                                      # (a menu that vanished without telling us)
            try:
                if not self._menu_w.winfo_ismapped():
                    self._menu_open = False
            except (tk.TclError, AttributeError):
                self._menu_open = False
        busy = (self._menu_open or self.seek.drag or self.vol.drag or self._pointer_in_panel()
                or (self.eng is not None and (self.eng.paused() or self.eng.ended())))
        if busy:
            self._hide_job = self.after(900, self._maybe_hide)
            return
        self._ui_on = False
        self.panel.place_forget()
        self.back_btn.place_forget()
        if self._back_on:
            self._back_on, self._back_key = False, None
            self._hit_off()
            try:
                self.eng.back_off()
            except Exception:
                pass
        self._bubble.place_forget()
        self._apply_sub_margin()

    def _apply_sub_margin(self):
        """Keep subtitles above the control bar while it's showing."""
        if not self.eng:
            return
        try:
            H = max(1, self.winfo_height())
            px = (self.panel.winfo_height() + 14) if self._ui_on else 0
            self.eng.set_sub_margin(int(px / H * 720))
        except tk.TclError:
            pass

    def _sync_icons(self):
        if not self.eng:
            return
        self.b_play.set_kind("play" if self.eng.paused() else "pause")
        v = self.eng.volume()
        self.b_vol.set_kind("mute" if (self.eng.muted() or v <= 0) else "vol_low" if v < 40 else "vol")

    def _vol_show(self, on):
        if self._vol_hide:
            self.after_cancel(self._vol_hide)
            self._vol_hide = None
        if on:
            if not self.vol.winfo_ismapped():
                self.vol.pack(side="left", padx=(0, 6))
                self._tag_tree(self.vol)
        else:
            self._vol_hide = self.after(500, lambda: None if self.vol.drag else self.vol.pack_forget())

    # -- seek / volume ----------------------------------------------------------------------------------
    def _dur(self):
        return (self.eng.dur() if self.eng else None) or self.dur_known

    def _seek_drag(self, frac):
        d = self._dur()
        if d:
            self.t_right.config(text=_t(d - frac * d) if self._remaining else _t(frac * d))

    def _seek_done(self, frac):
        d = self._dur()
        if d:
            self.eng.seek(frac * d)

    def _seek_hover(self, frac, x=0):
        d = self._dur()
        if frac is None or not d:
            self._hover_last = None
            self._bubble.place_forget()
            if self._thumbs is not None:
                self._thumbs.idle()
            return
        self._hover_last = (frac, x)
        t = frac * d
        self._bubble_t.config(text=_t(t))
        w, h = self._pv_show(t)
        try:
            w = max(w, self._bubble_t.winfo_reqwidth()) + 2
            h = h + self._bubble_t.winfo_reqheight() + 2
            gx = self.seek.winfo_rootx() - self.winfo_rootx() + x
            gy = self.seek.winfo_rooty() - self.winfo_rooty()
            x0 = min(max(8, int(gx - w / 2)), max(8, self.winfo_width() - w - 8))
            self._bubble.place(x=x0, y=gy - h - 8)
            self._bubble.lift()
        except tk.TclError:
            pass

    # -- the little picture above the seek bar ----------------------------------------------------------------
    def _thumbs_for(self):
        """The picture maker for the file now playing (started the first time it is needed; None when not possible)."""
        if not (HAS_PIL and self._engine_name == "mpv" and CFG().get("player_thumbs", True)) or self._closing:
            return None
        try:
            f = str(self.files[self.idx])
        except (IndexError, AttributeError):
            return None
        th = self._thumbs
        if th is not None and th.path == f:
            return None if th.failed else th
        if th is not None:
            th.close()
            self._thumbs = None
        d = self._dur()
        if not d:
            return None
        self._thumbs = _Thumbs(self._engine_mod, f, d, lambda b: healthui.post(lambda: self._thumb_ready(b)))
        return self._thumbs

    def _thumb_ready(self, b):
        """A picture arrived (or the maker gave up): redraw the popup if it is up."""
        if self._closing or not self._hover_last:
            return
        try:
            if self._bubble.winfo_ismapped():
                self._seek_hover(*self._hover_last)
        except tk.TclError:
            pass

    def _pv_show(self, t):
        """Put the picture for time t in the popup.  Returns the (width, height) it takes."""
        th = self._thumbs_for()
        if th is None:
            if self._pv_on:
                self._pv_img.pack_forget()
                self._pv_on = False
            return 0, 0
        th.request(t)
        pic = th.get(t) or th.nearest(t)
        if pic is not None:
            ph = self._pv_ph.get(id(pic))
            if ph is None:
                if len(self._pv_ph) > 150:
                    self._pv_ph.clear()
                ph = self._pv_ph[id(pic)] = (ImageTk.PhotoImage(pic), pic)    # (keeps the picture alive: id() stays valid)
            ph = ph[0]
            self._pv_h = pic.height
        else:
            if self._pv_blank is None or self._pv_blank.height() != (self._pv_h or round(th.W * 9 / 16)):
                self._pv_blank = tk.PhotoImage(width=th.W, height=self._pv_h or round(th.W * 9 / 16))
            ph = self._pv_blank
        self._pv_img.config(image=ph)
        if not self._pv_on:
            self._pv_img.pack(side="top")
            self._pv_on = True
        return ph.width(), ph.height()

    def _vol_drag(self, frac):
        v = frac * 130.0
        self.eng.set_volume(v)
        if v > 0 and self.eng.muted():
            self.eng.set_mute(False)
        CFG()["player_volume"] = v
        self._sync_icons()

    def _toggle_remaining(self):
        self._remaining = not self._remaining

    # -- menus ----------------------------------------------------------------------------------------------
    def _menu(self):
        return tk.Menu(self, tearoff=0, bg="#141414", fg="#ffffff", activebackground=theme.BRAND,
                       activeforeground="#ffffff", disabledforeground="#8a8a8a", bd=0, relief="flat",
                       font=theme.font(11))

    def _pop(self, menu, widget):
        self._menu_open, self._menu_w = True, menu
        menu.update_idletasks()
        x = widget.winfo_rootx() + widget.winfo_width() - menu.winfo_reqwidth()
        y = max(0, widget.winfo_rooty() - menu.winfo_reqheight() - 8)

        def done(*_):
            if self._menu_open:
                self._menu_open = False
                self._activity()
                try:
                    self.focus_force()
                except tk.TclError:
                    pass
        menu.bind("<Unmap>", done)                               # (on X11 tk_popup returns at once; the bar must stay up)
        try:
            menu.tk_popup(max(0, x), y)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass
            if sys.platform.startswith("win"):                   # (there tk_popup waits for the choice)
                done()

    def _tracks_menu(self):
        tr = self.eng.tracks()
        m = self._menu()
        m.add_command(label="Audio", state="disabled")
        if not tr["audio"]:
            m.add_command(label="     No audio tracks", state="disabled")
        for tid, label in tr["audio"]:
            m.add_command(label=("✓  " if tid == tr["cur_audio"] else "     ") + label,
                          command=lambda t=tid, l=label: (self.eng.set_audio(t), self._hud("Audio: " + l, ms=1600)))
        m.add_separator()
        m.add_command(label="Subtitles", state="disabled")
        m.add_command(label=("✓  " if not tr["cur_sub"] else "     ") + "Off",
                      command=lambda: (self.eng.set_sub(None), self._hud("Subtitles off")))
        for tid, label in tr["sub"]:
            m.add_command(label=("✓  " if tid == tr["cur_sub"] else "     ") + label,
                          command=lambda t=tid, l=label: (self.eng.set_sub(t), self._hud("Subtitles: " + l, ms=1600)))
        if not tr["sub"]:
            m.add_command(label="     None in the file or its folder", state="disabled")
        self._pop(m, self.b_subs)

    def _speed_menu(self):
        cur = self.eng.speed()
        m = self._menu()
        m.add_command(label="Playback speed", state="disabled")
        for s in SPEEDS:
            m.add_command(label=("✓  " if abs(s - cur) < 0.01 else "     ") + (f"{s:g}×" + ("   (normal)" if s == 1 else "")),
                          command=lambda s=s: self._set_speed(s))
        self._pop(m, self.b_speed)

    def _set_speed(self, s):
        self.eng.set_speed(s)
        self._hud(f"{s:g}×", "ff")

    # -- the heartbeat ------------------------------------------------------------------------------------
    def _poll(self):
        if self._closing or not self.eng:
            return
        try:
            e = self.eng
            pos, dur = e.pos(), e.dur()
            if dur:
                self.dur_known = dur
            if self._ui_on:
                if not self.seek.drag:
                    self.seek.set((pos / dur) if (pos is not None and dur) else 0)
                    if dur and pos is not None:
                        self.t_right.config(text=_t(dur - pos) if self._remaining else _t(pos))
                self._sync_icons()
            now = time.time()
            try:                                                 # stay on top of anything the app opens meanwhile
                tkc = self.top.tk
                for k in reversed(tkc.splitlist(tkc.call("winfo", "children", self.top._w))):
                    if tkc.call("winfo", "class", k) in ("Menu", "Toplevel"):
                        continue
                    if str(k) != str(self):
                        self.lift()
                    break
            except tk.TclError:
                pass
            if pos is not None and dur and now - self._last_save > 5:
                self._last_save = now
                self._save_progress(pos, dur)
            if self._revealed and (e.ended() or (dur and pos is not None and pos >= dur - 0.4 and e.paused())) \
                    and not self._ended_handled:
                self._ended_handled = True
                self._on_end()
        except Exception:
            pass
        self.after(250, self._poll)

    def _save_progress(self, pos, dur):
        """Remember where you are.  With under 15 minutes left it counts as seen: ticked off as Watched and taken
        off Continue watching instead (see userdata.finished)."""
        if not self.movie:
            return
        n = len(self.files)
        if userdata.finished(pos, dur, self.idx, n):
            userdata.mark("watched", self.movie, True)
            userdata.clear_progress(self.movie)
        elif pos > RESUME_MIN / 3:
            userdata.set_progress(self.movie, pos, dur, self.idx, n)

    def _on_end(self):
        if self.idx + 1 < len(self.files):                      # next part of the same film
            self._show_toast(f"Part {self.idx + 2} of {len(self.files)} …", ms=3000)
            self._load(self.idx + 1)
            return
        if self.movie:
            userdata.mark("watched", self.movie, True)
            userdata.clear_progress(self.movie)
        self._show_toast("The end — marked as watched.", "Back", self.close, ms=60000)

    # -- closing ------------------------------------------------------------------------------------------
    def _on_destroy(self, e):
        if e.widget is self:
            if PlayerView.ACTIVE is self:
                PlayerView.ACTIVE = None
            self._fx_off()
            self._hit_off(destroy=True)
            if self._thumbs is not None:
                self._thumbs.close()
            try:
                self.top.unbind("<Configure>", self._top_cfg)
            except Exception:
                pass
            eng, self.eng = self.eng, None
            if eng:
                try:                                            # the app was shut mid-film: still remember where you were
                    if self.movie and self._revealed and not self._closing and not self._ended_handled:
                        pos, dur = eng.pos(), eng.dur() or self.dur_known
                        if pos is not None and dur:
                            self._save_progress(pos, dur)
                except Exception:
                    pass
                try:
                    eng.close()
                except Exception:
                    pass

    def close(self):
        if self._closing:
            return
        self._closing = True
        self._fx_off()
        self._hit_off(destroy=True)
        if self._thumbs is not None:
            self._thumbs.close()
        if getattr(self, "_intro_job", None):
            try:
                self.after_cancel(self._intro_job)
            except tk.TclError:
                pass
        try:
            e = self.eng
            if e and self.movie and self._revealed and not self._ended_handled:
                pos, dur = e.pos(), e.dur() or self.dur_known
                if pos is not None and dur:
                    self._save_progress(pos, dur)
            if self._space_held:
                self._end_hold()
            import config
            config.save(CFG())
        except Exception:
            pass
        if PlayerView.ACTIVE is self:
            PlayerView.ACTIVE = None
        eng, self.eng = self.eng, None
        try:
            if self._full:
                self._full = False
                self.top.attributes("-fullscreen", False)
                self.top.after(150, lambda t=self.top: theme.style_titlebar(t, nudge=False))
            self.place_forget()                                  # the app underneath is back at once...
            self.update_idletasks()
        except tk.TclError:
            pass
        if eng:
            eng.close()                                          # ...stop the engine while its window still exists...
        try:
            self.destroy()                                       # ...and only then take the window away
        except tk.TclError:
            pass
        try:
            self.top.focus_force()
        except tk.TclError:
            pass
        userdata.notify()                                        # Home refreshes its "Continue watching" row


PlayerWindow = PlayerView                                        # (the old name)


# ================================================================== #
#  Entry point                                                         #
# ================================================================== #
def playlist(folder):
    """The files to play for a film folder: all parts in order for a split film, else the biggest video."""
    folder = Path(folder)
    vids = [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in cleaner.VIDEO_EXTENSIONS]
    if not vids:
        return []
    import re
    if len(vids) > 1 and all(re.search(r"s\d+e\d+|part\s?\d|pt\s?\d|cd\s?\d", v.name, re.I) for v in vids):
        return sorted(vids, key=lambda v: v.name.lower())
    return [max(vids, key=lambda v: v.stat().st_size)]


def _offer_setup(app, movie, title, files):
    """No engine yet: on Windows, offer to download one (once per session).  Returns True if the offer was made."""
    try:
        import enginesetup
        if not enginesetup.supported()[0]:
            return False
    except Exception:
        return False
    _told.append(1)
    first = files[0]

    def finished(ok):
        if ok:
            play(app, movie, title)                              # the engine is there now: start the film for real
        else:
            moviedialog.open_path(first)

    enginesetup.offer(app, on_done=finished, intro=f"“{title}” will open in Foyer's own player.",
                      alt_label="Use my usual player", alt_cmd=lambda: moviedialog.open_path(first))
    return True


def play(app, movie, title=None):
    """Play a film from the library (a dict with "folder"/"title").  Returns True once it started."""
    folder = movie.get("folder") if isinstance(movie, dict) else str(movie)
    files = playlist(folder) if folder else []
    if not files:
        messagebox.showinfo("No video", "There is no video file in this folder.")
        return False
    title = title or (movie.get("title") if isinstance(movie, dict) else Path(folder).name)
    if PlayerView.ACTIVE is not None:
        try:
            PlayerView.ACTIVE.lift()
            return True
        except tk.TclError:
            PlayerView.ACTIVE = None
    name, mod, detail = detect()
    if CFG().get("builtin_player", True) and name:
        healthui._start_pump(app)

        def failed(ex):                                          # (the engine can fail a moment after Play, in the dark)
            messagebox.showwarning("Built-in player", f"The built-in player couldn't start ({ex}).\n"
                                   "Opening the film in your normal player instead.")
            moviedialog.open_path(files[0])
        try:
            PlayerView(app.winfo_toplevel(), movie if isinstance(movie, dict) else None, files, title, mod, name,
                       on_fail=failed)
            return True
        except Exception as ex:
            v, PlayerView.ACTIVE = PlayerView.ACTIVE, None
            try:
                if v is not None:
                    v.destroy()
            except tk.TclError:
                pass
            failed(ex)
            return True
    elif CFG().get("builtin_player", True) and not _told and _offer_setup(app, movie, title, files):
        return True
    elif CFG().get("builtin_player", True) and not _told:
        _told.append(1)
        messagebox.showinfo("Built-in player", "Foyer can play films in its own window, but no playback engine "
                            "was found, so this one opens in your normal player.\n\n"
                            "To switch the built-in player on: Settings > Player shows what to install "
                            "(mpv or VLC).")
    return moviedialog.open_path(files[0])
