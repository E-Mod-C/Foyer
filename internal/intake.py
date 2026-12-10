"""
home.py — the Home page.

  * full-bleed hero: backdrop framed toward the top, soft multi-axis vignette (left ramp,
    bottom-left radial behind the text, bottom fade into the page colour), clear logo,
    certification / year / runtime / genres, rating badges, a two-line synopsis and
    Play / Info buttons
  * poster rows (about 5-8 cards across, scaling with the window): a "Top 10" row with big
    rank numbers behind the posters, glassy full-height chevrons on hover, a hover "pop"
    with a drop shadow and caption, a hero that follows the hovered film

Small animations: hero cross-fade + content slide, hover pop, button hover scale, row glide.
"""
import math, queue, random, time, webbrowser
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import font as tkfont, messagebox

try:
    from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

import libmeta, theme, moviedialog, userdata

GAP, PADX = 10, 36
HEAD_H, ROW_GAP = 46, 38
CW_EXTRA = 34                                           # room under each Continue-watching poster for its Remove checkbox
RADIUS = 6
GOLD = theme.GOLD
SYN = theme.SYN
HERO_M, HERO_TOP, HERO_R = 24, 18, 20                   # the hero is a floating rounded card
HT, HM, HS, HD = "#ffffff", "#e8e8e8", "#d9d9d9", "#b9b9b9"     # text on the card (always light: the card is dark)
HGLASS, HGLASS_LINE = (255, 255, 255, 40), (255, 255, 255, 130)
HBTN = {"primary": ((255, 255, 255, 255), (222, 222, 222, 255), "#111111"),
        "secondary": ((120, 120, 128, 150), (150, 150, 158, 190), "#ffffff")}
SCRIM = (5, 5, 8)
GLASS = (0, 0, 0, 14) if theme.LIGHT else (255, 255, 255, 22)
GLASS_LINE = (0, 0, 0, 70) if theme.LIGHT else (255, 255, 255, 90)


def _tracked(text):
    """Letter-spaced caps (Tk has no tracking): thin spaces between the letters."""
    return " ".join(text.upper())


def _score(m):
    meta = m.get("meta") or {}
    if meta.get("rt") is not None:
        return meta["rt"]
    return (meta.get("rating") or 0) * 10


def _smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def _lut(fn):
    return [max(0, min(255, int(255 * fn(v / 255.0)))) for v in range(256)]


_mask_cache = {}


def hero_mask(W, H):
    """Alpha (255 = fully page colour) for the hero: left ramp + bottom-left radial +
    bottom fade + a light top vignette, screened together so they blend instead of
    meeting in a hard seam."""
    key = (W, H)
    if key in _mask_cache:
        return _mask_cache[key]
    g = Image.linear_gradient("L")                                   # black top -> white bottom
    vert = g.resize((W, H), Image.BILINEAR)
    horz = g.rotate(90).resize((W, H), Image.BILINEAR)               # black left -> white right
    left = horz.point(_lut(lambda t: 0.96 * (1 - _smooth((t - 0.16) / 0.58))))
    bottom = vert.point(_lut(lambda t: _smooth((t - 0.50) / 0.50)))
    top = vert.point(_lut(lambda t: 0.40 * (1 - _smooth(t / 0.20))))
    rx, ry = int(W * 0.62), int(H * 0.95)
    rad = Image.radial_gradient("L").resize((rx * 2, ry * 2), Image.BILINEAR)
    rad = rad.point(_lut(lambda t: 0.86 * (1 - _smooth(t))))
    radial = Image.new("L", (W, H), 0)
    radial.paste(rad, (-rx, H - ry))                                 # centred on the bottom-left corner
    m = ImageChops.screen(ImageChops.screen(left, bottom), ImageChops.screen(top, radial))
    _mask_cache.clear()
    _mask_cache[key] = m
    return m


def card_scrim(W, H):
    """Alpha (255 = full scrim) for the floating hero card: dark on the left and bottom where the text
    sits, a touch at the top, clear over the picture's right side."""
    key = ("card", W, H)
    if key in _mask_cache:
        return _mask_cache[key]
    g = Image.linear_gradient("L")
    vert = g.resize((W, H), Image.BILINEAR)
    horz = g.rotate(90).resize((W, H), Image.BILINEAR)
    left = horz.point(_lut(lambda t: 0.76 * (1 - _smooth((t - 0.03) / 0.60))))
    bottom = vert.point(_lut(lambda t: 0.86 * _smooth((t - 0.44) / 0.56)))
    top = vert.point(_lut(lambda t: 0.34 * (1 - _smooth(t / 0.22))))
    m = ImageChops.screen(ImageChops.screen(left, bottom), top)
    _mask_cache.clear()
    _mask_cache[key] = m
    return m


GLOW = 30                                       # px of soft light/shadow around the hero card


def add_glow(card, art):
    """Lift the floating card off the page: its own colours bleed softly into the margin around it
    (a lit-from-the-picture halo, offset a little downwards like a shadow).  Returns the card on a
    (W+2*GLOW) x (H+2*GLOW) canvas that is exactly the page colour outside the halo."""
    W, H = card.size
    g, S = GLOW, 8
    size = (W + 2 * g, H + 2 * g)
    sw, sh = size[0] // S + 1, size[1] // S + 1
    src = art if art is not None else Image.new("RGB", (4, 4), (60, 60, 72))
    col = ImageEnhance.Color(src.convert("RGB").resize((sw, sh), Image.BILINEAR)).enhance(1.3)
    col = col.filter(ImageFilter.GaussianBlur(3))
    m = Image.new("L", (sw, sh), 0)
    k = g // S
    ImageDraw.Draw(m).rounded_rectangle([k, k + 1, k + W // S, k + H // S + 1], radius=3, fill=255)
    m = m.filter(ImageFilter.GaussianBlur(g / S * 0.62))
    peak = 0.38 if theme.LIGHT else 0.55
    m = m.point(lambda v: int(max(0, v - 10) * peak))     # exactly zero at the picture's border
    col, m = col.resize(size, Image.BILINEAR), m.resize(size, Image.BILINEAR)
    out = Image.composite(col, Image.new("RGB", size, theme.BG), m)
    S4 = 4                                                  # card goes on through its own rounded
    mk = Image.new("L", (W * S4, H * S4), 0)                # outline, so the glow shows in the corners
    ImageDraw.Draw(mk).rounded_rectangle([0, 0, W * S4 - 1, H * S4 - 1], radius=HERO_R * S4, fill=255)
    out.paste(card, (g, g), mk.resize((W, H), Image.LANCZOS))
    return out


def card_image(art, W, H):
    """Backdrop -> finished card picture: scrim, rounded corners, fine rim, soft glow around it.
    art=None -> plain dark card."""
    if art is None:
        base = Image.new("RGB", (W, H), (30, 30, 36))
    else:
        base = art
    im = Image.composite(Image.new("RGB", (W, H), SCRIM), base, card_scrim(W, H))
    return add_glow(add_edge(im, HERO_R), art)               # (corners are cut in add_glow)


def wrap_lines(text, font, width, max_lines=2):
    """Greedy word wrap that stops after max_lines (ellipsis on the last one)."""
    f = tkfont.Font(font=font)
    words, lines, cur = text.split(), [], ""
    for i, w in enumerate(words):
        t = (cur + " " + w).strip()
        if f.measure(t) <= width:
            cur = t
            continue
        lines.append(cur)
        cur = w
        if len(lines) == max_lines:
            break
    else:
        lines.append(cur)
        return lines[:max_lines]
    last = lines[-1] + " " + cur if len(lines) == max_lines else lines[-1]
    last = " ".join(words[len(" ".join(lines[:-1]).split()):]) if len(lines) > 1 else last
    while f.measure(last + "…") > width and " " in last:
        last = last.rsplit(" ", 1)[0]
    lines[-1] = last.rstrip(".,;:") + "…"
    return lines


def _edge_color():
    t, k = ((0, 0, 0), 0.16) if theme.LIGHT else ((255, 255, 255), 0.20)
    return tuple(int(c + (x - c) * k) for c, x in zip(theme.BG_RGB, t))


def add_edge(im, r):
    """A fine light rim around a poster so dark artwork keeps a visible outline on the dark page."""
    w, h = im.size
    S = 4
    m = Image.new("L", (w * S, h * S), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=r * S, fill=255)
    d.rounded_rectangle([S, S, w * S - 1 - S, h * S - 1 - S], radius=max(r - 1, 0) * S, fill=0)
    m = m.resize((w, h), Image.LANCZOS)
    return Image.composite(Image.new("RGB", (w, h), _edge_color()), im, m)


class HomePage(tk.Frame):
    SPEED, GLIDE_MS = 0.4, 40.0

    def __init__(self, parent, library, get_cfg, open_movie, choose_folder):
        super().__init__(parent, bg=theme.BG)
        self.lib, self._get_cfg = library, get_cfg
        self.open_movie, self.choose_folder = open_movie, choose_folder
        self.cv = tk.Canvas(self, bg=theme.BG, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)

        self.PW, self.PH = 172, 258
        self._rows = []
        self._hero = None
        self._hero_pil = None          # backdrop currently shown (PIL)
        self._hero_req = None          # (token, W, H) of the backdrop being loaded
        self._hero_ph = None
        self._fade_job = None
        self._hover = None             # (row, index) under the pointer
        self._hover_row = None
        self._hover_job = None
        self._pop_job = None
        self._btn_hover = None
        self._bscale = {}
        self._bjob = None
        self._bspec = {}
        self._chevs, self._poster_boxes = [], []
        self._cw_boxes = []            # (x1, y1, x2, y2, row, index) of the Remove checkboxes
        self._cw_hover = self._cw_checked = None
        self._photos, self._pending, self._pil = {}, set(), {}
        self._det = {}
        self._done = queue.Queue()
        self._ex = ThreadPoolExecutor(max_workers=3)
        self._W = self._H = 0
        self._hero_h = 480
        self._card = (HERO_M, HERO_TOP, 600, 480)
        self._hero_wh = (600, 460)
        self._total_h = 0
        self._target = 0.0
        self._anim_job = None
        self._anim_t = 0.0
        self._rows_job = None
        self._layout_job = None
        self._logo_ph = None
        self._refs = []
        self._rows_refs = []

        self.cv.bind("<Configure>", self._on_configure)
        self.cv.bind("<Motion>", self._motion)
        self.cv.bind("<Leave>", self._leave)
        self.cv.bind("<Button-1>", self._click)
        self._install_wheel()
        self.after(25, self._pump)

    # ------------------------------------------------------------ data
    def source_changed(self):
        self._rebuild()

    def _rebuild(self):
        movies = list(self.lib._movies)
        rows = []
        if movies:
            by_key = {}
            for m in movies:                                   # (progress can sit under the id or the folder name)
                for k in userdata.keys(m):
                    by_key.setdefault(k, m)
            cont, seen = [], set()
            for k in userdata.in_progress():
                m = by_key.get(k)
                if m is not None and id(m) not in seen:
                    seen.add(id(m)); cont.append(m)
            mine = [m for m in movies if userdata.has("list", m)]
            if mine:
                rows.append({"title": "My List", "items": mine[:40], "kind": "poster"})
            recent = sorted(movies, key=lambda m: m.get("added", 0), reverse=True)[:24]
            rows.append({"title": "Recently added", "items": recent, "kind": "poster", "new": True})
            sug = list(getattr(self.lib, "_suggested", None) or [])
            if sug:
                rows.append({"title": "Suggested for you", "items": sug, "kind": "poster"})
            rated = [m for m in movies if _score(m) > 0]
            if len(rated) >= 4:
                rows.append({"title": "Top 10 in your library", "kind": "rank",
                             "items": sorted(rated, key=_score, reverse=True)[:10]})
            owned = {m["meta"]["tmdb_id"] for m in movies if m.get("meta")}
            miss = []
            for coll in self.lib._colls.values():
                for p in libmeta.missing_parts(coll, owned):
                    miss.append({"kind": "missing", "title": p["title"], "year": p["year"],
                                 "poster": self.lib._coll_posters.get(p["id"]),
                                 "tmdb_id": p["id"], "coll": coll["name"]})
            if miss:
                rows.append({"title": "Complete your collections", "items": miss[:30], "kind": "poster"})
            counts = {}
            for m in movies:
                for g in (m.get("meta") or {}).get("genres", []):
                    counts.setdefault(g, []).append(m)
            for g, ms in sorted(counts.items(), key=lambda kv: -len(kv[1]))[:4]:
                if len(ms) >= 4:
                    rows.append({"title": g, "kind": "poster",
                                 "items": sorted(ms, key=_score, reverse=True)[:24]})
            rows.append({"title": "Your library", "kind": "poster",
                         "items": sorted(movies, key=lambda m: m["title"].lower())[:60]})
        if movies and cont:                                    # "Continue watching" sits second, right under the first row
            rows.insert(min(1, len(rows)), {"title": "Continue watching", "items": cont[:20], "kind": "poster",
                                            "resume": True, "extra": CW_EXTRA})
        old = {r["title"]: r for r in self._rows}
        for r in rows:
            r["off"] = r["target"] = old.get(r["title"], {}).get("off", 0.0)
        self._rows = rows
        if movies and (self._hero is None or all(self._hero is not m for m in movies)):
            self._hero = self._pick_featured(movies)
            self._hero_req = None
        if not movies:
            self._hero = None
        self._queue_layout()

    def _pick_featured(self, movies):
        with_art = [m for m in movies if hero_art(m)]
        pool = sorted(with_art or movies, key=_score, reverse=True)[:8]
        return random.choice(pool) if pool else None

    def _details(self, m):
        k = str(m.get("folder"))
        if k not in self._det:
            try:
                self._det[k] = libmeta.read_details(m["folder"]) or {}
            except Exception:
                self._det[k] = {}
        return self._det[k]

    # ------------------------------------------------------------ layout
    def _on_configure(self, e):
        if (e.width, e.height) != (self._W, self._H):
            self._queue_layout()

    def _queue_layout(self):
        if self._layout_job is None:
            self._layout_job = self.after(30, self._layout)

    def _layout(self):
        self._layout_job = None
        cv = self.cv
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 200 or H < 200:
            return
        changed = (W, H) != (self._W, self._H)
        self._W, self._H = W, H
        card_h = max(380, min(int(H * 0.62), 580))
        self._card = (HERO_M, HERO_TOP, W - HERO_M, HERO_TOP + card_h)
        self._hero_wh = (W - 2 * HERO_M, card_h)
        self._hero_h = HERO_TOP + card_h + 22                  # rows start below the floating card

        n = max(4, min(8, int((W - 2 * PADX) / 165)))          # 5-8 cards across, bigger when wide
        pw = int((W - 2 * PADX - GAP * (n - 1)) / (n + 0.3))
        ph = int(pw * 1.5)
        if (pw, ph) != (self.PW, self.PH):
            self.PW, self.PH = pw, ph
            self._photos.clear(); self._pil.clear(); self._pending.clear()
        y = self._hero_h
        for r in self._rows:
            r["y"], xs, x = y, [], 0
            for i in range(len(r["items"])):
                num = (int(pw * 0.50) if i < 9 else int(pw * 0.96)) if r["kind"] == "rank" else 0
                xs.append(x + num)
                x += num + pw + GAP
            r["xs"], r["total"] = xs, PADX * 2 + x - GAP
            y += HEAD_H + ph + r.get("extra", 0) + ROW_GAP
        self._total_h = y + 10
        if changed:
            self._hero_pil = self._hero_req = None
        cv.delete("all")
        self._draw_hero()
        self._draw_rows()
        cv.configure(scrollregion=(0, 0, W, max(self._total_h, H)))
        self._request_backdrop()

    # ------------------------------------------------------------ hero
    def _request_backdrop(self):
        m = self._hero
        if not (m and HAS_PIL):
            return
        path = hero_art(m)
        W, hh = self._hero_wh
        token = id(m)
        if not path or self._hero_req == (token, W, hh):
            return
        self._hero_req = (token, W, hh)

        def work():
            try:
                im = Image.open(path)
                try: im.draft("RGB", (W, hh))
                except Exception: pass
                im = moviedialog.cover(im.convert("RGB"), W, hh, ay=0.2)    # keep the top: heads
                self._done.put(("hero", token, W, hh, card_image(im, W, hh)))
            except Exception:
                self._done.put(("hero", token, W, hh, None))
        self._ex.submit(work)

    def _draw_hero(self, slide=False):
        cv = self.cv
        cv.delete("hero")
        self._bspec = {}
        W, hh = self._hero_wh
        x0, y0, x1, y1 = self._card
        m = self._hero
        gx, gy = x0 - GLOW, y0 - GLOW                          # the card picture carries its glow margin
        if HAS_PIL and isinstance(self._hero_pil, Image.Image) and self._hero_pil.size == (W + 2 * GLOW, hh + 2 * GLOW):
            self._hero_ph = ImageTk.PhotoImage(self._hero_pil)
            cv.create_image(gx, gy, anchor="nw", image=self._hero_ph, tags=("hero", "herobg"))
        elif HAS_PIL and W > 10:                               # no art yet: still a finished dark card
            self._hero_ph = ImageTk.PhotoImage(card_image(None, W, hh))
            cv.create_image(gx, gy, anchor="nw", image=self._hero_ph, tags=("hero", "herobg"))
        if m is None:
            self._draw_empty()
            return
        meta, d, F = (m.get("meta") or {}), self._details(m), theme.font
        T = ("hero", "hc")
        x, y = x0 + 44, y0 + 100
        tw = int(min(520, W * 0.46))

        # brand tag: stays at the top-left of the card
        bx0, by0 = x, y0 + 30
        if HAS_PIL:                                            # the Foyer mark: accent tile + film reel
            mk = ImageTk.PhotoImage(theme.app_icon(26)); self._refs.append(mk)
            cv.create_image(bx0, by0, anchor="nw", image=mk, tags=("hero", "hb"))
        kind = "SERIES" if meta.get("media") == "tv" else "MOVIE"
        cv.create_text(bx0 + 38, by0 + 4, anchor="nw", text=_tracked(kind), fill=HD, font=F(9), tags=("hero", "hb"))

        # clear logo, else the title
        logo = first_image(m["folder"], "logos")
        shown = False
        if logo and HAS_PIL:
            try:
                lg = Image.open(logo).convert("RGBA")                  # the card is dark in every theme
                r = min(min(400, W * 0.42) / lg.width, 110 / lg.height, 1.6)
                lg = lg.resize((max(1, int(lg.width * r)), max(1, int(lg.height * r))), Image.LANCZOS)
                self._logo_ph = ImageTk.PhotoImage(lg)
                cv.create_image(x, y, anchor="nw", image=self._logo_ph, tags=T)
                y += lg.height + 12
                shown = True
            except Exception:
                pass
        if not shown:
            t = cv.create_text(x, y, anchor="nw", text=(meta.get("title") or m["title"]).upper(),
                               fill=HT, font=F(30, True), width=tw, tags=T)
            y = cv.bbox(t)[3] + 12

        sub = (meta.get("collection") or {}).get("name")
        if sub:
            t = cv.create_text(x, y, anchor="nw", text=_tracked(sub[:36]), fill=HM, font=F(9), tags=T)
            y = cv.bbox(t)[3] + 14

        # maturity box · year · runtime · genres
        cx = x
        cert = d.get("certification")
        if cert and HAS_PIL:
            f9 = tkfont.Font(font=F(9, True))
            cw = f9.measure(cert) + 14
            ph = theme.rr_photo(cw, 20, 3, HGLASS, HGLASS_LINE)
            self._refs.append(ph)
            cv.create_image(cx, y, anchor="nw", image=ph, tags=T)
            cv.create_text(cx + cw // 2, y + 10, text=cert, fill=HT, font=F(9, True), tags=T)
            cx += cw + 12
        rt = meta.get("runtime")
        bits = [m.get("year") or "", f"{rt // 60}h {rt % 60:02d}m" if rt and rt >= 60 else (f"{rt} min" if rt else "")]
        bits += (meta.get("genres") or [])[:3]
        t = cv.create_text(cx, y + 10, anchor="w", text="  ·  ".join(b for b in bits if b),
                           fill=HS, font=F(11), tags=T)
        y += 32

        # rating badges
        bx = x
        if meta.get("imdb_rating"):
            if HAS_PIL:
                ph = theme.rr_photo(38, 20, 3, GOLD); self._refs.append(ph)
                cv.create_image(bx, y, anchor="nw", image=ph, tags=T)
            cv.create_text(bx + 19, y + 10, text="IMDb", fill="black", font=F(8, True), tags=T)
            a = cv.create_text(bx + 48, y + 10, anchor="w", text=f"{meta['imdb_rating']:.1f}/10",
                               fill=HT, font=F(12, True), tags=T)
            bx = cv.bbox(a)[2] + 20
        elif meta.get("rating"):
            if HAS_PIL:                                         # quiet glass badge + gold star
                ph = theme.rr_photo(46, 20, 3, HGLASS, HGLASS_LINE); self._refs.append(ph)
                cv.create_image(bx, y, anchor="nw", image=ph, tags=T)
            cv.create_text(bx + 23, y + 10, text="TMDB", fill=HT, font=F(8, True), tags=T)
            a = cv.create_text(bx + 56, y + 10, anchor="w", text=f"★ {meta['rating']:.1f}",
                               fill=GOLD, font=F(12, True), tags=T)
            bx = cv.bbox(a)[2] + 20
        if meta.get("rt") is not None:
            a = cv.create_text(bx, y + 10, anchor="w", text=f"{meta['rt']}%", fill=theme.RT_RED,
                               font=F(12, True), tags=T)
            cv.create_text(cv.bbox(a)[2] + 6, y + 10, anchor="w", text="Rotten Tomatoes", fill=HT,
                           font=F(11), tags=T)
        y += 34

        # two-line synopsis
        ov = (d.get("overview") or "").strip()
        if ov:
            for line in wrap_lines(ov, F(11), 460, 2):
                t = cv.create_text(x, y, anchor="nw", text=line, fill=HS, font=F(11), tags=T)
                y = cv.bbox(t)[3] + 2
            y += 14

        # buttons
        resuming = bool(userdata.progress(m) and any(k in userdata.in_progress() for k in userdata.keys(m))) if m else False
        self._bspec["play"] = dict(x=x, y=y, w=134, h=46, text="Resume" if resuming else "Play",
                                   kind="primary", icon="play")
        self._bspec["details"] = dict(x=x + 148, y=y, w=148, h=46, text="More info", kind="secondary", icon="info")
        # settle the block: bottom-aligned above the row header, never above the top margin
        bb = cv.bbox("hc")
        if bb:
            dy = (y1 - 44) - (y + 46)
            dy = max(dy, y0 + 80 - bb[1])
            cv.move("hc", 0, dy)
            for s in self._bspec.values():
                s["y"] += dy
        for name in self._bspec:
            self._draw_btn(name, self._bscale.get(name, 1.0))
        if slide:
            self._slide(10)

    def _draw_empty(self):
        cv, F = self.cv, theme.font
        W, hh = self._hero_wh
        x0, y0 = self._card[:2]
        scanning = getattr(self.lib, "_scanning", False)
        has_path = bool((self.lib._get_path() or "").strip())
        ty = y0 + int(hh * 0.30)
        cv.create_text(x0 + 44, ty, anchor="nw", fill=HT, font=F(26, True),
                       text="Scanning your library…" if scanning else
                       ("No movies found here" if has_path else "Welcome"), tags="hero")
        cv.create_text(x0 + 44, ty + 48, anchor="nw", fill=HD, font=F(12), width=int(W * 0.5), tags="hero",
                       text="Looking through your folder." if scanning else
                       "Pick the folder that holds your movies. Organized films show up here with "
                       "artwork, ratings and franchises.")
        if not scanning:
            self._bspec["choose"] = dict(x=x0 + 44, y=ty + 120, w=210, h=46, text="Choose movie folder",
                                         kind="primary", icon=None)
            self._draw_btn("choose", 1.0)

    # buttons: rounded rectangles with an icon, grow slightly on hover
    def _draw_btn(self, name, scale=1.0):
        s = self._bspec.get(name)
        if not s:
            return
        cv, tag = self.cv, f"btn_{name}"
        cv.delete(tag)
        fill, hover, tcol = HBTN[s["kind"]]
        w, h = int(s["w"] * scale), int(s["h"] * scale)
        x, y = s["x"] - (w - s["w"]) // 2, s["y"] - (h - s["h"]) // 2
        T = ("hero", f"btn_{name}")
        if HAS_PIL:
            ph = theme.rr_photo(w, h, h // 2, hover if scale > 1.001 else fill)
            self._refs.append(ph)
            cv.create_image(x, y, anchor="nw", image=ph, tags=T)
        f = tkfont.Font(font=theme.font(12, True))
        tw = f.measure(s["text"])
        iw = 18 if s["icon"] else 0
        gx = x + (w - (iw + (10 if iw else 0) + tw)) // 2
        cy = y + h // 2
        if s["icon"] == "play":
            cv.create_polygon(gx, cy - 8, gx, cy + 8, gx + 14, cy, fill=tcol, outline=tcol, tags=T)
        elif s["icon"] == "info":
            cv.create_oval(gx, cy - 9, gx + 18, cy + 9, outline=tcol, width=2, tags=T)
            cv.create_text(gx + 9, cy, text="i", fill=tcol, font=theme.font(10, True), tags=T)
        cv.create_text(gx + iw + (10 if iw else 0), cy, anchor="w", text=s["text"], fill=tcol,
                       font=theme.font(12, True), tags=T)

    def _set_btn_hover(self, name):
        if name == self._btn_hover:
            return
        self._btn_hover = name
        if self._bjob is None:
            self._bjob = self.after(1, self._btn_tick)

    def _btn_tick(self):
        self._bjob = None
        again = False
        for name in list(self._bspec):
            cur = self._bscale.get(name, 1.0)
            tgt = 1.04 if name == self._btn_hover else 1.0
            if abs(tgt - cur) < 0.004:
                nxt = tgt
            else:
                nxt, again = cur + (tgt - cur) * 0.5, True
            if nxt != cur:
                self._bscale[name] = nxt
                self._draw_btn(name, nxt)
        if again:
            self._bjob = self.after(18, self._btn_tick)

    def _shift(self, d):
        self.cv.move("hc", 0, d)
        for name, sp in self._bspec.items():
            self.cv.move(f"btn_{name}", 0, d)
            sp["y"] += d

    def _slide(self, n=10, steps=5):
        """Hero text eases up into place after the film changes."""
        self._shift(n)
        self._slide_tick(n / steps, steps)

    def _slide_tick(self, d, left):
        if left > 0:
            self._shift(-d)
            self.after(16, lambda: self._slide_tick(d, left - 1))

    # ------------------------------------------------------------ rows
    def _draw_rows(self):
        self.cv.delete("rows")
        self._chevs, self._poster_boxes, self._rows_refs, self._cw_boxes = [], [], [], []
        for ri in range(len(self._rows)):
            self._draw_row(ri, full=False)
        self._raise_pop()

    def _draw_row(self, ri, full=True):
        cv, r, W = self.cv, self._rows[ri], self._W
        if "y" not in r:
            return
        cv.delete(f"row{ri}")
        tag = ("rows", f"row{ri}")
        PW, PH = self.PW, self.PH
        cv.create_text(PADX, r["y"] + 6, anchor="nw", text=r["title"], fill=theme.TEXT,
                       font=theme.font(16, True), tags=tag)
        py = r["y"] + HEAD_H
        maxoff = max(0.0, r["total"] - W)
        r["maxoff"] = maxoff
        off = r["off"]
        self._poster_boxes = [b for b in self._poster_boxes if b[4] != ri]
        self._chevs = [c for c in self._chevs if c[4] != ri]
        self._cw_boxes = [b for b in self._cw_boxes if b[4] != ri]
        for i, m in enumerate(r["items"]):
            x = PADX + r["xs"][i] - off
            if x > W:
                break
            if x + PW < (-PW if r["kind"] == "rank" else 0):
                continue
            if r["kind"] == "rank":
                self._draw_rank(i, x, py, tag)
            self._draw_poster(m, x, py, tag, new=r.get("new"), resume=r.get("resume"))
            self._poster_boxes.append((x, py, x + PW, py + PH, ri, i))
            if r.get("resume"):
                self._draw_remove(ri, i, x, py + PH, tag)
        if self._hover_row == ri:                              # glass chevrons only while the row is hovered
            if off < maxoff - 1:
                self._chev(W - 56, py, ri, +1, tag)
            if off > 1:
                self._chev(0, py, ri, -1, tag)
        if full:
            self._raise_pop()

    def _draw_remove(self, ri, i, x, y, tag):
        """The small 'Remove' checkbox under a Continue-watching poster."""
        cv = self.cv
        on = self._cw_checked == (ri, i)
        hov = self._cw_hover == (ri, i)
        bx, by = x + 3, y + 11
        if HAS_PIL:
            edge = "#ffffff" if hov else "#8c8c8c"
            k = theme.rr_photo(17, 17, 4, theme.BRAND, theme.BRAND, 2) if on else \
                theme.rr_photo(17, 17, 4, (255, 255, 255, 0), edge, 2)
            self._rows_refs.append(k)
            cv.create_image(bx, by, anchor="nw", image=k, tags=tag)
        else:
            cv.create_rectangle(bx, by, bx + 16, by + 16, outline="#ffffff" if hov else "#8c8c8c", width=2, tags=tag)
        if on:
            cv.create_text(bx + 8, by + 8, text="✓", fill="white", font=theme.font(9, True), tags=tag)
        cv.create_text(bx + 26, by + 8, anchor="w", text="Remove", fill="#ffffff" if hov else "#8c8c8c",
                       font=theme.font(9), tags=tag)
        self._cw_boxes.append((x, y + 2, x + 104, y + 32, ri, i))

    def _set_cw_hover(self, key):
        if key == self._cw_hover:
            return
        old, self._cw_hover = self._cw_hover, key
        for k in {old, key}:
            if k:
                self._draw_row(k[0])

    def _ask_remove(self, ri, i):
        try:
            m = self._rows[ri]["items"][i]
        except (IndexError, KeyError):
            return
        self._cw_checked = (ri, i)                             # the box ticks while the question is up
        self._draw_row(ri)
        self.update_idletasks()
        ok = messagebox.askyesno("Remove from Continue watching",
                                 f"Remove “{m.get('title', 'this film')}” from Continue watching?\n\n"
                                 "Foyer forgets where you stopped. The film itself isn't touched.",
                                 parent=self.winfo_toplevel())
        self._cw_checked = None
        if ok:
            userdata.clear_progress(m)                         # (tells the app to refresh Home)
            self._rebuild()
        else:
            self._draw_row(ri)

    def _draw_rank(self, i, x, py, tag):
        """Big outlined number tucked behind the poster's left edge."""
        n = str(i + 1)
        size = int(self.PH * 0.30)
        f = ("Helvetica", size, "bold")
        ex, cy = x + 16, py + self.PH - int(self.PH * 0.30)
        for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3), (-2, -2), (2, 2), (-2, 2), (2, -2)):
            self.cv.create_text(ex + dx, cy + dy, anchor="e", text=n, fill="#7d7d7d", font=f, tags=tag)
        self.cv.create_text(ex, cy, anchor="e", text=n, fill=theme.BG, font=f, tags=tag)

    def _draw_poster(self, m, x, y, tag, new=False, resume=False):
        cv, PW, PH = self.cv, self.PW, self.PH
        missing = m.get("kind") == "missing"
        suggest = m.get("kind") == "suggest"
        grey = missing or suggest                       # films you don't have are shown greyed out
        path = m.get("poster")
        ph = self._photo(path, grey) if path else None
        if ph is not None:
            cv.create_image(x, y, anchor="nw", image=ph, tags=tag)
        else:
            if HAS_PIL:
                k = theme.rr_photo(PW, PH, RADIUS, theme.MISS[0] if grey else theme.CARD,
                                   theme.MISS[1] if grey else theme.BORDER)
                self._rows_refs.append(k)
                cv.create_image(x, y, anchor="nw", image=k, tags=tag)
            cv.create_text(x + PW // 2, y + PH // 2, text=m["title"], fill=theme.FAINT,
                           font=theme.font(9), width=PW - 24, justify="center", tags=tag)
        if missing:
            cv.create_rectangle(x + 10, y + PH - 30, x + PW - 10, y + PH - 10, fill="#2a2110",
                                outline="", tags=tag)
            cv.create_text(x + PW // 2, y + PH - 20, text="MISSING", fill=theme.WARN,
                           font=theme.font(8, True), tags=tag)
        if suggest:
            cv.create_rectangle(x + 10, y + PH - 30, x + PW - 10, y + PH - 10, fill="#1c1c1c",
                                outline="", tags=tag)
            cv.create_text(x + PW // 2, y + PH - 20, fill=theme.GOLD, font=theme.font(8, True), tags=tag,
                           text="SUGGESTED" + (f"   ★ {m['vote']:.1f}" if m.get("vote") else ""))
        if resume and not grey:                                                        # "how far you got" bar
            pr = userdata.progress(m) or {}
            if pr.get("dur"):
                frac = max(0.03, min(1.0, pr.get("pos", 0) / pr["dur"]))
                bx0, bx1, by = x + 10, x + PW - 10, y + PH - 12
                cv.create_rectangle(bx0, by, bx1, by + 4, fill="#3a3a3a", outline="", tags=tag)
                cv.create_rectangle(bx0, by, bx0 + (bx1 - bx0) * frac, by + 4, fill=theme.BRAND, outline="", tags=tag)
        if not grey and userdata.has("watched", m) and HAS_PIL:                        # green tick, top-right
            cv.create_oval(x + PW - 30, y + 8, x + PW - 8, y + 30, fill=theme.GOOD, outline="", tags=tag)
            cv.create_text(x + PW - 19, y + 19, text="✓", fill="#0b0b0b", font=theme.font(9, True), tags=tag)
        if not grey and new and time.time() - (m.get("added") or 0) < 7 * 86400 and HAS_PIL:
            k = theme.rr_photo(46, 18, 3, theme.BRAND); self._rows_refs.append(k)
            cv.create_image(x + PW // 2 - 23, y + PH - 26, anchor="nw", image=k, tags=tag)
            cv.create_text(x + PW // 2, y + PH - 17, text="NEW", fill="white", font=theme.font(8, True), tags=tag)

    def _chev(self, x, py, ri, d, tag):
        """Translucent dark strip, full poster height, crisp white chevron."""
        cv = self.cv
        if HAS_PIL:
            k = theme.rr_photo(56, self.PH, RADIUS, (20, 20, 20, 175))
            self._rows_refs.append(k)
            cv.create_image(x, py, anchor="nw", image=k, tags=tag)
        cx, cy = x + 28, py + self.PH // 2
        s = 6 * d
        cv.create_line(cx - s, cy - 11, cx + s, cy, cx - s, cy + 11, fill="white", width=3,
                       capstyle="round", joinstyle="round", tags=tag)
        self._chevs.append((x, py, x + 56, py + self.PH, ri, d))

    # ------------------------------------------------------------ images
    def _photo(self, path, missing):
        key = (str(path), missing, self.PW)
        ph = self._photos.get(key)
        if ph is not None:
            return ph or None
        if key not in self._pending and HAS_PIL:
            self._pending.add(key)
            self._ex.submit(self._load, key, path, missing, self.PW, self.PH)
        return None

    def _load(self, key, path, grey, pw, ph):
        try:
            try:
                im = Image.open(path)
                try: im.draft("RGB", (pw * 2, ph * 2))
                except Exception: pass
                im = im.convert("RGB")
            except Exception:
                im = libmeta.load_thumb(path, "poster")
                if im is None:
                    raise ValueError
            im = im.resize((pw, ph), Image.LANCZOS)
            if grey:                                   # greyed out, but light enough to still read
                from PIL import ImageEnhance
                pre_dimmed = "collection_posters" in str(path).replace("\\", "/")     # saved at 45% already
                im = ImageEnhance.Brightness(im.convert("L").convert("RGB")).enhance(1.38 if pre_dimmed else 0.62)
            self._done.put(("poster", key, add_edge(theme.round_corners(im, RADIUS, theme.BG), RADIUS)))
        except Exception:
            self._done.put(("poster", key, None))

    def _pump(self):
        dirty = False
        try:
            for _ in range(8):
                msg = self._done.get_nowait()
                if msg[0] == "poster":
                    _k, key, im = msg
                    self._pending.discard(key)
                    if key[2] != self.PW:
                        continue
                    self._photos[key] = ImageTk.PhotoImage(im) if im is not None else False
                    if im is not None:
                        self._pil[key] = im
                    dirty = True
                elif msg[0] == "hero":
                    _k, token, W, hh, im = msg
                    if self._hero is not None and token == id(self._hero) and (W, hh) == self._hero_wh:
                        self._set_hero_image(im)
        except queue.Empty:
            pass
        if dirty and self._rows_job is None:
            self._rows_job = self.after(30, self._redraw_rows)
        try:
            self.after(25, self._pump)
        except tk.TclError:
            pass

    def _redraw_rows(self):
        self._rows_job = None
        self._draw_rows()

    def _set_hero_image(self, im):
        """New backdrop arrived: cross-fade from the one on screen."""
        old = self._hero_pil if isinstance(self._hero_pil, Image.Image) else None
        if im is None:
            return
        self._hero_pil = im
        if self._fade_job:
            self.after_cancel(self._fade_job)
            self._fade_job = None
        if old is not None and old.size == im.size:
            self._fade(old, im, 1)
        else:
            self._hero_ph = ImageTk.PhotoImage(im)
            self.cv.delete("herobg")
            i = self.cv.create_image(self._card[0] - GLOW, self._card[1] - GLOW, anchor="nw",
                                     image=self._hero_ph, tags=("hero", "herobg"))
            self.cv.tag_lower(i)

    def _fade(self, old, new, step, n=7):
        self._hero_ph = ImageTk.PhotoImage(Image.blend(old, new, _smooth(step / n)))
        self.cv.delete("herobg")
        i = self.cv.create_image(self._card[0] - GLOW, self._card[1] - GLOW, anchor="nw",
                                 image=self._hero_ph, tags=("hero", "herobg"))
        self.cv.tag_lower(i)
        if step < n:
            self._fade_job = self.after(30, lambda: self._fade(old, new, step + 1, n))
        else:
            self._fade_job = None

    # ------------------------------------------------------------ hover pop
    def _pop_key(self, ri, i):
        m = self._rows[ri]["items"][i]
        return (str(m.get("poster")), m.get("kind") in ("missing", "suggest"), self.PW), m

    def _pop_image(self, pil, s, final):
        w, h = pil.size
        nw, nh = int(w * s), int(h * s)
        im = pil.resize((nw, nh), Image.LANCZOS if final else Image.BILINEAR)
        if final:                                               # darker foot for the caption
            g = Image.linear_gradient("L").resize((nw, nh))
            g = g.point(lambda v: int(215 * _smooth((v / 255 - 0.58) / 0.42)))
            im = Image.composite(Image.new("RGB", (nw, nh), (0, 0, 0)), im, g)
        pad = 30
        size = (nw + 2 * pad, nh + 2 * pad)
        sh = Image.new("L", size, 0)
        ImageDraw.Draw(sh).rounded_rectangle([pad, pad + 10, pad + nw, pad + nh + 10], radius=8, fill=210)
        sh = sh.filter(ImageFilter.GaussianBlur(12))
        out = Image.new("RGBA", size, (0, 0, 0, 0))
        out.putalpha(sh)
        mk = Image.new("L", (nw * 3, nh * 3), 0)
        ImageDraw.Draw(mk).rounded_rectangle([0, 0, nw * 3 - 1, nh * 3 - 1], radius=RADIUS * 3 + 3, fill=255)
        mk = mk.resize((nw, nh), Image.LANCZOS)
        out.paste(im, (pad, pad), mk)
        return ImageTk.PhotoImage(out), pad

    def _start_pop(self):
        self._pop_step(0)

    def _pop_step(self, n):
        self._pop_job = None
        if not self._hover:
            return
        ri, i = self._hover
        try:
            key, m = self._pop_key(ri, i)
        except IndexError:
            return
        pil = self._pil.get(key)
        box = next((b for b in self._poster_boxes if b[4] == ri and b[5] == i), None)
        if pil is None or box is None:
            return
        scales = (1.03, 1.065, 1.10)
        s = scales[n]
        ph, pad = self._pop_image(pil, s, n == len(scales) - 1)
        self._pop_ref = ph
        x1, y1, x2, y2 = box[:4]
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        w, h = pil.size[0] * s, pil.size[1] * s
        cx = min(max(cx, w / 2 + 6), self._W - w / 2 - 6)             # keep the pop inside the window
        self.cv.delete("pop")
        self.cv.create_image(cx - w / 2 - pad, cy - h / 2 - pad, anchor="nw", image=ph, tags="pop")
        if n == len(scales) - 1:
            F, mt = theme.font, m.get("meta") or {}
            bits = [b for b in (m.get("year"), f"{mt['runtime']} min" if mt.get("runtime") else "") if b]
            if m.get("kind") == "suggest" and m.get("because"):
                bits = ["Because you have " + (m["because"] if len(m["because"]) <= 24 else m["because"][:23] + "…")]
            self.cv.create_text(cx - w / 2 + 12, cy + h / 2 - 40, anchor="nw", text=m["title"],
                                fill="white", font=F(10, True), width=int(w - 24), tags="pop")
            if bits:
                self.cv.create_text(cx - w / 2 + 12, cy + h / 2 - 20, anchor="nw", text="  ·  ".join(bits),
                                    fill="#cfcfcf", font=F(8), width=int(w - 24), tags="pop")
        else:
            self._pop_job = self.after(18, lambda: self._pop_step(n + 1))

    def _raise_pop(self):
        self.cv.tag_raise("pop")

    # ------------------------------------------------------------ interaction
    def _canvas_xy(self, e):
        return self.cv.canvasx(e.x), self.cv.canvasy(e.y)

    def _hit(self, x, y):
        for x1, y1, x2, y2, ri, d in self._chevs:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return ("chev", ri, d)
        for name, s in self._bspec.items():
            if s["x"] <= x <= s["x"] + s["w"] and s["y"] <= y <= s["y"] + s["h"]:
                return ("btn", name)
        for x1, y1, x2, y2, ri, i in self._cw_boxes:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return ("cw", ri, i)
        for x1, y1, x2, y2, ri, i in self._poster_boxes:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return ("poster", ri, i)
        return None

    def _row_at(self, cy):
        for ri, r in enumerate(self._rows):
            if "y" in r and r["y"] <= cy <= r["y"] + HEAD_H + self.PH + r.get("extra", 0):
                return ri
        return None

    def _motion(self, e):
        x, y = self._canvas_xy(e)
        h = self._hit(x, y)
        self.cv.config(cursor="hand2" if h else "")
        self._set_btn_hover(h[1] if h and h[0] == "btn" else None)
        row = self._row_at(y)
        if row != self._hover_row:
            old, self._hover_row = self._hover_row, row
            for r in (old, row):
                if r is not None:
                    self._draw_row(r)
        self._set_hover((h[1], h[2]) if h and h[0] == "poster" else None)
        self._set_cw_hover((h[1], h[2]) if h and h[0] == "cw" else None)

    def _leave(self, _e=None):
        self._set_btn_hover(None)
        self._set_hover(None)
        self._set_cw_hover(None)
        if self._hover_row is not None:
            old, self._hover_row = self._hover_row, None
            self._draw_row(old)

    def _set_hover(self, key):
        if key == self._hover:
            return
        self._hover = key
        self.cv.delete("pop")
        for j in (self._pop_job, self._hover_job):
            if j:
                self.after_cancel(j)
        self._pop_job = self._hover_job = None
        if key:
            self._pop_job = self.after(60, self._start_pop)
            self._hover_job = self.after(340, self._hover_to_hero)

    def _hover_to_hero(self):
        self._hover_job = None
        if not self._hover:
            return
        ri, i = self._hover
        try:
            m = self._rows[ri]["items"][i]
        except IndexError:
            return
        if m.get("kind") in ("missing", "suggest") or m is self._hero:
            return
        self._hero = m
        self._hero_req = None
        self._draw_hero(slide=True)
        self._request_backdrop()

    def _click(self, e):
        h = self._hit(*self._canvas_xy(e))
        if not h:
            return
        if h[0] == "btn":
            m = self._hero
            if h[1] == "play" and m:
                if moviedialog.find_video(m["folder"]):
                    import player
                    player.play(self.winfo_toplevel(), m)
                else:
                    self.open_movie(m)
            elif h[1] == "details" and m:
                self.open_movie(m)
            elif h[1] == "choose":
                self.choose_folder()
        elif h[0] == "cw":
            self._ask_remove(h[1], h[2])
        elif h[0] == "chev":
            ri, d = h[1], h[2]
            r = self._rows[ri]
            r["target"] = min(max(r["off"] + d * (self._W - 2 * PADX - 90), 0), r["maxoff"])
            self._animate_row(ri)
        elif h[0] == "poster":
            m = self._rows[h[1]]["items"][h[2]]
            if m.get("kind") in ("missing", "suggest"):
                webbrowser.open(f"https://www.themoviedb.org/movie/{m['tmdb_id']}")
            else:
                self.open_movie(m)

    def _animate_row(self, ri):
        r = self._rows[ri]
        diff = r["target"] - r["off"]
        self.cv.delete("pop")
        if abs(diff) < 1:
            r["off"] = r["target"]
            self._draw_row(ri)
            return
        r["off"] += diff * 0.2
        self._draw_row(ri)
        self.after(14, lambda: self._animate_row(ri))

    # ------------------------------------------------------------ scrolling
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
                return x, self.cv.canvasy(y)
        except tk.TclError:
            pass
        return None

    def _on_wheel(self, e):
        pos = self._inside()
        if pos is None:
            return
        num = getattr(e, "num", None)
        d = -120 if num == 4 else 120 if num == 5 else -(getattr(e, "delta", 0) or 0)
        if (e.state & 1) and self._row_at(pos[1]) is not None:       # Shift = sideways
            self._scroll_row(self._row_at(pos[1]), d * 0.8)
        else:
            self._scroll_by(d * self.SPEED)
        return "break"

    def _on_touchpad(self, e):
        pos = self._inside()
        if pos is None:
            return
        try:
            dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
            dx, dy = float(dx), float(dy)
        except Exception:
            return "break"
        ri = self._row_at(pos[1])
        if ri is not None and abs(dx) > abs(dy):
            self._scroll_row(ri, -dx)
        elif dy:
            self._scroll_by(-dy * self.SPEED)
        return "break"

    def _scroll_row(self, ri, dx):
        r = self._rows[ri]
        r["off"] = r["target"] = min(max(r["off"] + dx, 0), r.get("maxoff", 0))
        self.cv.delete("pop")
        self._draw_row(ri)

    def _scroll_by(self, dy):
        cv = self.cv
        ch = cv.winfo_height()
        max_y = max(0, self._total_h - ch)
        if max_y <= 0:
            return
        if abs(dy) > 24:
            dy = math.copysign(24 + (abs(dy) - 24) ** 0.8, dy)
        cur = cv.canvasy(0)
        base = self._target if self._anim_job else cur
        self._target = min(max(base + dy, cur - 2 * ch, 0), min(cur + 2 * ch, max_y))
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _anim(self):
        self._anim_job = None
        cv = self.cv
        if self._total_h <= 0:
            return
        now = time.perf_counter()
        dt = min(now - self._anim_t, 0.05)
        self._anim_t = now
        cur = cv.canvasy(0)
        diff = self._target - cur
        if abs(diff) < 0.6:
            step, again = diff, False
        else:
            step = math.copysign(max(abs(diff) * (1 - math.exp(-dt / (self.GLIDE_MS / 1000.0))), 0.8), diff)
            again = True
        cv.yview_moveto((cur + step) / max(self._total_h, 1))
        if again:
            self._anim_job = self.after(3, self._anim)


# ------------------------------------------------------------------ helpers
def first_image(folder, cat):
    files = moviedialog.images_in(folder, cat)
    return files[0] if files else None


def hero_art(m):
    return first_image(m["folder"], "backgrounds") or first_image(m["folder"], "banners")
