"""
ytssheet.py - the film sheet Browse opens when you click a poster.

It is built the same way as the library's movie dialog (moviedialog.MovieDialog): one scrolling card with
rounded top corners floating over the blurred app, a round ✕, the capsule section bar on the left
(Top / Qualities / More Like This), a big backdrop with the title, a white Trailer pill and round
buttons, then the facts.  The "Media" part of the library dialog becomes "Qualities" here: one tile per
file YTS offers (resolution, source, codec, size, seeds) with Magnet / .torrent buttons.

Everything slow (pictures, YTS' detail + suggestion calls) runs in a thread that only puts results in a
queue; the sheet's own after() loop picks them up, so no Tk call is ever made off the main thread.
"""
import html, io, math, queue, threading, time, traceback, webbrowser
import tkinter as tk
from tkinter import font as tkfont
from urllib.parse import quote

import requests

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

import theme, moviedialog, ytsapi, qbt

GOLD, GLASS, GLASS_LINE = moviedialog.GOLD, moviedialog.GLASS, moviedialog.GLASS_LINE
YTS_GREEN = "#6ac045"

TRACKERS = ("udp://open.demonii.com:1337/announce", "udp://tracker.openbittorrent.com:80",
            "udp://tracker.coppersurfer.tk:6969", "udp://tracker.opentrackr.org:1337/announce",
            "udp://torrent.gresille.org:80/announce", "udp://p4p.arenabg.com:1337",
            "udp://tracker.leechers-paradise.org:6969")

QUALITY_NAME = {"2160p": "4K Ultra HD", "1080p": "Full HD", "720p": "HD", "480p": "Standard", "3D": "3D"}
QUALITY_RANK = {"2160p": 0, "1080p": 1, "720p": 2, "480p": 3, "3D": 4}
QUALITY_COLOR = {"2160p": "#f5c518", "1080p": "#46d369", "720p": "#5aa9ff"}
SOURCE_RANK = {"bluray": 0, "web": 1}
LANGS = {"en": "English", "fr": "French", "es": "Spanish", "de": "German", "it": "Italian", "ja": "Japanese",
         "ko": "Korean", "zh": "Chinese", "cn": "Chinese", "hi": "Hindi", "ru": "Russian", "pt": "Portuguese",
         "sv": "Swedish", "da": "Danish", "no": "Norwegian", "nl": "Dutch", "pl": "Polish", "tr": "Turkish",
         "th": "Thai", "ar": "Arabic", "fa": "Persian", "he": "Hebrew", "is": "Icelandic", "fi": "Finnish"}


def magnet_for(torrent, title):
    h = torrent.get("hash") or ""
    if not h:
        return ""
    return (f"magnet:?xt=urn:btih:{h}&dn={quote(title)}" + "".join(f"&tr={quote(t, safe=':/')}" for t in TRACKERS))


def sorted_torrents(torrents):
    return sorted(torrents or [], key=lambda t: (QUALITY_RANK.get(t.get("quality", ""), 9),
                                                 SOURCE_RANK.get((t.get("type") or "").lower(), 5)))


def best_synopsis(m):
    texts = [m.get(k) or "" for k in ("description_full", "synopsis", "summary", "description_intro")]
    return html.unescape(max(texts, key=len)).strip()


def greyed(im, bg_rgb, k=0.5):
    """Colour-drained, dimmed copy of an RGB picture - how Browse shows films you already own."""
    g = ImageOps.grayscale(im).convert("RGB")
    return Image.blend(g, Image.new("RGB", im.size, tuple(bg_rgb)), k)


def title_of(m):
    return m.get("title_english") or m.get("title") or "Unknown"


class FilmSheet(tk.Frame):
    """In-window overlay: the app behind is blurred, the card floats on top and scrolls."""
    SPEED, GLIDE_MS = 0.45, 40.0
    PAD = 48
    TOP = 30            # gap above the card; it runs all the way down to the bottom edge
    CR = 22             # corner radius of the card's top corners
    TILE_H = 156
    SECTIONS = {"top": "Top", "files": "Qualities", "similar": "More Like This"}
    SECTION_ICON = {"top": "up", "files": "download", "similar": "similar"}

    def __init__(self, parent, movie, api_base="", on_close=None, owned_fn=None, on_pick=None, on_download=None):
        self.root = parent.winfo_toplevel()
        super().__init__(self.root, bg="#050505")
        self.m = dict(movie)
        self.api_base = api_base
        self._on_close = on_close
        self._owned_fn = owned_fn                   # callable(yts_movie) -> bool (is it in the library?)
        self._on_pick = on_pick                     # callable(yts_movie): open another film
        self._on_download = on_download             # callable(): a torrent was handed to qBittorrent
        self._dl = {}                               # tile index -> "sending" | "sent" | "fail"
        self._dl_msg = ("", "")                     # (text, colour) shown under the file tiles
        self._owned = False
        self._closed = False
        self._prev_active = None
        self._q = queue.Queue()
        self._refs = []                             # page PhotoImages (rebuilt with the page)
        self._slots = []                            # (movie id, x, y, w, h, owned) suggestion posters
        self._btns, self._hits = {}, []
        self._hover = None
        self._hint, self._hint_id = "", None
        self._job = self._anim_job = self._pump_job = self._slide_job = None
        self._target, self._anim_t = 0.0, 0.0
        self._sticky_y = 0.0
        self._total = 0
        self._spy, self._spy_keys = None, ()
        self._sect = []
        self._jump = self._tau = None
        self._pin = None                            # section the user clicked but the page can't scroll to
        self._esc = None
        self._bgpil = None
        self._hero_raw = self._poster_raw = None
        self._hero_failed = False
        self._details = "loading"                   # loading | done
        self._sugg = None                           # None = not asked yet / failed, else [movie dicts]
        self._raw = {}                              # movie id -> PIL poster (suggestions)
        self._thumbs = {}                           # (id, w, h, owned) -> PhotoImage
        self._hero_cache = None

        try:
            if not HAS_PIL:
                raise RuntimeError("the film sheet needs Pillow  (pip install pillow)")
            self._owned = self._is_owned(self.m)
            bgimg = moviedialog._snapshot(self.root)            # grab BEFORE the overlay covers the window
            self._bgpil = bgimg
            self.place(x=0, y=0, relwidth=1, relheight=1)
            self.lift()
            self._prev_active = moviedialog.ACTIVE
            moviedialog.ACTIVE = self                           # the pages behind stand down (wheel, hover)
            moviedialog.install_wheel(self.root)

            self._bgcv = tk.Canvas(self, bg="#050505", highlightthickness=0)
            self._bgcv.pack(fill="both", expand=True)
            if bgimg is not None:
                self._bgph = ImageTk.PhotoImage(bgimg)
                self._bgcv.create_image(0, 0, anchor="nw", image=self._bgph)
            self._bgcv.bind("<Button-1>", lambda e: self.close())    # click outside the card closes

            self._card = tk.Frame(self, bg=theme.PANEL, highlightthickness=0)
            self._mc = tk.Canvas(self._card, bg=theme.PANEL, highlightthickness=0)
            self._mc.pack(fill="both", expand=True)
            self._place_card(slide=True)
            self.bind("<Configure>", lambda e: self._place_card())
            self._mc.bind("<Configure>", self._queue_page)
            self._mc.bind("<Motion>", self._motion)
            self._mc.bind("<Button-1>", self._click)
            self._mc.bind("<Leave>", lambda e: self._set_hover(None))

            self._esc = self.root.bind("<Escape>",
                                       lambda e: self.close() if moviedialog.ACTIVE is self else None, "+")
            self._pump_job = self.after(40, self._pump)
            self.focus_set()
            self._start_work()
        except Exception:
            self.close()                                        # never leave a half-built overlay on top
            raise

    # -- small helpers ------------------------------------------------------
    def _is_owned(self, m):
        try:
            return bool(self._owned_fn(m)) if self._owned_fn else False
        except Exception:
            return False

    def _text(self, x, y, text, size=11, bold=False, fill=theme.TEXT, width=None, italic=False, anchor="nw"):
        f = theme.font(size, bold)
        if italic:
            f = (f[0], size, "italic")
        kw = {"width": width} if width else {}
        return self._mc.create_text(x, y, anchor=anchor, text=text, fill=fill, font=f, **kw)

    # -- geometry (same card as the library dialog) ------------------------------
    def _card_width(self):
        rw = max(self.root.winfo_width(), 400)
        return min(max(int(rw * 0.58), 720), 1000) if rw > 780 else rw - 24

    def _geom(self):
        """(card width, top gap, card height): the card hangs from TOP and reaches the window bottom."""
        rh = max(self.root.winfo_height(), 300)
        return self._card_width(), self.TOP, rh - self.TOP

    def _place_card(self, slide=False):
        if self._closed:
            return
        w, top, h = self._geom()
        if slide:
            self._card.place(relx=0.5, y=top + 36, anchor="n", width=w, height=h)
            self._slide_in(0)
        else:
            self._card.place_configure(relx=0.5, y=top, anchor="n", width=w, height=h)
        self._place_spy()

    def _slide_in(self, n, steps=7):
        """The card eases up into place (a quick, subtle entrance)."""
        self._slide_job = None
        if self._closed:
            return
        try:
            self._card.place_configure(y=self.TOP + round(36 * (1 - moviedialog._smooth(n / steps))))
        except tk.TclError:
            return
        if n < steps:
            self._slide_job = self.after(16, lambda: self._slide_in(n + 1, steps))

    def close(self):
        if self._closed:
            return
        self._closed = True
        if moviedialog.ACTIVE is self:
            moviedialog.ACTIVE = self._prev_active
        for j in (self._job, self._anim_job, self._pump_job, self._slide_job):
            if j:
                try:
                    self.after_cancel(j)
                except Exception:
                    pass
        try:
            if self._esc:
                self.root.unbind("<Escape>", self._esc)
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        if self._on_close:
            try:
                self._on_close()
            except Exception:
                pass

    # -- background work (threads never touch Tk) -----------------------------------
    @staticmethod
    def _get_image(url):
        r = requests.get(url, timeout=12, headers=ytsapi.HEADERS)
        r.raise_for_status()
        return Image.open(io.BytesIO(r.content)).convert("RGB")

    @staticmethod
    def _spawn(fn, *a):
        threading.Thread(target=fn, args=a, daemon=True).start()

    def _start_work(self):
        m = dict(self.m)
        self._spawn(self._work_hero, m)
        self._spawn(self._work_details, m)

    def _work_hero(self, m):
        tried = set()
        for key, fallback in (("background_image_original", False), ("background_image", False),
                              ("large_cover_image", True), ("medium_cover_image", True)):
            url = m.get(key)
            if not url or url in tried:
                continue
            tried.add(url)
            try:
                self._q.put(("hero", self._get_image(url), fallback))
                return
            except Exception:
                continue
        self._q.put(("hero", None, False))

    def _work_details(self, m):
        try:                                                    # cast + the fullest synopsis + every file
            det = ytsapi.CLIENT.fetch_details(self.api_base, m.get("id"))
            self._q.put(("details", det if isinstance(det, dict) else {}))
        except Exception as ex:
            self._q.put(("details", {"_error": str(ex) or type(ex).__name__}))
        try:                                                    # four related films
            sug = ytsapi.CLIENT.fetch_suggestions(self.api_base, m.get("id"))
            self._q.put(("sugg", sug))
        except Exception:
            self._q.put(("sugg", None))

    def _work_thumb(self, mid, url):
        try:
            self._q.put(("thumb", mid, self._get_image(url)))
        except Exception:
            self._q.put(("thumb", mid, None))

    def _pump(self):
        self._pump_job = None
        if self._closed:
            return
        dirty = False
        try:
            for _ in range(8):
                msg = self._q.get_nowait()
                kind = msg[0]
                if kind == "hero":
                    if msg[1] is None:
                        self._hero_failed = True
                    elif msg[2]:                                # only a poster was available
                        self._poster_raw, self._hero_failed = msg[1], True
                    else:
                        self._hero_raw = msg[1]
                    self._hero_cache = None
                    dirty = True
                elif kind == "details":
                    self._on_details(msg[1])
                    dirty = True
                elif kind == "sugg":
                    self._on_suggestions(msg[1])
                    dirty = True
                elif kind == "thumb":
                    self._on_thumb(msg[1], msg[2])
                elif kind == "dl":
                    self._on_dl_done(msg[1], msg[2], msg[3])
                    dirty = True
        except queue.Empty:
            pass
        except Exception:
            traceback.print_exc()
        try:
            if dirty:
                self._queue_page()
            self._pump_job = self.after(40, self._pump)
        except tk.TclError:
            pass

    # -- Download straight into qBittorrent -------------------------------------------------------
    def _send(self, i, torrent):
        """Hand this file's magnet to qBittorrent (worker thread; the answer comes back through the queue)."""
        if self._dl.get(i) == "sending":
            return
        title = title_of(self.m)
        mg = magnet_for(torrent, title)
        if not mg:
            return
        self._dl[i] = "sending"
        self._dl_msg = ("", "")
        cover = self.m.get("medium_cover_image") or self.m.get("large_cover_image") or ""
        year, q = str(self.m.get("year") or ""), torrent.get("quality") or ""

        def work():
            try:
                ok, msg, _h = qbt.send_magnet(mg, title, year, cover, q)
            except Exception as ex:                                   # noqa: BLE001 - always answer the sheet
                ok, msg = False, f"{ex.__class__.__name__}: {ex}"
            self._q.put(("dl", i, ok, msg))
        self._spawn(work)
        self._queue_page()

    def _on_dl_done(self, i, ok, msg):
        self._dl[i] = "sent" if ok else "fail"
        if ok:
            tail = "It's on the Downloads page." if msg.startswith("Already") else "Watch it fill in on the Downloads page."
            self._dl_msg = (f"✓ {msg}  {tail}", theme.GOOD)
            if self._on_download:
                try:
                    self._on_download()
                except Exception:                                      # noqa: BLE001
                    pass
        else:
            self._dl_msg = ("✗ " + msg, theme.BAD)

    def _on_details(self, det):
        err = det.pop("_error", None) if isinstance(det, dict) else None
        self._details = "done"
        if not err:
            for k, v in det.items():
                if v not in (None, "", [], {}):
                    self.m[k] = v

    def _on_suggestions(self, sug):
        if not isinstance(sug, list):
            return
        here = self.m.get("id")
        self._sugg = [s for s in sug if isinstance(s, dict) and s.get("id") != here][:4]
        for s in self._sugg:
            url = s.get("medium_cover_image") or s.get("large_cover_image") or s.get("small_cover_image")
            if url and s.get("id") not in self._raw:
                self._raw[s["id"]] = False                      # requested
                self._spawn(self._work_thumb, s["id"], url)

    def _on_thumb(self, mid, im):
        self._raw[mid] = im if im is not None else False
        if im is not None:
            for slot in self._slots:
                if slot[0] == mid:
                    self._place_thumb(slot)

    # -- page ------------------------------------------------------------------------------
    def _queue_page(self, e=None):
        if self._closed:
            return
        if self._job:
            self.after_cancel(self._job)
        self._job = self.after(90, self._draw_page)

    def _hero_image(self, W, HH):
        key = (W, HH, self._hero_raw is not None, self._poster_raw is not None)
        if self._hero_cache and self._hero_cache[0] == key:
            return self._hero_cache[1]
        base = Image.new("RGB", (W, HH), theme.BLANK_RGB)
        try:
            if self._hero_raw is not None:
                base = moviedialog.cover(self._hero_raw, W, HH, ay=0.2)
            elif self._poster_raw is not None:                  # no backdrop on YTS: a blurred poster instead
                small = moviedialog.cover(self._poster_raw, max(W // 4, 1), max(HH // 4, 1), ay=0.3)
                base = small.filter(ImageFilter.GaussianBlur(6)).resize((W, HH), Image.BILINEAR)
        except Exception:
            pass
        im = Image.composite(Image.new("RGB", (W, HH), theme.PANEL_RGB), base, moviedialog._hero_fade(W, HH))
        self._hero_cache = (key, im)
        return im

    def _draw_page(self):
        self._job = None
        if self._closed:
            return
        cv = self._mc
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 300 or H < 200:
            return
        cv.delete("all")
        self._refs, self._slots, self._btns, self._hits = [], [], {}, []
        self._hover = None
        m, P = self.m, self.PAD
        keep = cv.canvasy(0)
        self._owned = self._is_owned(m)

        # ---- hero -----------------------------------------------------------
        HH = min(int(W * 0.5625), 500)
        hero = ImageTk.PhotoImage(self._hero_image(W, HH))
        self._refs.append(hero)
        cv.create_image(0, 0, anchor="nw", image=hero)
        by = HH - 70                                            # button row
        self._text(P, by - 22, title_of(m).upper(), 30, True, theme.TEXT, width=int(W * 0.7), anchor="sw")

        self._rect_btn("trailer", P, by, 138, 42, "Trailer", self._trailer)
        x = P + 138 + 12
        self._circle_btn("dl", x, by, 42, "See the available files", lambda: self._jump_to("files"), icon="download")
        x += 54
        self._circle_btn("imdb", x, by, 42, "IMDb page", self._imdb, label="IMDb", lab_col=GOLD)
        x += 54
        if m.get("url"):
            self._circle_btn("yts", x, by, 42, "Open on YTS", self._yts, label="YTS", lab_col=YTS_GREEN)
            x += 54
        self._hint_id = self._text(x + 6, by + 21, self._hint, 10, False, theme.DIM, anchor="w")
        if self._owned:
            self._text(W - P, by + 21, "✓ In your library", 10, True, theme.GOOD, anchor="e")

        # ---- description + facts ----------------------------------------------
        y = HH + 14
        lw = int((W - 2 * P) * 0.62)
        rx = P + lw + 36
        rw = W - P - rx

        x = P
        bits = []
        if m.get("year"):
            bits.append(str(m["year"]))
        try:
            rt = int(m.get("runtime") or 0)
        except (TypeError, ValueError):
            rt = 0
        if rt:
            bits.append(f"{rt // 60}h {rt % 60:02d}m" if rt >= 60 else f"{rt}m")
        t = self._text(x, y, "   ".join(bits) or " ", 12, False, theme.DIM)
        x = cv.bbox(t)[2] + 12
        cert = m.get("mpa_rating")
        if cert:
            f9 = tkfont.Font(font=theme.font(9, True))
            cw = f9.measure(cert) + 14
            ph = theme.rr_photo(cw, 20, 3, GLASS, GLASS_LINE)
            self._refs.append(ph)
            cv.create_image(x, y - 1, anchor="nw", image=ph)
            cv.create_text(x + cw // 2, y + 9, text=cert, fill=theme.TEXT, font=theme.font(9, True))
        y += 34
        x = P
        chips = []
        try:
            if float(m.get("rating") or 0) > 0:
                chips.append(("IMDb", f"{float(m['rating']):.1f}", GOLD))
        except (TypeError, ValueError):
            pass
        if m.get("like_count"):
            chips.append(("YTS likes", f"{int(m['like_count']):,}", theme.TEXT2))
        for label, val, col in chips:
            a = self._text(x, y, val, 12, True, col)
            b = self._text(cv.bbox(a)[2] + 6, y + 1, label, 10, False, theme.MUTED)
            x = cv.bbox(b)[2] + 22
        if chips:
            y += 32
        t = self._text(P, y, best_synopsis(m) or ("Loading the description…" if self._details == "loading"
                                                  else "No description available."),
                       12, False, theme.TEXT2, width=lw)
        left_end = cv.bbox(t)[3]

        ry = HH + 14
        rows = []
        cast = [c.get("name", "") for c in (m.get("cast") or []) if isinstance(c, dict) and c.get("name")]
        if cast:
            rows.append(("Cast:", ", ".join(cast[:5]) + (", more" if len(cast) > 5 else "")))
        elif self._details == "loading":
            rows.append(("Cast:", "Loading…"))
        if m.get("genres"):
            rows.append(("Genres:", ", ".join(m["genres"])))
        lang = (m.get("language") or "").strip()
        if lang:
            rows.append(("Language:", LANGS.get(lang.lower(), lang.upper() if len(lang) <= 3 else lang)))
        if m.get("download_count"):
            rows.append(("Downloads:", f"{int(m['download_count']):,}"))
        up = (m.get("date_uploaded") or "")[:10]
        if up:
            rows.append(("Added:", up))
        for label, val in rows:
            a = self._text(rx, ry, label, 10, False, theme.MUTED)
            lw2 = cv.bbox(a)[2] - rx + 6
            b = self._text(rx + lw2, ry, val, 10, True, theme.TEXT2, width=max(80, rw - lw2))
            ry = max(cv.bbox(a)[3], cv.bbox(b)[3]) + 12

        # ---- qualities --------------------------------------------------------------
        y = max(left_end, ry) + 36
        self._sect = [("top", 0), ("files", y)]
        torrents = sorted_torrents(m.get("torrents"))
        a = self._text(P, y, "Qualities", 20, True, theme.TEXT)
        if torrents:
            self._text(cv.bbox(a)[2] + 12, y + 8, f"{len(torrents)} file{'s' if len(torrents) != 1 else ''}",
                       10, False, theme.MUTED)
        y += 40
        cv.create_line(P, y, W - P, y, fill=theme.LINE)
        y += 18
        y = self._draw_files(y, W, torrents)

        # ---- more like this ------------------------------------------------------------
        y_sim = y
        y = self._draw_similar(y, W)
        if y != y_sim:
            self._sect.append(("similar", y_sim))
        self._total = y + 30
        cv.configure(scrollregion=(0, 0, W, max(self._total, H)))
        for slot in self._slots:
            self._place_thumb(slot)

        # sticky close button + rounded corners (follow the scroll)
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
        R, S = self.CR, 4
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

    # -- Qualities: one tile per file --------------------------------------------------------
    def _draw_files(self, y, W, torrents):
        cv, P = self._mc, self.PAD
        title = title_of(self.m)
        if not torrents:
            self._text(P, y, "Loading the available files…" if self._details == "loading"
                       else "YTS lists no files for this film right now.", 11, False, theme.DIM)
            return y + 50
        inner, GAP = W - 2 * P, 12
        cols = 3 if inner >= 760 else 2 if inner >= 440 else 1
        cw = (inner - GAP * (cols - 1)) // cols
        th = self.TILE_H
        tile = theme.rr_photo(cw, th, 12, theme.TILE, theme.BORDER2, 1)
        bw, bh = 88, 32
        use_qb = qbt.configured()                                      # a Download button when qBittorrent is set up
        dw = 104
        mag_n, mag_h = theme.rr_photo(bw, bh, bh // 2, theme.PLAY_BG), theme.rr_photo(bw, bh, bh // 2, theme.PLAY_HOV)
        tor_n = theme.rr_photo(bw, bh, bh // 2, theme.TILE, "#7a7a7a", 1)
        tor_h = theme.rr_photo(bw, bh, bh // 2, "#3d3d3d", "#ffffff", 1)
        dl_n, dl_h = theme.rr_photo(dw, bh, bh // 2, theme.INK), theme.rr_photo(dw, bh, bh // 2, theme.INK_HOV)
        ok_n, ok_h = theme.rr_photo(dw, bh, bh // 2, theme.GOOD), theme.rr_photo(dw, bh, bh // 2, theme.GOOD)
        busy_n = theme.rr_photo(dw, bh, bh // 2, theme.TILE, "#7a7a7a", 1)
        self._refs += [tile, mag_n, mag_h, tor_n, tor_h, dl_n, dl_h, ok_n, ok_h, busy_n]
        for i, t in enumerate(torrents):
            cx = P + (i % cols) * (cw + GAP)
            cy = y + (i // cols) * (th + GAP)
            cv.create_image(cx, cy, anchor="nw", image=tile)
            q = t.get("quality") or "?"
            self._text(cx + 18, cy + 12, q, 20, True, QUALITY_COLOR.get(q, theme.DIM))
            src = (t.get("type") or "").upper()
            if src:
                self._text(cx + cw - 18, cy + 22, src, 9, True, theme.MUTED, anchor="ne")
            self._text(cx + 18, cy + 44, QUALITY_NAME.get(q, ""), 9, False, theme.MUTED)
            det = "  ·  ".join(b for b in (
                t.get("size"), t.get("video_codec"),
                "10-bit" if str(t.get("bit_depth")) == "10" else "",
                f"{t['audio_channels']} audio" if t.get("audio_channels") else "") if b)
            self._text(cx + 18, cy + 64, det, 10, False, theme.TEXT2, width=cw - 36)
            try:
                seeds, peers = int(t.get("seeds") or 0), int(t.get("peers") or 0)
            except (TypeError, ValueError):
                seeds = peers = 0
            sc = theme.GOOD if seeds >= 50 else theme.WARN if seeds >= 10 else "#e5484d"
            a = self._text(cx + 18, cy + 88, f"▲ {seeds:,} seeds", 9, True, sc)
            self._text(cv.bbox(a)[2] + 12, cy + 88, f"▼ {peers:,} peers", 9, False, theme.MUTED)
            by = cy + th - 16 - bh
            mg = magnet_for(t, title)
            x = cx + 18
            room = cw - 36                                              # buttons that don't fit are left out
            if use_qb and mg:
                st = self._dl.get(i)
                label = {"sending": "Sending…", "sent": "Sent ✓", "fail": "Try again"}.get(st, "Download")
                n_, h_ = ((busy_n, busy_n) if st == "sending" else (ok_n, ok_h) if st == "sent" else (dl_n, dl_h))
                fg_ = theme.TEXT if st == "sending" else "#ffffff"
                self._tile_btn(f"dl{i}", x, by, dw, bh, label, lambda i=i, t=t: self._send(i, t), n_, h_, fg_)
                x += dw + 8
                room -= dw + 8
            if mg and room >= bw:
                self._tile_btn(f"mag{i}", x, by, bw, bh, "Magnet", lambda g=mg: webbrowser.open(g),
                               mag_n, mag_h, theme.PLAY_FG)
                x += bw + 8
                room -= bw + 8
            if t.get("url") and room >= bw:
                self._tile_btn(f"tor{i}", x, by, bw, bh, ".torrent", lambda u=t["url"]: webbrowser.open(u),
                               tor_n, tor_h, theme.TEXT)
        rows = -(-len(torrents) // cols)
        y += rows * (th + GAP)
        note_txt = ("Download sends it to qBittorrent; Magnet opens your torrent app; .torrent saves the small file "
                    "instead.  More seeds = a faster, safer download." if use_qb else
                    "Magnet opens your torrent app straight away; .torrent saves the small file "
                    "instead.  More seeds = a faster, safer download.")
        note = self._text(P, y + 2, note_txt, 9, False, theme.MUTED, width=inner)
        bottom = cv.bbox(note)[3]
        if self._dl_msg[0]:
            st = self._text(P, bottom + 10, self._dl_msg[0], 10, True, self._dl_msg[1], width=inner)
            bottom = cv.bbox(st)[3]
        return bottom + 34

    def _tile_btn(self, name, x, y, w, h, text, cmd, norm, hov, fg):
        cv = self._mc
        item = cv.create_image(x, y, anchor="nw", image=norm)
        cv.create_text(x + w // 2, y + h // 2, text=text, fill=fg, font=theme.font(10, True))
        self._btns[name] = dict(item=item, norm=norm, hov=hov, kind="img")
        self._hits.append((x, y, x + w, y + h, "btn", (name, cmd, "")))

    # -- More Like This (YTS suggestions) ---------------------------------------------------
    def _draw_similar(self, y, W):
        sim = self._sugg
        if not sim:
            return y
        P, GAPX = self.PAD, 12
        inner = W - 2 * P
        cols = 4 if inner >= 560 else 3 if inner >= 400 else 2
        self._text(P, y, "More Like This", 20, True, theme.TEXT)
        y += 42
        cw = (inner - GAPX * (cols - 1)) // cols
        ch = int(cw * 1.5)
        ph = theme.rr_photo(cw, ch, 10, theme.TILE)
        pill = theme.rr_photo(92, 22, 11, (20, 20, 20, 225), "#2e9d57")
        self._refs += [ph, pill]
        for n, o in enumerate(sim):
            cx = P + (n % cols) * (cw + GAPX)
            cy = y + (n // cols) * (ch + 62)
            self._mc.create_image(cx, cy, anchor="nw", image=ph)
            own = self._is_owned(o)
            self._slots.append((o.get("id"), cx, cy, cw, ch, own))
            if own:                                              # a small "in library" pill on top of the picture
                self._mc.create_image(cx + cw // 2, cy + ch - 20, image=pill, tags=("owned",))
                self._mc.create_text(cx + cw // 2, cy + ch - 20, text="✓ In library", fill=theme.GOOD,
                                     font=theme.font(9, True), tags=("owned",))
            self._text(cx, cy + ch + 8, title_of(o), 10, True, theme.TEXT2 if not own else theme.MUTED, width=cw)
            sub = "  ·  ".join(b for b in (str(o.get("year") or ""),
                                           (f"★ {float(o['rating']):.1f}" if o.get("rating") else "")) if b)
            self._text(cx, cy + ch + 28, sub, 9, False, theme.MUTED, width=cw)
            self._hits.append((cx, cy, cx + cw, cy + ch + 46, "movie", o))
        rows = -(-len(sim) // cols)
        return y + rows * (ch + 62) + 10

    def _place_thumb(self, slot):
        mid, x, y, cw, ch, own = slot
        raw = self._raw.get(mid)
        if not raw:
            return
        key = (mid, cw, ch, own)
        ph = self._thumbs.get(key)
        if ph is None:
            try:
                out = moviedialog.cover(raw, cw, ch)
                if own:
                    out = greyed(out, theme.PANEL_RGB)
                ph = self._thumbs[key] = ImageTk.PhotoImage(theme.round_corners(out, 10, theme.PANEL))
            except Exception:
                return
        self._mc.create_image(x, y, anchor="nw", image=ph, tags="thumb")
        self._mc.tag_raise("owned")
        self._mc.tag_raise("sticky")

    # -- section bar (Top / Qualities / More Like This) -----------------------------------------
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
        if s is None or self._closed:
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
        if self._pin:
            s.set_active(self._pin)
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
        want = y - 24 if y else 0
        self._pin = key if want > max_y + 2 else None          # short page: keep the clicked section lit
        self._target = min(max(want, 0), max_y)
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _follow_sticky(self):
        cv = self._mc
        want = cv.canvasy(0)
        if want != self._sticky_y:
            cv.move("sticky", 0, want - self._sticky_y)
            self._sticky_y = want

    # -- buttons drawn on the canvas -------------------------------------------------------------
    def _rect_btn(self, name, x, y, w, h, text, cmd):
        """The white primary pill with a play triangle (same as the library dialog's Play)."""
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

    def _circle_btn(self, name, x, y, d, hint, cmd, icon=None, label=None, lab_col=GOLD):
        cv = self._mc
        norm = theme.rr_photo(d, d, d // 2, "#2a2a2a", "#7a7a7a", 2)
        hov = theme.rr_photo(d, d, d // 2, "#3d3d3d", "#ffffff", 2)
        self._refs += [norm, hov]
        item = cv.create_image(x, y, anchor="nw", image=norm)
        if icon:
            ph = ImageTk.PhotoImage(theme._icon_image(icon, "#ffffff", 20))
            self._refs.append(ph)
            cv.create_image(x + d // 2, y + d // 2, image=ph)
        if label:
            cv.create_text(x + d // 2, y + d // 2, text=label, fill=lab_col, font=theme.font(8, True))
        self._btns[name] = dict(item=item, norm=norm, hov=hov, kind="img")
        self._hits.append((x, y, x + d, y + d, "btn", (name, cmd, hint)))

    # -- actions ----------------------------------------------------------------------------------
    def _trailer(self):
        code = self.m.get("yt_trailer_code")
        if code:
            webbrowser.open(f"https://www.youtube.com/watch?v={code}")
        else:
            webbrowser.open("https://www.youtube.com/results?search_query=" + quote(
                f"{title_of(self.m)} {self.m.get('year') or ''} official trailer".strip()))

    def _imdb(self):
        iid = self.m.get("imdb_code")
        if iid:
            webbrowser.open(f"https://www.imdb.com/title/{iid}/")
        else:
            webbrowser.open("https://www.imdb.com/find/?q=" + quote(
                f"{title_of(self.m)} {self.m.get('year') or ''}".strip()))

    def _yts(self):
        if self.m.get("url"):
            webbrowser.open(self.m["url"])

    def _open_other(self, m):
        cb, root = self._on_pick, self.root
        if not cb:
            return
        self.close()
        root.after(30, lambda: cb(m))

    # -- pointer --------------------------------------------------------------------------------------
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
            if b:
                try:
                    cv.itemconfig(b["item"], image=b["hov"] if on else b["norm"])
                except tk.TclError:
                    pass
        try:
            cv.itemconfig(self._hint_id, text=hint if name else "")
        except (tk.TclError, TypeError):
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
        elif kind == "movie":
            self._open_other(arg)

    # -- scrolling (routed here through moviedialog.ACTIVE) ---------------------------------------------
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
        ch = mc.winfo_height()
        max_y = max(0, self._total - ch)
        if max_y <= 0:
            return
        self._jump, self._tau, self._pin = None, None, None   # the user took over from a section jump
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
        if self._closed:
            return
        mc = self._mc
        if self._total <= 0:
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
        mc.yview_moveto((cur + step) / self._total)
        self._follow_sticky()
        if again:
            self._anim_job = self.after(3, self._anim)
        else:
            self._jump = self._tau = None
        self._spy_update()
