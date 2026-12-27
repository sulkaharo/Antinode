# PyInstaller spec for the standalone Windows Antinode Web/Desktop app (Edge WebView2).
# Build with:  windows\build_web_exe.cmd  (or:  pyinstaller windows/AntinodeWeb.spec)
#
# Bundles:
#   - ui/dist (the Vite-built React/Tailwind studio UI)
#   - pywebview (native Windows Edge WebView2 desktop shell — no browser chrome)
#   - corrector DSP/measurement/routing backend + design sources (for fingerprint.py)
#   - windows/antinode.ico
#
# CamillaDSP is NOT bundled (GPLv3 vs Apache-2.0) and is fetched into %USERPROFILE%\.corrector\bin
# on first run, matching windows/Antinode.spec.
import os
import sys

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.dirname(os.path.abspath(SPECPATH))  # noqa: F821
PKG = os.path.join(ROOT, "src", "corrector")
UI_DIST = os.path.join(ROOT, "ui", "dist")
_ICON = os.path.join(ROOT, "windows", "antinode.ico")

assert os.path.isfile(os.path.join(UI_DIST, "index.html")), (
    "ui/dist/index.html missing — run 'cd ui && npm run build' before PyInstaller"
)

datas, binaries, hiddenimports = [], [], []

_d, _b, _h = collect_all("webview")
datas += _d
binaries += _b
hiddenimports += _h

datas += [
    (UI_DIST, "ui/dist"),
    (os.path.join(PKG, "data"), "corrector/data"),
]
if os.path.isdir(os.path.join(PKG, "assets")):
    datas += [(os.path.join(PKG, "assets"), "corrector/assets")]

sys.path.insert(0, os.path.join(ROOT, "src"))
from corrector.fingerprint import DESIGN_MODULES  # noqa: E402

DESIGN_SOURCES = [(os.path.join(PKG, m), "corrector") for m in DESIGN_MODULES]
missing = [m for m, _ in DESIGN_SOURCES if not os.path.isfile(m)]
assert not missing, f"design sources missing: {missing}"
datas += DESIGN_SOURCES

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "windows", "antinode_web_main.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports + [
        "corrector.web_app",
        "scipy.signal",
        "scipy.special",
        "websocket",
    ],
    excludes=["imgui_bundle", "matplotlib", "tkinter", "PIL", "pytest", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Antinode",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon=_ICON if os.path.isfile(_ICON) else None,
)
coll = COLLECT(  # noqa: F821
    exe, a.binaries, a.datas,
    strip=False, upx=False, name="Antinode",
)
