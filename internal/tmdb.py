"""
theme.py — the app's look: near-black canvas, soft bordered cards, white pill buttons,
muted grey copy and ONE brand colour.

    BRAND is the single knob: focus rings, switches, progress and links all follow it.
    Ink (white) is the default; set BRAND = "#2563eb" for the blue variant.
"""
import math, time
import tkinter as tk
from tkinter import font as tkfont, ttk

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# ── appearance: mode (dark / black / light) + accent colour, chosen in Settings ───────
# Read once at start-up (Settings offers a restart), so every module can use plain constants.
ACCENTS = {"Red": "#E50914", "Blue": "#2F7CF6", "Green": "#1FB86A", "Purple": "#8B5CF6",
           "Orange": "#F97316", "Pink": "#EC4899"}
MODES = ("dark", "black", "light")

_PALETTES = {
    #            BG         CARD       CARD2      INPUT      BORDER     BORDER2
    "dark":  dict(BG="#141414", CARD="#1f1f1f", CARD2="#2a2a2a", INPUT="#1f1f1f", BORDER="#2e2e2e", BORDER2="#404040",
                  TEXT="#ffffff", TEXT2="#e5e5e5", DIM="#b3b3b3", FAINT="#737373", MUTED="#8c8c8c", SYN="#d2d2d2",
                  PANEL="#181818", TILE="#262626", LINE="#404040", SCROLL="#3a3a3a", SCROLL_HOV="#505050",
                  GOOD="#46d369", WARN="#f5a524",
                  PLAY_BG="#ffffff", PLAY_FG="#141414", PLAY_HOV="#d9d9d9",
                  SEC=("#d4d4d4", "#141414", "#ececec"), DARK=("#2f2f2f", "#ffffff", "#3f3f3f"),
                  DIS=("#1a1a1a", "#242424", "#555555"), MISS=("#1a1a1a", "#404040"), BLANK=(30, 30, 30), LIGHT=False),
    "black": dict(BG="#000000", CARD="#0d0d0d", CARD2="#1a1a1a", INPUT="#0d0d0d", BORDER="#222222", BORDER2="#333333",
                  TEXT="#ffffff", TEXT2="#e5e5e5", DIM="#b3b3b3", FAINT="#737373", MUTED="#8c8c8c", SYN="#d2d2d2",
                  PANEL="#0c0c0c", TILE="#1a1a1a", LINE="#333333", SCROLL="#2e2e2e", SCROLL_HOV="#444444",
                  GOOD="#46d369", WARN="#f5a524",
                  PLAY_BG="#ffffff", PLAY_FG="#141414", PLAY_HOV="#d9d9d9",
                  SEC=("#d4d4d4", "#141414", "#ececec"), DARK=("#232323", "#ffffff", "#333333"),
                  DIS=("#0f0f0f", "#1a1a1a", "#4d4d4d"), MISS=("#0f0f0f", "#333333"), BLANK=(16, 16, 16), LIGHT=False),
    "light": dict(BG="#f4f4f5", CARD="#ffffff", CARD2="#e8e8ea", INPUT="#ffffff", BORDER="#dcdcdf", BORDER2="#c4c4c9",
                  TEXT="#141414", TEXT2="#26262a", DIM="#55555c", FAINT="#85858c", MUTED="#6c6c73", SYN="#3a3a40",
                  PANEL="#ffffff", TILE="#e6e6e9", LINE="#d4d4d8", SCROLL="#c8c8cd", SCROLL_HOV="#aeaeb4",
                  GOOD="#1c9c48", WARN="#c77700",
                  PLAY_BG="#141414", PLAY_FG="#ffffff", PLAY_HOV="#34343a",
                  SEC=("#202024", "#ffffff", "#3a3a40"), DARK=("#e4e4e7", "#141414", "#d6d6da"),
                  DIS=("#ececee", "#e0e0e3", "#aaaab0"), MISS=("#ececee", "#c4c4c9"), BLANK=(226, 226, 228), LIGHT=True),
}


def _hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _lighter(h, k=0.10):
    r, g, b = _hex_rgb(h)
    return "#%02x%02x%02x" % tuple(min(255, int(c + (255 - c) * k)) for c in (r, g, b))


def _read_choice():
    try:
        import config
        c = config.load()                  # (config follows paths.py: the drive's settings if it has them)
        mode = c.get("theme_mode", "dark")
        acc = c.get("theme_accent", "#E50914")
    except Exception:
        mode, acc = "dark", "#E50914"
    if mode not in _PALETTES:
        mode = "dark"
    if not (isinstance(acc, str) and len(acc) == 7 and acc.startswith("#")):
        acc = "#E50914"
    return mode, acc


MODE, BRAND = _read_choice()
_P = _PALETTES[MODE]
globals().update({k: v for k, v in _P.items() if isinstance(v, str)})
LIGHT = _P["LIGHT"]
BG_RGB = _hex_rgb(_P["BG"])
PANEL_RGB = _hex_rgb(_P["PANEL"])
TILE_RGB = _hex_rgb(_P["TILE"])
MISS = _P["MISS"]
BLANK_RGB = _P["BLANK"]
INK = BRAND                                  # primary button colour follows the accent
INK_HOV = _lighter(BRAND, 0.12)
GOLD = "#f5c518"                             # IMDb
RT_RED = "#fa320a"                           # Rotten Tomatoes
BAD = "#e5484d" if LIGHT else "#e50914"

_FAMILY = None


def family():
    global _FAMILY
    if _FAMILY is None:
        have = set(tkfont.families())
        for f in ("Inter", "Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Helvetica Neue",
                  "Roboto", "DejaVu Sans"):
            if f in have:
                _FAMILY = f
                break
        else:
            _FAMILY = "TkDefaultFont"
    return _FAMILY


def font(size=10, bold=False):
    return (family(), size, "bold" if bold else "normal")


MONO = ("Cascadia Mono", 9)


def mono():
    have = set(tkfont.families())
    for f in ("Cascadia Mono", "JetBrains Mono", "Consolas", "Menlo", "DejaVu Sans Mono", "Courier New"):
        if f in have:
            return (f, 9)
    return ("Courier", 9)


# ── rounded-rect images (anti-aliased) ────────────────────────────────
_cache = {}


def rr_photo(w, h, r, fill, outline=None, ow=1):
    """Anti-aliased rounded rectangle as a PhotoImage (transparent corners)."""
    w, h = max(2, int(w)), max(2, int(h))
    key = (w, h, r, fill, outline, ow)
    ph = _cache.get(key)
    if ph is None:
        if len(_cache) > 150:
            _cache.clear()
        S = 4
        big = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        ImageDraw.Draw(big).rounded_rectangle(
            [0, 0, w * S - 1, h * S - 1], radius=min(r, h // 2 if r > h // 2 else r) * S,
            fill=fill, outline=outline, width=ow * S if outline else 0)
        ph = _cache[key] = ImageTk.PhotoImage(big.resize((w, h), Image.LANCZOS))
    return ph


def rrect(cv, x1, y1, x2, y2, r=10, **kw):
    """Rounded rectangle on a Canvas (smooth polygon; no PIL needed)."""
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
           x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


def round_corners(img, r, bg=BG):
    """Bake rounded corners into an RGB PIL image (corners become `bg`)."""
    S = 4
    w, h = img.size
    m = Image.new("L", (w * S, h * S), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w * S - 1, h * S - 1], radius=r * S, fill=255)
    m = m.resize((w, h), Image.LANCZOS)
    out = Image.new("RGB", (w, h), bg)
    out.paste(img, (0, 0), m)
    return out


# ── global setup ──────────────────────────────────────────────────────
def setup(root):
    root.configure(bg=BG)
    f = family()
    root.option_add("*Font", (f, 10))
    root.option_add("*Background", BG)
    root.option_add("*Foreground", TEXT)
    root.option_add("*TCombobox*Listbox.background", CARD2)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", BRAND)
    root.option_add("*TCombobox*Listbox.selectForeground", "white")
    root.option_add("*TCombobox*Listbox.font", (f, 10))
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except tk.TclError:
        pass
    st.configure("TCombobox", fieldbackground=INPUT, background=INPUT, foreground=TEXT,
                 bordercolor=BORDER2, lightcolor=INPUT, darkcolor=INPUT, arrowcolor=DIM,
                 insertcolor=TEXT, padding=(8, 6), arrowsize=14, relief="flat")
    st.map("TCombobox", fieldbackground=[("readonly", INPUT)], foreground=[("readonly", TEXT)],
           bordercolor=[("focus", BRAND)], background=[("active", CARD2)],
           selectbackground=[("readonly", INPUT)], selectforeground=[("readonly", TEXT)])
    st.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
        ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
    st.configure("Vertical.TScrollbar", troughcolor=BG, background=SCROLL, bordercolor=BG,
                 lightcolor=SCROLL, darkcolor=SCROLL, width=10, relief="flat")
    st.map("Vertical.TScrollbar", background=[("active", SCROLL_HOV), ("pressed", SCROLL_HOV)])
    st.configure("Horizontal.TProgressbar", troughcolor=CARD2, background=BRAND,
                 bordercolor=BG, lightcolor=BRAND, darkcolor=BRAND, thickness=6)
    st.configure("TSpinbox", fieldbackground=INPUT, background=INPUT, foreground=TEXT,
                 bordercolor=BORDER2, arrowcolor=DIM, lightcolor=INPUT, darkcolor=INPUT)
    st.configure("TSeparator", background=BORDER)


# ── widgets ───────────────────────────────────────────────────────────
class Pill(tk.Canvas):
    """Rounded pill button.  kind: primary (white) | secondary | ghost | accent (brand)."""
    KINDS = {
        #            fill        outline     text         hover
        "primary":   (INK,       None,       "#ffffff",   INK_HOV),                 # Play (accent)
        "secondary": (_P["SEC"][0], None,    _P["SEC"][1], _P["SEC"][2]),            # Details
        "dark":      (_P["DARK"][0], None,   _P["DARK"][1], _P["DARK"][2]),
        "ghost":     (BG,        BORDER2,    DIM,         CARD),
        "accent":    (INK,       None,       "#ffffff",   INK_HOV),
    }

    def __init__(self, parent, text="", command=None, kind="secondary", height=36,
                 width=None, font_=None, fg=None, state="normal", bg=None, padx=18, **kw):
        self._text, self._command, self._kind = text, command, kind
        self._state, self._fg, self._hover = state, fg, False
        self._hv, self._down, self._job = 0.0, False, None      # eased hover amount, pressed, anim job
        self._font = font_ or font(10, True)
        w = width or (tkfont.Font(font=self._font).measure(text) + 2 * padx)
        super().__init__(parent, width=w, height=height, highlightthickness=0, bd=0,
                         bg=bg or _bg_of(parent), cursor="hand2", **kw)
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._click)
        self.bind("<Destroy>", self._gone, add="+")
        self._draw()

    # -- tk-style option handling (state/text/command are ours, not the Canvas's)
    def configure(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        redraw = False
        for k in ("text", "state", "command", "fg", "kind"):
            if k in kw:
                setattr(self, "_" + k, kw.pop(k)); redraw = True
        if "state" in kw:
            kw.pop("state")
        if kw:
            super().configure(**kw)
        if redraw:
            super().configure(cursor="hand2" if self._state != "disabled" else "arrow")
            self._draw()
    config = configure

    def cget(self, key):
        if key in ("text", "state", "command", "fg", "kind"):
            return getattr(self, "_" + key)
        return super().cget(key)
    __getitem__ = cget

    def __setitem__(self, key, value):
        self.configure(**{key: value})

    def _gone(self, e=None):
        if self._job:
            try: self.after_cancel(self._job)
            except Exception: pass
            self._job = None

    def _set_hover(self, v):
        self._hover = bool(v) and self._state != "disabled"
        if not v:
            self._down = False
        self._glide()

    def _glide(self):
        """Fade the hover colour in/out instead of snapping (a few 16 ms steps)."""
        if self._job:
            return
        def step():
            self._job = None
            goal = 1.0 if self._hover else 0.0
            old = round(self._hv * 6)
            self._hv += (goal - self._hv) * 0.4
            if abs(goal - self._hv) < 0.04:
                self._hv = goal
            if round(self._hv * 6) != old or self._hv == goal:
                self._draw()
            if self._hv != goal:
                self._job = self.after(16, step)
        step()

    def _press(self, e):
        if self._state != "disabled":
            self._down = True
            self._draw()

    def _click(self, e):
        was, self._down = self._down, False
        if was:
            self._draw()
        if self._state == "disabled" or not self._command:
            return
        if 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
            self._command()

    def _draw(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 4 or h < 4:
            w, h = int(self["width"]), int(self["height"])
        self.delete("all")
        fill, outline, tcol, hover = self.KINDS.get(self._kind, self.KINDS["secondary"])
        if self._state == "disabled":
            fill, outline, tcol = _P["DIS"]
        else:
            if self._hv > 0.02:
                fill = _mix(fill, hover, round(self._hv * 6) / 6.0)       # eased towards the hover colour
            if self._down:
                fill = _mix(fill, "#ffffff" if _is_dark(fill) else "#000000", 0.14)
        if self._fg and self._state != "disabled":
            tcol = self._fg
        if HAS_PIL:
            self._ph = rr_photo(w, h, 6, fill, outline)
            self.create_image(0, 0, anchor="nw", image=self._ph)
        else:
            rrect(self, 1, 1, w - 1, h - 1, 5, fill=fill, outline=outline or fill)
        self.create_text(w // 2, h // 2 + (1 if self._down else 0), text=self._text, fill=tcol, font=self._font)


def _is_dark(h):
    r, g, b = _hex_rgb(h)
    return (r * 299 + g * 587 + b * 114) / 1000 < 90


def _bg_of(w):
    try:
        return w.cget("bg")
    except tk.TclError:
        return BG


class Card(tk.Frame):
    """Rounded, hair-line-bordered surface.  Put content in `.body`."""

    def __init__(self, parent, pad=16, radius=18, fill=CARD, border=BORDER, bg=None, **kw):
        bg = bg or _bg_of(parent)
        super().__init__(parent, bg=bg, **kw)
        self._fill, self._border, self._r, self._bgc = fill, border, radius, bg
        self._size = None
        self._bgl = tk.Label(self, bg=bg, bd=0)
        self._bgl.place(x=0, y=0, relwidth=1, relheight=1)
        self.body = tk.Frame(self, bg=fill)
        self.body.pack(fill="both", expand=True, padx=pad, pady=pad)
        self.bind("<Configure>", self._cfg)

    def _cfg(self, e):
        if (e.width, e.height) == self._size or e.width < 8:
            return
        self._size = (e.width, e.height)
        if HAS_PIL:
            self._ph = rr_photo(e.width, e.height, self._r, self._fill, self._border)
            self._bgl.configure(image=self._ph)
        else:
            self._bgl.configure(bg=self._fill)


class PillEntry(tk.Frame):
    """Pill-shaped text field (use .entry for the Entry widget)."""

    def __init__(self, parent, textvariable=None, width=24, show=None, height=38, bg=None, **kw):
        bg = bg or _bg_of(parent)
        super().__init__(parent, bg=bg)
        self._bgc, self._h, self._focus, self._size = bg, height, False, None
        self._bgl = tk.Label(self, bg=bg, bd=0); self._bgl.place(x=0, y=0, relwidth=1, relheight=1)
        self.entry = tk.Entry(self, textvariable=textvariable, width=width, show=show or "",
                              bg=INPUT, fg=TEXT, insertbackground=TEXT, relief="flat", bd=0,
                              highlightthickness=0, font=font(10),
                              selectbackground=BRAND, selectforeground="white", **kw)
        self.entry.pack(padx=16, pady=(height - 20) // 2, fill="x", expand=True)
        self.bind("<Configure>", self._cfg)
        self.entry.bind("<FocusIn>", lambda e: self._ring(True))
        self.entry.bind("<FocusOut>", lambda e: self._ring(False))

    def _ring(self, on):
        self._focus = on
        self._size = None
        self._cfg(type("E", (), {"width": self.winfo_width(), "height": self.winfo_height()})())

    def _cfg(self, e):
        if (e.width, e.height) == self._size or e.width < 8:
            return
        self._size = (e.width, e.height)
        if HAS_PIL:
            self._ph = rr_photo(e.width, e.height, 6, INPUT,
                                BRAND if self._focus else BORDER2)
            self._bgl.configure(image=self._ph)


class Switch(tk.Frame):
    """On/off switch with a label (replaces Checkbutton)."""

    def __init__(self, parent, text, variable, bg=None):
        super().__init__(parent, bg=bg or _bg_of(parent))
        self.var = variable
        self.cv = tk.Canvas(self, width=40, height=22, bg=self["bg"], highlightthickness=0, cursor="hand2")
        self.cv.pack(side="left")
        self.lb = tk.Label(self, text=text, bg=self["bg"], fg=TEXT, font=font(10), cursor="hand2")
        self.lb.pack(side="left", padx=(8, 0))
        for w in (self.cv, self.lb):
            w.bind("<Button-1>", lambda e: self.var.set(not self.var.get()))
        variable.trace_add("write", lambda *_: self._draw())
        self._draw()

    def _draw(self):
        on = bool(self.var.get())
        self.cv.delete("all")
        if HAS_PIL:
            self._ph = rr_photo(40, 22, 11, BRAND if on else BORDER2, None)
            self.cv.create_image(0, 0, anchor="nw", image=self._ph)
        else:
            rrect(self.cv, 1, 1, 39, 21, 10, fill=BRAND if on else BORDER2, outline="")
        x = 29 if on else 11
        self.cv.create_oval(x - 8, 3, x + 8, 19, fill="white", outline="")


class Tabs(tk.Frame):
    """Underline tab bar + page area.  Drop-in for ttk.Notebook (add/select/nametowidget)."""

    def __init__(self, parent, size=11, bg=None, border=True, pad=0, body=None):
        super().__init__(parent, bg=bg or _bg_of(parent))
        self._pages, self._labels, self._cur = [], [], None
        self._size = size
        self._fitting, self._fit_key = False, None
        self.bar = tk.Frame(self, bg=self["bg"]); self.bar.pack(fill="x", padx=pad)
        self.bar.bind("<Configure>", self._fit)
        self._line = tk.Frame(self, bg=BORDER, height=1) if border else None
        if self._line:
            self._line.pack(fill="x")
        if body is None:
            self.body = tk.Frame(self, bg=self["bg"]); self.body.pack(fill="both", expand=True)
        else:
            self.body = body            # pages live somewhere else (e.g. inside a scrolling area)

    def add(self, frame, text=""):
        i = len(self._pages)
        cell = tk.Frame(self.bar, bg=self["bg"]); cell.pack(side="left", padx=(0, 4))
        lb = tk.Label(cell, text=text.strip(), bg=self["bg"], fg=DIM, font=font(self._size, True),
                      padx=14, pady=9, cursor="hand2")
        lb.pack()
        ul = tk.Frame(cell, bg=self["bg"], height=2); ul.pack(fill="x")
        lb.bind("<Button-1>", lambda e, i=i: self.select(i))
        lb.bind("<Enter>", lambda e, i=i: lb.config(fg=TEXT) if self._cur != i else None)
        lb.bind("<Leave>", lambda e, i=i: lb.config(fg=DIM) if self._cur != i else None)
        self._pages.append(frame); self._labels.append((lb, ul))
        if self._cur is None:
            self.select(0)
        self.after_idle(self._fit)

    def _fit(self, _e=None):
        """Too many tabs for the width?  Tighten the padding (14 -> 6 px at the narrowest) so none gets cut off."""
        if self._fitting or not self._labels:
            return
        w = self.bar.winfo_width()
        if w <= 1 or (w, len(self._labels)) == self._fit_key:
            return
        self._fitting = True
        try:
            for px in (14, 12, 10, 8, 6):
                for lb, _ul in self._labels:
                    lb.config(padx=px)
                self.bar.update_idletasks()
                need = sum(lb.master.winfo_reqwidth() for lb, _ul in self._labels) + 4 * (len(self._labels) - 1)
                if need <= w:
                    break
            self._fit_key = (w, len(self._labels))
        finally:
            self._fitting = False

    def select(self, i=None):
        if i is None:
            return str(self._pages[self._cur]) if self._cur is not None else ""
        if isinstance(i, tk.Misc):
            i = self._pages.index(i)
        if i == self._cur:
            return
        self._cur = i
        for n, (lb, ul) in enumerate(self._labels):
            lb.config(fg=TEXT if n == i else DIM)
            ul.config(bg=BRAND if n == i else self["bg"])
        for n, p in enumerate(self._pages):
            if n == i:
                p.pack(in_=self.body, fill="both", expand=True)
            else:
                p.pack_forget()
        self.event_generate("<<NotebookTabChanged>>")


# ── line icons (24 px grid, drawn 4x and downsampled → crisp, 1.5 px stroke) ──
def _icon_image(name, color="#ffffff", size=24, stroke=1.6):
    S = 6
    im = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    k = size * S / 24.0
    P = lambda *pts: [(x * k, y * k) for x, y in pts]
    w = int(stroke * k)

    def line(*pts, close=False):
        pts = P(*pts)
        if close:
            pts = pts + [pts[0]]
        d.line(pts, fill=color, width=w, joint="curve")
        for x, y in pts:                                   # round caps
            d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=color)

    def circle(cx, cy, r, fill=None):
        d.ellipse([(cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k],
                  outline=color, width=w, fill=fill)

    if name == "search":
        circle(10.5, 10.5, 6.6); line((15.4, 15.4), (21, 21))
    elif name == "home":
        line((3, 11.2), (12, 3.4), (21, 11.2)); line((5.5, 9.6), (5.5, 20.6), (18.5, 20.6), (18.5, 9.6))
        line((10, 20.6), (10, 14.4), (14, 14.4), (14, 20.6))
    elif name == "movies":                                  # clapperboard
        line((3.5, 9.4), (20.5, 9.4), (20.5, 20.4), (3.5, 20.4), close=True)
        line((3.6, 9.2), (4.6, 4.6), (20.4, 6.2), (20.4, 9.2))
        line((8.4, 9.2), (9.8, 5.1)); line((13.2, 9.2), (14.6, 5.6)); line((17.8, 9.2), (19.1, 6))
    elif name == "collections":                             # layers
        line((12, 3.5), (21, 8.6), (12, 13.7), (3, 8.6), close=True)
        line((3, 12.6), (12, 17.7), (21, 12.6)); line((3, 16.6), (12, 21.7), (21, 16.6))
    elif name == "organizer":                               # folder
        line((3, 6.6), (9.2, 6.6), (11.2, 9.2), (21, 9.2), (21, 19.6), (3, 19.6), close=True)
    elif name == "settings":                                # sliders
        for y, x in ((6, 8), (12, 16), (18, 10)):
            line((3, y), (21, y)); circle(x, y, 2.4, fill=(0, 0, 0, 0))
    elif name == "mylist":                                  # bookmark
        line((6.5, 3.5), (17.5, 3.5), (17.5, 20.5), (12, 16), (6.5, 20.5), close=True)
    elif name == "up":
        line((12, 19.5), (12, 5)); line((5.5, 11), (12, 4.5), (18.5, 11))
    elif name == "similar":                                 # four tiles
        for ox, oy in ((3.5, 3.5), (13, 3.5), (3.5, 13), (13, 13)):
            line((ox, oy), (ox + 7.5, oy), (ox + 7.5, oy + 7.5), (ox, oy + 7.5), close=True)
    elif name == "download":
        line((12, 4), (12, 15)); line((7, 10.5), (12, 15.5), (17, 10.5))
        line((4.5, 19.5), (19.5, 19.5))
    elif name == "fix":                                     # two opposing arrows: swap this film for another
        line((4, 8), (19, 8)); line((15.5, 4.5), (19.5, 8), (15.5, 11.5))
        line((20, 16), (5, 16)); line((8.5, 12.5), (4.5, 16), (8.5, 19.5))
    elif name == "image":
        line((3.5, 5), (20.5, 5), (20.5, 19), (3.5, 19), close=True)
        line((3.5, 16), (9, 11), (13, 15), (15.5, 12.5), (20.5, 17)); circle(16, 9.4, 1.5)
    elif name == "plus":
        line((12, 4.5), (12, 19.5)); line((4.5, 12), (19.5, 12))
    elif name == "check":
        line((4.5, 12.5), (9.6, 17.5), (19.5, 6.5))
    elif name == "eye":
        line((2.5, 12), (6, 8), (12, 5.8), (18, 8), (21.5, 12), (18, 16), (12, 18.2), (6, 16), (2.5, 12))
        circle(12, 12, 3.2)
    elif name == "trailer":                                 # play inside a frame
        line((3.5, 5.5), (20.5, 5.5), (20.5, 18.5), (3.5, 18.5), close=True)
        d.polygon(P((10, 9), (10, 15), (15, 12)), fill=color)
    elif name == "shuffle":
        line((3, 7), (8, 7), (16, 17), (21, 17)); line((3, 17), (8, 17), (10.6, 13.6))
        line((13.4, 10.4), (16, 7), (21, 7))
        line((18.4, 14.4), (21, 17), (18.4, 19.6)); line((18.4, 4.4), (21, 7), (18.4, 9.6))
    elif name == "browse":                                     # compass / explore
        circle(12, 12, 8.5)
        d.polygon(P((12, 6), (14.2, 9.8), (12, 18), (9.8, 14.2)), fill=color)
        circle(12, 12, 1.4, fill=color)
    return im.resize((size, size), Image.LANCZOS)


class Tip:
    """Tiny hover label for icon-only controls."""
    def __init__(self, widget, text, side="right"):
        self.w, self.text, self.job, self.tw, self.side = widget, text, None, None, side

    def show(self, x, y):
        self.hide()
        self.job = self.w.after(350, lambda: self._pop(x, y))

    def _pop(self, x, y):
        self.tw = tk.Toplevel(self.w)
        self.tw.wm_overrideredirect(True)
        try:
            self.tw.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(self.tw, text=self.text, bg=CARD2, fg=TEXT, font=font(9, True),
                 padx=10, pady=5, bd=0, highlightthickness=1, highlightbackground=BORDER2).pack()
        if self.side == "left":                              # sits to the left of (x, y)
            self.tw.update_idletasks()
            x -= self.tw.winfo_reqwidth()
        self.tw.wm_geometry(f"+{x}+{y}")

    def hide(self):
        if self.job:
            try: self.w.after_cancel(self.job)
            except Exception: pass
            self.job = None
        if self.tw:
            try: self.tw.destroy()
            except Exception: pass
            self.tw = None


def _mix(a, b, t):
    """Colour between hex a (t=0) and hex b (t=1)."""
    ra, rb = _hex_rgb(a), _hex_rgb(b)
    return "#%02x%02x%02x" % tuple(int(round(x + (y - x) * t)) for x, y in zip(ra, rb))


class Rail(tk.Canvas):
    """Left navigation rail: primary icons centred, utility icons pinned to the bottom.
    Everything eases: a soft pill and the accent bar glide (with a hint of spring) from one page to
    the next, icons brighten and swell under the pointer, and dip a little while pressed."""
    WIDTH = 76

    def __init__(self, parent, items, on_select, active=None, bottom=(), *, width=None, height=None,
                 gap=50, isize=24, pill=(50, 44), compact=False, tip_side="right", bg=None):
        """compact=True: a small centred group (used as the movie popup's section bar)."""
        self.WIDTH = width or Rail.WIDTH
        kw = {"height": height} if height else {}
        super().__init__(parent, width=self.WIDTH, bg=bg or BG, highlightthickness=0, bd=0, **kw)
        self._gap, self._isize, self._compact, self._tip_side = gap, isize, compact, tip_side
        self.PILL_W, self.PILL_H = pill
        self._back = self._capsule = None
        self._logo = None                            # optional brand tile at the top (click = Home)
        self.items = items                   # [(key, label)]
        self.bottom = set(bottom)            # keys pinned to the bottom of the rail
        self.on_select = on_select
        self.active = active or items[0][0]
        self._hover = self._press = None
        self._badges = {}                            # key -> small number shown on the icon (e.g. active downloads)
        self._eff_gap = gap
        self._hv = {k: 0.0 for k, _l in items}       # hover amount   0..1 (eased)
        self._pv = {k: 0.0 for k, _l in items}       # pressed amount 0..1 (eased)
        self._av = {k: 1.0 if k == self.active else 0.0 for k, _l in items}   # "is current" 0..1
        self._iy, self._vy = None, 0.0               # indicator centre (px) and its spring velocity
        self._job, self._t = None, 0.0
        self._imgs = {}
        self._tips = {k: Tip(self, label, tip_side) for k, label in items}
        self._dim = MUTED if LIGHT else "#9a9a9a"
        self._act_fill = CARD2
        self._hov_fill = _mix(BG, CARD2, 0.55)
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._set_hover(None))
        self.bind("<ButtonPress-1>", self._down)
        self.bind("<ButtonRelease-1>", self._click)

    # -- state -------------------------------------------------------------
    def set_active(self, key):
        if key == self.active:
            return
        self.active = key
        self._kick()

    def set_logo(self, photo):
        self._logo = photo
        self._draw()

    def set_badge(self, key, n):
        """A small accent bubble with a number on one icon (0 / None hides it)."""
        n = int(n or 0)
        if self._badges.get(key, 0) != n:
            if n:
                self._badges[key] = n
            else:
                self._badges.pop(key, None)
            self._draw()

    def _on_logo(self, y):
        return self._logo is not None and y < 62

    def set_backdrop(self, photo, capsule=None):
        """Picture painted behind everything (the popup's blurred background) + an optional rounded
        capsule (fill, outline) on top of it - the canvas can't be see-through, so we fake it."""
        self._back, self._capsule = photo, capsule
        self._draw()

    def _slots(self):
        gap = self._gap
        if self._compact:
            h = max(self.winfo_height(), 60)
            top = (h - len(self.items) * gap) / 2 + gap / 2
            return {k: int(top + i * gap) for i, (k, _l) in enumerate(self.items)}
        h = max(self.winfo_height(), 300)
        main = [k for k, _l in self.items if k not in self.bottom]
        low = [k for k, _l in self.items if k in self.bottom]
        # The main group is centred, but it must neither run into the logo above nor the pinned icons below:
        # on a short window the icons are packed a little closer instead of overlapping.
        lowest_top = h - 40 - max(len(low) - 1, 0) * gap                     # the highest pinned icon
        room = lowest_top - int(gap * 0.92) - 84                              # from under the logo to just above it
        step = gap
        if len(main) > 1 and (len(main) - 1) * gap > room:
            step = max(34, room / (len(main) - 1))
        self._eff_gap = step
        top = int(h * 0.5 - (len(main) * step) / 2) + 22
        top = max(84, min(top, int(lowest_top - int(gap * 0.92) - (len(main) - 1) * step)))
        out = {k: int(top + i * step) for i, k in enumerate(main)}           # icon centre y
        for i, k in enumerate(reversed(low)):
            out[k] = h - 40 - i * gap
        return out

    # -- animation ---------------------------------------------------------
    def _kick(self):
        if self._job is None:
            self._t = time.perf_counter()
            self._job = self.after(8, self._tick)

    def _tick(self):
        self._job = None
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._t))
        self._t = now
        busy = False

        def ease(cur, target, tau):
            nonlocal busy
            cur += (target - cur) * (1 - math.exp(-dt / tau))
            if abs(target - cur) < 0.012:
                return target
            busy = True
            return cur

        for k in self._hv:
            self._hv[k] = ease(self._hv[k], 1.0 if k == self._hover else 0.0, 0.06)
            self._pv[k] = ease(self._pv[k], 1.0 if k == self._press else 0.0, 0.045)
            self._av[k] = ease(self._av[k], 1.0 if k == self.active else 0.0, 0.10)
        target = self._slots().get(self.active)
        if target is not None:
            if self._iy is None:
                self._iy = float(target)
            w, z = 13.0, 0.80                                   # spring: ~0.4 s, a hair of overshoot
            n = int(dt / 0.004) + 1
            h = dt / n
            for _ in range(n):
                self._vy += (w * w * (target - self._iy) - 2 * z * w * self._vy) * h
                self._iy += self._vy * h
            if abs(target - self._iy) < 0.25 and abs(self._vy) < 4:
                self._iy, self._vy = float(target), 0.0
            else:
                busy = True
        self._draw()
        if busy:
            self._job = self.after(10, self._tick)

    def _icon(self, key, lit, size):
        """Icon in a colour `lit` (0..1) of the way from dim to bright, at `size` px (cached)."""
        lv = int(round(lit * 5))
        k = (key, lv, size)
        ph = self._imgs.get(k)
        if ph is None:
            glyph = getattr(self, "icon_for", {}).get(key, key)
            ph = self._imgs[k] = ImageTk.PhotoImage(_icon_image(glyph, _mix(self._dim, TEXT, lv / 5.0), size=size))
        return ph

    def _draw(self):
        self.delete("all")
        cx = self.WIDTH // 2
        slots = self._slots()
        if self._back is not None:
            self.create_image(0, 0, anchor="nw", image=self._back)
        if self._capsule:
            w, h = self.winfo_width(), self.winfo_height()
            if w > 8 and h > 8:
                self.create_image(0, 0, anchor="nw",
                                  image=rr_photo(w, h, min(w, h) // 2 if self._compact else 12,
                                                 self._capsule[0], self._capsule[1]))
        if self._logo is not None:
            self.create_image(cx, 34, image=self._logo)
        if self.active in slots and (self._job is None or self._iy is None):
            self._iy = float(slots[self.active])                 # at rest (or resized): sit on the slot
        # soft pills: hover under the pointer, "current" one gliding between items
        for key, cy in slots.items():
            hv = self._hv[key] * (1 - self._av[key])
            if hv > 0.03:
                fill = _mix(BG, self._hov_fill, round(hv * 6) / 6.0)
                self.create_image(cx, cy, image=rr_photo(self.PILL_W, self.PILL_H, 12, fill))
        if self.active in slots and self._iy is not None:
            iy = int(round(self._iy))
            self.create_image(cx, iy, image=rr_photo(self.PILL_W, self.PILL_H, 12, self._act_fill))
            self.create_image(cx, iy + self.PILL_H // 2 - 5, image=rr_photo(14 if self._compact else 18, 3, 1, BRAND))
        for key, cy in slots.items():
            lit = max(self._av[key], self._hv[key])
            size = self._isize + round(2 * self._hv[key] - 2 * self._pv[key])
            self.create_image(cx, cy, image=self._icon(key, lit, size))
            n = self._badges.get(key)
            if n:
                txt = str(n) if n < 100 else "99+"
                bw = 16 if len(txt) == 1 else 22 if len(txt) == 2 else 28
                bx, by = cx + 11, cy - 11
                self.create_image(bx, by, image=rr_photo(bw, 16, 8, BRAND, BG, 2))
                self.create_text(bx, by, text=txt, fill="#ffffff", font=font(8, True))

    # -- pointer -----------------------------------------------------------
    def _key_at(self, y):
        slots = self._slots()
        for key, cy in slots.items():
            if abs(y - cy) <= max(14, int(self._eff_gap) // 2 - 3):
                return key
        return None

    def _motion(self, e):
        self._set_hover(self._key_at(e.y))
        if self._on_logo(e.y):
            self.config(cursor="hand2")

    def _set_hover(self, key):
        if key == self._hover:
            return
        for t in self._tips.values():
            t.hide()
        self._hover = key
        if key is None:
            self._press = None
        self.config(cursor="hand2" if key else "")
        self._kick()
        if key:
            cy = self._slots()[key]
            tx = self.winfo_rootx() + (-4 if self._tip_side == "left" else self.WIDTH + 4)
            self._tips[key].show(tx, self.winfo_rooty() + cy - 14)

    def _down(self, e):
        self._press = self._key_at(e.y) or ("home" if self._on_logo(e.y) else None)
        if self._press:
            self._tips[self._press].hide()
        self._kick()

    def _click(self, e):
        pressed, self._press = self._press, None
        self._kick()
        key = self._key_at(e.y) or ("home" if self._on_logo(e.y) else None)
        if key and key == pressed and key in self._tips:
            self._tips[key].hide()
            self.on_select(key)


# ── window chrome / icon / logo helpers ─────────────────────────────────
APP_NAME, APP_AUTHOR, APP_VERSION = "Foyer", "EMod", "1.0"
APP_BLURB = ("Foyer tidies a drive full of movies into neat Title (Year) folders, fetches posters, "
             "backdrops, logos and ratings, and turns the result into a Netflix-style library you can "
             "browse - with My List, collections, suggestions for what to watch next, and one-click "
             "undo for every run.")


def reel_mark(size, color="#ffffff"):
    """The Foyer mark: a five-hole film reel, drawn crisp at any size (transparent background)."""
    S = 8
    n = size * S
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    k = n / 64.0
    d.ellipse([(32 - 23) * k, (32 - 23) * k, (32 + 23) * k, (32 + 23) * k], outline=color, width=int(round(4 * k)))
    for x, y in ((32, 21), (42.5, 28.6), (38.5, 40.9), (25.5, 40.9), (21.5, 28.6)):
        d.ellipse([(x - 3.6) * k, (y - 3.6) * k, (x + 3.6) * k, (y + 3.6) * k], fill=color)
    d.ellipse([(32 - 2.6) * k, (32 - 2.6) * k, (32 + 2.6) * k, (32 + 2.6) * k], fill=color)
    return im.resize((size, size), Image.LANCZOS)


def app_icon(size=64, accent=None):
    """Accent-coloured rounded square with the white reel mark (window, taskbar, about page, logo)."""
    S = 4
    im = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle([0, 0, size * S - 1, size * S - 1], radius=int(size * S * 0.22),
                                         fill=accent or BRAND)
    im = im.resize((size, size), Image.LANCZOS)
    m = int(round(size * 0.84))
    im.alpha_composite(reel_mark(m), ((size - m) // 2, (size - m) // 2))
    return im


def write_icon_files(folder, accent=None, name="foyer"):
    """foyer.ico (16-256 px) and foyer.png in `folder`; returns the .ico path (or None)."""
    from pathlib import Path
    try:
        folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
        big = app_icon(256, accent)
        ico = folder / f"{name}.ico"
        big.save(ico, format="ICO", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
        big.save(folder / f"{name}.png")
        return str(ico)
    except Exception:
        return None


def set_app_identity(root=None):
    """Windows: give the process its own identity so the taskbar shows Foyer's icon and name,
    not python's.  With `root`: also use the accent-coloured .ico for the window + taskbar."""
    import sys
    from pathlib import Path
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("EMod.Foyer.App")
    except Exception:
        pass
    if root is not None and HAS_PIL:
        ico = write_icon_files(Path.home() / ".movie_organizer", None)
        if ico:
            try:
                root.iconbitmap(default=ico)
            except tk.TclError:
                pass


def style_titlebar(root, nudge=True):
    """Windows 10/11: paint the native title bar to match the app (dark / light), keeping drag,
    snap and the min/max/close buttons.  Windows 11 also gets the exact background colour.
    Windows forgets this whenever the window frame is rebuilt (fullscreen on/off, for one), so call it again
    afterwards - with nudge=False, which repaints the frame without touching the window's size or state."""
    import sys
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        from ctypes import wintypes
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        dwm = ctypes.windll.dwmapi

        def put(attr, value):
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), ctypes.c_uint(attr), ctypes.byref(v), 4)

        dark = 0 if LIGHT else 1
        if put(20, dark) != 0:                 # DWMWA_USE_IMMERSIVE_DARK_MODE (older builds: 19)
            put(19, dark)

        def bgr(h):
            r, g, b = _hex_rgb(h)
            return r | (g << 8) | (b << 16)
        put(35, bgr(BG))                       # caption colour   (Windows 11)
        put(36, bgr(TEXT))                     # caption text     (Windows 11)
        put(34, bgr(BG))                       # window border    (Windows 11)
        if nudge:                              # nudge Windows to repaint the frame
            root.update()
            root.geometry(root.geometry())
        else:                                  # SWP_NOMOVE|NOSIZE|NOZORDER|NOACTIVATE|FRAMECHANGED: repaint only
            ctypes.windll.user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)
    except Exception:
        pass


def phys_bbox(x, y, w, h, s):
    """A rectangle given in Tk pixels, as physical screen pixels (s = physical pixels per Tk pixel)."""
    return (round(x * s), round(y * s), round((x + w) * s), round((y + h) * s))


def display_scale():
    """Physical pixels per Tk pixel.  Windows 'scales' an app that doesn't declare itself DPI-aware (Python's
    doesn't): Tk then talks in the smaller, virtual pixels (e.g. 1536 across) while the screen really has 2560.
    1.0 everywhere else, and wherever it can't be told."""
    import sys
    if not sys.platform.startswith("win"):
        return 1.0
    try:
        import ctypes
        u, g = ctypes.windll.user32, ctypes.windll.gdi32
        dc = u.GetDC(0)
        try:
            virt, real = g.GetDeviceCaps(dc, 8), g.GetDeviceCaps(dc, 118)      # HORZRES, DESKTOPHORZRES
        finally:
            u.ReleaseDC(0, dc)
        s = real / virt if virt and real else 1.0
        return s if 1.0 <= s <= 4.0 else 1.0
    except Exception:
        return 1.0


def grab(widget):
    """A picture (PIL RGB) of `widget`'s area exactly as it looks on screen now, at the widget's own size in
    Tk pixels - or None when the screen can't be read.

    PIL's plain ImageGrab is wrong on a scaled Windows display for an app like this one: it copies the
    top-left corner of the screen at Tk's (smaller) numbers, so the 'picture' came out as a magnified piece
    of the window.  Here the rectangle is converted to real pixels first and the grab runs with the thread
    set to per-monitor DPI awareness, so PIL sees real pixels too; the result is shrunk back to Tk's size."""
    if not HAS_PIL:
        return None
    try:
        import sys
        from PIL import ImageGrab
        widget.update_idletasks()
        x, y, w, h = widget.winfo_rootx(), widget.winfo_rooty(), widget.winfo_width(), widget.winfo_height()
        if w < 2 or h < 2:
            return None
        s = display_scale()
        im = None
        if s > 1.0:
            import ctypes
            fn = ctypes.windll.user32.SetThreadDpiAwarenessContext
            fn.restype, fn.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
            old = fn(ctypes.c_void_p(-4))                       # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            try:
                im = ImageGrab.grab(bbox=phys_bbox(x, y, w, h, s), all_screens=True)
            finally:
                if old:
                    fn(ctypes.c_void_p(old))
        if im is None:
            im = ImageGrab.grab(bbox=(x, y, x + w, y + h))
        im = im.convert("RGB")
        return im if im.size == (w, h) else im.resize((w, h), Image.BILINEAR)
    except Exception:
        return None


def keep_titlebar(root):
    """Safety net for style_titlebar: whenever Windows rebuilds the window frame (a new window handle -
    fullscreen on/off, a restore from minimised ...) the styling is put back, so the bar can't turn white."""
    import sys
    if not sys.platform.startswith("win"):
        return
    st = {"hwnd": None, "job": None}

    def handle():
        try:
            import ctypes
            return ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        except Exception:
            return None

    def check():
        st["job"] = None
        h = handle()
        if h and h != st["hwnd"]:
            st["hwnd"] = h
            style_titlebar(root, nudge=False)

    def soon(e=None):
        if e is not None and e.widget is not root:
            return
        if st["job"] is None:
            try:
                st["job"] = root.after(120, check)
            except Exception:
                pass

    for seq in ("<Configure>", "<Map>", "<FocusIn>"):
        root.bind(seq, soon, "+")
    soon()


def logo_for_mode(lg):
    """Light mode: white/very bright clear-logos vanish on a light page, so turn those dark."""
    if not LIGHT:
        return lg
    try:
        px = [(r, g, b) for (r, g, b, a) in lg.resize((48, 48)).getdata() if a > 40]
        if px and sum(0.3 * r + 0.59 * g + 0.11 * b for r, g, b in px) / len(px) > 170:
            alpha = lg.getchannel("A")
            dark = Image.new("RGBA", lg.size, (20, 20, 20, 255))
            dark.putalpha(alpha)
            return dark
    except Exception:
        pass
    return lg
