"""
healthui.py — the screens for keeping a drive safe:

    Guard         runs the checks in the background and tells the windows what it found
    Banner        the big red strip across the whole app while a movie is MISSING (or a file damaged)
    HealthDialog  the report: what's missing / damaged, Forget / Accept, Deep verify
    SpaceDialog   free space, the biggest files, duplicates and what removing them would save
    FixDialog     "Fix matches": works through what the last run couldn't decide, and teaches Foyer
"""
import io
import queue
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import messagebox, ttk

import requests

import corrections
import integrity
import media_info
import moviedialog
import theme
import tmdb as tmdb_api
from theme import Pill, PillEntry, Switch, Tabs

try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

ALARM = "#d4202a"                  # always this red: it must not be mistaken for the accent colour
ALARM_DK = "#a8141d"


# ------------------------------------------------------------------ worker threads -> UI thread
# Tk is not thread-safe, so background work never touches it: it posts a function here and the UI
# thread runs it a moment later (same idea as the library grid's queues).
_Q = queue.Queue()
_pump_on = []


def post(fn):
    _Q.put(fn)


def _start_pump(app):
    if _pump_on:
        return
    _pump_on.append(1)

    def tick():
        try:
            while True:
                fn = _Q.get_nowait()
                try:
                    fn()
                except tk.TclError:
                    pass
                except Exception:
                    traceback.print_exc()
        except queue.Empty:
            pass
        try:
            app.after(100, tick)
        except tk.TclError:
            pass
    app.after(100, tick)


# ------------------------------------------------------------------ small helpers
def ago(stamp):
    """'2026-12-09 10:35' -> '3 min ago' / 'never'."""
    try:
        t = time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M"))
    except (TypeError, ValueError):
        return "never"
    s = max(0, time.time() - t)
    if s < 90:
        return "just now"
    for lim, div, unit in ((3600, 60, "min"), (86400, 3600, "hour"), (86400 * 60, 86400, "day")):
        if s < lim:
            n = int(s // div)
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    n = int(s // (86400 * 30))
    return f"{n} months ago"


def plural(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


def hms(sec):
    sec = int(max(0, sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}h {m:02d}m" if h else (f"{m}m {s:02d}s" if m else f"{s}s")


class Scroll(tk.Frame):
    """A vertically scrolling area.  Put content in .body; call .attach() after (re)filling it so the
    mouse wheel works over every child."""

    def __init__(self, parent, bg=None):
        super().__init__(parent, bg=bg or theme.BG)
        self.cv = tk.Canvas(self, bg=self["bg"], highlightthickness=0, bd=0)
        self.sb = ttk.Scrollbar(self, orient="vertical", command=self.cv.yview)
        self.cv.configure(yscrollcommand=self.sb.set)
        self.sb.pack(side="right", fill="y")
        self.cv.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.cv, bg=self["bg"])
        self._win = self.cv.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", lambda e: self.cv.configure(scrollregion=self.cv.bbox("all")))
        self.cv.bind("<Configure>", lambda e: self.cv.itemconfigure(self._win, width=e.width))
        self._tag = "FoyerScroll%x" % id(self)
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind_class(self._tag, seq, self._wheel)
        self.attach(self.cv)

    def _wheel(self, e):
        num = getattr(e, "num", None)
        step = -1 if num == 4 else 1 if num == 5 else (-1 if e.delta > 0 else 1)
        first, last = self.cv.yview()
        if (step < 0 and first <= 0) or (step > 0 and last >= 1):
            return "break"
        self.cv.yview_scroll(step * 2, "units")
        return "break"

    def attach(self, w=None):
        w = w or self.body
        try:
            if self._tag not in w.bindtags():
                w.bindtags((self._tag,) + w.bindtags())
            for c in w.winfo_children():
                self.attach(c)
        except tk.TclError:
            pass

    def clear(self):
        for c in self.body.winfo_children():
            c.destroy()
        self.cv.yview_moveto(0)


def usage_bar(parent, parts, height=14, bg=None, track=None):
    """Rounded bar.  parts = [(fraction, colour)] drawn from the left, biggest first."""
    bg = bg or theme._bg_of(parent)
    cv = tk.Canvas(parent, height=height, bg=bg, highlightthickness=0, bd=0)
    keep, state = [], {"parts": list(parts)}

    def draw(_e=None):
        w = cv.winfo_width()
        if w < 8:
            return
        cv.delete("all")
        keep.clear()
        layers = [(1.0, track or theme.BORDER2)] + state["parts"]
        for frac, col in layers:
            px = max(height if frac > 0 else 0, int(w * min(1.0, max(0.0, frac))))
            if px <= 0:
                continue
            if HAS_PIL:
                ph = theme.rr_photo(px, height, height // 2, col)
                keep.append(ph)
                cv.create_image(0, 0, anchor="nw", image=ph)
            else:
                cv.create_rectangle(0, 0, px, height, fill=col, outline="")
    cv.bind("<Configure>", draw)
    cv.set = lambda p: (state.update(parts=list(p)), draw())
    return cv


# ================================================================== #
#  Guard: the background worker + shared state                         #
# ================================================================== #
class Guard:
    def __init__(self, app, root_fn):
        self.app, self.root_fn = app, root_fn
        self.report = None              # integrity.Report from the last check
        self.busy = None                # None | "check" | "deep"
        self.deep_stop = threading.Event()
        self.deep_info, self.deep_result = {}, None
        self.listeners = []             # called (UI thread) whenever the report changes
        self.progress_listeners = []    # called ~3x a second while a deep verify runs
        self.banner = None
        self.dialog = None
        self._seen = ""                 # problems the user has already been shown
        self.checked_root = ""
        _start_pump(app)

    # -- facts ---------------------------------------------------------------------------
    def root(self):
        r = (self.root_fn() or "").strip()
        return r if r and Path(r).is_dir() else ""

    def problems(self):
        return self.report.problems if self.report else 0

    def notify(self):
        for fn in list(self.listeners):
            try:
                fn()
            except tk.TclError:
                self.listeners.remove(fn)
        if self.banner:
            self.banner.sync()

    # -- quick check ---------------------------------------------------------------------
    def reset(self):
        """The movie folder changed: what we knew belongs to another folder."""
        self.report, self._seen, self.deep_result = None, "", None
        self.notify()

    def check(self, popup=True):
        root = self.root()
        if not root or self.busy:
            return False
        self.busy = "check"
        self.notify()

        def work():
            try:
                rep = integrity.check(root)
            except Exception:                                   # never let a check break the app
                rep = None
            post(lambda: self._checked(root, rep, popup))
        threading.Thread(target=work, daemon=True).start()
        return True

    def _checked(self, root, rep, popup):
        self.busy = None
        if root != self.root():                                 # folder changed while we looked
            self.notify()
            return
        self.report, self.checked_root = rep, root
        self.notify()
        if rep and rep.problems and rep.signature() != self._seen and popup:
            self._seen = rep.signature()
            self.show()

    def show(self, tab=None):
        if self.dialog is not None:
            try:
                self.dialog.lift()
                return self.dialog
            except tk.TclError:
                self.dialog = None
        self.dialog = HealthDialog(self.app, self)
        return self.dialog

    # -- what the user can do about it -----------------------------------------------------
    def forget(self, films=None, rels=None):
        integrity.forget(self.root(), films=films, rels=rels)
        self.check(popup=False)

    def accept(self, rel):
        integrity.accept(self.root(), rel)
        self.check(popup=False)

    # -- deep verify ----------------------------------------------------------------------
    def deep(self):
        root = self.root()
        if not root or self.busy:
            return False
        self.busy, self.deep_result, self.deep_info = "deep", None, {}
        self.deep_stop.clear()
        self.notify()

        def prog(i, n, db, tb, name, speed):
            self.deep_info = {"i": i, "n": n, "done": db, "total": tb, "name": name,
                              "speed": speed, "t": time.time()}

        def work():
            try:
                res = integrity.deep_verify(root, self.deep_stop, progress=prog)
            except Exception as ex:
                res = {"error": str(ex)}
            post(lambda: self._deep_done(res))
        threading.Thread(target=work, daemon=True).start()
        self._poll()
        return True

    def stop_deep(self):
        self.deep_stop.set()

    def _poll(self):
        if self.busy != "deep":
            return
        for fn in list(self.progress_listeners):
            try:
                fn()
            except tk.TclError:
                self.progress_listeners.remove(fn)
        self.app.after(350, self._poll)

    def _deep_done(self, res):
        self.busy, self.deep_result = None, res
        self.check(popup=False)
        for fn in list(self.progress_listeners):
            try:
                fn()
            except tk.TclError:
                pass
        if res.get("corrupt") or res.get("unreadable"):
            self.show()


# ================================================================== #
#  Banner: the BIG red warning                                         #
# ================================================================== #
class Banner(tk.Frame):
    def __init__(self, app, guard, before):
        super().__init__(app, bg=ALARM)
        self.app, self.g, self.before, self._shown = app, guard, before, False
        guard.banner = self
        self._pulse = 0
        inner = tk.Frame(self, bg=ALARM)
        inner.pack(fill="x", padx=22, pady=11)
        self._lbl = tk.Label(inner, text="", bg=ALARM, fg="#ffffff", font=theme.font(14, True), anchor="w")
        self._lbl.pack(side="left")
        self._sub = tk.Label(inner, text="", bg=ALARM, fg="#ffd9db", font=theme.font(10), anchor="w")
        self._sub.pack(side="left", padx=(14, 0))
        Pill(inner, "Review", lambda: guard.show(), kind="secondary", height=34, width=96,
             bg=ALARM).pack(side="right")
        Pill(inner, "Check again", lambda: guard.check(popup=False), kind="dark", height=34, width=120,
             bg=ALARM).pack(side="right", padx=(0, 10))
        for w in (self, inner, self._lbl, self._sub):
            w.bind("<Button-1>", lambda e: guard.show())

    def sync(self):
        rep = self.g.report
        n_m = len(rep.missing) if rep else 0
        n_d = len(rep.damaged) if rep else 0
        if not (n_m or n_d):
            if self._shown:
                self.pack_forget()
                self._shown = False
            return
        if rep.drive_mismatch:
            head = f"⚠  {n_m} of {rep.total + n_m} movies are gone — is this the right drive?"
        elif n_m and n_d:
            head = f"⚠  {plural(n_m, 'movie')} MISSING  ·  {plural(n_d, 'file')} DAMAGED"
        elif n_m:
            head = f"⚠  {plural(n_m, 'movie')} MISSING from this drive"
        else:
            head = f"⚠  {plural(n_d, 'file')} on this drive may be DAMAGED"
        names = [m["film"] for m in rep.missing[:3]] or [d["film"] for d in rep.damaged[:3]]
        more = (n_m or n_d) - len(names)
        self._lbl.config(text=head)
        self._sub.config(text=", ".join(names) + (f" and {more} more" if more > 0 else ""))
        if not self._shown:
            self.pack(side="top", fill="x", before=self.before)
            self._shown = True


# ================================================================== #
#  Library check report                                                #
# ================================================================== #
class HealthDialog(tk.Toplevel):
    def __init__(self, app, guard):
        super().__init__(app)
        self.app, self.g = app, guard
        self.title("Library check")
        self.configure(bg=theme.BG)
        self.geometry("800x720")
        self.minsize(660, 520)
        self.transient(app)
        self.head = tk.Frame(self, bg=theme.BG)
        self.head.pack(fill="x", padx=26, pady=(22, 6))
        self.scroll = Scroll(self)
        self.scroll.pack(fill="both", expand=True, padx=(18, 8))
        foot = tk.Frame(self, bg=theme.BG)
        foot.pack(fill="x", padx=26, pady=14)
        self.btn_check = Pill(foot, "Check again", lambda: self.g.check(popup=False), kind="dark", width=130)
        self.btn_check.pack(side="left")
        Pill(foot, "Close", self._close, kind="primary", width=100).pack(side="right")
        self._pw = {}
        guard.listeners.append(self._render)
        guard.progress_listeners.append(self._tick)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._render()
        self.after(60, lambda: theme.style_titlebar(self))

    def _close(self):
        for lst, fn in ((self.g.listeners, self._render), (self.g.progress_listeners, self._tick)):
            if fn in lst:
                lst.remove(fn)
        self.g.dialog = None
        self.destroy()

    # -- pieces ---------------------------------------------------------------------------
    def _row(self, parent, title, sub="", buttons=(), stripe=ALARM):
        f = tk.Frame(parent, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
        f.pack(fill="x", pady=(0, 8))
        tk.Frame(f, bg=stripe, width=5).pack(side="left", fill="y")
        txt = tk.Frame(f, bg=theme.CARD)
        txt.pack(side="left", fill="x", expand=True, padx=14, pady=10)
        tk.Label(txt, text=title, bg=theme.CARD, fg=theme.TEXT, font=theme.font(11, True), anchor="w",
                 justify="left", wraplength=470).pack(fill="x")
        if sub:
            tk.Label(txt, text=sub, bg=theme.CARD, fg=theme.DIM, font=theme.font(9), anchor="w",
                     justify="left", wraplength=470).pack(fill="x", pady=(2, 0))
        bf = tk.Frame(f, bg=theme.CARD)
        bf.pack(side="right", padx=12)
        for text, fn, kind in buttons:
            Pill(bf, text, fn, kind=kind, height=32, bg=theme.CARD).pack(side="left", padx=(6, 0))
        return f

    def _section(self, text, colour=None):
        tk.Label(self.scroll.body, text=text, bg=theme.BG, fg=colour or theme.DIM, font=theme.font(10, True),
                 anchor="w").pack(fill="x", pady=(14, 6), padx=(8, 0))

    # -- the whole report ------------------------------------------------------------------
    def _render(self):
        if not self.winfo_exists():
            return
        for c in self.head.winfo_children():
            c.destroy()
        self.scroll.clear()
        self._pw = {}
        rep, g = self.g.report, self.g
        busy = g.busy
        self.btn_check.configure(state="disabled" if busy else "normal")
        body = self.scroll.body
        root = g.root()

        if rep is None:
            tk.Label(self.head, text="Checking the drive …" if busy == "check" else "Library check",
                     bg=theme.BG, fg=theme.TEXT, font=theme.font(22, True), anchor="w").pack(fill="x")
            tk.Label(self.head, text="Compares what is on the drive with what Foyer saw last time.",
                     bg=theme.BG, fg=theme.DIM, font=theme.font(10), anchor="w").pack(fill="x")
        elif rep.offline:
            tk.Label(self.head, text="Drive not available", bg=theme.BG, fg=ALARM, font=theme.font(24, True),
                     anchor="w").pack(fill="x")
            tk.Label(self.head, text="The movie folder can't be read — is the drive plugged in?",
                     bg=theme.BG, fg=theme.DIM, font=theme.font(10), anchor="w").pack(fill="x")
        elif rep.problems:
            parts = []
            if rep.missing:
                parts.append(f"{plural(len(rep.missing), 'movie')} MISSING")
            if rep.damaged:
                parts.append(f"{plural(len(rep.damaged), 'file')} DAMAGED")
            tk.Label(self.head, text="⚠  " + "  ·  ".join(parts), bg=theme.BG, fg=ALARM,
                     font=theme.font(26, True), anchor="w").pack(fill="x")
            tk.Label(self.head, text="Nothing has been changed. Foyer only tells you what it found.",
                     bg=theme.BG, fg=theme.DIM, font=theme.font(10), anchor="w").pack(fill="x")
        else:
            st = integrity.status(root) if root else {"files": 0, "hashed": 0, "bytes": 0, "deep": ""}
            tk.Label(self.head, text="✓  Everything is where it should be", bg=theme.BG, fg=theme.GOOD,
                     font=theme.font(22, True), anchor="w").pack(fill="x")
            tk.Label(self.head, text=(f"{plural(st['files'], 'video file')} · {integrity.human(st['bytes'])} are "
                                      f"being watched. " + ("First look at this drive: a baseline was saved."
                                                            if rep.baseline else "")),
                     bg=theme.BG, fg=theme.DIM, font=theme.font(10), anchor="w").pack(fill="x")

        if rep and rep.drive_mismatch:
            f = tk.Frame(body, bg=theme.CARD, highlightbackground=ALARM, highlightthickness=2)
            f.pack(fill="x", pady=(8, 4))
            tk.Label(f, text="This looks like a different drive, or the movie folder moved.\n"
                             "Most of the films Foyer remembers are not here. Check the movie folder before "
                             "you forget anything.", bg=theme.CARD, fg=theme.TEXT, font=theme.font(10, True),
                     justify="left", anchor="w", wraplength=640).pack(fill="x", padx=14, pady=12)

        if rep and rep.missing:
            self._section("MISSING", ALARM)
            for m in rep.missing[:150]:
                n = len(m["files"])
                sub = ("The whole film is gone" if m["whole"] else f"{plural(n, 'file')} gone — the rest is still there")
                sub += f"  ·  {integrity.human(m['size'])}"
                if n <= 3 and not m["whole"]:
                    sub += "\n" + "\n".join(f.split("/", 1)[-1] for f in m["files"])
                self._row(body, m["film"], sub,
                          [("I removed it", lambda m=m: self._forget(m), "dark")])
            if len(rep.missing) > 150:
                tk.Label(body, text=f"… and {len(rep.missing) - 150} more", bg=theme.BG, fg=theme.DIM,
                         font=theme.font(9)).pack(anchor="w", padx=8)
            Pill(body, "I removed all of these", self._forget_all, kind="dark", height=32).pack(
                anchor="w", pady=(2, 6), padx=8)

        if rep and rep.damaged:
            self._section("DAMAGED", ALARM)
            why = {"corrupt": "The contents changed although the file's date and size didn't — typical of a failing "
                              "USB stick or memory card. Restore this film from a backup.",
                   "truncated": "The file is a different size than before, but its date didn't change — it may be "
                                "cut short or damaged.",
                   "unreadable": "Part of this file can't be read from the drive any more."}
            for d in rep.damaged[:150]:
                self._row(body, d["rel"], why.get(d["why"], d["why"]) + f"  ·  {integrity.human(d['size'])}",
                          [("Show", lambda d=d: self._show(d["rel"]), "dark"),
                           ("It's fine", lambda d=d: self._accept(d["rel"]), "dark")])

        if rep and (rep.moved or rep.changed or rep.new):
            self._section("NOTED")
            bits = []
            if rep.moved:
                bits.append(f"{plural(len(rep.moved), 'file')} renamed or moved (recognised — no alarm)")
            if rep.changed:
                bits.append(f"{plural(len(rep.changed), 'file')} edited on purpose (new baseline saved)")
            if rep.new:
                bits.append(f"{plural(rep.new, 'new file')} added to the watch list")
            tk.Label(body, text="\n".join("•  " + b for b in bits), bg=theme.BG, fg=theme.TEXT2,
                     font=theme.font(10), justify="left", anchor="w").pack(fill="x", padx=8)

        self._deep_card(body)
        self.scroll.attach()

    # -- deep verify card ------------------------------------------------------------------
    def _deep_card(self, body):
        root = self.g.root()
        st = integrity.status(root) if root else {"files": 0, "hashed": 0, "deep": ""}
        self._section("DEEP VERIFY")
        f = tk.Frame(body, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
        f.pack(fill="x", pady=(0, 8))
        inner = tk.Frame(f, bg=theme.CARD)
        inner.pack(fill="x", padx=16, pady=14)
        tk.Label(inner, text="Reads every file in full and compares it with the fingerprint (SHA-256) saved "
                             "last time. This catches a USB stick that slowly corrupts files — the file still "
                             "plays until you reach the broken part. It is slow (a big drive takes hours), "
                             "can be stopped at any time and carries on where it left off.",
                 bg=theme.CARD, fg=theme.DIM, font=theme.font(9), justify="left", anchor="w",
                 wraplength=640).pack(fill="x")
        self._pw["facts"] = tk.Label(inner, text="", bg=theme.CARD, fg=theme.TEXT2, font=theme.font(10),
                                     justify="left", anchor="w", wraplength=640)
        self._pw["facts"].pack(fill="x", pady=(10, 0))
        row = tk.Frame(inner, bg=theme.CARD)
        row.pack(fill="x", pady=(10, 0))
        self._pw["bar"] = ttk.Progressbar(row, mode="determinate", maximum=1000,
                                          style="Horizontal.TProgressbar")
        self._pw["bar"].pack(side="left", fill="x", expand=True, padx=(0, 12))
        self._pw["btn"] = Pill(row, "Start deep verify", self._deep_toggle, kind="primary", width=170,
                               height=34, bg=theme.CARD)
        self._pw["btn"].pack(side="right")
        self._pw["line"] = tk.Label(inner, text="", bg=theme.CARD, fg=theme.FAINT, font=theme.font(9),
                                    anchor="w", justify="left", wraplength=640)
        self._pw["line"].pack(fill="x", pady=(6, 0))
        self._tick()

    def _tick(self):
        pw = self._pw
        if not pw or not pw.get("facts") or not pw["facts"].winfo_exists():
            return
        g = self.g
        st = integrity.status(g.root()) if g.root() else {"files": 0, "hashed": 0, "deep": ""}
        facts = (f"{st['hashed']} of {plural(st['files'], 'file')} have a fingerprint  ·  last complete "
                 f"verify: {ago(st['deep'])}")
        pw["facts"].config(text=facts)
        if g.busy == "deep":
            i = g.deep_info
            tot = max(1, i.get("total", 0))
            pw["bar"].configure(value=int(1000 * i.get("done", 0) / tot))
            sp = i.get("speed", 0) or 0
            eta = (tot - i.get("done", 0)) / sp if sp > 1 else 0
            pw["btn"].configure(text="Stop", kind="dark", command=g.stop_deep)
            pw["line"].config(text=(f"{integrity.human(i.get('done', 0))} of {integrity.human(tot)}  ·  "
                                    f"{sp / 1048576:.0f} MB/s" + (f"  ·  about {hms(eta)} left" if eta else "")
                                    + f"\n{i.get('name', '')}"))
        else:
            pw["bar"].configure(value=1000 if (g.deep_result and not g.deep_result.get("stopped")) else 0)
            pw["btn"].configure(text="Start deep verify", kind="primary", command=self._deep_toggle,
                                state="disabled" if g.busy else "normal")
            r = g.deep_result
            if r and r.get("error"):
                pw["line"].config(text=f"Stopped: {r['error']}", fg=ALARM)
            elif r:
                bad = len(r.get("corrupt", [])) + len(r.get("unreadable", []))
                txt = (f"{plural(r.get('verified', 0), 'file')} verified"
                       + (f", {r.get('changed')} edited on purpose" if r.get("changed") else "")
                       + (f"  ·  stopped, {r.get('left')} left for next time" if r.get("stopped") else ""))
                pw["line"].config(text=("⚠  " + plural(bad, "file") + " damaged!  " if bad else "✓  ") + txt,
                                  fg=ALARM if bad else theme.GOOD)
            else:
                pw["line"].config(text="", fg=theme.FAINT)

    def _deep_toggle(self):
        if self.g.busy == "deep":
            self.g.stop_deep()
        else:
            if messagebox.askyesno("Deep verify", "Read every video on the drive now?\n\nThis can take a long "
                                   "time. You can keep using Foyer, but don't run the Organizer meanwhile "
                                   "(it would move files while they are being read). Stop any time.", parent=self):
                self.g.deep()

    # -- actions ---------------------------------------------------------------------------
    def _forget(self, m):
        if messagebox.askyesno("Forget this film?", f"Stop watching for “{m['film']}”?\n\nUse this when you "
                               "deleted it on purpose.", parent=self):
            self.g.forget(films=[m["film"]] if m["whole"] else None, rels=None if m["whole"] else m["files"])

    def _forget_all(self):
        rep = self.g.report
        if rep and messagebox.askyesno("Forget all missing films?", f"Stop watching for these "
                                       f"{plural(len(rep.missing), 'film')}?\n\nOnly do this if you removed "
                                       "them on purpose.", parent=self):
            self.g.forget(rels=[f for m in rep.missing for f in m["files"]])

    def _accept(self, rel):
        self.g.accept(rel)

    def _show(self, rel):
        moviedialog.open_path(Path(self.g.root()) / rel.rsplit("/", 1)[0] if "/" in rel else self.g.root())


# ================================================================== #
#  Space view                                                          #
# ================================================================== #
class SpaceDialog(tk.Toplevel):
    def __init__(self, app, root):
        super().__init__(app)
        self.app, self.root_dir = app, root
        self.title("Space")
        self.configure(bg=theme.BG)
        self.geometry("820x720")
        self.minsize(680, 540)
        self.transient(app)
        self._data = None
        tk.Label(self, text="Space", bg=theme.BG, fg=theme.TEXT, font=theme.font(24, True),
                 anchor="w").pack(fill="x", padx=26, pady=(20, 0))
        self._sum = tk.Label(self, text="Looking through the drive …", bg=theme.BG, fg=theme.DIM,
                             font=theme.font(10), anchor="w", justify="left", wraplength=740)
        self._sum.pack(fill="x", padx=26, pady=(2, 8))
        self._barbox = tk.Frame(self, bg=theme.BG)
        self._barbox.pack(fill="x", padx=26)
        self.tabs = Tabs(self, size=10)
        self.tabs.pack(fill="both", expand=True, padx=14, pady=(10, 0))
        self._big = Scroll(self.tabs)
        self._dup = Scroll(self.tabs)
        self.tabs.add(self._big, text="Biggest files")
        self.tabs.add(self._dup, text="Duplicates")
        foot = tk.Frame(self, bg=theme.BG)
        foot.pack(fill="x", padx=26, pady=12)
        Pill(foot, "Close", self.destroy, kind="primary", width=100).pack(side="right")
        Pill(foot, "Refresh", self._load, kind="dark", width=100).pack(side="left")
        self.after(60, lambda: theme.style_titlebar(self))
        self._load()

    def _load(self):
        self._sum.config(text="Looking through the drive …")

        def work():
            try:
                now = integrity.scan(self.root_dir) or {}
                data = {"now": now, "disk": integrity.disk(self.root_dir),
                        "big": integrity.biggest(self.root_dir, 40, now),
                        "dup": integrity.duplicates(self.root_dir, now)}
            except Exception as ex:
                data = {"error": str(ex)}
            post(lambda: self._show(data))
        threading.Thread(target=work, daemon=True).start()

    def _show(self, d):
        if not self.winfo_exists():
            return
        if d.get("error"):
            self._sum.config(text=f"Couldn't read the drive: {d['error']}")
            return
        movies = sum(s for s, _m in d["now"].values())
        dk = d["disk"]
        dup = d["dup"]
        save_x, save_v = dup["save_exact"], dup["save_versions"]
        for c in self._barbox.winfo_children():
            c.destroy()
        if dk:
            total, used, free = dk
            other = max(0, used - movies)
            pc = free / total if total else 0
            col = ALARM if pc < 0.05 else theme.WARN if pc < 0.15 else theme.BRAND
            bar = usage_bar(self._barbox, [((used) / total, theme.MUTED), (min(movies, used) / total, col)],
                            height=16)
            bar.pack(fill="x")
            leg = tk.Frame(self._barbox, bg=theme.BG)
            leg.pack(fill="x", pady=(8, 0))
            for text, c in ((f"Movies  {integrity.human(movies)}", col),
                            (f"Everything else  {integrity.human(other)}", theme.MUTED),
                            (f"Free  {integrity.human(free)}  of  {integrity.human(total)}", theme.DIM)):
                tk.Label(leg, text="●", bg=theme.BG, fg=c, font=theme.font(9)).pack(side="left")
                tk.Label(leg, text=" " + text + "      ", bg=theme.BG, fg=theme.TEXT2,
                         font=theme.font(10)).pack(side="left")
        msg = f"{plural(len(d['now']), 'video file')} · {integrity.human(movies)} of films."
        if save_x or save_v:
            msg += (f"  Removing duplicates would free up to {integrity.human(save_x + save_v)}"
                    + (f" ({integrity.human(save_x)} of it exact copies)." if save_x and save_v else "."))
        else:
            msg += "  No duplicates found."
        self._sum.config(text=msg)

        # biggest
        self._big.clear()
        top = d["big"][0]["size"] if d["big"] else 1
        for i, r in enumerate(d["big"], 1):
            self._file_row(self._big.body, f"{i}.  {r['film']}", r["rel"], r["size"], top, r["rel"])
        self._big.attach()

        # duplicates
        self._dup.clear()
        body = self._dup.body
        if not dup["exact"] and not dup["versions"]:
            tk.Label(body, text="No duplicates. Nothing to clean up.", bg=theme.BG, fg=theme.DIM,
                     font=theme.font(11)).pack(pady=40)
        if dup["exact"]:
            tk.Label(body, text=f"EXACT COPIES  ·  {integrity.human(save_x)} wasted", bg=theme.BG,
                     fg=theme.WARN, font=theme.font(10, True), anchor="w").pack(fill="x", pady=(14, 2), padx=8)
            tk.Label(body, text="Identical files in two places. Keep one and remove the rest — nothing is lost.",
                     bg=theme.BG, fg=theme.DIM, font=theme.font(9), anchor="w").pack(fill="x", padx=8, pady=(0, 6))
            for g in dup["exact"][:100]:
                box = tk.Frame(body, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
                box.pack(fill="x", pady=(0, 8))
                tk.Label(box, text=f"{integrity.human(g['size'])} each  ·  frees "
                                   f"{integrity.human(g['size'] * (len(g['files']) - 1))}", bg=theme.CARD,
                         fg=theme.TEXT, font=theme.font(10, True), anchor="w").pack(fill="x", padx=14, pady=(10, 2))
                for rel in g["files"]:
                    self._line(box, rel, "KEEP" if rel == g["keep"] else "", rel)
        if dup["versions"]:
            tk.Label(body, text=f"SAME FILM, DIFFERENT VERSIONS  ·  up to {integrity.human(save_v)}",
                     bg=theme.BG, fg=theme.WARN, font=theme.font(10, True), anchor="w").pack(
                fill="x", pady=(14, 2), padx=8)
            tk.Label(body, text="You decide which to keep (the biggest is usually the best quality). The number "
                                "assumes you keep only that one.", bg=theme.BG, fg=theme.DIM, font=theme.font(9),
                     anchor="w", wraplength=700, justify="left").pack(fill="x", padx=8, pady=(0, 6))
            for g in dup["versions"][:100]:
                box = tk.Frame(body, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
                box.pack(fill="x", pady=(0, 8))
                for r in g["films"]:
                    self._line(box, r["film"] + "  ·  " + integrity.human(r["size"]),
                               "BIGGEST" if r["film"] == g["keep"] else "", r["film"])
        self._dup.attach()

    def _open(self, rel):
        p = Path(self.root_dir) / rel
        moviedialog.open_path(p if p.is_dir() else p.parent)

    def _file_row(self, parent, title, sub, size, top, rel):
        f = tk.Frame(parent, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
        f.pack(fill="x", pady=(0, 6))
        t = tk.Frame(f, bg=theme.CARD)
        t.pack(side="left", fill="x", expand=True, padx=14, pady=8)
        tk.Label(t, text=title, bg=theme.CARD, fg=theme.TEXT, font=theme.font(10, True), anchor="w").pack(fill="x")
        usage_bar(t, [(size / max(1, top), theme.BRAND)], height=6, bg=theme.CARD,
                  track=theme.BORDER).pack(fill="x", pady=(5, 0))
        tk.Label(f, text=integrity.human(size), bg=theme.CARD, fg=theme.TEXT2, font=theme.font(11, True),
                 width=9, anchor="e").pack(side="left")
        Pill(f, "Open", lambda: self._open(rel), kind="dark", height=30, width=70, bg=theme.CARD).pack(
            side="left", padx=12)

    def _line(self, parent, text, tag, rel):
        r = tk.Frame(parent, bg=theme.CARD)
        r.pack(fill="x", padx=14, pady=3)
        if tag:
            tk.Label(r, text=tag, bg=theme.GOOD, fg="#ffffff", font=theme.font(8, True), padx=6).pack(side="left")
        tk.Label(r, text=text, bg=theme.CARD, fg=theme.TEXT2, font=theme.font(10), anchor="w").pack(
            side="left", padx=(6 if tag else 0, 0), fill="x", expand=True)
        Pill(r, "Open", lambda: self._open(rel), kind="dark", height=26, width=64, bg=theme.CARD).pack(side="right")
        tk.Frame(parent, bg=theme.CARD, height=4).pack()


# ================================================================== #
#  Fix matches: teach Foyer once                                       #
# ================================================================== #
class FixDialog(tk.Toplevel):
    KIND = {"runtime": "LENGTH", "nomatch": "NO MATCH", "year": "YEAR"}

    def __init__(self, app, cfg, on_change=None, start_tab=0):
        super().__init__(app)
        self.app, self.cfg, self.on_change = app, cfg, on_change or (lambda: None)
        self.title("Fix matches")
        self.configure(bg=theme.BG)
        self.geometry("1020x700")
        self.minsize(860, 560)
        self.transient(app)
        self._items = corrections.pending()
        self._cur = None
        self._thumbs, self._results = [], []
        self._session = requests.Session()
        self._gen = 0
        tk.Label(self, text="Fix matches", bg=theme.BG, fg=theme.TEXT, font=theme.font(24, True),
                 anchor="w").pack(fill="x", padx=26, pady=(20, 0))
        tk.Label(self, text="Tell Foyer once which film a file really is. It remembers — on this drive — so the "
                            "same file never trips it up again.", bg=theme.BG, fg=theme.DIM, font=theme.font(10),
                 anchor="w").pack(fill="x", padx=26, pady=(2, 8))
        self.tabs = Tabs(self, size=10)
        self.tabs.pack(fill="both", expand=True, padx=14)
        self.fix = tk.Frame(self.tabs, bg=theme.BG)
        self.taught = tk.Frame(self.tabs, bg=theme.BG)
        self.tabs.add(self.fix, text="To fix")
        self.tabs.add(self.taught, text="Taught")
        self._build_fix()
        self._build_taught()
        self._fill_list()
        self._fill_taught()
        if start_tab:
            self.tabs.select(start_tab)
        foot = tk.Frame(self, bg=theme.BG)
        foot.pack(fill="x", padx=26, pady=12)
        self._status = tk.Label(foot, text="", bg=theme.BG, fg=theme.GOOD, font=theme.font(10), anchor="w")
        self._status.pack(side="left")
        Pill(foot, "Close", self.destroy, kind="primary", width=100).pack(side="right")
        self.after(60, lambda: theme.style_titlebar(self))

    # -- left: the list ------------------------------------------------------------------------
    def _build_fix(self):
        left = tk.Frame(self.fix, bg=theme.BG, width=330)
        left.pack(side="left", fill="y", padx=(12, 8), pady=12)
        left.pack_propagate(False)
        self._count = tk.Label(left, text="", bg=theme.BG, fg=theme.DIM, font=theme.font(10, True), anchor="w")
        self._count.pack(fill="x", pady=(0, 6))
        lf = tk.Frame(left, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
        lf.pack(fill="both", expand=True)
        sb = ttk.Scrollbar(lf, orient="vertical")
        self._lb = tk.Listbox(lf, bg=theme.CARD, fg=theme.TEXT, selectbackground=theme.BRAND,
                              selectforeground="#ffffff", bd=0, highlightthickness=0, activestyle="none",
                              font=theme.font(10), yscrollcommand=sb.set, exportselection=False)
        sb.config(command=self._lb.yview)
        sb.pack(side="right", fill="y")
        self._lb.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        self._lb.bind("<<ListboxSelect>>", lambda e: self._pick())
        self._accept_all = Pill(left, "Everything's fine — accept all lengths", self._accept_all_runtime,
                                kind="dark", height=32)
        self._accept_all.pack(fill="x", pady=(8, 0))

        right = tk.Frame(self.fix, bg=theme.BG)
        right.pack(side="left", fill="both", expand=True, padx=(8, 12), pady=12)
        self._why = tk.Label(right, text="", bg=theme.BG, fg=theme.TEXT, font=theme.font(11, True), anchor="w",
                             justify="left", wraplength=580)
        self._why.pack(fill="x")
        self._path = tk.Label(right, text="", bg=theme.BG, fg=theme.FAINT, font=theme.font(9), anchor="w",
                              justify="left", wraplength=580)
        self._path.pack(fill="x", pady=(2, 8))
        sr = tk.Frame(right, bg=theme.BG)
        sr.pack(fill="x")
        self._q = tk.StringVar()
        self._pe = PillEntry(sr, textvariable=self._q, width=30, height=36)
        self._pe.pack(side="left", fill="x", expand=True)
        self._pe.entry.bind("<Return>", lambda e: self._search())
        Pill(sr, "Search TMDB", self._search, kind="dark", height=36, width=130).pack(side="left", padx=(8, 0))
        self._keep_btn = Pill(right, "Keep current match — it IS this film", self._keep, kind="secondary",
                              height=34)
        self._res_scroll = Scroll(right)
        self._res_scroll.pack(fill="both", expand=True, pady=(10, 0))

    def _fill_list(self):
        self._lb.delete(0, "end")
        for it in self._items:
            self._lb.insert("end", f"{self.KIND.get(it['kind'], '?'):9s}{it['name']}")
        n = len(self._items)
        self._count.config(text=(f"{plural(n, 'file')} need a look" if n else "Nothing to fix 🎉"))
        self._accept_all.configure(state="normal" if any(i["kind"] == "runtime" for i in self._items)
                                   else "disabled")
        if n:
            self._lb.selection_set(0)
            self._pick()
        else:
            self._cur = None
            self._why.config(text="All clear.")
            self._path.config(text="Run a Dry run to look for more.")
            self._res_scroll.clear()
            self._keep_btn.pack_forget()

    def _pick(self):
        sel = self._lb.curselection()
        if not sel:
            return
        it = self._items[sel[0]]
        self._cur = it
        c = it.get("cand")
        if it["kind"] == "runtime" and c:
            self._why.config(text=f"The file runs {media_info.fmt_minutes(it['actual'])}, but “{c['title']}” "
                                  f"({c.get('year')}) runs {media_info.fmt_minutes(it['expected'])}.\n"
                                  "Wrong remake or the wrong file? — or just an extended cut?")
            self._keep_btn.configure(text=f"Keep “{c['title']}” — the length is fine")
            self._keep_btn.pack(anchor="w", pady=(10, 0), before=self._res_scroll)
        elif it["kind"] == "year" and c:
            self._why.config(text=f"The name says {it['year']}, but TMDB offered “{c['title']}” "
                                  f"({c.get('year')}).")
            self._keep_btn.configure(text=f"Use “{c['title']}” ({c.get('year')}) anyway")
            self._keep_btn.pack(anchor="w", pady=(10, 0), before=self._res_scroll)
        else:
            self._why.config(text="Foyer couldn't tell which film this is.")
            self._keep_btn.pack_forget()
        self._path.config(text=it["path"])
        self._q.set(it["title"])
        self._search()

    # -- searching ----------------------------------------------------------------------------
    def _search(self):
        q = self._q.get().strip()
        key = (self.cfg.get("tmdb_api_key") or "").strip()
        self._gen += 1
        gen = self._gen
        self._res_scroll.clear()
        if not key:
            tk.Label(self._res_scroll.body, text="Add a TMDB key in Settings first.", bg=theme.BG,
                     fg=theme.DIM).pack(pady=20)
            return
        tk.Label(self._res_scroll.body, text="Searching …", bg=theme.BG, fg=theme.DIM).pack(pady=20)
        year = (self._cur or {}).get("year") or None

        def work():
            res = tmdb_api.search_many(q, year, key, self._session)
            if not res and year:
                res = tmdb_api.search_many(q, None, key, self._session)
            post(lambda: self._show_results(gen, res, key))
        threading.Thread(target=work, daemon=True).start()

    def _show_results(self, gen, res, key):
        if gen != self._gen or not self.winfo_exists():
            return
        self._res_scroll.clear()
        self._thumbs.clear()
        self._results = res
        body = self._res_scroll.body
        if not res:
            tk.Label(body, text="No films found. Try fewer words.", bg=theme.BG, fg=theme.DIM,
                     font=theme.font(10)).pack(pady=20)
            return
        for r in res:
            f = tk.Frame(body, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
            f.pack(fill="x", pady=(0, 8))
            img = tk.Label(f, bg=theme.CARD, width=6, height=4)
            img.pack(side="left", padx=10, pady=8)
            t = tk.Frame(f, bg=theme.CARD)
            t.pack(side="left", fill="x", expand=True, pady=8)
            tk.Label(t, text=f"{r['title']}  ({r.get('year') or '?'})", bg=theme.CARD, fg=theme.TEXT,
                     font=theme.font(11, True), anchor="w").pack(fill="x")
            rt = tk.Label(t, text="", bg=theme.CARD, fg=theme.GOOD, font=theme.font(9, True), anchor="w")
            rt.pack(fill="x")
            tk.Label(t, text=(r.get("overview") or "")[:170], bg=theme.CARD, fg=theme.DIM, font=theme.font(9),
                     anchor="w", justify="left", wraplength=400).pack(fill="x")
            Pill(f, "This one", lambda r=r: self._teach(r), kind="primary", height=34, width=96,
                 bg=theme.CARD).pack(side="right", padx=12)
            threading.Thread(target=self._decorate, args=(gen, r, img, rt, key), daemon=True).start()
        self._res_scroll.attach()

    def _decorate(self, gen, r, img, rt, key):
        """Poster + runtime for one result, fetched in the background."""
        mins = tmdb_api.get_runtime(r["id"], key, self._session)
        photo = None
        if HAS_PIL and r.get("thumb_url"):
            try:
                data = self._session.get(r["thumb_url"], timeout=10).content
                im = Image.open(io.BytesIO(data)).convert("RGB").resize((46, 69))
                photo = im
            except Exception:
                photo = None

        def paint():
            if gen != self._gen or not img.winfo_exists():
                return
            if mins:
                r["runtime"] = mins
                cur = self._cur or {}
                msg, col = media_info.fmt_minutes(mins), theme.DIM
                if cur.get("actual"):
                    ok = not media_info.runtime_off(cur["actual"], mins)
                    msg += "   ✓ fits this file" if ok else "   ✗ doesn't fit this file"
                    col = theme.GOOD if ok else theme.WARN
                rt.config(text=msg, fg=col)
            if photo is not None:
                ph = ImageTk.PhotoImage(photo)
                self._thumbs.append(ph)
                img.config(image=ph, width=46, height=69)
        post(paint)

    # -- teaching ------------------------------------------------------------------------------
    def _teach(self, result):
        it = self._cur
        if not it:
            return
        corrections.teach(it["title"], it["year"] or None, result, name=it["name"])
        corrections.resolve_pending(it["path"])
        self._status.config(text=f"Learned: “{it['name']}” = {result['title']} ({result.get('year')}). "
                                 "Run again to apply.")
        self._items = [i for i in self._items if i["path"] != it["path"]]
        self._fill_list()
        self._fill_taught()
        self.on_change()

    def _keep(self):
        it = self._cur
        if it and it.get("cand"):
            self._teach(it["cand"])

    def _accept_all_runtime(self):
        todo = [i for i in self._items if i["kind"] == "runtime" and i.get("cand")]
        if not todo or not messagebox.askyesno(
                "Accept all lengths?", f"Remember the current match for all {len(todo)} length warnings?\n\n"
                "Use this when you know the differences are just extended cuts, TV edits and the like.",
                parent=self):
            return
        for it in todo:
            corrections.teach(it["title"], it["year"] or None, it["cand"], name=it["name"])
            corrections.resolve_pending(it["path"])
        self._items = [i for i in self._items if i not in todo]
        self._status.config(text=f"Learned {len(todo)} matches. Run again to apply.")
        self._fill_list()
        self._fill_taught()
        self.on_change()

    # -- the taught list ---------------------------------------------------------------------
    def _build_taught(self):
        self._tscroll = Scroll(self.taught)
        self._tscroll.pack(fill="both", expand=True, padx=12, pady=12)

    def _fill_taught(self):
        self._tscroll.clear()
        its = sorted(corrections.items(), key=lambda i: i.get("added", ""), reverse=True)
        if not its:
            tk.Label(self._tscroll.body, text="Nothing taught yet. When Foyer can't tell which film a file is, "
                     "pick the right one on the “To fix” tab — it will be remembered here.", bg=theme.BG,
                     fg=theme.DIM, font=theme.font(10), wraplength=600, justify="left").pack(pady=30, padx=10)
            return
        for it in its:
            r = it.get("result", {})
            f = tk.Frame(self._tscroll.body, bg=theme.CARD, highlightbackground=theme.BORDER, highlightthickness=1)
            f.pack(fill="x", pady=(0, 8))
            t = tk.Frame(f, bg=theme.CARD)
            t.pack(side="left", fill="x", expand=True, padx=14, pady=10)
            tk.Label(t, text=f"“{it.get('name') or it.get('title')}”   →   {r.get('title')} ({r.get('year')})",
                     bg=theme.CARD, fg=theme.TEXT, font=theme.font(10, True), anchor="w").pack(fill="x")
            tk.Label(t, text=f"taught {it.get('added', '')}", bg=theme.CARD, fg=theme.FAINT, font=theme.font(9),
                     anchor="w").pack(fill="x")
            Pill(f, "Forget", lambda k=it["key"]: self._forget(k), kind="dark", height=30, width=80,
                 bg=theme.CARD).pack(side="right", padx=12)
        self._tscroll.attach()

    def _forget(self, key):
        corrections.forget(key)
        self._fill_taught()
        self.on_change()

