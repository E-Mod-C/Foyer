"""
matcher.py — find the right TMDB entry (movie OR tv) and PROVE it before any rename.

 A  search BOTH TMDB movies and TV shows (top 5 each, with/without year)
 B  score every candidate by title similarity (title, original title, and TMDB
    alternative titles) plus year agreement; a candidate is only accepted at
    title-similarity >= 0.92
 C  if nothing is confident: ask the web (Wikidata / Wikipedia / TVmaze) what the
    title really is, and search TMDB for THAT
 D  still nothing: ask Gemini (Google-Search grounded) - optional, needs a key
 E  still nothing: REJECT.  Nothing is renamed on a guess.
"""
import re, unicodedata, difflib
import tmdb as T
import verify as V
import ai as AI

AUTO = 0.92          # title similarity needed to accept a candidate


_STOP = {"the", "a", "an", "of", "and", "in", "to"}


def _tokens(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return [w for w in re.sub(r"[^a-z0-9]+", " ", t).split() if w not in _STOP]


def fuzzy_same(q, name):
    """Typo-tolerant equality: same words (one-to-one), each within a small edit
    distance; numbers and short words must match exactly.  'Maze Runner sorch trials'
    == 'Maze Runner: The Scorch Trials', but 'Part 1' != 'Part 2'."""
    a, b = _tokens(q), _tokens(name)
    if not a or len(a) != len(b):
        return False
    free = list(b)
    for w in a:
        best = None
        for x in free:
            if w == x:
                best = x; break
            if w.isdigit() or x.isdigit() or min(len(w), len(x)) <= 3:
                continue
            if difflib.SequenceMatcher(None, w, x).ratio() >= 0.8:
                best = best or x
        if best is None:
            return False
        free.remove(best)
    return True


def _variants(q):
    """Shorter searches for a title that may contain a typo: drop trailing words, or one word."""
    w = q.split()
    out = []
    for n in range(len(w) - 1, 1, -1):
        out.append(" ".join(w[:n]))
    if len(w) > 2:
        for i in range(len(w)):
            out.append(" ".join(w[:i] + w[i + 1:]))
    return list(dict.fromkeys(v for v in out if v.lower() != q.lower()))[:8]


class Matcher:
    def __init__(self, cfg, session):
        self.key  = (cfg.get("tmdb_api_key") or "").strip()
        self.gem  = (cfg.get("gemini_api_key") or "").strip()
        self.s    = session
        self._ai_dead = None          # set to an error string once the AI key fails

    # ------------------------------------------------------------ helpers
    def _search(self, q, year):
        return (T.search_movie_candidates(q, year, self.key, self.s)
                + T._search_tv(q, year, self.key, self.s))

    def _collect(self, queries, year, into, rank):
        for q in queries[:3]:
            for qq in dict.fromkeys([q, T._normalize_vol(q)]):
                for c in self._search(qq, year):
                    k = (c["media_type"], c["id"])
                    if k not in into:
                        c["_rank"] = rank[0]; rank[0] += 1
                        into[k] = c

    @staticmethod
    def _year_adj(year, c):
        cy = c.get("year")
        if not (year and str(year).isdigit() and cy and str(cy).isdigit()):
            return 0.0
        d = abs(int(year) - int(cy))
        return 0.08 if d == 0 else (0.0 if d == 1 else -0.35)

    def _scored(self, queries, year, cands, prefer_tv, alts=None):
        rows = []
        for c in cands.values():
            names = [n for n in (c.get("title"), c.get("original_title")) if n]
            names += (alts or {}).get((c["media_type"], c["id"]), [])
            ns  = max((V.sim(q, n) for q in queries for n in names), default=0.0)
            adj = self._year_adj(year, c)
            tot = ns + adj + (0.03 if prefer_tv and c["media_type"] == "tv" else 0.0) \
                  - 0.001 * c.get("_rank", 0)
            rows.append((tot, ns, adj, c))
        rows.sort(key=lambda r: r[0], reverse=True)
        return rows

    @staticmethod
    def _accept(rows, movie_only=False):
        for tot, ns, adj, c in rows:
            if movie_only and c.get("media_type") == "tv":
                continue
            if ns >= AUTO and adj > -0.2:
                return c, ns
        return None, 0.0

    @staticmethod
    def _clean(c):
        return {k: v for k, v in c.items() if not k.startswith("_")}

    def _describe(self, rows):
        return "; ".join(f"“{c['title']}” ({c.get('year')}, {c['media_type']}) {ns:.2f}"
                         for _t, ns, _a, c in rows[:3]) or "no candidates at all"

    # ------------------------------------------------------------ main entry
    def match(self, queries, year, prefer_tv=False, info=None, deep=True, movie_only=False):
        """-> (result | None, note)

        movie_only: this is a standalone film file, not an episode.  A TV show may still win on a direct
        title match (the title is the evidence), but the web / AI stages, which work from *aliases*, may only
        land on a MOVIE - a Wikidata alias of a foreign series must never rename someone's film into it."""
        queries = [q for q in queries if q]
        if not queries or not self.key:
            return None, "⛔ No TMDB key / empty title"
        cands, rank = {}, [0]

        # A/B: direct search, year-aware first
        self._collect(queries, year, cands, rank)
        rows = self._scored(queries, year, cands, prefer_tv)
        c, ns = self._accept(rows)
        if c:
            return self._clean(c), f"🔎 Verified — title matches “{c['title']}” ({ns:.2f})"
        if year:
            self._collect(queries, None, cands, rank)
            rows = self._scored(queries, year, cands, prefer_tv)
            c, ns = self._accept(rows)
            if c:
                return self._clean(c), f"🔎 Verified — title matches “{c['title']}” ({ns:.2f})"

        # alternative / translated titles of the closest candidates
        alts = {}
        for _t, _ns, _a, cc in sorted(rows, key=lambda r: r[3].get("_rank", 0))[:4]:
            # TMDB often finds an entry *through* an alias, so its main title can look
            # nothing like the query - always check the first few hits' alternatives.
            alts[(cc["media_type"], cc["id"])] = T.alternative_titles(
                cc["id"], self.key, self.s, cc["media_type"])
        if alts:
            rows = self._scored(queries, year, cands, prefer_tv, alts)
            c, ns = self._accept(rows)
            if c:
                return self._clean(c), (f"🔎 Verified — “{queries[0]}” is a registered alternative "
                                        f"title of “{c['title']}” ({ns:.2f})")

        # typo tolerance: TMDB returns nothing for a misspelt word, so search shorter
        # variants and accept only a candidate whose WORDS all match (small typos allowed)
        fz = {}
        for q in queries[:2]:
            for v in _variants(q):
                for cc in self._search(v, None):
                    fz.setdefault((cc["media_type"], cc["id"]), cc)
        hits = []
        for k, cc in fz.items():
            names = [n for n in (cc.get("title"), cc.get("original_title")) if n]
            names += alts.get(k, [])
            if any(fuzzy_same(q, n) for q in queries for n in names) \
               and self._year_adj(year, cc) > -0.2:
                hits.append(cc)
        if hits:
            c = hits[0]
            return self._clean(c), (f"🔎 Verified (typo-tolerant) — “{queries[0]}” ≈ "
                                    f"“{c['title']}” ({c.get('year')})")

        if not deep:      # quick mode: TMDB title / alias evidence only
            return None, f"no confident TMDB title match (closest: {self._describe(rows)})"

        # C: what does the web say this title really is?
        reachable = False
        skipped = ""
        for q in queries[:3]:
            canon, ok = V.web_canonicals(q, self.s)
            reachable |= ok
            for name, src in canon:
                got = {}
                self._collect([name], year, got, [0])
                if year and not got:
                    self._collect([name], None, got, [0])
                r2 = self._scored([name], year, got, prefer_tv)
                c, ns = self._accept(r2, movie_only)
                if c:
                    return self._clean(c), (f"🔎 Verified via {src}: “{q}” is “{name}” → "
                                            f"TMDB “{c['title']}” ({ns:.2f})")
                if movie_only and not skipped:
                    t, _ns = self._accept(r2)
                    if t and t.get("media_type") == "tv":
                        skipped = (f" | the web link “{q}” → “{name}” only leads to the TV series "
                                   f"“{t['title']}”, which is not this film, so it was ignored")

        # D: AI with web grounding
        ai_note = ""
        if self.gem and not self._ai_dead:
            try:
                ans = AI.identify({**(info or {}), "guess": queries[0], "year": year},
                                  self.gem, self.s)
            except AI.AIError as exc:
                ans = None
                ai_note = f" | AI lookup failed: {exc}"
                if "key" in str(exc).lower() or "permission" in str(exc).lower():
                    self._ai_dead = str(exc)           # don't hammer a bad key
            if ans and str(ans.get("confidence", "")).lower() in ("high", "medium"):
                names = [n for n in (ans.get("title"), ans.get("original_title")) if n]
                ay    = str(ans.get("year") or "") or year
                got   = {}
                self._collect(names, ay, got, [0])
                if not got:
                    self._collect(names, None, got, [0])
                r3 = self._scored(names, ay, got, ans.get("type") == "tv" and not movie_only)
                c, ns = self._accept(r3, movie_only)
                if c:
                    tag = "web-grounded " if ans.get("grounded") else ""
                    return self._clean(c), (f"🤖 Identified by Gemini ({tag}{ans.get('confidence')}): "
                                            f"“{ans.get('title')}” ({ans.get('year')}, {ans.get('type')})"
                                            f" → TMDB “{c['title']}” ({c.get('year')}) — {ans.get('reason','')}")
                ai_note = (f" | Gemini said “{ans.get('title')}” ({ans.get('year')}) "
                           f"but TMDB has no matching entry")
            elif ans:
                ai_note = f" | Gemini was not confident ({ans.get('confidence')})"
        elif not self.gem:
            ai_note = " | tip: add a Gemini key in ⚙ Settings to let AI web-search these"

        web_note = "" if reachable else " (web sources unreachable)"
        return None, (f"⛔ No confident match for “{queries[0]}”{web_note}. Closest TMDB: "
                      f"{self._describe(rows)}{skipped}{ai_note}")
