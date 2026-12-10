# -*- mode: python ; coding: utf-8 -*-
# Foyer.spec - PyInstaller recipe for the packaged program (folder mode: dist/Foyer/Foyer.exe).
# Build it with build_exe.bat (or:  pyinstaller --noconfirm --clean Foyer.spec).
import re
import sys
from pathlib import Path

SRC = Path(SPECPATH)
sys.path.insert(0, str(SRC))
import packaged                                    # the module lists live there (also used by --selftest)

# --- every Foyer module must be bundled, and nothing may have been forgotten --------------------------
missing = [m for m in packaged.MODULES if not (SRC / f"{m}.py").exists()]
extra = sorted(p.stem for p in SRC.glob("*.py")
               if p.stem not in packaged.MODULES and p.stem not in ("main", "packaged")
               and not p.stem.startswith(("test_", "check_", "dbg_")))
if missing or extra:
    raise SystemExit(f"packaged.MODULES is out of step with this folder.  "
                     f"Listed but not found: {missing or 'none'}.  Found but not listed: {extra or 'none'}.")

# --- the version, read from theme.py so the .exe's Properties tab always matches the About page -------
m = re.search(r'APP_NAME,\s*APP_AUTHOR,\s*APP_VERSION\s*=\s*"([^"]+)",\s*"([^"]+)",\s*"([^"]+)"',
              (SRC / "theme.py").read_text(encoding="utf-8"))
APP_NAME, APP_AUTHOR, APP_VERSION = m.groups() if m else ("Foyer", "EMod", "1.0")
nums = [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", APP_VERSION)[:4]]
nums += [0] * (4 - len(nums))
vt = tuple(nums)
vs = ".".join(str(n) for n in vt)
try:
    from PyInstaller.config import CONF
    work = Path(CONF["workpath"])
except Exception:
    work = SRC / "build"
version_file = work / "foyer_version_info.txt"
version_file.parent.mkdir(parents=True, exist_ok=True)
version_file.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={vt}, prodvers={vt}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', '{APP_AUTHOR}'),
      StringStruct('FileDescription', '{APP_NAME} - movie library'),
      StringStruct('FileVersion', '{vs}'),
      StringStruct('InternalName', '{APP_NAME}'),
      StringStruct('LegalCopyright', 'by {APP_AUTHOR}'),
      StringStruct('OriginalFilename', '{APP_NAME}.exe'),
      StringStruct('ProductName', '{APP_NAME}'),
      StringStruct('ProductVersion', '{vs}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")

# --- what PyInstaller can't see: the player engine's own imports (mpv.py / vlc.py arrive later) -------
hidden = list(packaged.MODULES) + list(packaged.ENGINE_STDLIB) + ["PIL._tkinter_finder"]
if sys.platform.startswith("win"):
    hidden += list(packaged.ENGINE_STDLIB_WIN)

# Not used by Foyer; keeps the program small even when the build machine has a crowded Python.
excludes = ["numpy", "scipy", "pandas", "matplotlib", "IPython", "jupyter", "notebook", "pytest",
            "PyQt5", "PyQt6", "PySide2", "PySide6", "wx", "cv2", "torch", "tensorflow"]

a = Analysis(
    [str(SRC / "main.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[],
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Foyer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                       # UPX-packed programs are the ones antivirus tools flag most
    console=False,                   # windowed: no black console box (errors go to ~/.movie_organizer/foyer.log)
    icon=str(SRC / "assets" / "foyer.ico"),
    version=str(version_file),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Foyer",
)
