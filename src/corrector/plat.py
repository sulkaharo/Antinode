"""Platform abstractions so the toolchain runs on macOS, Windows and Linux.

The audio specifics differ by OS: CamillaDSP's device backend name, the engine
binary's filename, how you enumerate/kill stray processes, and which loopback
device carries application audio into the correction. Everything platform-specific
funnels through here so the rest of the code stays OS-agnostic.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


def camilla_backend() -> str:
    """CamillaDSP device backend for this OS."""
    if IS_WIN:
        return "Wasapi"
    if IS_MAC:
        return "CoreAudio"
    return "Alsa"


def camilla_binary_name() -> str:
    return "camilladsp.exe" if IS_WIN else "camilladsp"


def default_loopback_capture() -> str:
    """Default name of the virtual device that carries app audio into the
    correction: BlackHole (macOS), VB-CABLE (Windows), a monitor source (Linux)."""
    if IS_MAC:
        return "BlackHole 2ch"
    if IS_WIN:
        return "CABLE Output (VB-Audio Virtual Cable)"
    return "Loopback"


def pid_alive(pid: int) -> bool:
    try:
        if IS_WIN:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                 capture_output=True, text=True, timeout=3).stdout
            return str(pid) in out
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def terminate_pid(pid: int, force: bool = False) -> None:
    """Best-effort terminate (or force-kill) a PID, cross-platform."""
    try:
        if IS_WIN:
            args = ["taskkill", "/PID", str(pid), "/T"] + (["/F"] if force else [])
            subprocess.run(args, capture_output=True, timeout=3)
        else:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
    except Exception:
        pass


def find_pids_by_binary(binary: str) -> list[int]:
    """PIDs of running processes for `binary` (absolute path or name). Sweeps up
    strays a lost PID-file would miss. Empty on any error."""
    try:
        if IS_WIN:
            name = os.path.basename(binary)
            out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH", "/FO", "CSV"],
                                 capture_output=True, text=True, timeout=3).stdout
            pids = []
            for line in out.splitlines():
                cols = [c.strip('"') for c in line.split(",")]
                if len(cols) > 1 and cols[1].isdigit():
                    pids.append(int(cols[1]))
            return pids
        out = subprocess.run(["pgrep", "-f", binary],
                             capture_output=True, text=True, timeout=3).stdout
        return [int(t) for t in out.split() if t.isdigit()]
    except Exception:
        return []


def termination_signals() -> list:
    """Catchable termination signals that exist on this platform (SIGHUP is
    Unix-only; touching signal.SIGHUP on Windows raises AttributeError)."""
    sigs = [signal.SIGTERM, signal.SIGINT]
    if hasattr(signal, "SIGHUP"):
        sigs.append(signal.SIGHUP)
    return sigs


def bin_dir() -> str:
    """Where we keep helper binaries we downloaded (the CamillaDSP engine).

    Under the app's own home rather than anywhere system-wide, so installation needs no
    administrator rights on any platform — which is the difference between "run the
    installer" and "ask IT".
    """
    from .store import home
    return os.path.join(home(), "bin")


def find_camilla_binary(explicit: str | None = None) -> str | None:
    """Locate the CamillaDSP engine, or None.

    Searched in order: an explicit path, our own bin dir, PATH, then the working
    directory. That last one is only a courtesy for running from a source checkout —
    relying on it was the original bug. `os.path.abspath(name)` resolves a bare filename
    against the CURRENT DIRECTORY, so the engine was only findable when the app happened
    to be launched from the repo root. Any packaged install, any desktop shortcut, and any
    double-clickable launcher starts somewhere else and failed with "binary not found".
    """
    name = camilla_binary_name()
    cands = []
    if explicit:
        cands.append(explicit)
    cands.append(os.path.join(bin_dir(), name))
    from shutil import which
    found = which(name)
    if found:
        cands.append(found)
    cands.append(os.path.join(os.getcwd(), name))
    for c in cands:
        if c and os.path.isfile(c) and (IS_WIN or os.access(c, os.X_OK)):
            return os.path.abspath(c)
    return None


def camilla_release_asset() -> tuple[str, str] | None:
    """(asset filename, archive kind) of the CamillaDSP release build for this machine.

    Names follow the upstream GitHub release convention. Returns None on a platform/arch
    combination upstream does not publish, so the caller can say so instead of
    downloading something that will not run.
    """
    import platform
    m = platform.machine().lower()
    arm = m in ("arm64", "aarch64")
    # Upstream spells 64-bit Intel "amd64", NOT "x86_64". We had x86_64 for both
    # Windows and Intel macOS, so those two downloads 404'd -- the Windows installer
    # could never have worked, which went unnoticed because it was never run on real
    # Windows hardware. Verified against the v4.1.3 asset list.
    if IS_WIN:
        return ("camilladsp-windows-amd64.zip", "zip") if not arm else None
    if IS_MAC:
        return (f"camilladsp-macos-{'aarch64' if arm else 'amd64'}.tar.gz", "tar.gz")
    if IS_LINUX:
        if arm:
            return ("camilladsp-linux-aarch64.tar.gz", "tar.gz")
        if m.startswith("armv7"):
            return ("camilladsp-linux-armv7.tar.gz", "tar.gz")
        if m.startswith("armv6"):
            return ("camilladsp-linux-armv6.tar.gz", "tar.gz")
        return ("camilladsp-linux-amd64.tar.gz", "tar.gz")
    return None


#: Sample-format names, which CamillaDSP RENAMED between 3.x and 4.x. They are mutually
#: exclusive, not aliases: 3.x accepts only S16LE/S24LE/S24LE3/S32LE/FLOAT32LE/FLOAT64LE
#: and 4.x accepts only S16/S24/S32/F32. Emitting the wrong set fails config parsing with
#: nothing but "Invalid config file!", so the engine never starts and no format fallback
#: can rescue it.
_FORMATS_V4 = ["F32", "S32", "S24", "S16"]
_FORMATS_V3 = ["FLOAT32LE", "S32LE", "S24LE", "S24LE3", "S16LE"]
#: The 4.x names are additionally BACKEND-dependent, which the version story above missed:
#: the Alsa backend takes explicit-endianness names (F32_LE, S32_LE, S24_3_LE, S16_LE) and
#: rejects the CoreAudio/WASAPI spellings outright. Found on the first-ever Pi run — the
#: config failed to parse with "unknown variant `F32`" from an engine whose version was
#: exactly the one we pinned. Same failure shape as the 3.x/4.x rename: invisible until the
#: engine on that OS actually reads the file.
_FORMATS_V4_ALSA = ["F32_LE", "S32_LE", "S24_3_LE", "S16_LE"]
_fmt_cache: dict[str, list[str]] = {}


def camilla_version(binary: str) -> tuple[int, ...]:
    """(major, minor, patch) of the engine binary, or () if it cannot be asked."""
    try:
        r = subprocess.run([binary, "--version"], capture_output=True, timeout=10,
                           **popen_kwargs())
        txt = (r.stdout or b"").decode(errors="ignore") + \
              (r.stderr or b"").decode(errors="ignore")
    except Exception:
        return ()
    import re
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", txt)
    return tuple(int(g) for g in m.groups()) if m else ()


def camilla_formats(binary: str) -> list[str]:
    """Sample formats this engine accepts, best first (widest to narrowest).

    Asked of the binary rather than assumed, because the names changed in 4.0 and a
    mismatch is invisible: the config simply fails to parse. Cached per binary path.
    """
    if binary in _fmt_cache:
        return _fmt_cache[binary]
    v = camilla_version(binary)
    if v and v[0] < 4:
        out = list(_FORMATS_V3)
    elif camilla_backend() == "Alsa":
        out = list(_FORMATS_V4_ALSA)
    else:
        out = list(_FORMATS_V4)
    _fmt_cache[binary] = out
    return out


def popen_kwargs() -> dict:
    """Extra Popen arguments so a spawned helper does not flash a console window.

    Windows only: without CREATE_NO_WINDOW every engine start pops a black console over
    whatever the user is doing. Harmless on Unix, where the dict is empty.
    """
    if not IS_WIN:
        return {}
    # CREATE_NO_WINDOW alone, never OR'd with DETACHED_PROCESS: they are mutually
    # exclusive console modes in CreateProcess. The combination made powershell.exe
    # exit 0 having executed nothing — which silently broke .lnk creation — and can
    # do the same to other console children.
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"creationflags": flags} if flags else {}
