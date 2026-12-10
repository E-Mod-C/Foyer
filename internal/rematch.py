# 🎞️ Foyer

*Made by EMod — your film lobby: organize a drive of movies, then browse it like a streaming service.*

A cross-platform (Windows & Linux) GUI tool that cleans up messy DVD/movie drives:
organises loose video files into folders, strips junk tags from names, and
automatically fetches artwork from fanart.tv and TMDB.

---

## Requirements

- **Python 3.10+** (uses `str | None` union syntax)
- Tkinter (bundled with Python on Windows; on Linux: `sudo apt install python3-tk`)
- `requests` library (and `Pillow`, see `requirements.txt`)
- *Optional:* [ffmpeg](https://ffmpeg.org/download.html) (it provides `ffprobe`) - only needed for the runtime check on video formats other than MP4 / MKV / AVI
- *Optional:* a playback engine for the built-in player. On Windows Foyer downloads it for you the first time you press Play; see [Built-in player](#built-in-player)

---

## Installation

```bash
# 1. Clone / download the project folder

# 2. Install the one dependency
pip install -r requirements.txt

# 3. Run
python main.py
```

### Or: a real Windows program (Foyer.exe)

Double-click **`build_exe.bat`**. It needs Python 3.10+ (64-bit, with "tcl/tk" ticked in the installer) and
an internet connection the first time, and it does everything by itself:

1. makes a private build environment in `.build_env` (so the program only contains what Foyer uses),
2. builds `dist\Foyer\Foyer.exe` with PyInstaller (folder mode, about 1-3 minutes, 50-70 MB),
3. runs `Foyer.exe --selftest` and prints what it found: every module, Pillow, the HTTPS certificates, Tk,
   and the Python pieces the player engine needs. Any `FAIL` line means the build is incomplete.

Keep the **whole `Foyer` folder** together (not just the .exe); it can live anywhere, including your movie
drive. Right-click `Foyer.exe` for *Pin to taskbar*. Your settings, API keys and library data are not inside
that folder, so you can delete it and rebuild at any time, and nothing is lost. To update Foyer, replace the
source files and run `build_exe.bat` again. Afterwards `build`, `build_exe.log` and `.build_env` can be deleted.

- **Windows warns "Windows protected your PC"?** Click *More info* -> *Run anyway*. It appears for every program
  without a paid publisher certificate; the same message may show once for `build_exe.bat` itself.
- **Antivirus flags it?** Folder mode, no UPX packing and building on your own PC keep that rare. If it
  happens, restore the file and add the `Foyer` folder as an exception.
- **The player** still sets itself up from Settings -> Player the first time (it downloads about 30 MB), exactly
  as when running from source; a `libmpv-2.dll` placed next to `Foyer.exe` is found too.
- **Something wrong?** The packaged program has no console, so errors go to `%USERPROFILE%\.movie_organizer\foyer.log`
  (and if Foyer cannot even start you get a message saying so). `Foyer.exe --selftest` can be re-run at any time.

### One installer file (Foyer_Setup.exe): install on a PC, or portable on a USB drive

Double-click **`build_installer.bat`** (after `build_exe.bat`; it runs that first if needed). It uses Inno Setup,
a free installer maker, and offers to install it with winget if it is missing. The result is a single file,
`installer\Foyer_Setup.exe`, that you can copy to any 64-bit Windows PC. When it starts, the first page asks:

- **Install on this computer**: goes to `%LOCALAPPDATA%\Programs\Foyer` (or a folder you pick), adds a Start menu
  entry, an optional Desktop shortcut and an uninstaller. No administrator needed.
- **Portable**: copies Foyer into a folder or onto a USB drive you pick (it suggests the first USB stick it finds).
  Nothing is added to the PC: no shortcuts, no registry entries, no uninstaller. Run `Foyer.exe` from that folder on
  any PC; delete the folder to remove it.

Either way your library data (the `.foyer` folder, `%USERPROFILE%\.movie_organizer`) is never touched, so updating
or uninstalling loses nothing. Running a newer installer over an old copy replaces the program files. The player
engine and the qBittorrent login are stored per computer, so a portable copy asks for them once on each new PC.

---

## First-time setup

1. Click the **Settings** icon at the bottom of the left rail - it opens as a card over the app, like a movie's popup (Esc, the ✕ or a click outside closes it; the mouse wheel scrolls it from anywhere)
2. Enter your **TMDB API key**  
   → Get one free at: https://www.themoviedb.org/settings/api
3. Enter your **Fanart.tv API key** *(optional but recommended)*  
   → Get one free at: https://fanart.tv/api
4. Click **Save** — keys are stored in `.foyer/config.json` inside your movie folder (or `~/.movie_organizer/config.json` if you turn off portable settings)

---

## Usage

1. Open **Settings → Library**, click **Browse …**, select your USB drive / movie folder and press **Save** (the Organizer page shows the folder and has a **Change in Settings** button; on a first run the Home page's **Choose movie folder** button does the same job)
2. Click **🔍 Dry Run** to preview all planned changes (nothing is touched)
3. Review the log — check that movie titles look correct
4. Click **▶ Run** to apply everything for real
   Added a film or two later? Click **Run new** instead: it only organises what Foyer hasn't organised yet (new files, and folders without saved info and artwork) and skips everything else completely - nothing read, looked up or touched for the rest - so it takes seconds, not a rescan of the whole drive.

---

## What it does

| Action | Detail |
|--------|--------|
| Organise loose files | Moves each lone video file into its own folder |
| Clean names | Strips `[BLURAy]`, `[WEBRip]`, `x264`, `-YTS`, etc. |
| Folder name | `Movie Title (Year)/` |
| Video file name | `Movie Title (Year) 1080p.mkv` |
| Subtitles | `.srt` / `.sub` etc. moved into the movie folder |
| Spam images | Deletes `www.*.jpg` and similar watermark images |
| Video files | **Never** deleted — ever |
| Duplicate folders | Second copy gets `(copy)` suffix |
| TMDB verification | Rough name is searched on TMDB to confirm the real title |
| Fallback | If TMDB fails, tries broader searches; flags unmatched for review |
| Artwork | Downloads into `metamedia/logos`, `posters`, `backgrounds`, `banners` |
| Artwork source | fanart.tv first → TMDB fallback for posters/backgrounds |
| Banners | fanart.tv only; silently skipped if none found |
| Artwork retry | Failed download is retried once; then skipped and flagged |
| Skip existing | Folders that already have `metamedia/` are left untouched |
| Browse all artwork | Open a film, then **Media → Browse all artwork**: every fanart.tv + TMDB image (posters, backdrops, logos, banners, clear art, discs; fanart.tv backgrounds + thumbs and TMDB backdrops are all "Backdrops") with language filter; images you already have are tagged **Saved**; pick any others and **Download** them into `metamedia/` |
| Page transitions | Switching pages is one smooth slide: the new page is put in place and drawn completely first, while a still picture of the old page covers it; that picture then slides away (up when you go down the rail, down when you go up), uncovering the new page. The picture lives in a borderless window of its own that Windows composes above the app, so nothing real is dragged across the screen and nothing is left behind - no repeated or squashed copies of posters, whatever the window size. The picture is taken at the screen's real resolution, so it also lines up on Windows displays set to 125 % / 150 % / 175 % scaling (a plain screen grab came out magnified there, which is also what the blurred backdrop behind popups and the dark fade into the player use) |
| Rail + buttons | The left rail's pill and accent bar glide to the page you pick; icons brighten and swell on hover and dip when pressed; buttons fade into their hover colour and press in slightly |
| Portable settings | Foyer keeps its data (API keys, settings, My List / Watched, caches, undo journal) in a hidden **`.foyer`** folder inside your movie folder, so it follows the USB drive: plug it into another PC, pick the movie folder, and everything is loaded (an API key the drive lacks is filled in from that PC). Switch off in Settings → About to keep data on the PC (`~/.movie_organizer`). Keys are stored as plain text - keep the drive private. Revert still works if the drive gets a different letter |
| Settings card | Settings is an in-app card with the movie popup's look (blurred app behind, rounded top corners, slides up), not a separate window. The tab bar stays put while the page under it scrolls with the wheel - even with the pointer over the margin or the dimmed backdrop. A click outside closes it, unless you have unsaved changes (then the card nudges and says so) |
| About + icon | Settings → **About** shows the app, version and maker. The reel icon is used for the window, the taskbar and the top of the sidebar. On Windows, double-click `create_shortcut_windows.vbs` once to put a Foyer shortcut with the icon on your Desktop |
| Movie popup | Rounded card that runs to the bottom of the window; a small floating bar beside it jumps to **Top / More Like This / Media** (it lights up for the section you're in); File (type, quality, size, subtitles) and Collection rows in the facts |
| Hero glow | The floating hero card lifts off the page with a soft glow drawn from the artwork's own colours |
| Runtime sanity check | Before anything is renamed, Foyer reads each video's real length (straight from the file header for MP4/MKV/AVI, `ffprobe` for the rest) and compares it with the matched film's TMDB runtime. A file that is far off (default: 20 % and at least 15 min) is **held back untouched** - it catches wrong remakes and mislabeled files. Tune or switch off in Settings → Safety |
| Fix matches (teach it once) | Anything the run couldn't decide (no match, year disagrees, length doesn't fit) is listed under **Organizer → Fix matches**. Search TMDB, pick the right film - or confirm the current one (extended cut) - and Foyer remembers it in `.foyer/corrections.json`; the same file, or another release of it, is recognised on every later run with no look-up. The **Taught** tab lists and forgets lessons |
| Fix match (one film) | Foyer picked the wrong film? Open it in the Library and press the **⇄ Fix match** button (next to the folder button). The search is pre-filled with what the release was *originally* called (`The.Rage.2026.720p…`, not the wrong title it was renamed to), shows each candidate's length against the real file (✓ fits / ✗ doesn't), can include TV shows, and accepts a pasted themoviedb.org / imdb.com link or a `tt…` id. After you confirm, the folder and file are renamed, the old artwork and info are set aside in `.foyer/undo` (not deleted), the right ones are fetched, your My List / Watched marks move with the film, and the match is remembered so the same release is recognised next time. It does not touch **Revert Last Run** |
| A film is never filed as a TV show by alias | Web look-ups (Wikidata, Wikipedia, AI) can only land on a *film* for a standalone video file, and a file that is far longer than the TV episode it matched (a 100-minute film vs a 54-minute episode) is held back for **Fix matches** instead of being renamed `S01E01` |
| Missing-movie warning | Foyer keeps a manifest of the video files on the drive (`.foyer/manifest.json`). If a film vanishes - deleted, a USB hiccup, a different drive plugged in - a **big red banner** runs across the whole app and a report window opens. Renamed or moved films are recognised by a fingerprint, so tidying with the Organizer never raises a false alarm. **I removed it** tells Foyer to stop watching a film |
| Integrity check (deep verify) | **Organizer → Check library → Start deep verify** reads every file in full and compares a SHA-256 saved last time. A USB stick that silently flips bits (same size, same date, different bytes) is caught and flagged DAMAGED. Slow, but stoppable and resumable (oldest-verified files first) |
| Space view | The **Organizer** page shows free space on the drive at a glance. **Space view** adds the biggest files, exact duplicate copies and the same film in several versions, with how much removing them would free. It only shows - nothing is deleted |
| Built-in player | **Play** turns the whole Foyer window into the player, the way Netflix does (no pop-up): the page darkens, a one-second title screen (the film's backdrop and clear logo on a dark or light halo) emerges, then the film with a thin red seek line, hover time bubble, remaining time, volume, ±10 s, audio and subtitle pickers (subtitle files next to the film are found automatically), speed, fullscreen and a back arrow. **Hold Space** to watch faster (1.5× by default, changeable in Settings → Player); let go and it returns to normal. It **remembers where you stopped** and offers to continue, ticks the film off as Watched near the end, and plays split films (`Part 1`, `Part 2`...) back to back. Home gets a **Continue watching** row (second on the page) with a progress bar on each poster, a **Remove** checkbox under it, and films with under 15 minutes left drop off it by themselves. A film counts as started after a minute, and it is remembered even if the app is closed mid-film |
| Browse page (YTS) | Discover films to get, in the same poster rows as Home, filled from the YTS API (the address is **Settings → API keys → YTS API URL**, in case the site moves). Rows are built from your own library: **Recommended for you**, your favourite genres, **Because you watched …**, **More from** your favourite directors, then **Top rated**, **Best in 4K**, **Fan favourites** and **New releases**. The first row is **Top 100 · most seeded**: the 100 films with the most seeds on YTS (a film's seeds are its torrents' seeders added together), so they're the healthiest, fastest downloads. YTS doesn't always honour its own "sort by seeds", so Foyer also pulls the all-time most-downloaded films and ranks everything by the seeds the torrents report. Every other row holds 45-60 films (scroll sideways) and **films you already own are left out** of the rows (a row that has nothing new to offer is hidden); when you search, films you own still show, greyed. No film appears twice on the page (the row nearest the top gets first pick). The page loads fast: each row appears as soon as its first page of films arrives (top to bottom), and the extra pages that fill rows up to 45-60 films (up to five pages a row, to find enough films you don't own) arrive quietly afterwards. Answers are cached for six hours, so reopening costs no requests; even an expired cache is shown at once while it is refreshed in the background. **↻ Refresh** asks again. Click a film for its sheet (synopsis, cast, every quality, **Download**) |
| Downloads page (qBittorrent) | The last page in the sidebar shows what qBittorrent is downloading, as film posters. A poster starts **greyed out** and **fills with its own colours from the left** as the download progresses - the amount of colour is the percentage (also written in the middle). Same look as the other pages: big title with live status, a control row (**Pause all / Resume all / Remove finished**, **Sort**, **Show**, **Search**), a strip with live download / upload speed and a small speed graph, then a poster grid that glides when you scroll. Each card shows a speed or state chip (Downloading / Stalled / Queued / Paused / Seeding / Complete / Moving / Files missing / Error), title, quality, size, time left or seed ratio, and an **✓ In library** tag once the film is in your library. Buttons per card: **Pause / Resume** while it's coming, a **⋯** menu (Open folder, Open in my library, Copy magnet link, Re-check files). The sidebar icon carries a small badge with the number of active downloads, and a "Finished downloading" notice appears when one completes |
| Remove old torrent | When a film has fully arrived its card gets a white **Remove old torrent** button, with a small line under it saying what it will do (**Moves it to your library**, **Already in your library** or **Keeps your file**). It takes the torrent out of qBittorrent so it **stops seeding**, then **moves the film into the movie folder you chose in Settings → Library** and rescans the library, so it appears on the Movies page straight away. The torrent goes first (that lets go of the files so Windows allows the move). **Nothing is ever deleted or overwritten**: Foyer talks to qBittorrent through one function that always sends `deleteFiles=false` and only accepts the exact torrent ids of finished films; a film whose name already exists in your library is put beside it as `Name (2)`; and when the film is on another drive Foyer copies it into a hidden `.foyer-incoming-…` folder in the library, checks every file's size, moves it into place, and only then removes the original. If anything fails the film stays where it was and you get a message saying so. A film that is already inside your library, or whose files qBittorrent can't find, only has its torrent removed. While a film moves its card stays on the page with a progress figure. The **⋯** menu offers **Move to my library & remove torrent** and **Remove torrent only (the file stays where it is)**; **Settings → Downloads → Move finished films into my movie folder** turns the move off for good. There is no "delete files" button or menu entry anywhere. **Remove finished (n)** does the same for every finished film in view, after a confirmation that says which ones are moved |
| Download from Browse | With qBittorrent connected (Settings → **Downloads**), every quality tile on a Browse film sheet gets a **Download** button next to Magnet / .torrent. One click sends it to qBittorrent (tagged `Foyer`, into the folder you chose or qBittorrent's own); the button turns **Sent ✓**, and the poster and title are remembered so the Downloads page shows the right cover from the first second |
| Connecting qBittorrent | In qBittorrent: **Tools → Options → Web UI → Web User Interface (Remote control)**. In Foyer: **Settings → Downloads**, type the address (normally `http://localhost:8080`), user name and password, press **Test connection**, then Save. If qBittorrent is on this PC with "Bypass authentication for clients on localhost" ticked, user and password can stay empty. These details are kept in `~/.movie_organizer/qbittorrent.json` on **this computer only** (not on the movie drive). Foyer uses qBittorrent's own Web API directly (for pause / resume it tries the newer `stop` / `start` calls and falls back to the older `pause` / `resume`), so there is nothing extra to install |

---

## File structure after running

```
USB Drive/
└── The Dark Knight (2008)/
    ├── The Dark Knight (2008) 1080p.mkv
    ├── The Dark Knight (2008).srt
    └── metamedia/
        ├── logos/
        │   ├── logos1.png
        │   └── logos2.png
        ├── posters/
        │   ├── posters1.jpg
        │   └── ...  (up to 6)
        ├── backgrounds/
        │   ├── backgrounds1.jpg
        │   └── backgrounds2.jpg
        └── banners/
            ├── banners1.jpg
            └── banners2.jpg
```

---

## Built-in player

Foyer plays films itself using the **mpv** engine. Press Play and the whole app becomes the player (Back arrow or Esc returns you to
where you were). The way in is one smooth sequence: the page you were on darkens, the film's **title screen emerges** from the dark -
its backdrop across the whole window and its clear logo in the middle, on a dark halo behind a light logo or a light halo behind a
dark one - it stays for a second, then fades out into the film. (The engine is started while the screen is black, so nothing
stutters.) The fades are a see-through window changing its opacity, which the desktop blends itself - no full-window picture is rebuilt
per frame, so they run at the screen's refresh rate (where the desktop can't do see-through windows, Foyer falls back to drawing them itself).
**Hover or drag on the seek line and a small picture of the film at that spot floats above it**, with the time under it, like Netflix. The
pictures come from a second, hidden mpv that only jumps to the spot under the pointer and hands back a small frame (the nearest keyframe, which
is what makes it quick); it starts the first time you hover, keeps every picture it has made, and is stopped with the player. The controls sit at the bottom and tuck away after three seconds without the mouse moving. Speed, seek, volume and
track changes show as small, dark, translucent pills at the top of the picture, and the back arrow is drawn right on the film with a soft black halo (no box); on Windows a real, invisible window sits over it so the mouse pointer turns into a hand and the click is an ordinary one (the arrow itself is only a picture inside the video, which has nothing to click); the click is also matched against where mpv itself saw it, as a second chance, and "Continuing from 1:12:04 / Start over" is a
rounded prompt above the seek line.

**Windows (64-bit): it sets itself up.** The first time you press Play, Foyer asks whether to download the engine
(about 30 MB, ~120 MB on disk). Say yes and it fetches, checks and installs everything, then starts your film. The
same thing is under *Settings → Player → Get the player engine*. What it does:

- `python-mpv` (one small Python file) from pypi.org, checked against PyPI's published SHA-256
- `libmpv-2.dll` from the "mpv-dev" Windows build at github.com/shinchiro/mpv-winbuild-cmake (one of the builds
  mpv.io links to), checked against the SHA-256 GitHub publishes for the release file. If GitHub's API can't be
  reached, a pinned known-good release is used instead
- the `.7z` is unpacked with Windows' own `tar.exe`, or an installed 7-Zip, or - last resort - the official
  `7zr.exe` (pinned and checksummed)
- both land in `C:\Users\<you>\.movie_organizer\engine`. It's on the PC, not the movie drive, on purpose: it is
  native code, so Foyer doesn't run it from a drive that might be someone else's. Each PC downloads it once.
  Nothing outside that folder is touched (no registry, no PATH)

If a download ever fails, the window says why and offers *Try again* / *Open engine folder*. To set it up by hand
instead, put `libmpv-2.dll` (or `mpv-2.dll`) in that folder (or next to `main.py`, or `.foyer/engine`) and
`pip install python-mpv`.

**Linux / macOS:** install libmpv with your package manager (Linux: `sudo apt install libmpv2`) and
`pip install python-mpv`. VLC works too as a fallback: install VLC and `pip install python-vlc`.

*Settings → Player* also has **Hold Space to play at … × speed** (1.1 to 4, default 1.5), a switch for the title screen and a switch for
the scrub pictures.
The title screen needs the film's backdrop and logo (fetched with the rest of its artwork); without them it shows a black screen with the
title. It always waits until the film is actually ready.

*Settings → Player* shows which engine was found, with a **Check again** button, and lets you switch the built-in
player off (films then open in your normal player). Say "use my usual player" to the download offer, or have no
engine, and films open in your normal player as before.

| Key | Action |
|-----|--------|
| Space / click | Play / pause (tap) |
| Hold Space | Faster playback while held (default 1.5×) |
| ← → | Back / forward 10 s (Shift: 60 s, PgUp / PgDn: 5 min) |
| ↑ ↓ / mouse wheel | Volume |
| M | Mute |
| F / F11 / double-click | Fullscreen |
| Esc | Leave fullscreen, or close the player |
| Home | Back to the start |

Where you stopped is saved in `.foyer/userdata.json`, so it travels with the drive.

**Continue watching** (the second row on Home) lists films you've started. With **less than 15 minutes left** - the credits - a film
counts as finished: it's ticked off as Watched and leaves the row (for a very short film the limit is a fifth of its length, so a
20-minute short is finished with 4 minutes left). Playing it again starts from the beginning. Each poster in the row has a small
**Remove** checkbox; click it and Foyer asks whether to take the film off the list (it only forgets where you stopped; the film
itself is untouched).

---

## What lives in `.foyer`

`config.json` (keys + settings) · `userdata.json` (My List / Watched / where you stopped) · `corrections.json` (matches you taught) · `origins.json` (what each film was called when it arrived, so Fix match can search for that) ·
`pending.json` (what "Fix matches" is working on) · `manifest.json` (the integrity watch list) · caches and the undo journal.
Plug the drive into another PC and all of it comes with it.
(The qBittorrent address and login, the list of what you downloaded and its posters stay on the computer in `~/.movie_organizer`, because they belong to that computer's qBittorrent.)

---

## End-of-run report

After every run the log shows:

- ✅ How many movies were processed
- ⚠️ Movies that couldn't be matched on TMDB, or whose length doesn't fit (open **Fix matches**)
- ❌ Any artwork downloads that failed after retry
