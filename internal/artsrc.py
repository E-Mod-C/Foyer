"""
artbrowser.py — "Browse all artwork": a large popup that lists EVERY image fanart.tv and TMDB have
for a film, marks the ones you already have in metamedia/, and lets you pick more and download them.

  tabs      Posters / Backdrops (fanart.tv "backgrounds" + "thumbs", TMDB "backdrops") / Logos / Banners / Clear art / Discs
  filters   source (fanart.tv / TMDB) and language
  tiles     click = select, double-click = open full size; tiles with a green "Saved" tag are
            already in your folder (greyed out, not selectable)
  footer    "Download N" saves the selection to metamedia/<category>/<category>N.ext

Opened from the Media section of the movie popup (moviedialog.py).  Data side: artsrc.py.
"""
import io, math, queue, threading, time, webbrowser
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import ttk

import requests
from PIL import Image, ImageEnhance, ImageTk

import artsrc, config, libmeta, moviedialog, theme
from theme import Pill

PANEL = theme.PANEL
LANGS = {"en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
         "pt": "Portuguese", "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "ru": "Russian",
         "nl": "Dutch", "sv": "Swedish", "da": "Danish", "no": "Norwegian", "fi": "Finnish",
         "pl": "Polish", "cs": "Czech", "hu": "Hungarian", "tr": "Turkish", "el": "Greek",
         "he": "Hebrew", "ar": "Arabic", "hi": "Hindi", "th": "Thai", "uk": "Ukrainian",
         "ro": "Romanian", "bg": "Bulgarian", "hr": "Croatian", "sk": "Slovak", "id": "Indonesian",
         "vi": "Vietnamese", "ca": "Catalan", "fa": "Persian", "sr": "Serbian", "lt": "Lithuanian"}
NOLANG = "No text / neutral"

# tile (width, height, how the picture fills it)
TILE = {"posters": (172, 258, "cover"), "backgrounds": (300, 169, "cover"),
        "logos": (260, 110, "fit"), "banners": (420, 78, "cover"),
        "clearart": (260, 130, "fit"), "discs": (190, 190, "fit")}


def lang_name(code):
    return NOLANG if not code else LANGS.get(code, code.upper())


class ArtBrowser(tk.Frame):
    PAD, GAP, CAP = 30, 14, 26
    SPEED, GLIDE_MS = 0.45, 40.0

    def __init__(self, dialog, on_change=None):
        self.dlg = dialog
        self.root = dialog.root
        super().__init__(self.root, bg="#050505")
        self.m, self.info, self.folder = dialog.m, dialog.info, dialog.folder
        self.on_change = on_change
        self._data, self._notes = None, []
        self._byid = {}
        self._index, self._sources = [], {}
        self._saved, self._sel = {}, set()
        self._cat, self._src, self._lang = "posters", "all", "all"
        self._pil, self._ph, self._req = {}, {}, set()
        self._imgs = {}
        self._tiles, self._tile_of = [], {}
        self._todo, self._inflight = [], 0
        self._busy, self._total = False, 0
        self._q = queue.Queue()
        self._ex = ThreadPoolExecutor(max_workers=4)
        self._session = requests.Session()
        self._job = self._anim_job = None
        self._target, self._anim_t = 0.0, 0.0
        self._closed = False

        bg = moviedialog._snapshot(self.root)
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lift()
        self._prev_active = moviedialog.ACTIVE
        moviedialog.ACTIVE = self

        self._bgcv = tk.Canvas(self, bg="#050505", highlightthickness=0)
        self._bgcv.pack(fill="both", expand=True)
        if bg is not None:
            self._bgph = ImageTk.PhotoImage(bg)
            self._bgcv.create_image(0, 0, anchor="nw", image=self._bgph)
        self._bgcv.bind("<Button-1>", lambda e: self.close())

        self._card = tk.Frame(self, bg=PANEL, highlightthickness=0)
        self._build(self._card)
        self._place_card()
        self.bind("<Configure>", lambda e: self._place_card())

        self._esc = self.root.bind("<Escape>", lambda e: self.close() if moviedialog.ACTIVE is self else None, "+")
        self.focus_set()
        self.after(40, self._pump)
        self._boot()

    # ------------------------------------------------------------------ layout
    def _place_card(self):
        w = min(max(self.root.winfo_width() - 48, 600), 1500)
        self._card.place(relx=0.5, rely=0.03, anchor="n", width=w, relheight=0.94)

    def _build(self, card):
        P = self.PAD
        head = tk.Frame(card, bg=PANEL); head.pack(fill="x", padx=P, pady=(22, 0))
        left = tk.Frame(head, bg=PANEL); left.pack(side="left")
        tk.Label(left, text="Artwork", bg=PANEL, fg=theme.TEXT, font=theme.font(20, True)).pack(anchor="w")
        title = self.info.get("title") or self.m["title"]
        year = self.m.get("year") or self.info.get("year") or ""
        self._sub = tk.Label(left, text=f"{title}{f' ({year})' if year else ''}", bg=PANEL,
                             fg=theme.MUTED, font=theme.font(10), anchor="w")
        self._sub.pack(anchor="w")
        Pill(head, "Close", self.close, kind="dark", height=34, width=90).pack(side="right")

        # category tabs
        tabs = tk.Frame(card, bg=PANEL); tabs.pack(fill="x", padx=P, pady=(16, 0))
        self._tabs = {}
        for cat, label in artsrc.CATS:
            cell = tk.Frame(tabs, bg=PANEL); cell.pack(side="left", padx=(0, 4))
            lb = tk.Label(cell, text=label, bg=PANEL, fg=theme.DIM, font=theme.font(10, True),
                          padx=14, pady=8, cursor="hand2")
            lb.pack()
            ul = tk.Frame(cell, bg=PANEL, height=2); ul.pack(fill="x")
            lb.bind("<Button-1>", lambda e, c=cat: self._set_cat(c))
            self._tabs[cat] = (lb, ul, label)
        tk.Frame(card, bg=theme.LINE, height=1).pack(fill="x", padx=P)

        # filters
        flt = tk.Frame(card, bg=PANEL); flt.pack(fill="x", padx=P, pady=(12, 0))
        tk.Label(flt, text="Source", bg=PANEL, fg=theme.MUTED, font=theme.font(9)).pack(side="left", padx=(0, 8))
        self._src_pills = {}
        for key, label in (("all", "Both"), ("fanart", "fanart.tv"), ("tmdb", "TMDB")):
            p = Pill(flt, label, lambda k=key: self._set_src(k), kind="dark", height=30,
                     font_=theme.font(9, True), padx=14)
            p.pack(side="left", padx=(0, 6))
            self._src_pills[key] = p
        tk.Label(flt, text="Language", bg=PANEL, fg=theme.MUTED, font=theme.font(9)).pack(side="left", padx=(18, 8))
        self._lang_var = tk.StringVar(value="All languages")
        self._lang_cb = ttk.Combobox(flt, textvariable=self._lang_var, values=["All languages"],
                                     state="readonly", width=20)
        self._lang_cb.pack(side="left")
        self._lang_cb.bind("<<ComboboxSelected>>", self._lang_changed)
        self._lang_map = {"All languages": "all"}
        self._style_src()

        # footer first (so the grid takes what's left)
        foot = tk.Frame(card, bg=PANEL); foot.pack(side="bottom", fill="x", padx=P, pady=(10, 18))
        tk.Frame(card, bg=theme.LINE, height=1).pack(side="bottom", fill="x", padx=P)
        self._dl_btn = Pill(foot, "Download", self._download, kind="primary", height=38, width=170,
                            state="disabled")
        self._dl_btn.pack(side="right")
        self._clear_btn = Pill(foot, "Clear selection", self._clear_sel, kind="dark", height=38,
                               state="disabled")
        self._clear_btn.pack(side="right", padx=(0, 8))
        self._status = tk.Label(foot, text="Loading artwork from fanart.tv and TMDB ...", bg=PANEL,
                                fg=theme.DIM, font=theme.font(10), anchor="w")
        self._status.pack(side="left", fill="x", expand=True)

        # grid
        box = tk.Frame(card, bg=PANEL); box.pack(fill="both", expand=True, pady=(8, 0))
        self._sb = ttk.Scrollbar(box, orient="vertical", style="Vertical.TScrollbar")
        self._sb.pack(side="right", fill="y")
        self._cv = tk.Canvas(box, bg=PANEL, highlightthickness=0, yscrollcommand=self._sb.set)
        self._cv.pack(side="left", fill="both", expand=True)
        self._sb.configure(command=self._cv.yview)
        self._cv.bind("<Configure>", self._queue_draw)
        self._cv.bind("<Button-1>", self._click)
        self._cv.bind("<Double-Button-1>", self._double)
        self._cv.bind("<Motion>", self._motion)
        self._text(self.PAD, 40, "Loading ...", 12, fill=theme.DIM, tag="loading")

    def _text(self, x, y, text, size=11, bold=False, fill=None, width=None, tag=None, anchor="nw"):
        kw = {"width": width} if width else {}
        return self._cv.create_text(x, y, anchor=anchor, text=text, fill=fill or theme.TEXT,
                                    font=theme.font(size, bold), tags=tag or (), **kw)

    # ------------------------------------------------------------------ data
    def _boot(self):
        cfg = config.load()
        tid = self.info.get("tmdb_id")
        media = "tv" if self.info.get("media") == "tv" else "movie"

        def work():
            try:
                idx = artsrc.local_index(self.folder)
                src = artsrc.load_sources(self.folder)
            except Exception:
                idx, src = [], {}
            if tid:
                res = artsrc.fetch_all(tid, (cfg.get("tmdb_api_key") or "").strip(),
                                       (cfg.get("fanart_api_key") or "").strip(), media, self._session)
            else:
                res = {"items": {c: [] for c, _ in artsrc.CATS},
                       "notes": ["This film has no TMDB id yet - run the Organizer on it first."]}
            self._q.put(("data", res, idx, src))
        threading.Thread(target=work, daemon=True).start()

    def _on_data(self, res, idx, src):
        self._data, self._notes = res["items"], res["notes"]
        self._index, self._sources = idx, src
        for cat, rows in self._data.items():
            for it in rows:
                self._byid[it["id"]] = it
                hit = artsrc.find_saved(it, self.folder, idx, src)        # exact: recorded source URL
                if hit:
                    self._saved[it["id"]] = hit
        n = sum(len(v) for v in self._data.values())
        if n:
            self._cat = next((c for c, _ in artsrc.CATS if self._data[c]), "posters")
        self._refresh_tabs()
        self._refresh_langs()
        self._style_src()
        self._cv.delete("loading")
        self._sub_text()
        self._set_status()
        self._draw(reset=True)

    def _sub_text(self):
        have = artsrc.local_files(self.folder)
        bits = [f"{len(v)} {artsrc.CAT_LABEL[c].lower()}" for c, v in have.items() if v]
        title = self.info.get("title") or self.m["title"]
        year = self.m.get("year") or self.info.get("year") or ""
        self._sub.config(text=f"{title}{f' ({year})' if year else ''}   ·   in your folder: "
                              + (", ".join(bits) if bits else "nothing yet"))

    # ------------------------------------------------------------------ tabs / filters
    def _refresh_tabs(self):
        for cat, (lb, ul, label) in self._tabs.items():
            n = len(self._data[cat]) if self._data else 0
            on = cat == self._cat
            lb.config(text=f"{label}  {n}" if self._data else label,
                      fg=theme.TEXT if on else (theme.DIM if n or not self._data else theme.FAINT))
            ul.config(bg=theme.BRAND if on else PANEL)

    def _set_cat(self, cat):
        if cat == self._cat or self._data is None:
            return
        self._cat = cat
        self._refresh_tabs()
        self._refresh_langs()
        self._draw(reset=True)

    def _set_src(self, key):
        self._src = key
        self._style_src()
        self._draw(reset=True)

    def _style_src(self):
        for k, p in self._src_pills.items():
            p.configure(kind="accent" if k == self._src else "dark")

    def _refresh_langs(self):
        codes = sorted({it["lang"] for it in (self._data or {}).get(self._cat, [])},
                       key=lambda c: (c != "en", c != "", lang_name(c)))
        self._lang_map = {"All languages": "all"}
        for c in codes:
            self._lang_map[lang_name(c)] = c
        self._lang_cb.configure(values=list(self._lang_map))
        if self._lang_var.get() not in self._lang_map:
            self._lang_var.set("All languages")
            self._lang = "all"

    def _lang_changed(self, _e=None):
        self._lang = self._lang_map.get(self._lang_var.get(), "all")
        self._draw(reset=True)

    def _visible(self, src):
        out = []
        for it in (self._data or {}).get(self._cat, []):
            if it["src"] == src and (self._lang == "all" or it["lang"] == self._lang):
                out.append(it)
        return out

    # ------------------------------------------------------------------ drawing
    def _img(self, kind, w, h):
        k = (kind, w, h)
        if k not in self._imgs:
            if kind == "tile":
                self._imgs[k] = theme.rr_photo(w, h, 6, theme.TILE)
            elif kind == "ring":
                self._imgs[k] = theme.rr_photo(w, h, 9, (0, 0, 0, 0), theme.BRAND, 3)
            elif kind == "off":
                self._imgs[k] = theme.rr_photo(w, h, w // 2, (0, 0, 0, 150), "#d0d0d0", 2)
            elif kind == "on":
                self._imgs[k] = theme.rr_photo(w, h, w // 2, theme.BRAND, "#ffffff", 2)
            elif kind == "saved":
                self._imgs[k] = theme.rr_photo(w, h, h // 2, theme.GOOD)
        return self._imgs[k]

    def _queue_draw(self, e=None):
        if self._job:
            self.after_cancel(self._job)
        self._job = self.after(90, lambda: self._draw())

    def _draw(self, reset=False):
        self._job = None
        cv = self._cv
        W, H = cv.winfo_width(), cv.winfo_height()
        if W < 200 or H < 100 or self._data is None:
            return
        keep = 0.0 if reset else cv.canvasy(0)
        cv.delete("all")
        self._tiles, self._tile_of = [], {}
        P, GAP, CAP = self.PAD, self.GAP, self.CAP
        tw, th, _mode = TILE[self._cat]
        cols = max(1, (W - 2 * P + GAP) // (tw + GAP))
        y = 10
        drawn = 0
        for src, label in (("fanart", "fanart.tv"), ("tmdb", "TMDB")):
            if self._src not in ("all", src):
                continue
            rows = self._visible(src)
            total = sum(1 for it in self._data[self._cat] if it["src"] == src)
            if not rows:
                continue
            a = self._text(P, y, label, 13, True)
            self._text(cv.bbox(a)[2] + 10, y + 3, f"{len(rows)} image{'s' if len(rows) != 1 else ''}", 10,
                       fill=theme.MUTED)
            y += 36
            for n, it in enumerate(rows):
                x = P + (n % cols) * (tw + GAP)
                ty = y + (n // cols) * (th + CAP + GAP)
                self._draw_tile(it, x, ty, tw, th)
                drawn += 1
            y += -(-len(rows) // cols) * (th + CAP + GAP) + 14
        if not drawn:
            msg = f"No {artsrc.CAT_LABEL[self._cat].lower()} found" + (
                " with these filters." if any(self._data[self._cat]) else ".")
            self._text(P, 30, msg, 12, fill=theme.DIM)
            if self._notes:
                self._text(P, 62, "\n".join(self._notes), 10, fill=theme.MUTED, width=W - 2 * P)
        elif self._notes:
            self._text(P, y, "\n".join(self._notes), 9, fill=theme.MUTED, width=W - 2 * P)
            y += 24 * len(self._notes)
        self._total = y + 20
        cv.configure(scrollregion=(0, 0, W, max(self._total, H)))
        cv.yview_moveto(keep / max(self._total, 1))
        self._todo = [t for t in self._tiles if t["it"]["id"] not in self._req]

    def _draw_tile(self, it, x, y, tw, th):
        cv = self._cv
        t = {"it": it, "x": x, "y": y, "w": tw, "h": th}
        cv.create_image(x, y, anchor="nw", image=self._img("tile", tw, th))
        t["thumb"] = cv.create_image(x, y, anchor="nw", image=self._ph.get(it["id"]) or "")
        t["ring"] = cv.create_image(x - 3, y - 3, anchor="nw", image=self._img("ring", tw + 6, th + 6),
                                    state="hidden")
        t["badge"] = cv.create_image(x + tw - 36, y + 8, anchor="nw", image=self._img("off", 28, 28))
        t["tick"] = cv.create_text(x + tw - 22, y + 22, text="✓", fill="white", font=theme.font(12, True),
                                   state="hidden")
        t["sv"] = cv.create_image(x + 8, y + th - 32, anchor="nw", image=self._img("saved", 92, 24),
                                  state="hidden")
        t["svt"] = cv.create_text(x + 54, y + th - 20, text="✓ Saved", fill="#0b0b0b",
                                  font=theme.font(9, True), state="hidden")
        if it["src"] == "fanart":
            bits = [lang_name(it["lang"]) if it["lang"] else "no text", f"♥ {it['likes']}" if it["likes"] else ""]
        else:
            bits = [lang_name(it["lang"]) if it["lang"] else "no text",
                    f"{it['w']}×{it['h']}" if it["w"] else "",
                    f"★ {it['score']:.1f}" if it["score"] else ""]
        cv.create_text(x, y + th + 7, anchor="nw", text="  ·  ".join(b for b in bits if b),
                       fill=theme.MUTED, font=theme.font(9), width=tw)
        self._tiles.append(t)
        self._tile_of[it["id"]] = t
        self._style_tile(t)

    def _style_tile(self, t):
        cv, i = self._cv, t["it"]["id"]
        sel, sv = i in self._sel, i in self._saved
        cv.itemconfigure(t["ring"], state="normal" if sel else "hidden")
        cv.itemconfigure(t["badge"], image=self._img("on" if sel else "off", 28, 28),
                         state="hidden" if sv else "normal")
        cv.itemconfigure(t["tick"], state="normal" if sel else "hidden")
        cv.itemconfigure(t["sv"], state="normal" if sv else "hidden")
        cv.itemconfigure(t["svt"], state="normal" if sv else "hidden")
        ph = self._ph.get(i)
        if ph:
            cv.itemconfigure(t["thumb"], image=ph)

    def _photo(self, i):
        pil = self._pil.get(i)
        if not pil:
            return None
        if i in self._saved:
            pil = ImageEnhance.Brightness(pil).enhance(0.45)
        return ImageTk.PhotoImage(pil)

    # ------------------------------------------------------------------ thumbnails (loaded lazily)
    def _fetch(self, url):
        r = self._session.get(url, timeout=15)
        r.raise_for_status()
        return r.content

    def _thumb_job(self, it):
        tw, th, mode = TILE[it["cat"]]
        out, saved = None, None
        try:
            try:
                raw = self._fetch(it["preview"])
            except Exception:
                raw = self._fetch(it["url"])
            im = Image.open(io.BytesIO(raw))
            try: im.draft("RGB", (tw * 2, th * 2))
            except Exception: pass
            im.load()
            saved = artsrc.find_saved(it, self.folder, self._index, self._sources, im)
            if mode == "fit":
                rg = im.convert("RGBA")
                rg = moviedialog.fit(rg, tw - 30, th - 24)
                tile = Image.new("RGB", (tw, th), theme.TILE_RGB)
                tile.paste(rg, ((tw - rg.width) // 2, (th - rg.height) // 2), rg)
                out = tile
            else:
                out = moviedialog.cover(im.convert("RGB"), tw, th)
            out = theme.round_corners(out, 6, PANEL)
        except Exception:
            out = None
        self._q.put(("thumb", it["id"], out, saved))

    def _feed(self):
        """Keep four downloads of previews going: what's on screen first, then the rest of the tab."""
        if self._inflight >= 4 or not self._todo:
            return
        cv = self._cv
        top = cv.canvasy(0) - 250
        bot = top + cv.winfo_height() + 500
        while self._inflight < 4 and self._todo:
            pick = next((t for t in self._todo if top <= t["y"] <= bot), self._todo[0])
            self._todo.remove(pick)
            i = pick["it"]["id"]
            if i in self._req:
                continue
            self._req.add(i)
            self._inflight += 1
            try:
                self._ex.submit(self._thumb_job, pick["it"])
            except RuntimeError:
                return

    # ------------------------------------------------------------------ selection
    def _tile_at(self, e):
        x, y = self._cv.canvasx(e.x), self._cv.canvasy(e.y)
        for t in self._tiles:
            if t["x"] <= x <= t["x"] + t["w"] and t["y"] <= y <= t["y"] + t["h"] + 22:
                return t
        return None

    def _motion(self, e):
        self._cv.config(cursor="hand2" if self._tile_at(e) else "")

    def _click(self, e):
        t = self._tile_at(e)
        if not t:
            return
        i = t["it"]["id"]
        if i in self._saved:
            self._set_status(f"Already saved as {self._saved[i].name}  -  double-click to open it", theme.GOOD)
            return
        if i in self._sel:
            self._sel.discard(i)
        else:
            self._sel.add(i)
        self._style_tile(t)
        self._set_status()

    def _double(self, e):
        t = self._tile_at(e)
        if not t:
            return
        i = t["it"]["id"]
        if i in self._saved:
            moviedialog.open_path(self._saved[i])
            return
        if i in self._sel:                      # the first click of the double-click selected it: undo that
            self._sel.discard(i)
            self._style_tile(t)
            self._set_status()
        webbrowser.open(t["it"]["url"])

    def _clear_sel(self):
        self._sel.clear()
        for t in self._tiles:
            self._style_tile(t)
        self._set_status()

    def _set_status(self, text=None, color=None):
        n = len(self._sel)
        self._dl_btn.configure(text=f"Download {n}" if n else "Download",
                               state="normal" if n and not self._busy else "disabled")
        self._clear_btn.configure(state="normal" if n and not self._busy else "disabled")
        if text is None:
            if self._data is None:
                text, color = "Loading artwork from fanart.tv and TMDB ...", theme.DIM
            elif n:
                text, color = f"{n} selected", theme.TEXT
            else:
                text, color = ("Click to select  ·  double-click opens full size  ·  "
                               "green “Saved” tiles are already in your folder"), theme.DIM
        self._status.config(text=text, fg=color or theme.DIM)

    # ------------------------------------------------------------------ downloading
    def _download(self):
        if self._busy or not self._sel:
            return
        items = [t["it"] for t in self._tiles if t["it"]["id"] in self._sel]
        items += [self._byid[i] for i in self._sel if i in self._byid and self._byid[i] not in items]
        self._busy = True
        self._set_status(f"Downloading 0 of {len(items)} ...", theme.TEXT)

        def work():
            ok = same = bad = 0
            for n, it in enumerate(items, 1):
                st, p = artsrc.download(it, self.folder, self._session)
                entry = None
                if p is not None:
                    try:
                        with Image.open(p) as im:
                            entry = (it["cat"], p, artsrc.dhash(im))
                    except Exception:
                        pass
                ok += st == "saved"; same += st == "exists"; bad += st == "failed"
                self._q.put(("dl", it["id"], st, p, entry, n, len(items)))
            try:
                libmeta.ensure_thumbs(self.folder)
            except Exception:
                pass
            self._q.put(("dl_done", ok, same, bad))
        threading.Thread(target=work, daemon=True).start()

    def _on_dl(self, i, st, p, entry, n, total):
        if p is not None:
            self._saved[i] = p
            self._sel.discard(i)
            if entry:
                self._index.append(entry)
            ph = self._photo(i)
            if ph:
                self._ph[i] = ph
            t = self._tile_of.get(i)
            if t:
                self._style_tile(t)
        self._set_status(f"Downloading {n} of {total} ...", theme.TEXT)

    def _on_dl_done(self, ok, same, bad):
        self._busy = False
        self._sources = artsrc.load_sources(self.folder)
        parts = []
        if ok:   parts.append(f"saved {ok} new image{'s' if ok != 1 else ''}")
        if same: parts.append(f"{same} you already had")
        if bad:  parts.append(f"{bad} failed (still selected - try again)")
        self._set_status("Done: " + ", ".join(parts) + "." if parts else "Nothing was downloaded.",
                         theme.GOOD if ok and not bad else (theme.WARN if bad else theme.DIM))
        self._sub_text()
        if self.on_change:
            try: self.on_change()
            except Exception: pass

    # ------------------------------------------------------------------ queue pump
    def _pump(self):
        if self._closed:
            return
        try:
            for _ in range(8):
                msg = self._q.get_nowait()
                kind = msg[0]
                if kind == "data":
                    self._on_data(*msg[1:])
                elif kind == "thumb":
                    _k, i, im, saved = msg
                    self._inflight = max(0, self._inflight - 1)
                    self._pil[i] = im if im is not None else False
                    if saved and i not in self._saved:
                        self._saved[i] = saved
                        self._sel.discard(i)
                    ph = self._photo(i)
                    if ph:
                        self._ph[i] = ph
                    t = self._tile_of.get(i)
                    if t:
                        self._style_tile(t)
                elif kind == "dl":
                    self._on_dl(*msg[1:])
                elif kind == "dl_done":
                    self._on_dl_done(*msg[1:])
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            self._feed()
            self.after(40, self._pump)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ scrolling (same glide as the movie popup)
    def _pointer_ok(self):
        return True

    def on_wheel(self, e):
        num = getattr(e, "num", None)
        d = -90 if num == 4 else 90 if num == 5 else -(getattr(e, "delta", 0) or 0)
        self._scroll_by(d * self.SPEED)
        return "break"

    def on_touchpad(self, e):
        try:
            _dx, dy = self.tk.call("tk::PreciseScrollDeltas", e.delta)
            self._scroll_by(-float(dy) * self.SPEED)
        except Exception:
            pass
        return "break"

    def _scroll_by(self, dy):
        cv = self._cv
        ch = cv.winfo_height()
        max_y = max(0, self._total - ch)
        if max_y <= 0:
            return
        P = 24.0
        if abs(dy) > P:
            dy = math.copysign(P + (abs(dy) - P) ** 0.8, dy)
        cur = cv.canvasy(0)
        base = self._target if self._anim_job else cur
        self._target = min(max(base + dy, cur - 2 * ch, 0), min(cur + 2 * ch, max_y))
        if not self._anim_job:
            self._anim_t = time.perf_counter()
            self._anim_job = self.after(1, self._anim)

    def _anim(self):
        self._anim_job = None
        if self._closed or self._total <= 0:
            return
        now = time.perf_counter()
        dt = min(now - self._anim_t, 0.05)
        self._anim_t = now
        cur = self._cv.canvasy(0)
        diff = self._target - cur
        if abs(diff) < 0.6:
            step, again = diff, False
        else:
            step = math.copysign(max(abs(diff) * (1 - math.exp(-dt / (self.GLIDE_MS / 1000.0))), 0.8), diff)
            again = True
        self._cv.yview_moveto((cur + step) / self._total)
        if again:
            self._anim_job = self.after(3, self._anim)

    # ------------------------------------------------------------------ close
    def close(self):
        if self._closed:
            return
        self._closed = True
        moviedialog.ACTIVE = self._prev_active
        for j in (self._job, self._anim_job):
            if j:
                try: self.after_cancel(j)
                except Exception: pass
        try: self.root.unbind("<Escape>", self._esc)
        except Exception: pass
        try: self._ex.shutdown(wait=False, cancel_futures=True)
        except Exception: pass
        self.destroy()
