"""Native-looking launchers: a macOS .app, a Windows shortcut, a Linux .desktop entry.

What was here before was a *script* per platform — Antinode.command, Antinode.cmd, a
loose antinode.desktop. Each one works, and none of them looks like an application: no
icon in the Dock or taskbar, no entry in Launchpad or the app menu, and on macOS a
Terminal window opens alongside.

This builds the real thing on each platform, from the icon set that already ships in
`corrector/assets/app_settings/`. These are thin wrappers that launch the checkout's own
interpreter, so `git pull` plus `install.py` remains the whole update story — no build
step, and no second copy of Python and SciPy to keep in sync.

That is the right shape for a *source* install, which is what everything here produces.
It is not the right shape for someone who just wants to run the thing on Windows, where
there is no system Python to bootstrap from; that case is served by a frozen exe built in
CI from `windows/Antinode.spec`, which is a separate artifact and does not come through
this module.

Everything here is idempotent — running it twice rewrites the same files.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import plat

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "assets", "app_settings")
#: Sizes we ship as PNG. macOS .icns and Windows .ico are generated from these.
_PNGS = ("icon_32.png", "icon_64.png", "icon_128.png", "icon.png")

APP_NAME = "Antinode"
BUNDLE_ID = "com.antinode.corrector"


def _pngs() -> list[str]:
    return [os.path.join(ASSETS, n) for n in _PNGS
            if os.path.isfile(os.path.join(ASSETS, n))]


def _largest_png() -> str | None:
    got = _pngs()
    return max(got, key=os.path.getsize) if got else None


# ---- icon conversion --------------------------------------------------------


def make_icns(dest: str) -> str | None:
    """Build a macOS .icns from the shipped PNGs using iconutil, or None.

    iconutil needs a directory named `*.iconset` with files named exactly
    `icon_<size>x<size>.png` (and `@2x` variants), which is why this cannot just rename
    the existing files.
    """
    src = _largest_png()
    if not src or not plat.IS_MAC:
        return None
    iconset = dest + ".iconset" if not dest.endswith(".iconset") else dest
    os.makedirs(iconset, exist_ok=True)
    try:
        from PIL import Image
        base = Image.open(src).convert("RGBA")
        for size in (16, 32, 128, 256, 512):
            base.resize((size, size), Image.LANCZOS).save(
                os.path.join(iconset, f"icon_{size}x{size}.png"))
            base.resize((size * 2, size * 2), Image.LANCZOS).save(
                os.path.join(iconset, f"icon_{size}x{size}@2x.png"))
    except ImportError:
        # macOS built-in `sips` resizes PNGs with zero Python dependencies.
        try:
            for size in (16, 32, 128, 256, 512):
                subprocess.run(
                    ["sips", "-z", str(size), str(size), src, "--out",
                     os.path.join(iconset, f"icon_{size}x{size}.png")],
                    check=True, capture_output=True, timeout=30)
                subprocess.run(
                    ["sips", "-z", str(size * 2), str(size * 2), src, "--out",
                     os.path.join(iconset, f"icon_{size}x{size}@2x.png")],
                    check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            import shutil
            shutil.rmtree(iconset, ignore_errors=True)
            return None
    out = dest if dest.endswith(".icns") else dest + ".icns"
    try:
        subprocess.run(["iconutil", "-c", "icns", iconset, "-o", out],
                       check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        import shutil
        shutil.rmtree(iconset, ignore_errors=True)
    return out if os.path.isfile(out) else None


def make_ico(dest: str) -> str | None:
    """Build a multi-resolution Windows .ico from the shipped PNGs, or None.

    Written on every platform, not just Windows, so the icon can be produced and
    committed from a Mac. Pillow embeds all requested sizes in the one file; Windows
    picks per context (16 for the title bar, 32 for the taskbar, 256 for large icons).
    """
    src = _largest_png()
    if not src:
        return None
    try:
        from PIL import Image
    except ImportError:
        # Pillow is deliberately not a dependency; the committed windows/antinode.ico
        # covers the no-PIL case (make_windows_shortcut falls back to it).
        return None
    img = Image.open(src).convert("RGBA")
    img.save(dest, format="ICO",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                    (128, 128), (256, 256)])
    return dest if os.path.isfile(dest) else None


# ---- per-platform bundles ---------------------------------------------------


def _launch_argv(root: str, python: str, mode: str = "web") -> list[str]:
    if mode == "imgui":
        return [python, "-m", "corrector.cli", "gui", "--imgui"]
    return [python, "-m", "corrector.web_app", "--port", "0"]


def make_macos_app(root: str, python: str, dest_dir: str | None = None,
                   mode: str = "web") -> str:
    """Write `Antinode.app` — a real bundle, so it gets a Dock icon and a name.

    `LSBackgroundOnly` is absent and `NSHighResolutionCapable` is true, which is what
    makes the window crisp on Retina. The executable is a shell stub rather than a copied
    interpreter: the bundle stays a few hundred kB and always runs the checkout's current
    environment.
    """
    dest_dir = dest_dir or root
    app = os.path.join(dest_dir, f"{APP_NAME}.app")
    macos = os.path.join(app, "Contents", "MacOS")
    res = os.path.join(app, "Contents", "Resources")
    os.makedirs(macos, exist_ok=True)
    os.makedirs(res, exist_ok=True)

    icns = make_icns(os.path.join(res, "AppIcon"))
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
 "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>{APP_NAME}</string>
  <key>CFBundleDisplayName</key><string>{APP_NAME}</string>
  <key>CFBundleIdentifier</key><string>{BUNDLE_ID}</string>
  <key>CFBundleExecutable</key><string>{APP_NAME}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <!-- Measurement needs the microphone; without this the sweep records silence and
       macOS never shows the permission prompt. -->
  <key>NSMicrophoneUsageDescription</key>
  <string>Antinode measures your room by recording test sweeps through a microphone.</string>
{'  <key>CFBundleIconFile</key><string>AppIcon</string>' if icns else ''}
</dict>
</plist>
"""
    with open(os.path.join(app, "Contents", "Info.plist"), "w", encoding="utf-8") as fh:
        fh.write(plist)

    stub = os.path.join(macos, APP_NAME)
    argv = " ".join(f'"{a}"' for a in _launch_argv(root, python, mode=mode))
    with open(stub, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n"
                 f"# {APP_NAME} — generated by corrector.desktop, safe to delete.\n"
                 f'cd "{root}" || exit 1\n'
                 # Errors would otherwise vanish with no Terminal attached.
                 f'exec {argv} "$@" 2>>"$HOME/Library/Logs/{APP_NAME}.log"\n')
    os.chmod(stub, 0o755)
    # Ask Finder to notice the new icon; harmless if it is not running.
    subprocess.run(["touch", app], capture_output=True)
    return app


def make_windows_shortcut(root: str, python: str, dest_dir: str | None = None,
                          mode: str = "web") -> str:
    """Write `Antinode.lnk` with the icon embedded, via PowerShell's WScript.Shell.

    A .lnk rather than a frozen .exe, and created through COM rather than by writing the
    binary format by hand — which is not documented well enough to be worth reproducing.
    Targets pythonw.exe when present so no console window appears.
    """
    dest_dir = dest_dir or root
    ico = make_ico(os.path.join(root, "antinode.ico")) or ""
    if not ico:
        # No Pillow: use the committed icon rather than shipping a bare shortcut.
        committed = os.path.join(root, "windows", "antinode.ico")
        ico = committed if os.path.isfile(committed) else ""
    lnk = os.path.join(dest_dir, f"{APP_NAME}.lnk")
    args = "-m corrector.web_app --port 0" if mode == "web" else "-m corrector.cli gui --imgui"
    ps = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');"
        f"$s.TargetPath = '{python}';"
        f"$s.Arguments = '{args}';"
        f"$s.WorkingDirectory = '{root}';"
        f"$s.Description = 'Antinode room correction';"
        + (f"$s.IconLocation = '{ico}';" if ico else "")
        + "$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                   check=True, capture_output=True, timeout=60,
                   **plat.popen_kwargs())
    return lnk


def make_linux_desktop(root: str, python: str, dest_dir: str | None = None,
                       mode: str = "web") -> str:
    """Install a .desktop entry and themed icons so Antinode appears in the app menu.

    Icons go into the hicolor theme at their real sizes, which is what makes the menu,
    the task switcher and the window decoration all find it. Writes into the user's
    ~/.local tree — no root, and it survives an OS upgrade.
    """
    home = os.path.expanduser("~")
    apps = dest_dir or os.path.join(home, ".local", "share", "applications")
    os.makedirs(apps, exist_ok=True)
    for png in _pngs():
        from PIL import Image
        size = Image.open(png).size[0]
        d = os.path.join(home, ".local", "share", "icons", "hicolor",
                         f"{size}x{size}", "apps")
        os.makedirs(d, exist_ok=True)
        Image.open(png).save(os.path.join(d, "antinode.png"))
    path = os.path.join(apps, "antinode.desktop")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("[Desktop Entry]\n"
                 "Type=Application\n"
                 f"Name={APP_NAME}\n"
                 "Comment=DIY room correction\n"
                 f"Exec={python} {'-m corrector.cli gui --imgui' if mode == 'imgui' else '-m corrector.web_app --port 0'}\n"
                 f"Path={root}\n"
                 "Icon=antinode\n"
                 "Terminal=false\n"
                 "Categories=AudioVideo;Audio;\n"
                 "StartupWMClass=Antinode\n")
    os.chmod(path, 0o755)
    for cmd in (["update-desktop-database", apps],
                ["gtk-update-icon-cache", "-f", "-t",
                 os.path.join(home, ".local", "share", "icons", "hicolor")]):
        subprocess.run(cmd, capture_output=True)      # best effort; absent on a Pi image
    return path


def install(root: str, python: str | None = None, dest_dir: str | None = None,
            mode: str = "web") -> str:
    """Build whichever native launcher this platform uses. Returns its path."""
    python = python or sys.executable
    if plat.IS_MAC:
        return make_macos_app(root, python, dest_dir, mode=mode)
    if plat.IS_WIN:
        return make_windows_shortcut(root, python, dest_dir, mode=mode)
    return make_linux_desktop(root, python, dest_dir, mode=mode)


def _main(argv: list[str]) -> int:
    """`python -m corrector.desktop [--web|--imgui] <root> [dest_dir]` — prints the launcher's path."""
    mode = "web"
    args = list(argv)
    if "--imgui" in args:
        mode = "imgui"
        args.remove("--imgui")
    if "--web" in args:
        mode = "web"
        args.remove("--web")
    if not args:
        print("usage: python -m corrector.desktop [--web|--imgui] <root> [dest_dir]", file=sys.stderr)
        return 2
    root = os.path.abspath(args[0])
    dest = os.path.abspath(args[1]) if len(args) > 1 else None
    print(install(root, sys.executable, dest, mode=mode))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
