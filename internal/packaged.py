"""
organizer.py — Two-phase: parallel TMDB lookups then sequential file ops.
"""
import hashlib, json, re, shutil, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

import paths
import cleaner, fanart as fanart_api, tmdb as tmdb_api, verify, matcher, libmeta, artsrc
import corrections, media_info

# ------------------------------------------------------------------ #

def _duckduckgo_movie(title, year, session=None):
    s = session or requests
    try:
        r = s.get("https://api.duckduckgo.com/",
                  params={"q": f"{title} {year or ''} film", "format": "json",
                          "no_html": 1, "skip_disambig": 1},
                  headers={"User-Agent": "MovieOrganizer/1.0"}, timeout=8)
        data    = r.json()
        heading = (data.get("Heading") or "").strip()
        if heading and len(heading) > 2:
            yr_m = re.search(r"\b((?:19|20)\d{2})\b", heading)
            yr   = yr_m.group(1) if yr_m else year
            return re.sub(r"\s*\((?:19|20)\d{2}\)", "", heading).strip(), yr
    except Exception:
        pass
    return None

def _download(url, dest, retries=1, status_cb=None, session=None):
    s = session or requests
    for attempt in range(retries + 1):
        try:
            r = s.get(url, timeout=20, stream=True)
            r.raise_for_status()
            dest.parent.mkdir(parents=True, exist_ok=True)
            start = time.monotonic(); downloaded = 0; fname = dest.name
            with open(dest, "wb") as f:
                for chunk in r.iter_content(8192):
                    if chunk:
                        f.write(chunk); downloaded += len(chunk)
                        el = time.monotonic() - start
                        if el > 0 and status_cb:
                            status_cb(fname, url, downloaded, downloaded/el/1024)
            if status_cb: status_cb(fname, url, downloaded, 0)
            return True
        except Exception:
            if attempt == retries: return False
    return False

def _write_imdb_shortcut(folder, imdb_id, title):
    url = f"https://www.imdb.com/title/{imdb_id}/"
    (folder/"Open on IMDB.url").write_text(f"[InternetShortcut]\nURL={url}\n",
                                            encoding="utf-8")
    (folder/"Open on IMDB.html").write_text(
        f'<!DOCTYPE html><html><head><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={url}">'
        f'<title>{title} — IMDB</title></head>'
        f'<body><p><a href="{url}">Opening IMDB…</a></p></body></html>',
        encoding="utf-8")

# ================================================================== #
#  Undo journal                                                        #
# ================================================================== #

UNDO_DIR  = paths.data_dir() / "undo"
UNDO_FILE = UNDO_DIR / "last_run.json"
_GENERATED = {"metamedia", "Open on IMDB.url", "Open on IMDB.html"}

def undo_info():
    """-> dict(root, time, count) for the last live run, or None."""
    try:
        d = json.loads(UNDO_FILE.read_text(encoding="utf-8"))
        if d.get("ops"):
            return {"root": d.get("root", ""), "time": d.get("time", ""),
                    "count": len(d["ops"])}
    except Exception:
        pass
    return None

def has_undo():
    return undo_info() is not None

def _remap(data, new_root):
    """The journal stores full paths.  If the drive now has another letter / mount point (USB moved to
    another computer), swap the old root for the new one so Revert still finds everything."""
    old, new = str(data.get("root") or ""), str(new_root or "")
    if not old or not new or old == new:
        return data
    norm = lambda p: str(p).replace("\\", "/").rstrip("/").lower()
    o, sep = norm(old), ("\\" if "\\" in new else "/")

    def fix(p):
        s = str(p)
        if norm(s).startswith(o):
            rest = s[len(old):].replace("\\", "/").lstrip("/")
            return new.rstrip("\\/") + (sep + rest.replace("/", sep) if rest else "")
        return s

    out = dict(data)
    out["ops"] = [[op[0]] + [fix(x) for x in op[1:]] for op in data.get("ops", [])]
    out["root"] = new
    return out

def undo_last_run(log=print, root=None):
    """Reverse every rename / move / folder creation / trash-delete of the last run."""
    try:
        data = json.loads(UNDO_FILE.read_text(encoding="utf-8"))
    except Exception:
        log("Nothing to revert."); return 0, 0
    if root and not Path(str(data.get("root") or "")).exists():
        data = _remap(data, root)
    ok = failed = 0
    for op in reversed(data.get("ops", [])):
        kind = op[0]
        try:
            if kind in ("move", "trash"):
                src, dst = Path(op[1]), Path(op[2])          # undo: dst -> src
                if dst.exists() and not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(src))
                    log(f"   ↩ {dst.name}  →  {src}"); ok += 1
                else:
                    log(f"   ⏭  skip (already restored or missing): {dst.name}")
            elif kind == "rmdir":                              # undo: recreate
                Path(op[1]).mkdir(parents=True, exist_ok=True); ok += 1
            elif kind == "mkdir":                              # undo: remove if ours only
                p = Path(op[1])
                if p.exists():
                    mine = [x for x in p.iterdir() if x.name not in _GENERATED]
                    if mine:
                        log(f"   ⚠️  kept folder (contains other files): {p.name}")
                    else:
                        shutil.rmtree(p)
                        log(f"   🗑  removed folder created by the run: {p.name}"); ok += 1
        except Exception as exc:
            failed += 1
            log(f"   ❌ could not undo {kind} {op[1:]}: {exc}")
    if failed == 0:
        try: UNDO_FILE.unlink()
        except OSError: pass
    return ok, failed

# ================================================================== #

class Organizer:
    def __init__(self, root_path, cfg,
                 log_callback=None, progress_callback=None,
                 download_status_callback=None, thumbnail_callback=None,
                 banner_callback=None, stop_event=None, only_new=False):
        self.root      = Path(root_path)
        self.cfg       = cfg
        self.only_new  = bool(only_new)    # True: leave every film Foyer has already organised alone
        self.skipped   = 0                 # ... and count how many that was
        self.log       = log_callback or print
        self.progress  = progress_callback or (lambda c,t,m: None)
        self.dl_status = download_status_callback or (lambda *a: None)
        self.thumb_cb  = thumbnail_callback
        self.banner_cb = banner_callback
        self.stop      = stop_event or threading.Event()
        self.report    = {"flagged": [], "errors": [], "processed": [], "items": []}
        self._matcher  = matcher.Matcher(cfg, requests.Session())
        self._matcher.s.headers.update({"User-Agent": "MovieOrganizer/1.0"})
        self.journal   = []            # every change, so a run can be reverted
        self._notes    = {}            # id(movie) -> verification note / rejection
        self._pre      = {}            # id(movie) -> (result, note) already resolved
        self._corr     = {}            # id(movie) -> a match you taught Foyer earlier
        self._held     = {}            # id(movie) -> why it was held back (length doesn't fit the film)
        self._origins  = {}            # new folder name -> the names it came from (for "Fix match" later)
        self._run_id   = time.strftime("%Y%m%d_%H%M%S")
        # Shared session for connection reuse
        self._session  = requests.Session()
        self._session.headers.update({"User-Agent": "MovieOrganizer/1.0"})

    # ============================================================== #
    #  Journaled file operations (so a run can be undone)              #
    # ============================================================== #

    def _jmove(self, src, dst):
        shutil.move(str(src), str(dst))
        self.journal.append(["move", str(src), str(dst)])

    def _jrename(self, src, dst):
        new = Path(src).rename(dst)
        self.journal.append(["move", str(src), str(dst)])
        return new

    def _merge_folder(self, src, dst):
        """Move everything in src into dst (created if needed), then remove src.
        Never overwrites: a name clash keeps the file in src.  Journaled, so undoable.
        Returns True when src is gone and dst holds everything."""
        src, dst = Path(src), Path(dst)
        try:
            if not dst.exists():
                self._jmkdir(dst)
            for item in list(src.iterdir()):
                tgt = dst / item.name
                if tgt.exists():
                    if item.is_dir() and tgt.is_dir():
                        if not self._merge_folder(item, tgt):
                            return False
                    else:
                        self.log(f"   ⚠️  {item.name} already exists in the target — kept in old folder")
                        return False
                else:
                    self._jmove(item, tgt)
            self._jrmdir(src)
            self.log(f"   ✅ Merged into {dst.name}")
            return True
        except OSError as e:
            self.log(f"   ⚠️  Move failed: {e}")
            return False

    def _jmkdir(self, p, **kw):
        existed = Path(p).exists()
        Path(p).mkdir(**kw)
        if not existed:
            self.journal.append(["mkdir", str(p)])

    def _jrmdir(self, p):
        Path(p).rmdir()
        self.journal.append(["rmdir", str(p)])

    def _jtrash(self, f):
        """'Delete' = move to a backup folder, so junk removal is undoable too."""
        bdir = UNDO_DIR / self._run_id / "trash"
        bdir.mkdir(parents=True, exist_ok=True)
        dst = bdir / f"{len(self.journal)}_{Path(f).name}"
        shutil.move(str(f), str(dst))
        self.journal.append(["trash", str(f), str(dst)])

    def _save_journal(self, dry_run):
        if dry_run or not self.journal:
            return
        try:
            UNDO_DIR.mkdir(parents=True, exist_ok=True)
            UNDO_FILE.write_text(json.dumps({
                "root": str(self.root), "time": time.strftime("%Y-%m-%d %H:%M"),
                "ops": self.journal}, indent=1), encoding="utf-8")
            self.log(f"\n↩  {len(self.journal)} changes recorded — use “Revert Last Run” to undo.")
        except Exception as exc:
            self.log(f"\n⚠️  Could not save undo journal: {exc}")

    # ============================================================== #
    #  Entry point                                                     #
    # ============================================================== #

    def run(self, dry_run=False):
        tag = "[DRY RUN] " if dry_run else ""
        self.log(f"{tag}Scanning {self.root} …\n")
        movies = self._find_movies()
        total  = len(movies)
        if self.only_new:
            self.log(f"🆕 NEW FILMS ONLY — {self.skipped} film(s) already organised were skipped "
                     f"(nothing was read, looked up or touched for them)\n")
            if not movies:
                self.log("✨ Nothing new: every film in this folder is already organised.\n"
                         "   (Use “Run” instead to re-check everything.)")
                self.progress(1, 1, "Complete ✓")
                self._print_report()
                corrections.set_pending([], dry_run)
                return self.report
        loose  = sum(1 for m in movies if m["type"]=="loose_file")
        exist  = sum(1 for m in movies if m["type"]=="existing_folder")
        series = sum(1 for m in movies if m["type"]=="series")
        self.log(f"📊 OVERVIEW  ({total} items found)")
        self.log(f"   📂 Loose files  : {loose}")
        self.log(f"   📁 Existing     : {exist}")
        self.log(f"   📺 Series / multi-part groups: {series}\n")
        if (self.cfg.get("gemini_api_key") or "").strip():
            self.log("🤖 AI web search: ON (Gemini) — only used for titles nothing else can confirm\n")
        else:
            self.log("🤖 AI web search: OFF — add a Gemini key in ⚙ Settings for extra-robust matching\n")

        movies = self._resolve_groups(movies)
        total  = len(movies)

        # ---- Phase 1: Parallel TMDB lookups ----------------------- #
        self.log("🔍 Phase 1 — TMDB lookups (parallel) …")
        tmdb_cache  = tmdb_api.load_cache()
        tmdb_results= {}       # id(movie) → result dict or None
        uncached    = []

        taught = 0
        for movie in movies:
            key    = tmdb_api.cache_key(movie["rough_title"], movie.get("year"),
                                 "tv" if movie["type"] == "series" else "")
            lesson = corrections.find(movie["rough_title"], movie.get("year"))
            if lesson and lesson.get("result"):             # you told Foyer what this is: no look-up
                self._corr[id(movie)] = lesson
                self._notes[id(movie)] = (f"🎓 Taught match — you told Foyer this is "
                                          f"“{lesson['result'].get('title')}” ({lesson['result'].get('year')})")
                tmdb_results[id(movie)] = lesson["result"]
                taught += 1
                continue
            cached = tmdb_cache.get(key)
            if cached:
                tmdb_results[id(movie)] = cached
            else:
                uncached.append(movie)

        cache_hits = len(movies) - len(uncached) - taught
        self.log(f"   📦 Cache: {cache_hits} hits / {len(uncached)} to fetch online"
                 + (f"  /  🎓 {taught} taught by you" if taught else "") + "\n")

        def _lookup_one(movie):
            if id(movie) in self._pre:
                result, note = self._pre[id(movie)]
                self._notes[id(movie)] = note
                return id(movie), result
            rough   = movie["rough_title"]
            year    = movie.get("year")
            queries = movie.get("search_titles") or [rough]
            result, note = self._matcher.match(
                queries, year,
                prefer_tv=(movie["type"] == "series" and not movie.get("multipart")),
                info=self._ai_info(movie),
                movie_only=(movie["type"] != "series"))      # a film file never becomes a show by alias
            self._notes[id(movie)] = note
            return id(movie), result

        done = 0
        total_steps = len(uncached) + total   # phase1 + phase2 share the bar
        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = {ex.submit(_lookup_one, m): m for m in uncached}
            for future in as_completed(futures):
                if self.stop.is_set(): break
                movie_id, result = future.result()
                tmdb_results[movie_id] = result
                # Update cache
                if result:
                    movie = futures[future]
                    tmdb_cache[tmdb_api.cache_key(
                        movie["rough_title"], movie.get("year"),
                        "tv" if movie["type"] == "series" else "")] = result
                done += 1
                self.progress(done, total_steps,
                              f"[1/2] Lookup {done}/{len(uncached)}")

        tmdb_api.save_cache(tmdb_cache)
        if not self.stop.is_set():
            if self._runtime_phase(movies, tmdb_results):
                tmdb_api.save_cache(tmdb_cache)            # runtimes learnt on the way are cached too

        # ---- Phase 2: Sequential file ops & downloads ------------- #
        self.log("\n⚙️  Phase 2 — Processing files …\n")
        try:
            for idx, movie in enumerate(movies):
                if self.stop.is_set():
                    self.log("\n⏹  Stopped by user."); break
                self.progress(len(uncached)+idx, total_steps,
                              f"[2/2] {movie.get('rough_title','')}")
                result = tmdb_results.get(id(movie))
                if id(movie) in self._held:
                    self._report_held(movie)
                    continue
                if movie["type"] == "series":
                    self._process_series(movie, result, dry_run)
                else:
                    self._process(movie, result, dry_run)
        finally:
            self._save_journal(dry_run)
            if not dry_run:
                corrections.note_origins(self._origins)

        self.progress(total_steps, total_steps, "Complete ✓")
        self._print_report()
        corrections.set_pending(self.report["items"], dry_run)      # what the "Fix matches" window works on
        return self.report

    @staticmethod
    def _member_title(ep):
        """Title of one file with 'pt1'/'part 2' normalised to 'Part N'."""
        t = cleaner.rough_clean(ep["video_path"].name)[0]
        return re.sub(r"\b(?:pt|part)[\s._\-]*(\d{1,2}|[il])\b",
                      lambda m: f"Part {int(m.group(1)) if m.group(1).isdigit() else 1}",
                      t, flags=re.IGNORECASE)

    def _resolve_groups(self, movies):
        """A 'Part 1 / Part 2' pair is only ONE title when TMDB has no entry of its own
        for 'Title Part 1'.  Harry Potter and the Deathly Hallows: Part 1 and Part 2 are
        different films, so they must stay separate (own folder, own name, own year)."""
        out, checked = [], False
        for m in movies:
            if not (m["type"] == "series" and m.get("multipart")):
                out.append(m); continue
            if not checked:
                self.log("🧩 Checking multi-part groups (are they really one title?) …")
                checked = True
            members = m["episodes"]
            found = {}
            for ep in members:
                q = self._member_title(ep)
                r, note = self._matcher.match([q], ep.get("year") or m.get("year"),
                                              False, None, deep=False)
                if r:
                    found[id(ep)] = (r, note)
            if not found:
                out.append(m)           # nothing has its own entry -> genuinely one title
                self.log(f"   🧩 {m['rough_title']}: {len(members)} files = ONE title (kept together)")
                continue
            self.log(f"   🧩 {m['rough_title']}: each part has its own TMDB entry → "
                     f"treating as {len(members)} SEPARATE films")
            for ep in members:
                q = self._member_title(ep)
                if ep["type"] == "existing_folder":      # shared folder -> each gets its own new folder
                    new = {"type": "loose_file", "video_path": ep["video_path"],
                           "quality": ep.get("quality"), "src_folder": ep.get("folder_path"),
                           "year": ep.get("year") or m.get("year")}
                else:
                    new = dict(ep)
                new["rough_title"] = q
                new.pop("part_no", None)
                if id(ep) in found:                       # already matched: don't look it up twice
                    self._pre[id(new)] = found[id(ep)]
                out.append(new)
        return out

    def _ai_info(self, movie):
        """Context handed to the AI resolver (folder + file names)."""
        if movie["type"] == "series":
            eps    = movie["episodes"]
            files  = [e["video_path"].name for e in eps]
            folder = next((e["folder_path"].name for e in eps if e.get("folder_path")), "")
            note   = f"one title split over {len(eps)} files (parts/episodes)"
        else:
            files  = [movie["video_path"].name]
            fp     = movie.get("folder_path")
            folder = fp.name if fp else ""
            note   = ""
        return {"folder": folder, "files": files, "note": note}

    # ============================================================== #
    #  Runtime sanity check + things left for "Fix matches"           #
    # ============================================================== #

    runtime_off = staticmethod(media_info.runtime_off)

    @staticmethod
    def _files_of(movie):
        return [e["video_path"] for e in movie["episodes"]] if movie["type"] == "series" \
            else [movie["video_path"]]

    def _item(self, movie, kind, cand=None, actual=None, expected=None):
        """Remember a problem in a form the 'Fix matches' window can work with."""
        files = self._files_of(movie)
        fp = movie.get("folder_path") or (movie.get("episodes") or [{}])[0].get("folder_path")
        note = re.sub(r"^[^\w“\"(]+", "", self._notes.get(id(movie)) or "")
        self.report["items"].append({
            "kind": kind, "title": movie["rough_title"], "year": movie.get("year") or "",
            "path": str(files[0]), "folder": str(fp) if fp else "", "files": len(files),
            "name": (fp.name if fp else files[0].name),
            "cand": ({k: v for k, v in cand.items() if not str(k).startswith("_")} if cand else None),
            "actual": round(actual, 1) if actual else None,
            "expected": expected, "note": note[:300]})

    def _runtime_phase(self, movies, results):
        """Read each file's real length and compare with the matched film's runtime.  A wrong remake or
        a mislabeled file shows up here, before anything is renamed.  Returns True if the cache changed."""
        if not self.cfg.get("runtime_check", True):
            return False
        key = (self.cfg.get("tmdb_api_key") or "").strip()
        pct = max(10, min(60, int(self.cfg.get("runtime_tolerance", 20) or 20))) / 100.0
        def wanted(m):
            r = results.get(id(m))
            if not r or id(m) in self._corr or self.stop.is_set():
                return False
            # a TV entry only means something for a file that is a FILM: a 100-minute file matched to a
            # 54-minute episode is the wrong thing.  (Files inside a series folder are episodes - skip.)
            return r.get("media_type", "movie") != "tv" or m["type"] != "series"
        jobs = [m for m in movies if wanted(m)]
        if not jobs:
            return False
        self.log(f"⏱  Runtime check — comparing {len(jobs)} file length(s) with the matched films …")
        changed = [False]

        def work(m):
            total = 0.0
            for f in self._files_of(m):
                d = media_info.duration_minutes(f)
                if d is None:
                    return m, None, None
                total += d
            r = results[id(m)]
            exp = r.get("runtime")
            if not exp:
                if r.get("media_type") == "tv":
                    tv = tmdb_api.get_tv_runtime(r["id"], key, self._session)
                    exp = tv and tv["episode"]
                    if tv:
                        r["episodes"] = tv["episodes"]
                else:
                    exp = tmdb_api.get_runtime(r["id"], key, self._session, "movie")
                if exp:
                    r["runtime"] = exp
                    changed[0] = True
            return m, total, exp

        unread = 0
        with ThreadPoolExecutor(max_workers=6) as ex:
            for fut in as_completed([ex.submit(work, m) for m in jobs]):
                try:
                    m, actual, exp = fut.result()
                except Exception:
                    continue
                if actual is None:
                    unread += 1
                else:
                    r = results[id(m)]
                    off = self.runtime_off(actual, exp, pct)
                    if off and r.get("media_type") == "tv" and 1 < (r.get("episodes") or 0) <= 4:
                        # a TV *film* TMDB files as a 2-3 part show, delivered as one file
                        off = self.runtime_off(actual, exp * r["episodes"], pct)
                    if off:
                        self._held[id(m)] = {"actual": actual, "expected": exp, "cand": r}
        if self._held:
            self.log(f"   ⚠️  {len(self._held)} file(s) don't fit the film they matched — held back, "
                     f"nothing renamed (see “Fix matches”)")
        else:
            self.log("   ✅ every length fits its film")
        if unread:
            self.log(f"   ℹ️  couldn't read the length of {unread} file(s)"
                     + ("" if media_info.have_ffprobe() else " (install ffmpeg for more formats)"))
        self.log("")
        return changed[0]

    def _report_held(self, movie):
        h = self._held[id(movie)]
        c = h["cand"]
        self.log(f"\n⏱  LENGTH MISMATCH  {movie['rough_title'].strip()} ({movie.get('year') or '?'})")
        self.log(f"   Path: {self._files_of(movie)[0]}")
        self.log(f"   ⚠️  the file runs {media_info.fmt_minutes(h['actual'])}, but “{c['title']}” "
                 f"({c.get('year')}) runs {media_info.fmt_minutes(h['expected'])} — "
                 f"held back, nothing renamed.")
        self.log("   Open “Fix matches”: pick the right film, or confirm this one (extended cut etc.).")
        self.report["flagged"].append(f"{movie['rough_title']} ({movie.get('year')})  |  length "
                                      f"{media_info.fmt_minutes(h['actual'])} vs "
                                      f"{media_info.fmt_minutes(h['expected'])}  |  {self._files_of(movie)[0]}")
        self._item(movie, "runtime", cand=c, actual=h["actual"], expected=h["expected"])

    # ============================================================== #
    #  Discovery                                                       #
    # ============================================================== #

    @staticmethod
    def _part_key(video):
        """(title-without-part-token, part_no) for a video, or (None, None)."""
        stripped, n = cleaner.split_part(video.stem)
        if n is None:
            return None, None
        return cleaner.rough_clean(stripped)[0].lower(), n

    def _folder_done(self, d):
        """Has Foyer already organised this folder?  Yes once its info/details were saved (a TMDB match) and it
        has artwork - two small checks, no listing of the folder, no network."""
        try:
            if not libmeta.has_details(libmeta.read_info(d)):
                return False
            pd = d / "metamedia" / "posters"
            return pd.is_dir() and any(True for _ in pd.iterdir())
        except OSError:
            return False

    def _find_movies(self):
        raw = []
        for f in sorted(self.root.iterdir()):
            if f.is_file() and cleaner.is_video(f.name):
                rt,yr,qu = cleaner.rough_clean(f.name)
                raw.append({"type":"loose_file","video_path":f,
                            "rough_title":rt or f.stem,"year":yr,"quality":qu})
        for d in sorted(self.root.iterdir()):
            if not d.is_dir() or d.name.startswith("."): continue      # (".foyer" = Foyer's own data)
            if self.only_new and self._folder_done(d):                 # (new films only: this one is finished)
                self.skipped += 1
                continue
            videos = sorted(f for f in d.iterdir() if f.is_file() and cleaner.is_video(f.name))
            if not videos: continue
            rt,yr,qu = cleaner.rough_clean(d.name)

            # A folder holding several files of ONE film (pt1/pt2, part 1/2, cd1/cd2)
            keys = [self._part_key(v) for v in videos]
            if len(videos) >= 2 and all(k[0] for k in keys) and len({k[0] for k in keys}) == 1:
                for v in videos:
                    vt,vy,vq = cleaner.rough_clean(cleaner.split_part(v.stem)[0])
                    raw.append({"type":"existing_folder","folder_path":d,"video_path":v,
                                "rough_title": rt or vt, "year": yr or vy, "quality": vq})
                continue

            vt,vy,vq = cleaner.rough_clean(videos[0].name)
            if not rt:
                rt,yr,qu = vt,vy,vq
            elif vy and yr and vy != yr and vt.lower() == rt.lower():
                # Same title, different year (e.g. folder "(2010) (copy)" holding
                # "...(2025).mp4"): the video file is the better witness.
                yr = vy
            elif vy and not yr and vt.lower() == rt.lower():
                yr = vy
            raw.append({"type":"existing_folder","folder_path":d,
                        "video_path":videos[0],"rough_title":rt or d.name,
                        "year":yr,"quality":qu})

        standalone, ep_groups = [], {}
        for m in raw:
            full = m["rough_title"]+" "+m["video_path"].name
            if cleaner.has_episode_pattern(full):
                titles = cleaner.get_series_search_titles(m["rough_title"])
                key    = titles[0].lower().strip() if titles else m["rough_title"].lower()
                ep_groups.setdefault(key,[]).append(m)
            else:
                standalone.append(m)

        # Several files that differ only by a part token (pt1 / part 2 / cd2) = ONE title
        part_groups, singles = {}, []
        for m in standalone:
            k, n = self._part_key(m["video_path"])
            if k:
                # Files in DIFFERENT folders are different movies, always.
                cont = str(m["folder_path"]) if m["type"] == "existing_folder" else ""
                part_groups.setdefault((cont, k), []).append(m)
            else:
                singles.append(m)

        result = list(singles)
        for (_cont, k), items in part_groups.items():
            years = {m["year"] for m in items if m.get("year")}
            if len(items) < 2 or len(years) > 1:   # 2010 vs 2011 = two films, not one
                result.extend(items); continue
            items.sort(key=lambda m: (self._part_key(m["video_path"])[1], m["video_path"].name))
            nums = [self._part_key(m["video_path"])[1] for m in items]
            if len(set(nums)) != len(nums):            # unreadable/duplicate -> by order
                nums = list(range(1, len(items) + 1))
            for m, n in zip(items, nums):
                m["part_no"] = n
            title = cleaner.rough_clean(cleaner.split_part(items[0]["video_path"].stem)[0])[0] or k
            fold  = next((m["rough_title"] for m in items if m["type"] == "existing_folder"), "")
            title = fold or title
            result.append({"type":"series","multipart":True,"episodes":items,
                           "rough_title":title,"search_titles":[title],
                           "year":next((m["year"] for m in items if m.get("year")),None)})

        for key, episodes in ep_groups.items():
            if len(episodes) >= 2:
                titles = cleaner.get_series_search_titles(episodes[0]["rough_title"])
                result.append({"type":"series","episodes":episodes,
                               "rough_title":titles[0] if titles else key,
                               "search_titles":titles,
                               "year":next((e["year"] for e in episodes if e.get("year")),None)})
            else:
                result.extend(episodes)
        return result

    # ============================================================== #
    #  Standalone processing (result pre-looked up)                   #
    # ============================================================== #

    def _process(self, movie, result, dry_run):
        rough,year,quality,mtype = (movie["rough_title"],movie.get("year"),
                                     movie.get("quality"),movie["type"])
        badge = "📂 NEW FOLDER" if mtype=="loose_file" else "📁 EXISTING"
        self.log(f"\n{badge}  {rough.strip()} ({year or '?'})")
        self.log(f"   Path: {movie['video_path']}")

        # Safety net: never rename on a match whose year disagrees with the
        # filename by more than a year (stops sequels/remakes being swapped).
        rejected = None
        if result and year and str(year).isdigit() and str(result.get("year") or "").isdigit() \
                and abs(int(year) - int(result["year"])) > 1 and id(movie) not in self._corr:
            self.log(f"   ⚠️  TMDB gave {result['title']} ({result['year']}) but the name says "
                     f"{year} — not trusting it, leaving names alone")
            rejected, result = result, None

        if result:
            tmdb_id = result["id"]; off_title = result["title"]
            off_year= result["year"]; movie_lang= result.get("original_language","en")
            self.log(f"   ✅ TMDB: {off_title} ({off_year})"
                     +(f"  [{movie_lang}]" if movie_lang!="en" else "")
                     +("  [TV entry]" if result.get("media_type")=="tv" else ""))
            if self._notes.get(id(movie)): self.log(f"   {self._notes[id(movie)]}")
            if self.thumb_cb: self.thumb_cb(result.get("thumb_url"))
            # Banner: prefer local metamedia/banners/, else TMDB backdrop
            self._send_banner(movie, result.get("backdrop_url"))
        else:
            if self._notes.get(id(movie)): self.log(f"   {self._notes[id(movie)]}")
            self.log("   ⚠️  No TMDB match — using as-is")
            self.report["flagged"].append(f"{rough} ({year})  |  {movie['video_path']}")
            self._item(movie, "year" if rejected else "nomatch", cand=rejected)
            off_title,off_year,tmdb_id,movie_lang = rough,year,None,"en"
            if self.thumb_cb: self.thumb_cb(None)
            if self.banner_cb: self.banner_cb(None)

        folder_name   = cleaner.build_folder_name(off_title, off_year)
        target_folder = self._unique_folder(folder_name, movie)
        media         = (result or {}).get("media_type", "movie")
        orig_names    = (movie["video_path"].name,
                         movie["folder_path"].name if mtype == "existing_folder" else "")
        marker        = ""
        if media == "tv":                      # TMDB lists it as a show: name it S01E0n
            marker = f"S01E{(cleaner.split_part(movie['video_path'].stem)[1] or 1):02d}"
        file_name     = cleaner.build_file_name(off_title,off_year,quality,
                                                movie["video_path"].suffix,episode_marker=marker)

        if mtype=="loose_file":
            self.log(f"   📁 CREATE  → {target_folder.name}/")
            self.log(f"   📄 RENAME  → {file_name}")
            if not dry_run:
                self._jmkdir(target_folder, exist_ok=True)
                self._jmove(movie["video_path"], target_folder/file_name)
                if movie.get("src_folder"):
                    src  = movie["src_folder"]
                    left = list(src.iterdir())
                    if left and all(f.is_file() and cleaner.is_trash_file(f.name) for f in left):
                        for f in left: self._jtrash(f)          # only junk left -> clear it
                    try: self._jrmdir(src)                      # succeeds only once empty
                    except OSError: pass
                else:
                    root_subs=[f for f in self.root.iterdir()
                               if f.is_file() and cleaner.is_subtitle(f.name)]
                    if root_subs: self._handle_subs(target_folder,dry_run,loose_subs=root_subs)
        elif mtype=="existing_folder":
            fp = movie["folder_path"]
            # "X (copy)" / "X (copy2)" are already de-duplicated names: leave them.
            _base = cleaner.build_folder_name(off_title, off_year)
            if fp.name.startswith(_base + " (copy"):
                target_folder = fp
            elif fp.name != target_folder.name:
                self.log(f"   📁 RENAME FOLDER → {target_folder.name}")
                if not dry_run:
                    try:
                        fp = self._jrename(fp, target_folder)
                        target_folder = fp
                    except OSError as e:
                        # Windows refuses a folder rename when the target already exists
                        # or something has the folder open.  Move the contents instead.
                        self.log(f"   ↪ Direct rename refused ({e.__class__.__name__}) — moving contents instead")
                        ok = self._merge_folder(fp, target_folder)
                        if ok:
                            movie["folder_path"] = target_folder
                            fp = target_folder
                        else:
                            self.log("   ⚠️  Could not move everything — leaving the folder as it is")
                            target_folder = fp
            else:
                target_folder = fp
            if movie["video_path"].name != file_name:
                self.log(f"   📄 RENAME FILE → {file_name}")
                if not dry_run:
                    cur = target_folder / movie["video_path"].name
                    if cur.exists():
                        try:
                            self._jrename(cur, target_folder / file_name)
                        except (PermissionError, OSError) as e:
                            self.log(f"   ⚠️  Cannot rename file — skipping: {e}")

        self._handle_subs(target_folder,dry_run)
        self._delete_trash(target_folder if not dry_run else
                           (movie.get("folder_path") or self.root), dry_run)

        if tmdb_id and not dry_run and target_folder.exists():
            imdb_id=tmdb_api.get_imdb_id(tmdb_id,self.cfg.get("tmdb_api_key",""),
                                         self._session,media)
            if imdb_id:
                _write_imdb_shortcut(target_folder,imdb_id,off_title)
                self.log(f"   🔗 IMDB → {imdb_id}")
        elif tmdb_id and dry_run:
            self.log("   🔗 [DRY RUN] Would create IMDB shortcut")

        if tmdb_id:
            self._handle_artwork(tmdb_id,target_folder,off_title,dry_run,
                                  movie_lang,orig_folder=movie.get("folder_path"),media=media)
            self._handle_library_data(tmdb_id,media,target_folder,dry_run)
        if not dry_run and orig_names[0] and target_folder.exists():
            # what the release was called, so "Fix match" can search for what you actually downloaded
            self._origins[target_folder.name] = {"file": orig_names[0], "folder": orig_names[1]}
        self.report["processed"].append(f"{off_title} ({off_year})")

    # ============================================================== #
    #  Series processing                                               #
    # ============================================================== #

    def _process_series(self, movie, result, dry_run):
        episodes = movie["episodes"]
        self.log(f"\n📺 SERIES  {movie['rough_title'].strip()}  [{len(episodes)} parts]")
        media = (result or {}).get("media_type", "movie")

        if result:
            tmdb_id=result["id"]; off_title=result["title"]
            off_year=result["year"]; movie_lang=result.get("original_language","en")
            self.log(f"   ✅ TMDB: {off_title} ({off_year})"
                     + ("  [TV entry]" if result.get("media_type") == "tv" else ""))
            if self._notes.get(id(movie)): self.log(f"   {self._notes[id(movie)]}")
            if self.thumb_cb: self.thumb_cb(result.get("thumb_url"))
            self._send_banner(movie, result.get("backdrop_url"))
        else:
            if self._notes.get(id(movie)): self.log(f"   {self._notes[id(movie)]}")
            self.log("   ⚠️  No verified match — leaving these files exactly as they are")
            self.report["flagged"].append(f"{movie['rough_title']} (series — not renamed)")
            self._item(movie, "nomatch")
            if self.thumb_cb: self.thumb_cb(None)
            if self.banner_cb: self.banner_cb(None)
            return

        folder_name   = cleaner.build_folder_name(off_title,off_year)
        target_folder = self.root/folder_name
        if not dry_run: self._jmkdir(target_folder, exist_ok=True)
        self.log(f"   📁 SERIES FOLDER → {target_folder.name}/")

        for i, ep in enumerate(episodes, 1):
            vp     = ep["video_path"]
            if movie.get("multipart"):
                n      = ep.get("part_no") or i
                marker = f"S01E{n:02d}" if media == "tv" else f"part{n}"
            else:
                marker = cleaner.extract_episode_marker(ep["rough_title"]+" "+vp.name)
            fname  = cleaner.build_file_name(off_title,off_year,ep.get("quality"),
                                              vp.suffix,episode_marker=marker)
            self.log(f"   📄 → {fname}")
            if not dry_run:
                self._jmove(vp, target_folder/fname)
                if ep["type"]=="existing_folder":
                    try: self._jrmdir(ep["folder_path"])
                    except OSError: pass

        if not dry_run:       # carry metamedia/subs/etc. along, then drop the emptied folders
            olds = {ep["folder_path"] for ep in episodes if ep["type"] == "existing_folder"
                    and ep["folder_path"].resolve() != target_folder.resolve()}
            for old in olds:
                try:
                    for item in list(old.iterdir()):
                        if not (target_folder / item.name).exists():
                            self._jmove(item, target_folder / item.name)
                    self._jrmdir(old)
                except OSError:
                    pass

        self._handle_subs(target_folder,dry_run)
        self._delete_trash(target_folder if not dry_run else self.root,dry_run)
        if tmdb_id and not dry_run and target_folder.exists():
            imdb_id=tmdb_api.get_imdb_id(tmdb_id,self.cfg.get("tmdb_api_key",""),
                                         self._session,media)
            if imdb_id: _write_imdb_shortcut(target_folder,imdb_id,off_title)
        if tmdb_id:
            self._handle_artwork(tmdb_id,target_folder,off_title,dry_run,movie_lang,
                                  media=media)
            self._handle_library_data(tmdb_id,media,target_folder,dry_run)
        self.report["processed"].append(f"{off_title} ({off_year})")

    # ============================================================== #
    #  Banner helper (local metamedia/banners/ first)                  #
    # ============================================================== #

    def _send_banner(self, movie, backdrop_url):
        if not self.banner_cb: return
        # Try local banner from metamedia/banners/
        orig = movie.get("folder_path")
        if orig:
            banner_dir = orig/"metamedia"/"banners"
            if banner_dir.exists():
                imgs = sorted(banner_dir.glob("banners*.jpg")) + \
                       sorted(banner_dir.glob("banners*.png"))
                if imgs:
                    self.banner_cb(str(imgs[0]))   # local file path
                    return
        self.banner_cb(backdrop_url)   # URL fallback

    # ============================================================== #
    #  Helpers                                                         #
    # ============================================================== #

    def _handle_subs(self, folder, dry_run, loose_subs=None):
        if not folder.exists() and not dry_run: return
        if loose_subs is None:
            try: loose_subs=[f for f in folder.iterdir()
                             if f.is_file() and cleaner.is_subtitle(f.name)]
            except (PermissionError,FileNotFoundError): return
        if not loose_subs: return
        subs_dir=folder/"Subs"
        if not subs_dir.exists():
            self.log("   📂 CREATE Subs/")
            if not dry_run: self._jmkdir(subs_dir)
        for srt in loose_subs:
            self.log(f"   📄 MOVE TO Subs/: {srt.name}")
            if not dry_run: self._jmove(srt, subs_dir/srt.name)

    def _unique_folder(self, folder_name, movie):
        base=self.root/folder_name
        if not base.exists(): return base
        own=movie.get("folder_path")
        if own and own.resolve()==base.resolve(): return base
        n=1
        while True:
            c=self.root/f"{folder_name} (copy{'' if n==1 else n})"
            if not c.exists(): return c
            n+=1

    def _delete_trash(self, folder, dry_run):
        if not folder or not folder.exists(): return
        for f in folder.iterdir():
            if f.is_file() and cleaner.is_trash_file(f.name):
                self.log(f"   🗑️  DELETE: {f.name}  |  {f}")
                if not dry_run: self._jtrash(f)

    # -- artwork amounts: raising a count in Settings tops up existing folders ------
    def _art_wanted(self):
        c = self.cfg
        return {"logos":       int(c.get("count_logos", 2)),
                "posters":     int(c.get("count_posters_fanart", 2)) + int(c.get("count_posters_tmdb", 4)),
                "backgrounds": int(c.get("count_backgrounds", 2)),
                "banners":     int(c.get("count_banners", 2))}

    @staticmethod
    def _art_files(d):
        try:
            return [f for f in d.iterdir() if f.is_file() and not f.name.startswith(".")]
        except OSError:
            return []

    def _art_requested(self, meta):
        try:
            return json.loads((meta / "artwork.json").read_text(encoding="utf-8")).get("requested", {})
        except Exception:
            return {}

    def _art_topups(self, meta, wanted):
        """Categories that exist but hold fewer images than Settings now asks for.
        (If we already asked for this amount and the sources had fewer, don't ask again.)"""
        req, out = self._art_requested(meta), {}
        for cat, n in wanted.items():
            d = meta / cat
            have = len(self._art_files(d)) if d.is_dir() else 0
            if have and have < n and req.get(cat) != n:
                out[cat] = (have, n)
        return out

    def _metamedia_complete_basic(self, meta):
        return all((meta/c).is_dir() and self._art_files(meta/c) for c in ("logos","posters","backgrounds"))

    def _metamedia_complete(self, meta, wanted=None):
        if not meta.exists(): return False
        for cat in ["logos","posters","backgrounds"]:
            d=meta/cat
            if not d.exists(): return False
            try:
                if not any(d.iterdir()): return False
            except OSError: return False
        return not self._art_topups(meta, wanted or self._art_wanted())

    def _top_up(self, cat_dir, category, urls, want):
        """Download only images we don't have yet (compared by content), up to `want` files."""
        have = self._art_files(cat_dir)
        def md5(f):
            try: return hashlib.md5(f.read_bytes()).hexdigest()
            except OSError: return None
        seen = {md5(f) for f in have}
        added = 0
        for url in urls:
            if len(have) + added >= want: break
            ext = Path(url.split("?")[0]).suffix or ".jpg"
            tmp = cat_dir / f".tmp_{category}{ext}"
            if not _download(url, tmp, retries=1, status_cb=self.dl_status, session=self._session):
                self.log(f"      ❌ Failed: {category} (top-up)")
                try: tmp.unlink()
                except OSError: pass
                continue
            h = md5(tmp)
            if h in seen:                       # already have this exact image
                try: tmp.unlink()
                except OSError: pass
                continue
            used = {f.stem for f in self._art_files(cat_dir)}
            i = 1
            while f"{category}{i}" in used: i += 1
            dest = cat_dir / f"{category}{i}{ext}"
            try:
                tmp.replace(dest)
            except OSError:
                continue
            seen.add(h); added += 1
            artsrc.record(cat_dir.parent, category, dest.name, url)
            self.log(f"      ➕ {category}/{dest.name}")
        return added

    def _handle_library_data(self, tmdb_id, media, folder, dry_run):
        """info.json + details.json (rating, description, cast ...) and the small poster/logo
        thumbnails the Library reads.  Missing, corrupt or outdated files are recreated."""
        if dry_run:
            self.log("   🧾 [DRY RUN] Would check info.json / details.json / thumbnails")
            return
        if not folder.exists():
            return
        try:
            r = libmeta.ensure_meta(folder, tmdb_id, media, self.cfg.get("tmdb_api_key", ""),
                                    self._session, (self.cfg.get("omdb_api_key") or "").strip())
            self.log({"ok": "   🧾 info + details complete — skipping",
                      "written": "   🧾 info.json + details.json saved",
                      "failed": "   ⚠️  Could not fetch rating/description (will retry next run)"}[r])
        except Exception as e:
            self.log(f"   ⚠️  info/details skipped: {e}")
        try:
            n = libmeta.ensure_thumbs(folder)
            self.log(f"   🖼  thumbnails: {n} created/repaired" if n else "   🖼  thumbnails complete — skipping")
        except Exception as e:
            self.log(f"   ⚠️  thumbnails skipped: {e}")

    def _handle_artwork(self, tmdb_id, movie_folder, movie_title,
                         dry_run, movie_lang="en", orig_folder=None, media="movie"):
        meta      =movie_folder/"metamedia"
        check_meta=(orig_folder/"metamedia") if (dry_run and orig_folder) else meta
        wanted = self._art_wanted()
        if self._metamedia_complete(check_meta, wanted):
            self.log("   🎨 metamedia/ complete — skipping"); return
        tops = self._art_topups(check_meta, wanted)
        if tops and check_meta.exists() and self._metamedia_complete_basic(check_meta):
            self.log("   🎨 Settings ask for more artwork — topping up: " +
                     ", ".join(f"{c} {a}→{b}" for c, (a, b) in tops.items()))
        elif check_meta.exists(): self.log("   🎨 Incomplete metamedia — fetching missing …")
        else:                     self.log("   🎨 Fetching artwork …")
        if dry_run:
            self.log("      [DRY RUN] Would create/complete metamedia/"); return

        n_logos=int(self.cfg.get("count_logos",2))
        n_pf   =int(self.cfg.get("count_posters_fanart",2))
        n_pt   =int(self.cfg.get("count_posters_tmdb",4))
        n_back =int(self.cfg.get("count_backgrounds",2))
        n_ban  =int(self.cfg.get("count_banners",2))
        fkey   =self.cfg.get("fanart_api_key","")
        tkey   =self.cfg.get("tmdb_api_key","")

        # fanart.tv is keyed by TMDB *movie* id; TV entries use TMDB images only
        artwork=(fanart_api.get_artwork(tmdb_id,fkey,movie_lang) if media=="movie"
                 else {"logos":[],"posters":[],"backgrounds":[],"banners":[]})
        if tkey:
            _img=tmdb_api.get_images_full(tmdb_id,tkey,movie_lang,self._session,media)
            tb,tp=_img["backdrops"],_img["posters"]
            if not artwork.get("logos"): artwork["logos"]=_img["logos"]
            artwork["posters"]=(artwork.get("posters",[])[:n_pf]+tp)[:n_pf+n_pt]
            if not artwork["backgrounds"]: artwork["backgrounds"]=tb

        errs0 = len(self.report["errors"])
        categories={
            "logos":      artwork.get("logos",[])[:n_logos],
            "posters":    artwork.get("posters",[])[:n_pf+n_pt],
            "backgrounds":artwork.get("backgrounds",[])[:n_back],
            "banners":    artwork.get("banners",[])[:n_ban],
        }
        for category,urls in categories.items():
            cat_dir=meta/category
            if cat_dir.exists():
                try:
                    if any(cat_dir.iterdir()):
                        have = len(self._art_files(cat_dir))
                        want = wanted[category]
                        if have < want and urls and self._art_requested(meta).get(category) != want:
                            n = self._top_up(cat_dir, category, urls, want)
                            self.log(f"      ✅ {category}/ topped up ({n} new)" if n else
                                     f"      ✅ {category}/ — no further images available")
                        else:
                            self.log(f"      ✅ {category}/ already downloaded")
                        continue
                except OSError: pass
            if not urls:
                note=" (fanart.tv only)" if category=="banners" else ""
                self.log(f"      ⏭️  No {category}{note}"); continue
            cat_dir.mkdir(parents=True,exist_ok=True)
            for i,url in enumerate(urls,1):
                ext =Path(url.split("?")[0]).suffix or ".jpg"
                dest=cat_dir/f"{category}{i}{ext}"
                ok  =_download(url,dest,retries=1,status_cb=self.dl_status,
                               session=self._session)
                if ok:
                    artsrc.record(meta, category, dest.name, url)
                    self.log(f"      ✅ {category}/{category}{i}{ext}")
                else:
                    self.log(f"      ❌ Failed: {category}{i}")
                    self.report["errors"].append(
                        f"{movie_title} — {category}{i}  |  {movie_folder}")
        if len(self.report["errors"]) == errs0: try_manifest = True
        else: try_manifest = False
        try:                                   # remember what we asked for, so a short source isn't re-queried forever
            if try_manifest:
                (meta / "artwork.json").write_text(json.dumps({"requested": wanted}), encoding="utf-8")
        except OSError:
            pass

    def _print_report(self):
        sep="="*58
        self.log(f"\n{sep}\n  SUMMARY\n{sep}")
        self.log(f"  ✅ Processed : {len(self.report['processed'])}")
        self.log(f"  ⚠️  Flagged   : {len(self.report['flagged'])}")
        self.log(f"  ❌ Errors    : {len(self.report['errors'])}")
        if self.report["flagged"]:
            self.log("\n  ⚠️  Needs manual review:")
            for i in self.report["flagged"]: self.log(f"    •  {i}")
        if self.report["errors"]:
            self.log("\n  ❌ Errors:")
            for i in self.report["errors"]: self.log(f"    •  {i}")
        self.log("")
