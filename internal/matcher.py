"""
main.py — Foyer GUI  (Home, Movies, Browse, My List, Collections, Organizer)
"""
import io, math, queue, random, re, sys, threading, time, tkinter as tk, traceback, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

import requests

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

import config as cfg_module
import paths
import organizer as org_module
import libmeta
import moviedialog
import theme
import healthui, corrections, integrity, player, enginesetup
import userdata
import home as home_mod
import browse as browse_mod
import downloads as downloads_mod
import qbt
from theme import Pill, Card, PillEntry, Switch, Tabs
import matcher as matcher_mod
import csv, bisect

# ── colour palette ────────────────────────────────────────────────────
BG       = theme.BG
BG2      = theme.CARD
THUMB_W  = 100
THUMB_H  = 150
BANNER_H = THUMB_H
CELL_W   = 136   # grid cell width (poster + padding)


# ================================================================== #
#  Settings dialog                                                     #
# ================================================================== #

class SettingsDialog(tk.Frame):
    """In-window overlay, same family as the movie popup: the app behind is blurred, a card with rounded
    top corners glides up over it, Esc / the X / a click outside closes it, and the mouse wheel scrolls
    the page wherever the pointer is (card, margin or backdrop)."""
    PN = theme.PANEL
    PAD = 36
    TOP = 30                  # gap above the card; it runs to the bottom edge, like the movie popup
    CR = 22                   # corner radius of the card's top corners
    WRAP = 520                # wrap width of the grey help texts
    SPEED, GLIDE_MS = 0.45, 40.0

    def __init__(self, parent, cfg, on_save, tab=None, path_var=None, folder_locked=None):
        self.root = parent.winfo_toplevel()
        super().__init__(self.root, bg="#050505")
        self._cfg = dict(cfg); self._on_save = on_save
        self._cur_folder = (path_var.get() if path_var is not None else "").strip()   # the movie folder right now
        self._folder_var = tk.StringVar(value=self._cur_folder)
        self._folder_locked = folder_locked or (lambda: "")      # -> reason text while the folder can't change
        self._closed = False
        self._job = self._anim_job = self._hint_job = None
        self._target, self._anim_t = 0.0, 0.0
        self._corner_ph = []
        self._cw = 0

        bgimg = moviedialog._snapshot(self.root)            # grab BEFORE the overlay covers the window
        self._bgpil = bgimg
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lift()
        self._prev_active = moviedialog.ACTIVE
        moviedialog.ACTIVE = self                           # the pages behind stand down (wheel, slide)
        moviedialog.install_wheel(self.root)

        self._bgcv = tk.Canvas(self, bg="#050505", highlightthickness=0)
        self._bgcv.pack(fill="both", expand=True)
        if bgimg is not None:
            self._bgph = ImageTk.PhotoImage(bgimg)
            self._bgcv.create_image(0, 0, anchor="nw", image=self._bgph)
        self._bgcv.bind("<Button-1>", self._outside)

        self._card = tk.Frame(self, bg=self.PN, highlightthickness=0)
        self._build(self._card)
        if tab:
            self._open_tab(tab)
        self._init = self._collect()                        # what "unsaved changes" is measured against
        self._place_card(slide=True)
        self.bind("<Configure>", lambda e: self._place_card())

        self._esc = self.root.bind("<Escape>", lambda e: self.close() if moviedialog.ACTIVE is self else None, "+")
        self.focus_set()

    # -- placement / animation ---------------------------------------------------
    def _card_width(self):
        rw = max(self.root.winfo_width(), 400)
        return min(max(int(rw * 0.5), 660), 800) if rw > 700 else rw - 24

    def _geom(self):
        rh = max(self.root.winfo_height(), 300)
        return self._card_width(), self.TOP, rh - self.TOP

    def _place_card(self, slide=False):
        w, top, h = self._geom()
        if slide:
            self._card.place(relx=0.5, y=top + 36, anchor="n", width=w, height=h)
            self._slide_in(0)
        else:
            self._card.place_configure(relx=0.5, y=top, anchor="n", width=w, height=h)
        if w != self._cw:
            self._cw = w
            self._draw_corners(w)

    def _slide_in(self, n, steps=7):
        try:
            self._card.place_configure(y=self.TOP + round(36 * (1 - moviedialog._smooth(n / steps))))
        except tk.TclError:
            return
        if n < steps:
            self.after(16, lambda: self._slide_in(n + 1, steps))

    def _draw_corners(self, W):
        """Rounded top corners: two small pictures of the blurred backdrop that are see-through inside
        the arc, stuck to the top corners of the card."""
        if not HAS_PIL:
            return
        for lb in self._corner_ph:
            lb[1].destroy()
        self._corner_ph = []
        R, S = self.CR, 4
        big = Image.new("L", (2 * R * S, 2 * R * S), 255)
        ImageDraw.Draw(big).ellipse([0, 0, 2 * R * S - 1, 2 * R * S - 1], fill=0)
        tl = big.crop((0, 0, R * S, R * S)).resize((R, R), Image.LANCZOS)
        tr = tl.transpose(Image.FLIP_LEFT_RIGHT)
        x0 = (self.root.winfo_width() - W) // 2
        for mask, bx, cx in ((tl, x0, 0), (tr, x0 + W - R, W - R)):
            if self._bgpil is not None:
                pic = self._bgpil.crop((bx, self.TOP, bx + R, self.TOP + R)).convert("RGBA")
            else:
                pic = Image.new("RGBA", (R, R), (5, 5, 5, 255))
            pic.putalpha(mask)
            ph = ImageTk.PhotoImage(pic)
            lb = tk.Label(self._card, image=ph, bg=self.PN, bd=0, highlightthickness=0)
            lb.place(x=cx, y=0)
            tk.Misc.lift(lb)
            self._corner_ph.append((ph, lb))

    def close(self):
        if self._closed:
            return
        self._closed = True
        if moviedialog.ACTIVE is self:
            moviedialog.ACTIVE = self._prev_active
        for j in (self._job, self._anim_job, self._hint_job):
            if j:
                try: self.after_cancel(j)
                except Exception: pass
        try: self.root.unbind("<Escape>", self._esc)
        except Exception: pass
        self.destroy()

    def _outside(self, _e=None):
        """A click on the backdrop closes the card - unless that would throw away typed changes."""
        if self._collect() != self._init:
            self._hint("You have unsaved changes - Save or Cancel.")
            self._bump()
        else:
            self.close()

    def _bump(self, n=0):
        offs = (-7, 5, -3, 1, 0)
        try:
            self._card.place_configure(y=self.TOP + offs[n])
        except tk.TclError:
            return
        if n < len(offs) - 1:
            self.after(35, lambda: self._bump(n + 1))

    def _hint(self, text):
        self._hint_lbl.config(text=text)
        if self._hint_job:
            self.after_cancel(self._hint_job)
        self._hint_job = self.after(3500, lambda: self._hint_lbl.config(text=""))

    # -- wheel: scrolls from anywhere over the overlay ---------------------------------
    def _mine(self, e):
        try:
            return e.widget.winfo_toplevel() is self.root       # not a pop-up window of its own
        except Exception:
            return True

    def on_wheel(self, e):
        if not self._mine(e):
            return None
        num = getattr(e, "num", None)
        d = -90 if num == 4 else 90 if num == 5 else -(getattr(e, "delta", 0) or 0)
        self._scroll_by(d * self.SPEED)
        return "break"

    def on_touchpad(self, e):
        if not self._mine(e):
            return None
        try:
            _dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
            self._scroll_by(-float(dy) * self.SPEED)
        except Exception:
            pass
        return "break"

    def _forward_wheel(self, w):
        """Spin boxes would eat the wheel (and change their number); hand it to the page instead."""
        if w.winfo_class() in ("TSpinbox", "TCombobox", "Spinbox"):
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                w.bind(seq, self.on_wheel)
            try:
                w.bind("<TouchpadScroll>", self.on_touchpad)
            except tk.TclError:
                pass
        for ch in w.winfo_children():
            self._forward_wheel(ch)

    def _scroll_by(self, dy):
        sc = self._sc
        total, ch = max(self._inner.winfo_reqheight(), 1), sc.winfo_height()
        max_y = max(0, total - ch)
        if max_y <= 0:
            return
        P = 24.0
        if abs(dy) > P:
            dy = math.copysign(P + (abs(dy) - P) ** 0.8, dy)
        cur = sc.canvasy(0)
        base = self._target if self._anim_job else cur
        self._target = min(max(base + dy, cur - 2 * ch, 0), min(cur + 2 * ch, max_y))
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _anim(self):
        self._anim_job = None
        sc = self._sc
        total = max(self._inner.winfo_reqheight(), sc.winfo_height())
        now = time.perf_counter()
        dt = min(now - self._anim_t, 0.05)
        self._anim_t = now
        cur = sc.canvasy(0)
        diff = self._target - cur
        if abs(diff) < 0.6:
            step, again = diff, False
        else:
            step = math.copysign(max(abs(diff) * (1 - math.exp(-dt / (self.GLIDE_MS / 1000.0))), 0.8), diff)
            again = True
        sc.yview_moveto((cur + step) / total)
        self._thumb()
        if again:
            self._anim_job = self.after(3, self._anim)

    def _sync(self, _e=None):
        sc = self._sc
        cw, ch = sc.winfo_width(), sc.winfo_height()
        rh = self._inner.winfo_reqheight()
        sc.itemconfigure(self._win, width=cw, height=max(rh, ch))
        sc.configure(scrollregion=(0, 0, cw, max(rh, ch)))
        self._thumb()

    def _thumb(self):
        """A thin scroll indicator on the card's right edge (only when the page is taller than the card)."""
        sc = self._sc
        total, ch = max(self._inner.winfo_reqheight(), 1), sc.winfo_height()
        if total <= ch + 1 or ch < 50:
            self._bar.place_forget()
            return
        th = max(34, int(ch * ch / total))
        y = int(sc.canvasy(0) / (total - ch) * (ch - th)) if total > ch else 0
        self._bar.place(relx=1.0, x=-9, y=y + 4, width=4, height=th - 8, anchor="ne")
        tk.Misc.lift(self._bar)

    def _tab_changed(self, _e=None):
        self._target = 0.0
        try:
            self._sc.yview_moveto(0)
        except tk.TclError:
            return
        self.after_idle(self._sync)

    # -- build -------------------------------------------------------------------
    def _build(self, card):
        PN, P = self.PN, self.PAD
        head = tk.Frame(card, bg=PN); head.pack(fill="x", padx=P, pady=(26, 0))
        left = tk.Frame(head, bg=PN); left.pack(side="left")
        tk.Label(left, text="Settings", bg=PN, fg=theme.TEXT, font=theme.font(20, True),
                 anchor="w").pack(anchor="w")
        tk.Label(left, text=("Keys are saved on your movie drive." if paths.is_portable() else "Keys stay on this computer."),
                 bg=PN, fg=theme.DIM, font=theme.font(10), anchor="w").pack(anchor="w", pady=(2, 0))
        x = tk.Canvas(head, width=36, height=36, bg=PN, highlightthickness=0, cursor="hand2")
        x.pack(side="right", anchor="n")
        if HAS_PIL:
            self._x_ph = theme.rr_photo(36, 36, 18, (24, 24, 24, 235), "#555555")
            x.create_image(0, 0, anchor="nw", image=self._x_ph)
        for a, b, c, d in ((12, 12, 24, 24), (12, 24, 24, 12)):
            x.create_line(a, b, c, d, fill="white", width=2, capstyle="round")
        x.bind("<Button-1>", lambda e: self.close())

        foot = tk.Frame(card, bg=PN)
        tk.Frame(foot, bg=theme.BORDER, height=1).pack(fill="x")
        fr = tk.Frame(foot, bg=PN); fr.pack(fill="x", padx=P, pady=14)
        Pill(fr, "Save", self._save, kind="primary", width=110).pack(side="right")
        Pill(fr, "Cancel", self.close, kind="dark", width=110).pack(side="right", padx=(0, 8))
        self._hint_lbl = tk.Label(fr, text="", bg=PN, fg=theme.DIM, font=theme.font(9), anchor="w")
        self._hint_lbl.pack(side="left")

        area = tk.Frame(card, bg=PN)                          # the scrolling page area
        self._sc = tk.Canvas(area, bg=PN, highlightthickness=0)
        self._sc.pack(fill="both", expand=True)
        self._inner = tk.Frame(self._sc, bg=PN)
        self._win = self._sc.create_window(0, 0, anchor="nw", window=self._inner)
        self._bar = tk.Frame(area, bg=theme.BORDER2)
        self._sc.bind("<Configure>", self._sync)
        self._inner.bind("<Configure>", self._sync)

        tabs = self._tabs = Tabs(card, size=10, bg=PN, pad=P - 14, body=self._inner)   # tab bar pinned, pages scroll
        self._tab_names = []
        tabs.bind("<<NotebookTabChanged>>", self._tab_changed)
        tabs.pack(fill="x", pady=(16, 0))
        foot.pack(side="bottom", fill="x")
        area.pack(fill="both", expand=True)

        lib = tk.Frame(self._inner, bg=PN); tabs.add(lib, text="Library")
        self._build_library(lib)
        api = tk.Frame(self._inner, bg=PN); tabs.add(api, text="API keys")
        art = tk.Frame(self._inner, bg=PN); tabs.add(art, text="Artwork")
        look = tk.Frame(self._inner, bg=PN); tabs.add(look, text="Appearance")
        self._build_look(look)
        safe = tk.Frame(self._inner, bg=PN); tabs.add(safe, text="Safety")
        self._build_safety(safe)
        play = tk.Frame(self._inner, bg=PN); tabs.add(play, text="Player")
        self._build_player(play)
        dl = tk.Frame(self._inner, bg=PN); tabs.add(dl, text="Downloads")
        self._build_downloads(dl)
        about = tk.Frame(self._inner, bg=PN); tabs.add(about, text="About")
        self._build_about(about)
        self._tab_names = ["library", "api", "artwork", "appearance", "safety", "player", "downloads", "about"]

        grid = tk.Frame(api, bg=self.PN); grid.pack(anchor="w", padx=self.PAD, pady=14)
        for row, (label, key) in enumerate([
            ("TMDB", "tmdb_api_key"), ("Fanart.tv", "fanart_api_key"),
            ("Gemini (AI search)", "gemini_api_key"), ("OMDb (Rotten Tomatoes)", "omdb_api_key"),
            ("YTS API URL", "yts_api_url"),
        ]):
            tk.Label(grid, text=label, bg=self.PN, fg=theme.TEXT, anchor="w",
                     font=theme.font(10)).grid(row=row, column=0, sticky="w", pady=6)
            var = tk.StringVar(value=self._cfg.get(key, ""))
            setattr(self, f"_v_{key}", var)
            is_url = key.endswith("_url")
            PillEntry(grid, textvariable=var, width=40,
                      **({} if is_url else {"show": "•"})).grid(
                row=row, column=1, padx=(16, 0), pady=6)
        tk.Label(api, justify="left", bg=self.PN, fg=theme.FAINT, font=theme.font(9),
                 text="TMDB  themoviedb.org/settings/api\n"
                      "Fanart  fanart.tv/api\n"
                      "Gemini (optional, free)  aistudio.google.com/apikey\n"
                      "   identifies titles nothing else can match, before anything is renamed\n"
                      "OMDb (optional, free)  omdbapi.com/apikey.aspx  (1000 lookups a day)\n"
                      "   adds the Rotten Tomatoes score for display and sorting\n"
                      "YTS API URL  default: https://yts.pw/api/v2\n"
                      "   change this if the YTS mirror moves").pack(
            anchor="w", padx=self.PAD, pady=(0, 14))

        counts = [
            ("Logos (fanart.tv)",   "count_logos",          2),
            ("Posters (fanart.tv)", "count_posters_fanart", 2),
            ("Posters (TMDB)",      "count_posters_tmdb",   4),
            ("Backgrounds",         "count_backgrounds",    2),
            ("Banners (fanart.tv)", "count_banners",        2),
        ]
        self._cv = {}
        ag = tk.Frame(art, bg=self.PN); ag.pack(padx=self.PAD, pady=16, anchor="w")
        tk.Label(ag, text="Images per category", bg=self.PN, fg=theme.DIM, font=theme.font(10),
                 anchor="w").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        for i, (label, key, default) in enumerate(counts, 1):
            tk.Label(ag, text=label, bg=self.PN, fg=theme.TEXT, anchor="w").grid(
                row=i, column=0, sticky="w", pady=5)
            var = tk.IntVar(value=int(self._cfg.get(key, default)))
            self._cv[key] = var
            ttk.Spinbox(ag, from_=0, to=10, textvariable=var, width=5).grid(
                row=i, column=1, padx=(24, 0), pady=5, sticky="w")

        self._forward_wheel(self._inner)

    # -- Safety: runtime check + library watch -------------------------------------
    def _build_safety(self, f):
        box = tk.Frame(f, bg=self.PN); box.pack(anchor="w", padx=self.PAD, pady=16, fill="x")
        self._rt_var = tk.BooleanVar(value=bool(self._cfg.get("runtime_check", True)))
        Switch(box, "Check each video's length against the film's runtime", self._rt_var).pack(anchor="w")
        tk.Label(box, text="Catches a wrong remake or a mislabeled file before anything is renamed: the file "
                           "is held back and shows up under “Fix matches”.", bg=self.PN, fg=theme.FAINT,
                 font=theme.font(9), justify="left", anchor="w", wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        row = tk.Frame(box, bg=self.PN); row.pack(anchor="w", pady=(12, 0))
        tk.Label(row, text="Hold a file when its length is off by more than", bg=self.PN, fg=theme.TEXT,
                 font=theme.font(10)).pack(side="left")
        self._tol_var = tk.IntVar(value=int(self._cfg.get("runtime_tolerance", 20) or 20))
        ttk.Spinbox(row, from_=10, to=60, increment=5, textvariable=self._tol_var, width=4).pack(side="left", padx=8)
        tk.Label(row, text="%  (and at least 15 minutes)", bg=self.PN, fg=theme.DIM,
                 font=theme.font(10)).pack(side="left")
        tk.Frame(box, bg=theme.BORDER, height=1).pack(fill="x", pady=18)
        self._hc_var = tk.BooleanVar(value=bool(self._cfg.get("health_check", True)))
        Switch(box, "Check the drive for missing movies when Foyer starts", self._hc_var).pack(anchor="w")
        tk.Label(box, text="Foyer remembers every film on the drive. If one vanishes (deleted, a different "
                           "drive plugged in, a USB glitch) a big red warning appears. Names and sizes only — "
                           "it takes a few seconds.", bg=self.PN, fg=theme.FAINT, font=theme.font(9),
                 justify="left", anchor="w", wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        n = len(corrections.items())
        tk.Label(box, text=f"Matches you've taught Foyer: {n}", bg=self.PN, fg=theme.DIM,
                 font=theme.font(10)).pack(anchor="w", pady=(18, 0))
        tk.Label(box, text="Manage them from the Organizer page > Fix matches > Taught.", bg=self.PN,
                 fg=theme.FAINT, font=theme.font(9)).pack(anchor="w")

    # -- Library: where the films live (moved here from the Organizer page) -----------------------
    def _build_library(self, f):
        box = tk.Frame(f, bg=self.PN); box.pack(anchor="w", padx=self.PAD, pady=16, fill="x")
        tk.Label(box, text="Movie folder", bg=self.PN, fg=theme.TEXT, font=theme.font(10, True),
                 anchor="w").pack(anchor="w")
        row = tk.Frame(box, bg=self.PN); row.pack(anchor="w", fill="x", pady=(8, 0))
        self._folder_entry = PillEntry(row, textvariable=self._folder_var, width=44, height=36)
        self._folder_entry.pack(side="left", fill="x", expand=True)
        Pill(row, "Browse", self._pick_folder, kind="dark", width=100, height=36).pack(side="left", padx=(10, 0))
        tk.Label(box, text="This is the one folder (or the root of your USB drive) that Foyer works with: the Movies "
                           "page shows what's in it, the Organizer tidies it, and finished downloads are moved into "
                           "it. Changes apply when you press Save.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(8, 0))
        self._folder_note = tk.Label(box, text="", bg=self.PN, fg=theme.WARN, font=theme.font(9), justify="left",
                                     anchor="w", wraplength=self.WRAP)
        self._folder_note.pack(anchor="w", pady=(8, 0))

    def _pick_folder(self):
        why = self._folder_locked()
        if why:
            self._folder_note.config(text=why)
            return
        start = self._folder_var.get().strip()
        path = filedialog.askdirectory(title="Select movie folder or USB drive root", parent=self.root,
                                       initialdir=start if start and Path(start).is_dir() else None)
        if path:
            self._folder_var.set(path)
            self._folder_note.config(text="")

    def _folder_change(self):
        """The new movie folder if it was changed in the form, else None.  Shows the reason and returns False when the
        change can't be accepted (not a folder / a run is in progress) so the caller stops before saving anything."""
        new = self._folder_var.get().strip()
        if not new or new == self._cur_folder:
            return None                                       # empty = "no change" (the folder is never cleared here)
        if not Path(new).is_dir():
            messagebox.showwarning("Movie folder", f"“{new}” isn't a folder that exists.\nPick it with Browse, or "
                                   "fix the path.", parent=self.root)
            self._open_tab("library")
            return False
        why = self._folder_locked()
        if why:
            messagebox.showwarning("Movie folder", why, parent=self.root)
            self._open_tab("library")
            return False
        return new

    def _open_tab(self, name):
        try:
            self._tabs.select(self._tab_names.index(name))
        except (ValueError, tk.TclError):
            pass

    # -- Downloads: qBittorrent connection (kept on THIS computer, never on the movie drive) -----
    def _build_downloads(self, f):
        s = qbt.load_settings()
        box = tk.Frame(f, bg=self.PN); box.pack(anchor="w", padx=self.PAD, pady=16, fill="x")
        self._qb_on = tk.BooleanVar(value=bool(s.get("enabled")))
        Switch(box, "Connect Foyer to qBittorrent", self._qb_on).pack(anchor="w")
        tk.Label(box, text="Adds the Downloads page (every download as a poster that fills with colour) and a "
                           "Download button on the film popups in Browse. Needs qBittorrent's Web UI: "
                           "Tools ▸ Options ▸ Web UI ▸ “Web User Interface (Remote control)”.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        grid = tk.Frame(box, bg=self.PN); grid.pack(anchor="w", pady=(16, 0))
        self._qb = {}
        for row, (label, key, secret, hint) in enumerate([
            ("Address", "url", False, "e.g. http://localhost:8080"),
            ("User name", "user", False, ""),
            ("Password", "password", True, ""),
            ("Save films to", "save_path", False, "(qBittorrent's own default)"),
        ]):
            tk.Label(grid, text=label, bg=self.PN, fg=theme.TEXT, anchor="w",
                     font=theme.font(10)).grid(row=row, column=0, sticky="w", pady=6)
            var = tk.StringVar(value=str(s.get(key) or ""))
            self._qb[key] = var
            PillEntry(grid, textvariable=var, width=34, **({"show": "•"} if secret else {})).grid(
                row=row, column=1, padx=(16, 0), pady=6)
            if hint:
                tk.Label(grid, text=hint, bg=self.PN, fg=theme.FAINT, font=theme.font(9)).grid(
                    row=row, column=2, padx=(10, 0), sticky="w")
        tk.Label(box, text="“Save films to” is a folder on the computer that RUNS qBittorrent. Leave it empty to use "
                           "qBittorrent's own download folder. If qBittorrent is on this PC with “Bypass "
                           "authentication for clients on localhost” ticked, the user name and password can stay empty.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(6, 0))
        row = tk.Frame(box, bg=self.PN); row.pack(anchor="w", pady=(14, 0))
        self._qb_test = Pill(row, "Test connection", self._qb_try, kind="dark", width=150, height=34)
        self._qb_test.pack(side="left")
        self._qb_msg = tk.Label(row, text="", bg=self.PN, fg=theme.DIM, font=theme.font(9), justify="left",
                                anchor="w", wraplength=self.WRAP - 170)
        self._qb_msg.pack(side="left", padx=(14, 0))
        self._qb_res = queue.Queue()
        tk.Frame(box, bg=theme.BORDER, height=1).pack(fill="x", pady=18)
        self._qb_move = tk.BooleanVar(value=bool(s.get("move_to_library", True)))
        Switch(box, "Move finished films into my movie folder when I remove the torrent",
               self._qb_move).pack(anchor="w")
        tk.Label(box, text="“Remove old torrent” takes the torrent out of qBittorrent first (so it stops seeding), then "
                           "moves the film into your movie folder. It never deletes a file and never overwrites one - a "
                           "name clash becomes “(2)”. Turn this off to leave the file where qBittorrent put it.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        tk.Label(box, text=f"These details are saved on this computer only (not on the movie drive):\n{qbt.settings_file()}",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(10, 0))

    def _qb_form(self):
        old = qbt.load_settings()
        out = dict(old)                                      # keeps what the form doesn't show (the tag)
        out["enabled"] = bool(self._qb_on.get())
        out["move_to_library"] = bool(self._qb_move.get())
        for k, v in self._qb.items():
            out[k] = v.get().strip() if k != "password" else v.get()
        out["url"] = qbt.normalize_url(out["url"])            # 'localhost:8080' -> 'http://localhost:8080'
        return out

    def _qb_try(self):
        form = self._qb_form()
        self._qb_msg.config(text="Connecting…", fg=theme.DIM)
        self._qb_test.configure(state="disabled")

        def work():
            try:
                self._qb_res.put(qbt.test_connection(form))
            except Exception as ex:                            # noqa: BLE001
                self._qb_res.put((False, f"{ex.__class__.__name__}: {ex}", ""))
        threading.Thread(target=work, daemon=True).start()
        self.after(120, self._qb_poll)

    def _qb_poll(self):
        if self._closed:
            return
        try:
            ok, msg, _v = self._qb_res.get_nowait()
        except queue.Empty:
            self.after(120, self._qb_poll)
            return
        self._qb_test.configure(state="normal")
        self._qb_msg.config(text=("✓ " if ok else "✗ ") + msg, fg=theme.GOOD if ok else theme.BAD)
        if ok and not self._qb_on.get():
            self._qb_on.set(True)                              # a working test = you want it on

    # -- Player: built-in playback --------------------------------------------------
    def _build_player(self, f):
        box = tk.Frame(f, bg=self.PN); box.pack(anchor="w", padx=self.PAD, pady=16, fill="x")
        self._bp_var = tk.BooleanVar(value=bool(self._cfg.get("builtin_player", True)))
        Switch(box, "Play films in Foyer's own player", self._bp_var).pack(anchor="w")
        tk.Label(box, text="The whole app becomes the player, like Netflix: seek line, volume, audio and subtitle tracks, "
                           "speed, fullscreen, and it remembers where you stopped. Turn it off to open films in your usual player.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        self._pr_var = tk.BooleanVar(value=bool(self._cfg.get("player_resume", True)))
        Switch(box, "Offer to continue where you left off", self._pr_var).pack(anchor="w", pady=(14, 0))
        self._hw_var = tk.BooleanVar(value=bool(self._cfg.get("player_hwdec", True)))
        Switch(box, "Use the graphics card to decode video", self._hw_var).pack(anchor="w", pady=(10, 0))
        tk.Label(box, text="Smoother 4K and cooler laptops. Turn off if a film shows green or garbled picture.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        self._sp_var = tk.BooleanVar(value=bool(self._cfg.get("player_splash", True)))
        Switch(box, "Show the film's title screen before it starts", self._sp_var).pack(anchor="w", pady=(10, 0))
        tk.Label(box, text="A second with the backdrop and clear logo, like Netflix. Needs the film's artwork to be fetched.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        self._th_var = tk.BooleanVar(value=bool(self._cfg.get("player_thumbs", True)))
        Switch(box, "Show a picture of the film when scrubbing", self._th_var).pack(anchor="w", pady=(10, 0))
        tk.Label(box, text="A small frame above the seek line as you hover or drag, like Netflix. Foyer opens the film a "
                           "second time, quietly, to fetch the pictures.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        hs = tk.Frame(box, bg=self.PN); hs.pack(anchor="w", pady=(14, 0))
        tk.Label(hs, text="Hold Space to play at", bg=self.PN, fg=theme.TEXT, font=theme.font(10)).pack(side="left")
        try:
            cur = float(self._cfg.get("player_hold_speed", 1.5))
        except (TypeError, ValueError):
            cur = 1.5
        self._hs_var = tk.StringVar(value=f"{cur:g}")
        ttk.Spinbox(hs, from_=1.1, to=4.0, increment=0.25, width=5, textvariable=self._hs_var,
                    format="%.2f").pack(side="left", padx=10)
        tk.Label(hs, text="×  speed", bg=self.PN, fg=theme.TEXT, font=theme.font(10)).pack(side="left")
        tk.Label(box, text="Hold the spacebar while a film plays to speed it up; let go and it returns to normal. "
                           "A quick tap still plays / pauses.", bg=self.PN, fg=theme.FAINT, font=theme.font(9),
                 justify="left", anchor="w", wraplength=self.WRAP).pack(anchor="w", pady=(4, 0))
        tk.Frame(box, bg=theme.BORDER, height=1).pack(fill="x", pady=16)
        tk.Label(box, text="Playback engine", bg=self.PN, fg=theme.TEXT, font=theme.font(10, True),
                 anchor="w").pack(anchor="w")
        self._eng_lbl = tk.Label(box, text="", bg=self.PN, fg=theme.DIM, font=theme.font(9), justify="left",
                                 anchor="w", wraplength=self.WRAP)
        self._eng_lbl.pack(anchor="w", pady=(4, 0))
        row = tk.Frame(box, bg=self.PN); row.pack(anchor="w", pady=(12, 0))
        self._eng_get = Pill(row, "Get the player engine", self._eng_install, kind="primary", width=190, height=34)
        self._eng_again = Pill(row, "Check again", self._eng_check, kind="dark", width=120, height=34)
        self._eng_again.pack(side="left", padx=(0, 8))
        Pill(row, "Open engine folder", self._eng_folder, kind="dark", width=160, height=34).pack(side="left")
        self._eng_check()

    def _eng_check(self):
        try:
            name = player.detect(force=True)[0]
            self._eng_lbl.config(text=player.status_text())
            if not name and enginesetup.supported()[0]:
                self._eng_get.pack(side="left", padx=(0, 8), before=self._eng_again)
            else:
                self._eng_get.pack_forget()
        except Exception as ex:
            self._eng_lbl.config(text=f"Couldn't check: {ex}")

    def _eng_install(self):
        enginesetup.offer(self, on_done=lambda ok: self._eng_check())

    def _eng_folder(self):
        d = enginesetup.engine_dir()
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        moviedialog.open_path(d)

    # -- About ---------------------------------------------------------------------
    def _build_about(self, f):
        box = tk.Frame(f, bg=self.PN); box.pack(anchor="w", padx=self.PAD, pady=18, fill="x")
        head = tk.Frame(box, bg=self.PN); head.pack(anchor="w", fill="x")
        if HAS_PIL:
            self._about_logo = ImageTk.PhotoImage(theme.app_icon(76))
            tk.Label(head, image=self._about_logo, bg=self.PN, bd=0).pack(side="left", padx=(0, 18))
        info = tk.Frame(head, bg=self.PN); info.pack(side="left", anchor="w")
        tk.Label(info, text=theme.APP_NAME, bg=self.PN, fg=theme.TEXT, font=theme.font(24, True),
                 anchor="w").pack(anchor="w")
        tk.Label(info, text=f"Made by {theme.APP_AUTHOR}", bg=self.PN, fg=theme.TEXT2,
                 font=theme.font(11, True), anchor="w").pack(anchor="w", pady=(2, 0))
        tk.Label(info, text=f"Version {theme.APP_VERSION}", bg=self.PN, fg=theme.MUTED,
                 font=theme.font(9), anchor="w").pack(anchor="w", pady=(2, 0))
        tk.Label(box, text=theme.APP_BLURB, bg=self.PN, fg=theme.DIM, font=theme.font(10),
                 justify="left", anchor="w", wraplength=self.WRAP).pack(anchor="w", pady=(18, 0))
        tk.Label(box, text="Your keys, lists and settings are saved in Foyer's data folder (below); artwork "
                           "and film info are saved inside each movie's own folder.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(12, 0))
        self._portable_var = tk.BooleanVar(value=paths.wants_portable())
        Switch(box, "Keep settings on the movie drive (travels with the USB)", self._portable_var).pack(
            anchor="w", pady=(18, 0))
        where = paths.data_dir()
        tk.Label(box, text=f"Saved in: {where}\nAPI keys are stored there as plain text, so keep the drive private.",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9), justify="left", anchor="w",
                 wraplength=self.WRAP).pack(anchor="w", pady=(6, 0))
        Pill(box, "Open data folder", lambda: moviedialog.open_path(paths.data_dir()),
             kind="dark", width=150, height=34).pack(anchor="w", pady=(14, 0))

    # -- Appearance: mode + accent colour (applied after a restart) --------------
    def _build_look(self, f):
        self._mode_var = tk.StringVar(value=self._cfg.get("theme_mode", "dark"))
        self._acc_var = tk.StringVar(value=self._cfg.get("theme_accent", theme.BRAND))
        box = tk.Frame(f, bg=self.PN); box.pack(anchor="w", padx=self.PAD, pady=16)
        tk.Label(box, text="Mode", bg=self.PN, fg=theme.DIM, font=theme.font(10)).pack(anchor="w", pady=(0, 8))
        row = tk.Frame(box, bg=self.PN); row.pack(anchor="w")
        self._mode_btns = {}
        for key, label in (("dark", "Dark"), ("black", "Black"), ("light", "Light")):
            b = Pill(row, label, lambda k=key: self._pick_mode(k), kind="dark", width=96, height=38)
            b.pack(side="left", padx=(0, 8))
            self._mode_btns[key] = b
        tk.Label(box, text="Accent colour", bg=self.PN, fg=theme.DIM, font=theme.font(10)).pack(
            anchor="w", pady=(22, 8))
        sw = tk.Frame(box, bg=self.PN); sw.pack(anchor="w")
        self._swatches = {}
        for name, col in theme.ACCENTS.items():
            c = tk.Canvas(sw, width=40, height=40, bg=self.PN, highlightthickness=0, cursor="hand2")
            c.pack(side="left", padx=(0, 6))
            c.bind("<Button-1>", lambda e, col=col: self._pick_accent(col))
            self._swatches[col.lower()] = c
        tk.Label(box, text="Takes effect after a restart (you'll be asked when you save).",
                 bg=self.PN, fg=theme.FAINT, font=theme.font(9)).pack(anchor="w", pady=(20, 0))
        self._paint_look()

    def _pick_mode(self, k):
        self._mode_var.set(k); self._paint_look()

    def _pick_accent(self, col):
        self._acc_var.set(col); self._paint_look()

    def _paint_look(self):
        for k, b in self._mode_btns.items():
            b.configure(kind="primary" if k == self._mode_var.get() else "dark")
        cur = self._acc_var.get().lower()
        for col, c in self._swatches.items():
            c.delete("all")
            if HAS_PIL:
                self._sw_refs = getattr(self, "_sw_refs", [])
                ph = theme.rr_photo(30, 30, 15, col); self._sw_refs.append(ph)
                c.create_image(20, 20, image=ph)
            else:
                c.create_oval(5, 5, 35, 35, fill=col, outline="")
            if col == cur:
                c.create_oval(2, 2, 38, 38, outline=theme.TEXT, width=2)
                c.create_line(13, 20, 18, 25, 27, 15, fill="white", width=3, capstyle="round", joinstyle="round")

    def _collect(self):
        """Every setting as it stands in the form (no side effects) - also used to spot unsaved changes."""
        c = {
            "theme_mode":     self._mode_var.get(),
            "theme_accent":   self._acc_var.get(),
            "tmdb_api_key":   self._v_tmdb_api_key.get().strip(),
            "fanart_api_key": self._v_fanart_api_key.get().strip(),
            "gemini_api_key": self._v_gemini_api_key.get().strip(),
            "omdb_api_key":   self._v_omdb_api_key.get().strip(),
            "yts_api_url":    self._v_yts_api_url.get().strip(),
        }
        for k, v in self._cv.items():
            try:
                c[k] = v.get()
            except tk.TclError:
                c[k] = 0
        c["runtime_check"] = bool(self._rt_var.get())
        try:
            c["runtime_tolerance"] = max(10, min(60, int(self._tol_var.get())))
        except (tk.TclError, ValueError):
            c["runtime_tolerance"] = 20
        c["health_check"] = bool(self._hc_var.get())
        c["builtin_player"] = bool(self._bp_var.get())
        c["player_resume"] = bool(self._pr_var.get())
        c["player_hwdec"] = bool(self._hw_var.get())
        c["player_splash"] = bool(self._sp_var.get())
        c["player_thumbs"] = bool(self._th_var.get())
        try:
            c["player_hold_speed"] = round(max(1.1, min(4.0, float(str(self._hs_var.get()).replace(",", ".")))), 2)
        except (tk.TclError, ValueError):
            c["player_hold_speed"] = 1.5
        c["_portable"] = bool(self._portable_var.get())
        c["_folder"] = self._folder_var.get().strip()
        c["_qbt"] = self._qb_form()                       # saved to qbittorrent.json (this computer), not config.json
        return c

    def _save(self):
        c = self._collect()
        c.pop("_folder", None)
        folder = self._folder_change()
        if folder is False:
            return                                            # told why; nothing has been saved yet
        portable = c.pop("_portable")
        qb = c.pop("_qbt")
        try:
            qbt.save_settings(qb)
        except OSError as ex:
            messagebox.showwarning("Downloads", f"Couldn't save the qBittorrent details: {ex}", parent=self.root)
        self._cfg.update(c)
        paths.save_boot(portable=portable)
        cfg_module.save(self._cfg)
        cfg = self._cfg
        self.close()
        if folder:
            self._on_save(cfg, folder=folder)
        else:
            self._on_save(cfg)


# ================================================================== #
#  Library grid tab                                                    #
# ================================================================== #

class LibraryTab(tk.Frame):
    """Virtualised poster grid drawn on ONE canvas (no child widgets).

    Only the rows on screen (plus a little overscan) own canvas items, so
    scrolling is just Tk moving pixels - no hundreds of embedded widgets
    repainting out of order (that was the tearing/stripe glitch).
    Mouse wheel and precision trackpads scroll in pixels.
    """
    POSTER_W = 160        # = the saved thumbnail size, so nothing is resampled
    POSTER_H = 240
    LOGO_H   = 0          # (logos live in the movie overlay now)
    TITLE_H  = 46
    PAD      = 8
    OVERSCAN = 2          # extra rows kept rendered above/below the viewport
    HDR_H    = 58         # collection header band

    def __init__(self, parent, get_path_fn, get_cfg_fn=None, mode="library", source=None):
        super().__init__(parent, bg=BG)
        self._mode       = mode        # "library" | "collections"
        self._src        = source      # collections tab reads the Library tab's data
        self._listeners  = []          # tabs to tell when data changes
        self._f          = ("", "All genres", 0.0)   # filter snapshot for this refresh
        self._search_job = None
        self._target     = 0.0
        self._anim_job   = None
        self._anim_t     = 0.0
        self._last_t     = 0.0
        self._get_path   = get_path_fn
        self._get_cfg    = get_cfg_fn or (lambda: {})
        self._colls      = {}          # franchise id -> collection (parts, name)
        self._coll_posters = {}        # missing film id -> greyed poster file
        self._meta_mem   = {}          # folder -> meta (in case the drive is read-only)
        self._rows       = []          # layout rows: (y, height, [view indices])
        self._row_ys     = []
        self._pos        = []          # view index -> (row y, column)
        self._enriching  = False
        self._enrich_ready = None
        self._enrich_prog  = None
        self._enrich_sig   = None
        self._force_next   = False
        self._suggested    = []         # 'Suggested for you' films (not in the library)
        self._suggesting   = False
        self._suggest_ready = False
        self._suggest_sig  = None
        self._movies     = []          # everything found by the last scan
        self._view       = []          # filtered + sorted list being displayed
        self._photos     = {}          # (path, kind) -> PhotoImage | False
        self._rendered   = set()       # indices that currently own canvas items
        self._pending    = set()       # (path, kind) keys being decoded
        self._done       = queue.Queue()
        self._stale      = queue.Queue()
        self._scan_ready = None
        self._scan_new   = []
        self._scanning   = False
        self._poster_pick = {}         # folder -> chosen poster (stable across rescans)
        self._blurs      = {1: {}}     # {(path, kind): the single blurred PhotoImage}
        self._blur_todo  = []          # (key, PIL blurs) waiting for a PhotoImage (built 2 per tick)
        self._img_items  = {}          # (idx, kind) -> (canvas item id, key)
        self._blur_lvl   = 0          # 0 sharp, 1 light, 2 strong
        self._v_smooth   = 0.0
        self._blur_job   = None
        self._last_top   = 0.0
        self._gen        = 0
        self._cols       = 1
        self._x0         = 0
        self._total_h    = 0
        self._last_w     = -1
        self._hover      = False
        self._resize_job = None
        self._render_job = None
        self._cell_w     = self.POSTER_W + 2 * self.PAD
        self._cell_h     = self.POSTER_H + self.LOGO_H + self.TITLE_H + 2 * self.PAD
        self._executor   = ThreadPoolExecutor(max_workers=4, thread_name_prefix="imgload")
        self._build()
        self.after(20, self._pump)

    # ---------------------------------------------------------------- #
    #  Layout                                                            #
    # ---------------------------------------------------------------- #

    def _build(self):
        head = tk.Frame(self, bg=BG, padx=36); head.pack(fill="x", pady=(24, 0))
        tk.Label(head, text={"library": "Movies", "collections": "Collections", "mylist": "My List"}[self._mode], bg=BG,
                 fg=theme.TEXT, font=theme.font(26, True)).pack(side="left")
        self._status = tk.Label(head, text="Click Scan library to load" if self._mode == "library"
                                else "", bg=BG, fg=theme.FAINT, font=theme.font(10))
        self._status.pack(side="left", padx=18, pady=(10, 0))
        ctrl = tk.Frame(self, bg=BG, padx=36, pady=14); ctrl.pack(fill="x")
        self._sort_var   = tk.StringVar(value="Title A→Z")
        self._genre_var  = tk.StringVar(value="All genres")
        self._rating_var = tk.StringVar(value="Any")
        self._show_var   = tk.StringVar(value="All")
        self._search_var = tk.StringVar()
        self._incomplete_var = tk.BooleanVar(value=False)
        self._genre_cb = None

        def _lbl(text, padx=(14, 6)):
            tk.Label(ctrl, text=text, bg=BG, fg=theme.DIM, font=theme.font(9)).pack(
                side="left", padx=padx)

        if self._mode in ("library", "mylist"):
            self._scan_btn = None
            if self._mode == "library":
                self._scan_btn = Pill(ctrl, "Scan library", self._scan, kind="dark", height=36)
                self._scan_btn.pack(side="left", padx=(0, 4))
            else:
                self._show_var.set("My List")
            _lbl("Sort", (0, 6) if self._mode == "mylist" else (14, 6))
            opts = ["Title A→Z", "Title Z→A", "Year ↑ (oldest)", "Year ↓ (newest)",
                    "🍅 Tomatometer ↓ (best)", "🍅 Tomatometer ↑ (worst)", "★ Rating ↓ (TMDB)",
                    "★ Rating ↑ (TMDB)", "Runtime ↑ (shortest)",
                    "Runtime ↓ (longest)", "Director A→Z", "Recently added", "Random 🎲"]
            ttk.Combobox(ctrl, textvariable=self._sort_var, values=opts,
                         state="readonly", width=22).pack(side="left")
            _lbl("Genre")
            self._genre_cb = ttk.Combobox(ctrl, textvariable=self._genre_var,
                                          values=["All genres"], state="readonly", width=14)
            self._genre_cb.pack(side="left")
            if self._mode == "library":
                _lbl("Show")
                ttk.Combobox(ctrl, textvariable=self._show_var, values=["All", "My List", "Unwatched", "Watched"],
                             state="readonly", width=10).pack(side="left")
        else:
            self._scan_btn = None
            Switch(ctrl, "Only incomplete collections", self._incomplete_var).pack(side="left")
            Pill(ctrl, "Rescan collections", self._src.rescan_collections, kind="dark").pack(
                side="left", padx=(18, 6))
            Pill(ctrl, "Export missing list", self._export_missing, kind="dark").pack(
                side="left", padx=6)

        self._search_pe = PillEntry(ctrl, textvariable=self._search_var, width=16, height=36)
        self._search_pe.pack(side="right", padx=(10, 0))
        tk.Label(ctrl, text="Search", bg=BG, fg=theme.DIM, font=theme.font(9)).pack(
            side="right", padx=(14, 6))

        # search is debounced: filtering on every keystroke made typing laggy
        self._search_var.trace_add("write", lambda *_: self._queue_refresh())
        for v in (self._sort_var, self._genre_var, self._incomplete_var, self._show_var):
            v.trace_add("write", lambda *_: self._refresh_grid())

        cf = tk.Frame(self, bg=BG); cf.pack(fill="both", expand=True, padx=(28, 0))
        self._sb = ttk.Scrollbar(cf, orient="vertical")
        self._canvas = tk.Canvas(cf, bg=BG, highlightthickness=0,
                                 yscrollcommand=self._on_yscroll)
        self._sb.config(command=self._canvas.yview)
        self._sb.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)

        self._canvas.bind("<Configure>", self._on_configure)
        self._canvas.bind("<Button-1>",  self._on_click)
        self._canvas.bind("<Motion>",    self._on_motion)

        # One global wheel binding; we only act when the pointer is over the
        # canvas.  (Windows delivers wheel/trackpad events to the focused
        # widget, so per-widget bindings never saw them.)
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_all(seq, self._on_wheel, add="+")
        try:
            self.bind_all("<TouchpadScroll>", self._on_touchpad, add="+")
        except tk.TclError:
            pass
        # ...and directly on every widget of this page (scrollbar, sort box, canvas,
        # toolbar): a widget-level "break" also stops the native handlers, so the
        # sort box can't change value and the scrollbar can't double-scroll.
        self._bind_wheel_tree(self)

    def _on_yscroll(self, first, last):
        self._sb.set(first, last)
        self._schedule_render()
        # Motion blur: fast scrolling swaps in vertically-smeared images; the
        # sharp ones return ~110 ms after the movement stops.
        top = float(first) * self._total_h
        now = time.perf_counter()
        v   = abs(top - self._last_top) / max(now - self._last_t, 0.004)   # px / second
        self._v_smooth = 0.55 * self._v_smooth + 0.45 * v
        self._last_top, self._last_t = top, now
        # blur strength follows scroll speed: none when slow, light, then strong when fast
        vs  = self._v_smooth
        lvl = 1 if vs >= 450 else 0
        if lvl and HAS_PIL:
            self._set_blur(lvl)
            if self._blur_job:
                self.after_cancel(self._blur_job)
            self._blur_job = self.after(110, lambda: self._set_blur(0))

    def _set_blur(self, lvl):
        if lvl == 0:
            self._blur_job = None
            self._v_smooth = 0.0
        if lvl == self._blur_lvl:
            return
        self._blur_lvl = lvl
        src = self._blurs[lvl] if lvl else self._photos
        for (_idx, _kind), (item, key) in list(self._img_items.items()):
            ph = src.get(key) or self._photos.get(key)
            if ph:
                try:
                    self._canvas.itemconfig(item, image=ph)
                except tk.TclError:
                    pass

    def _on_configure(self, e):
        if e.width < 50:
            return
        if e.width != self._last_w:
            self._last_w = e.width
            if self._resize_job:
                self.after_cancel(self._resize_job)
            self._resize_job = self.after(120, self._relayout)
        else:
            self._schedule_render()      # height-only change

    # ---------------------------------------------------------------- #
    #  Scrolling                                                         #
    # ---------------------------------------------------------------- #

    SCROLL_SPEED = 0.3          # 1.0 = native; 0.3 = 70% slower

    def _dbg(self, msg):
        """Set MOVIE_ORGANIZER_DEBUG=1 to log wheel events to ~/.movie_organizer/wheel_debug.log"""
        import os
        if not os.environ.get("MOVIE_ORGANIZER_DEBUG"):
            return
        try:
            p = Path.home() / ".movie_organizer" / "wheel_debug.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%H:%M:%S} {msg}\n")
        except Exception:
            pass

    @staticmethod
    def _is_notch(e):
        """True for a classic mouse-wheel click (needs the glide to look smooth).
        Touchpads send many small, already-smooth deltas: those are applied directly,
        with no smoothing delay."""
        if getattr(e, "num", None) in (4, 5):
            return True
        d = abs(getattr(e, "delta", 0) or 0)
        return d >= 120 and d % 120 == 0

    def _delta_px(self, e):
        num = getattr(e, "num", None)
        if   num == 4: return -90
        elif num == 5: return  90
        d = getattr(e, "delta", 0) or 0
        # Windows: 120 per notch, precision touchpads send small deltas;
        # macOS: tiny integers.  Everything becomes a pixel move.
        return -d * (8 if sys.platform == "darwin" else 1)

    def _on_wheel_local(self, e):
        """Event arrived AT a Library widget -> the pointer is over the Library."""
        try:
            if not self.winfo_viewable():
                return
            dy = self._delta_px(e)
            self._dbg(f"local  widget={e.widget} delta={getattr(e,'delta',None)} num={getattr(e,'num',None)}")
            if dy:
                self._scroll_by(dy * self.SCROLL_SPEED, self._is_notch(e))
            return "break"
        except Exception as exc:                      # never let a wheel event raise silently
            self._dbg(f"local  ERROR {exc!r}")

    def _on_wheel(self, e):
        """Global fallback.  Some Tk builds send wheel events to the FOCUSED widget
        (e.g. the search box) instead of the one under the mouse, so also accept
        the event whenever the pointer is anywhere over the Library page."""
        try:
            if moviedialog.ACTIVE is not None:      # movie overlay open: it owns the wheel
                return
            if not self.winfo_viewable():
                return
            g = self.grab_current()                   # a modal dialog (Settings) is open
            if g is not None and g.winfo_toplevel() is not self.winfo_toplevel():
                return
            px, py = self.winfo_pointerxy()
            x0, y0 = self.winfo_rootx(), self.winfo_rooty()
            inside = (x0 <= px < x0 + self.winfo_width() and
                      y0 <= py < y0 + self.winfo_height())
            self._dbg(f"global widget={e.widget} pointer=({px},{py}) box=({x0},{y0},"
                      f"{self.winfo_width()}x{self.winfo_height()}) inside={inside} "
                      f"delta={getattr(e,'delta',None)}")
            if not inside:
                return
            dy = self._delta_px(e)
            if dy:
                self._scroll_by(dy * self.SCROLL_SPEED, self._is_notch(e))
            return "break"
        except Exception as exc:
            self._dbg(f"global ERROR {exc!r}")

    def _on_touchpad(self, e):
        """Tk 8.7/9 sends precision-touchpad gestures as <TouchpadScroll>, NOT
        <MouseWheel> - which is why only the scrollbar (it handles that natively)
        reacted.  Same pointer-over-Library rule as the global wheel handler."""
        try:
            if moviedialog.ACTIVE is not None:      # movie overlay open: it owns the wheel
                return
            if not self.winfo_viewable():
                return
            g = self.grab_current()
            if g is not None and g.winfo_toplevel() is not self.winfo_toplevel():
                return
            px, py = self.winfo_pointerxy()
            x0, y0 = self.winfo_rootx(), self.winfo_rooty()
            if not (x0 <= px < x0 + self.winfo_width() and
                    y0 <= py < y0 + self.winfo_height()):
                return
            try:
                _dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
                dy = -float(dy)
            except Exception:
                dy = -float(e.delta)
            self._dbg(f"touchpad widget={e.widget} dy={dy}")
            if dy:
                self._scroll_by(dy * self.SCROLL_SPEED, False)
            return "break"
        except Exception as exc:
            self._dbg(f"touchpad ERROR {exc!r}")

    def _bind_wheel_tree(self, w):
        """Direct wheel bindings on every widget of the Library page."""
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            w.bind(seq, self._on_wheel_local, add="+")
        try:
            w.bind("<TouchpadScroll>", self._on_touchpad, add="+")
        except tk.TclError:
            pass                                    # older Tk without the event
        for ch in w.winfo_children():
            self._bind_wheel_tree(ch)

    GLIDE_MS = 40.0             # glide time (lower = snappier, higher = floatier)
    VMAX     = 9000.0           # px/second ceiling for the glide (effectively off)

    def _scroll_by(self, dy, smooth=True):
        """Input moves a TARGET and a timer glides to it.  Going through the timer (instead of
        moving the view on every event) is what keeps touchpads smooth: they fire events
        faster than the canvas can redraw, and applying each one directly made it lag."""
        if self._total_h <= 0:
            return
        P = 24.0                                   # small moves untouched; only big jumps are compressed
        if abs(dy) > P:
            dy = math.copysign(P + (abs(dy) - P) ** 0.8, dy)
        cv = self._canvas
        ch = cv.winfo_height()
        max_y = max(0, self._total_h - ch)
        cur = cv.canvasy(0)
        base = self._target if self._anim_job else cur
        self._target = min(max(base + dy, cur - 2 * ch, 0), min(cur + 2 * ch, max_y))
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _anim(self):
        self._anim_job = None
        if self._total_h <= 0:
            return
        now = time.perf_counter()
        dt  = min(now - self._anim_t, 0.05)
        self._anim_t = now
        cur  = self._canvas.canvasy(0)
        diff = self._target - cur
        if abs(diff) < 0.6:
            step, again = diff, False
        else:
            step  = diff * (1 - math.exp(-dt / (self.GLIDE_MS / 1000.0)))
            step  = math.copysign(min(max(abs(step), 0.8), self.VMAX * dt + 0.8), diff)
            again = True
        self._canvas.yview_moveto((cur + step) / self._total_h)
        if again:
            self._anim_job = self.after(3, self._anim)

    # ---------------------------------------------------------------- #
    #  Scan                                                              #
    # ---------------------------------------------------------------- #

    def _scan(self):
        self.scan(silent=False)

    def scan(self, silent=True):
        """(Re)scan the library.  silent=True never pops up dialogs (auto-scans)."""
        if self._mode != "library":
            return self._src.scan(silent)
        if self._scanning:
            return
        path = (self._get_path() or "").strip()
        if not path or not Path(path).exists():
            if not silent:
                messagebox.showwarning("No folder", "Select a folder first (top bar).")
            return
        self._scanning = True
        self._scan_btn.config(state="disabled")
        self._status.config(text="Scanning…")

        def worker():
            movies = []
            root   = Path(path)
            for d in sorted(root.iterdir()):
                if not d.is_dir() or d.name.startswith("."):       # (".foyer" = Foyer's own data)
                    continue
                shown = re.sub(r'\s*\(copy\d*\)\s*$', '', d.name)
                m     = re.match(r'^(.+?)\s*\((\d{4})\)\s*$', shown)
                title = m.group(1).strip() if m else shown
                year  = m.group(2)         if m else ""
                meta  = d / "metamedia"
                p_dir = meta / "posters"
                l_dir = meta / "logos"
                posters = sorted(p_dir.glob("*.*")) if p_dir.exists() else []
                logos   = sorted(l_dir.glob("*.*")) if l_dir.exists() else []
                try:    added = d.stat().st_mtime
                except OSError: added = 0
                meta = libmeta.read_info(d)
                if not libmeta.has_details(meta):
                    meta = self._meta_mem.get(str(d)) or meta
                movies.append({
                    "title": title, "year": year, "folder": d, "added": added,
                    "poster": self._pick_poster(d, posters),
                    "logo":   logos[0] if logos else None,
                    "meta":   meta,
                })
            self._scan_new   = movies
            self._scan_ready = True            # picked up by _pump on the UI thread

        threading.Thread(target=worker, daemon=True).start()

    def _pick_poster(self, folder, posters):
        if not posters:
            return None
        cur = self._poster_pick.get(folder)
        if cur not in posters:
            cur = self._poster_pick[folder] = random.choice(posters)
        return cur

    def _start_suggest(self):
        """Background: TMDB recommendations for a sample of your films -> self._suggested."""
        key = (self._get_cfg().get("tmdb_api_key") or "").strip()
        if self._mode != "library" or self._suggesting or not key or self._enriching:
            return
        movies = list(self._movies)
        if not any(m.get("meta") for m in movies):
            return
        sig = (len([m for m in movies if m.get("meta")]), userdata.count("list"), userdata.count("watched"),
               len(self._colls))
        if sig == self._suggest_sig:
            return
        self._suggest_sig = sig
        self._suggesting = True
        owned = {m["meta"]["tmdb_id"] for m in movies if m.get("meta")}
        exclude = {p["id"] for c in self._colls.values() for p in libmeta.missing_parts(c, owned)}

        def work():
            try:
                sess = requests.Session()
                items = libmeta.suggestions(movies, key, sess, lambda m, k: userdata.has(k, m), exclude)
                if HAS_PIL:
                    with ThreadPoolExecutor(max_workers=4) as ex:
                        paths = list(ex.map(lambda it: libmeta.ensure_suggest_poster(it, sess), items))
                    for it, pth in zip(items, paths):
                        it["poster"] = str(pth) if pth else None
                    items = [it for it in items if it.get("poster")]
                self._suggested = items[:30]
            except Exception:
                traceback.print_exc()
            self._suggesting = False
            self._suggest_ready = True
        threading.Thread(target=work, daemon=True).start()

    def _on_scan_done(self):
        sig = [(str(m["folder"]), str(m["poster"]), str(m["logo"])) for m in self._scan_new]
        changed = sig != getattr(self, "_scan_sig", None)
        self._scan_sig = sig
        self._movies = self._scan_new
        self._status.config(text=f"{len(self._movies)} movies found")
        self._scan_btn.config(state="normal")
        self._update_genres()
        if changed or not self._view:      # unchanged library -> keep scroll position
            self._refresh_grid()           # (_scanning still True: no re-scan loop)
        self._scanning = False
        force, self._force_next = self._force_next, False
        if force or sig != self._enrich_sig:
            self._start_enrich(sig, force=force)
        else:
            self._start_suggest()
        for l in self._listeners:
            l.source_changed()

    # ---------------------------------------------------------------- #
    #  Details + franchises (background)                                 #
    # ---------------------------------------------------------------- #

    def rescan_collections(self):
        """Button: rescan the folder, then re-fetch every movie's details + franchise lists."""
        if self._enriching or self._scanning:
            return
        if not (self._get_cfg().get("tmdb_api_key") or "").strip():
            messagebox.showwarning("TMDB key needed", "Add your TMDB key in ⚙ Settings first.")
            return
        self._force_next = True
        self.scan(silent=True)

    def _start_enrich(self, sig, force=False):
        key = (self._get_cfg().get("tmdb_api_key") or "").strip()
        if self._enriching or not key:
            return
        self._enriching = True
        self._enrich_sig = sig
        movies, cfg = list(self._movies), self._get_cfg()

        def worker():
            try:
                sess = requests.Session()
                mt   = matcher_mod.Matcher(cfg, sess)
                omdb = (cfg.get("omdb_api_key") or "").strip()
                todo = movies if force else [m for m in movies if libmeta.needs_update(m.get("meta"), omdb)]
                done = [0]

                def one(m):
                    meta = libmeta.get_meta(m["folder"], m["title"], m["year"], key, sess, mt, refresh=force, omdb_key=omdb)
                    if meta:
                        m["meta"] = meta
                        m["_hay"] = None
                        self._meta_mem[str(m["folder"])] = meta
                    done[0] += 1
                    self._enrich_prog = ("details", done[0], len(todo))
                if todo:
                    with ThreadPoolExecutor(max_workers=4) as ex:
                        list(ex.map(one, todo))
                cids = {(m.get("meta") or {}).get("collection", {}).get("id")
                        for m in movies if (m.get("meta") or {}).get("collection")}
                self._enrich_prog = ("franchises", 0, len(cids))
                self._colls = libmeta.get_collections(sorted(c for c in cids if c), key, sess, force=force)
                owned = {m["meta"]["tmdb_id"] for m in movies if m.get("meta")}
                posters = {}
                for coll in self._colls.values():
                    for part in libmeta.missing_parts(coll, owned):
                        pp = libmeta.ensure_poster(part, sess) if HAS_PIL else None
                        if pp:
                            posters[part["id"]] = str(pp)
                self._coll_posters = posters
            except Exception:
                traceback.print_exc()
            self._enrich_ready = True

        threading.Thread(target=worker, daemon=True).start()

    def _on_enrich_done(self):
        self._enriching = False
        self._enrich_prog = None
        self._start_suggest()
        self._update_genres()
        owned = {m["meta"]["tmdb_id"] for m in self._movies if m.get("meta")}
        inc = sum(1 for c in self._colls.values()
                  if any((m.get("meta") or {}).get("collection", {}) and
                         m["meta"]["collection"]["id"] == c["id"] for m in self._movies)
                  and libmeta.missing_parts(c, owned))
        self._status.config(text=f"{len(self._movies)} movies · {len(self._colls)} franchises"
                                 f" · {inc} incomplete")
        self._refresh_grid(keep=True)
        for l in self._listeners:
            l.source_changed()

    def _update_genres(self):
        if self._genre_cb is None:
            return
        gs = sorted({g for m in self._movies for g in (m.get("meta") or {}).get("genres", [])})
        self._genre_cb.config(values=["All genres"] + gs)
        if self._genre_var.get() not in ["All genres"] + gs:
            self._genre_var.set("All genres")

    def _export_missing(self):
        rows = libmeta.missing_report(self._movies, self._colls)
        if not rows:
            messagebox.showinfo("Missing films",
                "Nothing missing - or franchise details are still loading.\n"
                "(Needs a TMDB key and a scanned library.)")
            return
        fn = filedialog.asksaveasfilename(
            title="Save missing films", defaultextension=".csv", initialfile="missing_movies.csv",
            filetypes=[("CSV (Excel)", "*.csv"), ("Text list", "*.txt")])
        if not fn:
            return
        try:
            if fn.lower().endswith(".txt"):
                with open(fn, "w", encoding="utf-8") as f:
                    for coll, title, year, _url in rows:
                        f.write(f"{title} ({year})  —  {coll}\n")
            else:
                with open(fn, "w", encoding="utf-8-sig", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(["Collection", "Title", "Year", "TMDB"])
                    w.writerows(rows)
            messagebox.showinfo("Saved", f"{len(rows)} missing films saved to\n{fn}")
        except OSError as ex:
            messagebox.showwarning("Could not save", str(ex))

    # ---------------------------------------------------------------- #
    #  Grid                                                              #
    # ---------------------------------------------------------------- #

    def _snapshot(self):
        self._f = (self._search_var.get().lower().strip(), self._genre_var.get(), 0.0)
        self._show = self._show_var.get()

    def _passes(self, m):
        q, g, rmin = self._f
        meta = m.get("meta") or {}
        if q:
            h = m.get("_hay")
            if h is None:
                h = m["_hay"] = " | ".join(
                    [m["title"].lower(), (meta.get("director") or "").lower()]
                    + [x.lower() for x in meta.get("genres", [])])
            if q not in h:
                return False
        if g != "All genres" and g not in meta.get("genres", []):
            return False
        if rmin and (meta.get("rating") or 0) < rmin:
            return False
        show = getattr(self, "_show", "All")
        if show != "All":
            if show == "My List" and not userdata.has("list", m):          return False
            if show == "Watched" and not userdata.has("watched", m):       return False
            if show == "Unwatched" and userdata.has("watched", m):         return False
        return True

    def _queue_refresh(self):
        if self._search_job:
            self.after_cancel(self._search_job)
        self._search_job = self.after(160, self._refresh_grid)

    def _filtered_sorted(self):
        movies = [m for m in self._movies if self._passes(m)]
        s = self._sort_var.get()
        meta = lambda m: m.get("meta") or {}
        def num(field, rev):          # unknowns always last
            have = [m for m in movies if meta(m).get(field) is not None]
            none = [m for m in movies if meta(m).get(field) is None]
            have.sort(key=lambda m: meta(m)[field], reverse=rev)
            return have + none
        if   s == "Title A→Z":             movies.sort(key=lambda m: m["title"].lower())
        elif s == "Title Z→A":             movies.sort(key=lambda m: m["title"].lower(), reverse=True)
        elif s == "Year ↑ (oldest)":       movies.sort(key=lambda m: m["year"])
        elif s == "Year ↓ (newest)":       movies.sort(key=lambda m: m["year"], reverse=True)
        elif s == "🍅 Tomatometer ↓ (best)":  movies = num("rt", True)
        elif s == "🍅 Tomatometer ↑ (worst)": movies = num("rt", False)
        elif s == "★ Rating ↓ (TMDB)":     movies = num("rating", True)
        elif s == "★ Rating ↑ (TMDB)":     movies = num("rating", False)
        elif s == "Runtime ↑ (shortest)":  movies = num("runtime", False)
        elif s == "Runtime ↓ (longest)":   movies = num("runtime", True)
        elif s == "Director A→Z":
            have = sorted((m for m in movies if meta(m).get("director")),
                          key=lambda m: meta(m)["director"].lower())
            movies = have + [m for m in movies if not meta(m).get("director")]
        elif s == "Recently added":        movies.sort(key=lambda m: m.get("added", 0), reverse=True)
        elif s == "Random 🎲":             random.shuffle(movies)
        return movies

    def _refresh_grid(self, keep=False):
        """New data / sort / filter: recompute the view (keep=True keeps the scroll spot)."""
        if self._search_job:
            self.after_cancel(self._search_job); self._search_job = None
        self._snapshot()
        if self._mode == "collections":
            return self._refresh_collections(keep)
        if self._mode == "mylist":                       # the watch-later list: same grid, fixed filter
            self._movies = self._src._movies
            self._update_genres()
            self._view = self._filtered_sorted()
            n = userdata.count("list")
            self._msg = "" if n else "Your list is empty.\nOpen any film and press the + button to add it here."
            self._status.config(text=f"{len(self._view)} of {n} films" if n else "")
            self._relayout(reset=not keep)
            return
        if not self._movies and not self._scanning:
            self.scan(silent=True)         # nothing loaded yet -> load now
        self._msg = ""
        self._view = self._filtered_sorted()
        self._relayout(reset=not keep)

    # -- Collections tab ------------------------------------------------
    def source_changed(self):
        self._refresh_grid(keep=True)

    def _refresh_collections(self, keep):
        src = self._src
        self._movies, self._colls, self._coll_posters = src._movies, src._colls, src._coll_posters
        key = (self._get_cfg().get("tmdb_api_key") or "").strip()
        ready = src._enrich_sig is not None and not src._enriching
        if not key:
            self._view, self._msg = [], "Add your TMDB key in ⚙ Settings to see collections."
        elif not ready:
            self._view, self._msg = [], "Going through your movies…"
        else:
            flat = sorted((m for m in self._movies if self._passes(m)), key=lambda m: m["title"].lower())
            self._view = libmeta.build_collections_view(
                self._movies, self._colls, flat, self._passes,
                self._incomplete_var.get(), self._coll_posters)
            owned = {m["meta"]["tmdb_id"] for m in self._movies if m.get("meta")}
            inc = sum(1 for h in self._view if h.get("kind") == "header" and h.get("total")
                      and not h["complete"])
            self._status.config(text=f"{len([h for h in self._view if h.get('total')])} franchises"
                                     f" · {inc} incomplete")
            self._msg = "" if self._view else "Nothing to show."
        self._relayout(reset=not keep)

    def _relayout(self, reset=False):
        """Recompute columns, rows (headers own a whole row) and scroll height."""
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = None
        cv = self._canvas
        frac = 0.0 if (reset or not self._total_h) else cv.canvasy(0) / self._total_h

        self._gen += 1
        self._ring_idx = None
        cv.delete("all")
        self._rendered = set()
        self._img_items.clear()

        w = max(cv.winfo_width(), self._cell_w)
        self._cols = max(1, w // self._cell_w)
        self._x0   = 0                      # left-aligned, flush with the page heading

        rows, pos, y, cur = [], [None] * len(self._view), 0, []

        def flush():
            nonlocal y, cur
            if cur:
                rows.append((y, self._cell_h, cur))
                for c, i in enumerate(cur):
                    pos[i] = (y, c)
                y += self._cell_h
                cur = []
        for i, it in enumerate(self._view):
            if it.get("kind") == "header":
                flush()
                rows.append((y, self.HDR_H, [i])); pos[i] = (y, 0); y += self.HDR_H
            else:
                cur.append(i)
                if len(cur) == self._cols:
                    flush()
        flush()
        self._rows, self._pos, self._row_ys, self._total_h = rows, pos, [r[0] for r in rows], y
        cv.configure(scrollregion=(0, 0, w, max(y, 1)))
        cv.yview_moveto(frac)
        self._target = cv.canvasy(0)
        if getattr(self, "_msg", ""):
            cv.create_text(w // 2, 120, text=self._msg, fill=theme.DIM, font=(theme.family(), 12), tags="msg")
        self._render_visible()

    def _schedule_render(self):
        if self._render_job is None:
            self._render_job = self.after_idle(self._render_visible)

    def _render_visible(self):
        self._render_job = None
        if not self._view or not self._rows:
            return
        cv  = self._canvas
        top = cv.canvasy(0)
        bot = top + cv.winfo_height()
        r0  = max(0, bisect.bisect_right(self._row_ys, top) - 1 - self.OVERSCAN)
        r1  = min(len(self._rows) - 1, bisect.bisect_right(self._row_ys, bot) + self.OVERSCAN)
        want = set()
        for r in range(r0, r1 + 1):
            want.update(self._rows[r][2])

        old = self._rendered
        self._rendered = want                 # set first: loader threads read it
        for idx in old - want:
            cv.delete(f"c{idx}")
            self._img_items.pop((idx, "poster"), None)
            self._img_items.pop((idx, "logo"), None)
        for idx in sorted(want - old):
            self._draw_cell(idx)

    # ---------------------------------------------------------------- #
    #  Cells                                                             #
    # ---------------------------------------------------------------- #

    def _cell_xy(self, idx):
        y, col = self._pos[idx]
        return (self._x0 + col * self._cell_w + self.PAD, y + self.PAD)

    def _draw_header(self, idx, m):
        cv, tag = self._canvas, f"c{idx}"
        y, _ = self._pos[idx]
        x1 = self._x0 + self.PAD
        x2 = self._x0 + self._cols * self._cell_w - self.PAD
        if m["total"] is None:
            txt, col = f"{m['title']}   ({m['have']})", theme.DIM
        elif m["complete"]:
            txt, col = f"{m['title']}   {m['have']}/{m['total']}  ✓ complete", theme.GOOD
        else:
            txt, col = f"{m['title']}   {m['have']}/{m['total']}", theme.TEXT
        cv.create_text(x1, y + 8, anchor="nw", text=txt, fill=col,
                       font=(theme.family(), 15, "bold"), tags=tag)
        if m.get("missing"):
            ms = m["missing"] if len(m["missing"]) < 170 else m["missing"][:167] + "…"
            cv.create_text(x1, y + 36, anchor="nw", text="missing: " + ms, fill=theme.WARN,
                           font=(theme.family(), 9), width=max(200, x2 - x1), tags=tag)
        cv.create_line(x1, y + self.HDR_H - 4, x2, y + self.HDR_H - 4, fill=theme.BORDER, tags=tag)

    def _draw_cell(self, idx):
        m   = self._view[idx]
        if m.get("kind") == "header":
            return self._draw_header(idx, m)
        missing = m.get("kind") == "missing"
        cv  = self._canvas
        tag = f"c{idx}"
        pw, ph = self.POSTER_W, self.POSTER_H
        px, py = self._cell_xy(idx)

        if HAS_PIL:
            self._ph_cache = getattr(self, "_ph_cache", {})
            k = ("m" if missing else "p", pw, ph)
            if k not in self._ph_cache:
                self._ph_cache[k] = theme.rr_photo(pw, ph, 6, theme.MISS[0] if missing else theme.CARD,
                                                   theme.MISS[1] if missing else theme.BORDER)
            cv.create_image(px, py, anchor="nw", image=self._ph_cache[k], tags=tag)
        else:
            theme.rrect(cv, px, py, px + pw, py + ph, 4, fill=theme.CARD, outline=theme.BORDER, tags=tag)
        cv.create_text(px + pw // 2, py + ph // 2, text="▶" if not missing else "＋",
                       fill=theme.BORDER2, font=(theme.family(), 20), tags=(tag, f"ph{idx}"))
        meta  = m.get("meta") or {}
        bits  = [b for b in (m.get("year"),
                             f"{meta['runtime']} min" if meta.get("runtime") else "") if b]
        cv.create_text(px, py + ph + 9, text=m["title"], fill=theme.FAINT if missing else theme.TEXT2,
                       font=(theme.family(), 9, "bold"), width=pw, anchor="nw", tags=tag)
        if bits:
            cv.create_text(px, py + ph + 27, text=" · ".join(bits), fill=theme.FAINT,
                           font=(theme.family(), 8), width=pw, anchor="nw", tags=tag)
        if meta.get("rt") is not None or meta.get("imdb_rating"):      # small score tag, top-left
            lab = f"{meta['rt']}%" if meta.get("rt") is not None else f"{meta['imdb_rating']:.1f}"
            col = theme.RT_RED if meta.get("rt") is not None else theme.GOLD
            bw = 8 * len(lab) + 12
            if HAS_PIL:
                self._ph_cache[("b", bw)] = bp = self._ph_cache.get(("b", bw)) or theme.rr_photo(bw, 18, 3, (0, 0, 0, 175))
                cv.create_image(px + 6, py + 6, anchor="nw", image=bp, tags=(tag, f"badge{idx}"))
            cv.create_text(px + 12, py + 15, anchor="w", text=lab, fill=col,
                           font=(theme.family(), 8, "bold"), tags=(tag, f"badge{idx}"))
        if not missing and userdata.has("watched", m):                  # green tick, top-right
            cv.create_oval(px + pw - 30, py + 8, px + pw - 8, py + 30, fill=theme.GOOD, outline="",
                           tags=(tag, f"badge{idx}"))
            cv.create_text(px + pw - 19, py + 19, text="✓", fill="#0b0b0b",
                           font=(theme.family(), 9, "bold"), tags=(tag, f"badge{idx}"))
        if missing:
            cv.create_rectangle(px + 8, py + ph - 28, px + pw - 8, py + ph - 8, fill="#2a2110",
                                outline="", tags=(tag, f"badge{idx}"))
            cv.create_text(px + pw // 2, py + ph - 18, text="MISSING", fill=theme.WARN,
                           font=(theme.family(), 8, "bold"), tags=(tag, f"badge{idx}"))

        if HAS_PIL:
            self._place_image(idx, "poster", m["poster"])

    def _place_image(self, idx, kind, path):
        if not path:
            return
        key = (str(path), kind)
        if key in self._photos:
            if self._photos[key]:
                self._put_image(idx, kind, key)
            return
        if key in self._pending:
            return                      # already loading; result will draw it
        self._pending.add(key)
        self._executor.submit(self._load, key, path, kind, idx, self._gen)

    def _put_image(self, idx, kind, key):
        cv  = self._canvas
        tag = f"c{idx}"
        px, py = self._cell_xy(idx)
        photo = (self._blurs[self._blur_lvl].get(key) if self._blur_lvl else None) or self._photos[key]
        if kind == "poster":
            cv.delete(f"ph{idx}")
            item = cv.create_image(px, py, anchor="nw", image=photo, tags=tag)
            cv.tag_raise(f"badge{idx}")
        else:
            item = cv.create_image(px, py + self.POSTER_H, anchor="nw", image=photo, tags=tag)
        self._img_items[(idx, kind)] = (item, key)

    def _load(self, key, path, kind, idx, gen):
        """Thread pool: decode + resize only (PhotoImage is made on the UI thread)."""
        if gen != self._gen or idx not in self._rendered:
            self._pending.discard(key)  # scrolled away already - skip the work
            self._stale.put(key)        # ...but if a newer layout wants it, the UI thread re-requests it
            return
        # small pre-shrunk copy from metamedia/thumbs (created on first use / repaired if broken)
        img = libmeta.load_thumb(path, kind)
        if img is not None and img.size != (self.POSTER_W, self.POSTER_H):
            img = img.resize((self.POSTER_W, self.POSTER_H), Image.LANCZOS)
        if img is not None and HAS_PIL:
            img = theme.round_corners(img, 6, theme.BG)
        blur = None
        if img is not None:                    # ONE blurred copy: vertical smear = scroll motion blur
            w, h = img.size
            smear = img.resize((w, max(2, h // 8)), Image.BILINEAR).resize((w, h), Image.BILINEAR)
            blur = (Image.blend(img, smear, 0.45),)
        self._done.put((key, kind, idx, gen, img, blur))

    def _pump(self):
        """UI thread: turn decoded images into PhotoImages and draw them."""
        try:
            for _ in range(6):                  # cap per tick -> UI stays responsive
                key, kind, idx, gen, img, blur = self._done.get_nowait()
                self._pending.discard(key)
                photo = ImageTk.PhotoImage(img) if img is not None else False
                self._photos[key] = photo
                if blur is not None:
                    self._blur_todo.append((key, blur))
                if photo and gen == self._gen and idx in self._rendered:
                    self._put_image(idx, kind, key)
        except queue.Empty:
            pass
        stale = set()
        try:
            while True:
                stale.add(self._stale.get_nowait())
        except queue.Empty:
            pass
        if stale and self._view:
            for idx in list(self._rendered):
                if idx < len(self._view):
                    m = self._view[idx]
                    for kind in ("poster", "logo"):
                        pth = m.get(kind)
                        if pth and (str(pth), kind) in stale:
                            self._place_image(idx, kind, m[kind])
        # blurred versions are built lazily, 2 posters per tick, newest (= on screen) first,
        # so decoding never causes a hitch; until one exists the sharp image is used
        for _ in range(1):
            if not self._blur_todo:
                break
            key, bl = self._blur_todo.pop()
            if key in self._photos:
                for n, im in enumerate(bl, 1):
                    self._blurs[n][key] = ImageTk.PhotoImage(im)
        if len(self._blur_todo) > 400:
            del self._blur_todo[:-200]
        if len(self._photos) > 500:                    # keep memory bounded on huge libraries
            keep = {k for (_i, k) in self._img_items.values()}
            for k in [k for k in self._photos if k not in keep][:len(self._photos) - 380]:
                self._photos.pop(k, None)
                self._blurs[1].pop(k, None)
        if self._scan_ready:
            self._scan_ready = None
            self._on_scan_done()
        if self._suggest_ready:
            self._suggest_ready = False
            for l in self._listeners:
                l.source_changed()
        if self._enrich_ready:
            self._enrich_ready = None
            self._on_enrich_done()
        elif self._enriching and self._enrich_prog:
            what, i, n = self._enrich_prog
            self._status.config(text=f"Loading {what}… {i}/{n}" if n else f"Loading {what}…")
        if self._mode == "collections" and self._src._enriching and self._src._enrich_prog:
            what, i, n = self._src._enrich_prog
            txt = f"Going through your movies… ({what} {i}/{n})" if n else f"Going through your movies… ({what})"
            self._status.config(text=txt)
            self._canvas.itemconfig("msg", text=txt)
        self.after(20, self._pump)

    # ---------------------------------------------------------------- #
    #  Clicks - always open the movie FOLDER                             #
    # ---------------------------------------------------------------- #

    def _idx_at(self, e):
        x = self._canvas.canvasx(e.x) - self._x0
        y = self._canvas.canvasy(e.y)
        if x < 0 or y < 0 or not self._rows:
            return None
        r = bisect.bisect_right(self._row_ys, y) - 1
        if r < 0 or r >= len(self._rows):
            return None
        _y, _h, items = self._rows[r]
        if self._view[items[0]].get("kind") == "header":
            return None
        col = int(x // self._cell_w)
        return items[col] if col < len(items) else None

    def _on_motion(self, e):
        idx = self._idx_at(e)
        over = idx is not None
        if over != self._hover:
            self._hover = over
            self._canvas.config(cursor="hand2" if over else "")
        if idx != getattr(self, "_ring_idx", None):
            self._ring_idx = idx
            self._canvas.delete("ring")
            if idx is not None:
                px, py = self._cell_xy(idx)
                self._canvas.create_rectangle(px - 2, py - 2, px + self.POSTER_W + 2, py + self.POSTER_H + 2,
                                              outline=theme.TEXT, width=2, tags="ring")

    def _on_click(self, e):
        idx = self._idx_at(e)
        if idx is None:
            return
        m = self._view[idx]
        if m.get("kind") == "missing":                 # not on disk: show it on TMDB
            webbrowser.open(f"https://www.themoviedb.org/movie/{m['tmdb_id']}")
        else:
            moviedialog.MovieDialog(self.winfo_toplevel(), m)   # pop-up with banner, facts, Play

    def _open_movie(self, folder: Path):
        import os, subprocess
        try:
            if   sys.platform.startswith("win"): os.startfile(str(folder))
            elif sys.platform == "darwin":       subprocess.Popen(["open", str(folder)])
            else:                                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as ex:
            messagebox.showwarning("Can't open folder", str(ex))


# ================================================================== #
#  Main App                                                            #
# ================================================================== #

class _SlideGhost(tk.Toplevel):
    """A borderless window holding a still picture of the page that is leaving.  It is a window of its own (not a
    child of the app), so Windows composes it ABOVE the app: sliding it away costs the app nothing to repaint,
    and the real page underneath - fully drawn before the slide starts - is simply uncovered.  (Dragging real
    pages across each other left trails of repeated, squashed copies on big scaled screens.)
    d > 0: the picture slides UP and out (you went down the rail); d < 0: DOWN and out."""

    def __init__(self, app, pic, rect, d):
        super().__init__(app)
        self.withdraw()
        self.overrideredirect(True)
        self.configure(bg=BG)
        self.x, self.y, self.w, self.h = rect
        self.d = d
        self.cv = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        self.ph = ImageTk.PhotoImage(pic)
        self.item = self.cv.create_image(0, self.h if d > 0 else 0, image=self.ph, anchor="sw" if d > 0 else "nw")
        self.geometry(f"{self.w}x{self.h}+{self.x}+{self.y}")
        self.deiconify()
        self.update_idletasks()

    def set(self, p):
        """p = how much of the picture has gone (0 .. 1)."""
        gone = round(max(0.0, min(1.0, p)) * self.h)
        hv = max(1, self.h - gone)
        if self.d > 0:                       # top edge fixed, bottom edge rises; the picture keeps its bottom
            self.cv.coords(self.item, 0, hv)
            self.geometry(f"{self.w}x{hv}+{self.x}+{self.y}")
        else:                                # bottom edge fixed, top edge falls; the picture keeps its top
            self.geometry(f"{self.w}x{hv}+{self.x}+{self.y + gone}")
        self.update_idletasks()


class App(tk.Tk):
    def __init__(self):
        theme.set_app_identity()                          # own taskbar identity (Windows), before any window
        super().__init__()
        self.title(theme.APP_NAME)
        self.geometry("1280x820"); self.minsize(940, 640)
        theme.setup(self)
        try:                                              # accent-coloured reel icon (window + taskbar)
            self._icon = ImageTk.PhotoImage(theme.app_icon(64))
            if sys.platform.startswith("win"):
                theme.set_app_identity(self)              # crisp multi-size .ico for the taskbar
            else:
                self.iconphoto(True, self._icon)
        except Exception:
            pass
        last = paths.last_path() or cfg_module.load().get("last_path", "")
        first_portable = False
        if last and paths.wants_portable() and Path(last).is_dir():
            first_portable = paths.switch(last) == "created"      # settings live on the drive (made on first run)
        self._cfg        = cfg_module.load()
        self._path_var   = tk.StringVar(value=last)
        self._stop_event = threading.Event()
        self._running    = False
        self._thumb_ref  = self._banner_ref = None
        self._build_ui()
        if first_portable:
            self.after(900, lambda: messagebox.showinfo(
                "Settings now travel with your drive", "Foyer keeps its settings (API keys, My List, preferences) "
                "in a hidden .foyer folder inside your movie folder, so they follow the drive to any computer.\n\n"
                "Turn this off in Settings > About."))
        self.after(60, lambda: theme.style_titlebar(self))      # dark/light native title bar (Windows)
        theme.keep_titlebar(self)                                 # ...and put it back if Windows rebuilds the frame

    # ---------------------------------------------------------------- #
    #  Top-level layout                                                  #
    # ---------------------------------------------------------------- #

    def _build_ui(self):
        player.CFG = lambda: self._cfg                          # the built-in player reads (and keeps) its settings here
        body = tk.Frame(self, bg=BG); body.pack(fill="both", expand=True)
        self._guard = healthui.Guard(self, lambda: self._path_var.get())
        self._alarm = healthui.Banner(self, self._guard, before=body)      # big red strip (only when needed)
        self._guard.listeners.append(self._refresh_health)
        self._guard.progress_listeners.append(self._refresh_health)
        items = [("search", "Search"), ("home", "Home"), ("movies", "Movies"),
                 ("browse", "Browse"), ("mylist", "My List"), ("collections", "Collections"),
                 ("organizer", "Organizer"), ("downloads", "Downloads"),
                 ("shuffle", "Surprise me"), ("settings", "Settings")]
        self._rail = theme.Rail(body, items, self._rail_select, active="home",
                                bottom=("shuffle", "settings"))
        self._rail.icon_for = {"downloads": "download"}
        self._rail.pack(side="left", fill="y")
        if HAS_PIL:                                       # brand tile at the top of the rail (click = Home)
            self._rail_logo = ImageTk.PhotoImage(theme.app_icon(38))
            self._rail.set_logo(self._rail_logo)
        self._stage = tk.Frame(body, bg=BG); self._stage.pack(side="left", fill="both", expand=True)

        path = lambda: self._path_var.get()
        org = tk.Frame(self._stage, bg=BG); self._build_organizer(org)
        self._library = LibraryTab(self._stage, path, lambda: self._cfg)
        self._collections = LibraryTab(self._stage, path, lambda: self._cfg,
                                       mode="collections", source=self._library)
        self._mylist = LibraryTab(self._stage, path, lambda: self._cfg, mode="mylist", source=self._library)
        self._home = home_mod.HomePage(self._stage, self._library, lambda: self._cfg,
                                       self._open_overlay, self._browse)
        self._browse_page = browse_mod.BrowsePage(self._stage, self._library, lambda: self._cfg)
        self._downloads = downloads_mod.DownloadsPage(
            self._stage, self._library, lambda: self._cfg,
            open_movie=self._open_overlay, open_settings=lambda: self._open_settings("downloads"),
            go_browse=lambda: self._show_page("browse"),
            on_badge=lambda n: self._rail.set_badge("downloads", n),
            get_folder=lambda: self._path_var.get())
        self._browse_page.on_download = self._downloads.refresh          # 'Download' in Browse -> the page looks again
        self._library._listeners += [self._collections, self._mylist, self._home, self._browse_page, self._downloads]
        moviedialog.POOL = lambda: self._library._movies
        moviedialog.ON_CHANGED = lambda: self._library.scan(silent=True)      # after Fix match re-files a film
        userdata.on_change(self._marks_changed)
        self._pages = {"home": self._home, "movies": self._library, "browse": self._browse_page,
                       "mylist": self._mylist,
                       "collections": self._collections, "organizer": org, "downloads": self._downloads}
        self._cur_page = None
        self._sl = self._sl_job = None

        self._scan_job = None
        self._path_var.trace_add("write", lambda *_: self._queue_autoscan())
        self._show_page("home")
        self.after(250, self._warm_pages)
        self.after(400, lambda: self._library.scan(silent=True))
        self._refresh_revert_btn()
        self._refresh_health()
        self.after(1800, self._startup_check)
        self.after(60000, self._health_timer)

    PAGE_ORDER = ("home", "movies", "browse", "mylist", "collections", "organizer", "downloads")
    SLIDE_MS = 480

    # -- page transition ---------------------------------------------------------------------------
    # The new page is put in place and painted completely while a borderless window holding a still
    # picture of the old page covers it; that window then slides away, uncovering the new page.  Nothing
    # real is ever dragged across the screen, so there is nothing to smear or tear - however big the window.
    @staticmethod
    def _ease(t):
        """Ease-in-out cubic: gentle start, quick middle, soft landing."""
        return 4 * t * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2

    def _grab_stage(self):
        """A picture of the page area exactly as it is on screen right now (None if it can't be had)."""
        try:
            self.update_idletasks(); self.update()                  # everything painted before we look
        except tk.TclError:
            return None
        return theme.grab(self._stage)

    def _show_page(self, key):
        if key == self._cur_page or getattr(self, "_in_show", False):
            return
        self._in_show = True
        try:
            self._show_page_now(key)
        finally:
            self._in_show = False

    def _show_page_now(self, key):
        self._end_slide()                                   # a slide still running is finished first
        prev = self._cur_page
        st = self._stage
        H = st.winfo_height()
        animate = (prev is not None and H >= 160 and moviedialog.ACTIVE is None
                   and st.winfo_viewable() and self.state() != "iconic")
        shot = self._grab_stage() if animate else None      # what the page area looks like right now
        self._cur_page = key
        self._rail.set_active(key)                          # the rail's indicator glides alongside
        new = self._pages[key]
        self._after_slide = ((lambda: self._library.scan(silent=True))
                             if key in ("home", "movies", "mylist", "collections") else None)
        if shot is None:                                    # (nothing to animate: just switch)
            if prev:
                self._pages[prev].place_forget()
            new.place(x=0, y=0, relwidth=1, relheight=1)
            tk.Misc.lift(new)
            self._run_after_slide()
            return
        order = self.PAGE_ORDER
        d = 1 if order.index(key) >= order.index(prev) else -1          # down the rail = the old page goes up
        try:
            ghost = _SlideGhost(self, shot, (st.winfo_rootx(), st.winfo_rooty(), st.winfo_width(), H), d)
        except tk.TclError:
            self._pages[prev].place_forget()
            new.place(x=0, y=0, relwidth=1, relheight=1)
            tk.Misc.lift(new)
            self._run_after_slide()
            return
        # The picture now covers the page area and looks exactly like it.  Underneath, put the new page
        # in place and let it paint completely - then the slide only has to uncover it.
        new.place(x=0, y=0, relwidth=1, relheight=1)
        tk.Misc.lift(new)
        self._pages[prev].place_forget()
        self.update()
        self._sl = {"ghost": ghost, "new": new, "p": -1.0, "t0": time.perf_counter()}
        self._sl_job = self.after(1, self._slide_step)

    def _slide_step(self):
        self._sl_job = None
        s = self._sl
        if not s:
            return
        try:
            t = (time.perf_counter() - s["t0"]) / (self.SLIDE_MS / 1000.0)
            if t >= 1.0:
                self._end_slide()
                self.after(40, self._run_after_slide)
                return
            p = self._ease(t)
            if abs(p - s["p"]) * s["ghost"].h >= 1:
                s["p"] = p
                s["ghost"].set(p)
            self._sl_job = self.after(8, self._slide_step)   # ~100 fps ceiling; the paint events get their turn
        except tk.TclError:
            self._end_slide()

    def _end_slide(self):
        """Finish a running slide at once (also called when the next click arrives mid-slide)."""
        s, self._sl = getattr(self, "_sl", None), None
        job, self._sl_job = getattr(self, "_sl_job", None), None
        if job:
            try: self.after_cancel(job)
            except Exception: pass
        if s:
            try:
                s["ghost"].destroy()
                s["new"].place_configure(x=0, y=0)
                self.focus_set()
            except tk.TclError:
                pass

    def _run_after_slide(self):
        """Work that must not compete with the animation (re-scan) starts once it is over."""
        fn, self._after_slide = getattr(self, "_after_slide", None), None
        if fn:
            fn()

    def _warm_pages(self):
        """Build the other pages once, off-screen, so the first visit to each is as smooth as the rest."""
        try:
            st = self._stage
            for key, page in self._pages.items():
                if getattr(self, "_sl", None):
                    return
                if key == self._cur_page or page.winfo_manager():
                    continue
                page.place(x=-20000, y=0, width=max(st.winfo_width(), 400),
                           height=max(st.winfo_height(), 300))
                self.update_idletasks()
                self.update()
                page.place_forget()
        except Exception:
            pass

    def _rail_select(self, key):
        if key == "settings":
            return self._open_settings()
        if key == "shuffle":
            pool = [m for m in self._library._movies if m.get("folder")]
            if pool:
                self._open_overlay(random.choice(pool))
            return
        if key == "search":
            self._show_page("movies")
            self._library._search_pe.entry.focus_set()
            return
        self._show_page(key)

    def _marks_changed(self):
        """My List / Watched changed: refresh the grid (keeps the scroll spot) and Home."""
        self._library._refresh_grid(keep=True)
        self._collections._refresh_grid(keep=True)
        self._mylist._refresh_grid(keep=True)
        self._home.source_changed()
        self._library._start_suggest()

    def _open_overlay(self, m):
        if moviedialog.ACTIVE is None:
            moviedialog.MovieDialog(self, m)

    def _queue_autoscan(self):
        if self._scan_job:
            self.after_cancel(self._scan_job)
        self._scan_job = self.after(700, self._autoscan_now)

    def _autoscan_now(self):
        self._scan_job = None
        self._movie_path_changed(self._path_var.get(), create=False)     # typing: only load, never create
        self._library.scan(silent=True)
        p = self._path_var.get().strip()
        if p != self._guard.checked_root:                                 # another folder: look at it afresh
            self._guard.reset()
            self._startup_check()
        self._refresh_health()

    def _movie_path_changed(self, path, create=True):
        """The movie folder changed: the settings follow the drive (see paths.py)."""
        path = (path or "").strip()
        if not path or not Path(path).is_dir():
            return
        paths.save_boot(last_path=path)
        before = paths.data_dir()
        st = paths.switch(path, create=create)
        if st == "found":                                 # this drive already has Foyer settings: load them
            self._cfg = cfg_module.load()
            self._cfg["last_path"] = path
            self._marks_changed()
            messagebox.showinfo("Settings loaded", "Found Foyer's settings on this drive. Your API keys, "
                                "My List and preferences are loaded.")
            self._offer_restart_for_look()
        elif st == "created":
            self._cfg["last_path"] = path
            cfg_module.save(self._cfg)
            messagebox.showinfo("Settings saved on the drive", "Foyer now keeps its settings (API keys, My List, "
                                "preferences) in a hidden .foyer folder inside this movie folder, so they follow "
                                "the drive to any computer.\n\nTurn this off in Settings > About.")
        elif st == "failed":
            messagebox.showwarning("Can't save to the drive", "That drive can't be written to (read-only?), so "
                                   "Foyer keeps its settings on this computer for now.")
        elif st == "same":
            self._cfg["last_path"] = path
            cfg_module.save(self._cfg)

    # ---------------------------------------------------------------- #
    #  Organizer tab                                                     #
    # ---------------------------------------------------------------- #

    def _show_org_path(self):
        p = self._path_var.get().strip()
        try:
            if not p:
                self._org_path.config(text="No folder chosen yet", fg=theme.FAINT)
            else:
                self._org_path.config(text=p if len(p) <= 64 else p[:24] + " … " + p[-34:], fg=theme.TEXT)
        except tk.TclError:
            pass

    def _build_organizer(self, parent):
        wrap = tk.Frame(parent, bg=BG, padx=36); wrap.pack(fill="both", expand=True)

        # Heading in the template's style: big title, muted line
        tk.Label(wrap, text="Organize your drive", bg=BG, fg=theme.TEXT, anchor="w",
                 font=theme.font(26, True)).pack(fill="x", pady=(24, 0))
        tk.Label(wrap, text="Sorts files into Title (Year) folders, fetches artwork, ratings and "
                            "descriptions. Dry-run first; every run can be reverted.",
                 bg=BG, fg=theme.DIM, anchor="w", font=theme.font(10)).pack(fill="x", pady=(2, 14))

        # Movie folder
        fc = Card(wrap, pad=10, radius=8); fc.pack(fill="x", pady=(0, 10))
        tk.Label(fc.body, text="Movie folder", bg=theme.CARD, fg=theme.DIM, font=theme.font(10, True)
                 ).pack(side="left", padx=(6, 12))
        self._org_path = tk.Label(fc.body, text="", bg=theme.CARD, fg=theme.TEXT, anchor="w", font=theme.font(10))
        self._org_path.pack(side="left", fill="x", expand=True)
        Pill(fc.body, "Change in Settings", lambda: self._open_settings("library"), kind="dark", width=170,
             height=36).pack(side="left", padx=(10, 0))
        self._path_var.trace_add("write", lambda *_: self._show_org_path())
        self._show_org_path()

        self._build_health(wrap)

        # Actions
        acts = Card(wrap, pad=12, radius=8); acts.pack(fill="x")
        btn = acts.body
        self._dry_btn = Pill(btn, "Dry run", self._do_dry_run, kind="secondary", width=110)
        self._dry_btn.pack(side="left", padx=(0, 8))
        self._run_btn = Pill(btn, "Run", self._do_run, kind="primary", width=110)
        self._run_btn.pack(side="left", padx=(0, 8))
        self._new_btn = Pill(btn, "Run new", self._do_run_new, kind="primary", width=120)
        self._new_btn.pack(side="left", padx=(0, 8))
        self._stop_btn = Pill(btn, "Stop", self._do_stop, kind="ghost", width=84, state="disabled")
        self._stop_btn.pack(side="left", padx=(0, 8))
        self._revert_btn = Pill(btn, "Revert last run", self._do_revert, kind="dark",
                                width=170, state="disabled")
        self._revert_btn.pack(side="right")
        self._export_btn = Pill(btn, "Export log", self._export_log, kind="dark",
                                width=110, state="disabled")
        self._export_btn.pack(side="right", padx=(0, 8))

        # Legend (chips)
        leg = tk.Frame(wrap, bg=BG, pady=10); leg.pack(fill="x")
        for label, colour in [
            ("New folder", "#5aa9ff"), ("Existing", "#b58cff"), ("Series", "#3ecfd0"),
            ("Confirmed", theme.GOOD), ("Flagged", theme.WARN), ("Error", theme.BAD),
        ]:
            f = tk.Frame(leg, bg=BG); f.pack(side="left", padx=(0, 16))
            tk.Label(f, text="●", fg=colour, bg=BG, font=theme.font(8)).pack(side="left")
            tk.Label(f, text=" " + label, fg=theme.DIM, bg=BG, font=theme.font(9)).pack(side="left")

        # Progress
        pc = Card(wrap, pad=14, radius=8); pc.pack(fill="x")
        prog = pc.body
        self._prog_label = tk.Label(prog, text="Ready.", anchor="w", bg=theme.CARD,
                                    fg=theme.TEXT, font=theme.font(10))
        self._prog_label.pack(fill="x")
        bar_row = tk.Frame(prog, bg=theme.CARD); bar_row.pack(fill="x", pady=(8, 0))
        self._prog_bar  = ttk.Progressbar(bar_row, mode="determinate", maximum=100,
                                          style="Horizontal.TProgressbar")
        self._prog_bar.pack(side="left", fill="x", expand=True)
        self._pct_label = tk.Label(bar_row, text="0%", width=5, anchor="e", bg=theme.CARD,
                                   fg=theme.DIM, font=theme.font(9))
        self._pct_label.pack(side="left")

        # Info row: banner + thumbnail preview
        info = tk.Frame(wrap, bg=BG); info.pack(fill="x", pady=(12, 0))
        bcard = Card(info, pad=10, radius=8); bcard.pack(side="left", fill="both", expand=True, padx=(0, 12))
        self._banner_canvas = tk.Canvas(bcard.body, height=BANNER_H, bg=theme.CARD, highlightthickness=0)
        self._banner_canvas.pack(fill="both", expand=True)
        self._banner_canvas.bind("<Configure>", self._on_banner_resize)

        y1, y2 = BANNER_H - 44, BANNER_H - 24
        mono = theme.mono()
        self._dl_id_file  = self._banner_canvas.create_text(
            10, y1, anchor="w", text="Idle", fill=theme.DIM, font=mono, tags="txt")
        self._dl_id_speed = self._banner_canvas.create_text(
            9999, y1, anchor="e", text="", fill=theme.GOOD, font=mono, tags="txt")
        self._dl_id_url   = self._banner_canvas.create_text(
            10, y2, anchor="w", text="", fill=theme.FAINT, font=(mono[0], 8), tags="txt")

        pcard = Card(info, pad=10, radius=8); pcard.pack(side="right")
        self._thumb_cv = tk.Canvas(pcard.body, width=THUMB_W, height=THUMB_H,
                                   bg=theme.CARD, highlightthickness=0)
        self._thumb_cv.pack()
        self._thumb_cv.create_text(THUMB_W // 2, THUMB_H // 2,
                                   text="No\npreview", fill=theme.FAINT, font=theme.font(9),
                                   tags="placeholder")
        if not HAS_PIL:
            tk.Label(pcard.body, text="(install Pillow)", fg=theme.FAINT, bg=theme.CARD,
                     font=theme.font(7)).pack()

        # Log (read-only) in a card
        tk.Label(wrap, text="Log", anchor="w", bg=BG, fg=theme.DIM,
                 font=theme.font(9, True)).pack(fill="x", pady=(14, 6))
        lc = Card(wrap, pad=12, radius=8); lc.pack(fill="both", expand=True)
        sb = ttk.Scrollbar(lc.body, orient="vertical")
        self._log_box = tk.Text(
            lc.body, wrap=tk.WORD, font=mono, bg=theme.CARD, fg=theme.TEXT2, bd=0,
            highlightthickness=0, relief="flat", insertbackground=theme.TEXT, state="disabled",
            cursor="arrow", padx=4, pady=4, yscrollcommand=sb.set)
        sb.config(command=self._log_box.yview)
        sb.pack(side="right", fill="y")
        self._log_box.pack(side="left", fill="both", expand=True)
        self._log_acc = 0.0
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self._log_box.bind(seq, self._log_wheel)
        try:
            self._log_box.bind("<TouchpadScroll>", self._log_touchpad)
        except tk.TclError:
            pass
        for tag, fg, bold in [
            ("ok",     theme.GOOD, False), ("warn",   theme.WARN, False),
            ("error",  theme.BAD,  False), ("info",   theme.DIM,  False),
            ("new",    "#5aa9ff",  True),  ("exist",  "#b58cff",  True),
            ("series", "#3ecfd0",  True),  ("head",   theme.TEXT,  True),
        ]:
            self._log_box.tag_config(
                tag, foreground=fg,
                font=(mono[0], 9, "bold") if bold else mono)

        # Status line
        self._status_var = tk.StringVar(value="Ready")
        tk.Label(wrap, textvariable=self._status_var, anchor="w", bg=BG, fg=theme.FAINT,
                 font=theme.font(9)).pack(fill="x", pady=(8, 12))

    # ---------------------------------------------------------------- #
    #  Drive space + library health (Organizer tab)                      #
    # ---------------------------------------------------------------- #

    def _build_health(self, wrap):
        hc = Card(wrap, pad=12, radius=8); hc.pack(fill="x", pady=(0, 10))
        self._health_card = hc
        top = tk.Frame(hc.body, bg=theme.CARD); top.pack(fill="x")
        tk.Label(top, text="Drive space", bg=theme.CARD, fg=theme.DIM, font=theme.font(10, True)
                 ).pack(side="left", padx=(6, 14))
        self._space_bar = healthui.usage_bar(top, [], height=12, bg=theme.CARD)
        self._space_bar.pack(side="left", fill="x", expand=True, pady=6)
        self._space_txt = tk.Label(top, text="", bg=theme.CARD, fg=theme.TEXT, font=theme.font(10, True),
                                   width=26, anchor="e")
        self._space_txt.pack(side="left", padx=(14, 6))
        bot = tk.Frame(hc.body, bg=theme.CARD); bot.pack(fill="x", pady=(10, 0))
        self._health_txt = tk.Label(bot, text="", bg=theme.CARD, fg=theme.FAINT, font=theme.font(9),
                                    anchor="w", justify="left")
        self._health_txt.pack(side="left", padx=(6, 0))
        self._fix_btn = Pill(bot, "Fix matches", self._open_fix, kind="dark", width=150, height=34, bg=theme.CARD)
        self._fix_btn.pack(side="right")
        Pill(bot, "Check library", self._open_check, kind="dark", width=130, height=34,
             bg=theme.CARD).pack(side="right", padx=(0, 8))
        Pill(bot, "Space view", self._open_space, kind="dark", width=120, height=34,
             bg=theme.CARD).pack(side="right", padx=(0, 8))

    def _refresh_health(self):
        try:
            if not self._health_txt.winfo_exists():
                return
        except (AttributeError, tk.TclError):
            return
        p = self._path_var.get().strip()
        dk = integrity.disk(p) if p and Path(p).exists() else None
        alarm = False
        if dk:
            total, used, free = dk
            frac = free / total if total else 0
            col = healthui.ALARM if frac < 0.05 else theme.WARN if frac < 0.15 else theme.BRAND
            self._space_bar.set([(used / total if total else 0, col)])
            self._space_txt.config(text=f"{integrity.human(free)} free of {integrity.human(total)}",
                                   fg=healthui.ALARM if frac < 0.05 else theme.TEXT)
        else:
            self._space_bar.set([])
            self._space_txt.config(text="pick a movie folder", fg=theme.FAINT)
        g, rep = self._guard, self._guard.report
        if g.busy == "check":
            msg = "Checking the drive …"
        elif g.busy == "deep":
            i = g.deep_info
            tot = max(1, i.get("total", 0))
            msg = f"Deep verify running — {int(100 * i.get('done', 0) / tot)}%  (open “Check library” for details)"
        elif rep is None:
            msg = "Not checked yet — “Check library” makes sure no movie has gone missing or been damaged."
        elif rep.offline:
            msg, alarm = "The movie folder can't be read — is the drive plugged in?", True
        elif rep.problems:
            bits = ([f"{len(rep.missing)} missing"] if rep.missing else []) + \
                   ([f"{len(rep.damaged)} damaged"] if rep.damaged else [])
            msg, alarm = "⚠  " + ", ".join(bits) + " — click “Check library”", True
        else:
            st = integrity.status(p)
            msg = (f"✓  {healthui.plural(st['files'], 'video file')} watched · all present · checked "
                   f"{healthui.ago(st['checked'])} · deep verify {healthui.ago(st['deep']) if st['deep'] else 'never run'}")
        self._health_txt.config(text=msg, fg=healthui.ALARM if alarm else theme.FAINT)
        n = len(corrections.pending())
        self._fix_btn.configure(text=f"Fix matches ({n})" if n else "Fix matches",
                                kind="primary" if n else "dark")

    def _startup_check(self):
        if self._cfg.get("health_check", True) and self._path_var.get().strip():
            self._guard.check()

    def _health_timer(self):
        self._refresh_health()
        self.after(60000, self._health_timer)

    def _open_check(self):
        if not self._path_var.get().strip() or not Path(self._path_var.get().strip()).is_dir():
            messagebox.showinfo("Library check", "Pick your movie folder first."); return
        self._guard.check(popup=False)
        self._guard.show()

    def _open_space(self):
        p = self._path_var.get().strip()
        if not p or not Path(p).is_dir():
            messagebox.showinfo("Space", "Pick your movie folder first."); return
        healthui.SpaceDialog(self, p)

    def _open_fix(self, tab=0):
        healthui.FixDialog(self, self._cfg, on_change=self._refresh_health, start_tab=tab)

    # ---------------------------------------------------------------- #
    #  Banner                                                            #
    # ---------------------------------------------------------------- #

    def _log_wheel(self, e):
        """Log scrolling at 30% of native speed, like the Library."""
        num = getattr(e, "num", None)
        notch = -1 if num == 4 else 1 if num == 5 else -(e.delta / (8 if sys.platform == "darwin" else 120))
        self._log_acc += notch * 3 * 0.3
        n = int(self._log_acc)
        if n:
            self._log_acc -= n
            self._log_box.yview_scroll(n, "units")
        return "break"

    def _log_touchpad(self, e):
        try:
            _dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
            self._log_acc += -float(dy) * 0.3
            n = int(self._log_acc)
            if n:
                self._log_acc -= n
                self._log_box.yview_scroll(n, "pixels")
        except Exception:
            pass
        return "break"

    def _on_banner_resize(self, event):
        self._banner_canvas.coords(self._dl_id_speed, event.width - 10, BANNER_H - 44)
        if self._banner_ref:
            self._banner_canvas.delete("img")
            self._banner_canvas.create_image(0, 0, anchor="nw",
                                             image=self._banner_ref, tags="img")
            self._banner_canvas.tag_raise("txt")

    def _update_banner(self, source):
        def _clear():
            self._banner_canvas.delete("img"); self._banner_ref = None
        if not source:
            self.after(0, _clear); return
        if not HAS_PIL:
            return
        is_local = not source.startswith(("http://", "https://"))

        def fetch():
            try:
                if is_local:
                    img = Image.open(source).convert("RGBA")
                else:
                    r   = requests.get(source, timeout=10)
                    img = Image.open(io.BytesIO(r.content)).convert("RGBA")
                w  = max(self._banner_canvas.winfo_width(), 400); h = BANNER_H
                ir = img.width / max(img.height, 1); cr = w / max(h, 1)
                nw, nh = (int(ir * h), h) if ir > cr else (w, int(w / max(ir, 0.01)))
                img  = img.resize((nw, nh), Image.LANCZOS)
                left = (nw - w) // 2; top = max(0, (nh - h) // 4)
                img  = img.crop((left, top, left + w, top + h))
                grad = Image.new("RGBA", (w, h))
                draw = ImageDraw.Draw(grad)
                for y in range(h):
                    a = int(220 * (y / h) ** 0.65)
                    draw.line([(0, y), (w, y)], fill=(10, 10, 46, a))
                result = Image.alpha_composite(img, grad).convert("RGB")
                photo  = ImageTk.PhotoImage(result)
                def show():
                    self._banner_ref = photo
                    self._banner_canvas.delete("img")
                    self._banner_canvas.create_image(0, 0, anchor="nw",
                                                     image=photo, tags="img")
                    self._banner_canvas.tag_raise("txt")
                self.after(0, show)
            except Exception:
                self.after(0, _clear)

        threading.Thread(target=fetch, daemon=True).start()

    # ---------------------------------------------------------------- #
    #  Navigation                                                        #
    # ---------------------------------------------------------------- #

    def _browse(self):
        path = filedialog.askdirectory(title="Select movie folder or USB drive root")
        if path:
            self._path_var.set(path)
            self._movie_path_changed(path)

    def _open_settings(self, tab=None):
        if moviedialog.ACTIVE is not None or player.PlayerView.ACTIVE is not None:
            return                                         # another overlay (or a film) is on screen
        SettingsDialog(self, self._cfg, on_save=self._settings_saved, tab=tab, path_var=self._path_var,
                       folder_locked=self._folder_locked)

    def _folder_locked(self):
        return ("An organizer run is in progress. Wait for it to finish (or press Stop) before changing the movie "
                "folder.") if self._running else ""

    def _settings_saved(self, cfg, folder=None):
        """Runs after the Settings card has saved and closed (it is no longer a blocking window)."""
        self._cfg = cfg
        try:
            self._downloads.settings_changed()            # new qBittorrent details (or switched off): look again
        except Exception:
            pass
        if folder:                                        # a new movie folder was chosen in Settings > Library
            self._path_var.set(folder)
            self._movie_path_changed(folder)
        want = paths.wants_portable()                     # (the card saved the About switch)
        if want != paths.is_portable() or (want and paths.data_dir() != paths.portable_dir(self._path_var.get())):
            st = paths.switch(self._path_var.get(), portable=want)
            if st in ("created", "found", "local"):
                self._cfg = cfg_module.load() if st == "found" else self._cfg
                cfg_module.save(self._cfg)
        self.after(60, self._offer_restart_for_look)

    def _offer_restart_for_look(self):
        look_changed = (self._cfg.get("theme_mode", "dark") != theme.MODE or
                        str(self._cfg.get("theme_accent", "")).lower() != theme.BRAND.lower())
        if look_changed:
            if self._running:
                messagebox.showinfo("Appearance saved", "The new look applies the next time you start the app "
                                    "(a run is in progress).")
            elif messagebox.askyesno("Restart to apply", "Restart now to apply the new look?"):
                self._restart()

    def _restart(self):
        import os, subprocess
        import packaged
        try:
            subprocess.Popen(packaged.restart_command(), cwd=os.getcwd(), env=packaged.restart_env())
        except Exception as ex:
            messagebox.showwarning("Could not restart", f"{ex}\nPlease start the app again yourself.")
            return
        self.destroy()

    # ---------------------------------------------------------------- #
    #  Thread-safe UI callbacks                                          #
    # ---------------------------------------------------------------- #

    def _log(self, message):
        def _do():
            m = message.lstrip(); tag = ""
            if   m.startswith("📂 NEW"):        tag = "new"
            elif m.startswith("📁 EXISTING"):   tag = "exist"
            elif m.startswith("📺"):            tag = "series"
            elif m.startswith("✅") or "confirmed" in m.lower(): tag = "ok"
            elif m.startswith("⚠")  or "flagged"   in m.lower(): tag = "warn"
            elif m.startswith("❌") or "failed"    in m.lower(): tag = "error"
            elif m.startswith("📊") or m.startswith("[") or m.startswith("="): tag = "head"
            elif any(m.startswith(x) for x in
                     ("📁","📄","🗑","🎨","🔗","🌐","⏭","⚙","🔍 P")): tag = "info"
            self._log_box.config(state="normal")
            self._log_box.insert(tk.END, message + "\n", tag)
            self._log_box.config(state="disabled")
            self._log_box.see(tk.END)
            self._export_btn.config(state="normal")
        self.after(0, _do)

    def _update_progress(self, current, total, movie_name):
        def _do():
            pct = int(current / total * 100) if total else 0
            self._prog_bar["value"]  = pct
            self._pct_label["text"]  = f"{pct}%"
            self._prog_label["text"] = f"[{current} / {total}]  {movie_name}"
            self._status_var.set(f"{current}/{total} — {pct}%")
        self.after(0, _do)

    def _update_download(self, filename, url, bytes_done, kb_s):
        def _do():
            if filename == "web-search":
                self._banner_canvas.itemconfig(self._dl_id_file,  text=f"🔍  {url}")
                self._banner_canvas.itemconfig(self._dl_id_speed, text="")
                self._banner_canvas.itemconfig(self._dl_id_url,   text="")
                return
            kb = bytes_done / 1024
            if kb_s > 0:
                spd = f"{kb_s:.0f} KB/s" if kb_s < 1024 else f"{kb_s / 1024:.1f} MB/s"
                self._banner_canvas.itemconfig(self._dl_id_file,
                    text=f"↓  {filename}  ({kb:.0f} KB)")
                self._banner_canvas.itemconfig(self._dl_id_speed, text=spd)
            else:
                self._banner_canvas.itemconfig(self._dl_id_file,  text=f"✅  {filename}")
                self._banner_canvas.itemconfig(self._dl_id_speed, text="done")
            short = url if len(url) <= 80 else url[:77] + "…"
            self._banner_canvas.itemconfig(self._dl_id_url, text=short)
        self.after(0, _do)

    def _update_thumbnail(self, url):
        def _clear():
            self._thumb_cv.delete("all")
            self._thumb_cv.create_text(THUMB_W // 2, THUMB_H // 2,
                                       text="No\npreview", fill="#546e7a", font=("", 8),
                                       tags="placeholder")
            self._thumb_ref = None
        if not url:
            self.after(0, _clear); return
        if not HAS_PIL:
            return
        def fetch():
            try:
                r     = requests.get(url, timeout=10)
                img   = Image.open(io.BytesIO(r.content)).convert("RGB")
                img   = img.resize((THUMB_W, THUMB_H), Image.LANCZOS)
                photo = ImageTk.PhotoImage(img)
                def show():
                    self._thumb_ref = photo
                    self._thumb_cv.delete("all")
                    self._thumb_cv.create_image(0, 0, anchor="nw", image=photo)
                self.after(0, show)
            except Exception:
                self.after(0, _clear)
        threading.Thread(target=fetch, daemon=True).start()

    def _refresh_revert_btn(self):
        info = org_module.undo_info()
        if info and not self._running:
            self._revert_btn.config(state="normal",
                text=f"Revert last run ({info['count']})")
        else:
            self._revert_btn.config(state="disabled", text="Revert last run")

    def _do_revert(self):
        info = org_module.undo_info()
        if not info:
            self._refresh_revert_btn(); return
        if not messagebox.askyesno("Revert last run",
                f"Undo all {info['count']} changes from the run on {info['time']}?\n\n"
                f"Folder: {info['root']}\n\n"
                "Renamed folders/files go back to their old names, moved files return, "
                "folders the run created are removed, and deleted junk files are restored."):
            return
        self._show_page("organizer")
        self._revert_btn.config(state="disabled")
        self._log("\n" + "=" * 60 + "\n  REVERTING LAST RUN\n" + "=" * 60)
        def worker():
            try:
                ok, failed = org_module.undo_last_run(self._log, root=self._path_var.get())
                self._log(f"\n↩  Revert finished: {ok} undone, {failed} failed.")
            except Exception as exc:
                self._log(f"\n❌ Revert error: {exc}\n{traceback.format_exc()}")
            finally:
                self.after(0, self._refresh_revert_btn)
                self.after(0, lambda: self._library.scan(silent=True))
                self.after(0, lambda: self._guard.check(popup=False))
        threading.Thread(target=worker, daemon=True).start()

    def _after_run(self):
        """A run finished: renamed films are recognised again by the library check; leftovers go to 'Fix matches'."""
        self._refresh_health()
        n = len(corrections.pending())
        if n:
            self._log(f"\n🛠  {n} item(s) need your eye — click “Fix matches” on this page, pick the right film "
                      f"once, and Foyer remembers it.")
        if not getattr(self, "_last_dry", True):
            self._guard.check(popup=False)

    def _set_running(self, running):
        def _do():
            self._running = running
            s = "disabled" if running else "normal"
            self._dry_btn.config(state=s); self._run_btn.config(state=s); self._new_btn.config(state=s)
            self._stop_btn.config(state="normal" if running else "disabled")
            self._refresh_revert_btn()
            if not running:
                self._after_run()
                self._status_var.set("Done ✓")
                self._banner_canvas.itemconfig(self._dl_id_file,  text="Idle")
                self._banner_canvas.itemconfig(self._dl_id_speed, text="")
                self._banner_canvas.itemconfig(self._dl_id_url,   text="")
        self.after(0, _do)

    # ---------------------------------------------------------------- #
    #  Export                                                            #
    # ---------------------------------------------------------------- #

    def _export_log(self):
        default = f"foyer_log_{datetime.now().strftime('%Y-%m-%d_%H-%M')}.txt"
        path = filedialog.asksaveasfilename(
            title="Export Log", defaultextension=".txt",
            initialfile=default, filetypes=[("Text", "*.txt"), ("All", "*.*")])
        if not path: return
        try:
            self._log_box.config(state="normal")
            content = self._log_box.get("1.0", tk.END)
            self._log_box.config(state="disabled")
            Path(path).write_text(content, encoding="utf-8")
            messagebox.showinfo("Log exported", f"Saved:\n{path}")
        except Exception as exc:
            messagebox.showerror("Export failed", str(exc))

    # ---------------------------------------------------------------- #
    #  Validation & run                                                  #
    # ---------------------------------------------------------------- #

    def _validate(self):
        if self._guard.busy == "deep":
            messagebox.showinfo("Deep verify is running", "Foyer is reading every file on the drive. Stop it "
                                "(Check library > Stop) before organizing, so nothing moves while it's read.")
            return False
        p = self._path_var.get().strip()
        if not p:
            messagebox.showwarning("No folder", "Select a folder first."); return False
        if not Path(p).exists():
            messagebox.showerror("Invalid", f"Path not found:\n{p}"); return False
        self._movie_path_changed(p)                       # settings follow the drive (loads its keys, if any)
        if not self._cfg.get("tmdb_api_key"):
            messagebox.showwarning("API key",
                "No TMDB API key set.\nOpen ⚙ Settings and add your key."); return False
        return True

    def _do_dry_run(self):
        if self._validate():
            self._start(dry_run=True)

    def _do_run(self):
        if not self._validate(): return
        if messagebox.askyesno("Confirm Run",
                "This will rename/move files and download artwork.\n\nContinue?"):
            self._start(dry_run=False)

    def _do_run_new(self):
        """Only the films Foyer hasn't organised yet: new files, and folders without saved info and artwork."""
        if not self._validate(): return
        if messagebox.askyesno("Run new",
                "Foyer will only look at films it hasn't organised yet - new files in this folder, and folders "
                "without saved info and artwork - and rename/move them and fetch their info and artwork.\n\n"
                "Everything already organised is skipped completely, so it's quick.\n\nContinue?"):
            self._start(dry_run=False, only_new=True)

    def _do_stop(self):
        self._stop_event.set(); self._status_var.set("Stopping …")

    def _start(self, dry_run, only_new=False):
        # Switch to Organizer tab so user can see the log
        self._show_page("organizer")
        self._last_dry = dry_run

        # Clear log & reset UI
        self._log_box.config(state="normal")
        self._log_box.delete("1.0", tk.END)
        self._log_box.config(state="disabled")
        self._export_btn.config(state="disabled")

        # Reset thumbnail
        self._thumb_cv.delete("all")
        self._thumb_cv.create_text(THUMB_W // 2, THUMB_H // 2,
                                   text="No\npreview", fill="#546e7a", font=("", 8))
        self._thumb_ref = None
        self._banner_canvas.delete("img"); self._banner_ref = None

        self._stop_event.clear()
        self._prog_bar["value"] = 0; self._pct_label["text"] = "  0%"
        self._set_running(True)

        mode = ("DRY RUN" if dry_run else "LIVE RUN") + ("  (new films only)" if only_new else "")
        for line in ["=" * 60, f"  Foyer  —  {mode}",
                     f"  Folder : {self._path_var.get()}", "=" * 60 + "\n"]:
            self._log(line)

        def worker():
            try:
                o = org_module.Organizer(
                    self._path_var.get(), self._cfg,
                    log_callback             = self._log,
                    progress_callback        = self._update_progress,
                    download_status_callback = self._update_download,
                    thumbnail_callback       = self._update_thumbnail,
                    banner_callback          = self._update_banner,
                    stop_event               = self._stop_event,
                    only_new                 = only_new,
                )
                o.run(dry_run=dry_run)
            except Exception as exc:
                # Show full traceback so errors are diagnosable
                self._log(f"\n❌  Fatal error: {exc}\n{traceback.format_exc()}")
            finally:
                self._set_running(False)

        threading.Thread(target=worker, daemon=True).start()


# ------------------------------------------------------------------ #

if __name__ == "__main__":
    import packaged
    if "--selftest" in sys.argv:              # Foyer.exe --selftest : checks the build, writes selftest.txt
        sys.exit(packaged.selftest())
    packaged.setup()                            # packaged build: log file + crash dialog (no-op from source)
    App().mainloop()
