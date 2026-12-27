"""The installer and the platform paths it depends on.

install.py runs before anything is installed, so it must be stdlib-only and must work on
a machine where Antinode is not importable. These tests load it as a plain file for that
reason, and exercise all three OS branches on whichever one we happen to be running.
"""
import importlib.util
import os
import subprocess
import tempfile

from corrector import plat


def _install_module():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location("inst", os.path.join(root, "install.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_installer_imports_only_stdlib():
    """It runs before pip does. A numpy import here would make it unrunnable."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "install.py"), encoding="utf-8").read()
    for banned in ("import numpy", "import scipy", "from corrector", "import corrector",
                   "import soundfile", "import yaml"):
        assert banned not in src, f"install.py must not {banned}"


#: Where the bootstrap scripts live after the src-layout reorganisation: the shared POSIX
#: one in scripts/, the Windows one in windows/, and a thin per-platform entry point in
#: mac/ and linux/ pointing at the shared script.
BOOTSTRAPS = {
    "windows/bootstrap.cmd": "cmd",
    "scripts/bootstrap.sh": "sh",
}
ENTRY_POINTS = ("mac/Bootstrap Antinode.command", "linux/bootstrap.sh")


def test_every_os_writes_a_launcher_pointing_at_the_maintained_gui():
    """The Studio Web/Desktop UI (`corrector.web_app`) is now the standard app across Pi,
    macOS, Windows, and Linux; launchers must open it rather than the legacy ImGui prototype."""
    m = _install_module()
    for tag, flags, expect in (("win", (True, False, False), "Antinode.cmd"),
                               ("mac", (False, True, False), "Antinode.command"),
                               ("linux", (False, False, True), "antinode.desktop")):
        m.IS_WIN, m.IS_MAC, m.IS_LINUX = flags
        with tempfile.TemporaryDirectory() as td:
            m.ROOT = td
            p = m.write_launcher(os.path.join(td, "py"))
            assert os.path.basename(p) == expect, f"{tag}: got {p}"
            body = open(p, encoding="utf-8").read()
            assert "corrector.web_app" in body, f"{tag}: launcher opens the wrong GUI"
            assert td in body, f"{tag}: launcher does not cd into the install dir"
            # chmod is a no-op on NTFS, so the exec bit is only checkable when the
            # test itself runs on POSIX.
            if not flags[0] and os.name != "nt":
                assert os.stat(p).st_mode & 0o111, f"{tag}: launcher not executable"


def test_windows_launcher_uses_crlf_and_pythonw():
    """A .cmd with bare LF endings misbehaves on older Windows shells, and python.exe
    would leave a console window open behind the app."""
    m = _install_module()
    m.IS_WIN, m.IS_MAC, m.IS_LINUX = True, False, False
    with tempfile.TemporaryDirectory() as td:
        m.ROOT = td
        # pythonw.exe does not exist here, so it must fall back to python.exe rather
        # than emit a path to a file that isn't there
        p = m.write_launcher(os.path.join(td, "python.exe"))
        raw = open(p, "rb").read()
        assert b"\r\n" in raw and b"\n\r\n" not in raw.replace(b"\r\n", b"\n\r\n")[:0] + raw
        assert b"python.exe" in raw


def test_release_asset_names_agree_between_installer_and_app():
    """plat.camilla_release_asset() and the installer must not drift apart, or the app
    will look for a binary the installer never fetched."""
    m = _install_module()
    for flags in ((False, True, False), (False, False, True)):
        m.IS_WIN, m.IS_MAC, m.IS_LINUX = flags
        plat.IS_WIN, plat.IS_MAC, plat.IS_LINUX = flags
        try:
            assert m.camilla_asset() == plat.camilla_release_asset()
        finally:
            import sys
            plat.IS_MAC = sys.platform == "darwin"
            plat.IS_WIN = sys.platform.startswith("win")
            plat.IS_LINUX = sys.platform.startswith("linux")


def test_binary_discovery_prefers_our_bin_dir_over_cwd():
    """The original bug: abspath() on a bare filename resolves against the CURRENT
    DIRECTORY, so the engine was only findable when launched from the repo root."""
    with tempfile.TemporaryDirectory() as td:
        bindir = os.path.join(td, "bin")
        os.makedirs(bindir)
        name = plat.camilla_binary_name()
        target = os.path.join(bindir, name)
        with open(target, "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(target, 0o755)
        real = plat.bin_dir
        plat.bin_dir = lambda: bindir
        try:
            found = plat.find_camilla_binary()
            assert found == os.path.abspath(target), found
            # an explicit path still wins
            assert plat.find_camilla_binary(target) == os.path.abspath(target)
            # a nonexistent explicit path falls through rather than being returned
            assert plat.find_camilla_binary(os.path.join(td, "nope")) == \
                os.path.abspath(target)
        finally:
            plat.bin_dir = real


def test_popen_kwargs_is_empty_off_windows():
    real = plat.IS_WIN
    try:
        plat.IS_WIN = False
        assert plat.popen_kwargs() == {}
        plat.IS_WIN = True
        kw = plat.popen_kwargs()
        assert kw == {} or "creationflags" in kw
    finally:
        plat.IS_WIN = real


def test_uv_is_preferred_but_never_required():
    """uv is the default path; a machine without it must still install successfully.
    Hard-requiring a tool that isn't in most distros would be a bad trade for an
    open-source project, so the venv+pip path stays alive and is exercised here."""
    m = _install_module()
    assert callable(m.find_uv) and callable(m.make_venv_uv)
    assert callable(m.make_venv) and callable(m.install_packages), "fallback path gone"
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "install.py"), encoding="utf-8").read()
    assert "ANTINODE_NO_UV" in src, "no way to force the fallback path"
    # the fallback must be reachable from main(), not just defined
    assert "falling back to venv + pip" in src


def test_uv_bootstrap_does_not_pipe_a_remote_script_into_a_shell():
    """uv is bootstrapped with 'pip install uv' from PyPI, not by fetching and executing
    the upstream shell installer. Same publisher, but a package install is auditable and
    uninstallable, and does not run an arbitrary downloaded script."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "install.py"), encoding="utf-8").read()
    for bad in ("astral.sh/uv/install.sh", "install.ps1 | iex", "curl -LsSf",
                "shell=True"):
        assert bad not in src, f"install.py should not use {bad!r}"
    assert '"-m", "pip", "install", "--quiet", "uv"' in src


def test_compound_uv_command_is_split_for_argv():
    """find_uv() may return 'python -m uv' when uv installs off PATH. Passing that as a
    single argv element would try to exec a file with a space in its name."""
    m = _install_module()
    assert m._cmd("uv") == ["uv"]
    assert m._cmd("/usr/bin/python3 -m uv") == ["/usr/bin/python3", "-m", "uv"]


def test_old_system_python_is_not_a_dead_end_when_uv_is_available():
    """The point of preferring uv: it can fetch an interpreter. Without uv an old Python
    must still fail loudly rather than install something that cannot run."""
    m = _install_module()
    real = m.sys.version_info
    try:
        m.sys.version_info = (3, 9, 0)      # older than Antinode's minimum
        m.check_python(True)                # with uv: must return, not raise
        raised = False
        try:
            m.check_python(False)
        except SystemExit:
            raised = True
        assert raised, "without uv, too-old Python must fail rather than proceed"
    finally:
        m.sys.version_info = real


def _root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_bootstrap_scripts_exist_for_every_platform():
    """install.py needs Python; Windows ships none. The bootstrap scripts exist to break
    that chicken-and-egg by obtaining uv, which is a single static binary that can then
    fetch Python itself."""
    for name in BOOTSTRAPS:
        p = os.path.join(_root(), name)
        assert os.path.isfile(p), f"{name} missing"
    for name in ("scripts/bootstrap.sh",) + ENTRY_POINTS:
        if os.name == "nt":
            # NTFS has no exec bit; what a mac/linux clone will get is the git index
            # mode, so assert that instead (100755, not 100644).
            r = subprocess.run(["git", "ls-files", "--format=%(objectmode)", name],
                               cwd=_root(), capture_output=True, text=True)
            if r.returncode != 0 or not r.stdout.strip():
                print(f"  (skipped exec-bit check for {name}: not a git checkout)")
                continue
            assert r.stdout.strip() == "100755", \
                f"{name} not executable in the git index ({r.stdout.strip()})"
        else:
            assert os.stat(os.path.join(_root(), name)).st_mode & 0o111, \
                f"{name} not executable"


def test_bootstrap_runs_install_with_no_project():
    """Without --no-project, `uv run` sees pyproject.toml and builds the project before
    running the script — so a build failure would preempt install.py's own diagnostics,
    which are the thing that tells the user what to fix."""
    for name in BOOTSTRAPS:
        src = open(os.path.join(_root(), name), encoding="utf-8").read()
        assert "uv run --no-project" in src, f"{name} must pass --no-project"
        assert "install.py" in src


def test_bootstrap_prefers_package_managers_over_piping_a_script_to_a_shell():
    """We may print the upstream curl|sh one-liner for the user to run themselves, but we
    must not execute it. Windows uses winget (signed, from the OS package manager)."""
    win = open(os.path.join(_root(), "windows/bootstrap.cmd"), encoding="utf-8").read()
    sh = open(os.path.join(_root(), "scripts/bootstrap.sh"), encoding="utf-8").read()
    assert "winget install --id astral-sh.uv" in win
    for src, name in ((win, "windows/bootstrap.cmd"), (sh, "scripts/bootstrap.sh")):
        # the one-liner may appear only inside an echo/print for the user to copy
        for line in src.splitlines():
            s = line.strip()
            if "astral.sh/uv/install" in s:
                assert s.startswith(("echo", "#", "rem")), \
                    f"{name} executes a remote installer: {s}"


def test_windows_loopback_capture_is_configured_correctly():
    """WASAPI can capture what other apps are playing with no virtual cable, but only in
    shared mode — so `exclusive` must be false or the engine rejects the config."""
    from corrector.export import _capture_stanza
    st = _capture_stanza("Wasapi", "Speakers", 2, "F32", True)
    assert st["loopback"] is True
    assert st["exclusive"] is False, "WASAPI loopback is shared-mode only"
    # not requested, or a different backend: no loopback keys at all
    assert "loopback" not in _capture_stanza("Wasapi", "Line In", 2, "F32", False)
    assert "loopback" not in _capture_stanza("CoreAudio", "BlackHole 2ch", 2, "F32", True)
    assert "loopback" not in _capture_stanza("Alsa", "hw:1", 2, "S32", True)


def test_platform_entry_points_resolve_to_the_shared_bootstrap():
    """mac/ and linux/ hold thin wrappers over scripts/bootstrap.sh. A wrong relative path
    here is a first-run failure for a new user, and nothing else would catch it."""
    root = _root()
    for name in ENTRY_POINTS:
        body = open(os.path.join(root, name), encoding="utf-8").read()
        assert "scripts/bootstrap.sh" in body, f"{name} does not point at the shared script"
        # $(dirname "$0")/.. must actually reach the repo root from that subdirectory
        target = os.path.normpath(os.path.join(root, os.path.dirname(name),
                                               "../scripts/bootstrap.sh"))
        assert os.path.isfile(target), target


def test_bootstraps_cd_to_the_repo_root_not_their_own_directory():
    """They live in subdirectories now, so `cd $(dirname $0)` would land in scripts/ or
    windows/ and every path after it would be wrong."""
    root = _root()
    sh = open(os.path.join(root, "scripts/bootstrap.sh"), encoding="utf-8").read()
    cmd = open(os.path.join(root, "windows/bootstrap.cmd"), encoding="utf-8").read()
    assert 'cd "$(dirname "$0")/.."' in sh, sh[:400]
    assert 'cd /d "%~dp0.."' in cmd, cmd[:400]
    # and the root they reach must be the one holding pyproject.toml
    assert os.path.isfile(os.path.join(root, "pyproject.toml"))


def test_src_layout_is_declared_to_the_build_backend():
    """Without package-dir the editable install points at a directory that no longer has
    the package, and `python -m corrector.cli` stops working -- including from the .app."""
    body = open(os.path.join(_root(), "pyproject.toml"), encoding="utf-8").read()
    assert 'package-dir = { "" = "src" }' in body
    assert os.path.isdir(os.path.join(_root(), "src", "corrector"))
    assert not os.path.exists(os.path.join(_root(), "corrector")), \
        "the old top-level package directory should be gone, not duplicated"
