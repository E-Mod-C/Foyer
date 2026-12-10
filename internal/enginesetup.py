"""
downloads.py — the Downloads page.

Everything qBittorrent is downloading, as film posters.  A poster starts out greyed and fills with its own
colours from the left as the download progresses - the amount of colour IS the percentage.  Pause / resume a
download from its card, and once a film has arrived the card offers "Remove old torrent": it takes the torrent
out of qBittorrent so it stops seeding, and leaves the FILE exactly where it is.

Same page family as Movies / Browse: big title + status, a control strip (buttons, Sort, Show, Search), a strip
with live speeds and a little graph, then a poster grid that glides when you scroll.
The connection itself (qbt.py) lives apart from the drawing so it can be tested without a window.
"""
import hashlib
import io
import math
import os
import queue
import re
import shutil
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque
from pathlib import Path
from tkinter import messagebox, ttk

import requests

try:
    from PIL import Image, ImageDraw, ImageOps, ImageTk
    HAS_PIL = True
except ImportError:                                           # pragma: no cover
    HAS_PIL = False

import browse as browse_mod
import intake
import moviedialog
import paths
import qbt
import theme
import ytssheet
from theme import Pill, PillEntry

BG, CARD, TEXT, DIM, FAINT, BRAND = theme.BG, theme.CARD, theme.TEXT, theme.DIM, theme.FAINT, theme.BRAND
PADX, GAP, RADIUS = 36, 14, 6
BAD = "#e5484d"

SORTS = ["Active first", "Recently added", "Progress ↓", "Name A→Z", "Size ↓", "Speed ↓"]
SHOWS = ["All", "Downloading", "Seeding", "Completed", "Paused", "Problems"]
_RUNNING = {"downloading", "meta"}
_WAITING = {"stalled", "queued", "checking", "moving"}


def _mix(a, b, k):
    ra, rb = theme._hex_rgb(a), theme._hex_rgb(b)
    return "#%02x%02x%02x" % tuple(int(x + (y - x) * k) for x, y in zip(ra, rb))


def group_of(t):
    """Sort group for 'Active first': 0 running, 1 waiting, 2 paused, 3 problems, 4 finished."""
    k = qbt.classify(t)[0]
    if k in _RUNNING:
        return 0
    if k in _WAITING and not qbt.is_complete(t):
        return 1
    if k == "paused":
        return 2
    if k == "error" or (k == "missing" and (t.get("progress") or 0) < 1):
        return 3
    return 4


def passes(t, show):
    k = qbt.classify(t)[0]
    if show == "Downloading":
        return not qbt.is_complete(t) and k in _RUNNING | _WAITING
    if show == "Seeding":
        return k == "seeding"
    if show == "Completed":
        return qbt.is_complete(t) and k != "error"
    if show == "Paused":
        return k == "paused"
    if show == "Problems":
        return k in ("error", "missing")
    return True


def sort_key(sort):
    if sort == "Recently added":
        return lambda t: -(t.get("added_on") or 0)
    if sort == "Progress ↓":
        return lambda t: -(t.get("progress") or 0)
    if sort == "Name A→Z":
        return lambda t: (t.get("name") or "").lower()
    if sort == "Size ↓":
        return lambda t: -(t.get("size") or 0)
    if sort == "Speed ↓":
        return lambda t: -(t.get("dlspeed") or 0)
    return lambda t: (group_of(t), -(t.get("progress") or 0) if group_of(t) < 4 else -(t.get("completion_on") or 0),
                      (t.get("name") or "").lower())


class DownloadsPage(tk.Frame):
    PW, PH = 160, 240
    TXT_H, BTN_H = 70, 30
    SPEED, GLIDE_MS = 0.4, 40.0

    def __init__(self, parent, library=None, get_cfg=None, open_movie=None, open_settings=None, go_browse=None,
                 on_badge=None, get_folder=None):
        super().__init__(parent, bg=BG)
        self._lib = library
        self._get_folder = get_folder or (lambda: "")                  # the movie folder chosen in Settings
        self._get_cfg = get_cfg or (lambda: {})
        self._open_movie = open_movie
        self._open_settings = open_settings
        self._go_browse = go_browse
        self._on_badge = on_badge or (lambda n: None)

        self._state = "connecting" if qbt.configured() else "off"      # off | connecting | ok | error
        self._err, self._err_kind, self._ver = "", "", ""
        self._rows, self._view = [], []
        self._prev_state = {}                                           # hash -> was complete (for 'finished' notices)
        self._seen_first = False
        self._xfer = {}
        self._hist = deque(maxlen=90)
        self._free = None

        self._cards = {}                                                # hash -> {"disp", "target", ...}
        self._base = {}                                                 # hash -> PIL cover (as downloaded)
        self._cover = {}                                                # hash -> "pending" | "ok" | "none"
        self._var = {}                                                  # (hash, pw) -> (colour PIL, grey PIL)
        self._ph = {}                                                   # hash -> current PhotoImage (kept alive)
        self._items = {}                                                # hash -> canvas ids of the live bits
        self._btn_items = {}
        self._refs, self._hits, self._panel = [], [], []
        self._hover = self._hover_btn = None
        self._busy = set()
        self._pref_val, self._pref_key = None, None                     # cached 'move to library' switch
        self._plans = {}                                                # hash -> intake.Plan (what 'remove' would do)
        self._moving = {}                                               # hash -> {"row", "frac"}: being moved right now
        self._refs_cache = {}
        self._anim_t2 = 0.0
        self._idx = None
        self._notice_job = None
        self._notice = None

        self._q = queue.Queue()
        self._polling = False
        self._client = None
        self._client_sig = None
        self._gen = 0                                                   # bumped when the connection details change
        self._poll_job = None
        self._anim_job = self._layout_job = self._scroll_job = None
        self._target, self._anim_t = 0.0, 0.0
        self._W = self._H = 0
        self._total_h = 0
        self._ex = browse_mod._Pool(3, "dl_cover")
        self._fonts = {}
        self._build()
        self._update_status()
        self.after(25, self._pump)
        self.after(120, self._tick)

    # ================================================================== #
    #  UI                                                                  #
    # ================================================================== #
    def _build(self):
        head = tk.Frame(self, bg=BG, padx=36)
        head.pack(fill="x", pady=(24, 0))
        tk.Label(head, text="Downloads", bg=BG, fg=TEXT, font=theme.font(26, True)).pack(side="left")
        self._dot = tk.Label(head, text="●", bg=BG, fg=FAINT, font=theme.font(9))
        self._dot.pack(side="left", padx=(18, 4), pady=(10, 0))
        self._status = tk.Label(head, text="", bg=BG, fg=FAINT, font=theme.font(10))
        self._status.pack(side="left", pady=(10, 0))
        ref = tk.Label(head, text="↻ Refresh", bg=BG, fg=DIM, cursor="hand2", font=theme.font(10))
        ref.pack(side="right", pady=(10, 0))
        ref.bind("<Button-1>", lambda e: self.refresh())
        ref.bind("<Enter>", lambda e: ref.config(fg=TEXT))
        ref.bind("<Leave>", lambda e: ref.config(fg=DIM))

        ctrl = tk.Frame(self, bg=BG, padx=36, pady=14)
        ctrl.pack(fill="x")
        self._sort_var = tk.StringVar(value=SORTS[0])
        self._show_var = tk.StringVar(value=SHOWS[0])
        self._search_var = tk.StringVar()
        self._pause_all = Pill(ctrl, "Pause all", lambda: self._bulk("pause"), kind="dark", height=36)
        self._pause_all.pack(side="left", padx=(0, 4))
        self._resume_all = Pill(ctrl, "Resume all", lambda: self._bulk("resume"), kind="dark", height=36)
        self._resume_all.pack(side="left", padx=4)
        self._rm_fin = Pill(ctrl, "Remove finished", self._remove_finished, kind="dark", height=36)
        self._rm_fin.pack(side="left", padx=4)

        def lbl(text, padx=(14, 6)):
            tk.Label(ctrl, text=text, bg=BG, fg=DIM, font=theme.font(9)).pack(side="left", padx=padx)
        lbl("Sort", (18, 6))
        ttk.Combobox(ctrl, textvariable=self._sort_var, values=SORTS, state="readonly", width=15).pack(side="left")
        lbl("Show")
        ttk.Combobox(ctrl, textvariable=self._show_var, values=SHOWS, state="readonly", width=12).pack(side="left")
        self._search_pe = PillEntry(ctrl, textvariable=self._search_var, width=16, height=36)
        self._search_pe.pack(side="right", padx=(10, 0))
        tk.Label(ctrl, text="Search", bg=BG, fg=DIM, font=theme.font(9)).pack(side="right", padx=(14, 6))
        for v in (self._sort_var, self._show_var):
            v.trace_add("write", lambda *_: self._refilter())
        self._search_var.trace_add("write", lambda *_: self._refilter())

        self._strip = tk.Canvas(self, bg=BG, height=74, highlightthickness=0, bd=0)
        self._strip.pack(fill="x", padx=0)
        self._strip.bind("<Configure>", lambda e: self._draw_strip())

        cf = tk.Frame(self, bg=BG)
        cf.pack(fill="both", expand=True)
        self._sb = ttk.Scrollbar(cf, orient="vertical")
        self.cv = tk.Canvas(cf, bg=BG, highlightthickness=0, bd=0, yscrollcommand=self._on_yscroll)
        self._sb.config(command=self.cv.yview)
        self._sb.pack(side="right", fill="y")
        self.cv.pack(side="left", fill="both", expand=True)
        self.cv.bind("<Configure>", self._on_configure)
        self.cv.bind("<Motion>", self._motion)
        self.cv.bind("<Leave>", lambda e: self._set_hover(None, None))
        self.cv.bind("<Button-1>", self._click)
        for seq in ("<Button-3>", "<Button-2>"):
            self.cv.bind(seq, self._rclick)
        self.bind("<Map>", lambda e: self.after(60, self.refresh_if_visible))
        self._install_wheel()
        self._fill_buttons()

    def _font(self, size, bold=False):
        k = (size, bold)
        if k not in self._fonts:
            self._fonts[k] = tkfont.Font(font=theme.font(size, bold))
        return self._fonts[k]

    # ================================================================== #
    #  Talking to qBittorrent (worker threads; the UI only reads the queue)#
    # ================================================================== #
    def _on_screen(self):
        try:
            return bool(self.winfo_viewable()) and self.winfo_x() > -1000
        except tk.TclError:
            return False

    def settings_changed(self):
        """Settings were saved: forget the old connection and look again."""
        self._client = self._client_sig = None
        self._gen += 1                                                  # answers still on their way are out of date
        self._err = ""
        self._notice = None
        self._state = "connecting" if qbt.configured() else "off"
        self._rows, self._view = [], []
        self._cards.clear()
        self._hist.clear()
        self._on_badge(0)
        self._queue_layout()
        self._poll_now()

    def refresh(self):
        self._poll_now()

    def refresh_if_visible(self):
        if self._on_screen():
            self._poll_now()

    def _poll_now(self):
        if self._poll_job:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None
        self._tick()

    def _tick(self):
        self._poll_job = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        s = qbt.load_settings()
        if not qbt.configured(s):
            if self._state != "off":
                self._state = "off"
                self._rows, self._view = [], []
                self._on_badge(0)
                self._queue_layout()
                self._update_status()
            self._poll_job = self.after(3000, self._tick)
            return
        if self._state == "off":
            self._state = "connecting"
            self._queue_layout()
        if not self._polling:
            self._polling = True
            sig = (qbt.normalize_url(s["url"]), s.get("user"), s.get("password"))
            if sig != self._client_sig or self._client is None:
                self._client, self._client_sig, self._ver = qbt.Client.from_settings(s, timeout=6), sig, ""
            threading.Thread(target=self._poll_worker, args=(self._client, not self._ver, self._gen,
                                                             (self._get_folder() or "").strip()),
                             daemon=True).start()
        vis = self._on_screen()
        delay = (1500 if vis else 10000) if self._state == "ok" else (5000 if vis else 30000)
        self._poll_job = self.after(delay, self._tick)

    @staticmethod
    def content_path(t):
        cp = (t.get("content_path") or "").strip()
        if cp:
            return cp
        sp, nm = (t.get("save_path") or "").strip(), (t.get("name") or "").strip()
        return os.path.join(sp, nm) if sp and nm else ""

    def _poll_worker(self, client, want_version, gen, folder):
        try:
            ver = client.version() if want_version else None
            ts = client.torrents()
            try:
                xf = client.transfer()
            except qbt.QbtError:
                xf = {}
            plans = {}                                            # (a few stat calls each - never on the UI thread)
            for t in ts:
                if qbt.can_remove_old(t):
                    try:
                        plans[t["hash"]] = intake.plan(self.content_path(t), folder, t.get("save_path") or "")
                    except Exception:                             # noqa: BLE001
                        pass
            self._q.put(("data", ts, xf, ver, plans, gen))
        except qbt.QbtError as e:
            self._q.put(("err", str(e), e.kind, gen))
        except Exception as e:                                    # noqa: BLE001 - the page must never crash
            self._q.put(("err", f"{e.__class__.__name__}: {e}", "api", gen))
        finally:
            self._polling = False

    def _act(self, label, fn, hashes, ok_msg, after=None):
        """Run one qBittorrent action in the background; the result comes back through the queue."""
        self._busy.update(hashes)
        self._queue_render()

        def work():
            try:
                fn()
                self._q.put(("act", True, ok_msg, list(hashes), label))
            except qbt.QbtError as e:
                self._q.put(("act", False, str(e), list(hashes), label))
            except Exception as e:                                # noqa: BLE001
                self._q.put(("act", False, f"{e.__class__.__name__}: {e}", list(hashes), label))
        threading.Thread(target=work, daemon=True).start()

    # ================================================================== #
    #  Messages from the workers                                          #
    # ================================================================== #
    def _pump(self):
        dirty = False
        try:
            for _ in range(12):
                msg = self._q.get_nowait()
                kind = msg[0]
                if kind in ("data", "err") and msg[-1] != self._gen:
                    self.after(120, self._poll_now)                # asked before the settings changed: ignore it,
                    continue                                       # and ask again with the new details
                if kind == "data":
                    self._on_data(msg[1], msg[2], msg[3], msg[4])
                    dirty = True
                elif kind == "err":
                    self._on_err(msg[1], msg[2])
                    dirty = True
                elif kind == "cover":
                    self._on_cover(msg[1], msg[2])
                    dirty = True
                elif kind == "act":
                    self._on_act(*msg[1:])
                    dirty = True
                elif kind == "prog":
                    g = self._moving.get(msg[1])
                    if g is not None:
                        g["frac"] = msg[2]
                        dirty = True
        except queue.Empty:
            pass
        if dirty:
            self._queue_render()
        try:
            self.after(25, self._pump)
        except tk.TclError:
            pass

    def _on_data(self, ts, xf, ver, plans=None):
        if ver:
            self._ver = ver
        if plans is not None:
            self._plans = plans
        first = self._state != "ok"
        self._state, self._err = "ok", ""
        self._xfer = xf or {}
        self._rows = ts
        self._hist.append(float(self._xfer.get("dl_info_speed") or sum(t.get("dlspeed") or 0 for t in ts)))
        names = {}
        for t in ts:
            h = t["hash"]
            done = qbt.is_complete(t)
            if self._seen_first and h in self._prev_state and not self._prev_state[h] and done:
                names[h] = self._title_of(t)
            self._prev_state[h] = done
            c = self._cards.setdefault(h, {"disp": float(t.get("progress") or 0), "target": 0.0})
            c["target"] = float(t.get("progress") or 0)
            if h not in self._cover:
                self._cover[h] = "pending"
                self._submit_cover(h, t)
        for h in [h for h in self._cards if h not in {t["hash"] for t in ts} and h not in self._moving]:
            self._cards.pop(h, None)
            self._prev_state.pop(h, None)
            self._busy.discard(h)
        self._seen_first = True
        if names:
            self._set_notice("✓ Finished downloading: " + ", ".join(sorted(names.values())[:3]), theme.GOOD, 9)
        self._on_badge(sum(1 for t in ts if qbt.classify(t)[0] in _RUNNING | _WAITING and not qbt.is_complete(t)))
        self._free = self._free_space(ts)
        self._refilter(render=False)
        if first:
            self._queue_layout()
        self._update_status()
        self._fill_buttons()
        self._draw_strip()
        self._start_anim()

    def _on_err(self, msg, kind):
        self._err, self._err_kind = msg, kind
        self._notice = None                                    # a problem outranks an old 'Paused.' message
        if self._state != "ok" or kind in ("auth", "banned"):
            self._state = "error"
            self._rows, self._view = [], []
            self._on_badge(0)
            self._queue_layout()
        self._update_status()
        self._fill_buttons()
        self._draw_strip()

    def _on_act(self, ok, msg, hashes, label, extra=None):
        self._busy.difference_update(hashes)
        extra = extra or {}
        if label == "remove":
            for h in hashes:
                self._moving.pop(h, None)
            gone = set(extra.get("removed", hashes if ok else []))
            if gone:
                self._rows = [t for t in self._rows if t["hash"] not in gone]
                for h in gone:
                    self._cards.pop(h, None)
            self._refilter(render=False)
            self._queue_layout()
            if extra.get("moved"):                                 # new films in the movie folder: show them
                try:
                    self._lib.scan(silent=True)
                except Exception:                                  # noqa: BLE001
                    pass
        if ok:
            self._set_notice(msg, theme.GOOD, 8)
            self._poll_now()
        else:
            self._set_notice("⚠ " + msg, theme.WARN, 10)
            if label == "remove":
                self._poll_now()
        if extra.get("detail"):
            messagebox.showwarning("Downloads", extra["detail"], parent=self.winfo_toplevel())
        self._fill_buttons()

    # ================================================================== #
    #  Posters                                                             #
    # ================================================================== #
    def _title_of(self, t):
        m = qbt.meta_get(t.get("hash"))
        if m and m.get("title"):
            return m["title"]
        return qbt.parse_name(t.get("name"))[0]

    def _year_of(self, t):
        m = qbt.meta_get(t.get("hash")) or {}
        return str(m.get("year") or qbt.parse_name(t.get("name"))[1] or "")

    @staticmethod
    def _cover_dir():
        """Where finished posters are kept (this computer, not the movie drive); None if it can't be made."""
        d = paths.LOCAL / "download_posters"
        try:
            d.mkdir(parents=True, exist_ok=True)
            return d
        except OSError:
            return None

    def _submit_cover(self, h, t):
        """Hand a worker everything it needs (read on the UI thread, so the worker never touches Tk or the library)."""
        try:
            cfg = self._get_cfg() or {}
        except Exception:                                         # noqa: BLE001
            cfg = {}
        title, year = self._title_of(t), self._year_of(t)
        owned = self._library_movie(title, year) if qbt.is_complete(t) else None
        poster = str(owned.get("poster") or "") if owned else ""
        self._ex.submit(self._cover_worker, h, title, year, poster,
                        (cfg.get("tmdb_api_key") or "").strip(),
                        (cfg.get("yts_api_url") or "").strip() or browse_mod.DEFAULT_API)

    def _cover_worker(self, h, title, year, owned_poster, tmdb_key, yts_base):
        """Find a poster for one download (worker thread): what Foyer saved when it sent it, the library's own
        poster, else TMDB / YTS by title.  Remember the answer so the next start shows it at once."""
        pil = None
        try:
            meta = qbt.meta_get(h) or {}
            url = meta.get("cover")
            if owned_poster and Path(owned_poster).is_file():
                pil = Image.open(owned_poster).convert("RGB")
            else:
                if not url:
                    url = qbt.cover_for(title, year, tmdb_key, yts_base)
                    if url:
                        qbt.meta_put(h, title=title, year=year, cover=url)
                if url:
                    d = self._cover_dir()
                    f = (d / (hashlib.sha1(url.encode()).hexdigest() + ".jpg")) if d else None
                    if f is not None and f.is_file():
                        pil = Image.open(f).convert("RGB")
                    else:
                        r = requests.get(url, timeout=12, headers={"User-Agent": "MovieOrganizer/1.0"})
                        r.raise_for_status()
                        pil = Image.open(io.BytesIO(r.content)).convert("RGB")
                        if f is not None:
                            try:
                                pil.save(f, "JPEG", quality=88)
                            except OSError:
                                pass                               # not cached - the poster still shows
        except Exception:                                         # noqa: BLE001 - no poster is fine
            pil = None
        self._q.put(("cover", h, pil))

    def _on_cover(self, h, pil):
        if pil is None:
            self._cover[h] = "none"
        else:
            self._cover[h] = "ok"
            self._base[h] = pil
        for k in [k for k in self._var if k[0] == h]:
            self._var.pop(k, None)

    def _variants(self, h):
        """(colour, greyed) pictures of this download's poster at the current size - built once per size."""
        key = (h, self.PW)
        v = self._var.get(key)
        if v is None:
            pw, ph = self.PW, self.PH
            base = self._base.get(h)
            if base is not None:
                im = ImageOps.fit(base, (pw, ph), Image.LANCZOS)
                col = im
                grey = ytssheet.greyed(im, theme.BG_RGB, 0.55)
            else:                                                 # no poster: a brand-tinted card that fills up
                top, bot = _mix(BG, BRAND, 0.55), _mix(BG, BRAND, 0.18)
                col = Image.new("RGB", (pw, ph))
                d = ImageDraw.Draw(col)
                rt, rb = theme._hex_rgb(top), theme._hex_rgb(bot)
                for y in range(ph):
                    f = y / max(1, ph - 1)
                    d.line([(0, y), (pw, y)], fill=tuple(int(a + (b - a) * f) for a, b in zip(rt, rb)))
                grey = Image.new("RGB", (pw, ph), theme.TILE_RGB)
            v = (browse_mod._add_edge(theme.round_corners(col, RADIUS, theme.BG), RADIUS),
                 browse_mod._add_edge(theme.round_corners(grey, RADIUS, theme.BG), RADIUS))
            self._var[key] = v
        return v

    def _composite(self, h, frac):
        col, grey = self._variants(h)
        pw, ph = self.PW, self.PH
        x = int(round(pw * max(0.0, min(1.0, frac))))
        if x <= 0:
            return grey
        if x >= pw:
            return col
        out = grey.copy()
        out.paste(col.crop((0, 0, x, ph)), (0, 0))
        d = ImageDraw.Draw(out)                                   # the leading edge of the colour
        d.line([(x, 5), (x, ph - 6)], fill=(255, 255, 255), width=1)
        if x + 1 < pw:
            d.line([(x + 1, 5), (x + 1, ph - 6)], fill=(200, 200, 200), width=1)
        return out

    # -- is it already in the library? ----------------------------------------------------------
    def source_changed(self):
        self._idx = None
        self._queue_render()

    def _library_movie(self, title, year):
        if not self._lib:
            return None
        if self._idx is None:
            idx = {}
            for m in list(getattr(self._lib, "_movies", []) or []):
                for k in browse_mod.BrowsePage._title_keys(m.get("title")):
                    idx.setdefault(k, []).append(m)
            self._idx = idx
        for k in browse_mod.BrowsePage._title_keys(title):
            for m in self._idx.get(k, ()):
                try:
                    if not year or not m.get("year") or abs(int(year) - int(m["year"])) <= 1:
                        return m
                except (TypeError, ValueError):
                    return m
        return None

    def _free_space(self, ts):
        """Free space where qBittorrent saves - only when that folder is visible from this computer."""
        for t in ts:
            p = t.get("save_path")
            try:
                if p and Path(p).exists():
                    return shutil.disk_usage(p).free, Path(p).anchor or p
            except OSError:
                pass
        return None

    # ================================================================== #
    #  What's shown                                                        #
    # ================================================================== #
    def _refilter(self, render=True):
        q = self._search_var.get().strip().lower()
        show = self._show_var.get()
        have = {t["hash"] for t in self._rows}
        pool = list(self._rows) + [g["row"] for h, g in self._moving.items() if h not in have]
        rows = [t for t in pool if passes(t, show) and (not q or q in (t.get("name") or "").lower()
                                                        or q in self._title_of(t).lower())]
        rows.sort(key=sort_key(self._sort_var.get()))
        self._view = rows
        if render:
            self._queue_layout()
            self._fill_buttons()

    def _fill_buttons(self):
        ok = self._state == "ok"
        n_fin = sum(1 for t in self._view if qbt.can_remove_old(t))
        self._pause_all.configure(state="normal" if ok and self._rows else "disabled")
        self._resume_all.configure(state="normal" if ok and self._rows else "disabled")
        self._rm_fin.configure(text=f"Remove finished ({n_fin})" if n_fin else "Remove finished",
                               state="normal" if n_fin else "disabled")

    def _set_notice(self, text, color, secs):
        self._notice = (text, color)
        if self._notice_job:
            try:
                self.after_cancel(self._notice_job)
            except tk.TclError:
                pass
        self._notice_job = self.after(int(secs * 1000), self._clear_notice)
        self._update_status()

    def _clear_notice(self):
        self._notice_job = None
        self._notice = None
        self._update_status()

    def _update_status(self):
        if self._notice:
            self._dot.config(fg=self._notice[1])
            self._status.config(text=self._notice[0], fg=self._notice[1])
            return
        if self._state == "ok":
            n = len(self._rows)
            run = sum(1 for t in self._rows if qbt.classify(t)[0] in _RUNNING)
            self._dot.config(fg=theme.GOOD)
            self._status.config(text=(f"qBittorrent {self._ver.lstrip('v')}  ·  " if self._ver else "")
                                + (f"{run} downloading, {n} total" if n else "nothing in qBittorrent"), fg=FAINT)
        elif self._state == "connecting":
            self._dot.config(fg=theme.WARN)
            self._status.config(text="Connecting to qBittorrent…", fg=FAINT)
        elif self._state == "error":
            self._dot.config(fg=BAD)
            self._status.config(text="Not connected", fg=FAINT)
        else:
            self._dot.config(fg=FAINT)
            self._status.config(text="qBittorrent isn't set up yet", fg=FAINT)

    # -- the speed strip ------------------------------------------------------------------------
    def _draw_strip(self):
        cv = self._strip
        W = cv.winfo_width()
        cv.delete("all")
        if W < 200:
            return
        if self._state != "ok":
            return
        dl = float(self._xfer.get("dl_info_speed") or sum(t.get("dlspeed") or 0 for t in self._rows))
        up = float(self._xfer.get("up_info_speed") or sum(t.get("upspeed") or 0 for t in self._rows))
        x = PADX
        for label, val, col in (("DOWNLOAD", dl, theme.GOOD if dl else DIM), ("UPLOAD", up, TEXT if up else DIM)):
            cv.create_text(x, 12, text=label, fill=FAINT, font=theme.font(8, True), anchor="w")
            cv.create_text(x, 40, text=qbt.fmt_speed(val) if val else "0 B/s", fill=col,
                           font=theme.font(18, True), anchor="w")
            x += 190
        cnt = {}
        for t in self._rows:
            k = qbt.classify(t)[0]
            k = "downloading" if k in _RUNNING else "waiting" if (k in _WAITING and not qbt.is_complete(t)) else k
            cnt[k] = cnt.get(k, 0) + 1
        bits = [f"{cnt[k]} {lab}" for k, lab in (("downloading", "downloading"), ("waiting", "waiting"),
                                                 ("paused", "paused"), ("seeding", "seeding"), ("done", "complete"),
                                                 ("missing", "with missing files"), ("error", "with errors")) if cnt.get(k)]
        cv.create_text(x, 12, text="TORRENTS", fill=FAINT, font=theme.font(8, True), anchor="w")
        cv.create_text(x, 40, text="  ·  ".join(bits) or "none", fill=TEXT, font=theme.font(10), anchor="w",
                       width=max(120, W - x - 300))
        # sparkline of the download speed (the last couple of minutes)
        sw, sh, sx, sy = 220, 40, W - 36 - 220, 18
        if len(self._hist) >= 2:
            hi = max(max(self._hist), 1.0)
            pts = [(sx + sw * i / (len(self._hist) - 1), sy + sh - (v / hi) * (sh - 4) - 2)
                   for i, v in enumerate(self._hist)]
            area = [(sx, sy + sh)] + pts + [(sx + sw, sy + sh)]
            cv.create_polygon([c for p in area for c in p], fill=_mix(BG, BRAND, 0.28), outline="")
            cv.create_line([c for p in pts for c in p], fill=BRAND, width=2, smooth=True)
        else:
            cv.create_line(sx, sy + sh - 2, sx + sw, sy + sh - 2, fill=theme.BORDER2)
        if self._free:
            cv.create_text(W - 36, 66, text=f"{qbt.fmt_size(self._free[0])} free on {self._free[1]}", fill=FAINT,
                           font=theme.font(8), anchor="e")
        cv.create_line(PADX, 73, W - 36, 73, fill=theme.BORDER)

    # ================================================================== #
    #  Layout + drawing the cards                                          #
    # ================================================================== #
    @property
    def ROW_H(self):
        return self.PH + self.TXT_H + self.BTN_H + 34

    def _on_configure(self, e):
        if (e.width, e.height) != (self._W, self._H):
            self._queue_layout()

    def _queue_layout(self):
        if self._layout_job is None:
            try:
                self._layout_job = self.after(20, self._layout)
            except tk.TclError:
                pass

    def _queue_render(self):
        self._queue_layout()

    def _on_yscroll(self, first, last):
        self._sb.set(first, last)
        if self._state == "ok" and self._view:
            self._queue_layout()

    def _layout(self):
        self._layout_job = None
        cv = self.cv
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 200 or H < 100:
            return
        self._W, self._H = W, H
        cols = max(1, (W - 2 * PADX + GAP) // (self.PW + GAP))
        self._cols = cols
        rows = -(-len(self._view) // cols) if self._view else 0
        self._total_h = rows * self.ROW_H + 24
        cv.configure(scrollregion=(0, 0, W, max(self._total_h, H)))
        self._render()

    def _render(self):
        cv = self.cv
        for w in self._panel:
            try:
                w.destroy()
            except tk.TclError:
                pass
        self._panel = []
        cv.delete("all")
        self._hits, self._refs, self._items, self._btn_items = [], [], {}, {}
        W, H = self._W, self._H
        if self._state != "ok":
            self._draw_panel()
            return
        if not self._view:
            self._draw_empty()
            return
        top = cv.canvasy(0)
        cols, rh = self._cols, self.ROW_H
        r0 = max(0, int(top // rh) - 1)
        r1 = min(-(-len(self._view) // cols), int((top + H) // rh) + 2)
        for r in range(r0, r1):
            for c in range(cols):
                i = r * cols + c
                if i >= len(self._view):
                    break
                self._draw_card(self._view[i], PADX + c * (self.PW + GAP), 12 + r * rh)
        self._set_hover(self._hover, self._hover_btn, force=True)

    # -- one card ---------------------------------------------------------------------------------
    def _chip(self, x, y, text, fg, fill, anchor="nw"):
        cv = self.cv
        f = self._font(8, True)
        w = f.measure(text) + 16
        ph = theme.rr_photo(w, 18, 9, fill)
        self._refs.append(ph)
        x0 = x - w if anchor == "ne" else x
        cv.create_image(x0, y, anchor="nw", image=ph)
        cv.create_text(x0 + w // 2, y + 9, text=text, fill=fg, font=theme.font(8, True))
        return w

    def _lines(self, text, font, width, n):
        words, out, cur = text.split(), [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if font.measure(t) <= width:
                cur = t
                continue
            if cur:
                out.append(cur)
            cur = w
            while font.measure(cur) > width and len(cur) > 1:
                k = len(cur)
                while k > 1 and font.measure(cur[:k]) > width:
                    k -= 1
                out.append(cur[:k])
                cur = cur[k:]
        out.append(cur)
        out = [o for o in out if o]
        if len(out) > n:
            last = " ".join(out[n - 1:])
            while font.measure(last + "…") > width and len(last) > 1:
                last = last[:-1]
            out = out[:n - 1] + [last.rstrip() + "…"]
        return out

    def _draw_card(self, t, x, y):
        cv, PW, PH = self.cv, self.PW, self.PH
        h = t["hash"]
        kind, label = qbt.classify(t)
        mv = self._moving.get(h)
        if mv is not None:
            kind, label = "moving", "Moving…"
        done = qbt.is_complete(t) and kind not in ("error",)
        card = self._cards.setdefault(h, {"disp": float(t.get("progress") or 0), "target": float(t.get("progress") or 0)})
        frac = 1.0 if done else card["disp"]
        ph = ImageTk.PhotoImage(self._composite(h, frac))
        self._ph[h] = ph
        poster = cv.create_image(x, y, anchor="nw", image=ph)
        items = {"poster": poster, "x": x, "y": y}
        title = self._title_of(t)
        year = self._year_of(t)
        self._hits.append((x, y, x + PW, y + 12 + PH + self.TXT_H + self.BTN_H, "card", h))
        self._hits.append((x, y, x + PW, y + PH, "poster", h))

        # placeholder title (no poster yet / none found)
        if self._cover.get(h) != "ok":
            cv.create_text(x + PW // 2, y + PH // 2 - 30, text=title, fill=TEXT if frac > .5 else FAINT,
                           font=theme.font(10, True), width=PW - 28, justify="center", anchor="s")

        # state chip (top right), "in library" tag (top left)
        chip = {"downloading": (f"↓ {qbt.fmt_speed(t.get('dlspeed') or 0)}", "#ffffff", _mix(BG, BRAND, 0.85)),
                "meta": ("Getting info", "#141414", "#f5c518"),
                "stalled": ("Stalled", "#141414", "#f5a524"),
                "queued": ("Queued", "#ffffff", "#555555"),
                "paused": ("Paused", "#ffffff", "#555555"),
                "checking": ("Checking…", "#ffffff", "#555555"),
                "moving": ("Moving…", "#ffffff", "#555555"),
                "seeding": ("Seeding", "#ffffff", "#2e9d57"),
                "done": ("✓ Complete", "#ffffff", "#2e9d57"),
                "missing": ("Files missing", "#ffffff", "#b3541e"),
                "error": ("Error", "#ffffff", BAD)}.get(kind, (label, "#fff", "#555555"))
        self._chip(x + PW - 6, y + 6, chip[0], chip[1], chip[2], anchor="ne")
        owned = self._library_movie(title, year) if done else None
        if owned:
            self._chip(x + 6, y + 6, "✓ In library", theme.GOOD, (16, 16, 16, 225))
        items["owned"] = owned

        # percentage capsule in the middle while it is still coming
        if not done:
            cap = theme.rr_photo(84, 38, 19, (12, 12, 12, 200))
            self._refs.append(cap)
            cv.create_image(x + PW // 2, y + PH // 2, image=cap)
            items["pct"] = cv.create_text(x + PW // 2, y + PH // 2,
                                          text=f"{int(round(frac * 100))}%", fill="white", font=theme.font(17, True))
            items["bar_y"] = y + PH // 2

        # text under the poster
        ty = y + PH + 8
        tl = self._lines(title + (f" ({year})" if year else ""), self._font(10, True), PW - 2, 2)
        for i, ln in enumerate(tl):
            cv.create_text(x + 1, ty + i * 16, text=ln, fill=TEXT, font=theme.font(10, True), anchor="nw")
        sub = "  ·  ".join(b for b in (qbt.parse_name(t.get("name"))[2] or "", qbt.fmt_size(t.get("size"))) if b)
        cv.create_text(x + 1, ty + 36, text=sub, fill=FAINT, font=theme.font(9), anchor="nw")
        s_txt, s_col = self._status_text(t, kind, frac)
        if mv is not None:
            s_txt, s_col = (f"Moving to library  {int(mv['frac'] * 100)}%" if mv["frac"] > 0 else "Moving to your library…"), theme.GOOD
        cv.create_text(x + 1, ty + 53, text=self._fit(s_txt, self._font(9, True), PW - 2), fill=s_col,
                       font=theme.font(9, True), anchor="nw")

        # buttons
        by = y + PH + self.TXT_H + 8
        main, mkind = self._main_action(t, kind)
        if mv is not None:
            main, mkind = "Moving…", "pause"
        bw = PW - 36
        busy = h in self._busy or mv is not None
        if main:
            norm, hov = self._pill_imgs(bw, self.BTN_H, mkind, busy)
            it = cv.create_image(x, by, anchor="nw", image=norm)
            tcol = theme.PLAY_FG if mkind == "remove" else TEXT
            cv.create_text(x + bw // 2, by + self.BTN_H // 2, text="…" if busy else main, fill=tcol,
                           font=theme.font(9, True))
            self._btn_items[(h, "main")] = (it, norm, hov)
            if not busy:
                self._hits.append((x, by, x + bw, by + self.BTN_H, "main", h))
        mn, mh = self._round_imgs(self.BTN_H)
        mx = x + PW - self.BTN_H
        it = cv.create_image(mx, by, anchor="nw", image=mn)
        for dx in (-5, 0, 5):
            cv.create_oval(mx + self.BTN_H // 2 + dx - 1.5, by + self.BTN_H // 2 - 1.5,
                           mx + self.BTN_H // 2 + dx + 1.5, by + self.BTN_H // 2 + 1.5, fill=TEXT, outline="")
        self._btn_items[(h, "more")] = (it, mn, mh)
        self._hits.append((mx, by, mx + self.BTN_H, by + self.BTN_H, "more", h))
        if mkind == "remove" and not busy:
            cv.create_text(x + 1, by + self.BTN_H + 6, text=self._remove_caption(h), fill=FAINT,
                           font=theme.font(8), anchor="nw")
        self._items[h] = items

    def _wants_move(self):
        """The Settings switch.  Read again only when qbittorrent.json has changed (cards ask on every redraw)."""
        try:
            st = os.stat(str(qbt.settings_file()))
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if self._pref_val is None or key != self._pref_key:
            self._pref_val = bool(qbt.load_settings().get("move_to_library", True))
            self._pref_key = key
        return self._pref_val

    def _remove_caption(self, h):
        """The small line under 'Remove old torrent': says what the button will do with the FILE."""
        pl = self._plans.get(h)
        if pl is not None and pl.kind == "move" and self._wants_move():
            return "Moves it to your library"
        if pl is not None and pl.kind == "inside":
            return "Already in your library"
        return "Keeps your file"

    @staticmethod
    def _fit(text, font, width):
        if font.measure(text) <= width:
            return text
        while len(text) > 1 and font.measure(text + "…") > width:
            text = text[:-1]
        return text.rstrip(" ·") + "…"

    def _status_text(self, t, kind, frac):
        if kind == "downloading":
            eta = qbt.fmt_eta(t.get("eta"), t.get("dlspeed"))               # (the speed is on the poster's chip)
            return ("Downloading" + (f" · {eta} left" if eta and eta != "…" else ""), theme.GOOD)
        if kind == "meta":
            return "Fetching the file list…", theme.WARN
        if kind == "stalled":
            return f"Stalled · {int(t.get('num_seeds') or 0)} seeds", theme.WARN
        if kind == "queued":
            return "Waiting in the queue", DIM
        if kind == "paused":
            return f"Paused at {int(round(frac * 100))}%", DIM
        if kind == "checking":
            return "Checking the files…", DIM
        if kind == "moving":
            return "Moving to its folder…", DIM
        if kind == "seeding":
            return f"Seeding · ratio {float(t.get('ratio') or 0):.2f}", theme.GOOD
        if kind == "done":
            return "Complete · not seeding", theme.GOOD
        if kind == "missing":
            return "Files missing · moved or renamed", theme.WARN
        return "qBittorrent error", BAD

    @staticmethod
    def _main_action(t, kind):
        if qbt.can_remove_old(t):
            return "Remove old torrent", "remove"
        if kind in ("paused",):
            return "Resume", "resume"
        if kind in ("downloading", "meta", "stalled", "queued"):
            return "Pause", "pause"
        if kind == "error":
            return "Re-check files", "recheck"
        return None, ""

    def _pill_imgs(self, w, h, mkind, busy):
        key = ("pill", w, h, mkind)
        if key not in self._refs_cache:
            if mkind == "remove":
                n, o = theme.rr_photo(w, h, h // 2, theme.PLAY_BG), theme.rr_photo(w, h, h // 2, theme.PLAY_HOV)
            else:
                n = theme.rr_photo(w, h, h // 2, theme.TILE, "#7a7a7a", 1)
                o = theme.rr_photo(w, h, h // 2, "#3d3d3d", "#ffffff", 1)
            self._refs_cache[key] = (n, o)
        return self._refs_cache[key]

    def _round_imgs(self, d):
        key = ("round", d)
        if key not in self._refs_cache:
            self._refs_cache[key] = (theme.rr_photo(d, d, d // 2, theme.TILE, "#7a7a7a", 1),
                                     theme.rr_photo(d, d, d // 2, "#3d3d3d", "#ffffff", 1))
        return self._refs_cache[key]

    # -- panels when there is nothing to list ---------------------------------------------------
    def _panel_button(self, x, y, text, cmd, kind="primary", width=190):
        b = Pill(self.cv, text, cmd, kind=kind, height=40, width=width, bg=BG)
        self.cv.create_window(x, y, window=b, anchor="n")
        self._panel.append(b)
        return b

    def _draw_panel(self):
        cv, W = self.cv, self._W
        cx = W // 2
        y = 70
        wrap = min(580, W - 80)
        if HAS_PIL:
            ico = ImageTk.PhotoImage(theme._icon_image("download", TEXT, 44, 1.5))
            self._refs.append(ico)
            cv.create_image(cx, y, image=ico)

        def block(top, text, fill, size, bold=False, justify="center", width=wrap):
            it = cv.create_text(cx, top, text=text, fill=fill, font=theme.font(size, bold), width=width,
                                justify=justify, anchor="n")
            return cv.bbox(it)[3]

        if self._state == "off":
            end = block(y + 36, "Connect qBittorrent", TEXT, 20, True)
            end = block(end + 14, "See everything you're downloading as film posters that fill with colour as they "
                                  "arrive. Pause or resume from here, and when a film is done, take the old torrent "
                                  "out of qBittorrent (the file stays) so it stops seeding.", DIM, 10)
            it = cv.create_text(cx, end + 26, anchor="n", justify="left", fill=TEXT, font=theme.font(10), width=min(700, W - 80),
                                text="1   In qBittorrent: Tools ▸ Options ▸ Web UI ▸ tick  “Web User Interface (Remote control)”\n"
                                     "2   Note the address (normally  http://localhost:8080)  and the user name / password\n"
                                     "3   Put them in Foyer:  Settings ▸ Downloads  ▸ Test connection")
            self._panel_button(cx, cv.bbox(it)[3] + 28, "Set up in Settings",
                               lambda: self._open_settings and self._open_settings())
        elif self._state == "connecting":
            block(y + 36, "Connecting to qBittorrent…", DIM, 14)
        else:
            end = block(y + 36, "Can't talk to qBittorrent", TEXT, 20, True)
            end = block(end + 12, self._err or "No answer.", DIM, 10)
            self._panel_button(cx - 105, end + 28, "Try again", self.refresh, kind="primary", width=190)
            self._panel_button(cx + 105, end + 28, "Settings",
                               lambda: self._open_settings and self._open_settings(), kind="dark", width=190)

    def _draw_empty(self):
        cv, W = self.cv, self._W
        cx = W // 2
        if not self._rows:
            it = cv.create_text(cx, 80, text="Nothing downloading", fill=TEXT, font=theme.font(18, True), anchor="n")
            end = cv.bbox(it)[3]
            it = cv.create_text(cx, end + 12, width=min(520, W - 80), justify="center", fill=DIM, font=theme.font(10),
                                anchor="n", text="Open a film in Browse and press Download: it lands here, and its "
                                                 "poster fills with colour as it arrives.")
            if self._go_browse:
                self._panel_button(cx, cv.bbox(it)[3] + 26, "Browse films", self._go_browse, kind="primary", width=170)
        else:
            cv.create_text(cx, 90, text="No downloads match this view", fill=DIM, font=theme.font(13))

    # ================================================================== #
    #  The fill animation                                                  #
    # ================================================================== #
    def _start_anim(self):
        if self._anim_job is None and any(abs(c["disp"] - c["target"]) > 0.0004 for c in self._cards.values()):
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(30, self._anim_step)

    def _anim_step(self):
        self._anim_job = None
        now = time.perf_counter()
        dt = min(0.1, now - self._anim_t)
        self._anim_t = now
        busy = False
        k = 1 - math.exp(-dt / 0.45)                              # glide: ~0.5 s to settle
        for h, c in self._cards.items():
            d = c["target"] - c["disp"]
            if abs(d) <= 0.0004:
                c["disp"] = c["target"]
                continue
            c["disp"] += d * k if abs(d) > 0.003 else d
            busy = True
            it = self._items.get(h)
            if it and self._on_screen():
                try:
                    ph = ImageTk.PhotoImage(self._composite(h, c["disp"]))
                    self._ph[h] = ph
                    self.cv.itemconfigure(it["poster"], image=ph)
                    if "pct" in it:
                        self.cv.itemconfigure(it["pct"], text=f"{int(round(c['disp'] * 100))}%")
                except tk.TclError:
                    pass
        if busy:
            self._anim_job = self.after(33, self._anim_step)

    # ================================================================== #
    #  Pointer                                                             #
    # ================================================================== #
    def _hit(self, x, y):
        cy = self.cv.canvasy(y)
        best = None
        for x0, y0, x1, y1, kind, h in self._hits:
            if x0 <= x <= x1 and y0 <= cy <= y1:
                if kind in ("main", "more"):
                    return kind, h
                if kind == "poster":
                    best = ("poster", h)
                elif kind == "card" and best is None:
                    best = ("card", h)
        return best if best else (None, None)

    def _motion(self, e):
        kind, h = self._hit(e.x, e.y)
        self._set_hover(h if kind else None, kind if kind in ("main", "more") else None)
        self.cv.config(cursor="hand2" if kind in ("main", "more") or (kind == "poster") else "")

    def _set_hover(self, h, btn, force=False):
        cv = self.cv
        if not force and (h, btn) == (self._hover, self._hover_btn):
            return
        prev_btn = (self._hover, self._hover_btn)
        self._hover, self._hover_btn = h, btn
        pb = self._btn_items.get((prev_btn[0], prev_btn[1]))
        if pb and prev_btn != (h, btn):
            cv.itemconfigure(pb[0], image=pb[1])
        if btn and (h, btn) in self._btn_items:
            it = self._btn_items[(h, btn)]
            cv.itemconfigure(it[0], image=it[2])
        cv.delete("hov")
        if h and h in self._items:
            it = self._items[h]
            ring = theme.rr_photo(self.PW, self.PH, RADIUS, (0, 0, 0, 0), "#ffffff", 2)
            self._refs.append(ring)
            cv.create_image(it["x"], it["y"], anchor="nw", image=ring, tags="hov")

    def _click(self, e):
        kind, h = self._hit(e.x, e.y)
        t = self._torrent(h)
        if not t:
            return
        if kind == "main":
            self._main_click(t)
        elif kind == "more":
            self._menu(t, e)
        elif kind in ("poster",):
            owned = self._items.get(h, {}).get("owned") if h in self._items else None
            if owned and self._open_movie:
                self._open_movie(owned)
            else:
                self._open_folder(t)

    def _rclick(self, e):
        kind, h = self._hit(e.x, e.y)
        t = self._torrent(h)
        if t:
            self._menu(t, e)

    def _torrent(self, h):
        for t in self._rows:
            if t["hash"] == h:
                return t
        g = self._moving.get(h)
        return g["row"] if g else None

    # ================================================================== #
    #  Actions                                                             #
    # ================================================================== #
    def _c(self):
        return self._client or qbt.Client.from_settings()

    def _main_click(self, t):
        h = t["hash"]
        kind = qbt.classify(t)[0]
        if qbt.can_remove_old(t):
            self.remove_old([h])
        elif kind == "paused":
            self._act("resume", lambda: self._c().resume([h]), [h], "Resumed.")
        elif kind in ("downloading", "meta", "stalled", "queued"):
            self._act("pause", lambda: self._c().pause([h]), [h], "Paused.")
        elif kind == "error":
            self._act("recheck", lambda: self._c().recheck([h]), [h], "Re-checking the files…")

    def remove_old(self, hashes, move=None):
        """Finished films: take the torrent out of qBittorrent (so it stops seeding) and - unless switched off in
        Settings > Downloads, or move=False - move the film into the movie folder.

        Order matters: the torrent goes first (qBittorrent then lets go of the files, which also stops Windows
        refusing the move), and only then are the files moved.  Neither step deletes a file: the torrent is removed
        with deleteFiles=false (qbt), and the move (intake) never overwrites and removes only the original of a
        verified copy.  If the move fails the film is simply still where it was, and you're told where."""
        rows = {t["hash"]: t for t in self._rows}
        hashes = [h for h in hashes if h in rows and qbt.can_remove_old(rows[h]) and h not in self._moving
                  and h not in self._busy]                                                  # finished films only
        if not hashes:
            return
        do_move = self._wants_move() if move is None else bool(move)
        folder = (self._get_folder() or "").strip() if do_move else ""
        jobs = [(h, dict(rows[h]), self._title_of(rows[h])) for h in hashes]
        client = self._c()
        for h, t, _title in jobs:
            pl = self._plans.get(h)
            if do_move and (pl is None or pl.kind == "move"):
                self._moving[h] = {"row": t, "frac": 0.0}                                   # stays on screen meanwhile
        self._busy.update(hashes)
        self._refilter(render=False)
        self._queue_layout()
        q = self._q

        def work():
            titles = {h: title for h, _t, title in jobs}
            moved, problems, notes, removed = [], [], [], []
            try:
                self._remove_and_move(client, q, jobs, titles, folder, do_move, moved, problems, notes, removed)
            except Exception as e:                                                         # noqa: BLE001
                # never leave a card stuck on "Moving..." because of something unexpected
                problems.append(f"Something unexpected went wrong ({e.__class__.__name__}: {e}). Any film that was "
                                "mid-move is still in its original folder or already in your movie folder - nothing "
                                "was deleted.")
                q.put(("act", False, "Something went wrong. " + ("Some torrents were removed." if removed else ""),
                       list(hashes), "remove", {"removed": removed, "moved": moved, "detail": "\n\n".join(problems)}))
        threading.Thread(target=work, daemon=True).start()

    def _remove_and_move(self, client, q, jobs, titles, folder, do_move, moved, problems, notes, removed):
        hashes = [h for h, _t, _title in jobs]
        plans = {}
        go = []                                                                         # hashes we will remove
        for h, t, title in jobs:
            pl = None
            if do_move:
                pl = intake.plan(self.content_path(t), folder, t.get("save_path") or "", check_space=True)
                if pl.kind == "nospace":
                    problems.append(f"“{title}”: {pl.reason}")
                    continue                                                            # nothing was changed
            plans[h] = pl
            go.append(h)
        if go:
            try:
                client.remove_keep_files(go)                                            # never deletes files
                removed.extend(go)
            except qbt.QbtError as e:
                problems.append(f"Couldn't remove the torrent{'s' if len(go) != 1 else ''} ({e}). "
                                "Nothing was changed.")
        for h in removed:                                                               # now the files, one by one
            pl, title = plans[h], titles[h]
            if pl is not None and pl.kind == "move":
                try:
                    res = intake.move(pl, progress=lambda d, tot, h=h: q.put(("prog", h, (d / tot) if tot else 0.0)))
                    moved.append(h)
                    if res.leftover is not None:
                        problems.append(f"“{title}” is now in your movie folder ({res.dest}), but the original "
                                        f"couldn't be cleared from {res.leftover}. You can delete that copy yourself.")
                except intake.MoveError as e:
                    problems.append(f"“{title}”: the torrent was removed, but the film wasn't moved. {e}")
            elif pl is not None and pl.kind != "inside":
                notes.append(pl)
        n_r, n_m = len(removed), len(moved)
        if n_r == 0:
            ok, text = False, "Nothing was removed. " + (problems[0] if problems else "")
        elif n_r == 1:
            t1 = titles[removed[0]]
            if n_m:
                text = f"Moved “{t1}” into your movie folder and removed its torrent."
            elif notes:
                text = f"Removed “{t1}” from qBittorrent. " + self._why_not_moved(notes[0])
            elif plans[removed[0]] is not None and plans[removed[0]].kind == "inside":
                text = f"Removed “{t1}” from qBittorrent. It's already in your movie folder."
            else:
                text = f"Removed “{t1}” from qBittorrent. Your file wasn't touched."
            ok = not problems
        else:
            text = f"Removed {n_r} finished torrents"
            if n_m:
                text += f" and moved {n_m} film{'s' if n_m != 1 else ''} into your movie folder"
            text += "."
            if n_r - n_m:
                text += " The rest weren't touched." if not do_move else " The rest stay where they are."
            ok = not problems
        if problems and n_r:
            text += " ⚠ See the message for details."
        extra = {"removed": removed, "moved": moved, "detail": "\n\n".join(problems) if problems else ""}
        q.put(("act", ok, text, list(hashes), "remove", extra))

    @staticmethod
    def _why_not_moved(pl):
        return {"nolib": "Your file stays where it was (no movie folder is set - Settings ▸ Library).",
                "missing": "The files weren't where qBittorrent said, so nothing was moved.",
                "unsafe": "Its files share the download folder, so Foyer left them there.",
                "unknown": "qBittorrent didn't say where the files are, so nothing was moved."}.get(
            pl.kind, "Your file wasn't touched.")

    def _remove_finished(self):
        hs = [t["hash"] for t in self._view if qbt.can_remove_old(t) and t["hash"] not in self._moving]
        if not hs:
            return
        rows = {t["hash"]: t for t in self._rows}
        sample = "\n".join("   • " + self._title_of(rows[h]) for h in hs[:6]) + (f"\n   … and {len(hs) - 6} more" if len(hs) > 6 else "")
        n = len(hs)
        n_move = sum(1 for h in hs if (self._plans.get(h) is not None and self._plans[h].kind == "move")) if self._wants_move() else 0
        if n_move:
            body = (f"Move {n_move} finished film{'s' if n_move != 1 else ''} into your movie folder and take "
                    f"{'their' if n != 1 else 'its'} torrent{'s' if n != 1 else ''} out of qBittorrent?\n\n{sample}\n\n"
                    "Files are moved, never deleted, and nothing is overwritten (a name clash gets “(2)”). "
                    + ("The other ones are already in the movie folder or can't be found, so only their torrents "
                       "are removed." if n_move < n else ""))
            title = "Move finished films?"
        else:
            body = (f"Take {n} finished torrent{'s' if n != 1 else ''} out of qBittorrent?\n\n{sample}\n\n"
                    "Only the torrents are removed, so they stop seeding. Every downloaded file stays exactly "
                    "where it is.")
            title = "Remove finished torrents?"
        if messagebox.askyesno(title, body, parent=self.winfo_toplevel()):
            self.remove_old(hs)

    def _bulk(self, what):
        if what == "pause":
            self._act("pause", lambda: self._c().pause(["all"]), [], "Paused everything.")
        else:
            self._act("resume", lambda: self._c().resume(["all"]), [], "Resumed everything.")

    def _open_folder(self, t):
        p = Path(t.get("content_path") or t.get("save_path") or "")
        try:
            if p.exists():
                moviedialog.open_path(p if p.is_dir() else p.parent)
                return
        except OSError:
            pass
        messagebox.showinfo("Open folder", "qBittorrent keeps this at:\n\n" + str(p) +
                            "\n\nbut that location isn't visible from this computer "
                            "(or the files have been moved).", parent=self.winfo_toplevel())

    def _menu(self, t, e):
        m = self._build_menu(t)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _build_menu(self, t):
        """The ⋯ / right-click menu.  There is deliberately NO entry that deletes files: removal takes the torrent
        out of qBittorrent, and the file is either left alone or MOVED into the movie folder."""
        h = t["hash"]
        kind = qbt.classify(t)[0]
        m = tk.Menu(self, tearoff=0, bg=CARD, fg=TEXT, activebackground=BRAND, activeforeground="#ffffff", bd=0,
                    relief="flat", font=theme.font(10))
        if qbt.can_remove_old(t):
            pl = self._plans.get(h)
            if pl is not None and pl.kind == "move":
                m.add_command(label="Move to my library & remove torrent",
                              command=lambda: self.remove_old([h], move=True))
                m.add_command(label="Remove torrent only  (the file stays where it is)",
                              command=lambda: self.remove_old([h], move=False))
            else:
                m.add_command(label="Remove old torrent  (keeps the file)", command=lambda: self.remove_old([h], move=False))
            m.add_separator()
        if kind == "paused":
            m.add_command(label="Resume", command=lambda: self._main_click(t))
        elif not qbt.is_complete(t) and kind != "error":
            m.add_command(label="Pause", command=lambda: self._act("pause", lambda: self._c().pause([h]), [h], "Paused."))
        elif kind in ("seeding",):
            m.add_command(label="Stop seeding (keep it listed)",
                          command=lambda: self._act("pause", lambda: self._c().pause([h]), [h], "Stopped seeding."))
        elif kind == "done":
            m.add_command(label="Start seeding again",
                          command=lambda: self._act("resume", lambda: self._c().resume([h]), [h], "Seeding again."))
        m.add_command(label="Open folder", command=lambda: self._open_folder(t))
        owned = self._items.get(h, {}).get("owned") if h in self._items else None
        if owned and self._open_movie:
            m.add_command(label="Open in my library", command=lambda: self._open_movie(owned))
        if t.get("magnet_uri"):
            m.add_command(label="Copy magnet link", command=lambda: self._copy(t["magnet_uri"]))
        m.add_command(label="Re-check files", command=lambda: self._act("recheck", lambda: self._c().recheck([h]), [h],
                                                                       "Re-checking the files…"))
        return m

    def _copy(self, text):
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self._set_notice("Magnet link copied.", theme.GOOD, 4)
        except tk.TclError:
            pass

    # ================================================================== #
    #  Wheel + glide (same feel as Browse)                                 #
    # ================================================================== #
    def _install_wheel(self):
        r = self.winfo_toplevel()
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            r.bind_all(seq, self._on_wheel, add="+")
        try:
            r.bind_all("<TouchpadScroll>", self._on_touchpad, add="+")
        except tk.TclError:
            pass

    def _inside(self):
        if not self.winfo_viewable() or moviedialog.ACTIVE is not None:
            return None
        try:
            g = self.grab_current()
            if g is not None and g.winfo_toplevel() is not self.winfo_toplevel():
                return None
            px, py = self.winfo_pointerxy()
            x, y = px - self.cv.winfo_rootx(), py - self.cv.winfo_rooty()
            if 0 <= x < self.cv.winfo_width() and 0 <= y < self.cv.winfo_height():
                return x, y
        except tk.TclError:
            pass
        return None

    def _on_wheel(self, e):
        if self._inside() is None:
            return
        num = getattr(e, "num", None)
        d = -120 if num == 4 else 120 if num == 5 else -(getattr(e, "delta", 0) or 0)
        self._scroll_by(d * self.SPEED)
        return "break"

    def _on_touchpad(self, e):
        if self._inside() is None:
            return
        try:
            _dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
            self._scroll_by(-float(dy) * self.SPEED)
        except Exception:                                         # noqa: BLE001
            pass
        return "break"

    def _scroll_by(self, dy):
        cv = self.cv
        ch = cv.winfo_height()
        max_y = max(0, self._total_h - ch)
        if max_y <= 0:
            return
        if abs(dy) > 24:
            dy = math.copysign(24 + (abs(dy) - 24) ** 0.8, dy)
        cur = cv.canvasy(0)
        base = self._target if self._scroll_job else cur
        self._target = min(max(base + dy, cur - 2 * ch, 0), min(cur + 2 * ch, max_y))
        if not self._scroll_job:
            self._anim_t2 = time.perf_counter()
            self._scroll_job = self.after(1, self._scroll_step)

    def _scroll_step(self):
        self._scroll_job = None
        cv = self.cv
        cur = cv.canvasy(0)
        diff = self._target - cur
        now = time.perf_counter()
        dt = min(now - self._anim_t2, 0.06)
        self._anim_t2 = now
        nxt = cur + diff * min(1.0, dt / (self.GLIDE_MS / 1000.0))
        if abs(diff) < 0.6:
            nxt = self._target
        cv.yview_moveto(nxt / max(1, self._total_h))
        if abs(nxt - self._target) > 0.5:
            self._scroll_job = self.after(8, self._scroll_step)
