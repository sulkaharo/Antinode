#!/usr/bin/env python3
"""Antinode installer: dependencies, audio engine, and a launcher you can double-click.

Run with any Python 3.11+:

    python3 install.py            # macOS / Linux
    py install.py                 # Windows

It is deliberately a single stdlib-only file with no dependencies of its own, because it
runs *before* anything is installed. It uses uv when it can and falls back to venv+pip
otherwise, so a missing uv is never fatal (set ANTINODE_NO_UV=1 to force the fallback). It is also idempotent — run it again after a git pull
and it just updates what changed.

What it does, in order:

 1. finds or installs uv, and checks the Python version;
 2. creates a virtual environment in `.venv` — with uv this can *fetch* a suitable
    Python, so an old system interpreter is not a dead end;
 3. installs Antinode and the extras for this machine;
 4. downloads the CamillaDSP audio engine for this OS/architecture into the app's own
    directory (no administrator rights needed anywhere);
 5. writes a double-clickable launcher — `Antinode.command` on macOS, `Antinode.cmd` on
    Windows, `antinode.desktop` on Linux;
 6. tells you what still needs doing by hand, which on every platform is the loopback
    audio device, because that needs a kernel extension / driver that an unprivileged
    script must not install silently.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

MIN_PY = (3, 11)          # what Antinode needs to RUN
MIN_PY_SCRIPT = (3, 8)    # what this installer needs to run itself
# The engine the code is written against. Pin it deliberately rather than tracking
# "latest" -- but pin the CURRENT series: this said v3.0.1, which is OLDER than the
# 4.x whose config schema the exporter emits, so a fresh install downloaded an engine
# that rejected our sample-format names and refused to start.
CAMILLA_VERSION = "v4.1.3"
CAMILLA_BASE = "https://github.com/HEnquist/camilladsp/releases/download"
ROOT = os.path.dirname(os.path.abspath(__file__))

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def say(msg: str) -> None:
    print(f"  {msg}", flush=True)


def step(msg: str) -> None:
    print(f"\n==> {msg}", flush=True)


def fail(msg: str) -> "NoReturn":            # type: ignore[valid-type]
    print(f"\nERROR: {msg}", file=sys.stderr)
    raise SystemExit(1)


# ---- 1. python -------------------------------------------------------------

def check_python(have_uv: bool) -> None:
    step("Checking Python")
    say(f"running on Python {platform.python_version()} ({platform.machine()})")
    if sys.version_info < MIN_PY_SCRIPT:
        fail(f"this installer needs Python {MIN_PY_SCRIPT[0]}.{MIN_PY_SCRIPT[1]}+")
    if sys.version_info >= MIN_PY:
        return
    if have_uv:
        # The whole reason to prefer uv: it fetches a suitable interpreter itself, so an
        # old system Python is no longer a dead end for the user.
        say(f"older than Antinode's minimum {MIN_PY[0]}.{MIN_PY[1]} — uv will fetch a "
            f"newer interpreter for the virtual environment")
        return
    fail(f"Antinode needs Python {MIN_PY[0]}.{MIN_PY[1]}+ and uv is unavailable to "
         f"fetch one. Either install uv (https://docs.astral.sh/uv/) and re-run, or "
         + ("install Python from python.org." if not IS_LINUX
            else "install it with your package manager, e.g. apt install python3.12."))


# ---- 2/3. venv and packages ------------------------------------------------

def find_uv() -> str | None:
    """Locate uv, installing it from PyPI if necessary.

    uv is preferred over venv+pip for three concrete reasons, not fashion: it resolves and
    installs an order of magnitude faster, it can **supply the Python interpreter** so an
    old system Python stops being a dead end, and its resolver is deterministic.

    Bootstrapping is deliberately `pip install uv` from PyPI rather than piping the
    upstream shell installer into a shell. Same publisher, but a package install is
    auditable, uninstallable, and does not execute an arbitrary downloaded script.

    Returns a path/command, or None to fall back to venv+pip.
    """
    found = shutil.which("uv")
    if found:
        say(f"found uv at {found}")
        return found
    say("uv not found — trying to install it from PyPI")
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "uv"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        say("could not install uv; falling back to venv + pip")
        return None
    found = shutil.which("uv")
    if found:
        say(f"installed uv at {found}")
        return found
    # installed into this interpreter but not on PATH — invoke it as a module
    r = subprocess.run([sys.executable, "-m", "uv", "--version"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        say("using uv via 'python -m uv'")
        return f"{sys.executable} -m uv"
    say("uv installed but not runnable; falling back to venv + pip")
    return None


def _cmd(tool: str) -> list[str]:
    """Split a possibly-compound command ('python -m uv') into argv."""
    return tool.split(" ") if " " in tool else [tool]


def make_venv_uv(uv: str) -> str:
    step("Creating the virtual environment (uv)")
    venv = os.path.join(ROOT, ".venv")
    py = venv_python(venv)
    # Reuse an existing venv, exactly like make_venv() below. Newer uv refuses to
    # overwrite an existing directory (it wants --clear), and the failure then fell
    # back to make_venv() — which reused the uv-built venv that contains NO pip, so
    # the promised "re-run after a git pull" idempotency died on the second run.
    if os.path.isfile(py):
        say(f"reusing {venv}")
        return py
    # --python asks uv for an interpreter at least our minimum, downloading one if the
    # machine has nothing suitable. This is the step plain venv cannot do.
    want = f">={MIN_PY[0]}.{MIN_PY[1]}"
    r = subprocess.run(_cmd(uv) + ["venv", "--python", want, venv],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        say(f"uv venv failed: {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
        return ""
    if not os.path.isfile(py):
        say("uv reported success but the interpreter is missing")
        return ""
    say(f"created {venv} (Python {want})")
    return py


def install_packages_uv(uv: str, py: str) -> bool:
    step("Installing Antinode and its dependencies (uv)")
    extras = "hw,ha" if os.environ.get("ANTINODE_HEADLESS") else "hw,gui,ha"
    r = subprocess.run(_cmd(uv) + ["pip", "install", "--python", py,
                                   "-e", f".[{extras}]"], cwd=ROOT)
    if r.returncode != 0:
        say("uv pip install failed")
        return False
    say(f"installed with extras: {extras}")
    return True



def venv_python(venv: str) -> str:
    return os.path.join(venv, "Scripts" if IS_WIN else "bin",
                        "python.exe" if IS_WIN else "python")


def make_venv() -> str:
    step("Creating the virtual environment")
    venv = os.path.join(ROOT, ".venv")
    py = venv_python(venv)
    if os.path.isfile(py):
        say(f"reusing {venv}")
        return py
    subprocess.run([sys.executable, "-m", "venv", venv], check=True)
    if not os.path.isfile(py):
        fail(f"venv created but {py} is missing")
    say(f"created {venv}")
    return py


def install_packages(py: str) -> None:
    step("Installing Antinode and its dependencies")
    # `hw` is the capture/playback path, `gui` the desktop app. Both are wanted on a
    # machine someone is actually measuring with; a headless Pi only needs `hw`.
    # `ha` is the Home Assistant bridge -- a small pure-Python MQTT client, carried everywhere
    # because the alternative is the feature silently not existing on the appliance, which is the
    # one machine it is for. With no broker it reports so and costs nothing.
    extras = "hw,ha" if os.environ.get("ANTINODE_HEADLESS") else "hw,gui,ha"
    subprocess.run([py, "-m", "pip", "install", "--upgrade", "pip"], check=True,
                   stdout=subprocess.DEVNULL)
    r = subprocess.run([py, "-m", "pip", "install", "-e", f".[{extras}]"], cwd=ROOT)
    if r.returncode != 0:
        fail("pip install failed — the output above says why. A common cause on Linux is "
             "missing headers: try 'apt install python3-dev libportaudio2 libsndfile1'.")
    say(f"installed with extras: {extras}")


# ---- 4. the audio engine ---------------------------------------------------

def camilla_asset() -> tuple[str, str]:
    m = platform.machine().lower()
    arm = m in ("arm64", "aarch64")
    if IS_WIN:
        if arm:
            fail("CamillaDSP does not publish a Windows ARM build. Install it manually "
                 "and put camilladsp.exe on your PATH, then re-run this installer.")
        # amd64, not x86_64: the release assets are named camilladsp-windows-amd64.zip
        # (and -macos-amd64) — the x86_64 spelling 404s. plat.py and test_camilla.py
        # already agree on these names; this had drifted from both.
        return "camilladsp-windows-amd64.zip", "zip"
    if IS_MAC:
        return f"camilladsp-macos-{'aarch64' if arm else 'amd64'}.tar.gz", "tar.gz"
    if arm:
        return "camilladsp-linux-aarch64.tar.gz", "tar.gz"
    if m.startswith("armv7"):
        return "camilladsp-linux-armv7.tar.gz", "tar.gz"
    if m.startswith("armv6"):
        # armv6 (Pi Zero/1) cannot run the armv7 build; the release ships a separate one.
        return "camilladsp-linux-armv6.tar.gz", "tar.gz"
    return "camilladsp-linux-amd64.tar.gz", "tar.gz"


def app_home() -> str:
    return os.environ.get("CORRECTOR_HOME") or os.path.join(
        os.path.expanduser("~"), ".corrector")


def install_camilla() -> str | None:
    step("Installing the CamillaDSP audio engine")
    name = "camilladsp.exe" if IS_WIN else "camilladsp"
    bindir = os.path.join(app_home(), "bin")
    dest = os.path.join(bindir, name)
    if os.path.isfile(dest):
        say(f"already present at {dest}")
        return dest
    onpath = shutil.which(name)
    if onpath:
        say(f"found on PATH at {onpath} — using that")
        return onpath

    asset, kind = camilla_asset()
    url = f"{CAMILLA_BASE}/{CAMILLA_VERSION}/{asset}"
    os.makedirs(bindir, exist_ok=True)
    tmp = os.path.join(bindir, asset)
    say(f"downloading {asset}")
    try:
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as fh:
            shutil.copyfileobj(r, fh)
    except (urllib.error.URLError, OSError) as exc:
        say(f"download failed: {exc}")
        say(f"Get {asset} from {CAMILLA_BASE}/{CAMILLA_VERSION}/ by hand and put the")
        say(f"binary at {dest}, then re-run this installer.")
        return None
    try:
        if kind == "zip":
            import zipfile
            with zipfile.ZipFile(tmp) as z:
                z.extractall(bindir)
        else:
            import tarfile
            with tarfile.open(tmp) as t:
                t.extractall(bindir)
    finally:
        os.unlink(tmp)
    # the archives are flat, but be tolerant of a nested layout
    if not os.path.isfile(dest):
        for base, _dirs, files in os.walk(bindir):
            if name in files:
                shutil.move(os.path.join(base, name), dest)
                break
    if not os.path.isfile(dest):
        say("archive extracted but the binary was not found inside it")
        return None
    if not IS_WIN:
        os.chmod(dest, 0o755)
    say(f"installed {dest}")
    return dest


# ---- 5. launcher -----------------------------------------------------------

def write_launcher(py: str) -> str:
    step("Writing a native launcher")
    # Built by `python -m corrector.desktop`, run with the VENV's interpreter, which
    # produces the real per-platform artifact: a macOS .app bundle, a Windows .lnk with an
    # embedded .ico, or a Linux .desktop entry with themed icons. The loose
    # Antinode.command / Antinode.cmd / antinode.desktop scripts this used to write all
    # worked, but none of them looked like an application - no Dock or taskbar icon, no
    # Launchpad or app-menu entry, and a Terminal window opening alongside on macOS.
    #
    # A subprocess rather than an import, deliberately: this installer must stay runnable
    # on a bare system Python (see tests/test_install.py), and the icon conversion needs
    # Pillow, which lives in the environment uv has just created.
    try:
        r = subprocess.run([py, "-m", "corrector.desktop", ROOT],
                           capture_output=True, text=True, timeout=180, cwd=ROOT)
        path = (r.stdout or "").strip().splitlines()[-1] if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError, IndexError):
        path = ""
    if not path or not os.path.exists(path):
        say("native launcher unavailable; writing a plain script instead")
        return _write_plain_launcher(py)
    say(f"created {os.path.basename(path)}")
    if IS_MAC:
        say("drag it to your Applications folder or Dock if you like")
    elif IS_LINUX:
        say("it should now appear in your applications menu")
    # One obvious way to start the app: drop the pre-native launchers.
    for stale in ("Antinode.command", "Antinode.cmd"):
        q = os.path.join(ROOT, stale)
        if os.path.exists(q):
            try:
                os.remove(q)
                say(f"removed the old {stale}")
            except OSError:
                pass
    return path


def _write_plain_launcher(py: str) -> str:
    """Last-resort script launcher, for when the icon/bundle path cannot run."""
    if IS_WIN:
        pyw = py.replace("python.exe", "pythonw.exe")
        exe = pyw if os.path.isfile(pyw) else py
        path = os.path.join(ROOT, "Antinode.cmd")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            fh.write("@echo off\r\n"
                     f'cd /d "{ROOT}"\r\n'
                     f'start "" "{exe}" -m corrector.web_app --port 0 %*\r\n')
        return path
    path = os.path.join(ROOT, "Antinode.command" if IS_MAC else "antinode.desktop")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n"
                 f'cd "{ROOT}" || exit 1\n'
                 f'exec "{py}" -m corrector.web_app --port 0 "$@"\n')
    os.chmod(path, 0o755)
    return path


# ---- 6. what we must not do for you ---------------------------------------

def loopback_advice() -> None:
    step("One manual step: the loopback audio device")
    print("""  Antinode corrects audio from other apps, so it needs a virtual device that
  carries their output into the correction. This needs a system audio driver, which
  an installer should not put on your machine without you choosing it.""")
    if IS_MAC:
        print("""
  macOS — BlackHole (free, open source):
      brew install blackhole-2ch
    or download from https://existential.audio/blackhole/
  Then in Antinode set the capture device to "BlackHole 2ch", and in macOS Sound
  settings send your music player's output to BlackHole.""")
    elif IS_WIN:
        print("""
  Windows — VB-CABLE (donationware):
      https://vb-audio.com/Cable/
  Install it, reboot, then set Antinode's capture device to
  "CABLE Output (VB-Audio Virtual Cable)" and Windows' default playback device to
  "CABLE Input". Your correction output then goes to your real DAC.

  If your interface has an ASIO driver you may get lower latency, but WASAPI is what
  Antinode uses and is fine for this.""")
    else:
        print("""
  Linux — PipeWire or PulseAudio already provide a monitor source, no install needed:
      pactl load-module module-null-sink sink_name=antinode
  then capture from "antinode.monitor". On a Raspberry Pi playing from the Pi itself,
  you do not need a loopback at all — point Antinode straight at the ALSA device.""")


def main() -> int:
    print("Antinode installer")
    print("=" * 60)
    step("Looking for uv")
    uv = None if os.environ.get("ANTINODE_NO_UV") else find_uv()
    check_python(bool(uv))

    py = ""
    if uv:
        py = make_venv_uv(uv)
        if py and not install_packages_uv(uv, py):
            py = ""                      # fall through to pip
    if not py:
        if uv:
            say("falling back to venv + pip")
        py = make_venv()
        install_packages(py)
    engine = install_camilla()
    launcher = write_launcher(py)
    loopback_advice()

    step("Done")
    say(f"launch:  {os.path.basename(launcher)}  (double-click it)")
    if uv:
        say("dependencies are managed by uv; re-run this script after a git pull")
    say(f"or:      {py} -m corrector.cli gui --imgui")
    if not engine:
        say("NOTE: the audio engine is missing — measurement will work, playback will not.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
