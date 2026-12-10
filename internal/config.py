"""
cleaner.py — Filename cleaning, episode detection, path sanitization.
"""

import re
from pathlib import Path

VIDEO_EXTENSIONS  = {".mp4",".mkv",".avi",".mov",".wmv",".m4v",
                     ".mpg",".mpeg",".flv",".ts",".divx",".vob",".webm"}
IMAGE_EXTENSIONS  = {".jpg",".jpeg",".png",".gif",".bmp",".webp",".tiff",".ico"}
TRASH_EXTENSIONS  = IMAGE_EXTENSIONS | {".txt",".nfo",".url",".htm"}

QUALITY_RE = re.compile(
    r"\b(2160p|4k|uhd|1080p|1080i|720p|720i|480p|480i|360p|hd|sd)\b",
    re.IGNORECASE)
YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")

# Episode / multi-part detection
EPISODE_RE = re.compile(
    r"\b[Ss]\d{1,2}[Ee]\d{1,2}\b|"   # S01E01
    r"\b[Ss]eason\s*\d+\b|"           # Season 1
    r"\b[Ee]pisode\s*\d+\b|"          # Episode 1
    r"\b[Pp]art\s*\d+\b|"             # Part 1
    r"\b[Ee]p\.?\s*\d+\b",            # Ep 1 / Ep. 1
    re.IGNORECASE)

_JUNK = "|".join([
    r"\[.*?\]",
    r"\b(?:BluRay|Blu-Ray|BDRip|BRRip|BDRemux|REMUX|BD)\b",
    r"\b(?:WEBRip|WEB-DL|WEB|WEBDL|HDRip|HDTV|AMZN|NF|HMAX|DSNP|ATVP|iT)\b",
    r"\b(?:DVDRip|DVD|DVDScr|DVDScreener|R5|SCR|CAM|TS|TELESYNC|HC)\b",
    r"\b(?:x264|x265|H264|H265|HEVC|AVC|XviD|DivX|VP9|AV1|H\.264|H\.265)\b",
    r"\b(?:AAC|AC3|DTS|DDP|DD5\.1|DDP5\.1|TrueHD|FLAC|MP3|Atmos|EAC3)\b",
    r"\b(?:PROPER|REPACK|EXTENDED|THEATRICAL|UNRATED|DC|DIRECTORS\.CUT)\b",
    r"\b(?:YIFY|YTS|RARBG|FGT|PSA|ETRG|EtHD|MkvCage|VPPV|GalaxyRG)\b",
    r"\b(?:10bit|10-bit|8bit|8-bit|HDR|HDR10|SDR|DoVi|DV)\b",
    r"-[A-Za-z0-9]{2,}$",
])
JUNK_RE = re.compile(_JUNK, re.IGNORECASE)

_TRASH_PATTERNS = [
    r"www\.",r"\byts",r"\byify",r"\brarbg",r"\beztv",
    r"proxies",r"status\.",r"read[\s._-]*me",r"\bsample\b",
]
TRASH_RE = re.compile("|".join(_TRASH_PATTERNS), re.IGNORECASE)


# ------------------------------------------------------------------ #
#  Episode helpers                                                     #
# ------------------------------------------------------------------ #

# A bare "Part 1" / "Part 2" is NOT a series: Deathly Hallows Part 1 and Part 2
# are two separate films.  Only S01E01 / Season / Episode / Ep markers group files.
SERIES_RE = re.compile(
    r"\b[Ss]\d{1,2}[Ee]\d{1,2}\b|\b[Ss]eason\s*\d+\b|"
    r"\b[Ee]pisode\s*\d+\b|\b[Ee]p\.?\s*\d+\b")

# "pt1", "pt 2", "part1", "cd2", "disc 1" ... also the common typo "ptl" (pt + L/I = 1)
PART_TOKEN_RE = re.compile(
    r"[\s._\-]*\b(?:pt|part|cd|disc|disk)[\s._\-]*(\d{1,2}|[il])(?![A-Za-z0-9])", re.IGNORECASE)

def split_part(text: str):
    """'Zwei Weihnachtsmänner pt2' -> ('Zwei Weihnachtsmänner', 2);  no token -> (text, None)."""
    m = PART_TOKEN_RE.search(text)
    if not m:
        return text, None
    g = m.group(1)
    return (text[:m.start()] + text[m.end():]).strip(" ._-"), (int(g) if g.isdigit() else 1)

def has_episode_pattern(text: str) -> bool:
    return bool(SERIES_RE.search(text))

def extract_episode_marker(text: str) -> str:
    """Return the first episode/part code found, e.g. 'S01E01' or 'Part 1'."""
    m = EPISODE_RE.search(text)
    return m.group(0).strip() if m else ""

def get_series_search_titles(rough_title: str) -> list[str]:
    """
    For a title containing an episode marker return candidate series names
    to try against TMDB, in order of specificity.
    e.g. "Two Santas S01E01 Zwei Weihnachtsmänner Part 1"
      → ["Two Santas", "Zwei Weihnachtsmänner", "Two Santas Zwei Weihnachtsmänner"]
    """
    m = EPISODE_RE.search(rough_title)
    if not m:
        return [rough_title]
    before = rough_title[:m.start()].strip(" .-_")
    after_raw = rough_title[m.end():]
    after = EPISODE_RE.sub("", after_raw).strip(" .-_")
    titles = []
    for t in [before, after, f"{before} {after}".strip()]:
        if t and t not in titles:
            titles.append(t)
    return titles


# ------------------------------------------------------------------ #
#  Windows path sanitizer                                              #
# ------------------------------------------------------------------ #

def sanitize_for_path(name: str) -> str:
    name = name.replace(": ", " - ").replace(":", " -")
    name = re.sub(r'[<>"/\\|?*]', "", name)
    return name.strip()


# ------------------------------------------------------------------ #
#  Parsing                                                             #
# ------------------------------------------------------------------ #

def extract_quality(text: str) -> str | None:
    m = QUALITY_RE.search(text)
    if not m:
        return None
    q = m.group(1).lower()
    return {"4k":"2160p","uhd":"2160p","hd":"1080p","sd":"480p"}.get(q, q)

def rough_clean(filename: str) -> tuple[str, str | None, str | None]:
    # Only strip a REAL file extension.  Folder names like "Guardians of the
    # Galaxy Vol. 3 (2023)" contain a dot, and Path().suffix would wrongly treat
    # ". 3 (2023)" as an extension and drop the volume number and year.
    _suffix = Path(filename).suffix.lower()
    _known  = VIDEO_EXTENSIONS | TRASH_EXTENSIONS | {".srt",".sub",".ass",".ssa",".vtt"}
    stem    = Path(filename).stem if _suffix in _known else filename
    quality = extract_quality(stem)
    s       = re.sub(r"[._]", " ", stem)
    year_candidates = [(m.group(1), m.start()) for m in YEAR_RE.finditer(s)
                       if 1920 <= int(m.group(1)) <= 2030]
    quality_match   = QUALITY_RE.search(s)
    chosen_year = None
    cutoff      = len(s)
    for yr_str, pos in year_candidates:
        candidate = s[:pos]
        candidate = JUNK_RE.sub(" ", candidate)
        candidate = re.sub(r"\[.*?\]|\(.*?\)", " ", candidate)
        candidate = re.sub(r"[\(\[\s]+$", "", candidate)
        candidate = " ".join(candidate.split()).strip(" .-_")
        if candidate:
            chosen_year, cutoff = yr_str, pos
            break
    if quality_match:
        cutoff = min(cutoff, quality_match.start())
    if chosen_year is None and year_candidates:
        chosen_year = year_candidates[-1][0]
    title = s[:cutoff]
    title = JUNK_RE.sub(" ", title)
    title = re.sub(r"\[.*?\]|\(.*?\)", " ", title)
    title = re.sub(r"[\(\[\s]+$", "", title)
    title = " ".join(title.split()).strip(" .-_")
    return title, chosen_year, quality

def build_folder_name(title: str, year: str | None) -> str:
    return sanitize_for_path(f"{title} ({year})" if year else title)

def build_file_name(title: str, year: str | None,
                    quality: str | None, ext: str,
                    episode_marker: str = "") -> str:
    base = build_folder_name(title, year)
    if episode_marker:
        base = f"{base} - {episode_marker}"
    if quality:
        base = f"{base} {quality}"
    return sanitize_for_path(base) + ext


# ------------------------------------------------------------------ #
#  File classification                                                 #
# ------------------------------------------------------------------ #

def is_trash_file(filename: str) -> bool:
    p    = Path(filename)
    name = p.name.lower()
    ext  = p.suffix.lower()
    if "imdb" in name:
        return False
    if ext in VIDEO_EXTENSIONS or ext in {".srt",".sub",".ass",".ssa",".vtt"}:
        return False
    return bool(TRASH_RE.search(name))

def is_video(filename: str) -> bool:
    return Path(filename).suffix.lower() in VIDEO_EXTENSIONS

def is_subtitle(filename: str) -> bool:
    return Path(filename).suffix.lower() in {".srt",".sub",".ass",".ssa",".vtt"}
