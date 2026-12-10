"""
moviedialog.py — the Netflix-style detail modal opened from Home / Movies / Collections.

One scrolling card over the blurred app:
  top    : backdrop with the clear logo, Play, Open folder and IMDb buttons
  below  : year / runtime / certification, rating chips, tagline, description,
           cast / genres / director on the right
  bottom : "Media" - every banner, backdrop, poster and logo in metamedia/ (click = open file)
"""
import math, os, queue, re, subprocess, sys, threading, time, webbrowser
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont, messagebox

try:
    from PIL import Image, ImageDraw, ImageTk, ImageFilter, ImageEnhance
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

import cleaner, config, libmeta, theme, userdata
from theme import Pill

BG, BG2, FG, DIM = theme.BG, theme.CARD, theme.TEXT, theme.DIM
PANEL = theme.PANEL            # the modal surface
ACCENT, GOLD, GREEN = theme.BRAND, "#f5c518", "#2e9d57"
GLASS = (0, 0, 0, 14) if theme.LIGHT else (255, 255, 255, 22)
GLASS_LINE = (0, 0, 0, 70) if theme.LIGHT else (255, 255, 255, 110)
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


POOL = None              # set by the app: callable returning every library movie (for 'More like this')
ACTIVE = None            # the open overlay (the Library tab stands down while this is set)
ON_CHANGED = None        # set by the app: called after Fix match renamed / re-filed a film (rescan the library)


# ------------------------------------------------------------------ helpers

def open_path(path):
    path = str(path)
    try:
        if   sys.platform.startswith("win"): os.startfile(path)
        elif sys.platform == "darwin":       subprocess.Popen(["open", path])
        else:                                subprocess.Popen(["xdg-open", path])
        return True
    except Exception as ex:
        messagebox.showwarning("Can't open", str(ex))
        return False


def find_video(folder):
    """The file Play should start: the biggest video, or part/episode 1 of a split film."""
    vids = [f for f in Path(folder).iterdir()
            if f.is_file() and f.suffix.lower() in cleaner.VIDEO_EXTENSIONS]
    if not vids:
        return None
    if len(vids) > 1 and all(re.search(r"s\d+e\d+|part\s?\d|pt\s?\d|cd\s?\d", v.name, re.I) for v in vids):
        return sorted(vids, key=lambda v: v.name.lower())[0]
    return max(vids, key=lambda v: v.stat().st_size)


def images_in(folder, cat):
    out = []
    for sub in (cat, "landscape") if cat == "backgrounds" else (cat,):     # old 'landscape' folder = backdrops
        d = Path(folder) / "metamedia" / sub
        if d.exists():
            out += sorted(p for p in d.glob("*.*") if p.suffix.lower() in IMG_EXT)
    return out


def cover(im, w, h, ay=0.5):
    """Scale + crop to exactly w x h.  ay = vertical focus (0 keeps the top, 0.5 centres):
    heads sit in the upper part of most backdrops, so the hero uses ~0.22."""
    r = max(w / im.width, h / im.height)
    im = im.resize((max(1, int(im.width * r)), max(1, int(im.height * r))), Image.LANCZOS)
    x, y = (im.width - w) // 2, int((im.height - h) * ay)
    return im.crop((x, y, x + w, y + h))


def fit(im, w, h):
    r = min(w / im.width, h / im.height, 1.0)
    return im.resize((max(1, int(im.width * r)), max(1, int(im.height * r))), Image.LANCZOS)


def _hgrad(w, h, left, right):
    """Horizontal alpha ramp (0-255) from `left` to `right`."""
    row = Image.new("L", (w, 1))
    row.putdata([int(left + (right - left) * x / max(w - 1, 1)) for x in range(w)])
    return row.resize((w, h))


def _vgrad(w, h, top, bottom):
    col = Image.new("L", (1, h))
    col.putdata([int(top + (bottom - top) * y / max(h - 1, 1)) for y in range(h)])
    return col.resize((w, h))


# ------------------------------------------------------------------ dialog

def _snapshot(root):
    """Blurred + darkened picture of the app window (Netflix-style backdrop), or None."""
    if not HAS_PIL:
        return None
    try:
        root.update_idletasks(); root.update()
        im = theme.grab(root)
        if im is None:
            return None
        w, h = im.size
        small = im.resize((max(1, w // 3), max(1, h // 3)), Image.BILINEAR)
        small = small.filter(ImageFilter.GaussianBlur(7))
        small = ImageEnhance.Brightness(small).enhance(0.38)
        return small.resize((w, h), Image.BILINEAR)
    except Exception:
        return None


def _smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def _lut(fn):
    return [max(0, min(255, int(255 * fn(v / 255.0)))) for v in range(256)]


def _hero_fade(W, H):
    """Alpha for the modal's backdrop: melts into the panel at the bottom, light ramp on the left."""
    g = Image.linear_gradient("L")
    vert = g.resize((W, H), Image.BILINEAR)
    horz = g.rotate(90).resize((W, H), Image.BILINEAR)
    from PIL import ImageChops
    bottom = vert.point(_lut(lambda t: _smooth((t - 0.48) / 0.52)))
    left = horz.point(_lut(lambda t: 0.55 * (1 - _smooth(t / 0.55))))
    return ImageChops.screen(bottom, left)


class MovieDialog(tk.Frame):
    """In-window overlay: the app behind is blurred, the card floats on top and scrolls."""
    SPEED, GLIDE_MS = 0.45, 40.0
    PAD = 48
    TOP = 30            # gap above the card; it runs all the way down to the bottom edge
    CR = 22             # corner radius of the card's top corners
    SECTIONS = {"top": "Top", "similar": "More Like This", "media": "Media"}
    SECTION_ICON = {"top": "up", "similar": "similar", "media": "image"}
    MEDIA = (("banners", "Banners", 1, None), ("backgrounds", "Backdrops", 2, 16 / 9),
             ("posters", "Posters", 4, 2 / 3), ("logos", "Logos", 3, 3.0),
             ("clearart", "Clear art", 3, None),
             ("discs", "Discs", 4, 1.0))

    def __init__(self, parent, movie):
        global ACTIVE
        self.root = parent.winfo_toplevel()
        super().__init__(self.root, bg="#050505")
        self.m       = movie
        self.folder  = Path(movie["folder"])
        self.info    = movie.get("meta") or libmeta.read_info(self.folder) or {}
        self.details = libmeta.read_details(self.folder) or {}
        self._refs   = []                       # page PhotoImages (rebuilt with the page)
        self._cache  = {}                       # (path, w, h, mode) -> PhotoImage (thumbnails)
        self._slots  = []                       # (key, x, y) media thumbnails of the current page
        self._btns   = {}
        self._hits   = []                       # (x1, y1, x2, y2, kind, arg)
        self._hover  = None
        self._job    = None
        self._target = 0.0
        self._anim_job = None
        self._anim_t = 0.0
        self._sticky_y = 0.0
        self._q      = queue.Queue()
        self._ex     = ThreadPoolExecutor(max_workers=3)
        self._hint   = ""
        self._total  = 0
        self._spy, self._spy_keys = None, ()    # small section bar beside the card
        self._sect   = []                       # [(key, y)] where each section starts
        self._jump, self._tau = None, None      # a section jump in progress / its glide time

        bgimg = _snapshot(self.root)            # grab BEFORE the overlay covers the window
        self._bgpil = bgimg
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lift()
        ACTIVE = self

        self._bgcv = tk.Canvas(self, bg="#050505", highlightthickness=0)
        self._bgcv.pack(fill="both", expand=True)
        if bgimg is not None:
            self._bgph = ImageTk.PhotoImage(bgimg)
            self._bgcv.create_image(0, 0, anchor="nw", image=self._bgph)
        self._bgcv.bind("<Button-1>", lambda e: self.close())      # click outside the card closes

        self._card = tk.Frame(self, bg=PANEL, highlightthickness=0)
        self._mc = tk.Canvas(self._card, bg=PANEL, highlightthickness=0)
        self._mc.pack(fill="both", expand=True)
        self._place_card(slide=True)
        self.bind("<Configure>", lambda e: self._place_card())
        self._mc.bind("<Configure>", self._queue_page)
        self._mc.bind("<Motion>", self._motion)
        self._mc.bind("<Button-1>", self._click)
        self._mc.bind("<Leave>", lambda e: self._set_hover(None))

        self._esc = self.root.bind("<Escape>", lambda e: self.close() if ACTIVE is self else None, "+")
        self._install_wheel()
        self.after(40, self._pump)
        self.focus_set()

    def _card_width(self):
        rw = max(self.root.winfo_width(), 400)
        return min(max(int(rw * 0.58), 720), 1000) if rw > 780 else rw - 24

    def _geom(self):
        """(card width, top gap, card height): the card hangs from TOP and reaches the window bottom."""
        rh = max(self.root.winfo_height(), 300)
        return self._card_width(), self.TOP, rh - self.TOP

    def _place_card(self, slide=False):
        w, top, h = self._geom()
        if slide:
            self._card.place(relx=0.5, y=top + 36, anchor="n", width=w, height=h)
            self._slide_in(0)
        else:
            self._card.place_configure(relx=0.5, y=top, anchor="n", width=w, height=h)
        self._place_spy()

    def _slide_in(self, n, steps=7):
        """The card eases up into place (a quick, subtle entrance)."""
        try:
            self._card.place_configure(y=self.TOP + round(36 * (1 - _smooth(n / steps))))
        except tk.TclError:
            return
        if n < steps:
            self.after(16, lambda: self._slide_in(n + 1, steps))

    def close(self):
        global ACTIVE
        ACTIVE = None
        for j in (self._job, self._anim_job):
            if j:
                try: self.after_cancel(j)
                except Exception: pass
        try: self.root.unbind("<Escape>", self._esc)
        except Exception: pass
        try: self._ex.shutdown(wait=False)
        except Exception: pass
        self.destroy()

    # -------------------------------------------------------------- page
    def _first(self, cat):
        files = images_in(self.folder, cat)
        return files[0] if files else None

    def _queue_page(self, e=None):
        if self._job:
            self.after_cancel(self._job)
        self._job = self.after(90, self._draw_page)

    def _hero_image(self, W, HH):
        src = self._first("backgrounds") or self._first("banners")
        base = Image.new("RGB", (W, HH), theme.BLANK_RGB)
        if src:
            try:
                im = Image.open(src)
                try: im.draft("RGB", (W, HH))
                except Exception: pass
                base = cover(im.convert("RGB"), W, HH, ay=0.2)
            except Exception:
                pass
        return Image.composite(Image.new("RGB", (W, HH), theme.PANEL_RGB), base, _hero_fade(W, HH))

    def _text(self, x, y, text, size=11, bold=False, fill=FG, width=None, italic=False, anchor="nw"):
        f = theme.font(size, bold)
        if italic:
            f = (f[0], size, "italic")
        kw = {"width": width} if width else {}
        return self._mc.create_text(x, y, anchor=anchor, text=text, fill=fill, font=f, **kw)

    def _draw_page(self):
        self._job = None
        cv = self._mc
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 300 or H < 200:
            return
        cv.delete("all")
        self._refs, self._slots, self._btns, self._hits = [], [], {}, []
        i, d, P = self.info, self.details, self.PAD
        keep = cv.canvasy(0)

        # ---- hero -----------------------------------------------------------
        HH = min(int(W * 0.5625), 500)
        hero = ImageTk.PhotoImage(self._hero_image(W, HH)); self._refs.append(hero)
        cv.create_image(0, 0, anchor="nw", image=hero)
        by = HH - 70                                            # button row
        title = i.get("title") or self.m["title"]
        lf, shown = self._first("logos"), False
        if lf:
            try:
                lg = fit(theme.logo_for_mode(Image.open(lf).convert("RGBA")), min(440, int(W * 0.55)), 130)
                ph = ImageTk.PhotoImage(lg); self._refs.append(ph)
                cv.create_image(P, by - 22, anchor="sw", image=ph)
                shown = True
            except Exception:
                pass
        if not shown:
            self._text(P, by - 22, title.upper(), 30, True, theme.TEXT, width=int(W * 0.7), anchor="sw")

        # Play (white, like the reference), then circular secondary buttons
        self._rect_btn("play", P, by, 138, 42, "Play", self._play)
        x = P + 138 + 12
        listed, seen = userdata.has("list", self.m), userdata.has("watched", self.m)
        for name, icon, hint, cmd, on in (
                ("list", "check" if listed else "plus",
                 "Remove from My List" if listed else "Add to My List", lambda: self._toggle("list"), listed),
                ("watched", "eye", "Watched - click to undo" if seen else "Mark as watched",
                 lambda: self._toggle("watched"), seen),
                ("trailer", "trailer", "Watch trailer", self._trailer, False),
                ("folder", "organizer", "Open folder", lambda: open_path(self.folder), False),
                ("fix", "fix", "Wrong film? Fix the match", self._fix_match, False)):
            self._circle_btn(name, x, by, 42, hint, cmd, icon=icon, active=on)
            x += 54
        self._circle_btn("imdb", x, by, 42, "IMDb page", self._imdb, label="IMDb")
        x += 54
        self._hint_id = self._text(x + 6, by + 21, self._hint, 10, False, DIM, anchor="w")
        v = find_video(self.folder)
        if seen:
            self._text(W - P, by + 21, "✓ Watched", 10, True, theme.GOOD, anchor="e")
        elif not v:
            self._text(W - P, by + 21, "No video file found in this folder", 9, False,
                       theme.MUTED, width=int(W * 0.30), anchor="e")

        # ---- description + facts ---------------------------------------------
        y = HH + 14
        lw = int((W - 2 * P) * 0.62)
        rx = P + lw + 36
        rw = W - P - rx

        # left column
        x = P
        bits = [self.m.get("year") or i.get("year") or ""]
        rt = i.get("runtime")
        if rt:
            bits.append(f"{rt // 60}h {rt % 60:02d}m" if rt >= 60 else f"{rt}m")
        t = self._text(x, y, "   ".join(b for b in bits if b), 12, False, theme.DIM)
        x = cv.bbox(t)[2] + 12
        cert = d.get("certification")
        if cert:
            f9 = tkfont.Font(font=theme.font(9, True)); cw = f9.measure(cert) + 14
            ph = theme.rr_photo(cw, 20, 3, GLASS, GLASS_LINE); self._refs.append(ph)
            cv.create_image(x, y - 1, anchor="nw", image=ph)
            cv.create_text(x + cw // 2, y + 9, text=cert, fill=theme.TEXT, font=theme.font(9, True))
        y += 34
        x = P
        chips = []
        if i.get("rt") is not None:      chips.append(("Rotten Tomatoes", f"{i['rt']}%", theme.RT_RED))
        if i.get("imdb_rating"):         chips.append(("IMDb", f"{i['imdb_rating']:.1f}", GOLD))
        if i.get("rating"):              chips.append(("TMDB", f"★ {i['rating']:.1f}", GOLD))
        if i.get("metascore"):           chips.append(("Metascore", str(i["metascore"]), "#66cc33"))
        for label, val, col in chips:
            a = self._text(x, y, val, 12, True, col)
            b = self._text(cv.bbox(a)[2] + 6, y + 1, label, 10, False, theme.MUTED)
            x = cv.bbox(b)[2] + 22
        if chips:
            y += 32
        if d.get("tagline"):
            t = self._text(P, y, f"“{d['tagline']}”", 12, False, theme.DIM, width=lw, italic=True)
            y = cv.bbox(t)[3] + 12
        ov = d.get("overview")
        t = self._text(P, y, ov or "No description saved yet. Use “Rescan collections” "
                                   "(Collections page) to fetch it.", 12, False, theme.TEXT2, width=lw)
        left_end = cv.bbox(t)[3]

        # right column: Cast / Genres / Director
        ry = HH + 14
        cast = [c["name"] for c in d.get("cast", [])[:6]]
        rows = []
        if cast:                        rows.append(("Cast:", ", ".join(cast[:5]) + (", more" if len(cast) > 5 else "")))
        if i.get("genres"):             rows.append(("Genres:", ", ".join(i["genres"])))
        if i.get("director"):           rows.append(("Director:", i["director"]))
        if d.get("languages"):          rows.append(("Languages:", ", ".join(d["languages"][:3])))
        if d.get("companies"):          rows.append(("Studio:", ", ".join(d["companies"][:2])))
        fi = self._file_info()
        if fi:                          rows.append(("File:", fi))
        co = self._collection_info()
        if co:                          rows.append(("Collection:", co))
        for label, val in rows:
            a = self._text(rx, ry, label, 10, False, theme.MUTED)
            lw2 = cv.bbox(a)[2] - rx + 6
            b = self._text(rx + lw2, ry, val, 10, True, theme.TEXT2, width=max(80, rw - lw2))
            ry = max(cv.bbox(a)[3], cv.bbox(b)[3]) + 12

        y = max(left_end, ry) + 36
        self._sect = [("top", 0)]
        y_sim = y
        y = self._draw_similar(y, W)
        if y != y_sim:
            self._sect.append(("similar", y_sim))

        # ---- media ------------------------------------------------------------
        y += 4
        self._sect.append(("media", y))
        total = sum(len(images_in(self.folder, c[0])) for c in self.MEDIA)
        a = self._text(P, y, "Media", 20, True, theme.TEXT)
        self._text(cv.bbox(a)[2] + 12, y + 8, f"{total} image{'s' if total != 1 else ''}", 10, False, theme.MUTED)
        self._ghost_btn("art", W - 72 - 196, y - 2, 196, 34, "Browse all artwork", self._browse_art)   # clear of the ✕
        y += 40
        cv.create_line(P, y, W - P, y, fill=theme.LINE)
        y += 18
        if not total:
            self._text(P, y, "No artwork saved for this movie yet.\nRun the Organizer (needs TMDB / fanart keys) "
                              "to download it.", 11, False, theme.DIM)
            y += 70
        GAPX = 12
        for cat, label, cols, aspect in self.MEDIA:
            files = images_in(self.folder, cat)
            if not files:
                continue
            a = self._text(P, y, label, 12, True, theme.TEXT)
            self._text(cv.bbox(a)[2] + 8, y + 2, str(len(files)), 10, False, theme.MUTED)
            y += 30
            cw = (W - 2 * P - GAPX * (cols - 1)) // cols
            if aspect is None:                                       # banners keep their own shape
                try:
                    with Image.open(files[0]) as im0:
                        aspect = im0.width / max(im0.height, 1)
                except Exception:
                    aspect = 5.4
            ch = int(cw / aspect)
            ph = theme.rr_photo(cw, ch, 10, theme.TILE) if HAS_PIL else None
            if ph:
                self._refs.append(ph)
            for n, fp in enumerate(files):
                cx = P + (n % cols) * (cw + GAPX)
                cy = y + (n // cols) * (ch + GAPX)
                if ph:
                    cv.create_image(cx, cy, anchor="nw", image=ph)
                key = (str(fp), cw, ch, "fit" if cat == "logos" else "fill")
                self._slots.append((key, cx, cy))
                self._hits.append((cx, cy, cx + cw, cy + ch, "file", fp))
                self._want(key)
            rows_n = -(-len(files) // cols)
            y += rows_n * (ch + GAPX) + 18
        self._total = y + 30
        cv.configure(scrollregion=(0, 0, W, max(self._total, H)))
        for key, cx, cy in self._slots:
            self._place_thumb(key, cx, cy)

        # sticky close button (follows the scroll)
        self._W = W
        self._sticky_y = 0.0
        self._close_ph = theme.rr_photo(36, 36, 18, (24, 24, 24, 235), "#555555")
        cv.create_image(W - 56, 18, anchor="nw", image=self._close_ph, tags=("closebtn", "sticky"))
        cv.create_line(W - 44, 30, W - 32, 42, fill="white", width=2, capstyle="round", tags=("closebtn", "sticky"))
        cv.create_line(W - 44, 42, W - 32, 30, fill="white", width=2, capstyle="round", tags=("closebtn", "sticky"))
        self._draw_corners(W)
        cv.yview_moveto(keep / max(self._total, 1))
        self._follow_sticky()
        self._build_spy()
        self._spy_update()

    def _draw_corners(self, W):
        """Rounded top corners: two small pictures of the blurred background, see-through inside the
        arc, stuck to the top of the card whatever the scroll position."""
        if not HAS_PIL:
            return
        R = self.CR
        S = 4
        big = Image.new("L", (2 * R * S, 2 * R * S), 255)
        ImageDraw.Draw(big).ellipse([0, 0, 2 * R * S - 1, 2 * R * S - 1], fill=0)
        tl = big.crop((0, 0, R * S, R * S)).resize((R, R), Image.LANCZOS)
        tr = tl.transpose(Image.FLIP_LEFT_RIGHT)
        x0 = (self.root.winfo_width() - W) // 2
        self._corner_ph = []
        for mask, bx, cx in ((tl, x0, 0), (tr, x0 + W - R, W - R)):
            if self._bgpil is not None:
                pic = self._bgpil.crop((bx, self.TOP, bx + R, self.TOP + R)).convert("RGBA")
            else:
                pic = Image.new("RGBA", (R, R), (5, 5, 5, 255))
            pic.putalpha(mask)
            ph = ImageTk.PhotoImage(pic)
            self._corner_ph.append(ph)
            self._mc.create_image(cx, 0, anchor="nw", image=ph, tags=("sticky",))

    # -- extra facts ------------------------------------------------------------
    def _file_info(self):
        """'MKV · 1080p · 2.3 GB · 2 subtitles' for the film's video file (cheap: one stat + one listing)."""
        try:
            v = find_video(self.folder)
            if not v:
                return ""
            bits = [v.suffix.lstrip(".").upper()]
            q = re.search(r"(2160p|4k|uhd|1080p|720p|576p|480p)", v.name, re.I)
            if q:
                bits.append(q.group(1).upper() if q.group(1).lower() != "uhd" else "4K")
            sz = v.stat().st_size
            bits.append(f"{sz / 1024 ** 3:.1f} GB" if sz >= 1024 ** 3 else f"{sz / 1024 ** 2:.0f} MB")
            subs = sum(1 for p in self.folder.iterdir()
                       if p.is_file() and p.suffix.lower() in (".srt", ".ass", ".ssa", ".sub", ".vtt"))
            if subs:
                bits.append(f"{subs} subtitle{'s' if subs != 1 else ''}")
            return "  ·  ".join(bits)
        except Exception:
            return ""

    def _collection_info(self):
        """'The Maze Runner Collection - 2 in your library' (only for films that belong to one)."""
        co = self.info.get("collection") or {}
        if not co.get("id"):
            return ""
        pool = POOL() if callable(POOL) else []
        n = sum(1 for o in pool if ((o.get("meta") or {}).get("collection") or {}).get("id") == co["id"])
        return f"{co.get('name', 'Collection')}  ·  {n} in your library" if n else co.get("name", "")

    # -- section bar (Top / More Like This / Media) -----------------------------------
    def _build_spy(self):
        keys = tuple(k for k, _y in self._sect)
        if keys == self._spy_keys and self._spy is not None:
            return
        if self._spy is not None:
            self._spy.destroy()
        self._spy_keys = keys
        items = [(k, self.SECTIONS[k]) for k in keys]
        self._spy = theme.Rail(self, items, self._jump_to, active=keys[0], width=54, gap=46, isize=20,
                               pill=(40, 38), compact=True, tip_side="left",
                               height=len(items) * 46 + 18)
        self._spy.icon_for = dict(self.SECTION_ICON)           # keys -> glyph names
        self._place_spy()

    def _place_spy(self):
        s = self._spy
        if s is None:
            return
        w, top, h = self._geom()
        sw, sh = s.WIDTH, int(s.cget("height"))
        x = (self.root.winfo_width() - w) // 2 - 12 - sw
        y = top + (h - sh) // 2
        if x < 6:
            s.place_forget()                                  # window too narrow for it
            return
        s.place(x=x, y=y)
        tk.Misc.lift(s)
        if HAS_PIL:
            if self._bgpil is not None:
                pic = self._bgpil.crop((x, y, x + sw, y + sh)).convert("RGB")
            else:
                pic = Image.new("RGB", (sw, sh), (5, 5, 5))
            self._spy_bg = ImageTk.PhotoImage(pic)
            s.set_backdrop(self._spy_bg, ((*theme.PANEL_RGB, 242), theme.BORDER2))

    def _spy_update(self):
        """Light up the bar's button for the section currently in view."""
        s = self._spy
        if s is None or self._jump or not self._sect:
            return
        mc = self._mc
        cur, H = mc.canvasy(0), mc.winfo_height()
        key = self._sect[0][0]
        for k, y in self._sect:
            if cur + H * 0.3 >= y:
                key = k
        if self._total > H and cur >= self._total - H - 3:
            key = self._sect[-1][0]
        s.set_active(key)

    def _jump_to(self, key):
        mc = self._mc
        y = dict(self._sect).get(key, 0)
        max_y = max(0, self._total - mc.winfo_height())
        self._jump, self._tau = key, 0.10
        if self._spy:
            self._spy.set_active(key)
        self._target = min(max(y - 24 if y else 0, 0), max_y)
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _follow_sticky(self):
        cv = self._mc
        want = cv.canvasy(0)
        if want != self._sticky_y:
            cv.move("sticky", 0, want - self._sticky_y)
            self._sticky_y = want

    # -- buttons drawn on the canvas ----------------------------------------
    def _rect_btn(self, name, x, y, w, h, text, cmd):
        cv = self._mc
        norm, hov = theme.rr_photo(w, h, h // 2, theme.PLAY_BG), theme.rr_photo(w, h, h // 2, theme.PLAY_HOV)
        self._refs += [norm, hov]
        item = cv.create_image(x, y, anchor="nw", image=norm)
        cy = y + h // 2
        gx = x + 26
        cv.create_polygon(gx, cy - 8, gx, cy + 8, gx + 14, cy, fill=theme.PLAY_FG, outline=theme.PLAY_FG)
        cv.create_text(gx + 26, cy, anchor="w", text=text, fill=theme.PLAY_FG, font=theme.font(12, True))
        self._btns[name] = dict(item=item, norm=norm, hov=hov, kind="img")
        self._hits.append((x, y, x + w, y + h, "btn", (name, cmd, "")))

    def _ghost_btn(self, name, x, y, w, h, text, cmd):
        """Outlined rounded button (secondary actions)."""
        cv = self._mc
        norm = theme.rr_photo(w, h, h // 2, theme.PANEL, theme.BORDER2, 1)
        hov = theme.rr_photo(w, h, h // 2, theme.TILE, theme.TEXT, 1)
        self._refs += [norm, hov]
        item = cv.create_image(x, y, anchor="nw", image=norm)
        ic = ImageTk.PhotoImage(theme._icon_image("collections", theme.TEXT, 18)); self._refs.append(ic)
        cv.create_image(x + 16, y + h // 2, image=ic)
        cv.create_text(x + 34, y + h // 2, anchor="w", text=text, fill=theme.TEXT, font=theme.font(10, True))
        self._btns[name] = dict(item=item, norm=norm, hov=hov, kind="img")
        self._hits.append((x, y, x + w, y + h, "btn", (name, cmd, "")))

    def _browse_art(self):
        """Large popup with every fanart.tv / TMDB image; picks are downloaded into metamedia/."""
        import artbrowser
        artbrowser.ArtBrowser(self, on_change=self._queue_page)

    def _circle_btn(self, name, x, y, d, hint, cmd, icon=None, label=None, active=False):
        cv = self._mc
        norm = theme.rr_photo(d, d, d // 2, "#3d3d3d" if active else "#2a2a2a", "#ffffff" if active else "#7a7a7a", 2)
        hov = theme.rr_photo(d, d, d // 2, "#3d3d3d", "#ffffff", 2)
        self._refs += [norm, hov]
        item = cv.create_image(x, y, anchor="nw", image=norm)
        if icon:
            ph = ImageTk.PhotoImage(theme._icon_image(icon, "#ffffff", 20)); self._refs.append(ph)
            cv.create_image(x + d // 2, y + d // 2, image=ph)
        if label:
            cv.create_text(x + d // 2, y + d // 2, text=label, fill=GOLD, font=theme.font(8, True))
        self._btns[name] = dict(item=item, norm=norm, hov=hov, kind="img")
        self._hits.append((x, y, x + d, y + d, "btn", (name, cmd, hint)))

    # -- More like this (from your own library) ------------------------------
    def _similar(self):
        pool = POOL() if callable(POOL) else []
        me = self.info
        genres, director = set(me.get("genres") or []), me.get("director")
        coll = (me.get("collection") or {}).get("id")
        try: year = int(self.m.get("year") or me.get("year") or 0)
        except ValueError: year = 0
        out = []
        for o in pool:
            if not o.get("folder") or Path(o["folder"]) == self.folder:
                continue
            om, sc = o.get("meta") or {}, 0.0
            if coll and (om.get("collection") or {}).get("id") == coll: sc += 6
            if director and om.get("director") == director:            sc += 3
            sc += len(genres & set(om.get("genres") or []))
            try:
                if year and abs(int(o.get("year") or 0) - year) <= 10: sc += 0.5
            except ValueError:
                pass
            if sc >= 2:
                out.append((sc, o))
        out.sort(key=lambda t: (-t[0], t[1]["title"].lower()))
        return [o for _s, o in out[:8]]

    def _draw_similar(self, y, W):
        sim = self._similar()
        if not sim or not HAS_PIL:
            return y
        P, cols, GAPX = self.PAD, 4, 12
        self._text(P, y, "More Like This", 20, True, theme.TEXT)
        y += 42
        cw = (W - 2 * P - GAPX * (cols - 1)) // cols
        ch = int(cw * 1.5)
        ph = theme.rr_photo(cw, ch, 10, theme.TILE); self._refs.append(ph)
        for n, o in enumerate(sim):
            cx = P + (n % cols) * (cw + GAPX)
            cy = y + (n // cols) * (ch + 62)
            self._mc.create_image(cx, cy, anchor="nw", image=ph)
            if o.get("poster"):
                key = (str(o["poster"]), cw, ch, "fill")
                self._slots.append((key, cx, cy))
                self._want(key)
            if userdata.has("watched", o):
                self._mc.create_oval(cx + cw - 30, cy + 8, cx + cw - 8, cy + 30, fill=theme.GOOD, outline="")
                self._mc.create_text(cx + cw - 19, cy + 19, text="✓", fill="#0b0b0b", font=theme.font(9, True))
            self._text(cx, cy + ch + 8, o["title"], 10, True, theme.TEXT2, width=cw)
            bits = [b for b in (o.get("year"), (f"{o['meta']['runtime']} min" if (o.get("meta") or {}).get("runtime") else "")) if b]
            self._text(cx, cy + ch + 28, "  ·  ".join(bits), 9, False, theme.MUTED, width=cw)
            self._hits.append((cx, cy, cx + cw, cy + ch + 46, "movie", o))
        rows = -(-len(sim) // cols)
        return y + rows * (ch + 62) + 10

    def _toggle(self, kind):
        userdata.toggle(kind, self.m)
        self._queue_page()

    def _open_other(self, m):
        root = self.root
        self.close()
        root.after(30, lambda: MovieDialog(root, m))

    def _trailer(self):
        """Open the film's YouTube trailer (looked up on TMDB once, then remembered)."""
        title = self.info.get("title") or self.m["title"]
        year = self.m.get("year") or self.info.get("year") or ""
        info, details, folder = self.info, self.details, self.folder

        def work():
            key = (details or {}).get("trailer")
            if not key:
                try:
                    import requests
                    k = (config.load().get("tmdb_api_key") or "").strip()
                    tid = info.get("tmdb_id")
                    if k and tid:
                        media = "tv" if info.get("media") == "tv" else "movie"
                        r = requests.get(f"https://api.themoviedb.org/3/{media}/{tid}/videos",
                                         params={"api_key": k}, timeout=10)
                        vids = [v for v in r.json().get("results", []) if v.get("site") == "YouTube"]
                        vids.sort(key=lambda v: (v.get("type") != "Trailer", not v.get("official"),
                                                 v.get("type") != "Teaser"))
                        if vids:
                            key = vids[0]["key"]
                            if details:                       # never create a half-empty details.json
                                details["trailer"] = key
                                libmeta.write_details(folder, details)
                except Exception:
                    pass
            if key:
                webbrowser.open(f"https://www.youtube.com/watch?v={key}")
            else:
                from urllib.parse import quote
                webbrowser.open("https://www.youtube.com/results?search_query=" + quote(f"{title} {year} official trailer"))
        threading.Thread(target=work, daemon=True).start()

    # -- pointer ---------------------------------------------------------------
    def _hit(self, e):
        x, y = self._mc.canvasx(e.x), self._mc.canvasy(e.y)
        bb = self._mc.bbox("closebtn")
        if bb and bb[0] <= x <= bb[2] and bb[1] <= y <= bb[3]:
            return ("close", None)
        for x1, y1, x2, y2, kind, arg in self._hits:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return (kind, arg)
        return None

    def _motion(self, e):
        h = self._hit(e)
        self._mc.config(cursor="hand2" if h else "")
        self._set_hover(h[1][0] if h and h[0] == "btn" else None, h[1][2] if h and h[0] == "btn" else "")

    def _set_hover(self, name, hint=""):
        if name == self._hover:
            return
        cv = self._mc
        old, self._hover = self._hover, name
        for n, on in ((old, False), (name, True)):
            b = self._btns.get(n) if n else None
            if not b:
                continue
            if b["kind"] == "img":
                cv.itemconfig(b["item"], image=b["hov"] if on else b["norm"])
            else:
                cv.itemconfig(b["item"], outline="white" if on else "#7a7a7a", fill="#3a3a3a" if on else "#2a2a2a")
        try:
            cv.itemconfig(self._hint_id, text=hint if name else "")
        except (AttributeError, tk.TclError):
            pass

    def _click(self, e):
        h = self._hit(e)
        if not h:
            return
        kind, arg = h
        if kind == "close":
            self.close()
        elif kind == "btn":
            arg[1]()
        elif kind == "file":
            open_path(arg)
        elif kind == "movie":
            self._open_other(arg)

    def _fix_match(self):
        """Foyer picked the wrong film for this folder: close the popup and open the Fix match window."""
        root, m = self.root, self.m
        self.close()                                          # the folder is about to be renamed: drop this view
        import rematch
        root.after(30, lambda: rematch.open_dialog(root, m))

    def _imdb(self):
        iid = self.info.get("imdb_id") or libmeta._imdb_from_shortcut(self.folder)
        if iid:
            webbrowser.open(f"https://www.imdb.com/title/{iid}/")
        else:
            from urllib.parse import quote
            webbrowser.open("https://www.imdb.com/find/?q=" + quote(
                f"{self.info.get('title') or self.m['title']} {self.m.get('year') or ''}".strip()))

    def _play(self):
        if not find_video(self.folder):
            messagebox.showinfo("No video", "There is no video file in this folder.")
            return
        import player                                  # (imported late: the player itself uses this module)
        player.play(self.root, dict(self.m, folder=self.folder), self.info.get("title") or self.m.get("title"))

    # -- media thumbnails (loaded off the UI thread) -------------------------------
    def _want(self, key):
        if key in self._cache or not HAS_PIL:
            return
        self._cache[key] = None                       # requested
        self._ex.submit(self._thumb, key)

    def _thumb(self, key):
        path, cw, ch, mode = key
        try:
            im = Image.open(path)
            try: im.draft("RGB", (cw * 2, ch * 2))
            except Exception: pass
            if mode == "fit":                         # logos: centred on a dark tile
                im = im.convert("RGBA")
                im = fit(im, cw - 30, ch - 24)
                tile = Image.new("RGB", (cw, ch), theme.TILE_RGB)
                tile.paste(im, ((cw - im.width) // 2, (ch - im.height) // 2), im)
                out = tile
            else:
                out = cover(im.convert("RGB"), cw, ch)
            self._q.put((key, theme.round_corners(out, 10, PANEL)))
        except Exception:
            self._q.put((key, None))

    def _place_thumb(self, key, x, y):
        ph = self._cache.get(key)
        if ph:
            self._mc.create_image(x, y, anchor="nw", image=ph, tags="thumb")

    def _pump(self):
        try:
            for _ in range(4):
                key, im = self._q.get_nowait()
                self._cache[key] = ImageTk.PhotoImage(im) if im is not None else False
                if self._cache[key]:
                    for k, x, y in self._slots:
                        if k == key:
                            self._place_thumb(k, x, y)
                    self._mc.tag_raise("sticky")
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            self.after(40, self._pump)
        except tk.TclError:
            pass

    # -------------------------------------------------------------- scrolling
    # One global handler (Windows sends wheel events to the focused widget, not the one under
    # the pointer) + pixel scrolling with a short glide, same as the Library grid.
    def _install_wheel(self):
        install_wheel(self.root)

    def _pointer_in_card(self):
        try:
            px, py = self.winfo_pointerxy()
            c = self._card
            return (c.winfo_rootx() <= px < c.winfo_rootx() + c.winfo_width() and
                    c.winfo_rooty() <= py < c.winfo_rooty() + c.winfo_height())
        except tk.TclError:
            return False

    def on_wheel(self, e):
        if not self._pointer_in_card():
            return "break"                    # the page behind must not scroll while the card is open
        num = getattr(e, "num", None)
        d = -90 if num == 4 else 90 if num == 5 else -(getattr(e, "delta", 0) or 0)
        self._scroll_by(d * self.SPEED)
        return "break"

    def on_touchpad(self, e):
        if not self._pointer_in_card():
            return "break"
        try:
            _dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
            self._scroll_by(-float(dy) * self.SPEED)
        except Exception:
            pass
        return "break"

    def _scroll_by(self, dy):
        mc = self._mc
        total = getattr(self, "_total", 0)
        ch = mc.winfo_height()
        max_y = max(0, total - ch)
        if max_y <= 0:
            return
        self._jump, self._tau = None, None                 # the user took over from a section jump
        P = 24.0
        if abs(dy) > P:
            dy = math.copysign(P + (abs(dy) - P) ** 0.8, dy)
        cur = mc.canvasy(0)
        base = self._target if self._anim_job else cur
        self._target = min(max(base + dy, cur - 2 * ch, 0), min(cur + 2 * ch, max_y))
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _anim(self):
        self._anim_job = None
        mc = self._mc
        total = getattr(self, "_total", 0)
        if total <= 0:
            return
        now = time.perf_counter()
        dt = min(now - self._anim_t, 0.05)
        self._anim_t = now
        cur = mc.canvasy(0)
        diff = self._target - cur
        if abs(diff) < 0.6:
            step, again = diff, False
        else:
            tau = self._tau or self.GLIDE_MS / 1000.0
            step = math.copysign(max(abs(diff) * (1 - math.exp(-dt / tau)), 0.8), diff)
            again = True
        mc.yview_moveto((cur + step) / total)
        self._follow_sticky()
        if again:
            self._anim_job = self.after(3, self._anim)
        else:
            self._jump = self._tau = None
        self._spy_update()


def install_wheel(root):
    """Route the wheel to whichever overlay is ACTIVE (once per window; any overlay can call this)."""
    if getattr(root, "_md_wheel", False):
        return
    root._md_wheel = True
    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        root.bind_all(seq, _dispatch_wheel, add="+")
    try:
        root.bind_all("<TouchpadScroll>", _dispatch_touchpad, add="+")
    except tk.TclError:
        pass


def _dispatch_wheel(e):
    if ACTIVE is not None:
        return ACTIVE.on_wheel(e)


def _dispatch_touchpad(e):
    if ACTIVE is not None:
        return ACTIVE.on_touchpad(e)
