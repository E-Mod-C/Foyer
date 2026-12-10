"""
media_info.py — how long is this video file?  (no ffmpeg needed for the common formats)

    duration_minutes(path) -> float | None

MP4 / M4V / MOV, MKV / WEBM and AVI are read directly from the file header (a few KB, instantly,
even over a slow USB).  Anything else - or a file those readers can't make sense of - is handed to
ffprobe if it is installed.  None means "couldn't tell"; callers then simply skip the check.
"""
import shutil
import struct
import subprocess
import sys
from pathlib import Path


# ── MP4 / MOV: moov > mvhd ──────────────────────────────────────────────────────────────────
def _mp4_seconds(f, size):
    pos = 0
    for _ in range(400):
        if pos + 8 > size:
            return None
        f.seek(pos)
        head = f.read(16)
        if len(head) < 8:
            return None
        box, kind = struct.unpack(">I4s", head[:8])
        hdr = 8
        if box == 1:                                  # 64-bit size
            if len(head) < 16:
                return None
            box, hdr = struct.unpack(">Q", head[8:16])[0], 16
        elif box == 0:                                # runs to the end of the file
            box = size - pos
        if box < hdr:
            return None
        if kind == b"moov":
            f.seek(pos + hdr)
            data = f.read(min(box - hdr, 8 * 1024 * 1024))
            i = data.find(b"mvhd")
            if i < 4:
                return None
            v = data[i + 4]
            base = i + 8
            if v == 1:
                ts, dur = struct.unpack(">IQ", data[base + 16: base + 28])
            else:
                ts, dur = struct.unpack(">II", data[base + 8: base + 16])
            return dur / ts if ts else None
        pos += box
    return None


# ── MKV / WebM: Segment > Info > Duration ───────────────────────────────────────────────────
def _vint(f, keep_marker=False):
    b = f.read(1)
    if not b:
        return None, 0
    first = b[0]
    n = 1
    mask = 0x80
    while n <= 8 and not (first & mask):
        n += 1
        mask >>= 1
    if n > 8:
        return None, 0
    rest = f.read(n - 1)
    if len(rest) != n - 1:
        return None, 0
    val = first if keep_marker else first & (mask - 1)
    for c in rest:
        val = (val << 8) | c
    if not keep_marker and val == (1 << (7 * n)) - 1:
        val = -1                                       # "unknown size"
    return val, n


def _mkv_seconds(f, size):
    ID_SEGMENT, ID_INFO, ID_SCALE, ID_DUR, ID_CLUSTER = 0x18538067, 0x1549A966, 0x2AD7B1, 0x4489, 0x1F43B675
    scale, dur = 1_000_000, None

    def walk(end, want):
        """Iterate children up to `end`; descend into ids in `want`."""
        nonlocal scale, dur
        while f.tell() < end:
            eid, _ = _vint(f, keep_marker=True)
            if eid is None:
                return
            esz, _ = _vint(f)
            if esz is None:
                return
            start = f.tell()
            stop = end if esz < 0 else start + esz
            if eid in want:
                walk(stop, want[eid] if isinstance(want[eid], dict) else {})
                if dur is not None:
                    return
            elif eid == ID_SCALE:
                scale = int.from_bytes(f.read(esz), "big")
            elif eid == ID_DUR:
                raw = f.read(esz)
                dur = struct.unpack(">f" if esz == 4 else ">d", raw)[0]
            elif eid == ID_CLUSTER:
                return                                  # media data starts: Info would have come first
            f.seek(stop)

    walk(size, {ID_SEGMENT: {ID_INFO: {}}})
    return dur * scale / 1e9 if dur else None


# ── AVI: hdrl > avih ──────────────────────────────────────────────────────────────────────
def _avi_seconds(f, size):
    f.seek(0)
    head = f.read(12 + 12 + 8 + 56)
    i = head.find(b"avih")
    if i < 0 or len(head) < i + 8 + 24:
        return None
    micro, = struct.unpack("<I", head[i + 8: i + 12])
    frames, = struct.unpack("<I", head[i + 8 + 16: i + 8 + 20])
    return micro * frames / 1e6 if micro and frames else None


# ── ffprobe fallback ────────────────────────────────────────────────────────────────────────
def _ffprobe_seconds(path):
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        kw = {"creationflags": 0x08000000} if sys.platform.startswith("win") else {}   # no console flash
        out = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(path)],
                             capture_output=True, text=True, timeout=25, **kw).stdout.strip()
        return float(out) if out and out != "N/A" else None
    except Exception:
        return None


def have_ffprobe():
    return shutil.which("ffprobe") is not None


def duration_seconds(path):
    p = Path(path)
    try:
        size = p.stat().st_size
        ext = p.suffix.lower()
        sec = None
        with open(p, "rb") as f:
            if ext in (".mp4", ".m4v", ".mov"):
                sec = _mp4_seconds(f, size)
            elif ext in (".mkv", ".webm"):
                sec = _mkv_seconds(f, size)
            elif ext == ".avi":
                sec = _avi_seconds(f, size)
        if sec and sec > 0:
            return float(sec)
    except Exception:
        pass
    sec = _ffprobe_seconds(p)
    return sec if sec and sec > 0 else None


def duration_minutes(path):
    s = duration_seconds(path)
    return s / 60.0 if s else None


def fmt_minutes(m):
    m = int(round(m))
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def runtime_off(actual, expected, pct=0.20, floor=15):
    """True when a file's length is too far from the film's runtime to be the same cut:
    at least `floor` minutes AND `pct` of the runtime apart (extended cuts usually stay inside)."""
    if not actual or not expected or expected < 5:
        return False
    return abs(actual - expected) >= max(floor, pct * expected)
