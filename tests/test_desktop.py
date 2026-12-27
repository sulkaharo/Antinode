"""Native launcher bundles: macOS .app, Windows .lnk, Linux .desktop.

Every platform's builder is exercised where it can be (icon conversion and file layout
are platform-independent; only the COM/iconutil calls are not), because the launcher is
the first thing a new user touches and a broken one looks like a broken program.
"""
from __future__ import annotations

import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [_ROOT, os.path.join(_ROOT, "src")]   # src layout

from corrector import desktop, plat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def _pil():
    """Pillow, or None with the committed artifacts verified instead.

    Pillow is deliberately NOT a declared dependency: the .ico it produces is committed
    (windows/antinode.ico) precisely so no build or install ever needs it. Only regenerating
    icons does. So on a machine without it -- the Windows CI runner was the first -- these
    tests verify the committed artifact exists and skip the regeneration checks.
    """
    try:
        from PIL import Image
        return Image
    except ModuleNotFoundError:
        assert os.path.isfile(os.path.join(ROOT, "windows", "antinode.ico")), (
            "no PIL to regenerate icons AND the committed .ico is missing")
        print("  (PIL not installed; checked the committed icon instead)")
        return None


def test_icon_source_pngs_ship_with_the_package():
    """The bundles are generated from these, so their absence is a packaging failure, not
    a cosmetic one."""
    got = desktop._pngs()
    assert got, f"no icon PNGs in {desktop.ASSETS}"
    Image = _pil()
    if Image is None:
        return
    sizes = sorted(Image.open(p).size[0] for p in got)
    assert 256 in sizes, sizes          # need a large one to downscale from
    big = desktop._largest_png()
    assert big and Image.open(big).mode == "RGBA", "icons must have alpha"


def test_ico_embeds_every_size_windows_asks_for():
    """Windows picks a different size per context - 16 for the title bar, 32 for the
    taskbar, 256 for large icons - from inside the one file. A single-size .ico looks
    correct in the shortcut and blurry everywhere else."""
    Image = _pil()
    if Image is None:
        return
    with tempfile.TemporaryDirectory() as d:
        out = desktop.make_ico(os.path.join(d, "antinode.ico"))
        assert out and os.path.getsize(out) > 1000
        embedded = {s[0] for s in Image.open(out).info.get("sizes", [])}
        for want in (16, 32, 48, 256):
            assert want in embedded, (want, sorted(embedded))


def test_macos_app_bundle_is_well_formed():
    if not plat.IS_MAC:
        return
    import plistlib
    import subprocess
    with tempfile.TemporaryDirectory() as d:
        app = desktop.make_macos_app(ROOT, PY, d)
        assert app.endswith(".app")
        stub = os.path.join(app, "Contents", "MacOS", "Antinode")
        plist = os.path.join(app, "Contents", "Info.plist")
        assert os.access(stub, os.X_OK), "the bundle executable must be executable"
        # the stub must be valid shell, or the app silently fails to launch
        assert subprocess.run(["sh", "-n", stub], capture_output=True).returncode == 0
        with open(plist, "rb") as fh:
            info = plistlib.load(fh)
        assert info["CFBundleExecutable"] == "Antinode"
        assert info["CFBundlePackageType"] == "APPL"
        assert info["CFBundleIdentifier"] == desktop.BUNDLE_ID
        assert info["NSHighResolutionCapable"] is True
        # Measurement records a sweep; without this key macOS never prompts and the
        # recording is silence.
        assert "NSMicrophoneUsageDescription" in info
        icns = os.path.join(app, "Contents", "Resources", "AppIcon.icns")
        if os.path.exists(icns):
            assert info.get("CFBundleIconFile") == "AppIcon"
            assert os.path.getsize(icns) > 10000
            # iconutil must have left no .iconset staging directory behind
            assert not os.path.exists(icns + ".iconset")
            assert not os.path.isdir(os.path.join(app, "Contents", "Resources",
                                                  "AppIcon.iconset"))


def test_linux_desktop_entry_is_well_formed():
    if plat.IS_WIN or plat.IS_MAC:
        return
    with tempfile.TemporaryDirectory() as d:
        path = desktop.make_linux_desktop(ROOT, PY, d)
        body = open(path, encoding="utf-8").read()
        assert body.startswith("[Desktop Entry]")
        for line in ("Type=Application", "Terminal=false", "Icon=antinode",
                     f"Path={ROOT}"):
            assert line in body, line
        # Icon=antinode is a THEME name, so it only resolves if the PNGs were installed
        # into hicolor. A stale absolute path here is why the old entry showed no icon.
        assert "Icon=/" not in body


def test_bundle_launch_command_points_at_this_checkout():
    """A frozen bundle is deliberately avoided, so the launcher must invoke the
    checkout's own interpreter and module - otherwise `git pull` stops updating the app."""
    argv = desktop._launch_argv(ROOT, PY)
    assert argv[0] == PY
    assert argv[1:] == ["-m", "corrector.web_app", "--port", "0"]
    assert desktop._launch_argv(ROOT, PY, mode="imgui")[1:] == ["-m", "corrector.cli", "gui", "--imgui"]


def test_install_is_idempotent():
    """install.py may be re-run after any git pull, so building twice must be safe."""
    if plat.IS_WIN:
        return                       # needs PowerShell COM; covered by the .ico test
    with tempfile.TemporaryDirectory() as d:
        a = desktop.install(ROOT, PY, d)
        b = desktop.install(ROOT, PY, d)
        assert a == b and os.path.exists(b)
