# PyInstaller spec for the Windows Antinode.exe.  Build with:  pyinstaller windows/Antinode.spec
#
# Why a spec file and not a pile of command-line flags: three of the things this build needs
# are not discoverable by PyInstaller's analysis, and each of them fails in a way that only
# shows up at runtime on Windows.
#
#   1. imgui_bundle is a compiled extension that loads its own fonts and assets from disk.
#      Nothing imports them, so nothing collects them, and the app dies opening its font.
#   2. sounddevice and soundfile are CFFI wrappers around DLLs (PortAudio, libsndfile) that
#      ship inside their wheels, in sibling `_sounddevice_data` / `_soundfile_data`
#      directories that no import mentions. Missed, and there is no audio at all.
#      pyinstaller-hooks-contrib (a dependency of PyInstaller) collects these, so there is
#      nothing to do here — `collect_all` on them does NOT work, since both are single
#      modules rather than packages and it skips them with a warning. The guarantee that
#      they arrived is the `--selftest` check, which imports both and reads the PortAudio and
#      libsndfile versions out of the DLLs.
#   3. `fingerprint.py` hashes the *source text* of the design modules to detect when saved
#      profiles no longer match the code. A frozen build has no .py files, so every hash
#      would come back "missing" and every profile would look stale. So the design sources
#      are bundled as data — see DESIGN_SOURCES below.
#
# ⚠️ NOT bundled: the CamillaDSP engine. It is GPLv3 and this project is Apache-2.0, so
# putting them in one binary would place the whole binary under the GPL. `engine.py` fetches
# it into %USERPROFILE%\.corrector\bin on first run instead, which is also what the installer
# does. Do not "simplify" this by adding camilladsp.exe to `binaries`.
import os

from PyInstaller.utils.hooks import collect_all

# SPECPATH is the spec's *directory*, not the spec file — so this is windows/, and one
# dirname gets the repo root. (Two looks right and is not: it silently resolves to the parent
# of the checkout, where every path below then fails to exist.)
ROOT = os.path.dirname(os.path.abspath(SPECPATH))                   # noqa: F821 (injected)
PKG = os.path.join(ROOT, "src", "corrector")
_ICON = os.path.join(ROOT, "windows", "antinode.ico")

datas, binaries, hiddenimports = [], [], []

# imgui_bundle only — see (1) and (2) in the header. It has no upstream hook, and collect_all
# is the blunt instrument that is right here: it spreads DLLs, fonts and assets over several
# subpackages, and an underspecified list of them fails only once the GUI opens.
_d, _b, _h = collect_all("imgui_bundle")
datas += _d
binaries += _b
hiddenimports += _h

# Our own package data, at the paths the code looks for them: both are found by
# os.path.dirname(__file__), which PyInstaller points at the bundle's corrector/ directory.
datas += [(os.path.join(PKG, "data"), "corrector/data")]
if os.path.isdir(os.path.join(PKG, "assets")):
    datas += [(os.path.join(PKG, "assets"), "corrector/assets")]

# The design sources, for fingerprint.py — see (3) above. Imported from the module rather
# than duplicated, so adding a design module cannot forget to update this list.
import sys                                                    # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "src"))
from corrector.fingerprint import DESIGN_MODULES              # noqa: E402

DESIGN_SOURCES = [(os.path.join(PKG, m), "corrector") for m in DESIGN_MODULES]
missing = [m for m, _ in DESIGN_SOURCES if not os.path.isfile(m)]
assert not missing, f"design sources missing, fingerprinting would break: {missing}"
datas += DESIGN_SOURCES

a = Analysis(                                                  # noqa: F821
    [os.path.join(ROOT, "windows", "antinode_main.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports + [
        "corrector.gui_imgui",     # reached by string dispatch from cli.py, not by import
        "scipy.signal",
        "scipy.special",
        "websocket",
    ],
    # Weight, not correctness: these are the `web` extra and the stdlib GUI, none of which
    # the imgui app touches. Dropping them saves roughly 60 MB.
    excludes=["matplotlib", "webview", "pywebview", "tkinter", "PIL", "pytest", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)                                              # noqa: F821

exe = EXE(                                                     # noqa: F821
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Antinode",
    debug=False,
    strip=False,
    upx=False,          # UPX-packed binaries are a reliable way to get flagged as malware
    # No console window in normal use. The entry script redirects stderr to a log file
    # precisely because this hides tracebacks that would otherwise land in a terminal.
    console=False,
    # Committed rather than generated, so the build needs no Pillow. Regenerate after an
    # icon change with:  python -c "from corrector import desktop;
    #                               desktop.make_ico('windows/antinode.ico')"
    icon=_ICON if os.path.isfile(_ICON) else None,
)
coll = COLLECT(                                                # noqa: F821
    exe, a.binaries, a.datas,
    strip=False, upx=False, name="Antinode",
)
