# Foyer

**Your film lobby: organise a drive of movies, then browse it like a streaming service.** 

Foyer is a desktop app for people who keep their films as files on a hard drive or USB stick. Point it at a messy movie folder and it tidies the names, fetches posters, backgrounds and logos, and turns the drive into a Netflix-style library you can browse, search and play. It can also help you find new films (Browse) and watch what is downloading (Downloads).

*Made by EMod. Windows is the main target; it also runs from source on Linux.*

<!-- Add screenshots here, e.g. ![Home](docs/home.png) ![Movie popup](docs/popup.png) ![Browse](docs/browse.png) -->

---

## Contents

- [What Foyer does](#what-foyer-does)
- [Download and install](#download-and-install)
- [First-time setup](#first-time-setup)
- [Using Foyer](#using-foyer)
- [Feature tour](#feature-tour)
- [Safety: what Foyer will and will not do to your files](#safety-what-foyer-will-and-will-not-do-to-your-files)
- [Where your data lives](#where-your-data-lives)
- [Run from source](#run-from-source)
- [Build Foyer.exe and the installer yourself](#build-foyerexe-and-the-installer-yourself)
- [Project structure](#project-structure)
- [Troubleshooting and FAQ](#troubleshooting-and-faq)
- [Credits and disclaimer](#credits-and-disclaimer)
- [License](#license)

---

## What Foyer does

| Part | In one line |
|------|-------------|
| **Organizer** | Cleans up a movie folder: one folder per film, tidy names, junk removed, artwork downloaded. |
| **Library** (Home, Movies, My List, Collections) | A poster-wall front end for your own films, with a movie popup, franchises and recommendations. |
| **Built-in player** | Plays your films inside the Foyer window (mpv), remembers where you stopped, and shows *Continue watching*. |
| **Browse** | Discover films you do not have yet (YTS), with rows built from your own taste. |
| **Downloads** | Shows what qBittorrent is downloading as filling-in posters, and moves finished films into your library. |
| **Fix match** | Teach Foyer the right film when it guessed wrong; it remembers. |
| **Safety net** | Dry run, undo, runtime sanity check, missing-film warning and a deep integrity check. |

---

## Download and install

Go to the **[Releases](../../releases)** page and download **`Foyer_Setup.exe`**. It is a single standalone file: nothing else is needed on the PC (no Python, no extra files).

Run it and pick one of two options on the first page:

### Install on this computer

Installs Foyer like a normal Windows program:

- program files go to `%LOCALAPPDATA%\Programs\Foyer` (or a folder you choose), so **no administrator rights are needed**
- adds a **Start menu** entry and an optional **Desktop shortcut**
- adds an entry in Windows **Installed apps** with an **uninstaller**

### Portable (folder or USB drive)

Copies everything into **one `Foyer` folder** on the folder or USB drive you pick (the installer suggests the first USB stick it finds):

- nothing is added to the PC: no shortcuts, no registry entries, no uninstaller
- run `Foyer.exe` from that folder on any 64-bit Windows PC
- to remove it, delete the folder

### Good to know

- **Windows SmartScreen** may say *"Windows protected your PC"* the first time, because the installer is not signed with a paid publisher certificate. Click **More info → Run anyway**.
- Installing, updating or uninstalling **never touches your library data** (see [Where your data lives](#where-your-data-lives)). Running a newer installer over an old copy simply replaces the program files.
- The **player engine** and the **qBittorrent login** are stored per computer, so a portable copy asks for them once on each new PC.
- Requires **64-bit Windows**. Linux and macOS users can [run from source](#run-from-source).

---

## First-time setup

Foyer needs a free **TMDB API key** to look films up. Everything else is optional.

1. Open **Settings → API keys**.
2. Paste your **TMDB API key** (free: <https://www.themoviedb.org/settings/api>).
3. *(Recommended)* Paste a **fanart.tv API key** for more artwork (free: <https://fanart.tv/api>).
4. *(Optional)* OMDb and Gemini keys give extra fallback look-ups for hard-to-match titles.
5. Press **Save**.

Keys are stored as plain text in your Foyer data folder (see below), so keep the drive private.

Then choose your library: **Settings → Library → Browse…**, select your movie folder (for example `I:\movies`), and Save. On a first run the Home page also has a **Choose movie folder** button.

---

## Using Foyer

### 1. Organise a messy folder

1. Go to the **Organizer** page. It shows your movie folder and its free space (change the folder in **Settings → Library**).
2. Press ** Dry Run**. Nothing is touched; the log lists every planned change.
3. Read the log. Check the titles look right.
4. Press ** Run** to apply it.
5. Added a film later? Press **Run new**. It only handles what Foyer has not organised yet and skips everything else, so it takes seconds.

What a run does:

| Action | Detail |
|--------|--------|
| One folder per film | Each loose video file is moved into its own folder. |
| Clean names | Strips tags such as `[BluRay]`, `[WEBRip]`, `x264`, `-YTS`. |
| Naming | Folder `Movie Title (Year)/`, file `Movie Title (Year) 1080p.mkv`. |
| Subtitles | `.srt`, `.sub` etc. are moved into the film's folder. |
| Spam images | Watermark images like `www.*.jpg` are deleted. |
| Verification | The rough name is searched on TMDB to confirm the real title and year; broader searches are tried if that fails; anything unmatched is flagged for review. |
| Artwork | Downloaded into `metamedia/` (`logos`, `posters`, `backgrounds`, `banners`): fanart.tv first, TMDB as fallback. A failed download is retried once, then skipped and flagged. |
| Existing work | Folders that already have `metamedia/` are left alone. |

### 2. Browse your library

**Home** shows a poster wall with a *Continue watching* row, recommendations and your genres. **Movies** lists everything, **My List** holds films you saved or marked Watched, and **Collections** groups franchises. Click a film for its popup: synopsis, cast, file details (type, quality, size, subtitles), *More like this*, and a **Media** section.

### 3. Watch

Press **Play**. The whole Foyer window becomes the player (no pop-up). It remembers where you stopped and offers to continue, marks the film Watched near the end, and plays split films (`Part 1`, `Part 2`) back to back. **Hold Space** to watch faster (1.5× by default, changeable in Settings → Player).

### 4. Fix a wrong match

If Foyer picked the wrong film, open it and press **⇄ Fix match**. Search TMDB (or paste a themoviedb.org / imdb.com link or a `tt…` id), pick the right film, and confirm. Foyer renames the folder and file, sets the old artwork aside in `.foyer/undo` (not deleted), fetches the right ones, moves your My List / Watched marks, and **remembers the correction** so the same release is recognised next time.

Anything a run could not decide is listed under **Organizer → Fix matches**, where you can resolve it in bulk. The **Taught** tab lists and forgets lessons.

---

## Feature tour

### Browse (YTS)

Discover films to get, in the same poster rows as Home, filled from the YTS API (the address is **Settings → API keys → YTS API URL**, in case the site moves).

- Rows are built from **your own library**: *Recommended for you*, your favourite genres, *Because you watched…*, *More from* your favourite directors, then *Top rated*, *Best in 4K*, *Fan favourites* and *New releases*.
- The first row is **Top 100 · most seeded**: the 100 films with the most seeds, so they are the healthiest, fastest downloads. A film's seeds are its torrents' seeders added together. YTS does not always honour its own "sort by seeds", so Foyer also pulls the most-downloaded films and ranks everything by the reported seeds itself.
- Every other row holds 45–60 films (scroll sideways).
- **Films you already own are left out** of the rows. When you search, films you own still show, greyed out.
- No film appears twice on the page (the row nearest the top gets first pick).
- Loads fast: each row appears as soon as its first page arrives; the rest fills in quietly. Answers are cached for six hours, and even an expired cache is shown at once while it refreshes. **↻ Refresh** asks again.
- Click a film for its sheet: synopsis, cast, every quality, and **Download**.

### Downloads (qBittorrent)

The last page in the sidebar shows what qBittorrent is downloading, as film posters. A poster starts **greyed out** and **fills with colour from the left** as the download progresses.

- A control row (**Pause all / Resume all / Remove finished**, **Sort**, **Show**, **Search**), live download/upload speed with a small graph, and a poster grid.
- Each card has a state chip (Downloading, Stalled, Queued, Paused, Seeding, Complete, Moving, Files missing, Error), size, time left or seed ratio, and an **✓ In library** tag once the film is in your library.
- A badge on the sidebar icon shows the number of active downloads, and a notice appears when one finishes.
- From a Browse film sheet, the **Download** button sends a quality straight to qBittorrent (tagged `Foyer`).

**Connecting qBittorrent**

1. In qBittorrent: **Tools → Options → Web UI → Web User Interface (Remote control)** and enable it.
2. In Foyer: **Settings → Downloads**, enter the address (normally `http://localhost:8080`), username and password, press **Test connection**, then Save. If qBittorrent is on this PC with *Bypass authentication for clients on localhost* ticked, username and password can stay empty.

The login is kept in `~/.movie_organizer/qbittorrent.json` on **this computer only**, never on the movie drive. Foyer uses qBittorrent's own Web API directly, so nothing extra needs installing.

**Remove old torrent.** When a film has fully arrived, its card gets a **Remove old torrent** button. It removes the torrent from qBittorrent (so it stops seeding), then **moves the film into your movie folder** and rescans the library, so it appears on the Movies page straight away. You can turn the move off in **Settings → Downloads → Move finished films into my movie folder**. See the [safety section](#safety-what-foyer-will-and-will-not-do-to-your-files) for what is guaranteed.

### Built-in player

Plays films inside Foyer with a thin red seek line, hover time bubble, remaining time, volume, ±10 s, audio and subtitle pickers (subtitle files next to the film are found automatically), speed, fullscreen and a back arrow. Home gets a **Continue watching** row with a progress bar on each poster.

The engine is **mpv** (VLC is used as a fallback). On Windows Foyer **downloads it for you** the first time you press Play, or from **Settings → Player** (about 30 MB, checked against published checksums). You can also place `libmpv-2.dll` next to `Foyer.exe`.

### Artwork browser

Open a film, then **Media → Browse all artwork**: every fanart.tv and TMDB image (posters, backdrops, logos, banners, clear art, discs) with a language filter. Images you already have are tagged **Saved**; pick others and **Download** them into `metamedia/`.

### Recommendations and franchises

Foyer builds recommendations from the genres and directors of films you own and mark, groups sequels into collections, and uses the same taste profile for the Browse rows.

### Look and feel

Dark and light themes with a chosen accent colour (**Settings → Appearance**), a left rail whose highlight glides to the page you pick, smooth page transitions, a Settings card that slides up over a blurred app, and a movie popup with a soft glow taken from the artwork's own colours.

---

## Safety: what Foyer will and will not do to your files

Foyer touches files on a drive you care about, so it is built to be cautious.

- **Video files are never deleted. Ever.**
- **Dry Run** shows every planned change before anything happens, and **Revert Last Run** undoes the last organise.
- **Runtime sanity check.** Before renaming, Foyer reads each video's real length and compares it with the matched film's TMDB runtime. A file far off (default 20 % and at least 15 minutes) is **held back untouched**. This catches wrong remakes and mislabelled files. Tune or switch off in **Settings → Safety**.
- **Duplicates** get a `(copy)` suffix rather than overwriting.
- **Fix match** sets old artwork and info aside in `.foyer/undo` instead of deleting it.
- **Missing-film warning.** Foyer keeps a manifest of your video files. If a film vanishes (deleted, a USB hiccup, a different drive plugged in), a big red banner runs across the app and a report opens. Renamed or moved films are recognised by a fingerprint, so tidying never causes a false alarm.
- **Integrity check (deep verify).** **Organizer → Check library → Start deep verify** reads every file in full and compares a SHA-256 saved last time, catching a USB stick that silently flips bits. It is slow but stoppable and resumable.
- **Space view** shows the biggest files, exact duplicates and multiple versions of a film, and how much removing them would free. It **only shows**; it never deletes.
- **Downloads never delete or overwrite anything.** Foyer talks to qBittorrent through one function that **always sends `deleteFiles=false`** and only accepts exact torrent ids of finished films. There is no "delete files" button or menu entry anywhere. When moving a finished film into your library: a name that already exists gets `Name (2)` beside it; on another drive Foyer copies into a hidden `.foyer-incoming-…` folder, checks every file's size, moves it into place, and only then removes the original; if anything fails the film stays where it was and you are told.
- A film is never filed as a **TV show by alias**: a file far longer than the TV episode it matched is held back for Fix matches instead of being renamed `S01E01`.

---

## Where your data lives

| What | Where |
|------|-------|
| Settings, API keys, My List / Watched, caches, corrections, undo journal, manifest | `.foyer\` (hidden) **inside your movie folder**, so it follows the USB drive. Plug the drive into another PC, pick the folder, and everything is back. |
| Same data, if you turn "portable settings" off | `%USERPROFILE%\.movie_organizer` (Settings → About) |
| A small pointer to the last movie folder | `%USERPROFILE%\.movie_organizer\boot.json` |
| qBittorrent login | `%USERPROFILE%\.movie_organizer\qbittorrent.json` (this PC only, never on the drive) |
| Player engine (downloaded) | `%USERPROFILE%\.movie_organizer\engine` |
| Packaged-app log | `%USERPROFILE%\.movie_organizer\foyer.log` |

Because none of this is inside the program folder, you can reinstall, update or delete Foyer without losing your library data.

---

## Run from source

Requirements: **Python 3.10+**, Tkinter (bundled on Windows; on Linux `sudo apt install python3-tk`), and the packages in `requirements.txt` (`requests`, `Pillow`).

```bash
git clone https://github.com/YOUR-USERNAME/foyer.git
cd foyer
pip install -r requirements.txt
python main.py
```

On Windows you can double-click `launch_windows.vbs` to start without a terminal window, or `create_shortcut_windows.vbs` once to put a Foyer shortcut on your Desktop. On Linux use `launch_linux.sh`.

*Optional:* [ffmpeg](https://ffmpeg.org/download.html) (for `ffprobe`) is only needed for the runtime check on video formats other than MP4, MKV and AVI. The player engine is optional too; on Windows Foyer fetches it for you, on Linux/macOS install `python-mpv` and libmpv.

---

## Build Foyer.exe and the installer yourself

You need a Windows PC with **Python 3.10 or newer (64-bit, with "tcl/tk and IDLE" ticked)** and an internet connection the first time.

### 1. Build the program: `build_exe.bat`

Double-click **`build_exe.bat`**. It:

1. creates a private build environment in `.build_env` (so the program contains only what Foyer uses),
2. builds `dist\Foyer\Foyer.exe` with PyInstaller (folder mode, roughly 50–70 MB),
3. runs `Foyer.exe --selftest`, which checks that every module, Pillow, the HTTPS certificates, Tk and the Python pieces the player engine needs are really inside the build. Any `FAIL` line means the build is incomplete.

`Foyer.exe` needs the whole `Foyer` folder beside it (`_internal`), so always keep them together.

### 2. Build the single-file installer: `build_installer.bat`

Double-click **`build_installer.bat`**. It packs `dist\Foyer` into **`installer\Foyer_Setup.exe`** using [Inno Setup](https://jrsoftware.org/isinfo.php) (free; version 6.3 or newer). If Inno Setup is missing, the script offers to install it with `winget`. If `dist\Foyer` does not exist yet, it runs `build_exe.bat` first. If you change Foyer's code later, run `build_exe.bat` again before `build_installer.bat`.

The installer script is `Foyer.iss`; the PyInstaller recipe is `Foyer.spec`.

### Notes

- Both scripts write a log (`build_exe.log`, `build_installer.log`) next to themselves. If something fails, the last lines are shown and the log has the details.
- The packaged app has no console, so its errors go to `%USERPROFILE%\.movie_organizer\foyer.log`, and a startup failure shows a message that says so. `Foyer.exe --selftest` can be run at any time.
- After building you can delete `build`, `.build_env` and the logs; keep `dist` and `installer`.
- The release `.exe` is **unsigned**, hence the SmartScreen prompt. Removing it needs a paid code-signing certificate.

---

## Project structure

```
main.py             the app window and every page
home.py             Home page and rows
browse.py           Browse page (YTS rows, search, loading)
ytsapi.py           YTS client (rate limiting, retries, cache)
ytssheet.py         the film sheet in Browse
downloads.py        Downloads page (qBittorrent)
qbt.py              qBittorrent Web API client
intake.py           moving finished downloads into the library
organizer.py        the folder organiser
matcher.py          title / year matching
tmdb.py, fanart.py  metadata and artwork sources
artsrc.py, artbrowser.py   artwork browsing
rematch.py          Fix match
corrections.py      remembered corrections
integrity.py, verify.py    manifest, missing-film warning, deep verify
player.py           built-in player (mpv / VLC)
enginesetup.py      one-click player engine setup (Windows)
libmeta.py, userdata.py, franchises.py   library data, My List, collections
paths.py, config.py where Foyer keeps its data
theme.py            look and feel, icons
packaged.py         support code for the packaged .exe (log, crash dialog, self-test)
Foyer.spec          PyInstaller recipe
Foyer.iss           Inno Setup installer script
build_exe.bat       builds dist\Foyer\Foyer.exe
build_installer.bat builds installer\Foyer_Setup.exe
assets/             icon files
```

After an organise run, a film folder looks like this:

```
Movie Title (Year)/
├── Movie Title (Year) 1080p.mkv
├── Movie Title (Year).srt
└── metamedia/
    ├── logos/
    ├── posters/
    ├── backgrounds/
    └── banners/
```

---

## Troubleshooting and FAQ

**Windows says "Windows protected your PC".** The installer and exe are unsigned. Click *More info → Run anyway*.

**My antivirus flagged it.** Unsigned PyInstaller programs are sometimes flagged. Folder mode, no UPX packing and building it yourself keep this rare. If it happens, restore the file and add the Foyer folder as an exception.

**Play says the engine is missing.** Open **Settings → Player** and press the setup button (about 30 MB download), or put `libmpv-2.dll` next to `Foyer.exe`.

**Browse is empty or slow.** YTS can be slow or rate-limit; Foyer retries, caches for six hours, and shows the last good answer when the site is down. Press **↻ Refresh**, and check the address in **Settings → API keys → YTS API URL** if the site moved.

**Downloads cannot connect.** Check qBittorrent's Web UI is enabled, the address and credentials in **Settings → Downloads**, and press **Test connection**.

**A film got the wrong match.** Use **⇄ Fix match** on it (or **Organizer → Fix matches**). Foyer remembers your choice.

**A film "went missing" banner appeared.** Check the drive is the right one and connected. If you removed the film on purpose, press **I removed it**.

**Where did my settings go after moving to another PC?** They are in `.foyer` inside the movie folder; pick that movie folder on the new PC. API keys the drive lacks are filled in from that PC.

**Can I move just `Foyer.exe` to another computer?** No, copy the whole `Foyer` folder, or better, use `Foyer_Setup.exe`.

**Something crashed in the packaged app.** Look at `%USERPROFILE%\.movie_organizer\foyer.log` and include the last lines when you report an issue.

---

## Credits and disclaimer

- Film information and images: **[TMDB](https://www.themoviedb.org/)**. *This product uses the TMDB API but is not endorsed or certified by TMDB.*
- Artwork: **[fanart.tv](https://fanart.tv/)**.
- Playback: **[mpv](https://mpv.io/)** via [python-mpv](https://github.com/jaseg/python-mpv); VLC as a fallback.
- Built with Python, Tkinter, Pillow, requests, PyInstaller and Inno Setup.

Foyer is a library manager and front end. It does not host, store or distribute any films. **Browse** shows listings from a third-party service and **Downloads** talks to your own qBittorrent. You are responsible for what you download and for following the laws and terms that apply to you; use Foyer only with content you have the right to have.

---

## License

<!-- Choose a license (for example MIT), add a LICENSE file to the repository, and state it here. -->
Not yet specified.
