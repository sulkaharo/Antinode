"""Tests for the runtime engine fetch, and for the Windows build definition.

Neither can be verified properly on a Mac — the exe has to be built on Windows and the
download needs the network. So these test the things that *can* be checked here, which are
mostly the ones that silently rot: a version pin drifting out of step with the installer, a
path in the spec file pointing at a file that has been moved or renamed, and the GPL engine
finding its way into an Apache-2.0 binary.
"""
import ast
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "src"))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from corrector import engine, fingerprint, plat   # noqa: E402


def test_version_matches_installer():
    """engine.py and install.py must pin the same CamillaDSP version.

    They cannot share the constant: install.py runs on a bare system Python before this
    package exists, so it may not import from it. A drift between the two is a real bug —
    a 3.x engine rejects the 4.x sample-format names the exporter writes and simply refuses
    to start — so it is asserted instead.
    """
    src = open(os.path.join(ROOT, "install.py"), encoding="utf-8").read()
    m = re.search(r'^CAMILLA_VERSION\s*=\s*"([^"]+)"', src, re.M)
    assert m, "install.py no longer defines CAMILLA_VERSION at module level"
    assert m.group(1) == engine.CAMILLA_VERSION, (
        f"install.py pins {m.group(1)}, engine.py pins {engine.CAMILLA_VERSION}")


def test_engine_url_is_wellformed():
    url = engine.engine_url()
    asset = plat.camilla_release_asset()
    if asset is None:                     # no published build for this machine
        assert url is None
        return
    assert url.startswith("https://github.com/HEnquist/camilladsp/releases/download/")
    assert engine.CAMILLA_VERSION in url
    assert url.endswith(asset[0])


class _no_engine:
    """Context manager: pretend no engine is installed anywhere.

    Setting CORRECTOR_HOME to a temp dir is NOT enough — find_camilla_binary also searches
    PATH and the repository root, and a developer machine has an engine in both. Without
    this, the tests below quietly exercise the already-installed path instead of the one
    they name.
    """

    def __enter__(self):
        self._real = plat.find_camilla_binary
        plat.find_camilla_binary = lambda *a, **k: None
        self._url = engine.urllib.request.urlopen
        engine.urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("this test must not reach the network"))
        return self

    def __exit__(self, *exc):
        plat.find_camilla_binary = self._real
        engine.urllib.request.urlopen = self._url
        return False


def test_ensure_engine_reports_unsupported_platform_without_raising():
    """No published build must produce a message, never an exception."""
    real = plat.camilla_release_asset
    plat.camilla_release_asset = lambda *a, **k: None
    try:
        with _no_engine():
            got, why = engine.ensure_engine()
        assert got is None, got
        assert "no CamillaDSP build is published" in why
    finally:
        plat.camilla_release_asset = real


def test_ensure_engine_reports_a_download_failure_with_instructions():
    """A failed fetch must return a reason that says what to do by hand, not raise."""
    real = plat.find_camilla_binary
    plat.find_camilla_binary = lambda *a, **k: None
    realurl = engine.urllib.request.urlopen

    def boom(*a, **k):
        raise engine.urllib.error.URLError("no route to host")
    engine.urllib.request.urlopen = boom
    try:
        with tempfile.TemporaryDirectory() as home:
            old = os.environ.get("CORRECTOR_HOME")
            os.environ["CORRECTOR_HOME"] = home
            try:
                got, why = engine.ensure_engine()
            finally:
                if old is None:
                    del os.environ["CORRECTOR_HOME"]
                else:
                    os.environ["CORRECTOR_HOME"] = old
        if plat.camilla_release_asset() is None:
            return                      # nothing to download on this platform anyway
        assert got is None, got
        assert "no route to host" in why, why
        assert "by hand" in why, "the message must say how to recover"
    finally:
        plat.find_camilla_binary = real
        engine.urllib.request.urlopen = realurl


def test_ensure_engine_returns_an_existing_binary_without_downloading():
    """An engine already on disk must be returned as-is. This runs on every Play, so a
    needless download there would be both slow and rude."""
    real = plat.find_camilla_binary
    plat.find_camilla_binary = lambda *a, **k: "/somewhere/camilladsp"
    realurl = engine.urllib.request.urlopen
    engine.urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("ensure_engine downloaded despite an installed engine"))
    try:
        got, why = engine.ensure_engine()
        assert got == "/somewhere/camilladsp", got
        assert "present" in why, why
    finally:
        plat.find_camilla_binary = real
        engine.urllib.request.urlopen = realurl


def test_engine_is_stdlib_only():
    """engine.py may import nothing but the stdlib and .plat.

    It runs before anything is guaranteed to be importable, and its whole job is to be
    available at that moment.
    """
    tree = ast.parse(open(os.path.join(ROOT, "src", "corrector", "engine.py"), encoding="utf-8").read())
    allowed = {"os", "shutil", "tarfile", "tempfile", "urllib", "urllib.error",
               "urllib.request", "zipfile", "__future__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for n in node.names:
                assert n.name in allowed, f"engine.py imports {n.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.level:                       # relative: from . import plat
                assert [n.name for n in node.names] == ["plat"], ast.dump(node)
            else:
                assert node.module in allowed, f"engine.py imports from {node.module}"


# ---- the Windows build definition -------------------------------------------

SPEC = os.path.join(ROOT, "windows", "Antinode.spec")


def test_spec_and_scripts_exist():
    for p in ("windows/Antinode.spec", "windows/antinode_main.py", "windows/build_exe.cmd",
              "windows/antinode.ico", ".github/workflows/windows-exe.yml"):
        assert os.path.isfile(os.path.join(ROOT, p)), f"missing {p}"


def test_spec_root_resolves_to_the_checkout():
    """The spec's own ROOT must come out as the repository root.

    PyInstaller injects SPECPATH as the spec's *directory*, not the spec file, so one
    dirname is right and two silently resolve to the parent of the checkout — where every
    path in the spec then fails to exist. This evaluates the spec's real expression rather
    than trusting it, because the first version of this file got it wrong and the test that
    was supposed to catch it computed ROOT itself and so agreed with nothing.
    """
    src = open(SPEC, encoding="utf-8").read()
    m = re.search(r"^ROOT = (.+?)\s*(?:#.*)?$", src, re.M)
    assert m, "the spec no longer assigns ROOT on one line"
    got = eval(m.group(1), {"os": os, "SPECPATH": os.path.join(ROOT, "windows")})
    assert os.path.samefile(got, ROOT), f"spec ROOT resolves to {got}, expected {ROOT}"


def test_spec_paths_all_exist():
    """Every path the spec hardcodes must exist. A wrong one fails only on Windows, where
    nobody here will see it for days."""
    src = open(SPEC, encoding="utf-8").read()
    found = re.findall(r'os\.path\.join\(ROOT, "([^"]+)", "([^"]+)"\)', src)
    assert found, "no ROOT-relative paths found — has the spec been restructured?"
    for rel in found:
        assert os.path.exists(os.path.join(ROOT, *rel)), (
            f"spec references a missing path: {os.path.join(*rel)}")


def test_spec_bundles_every_design_module():
    """fingerprint.py hashes the design modules' source text, which a frozen build has none
    of unless the spec bundles it. Miss one and every saved profile looks stale.

    The spec derives the list from DESIGN_MODULES rather than repeating it; this asserts it
    still does, because a hardcoded copy is exactly what would drift.
    """
    src = open(SPEC, encoding="utf-8").read()
    assert "from corrector.fingerprint import DESIGN_MODULES" in src
    assert "DESIGN_SOURCES = [" in src
    for m in fingerprint.DESIGN_MODULES:
        assert os.path.isfile(os.path.join(ROOT, "src", "corrector", m)), m


def test_spec_collects_imgui_but_not_the_two_non_packages():
    """imgui_bundle has no upstream hook and must be collected here.

    sounddevice and soundfile must NOT go through collect_all: both are single modules
    rather than packages, so it skips them with a warning and collects nothing, while
    looking like it worked. Their DLLs come from pyinstaller-hooks-contrib instead, and the
    proof they arrived is the --selftest check that reads the library versions.
    """
    src = open(SPEC, encoding="utf-8").read()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert 'collect_all("imgui_bundle")' in code
    for mod in ("sounddevice", "soundfile"):
        assert f'collect_all("{mod}")' not in code, (
            f"collect_all does not work on {mod} — it is a module, not a package")


def test_spec_does_not_bundle_the_gpl_engine():
    """CamillaDSP is GPLv3; this project is Apache-2.0. Bundling the two in one binary would
    place the whole binary under the GPL, so the engine is downloaded at runtime instead.

    This is a licensing constraint, not a packaging preference, which is why it is a test.
    """
    src = open(SPEC, encoding="utf-8").read()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "camilladsp" not in code.lower(), (
        "the spec appears to bundle camilladsp — it is GPLv3, see engine.py")


def test_entry_script_defaults_to_the_gui_and_survives_no_console():
    """A double-clicked exe gets no arguments and has no stdout. Both are handled in the
    entry script, and both are invisible until someone double-clicks the thing."""
    path = os.path.join(ROOT, "windows", "antinode_main.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    fns = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert {"main", "selftest", "_redirect_output", "_log_path"} <= fns, sorted(fns)
    src = open(path, encoding="utf-8").read()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert '"gui", "--imgui"' in code, "the frozen app must default to the GUI"
    assert "freeze_support" in code, "without this a child process re-runs the whole app"
    assert "sys.stdout is None" in code and "sys.stderr is None" in code


def test_selftest_passes_from_source():
    """Run the frozen build's own selftest here, from source.

    It cannot prove the bundle is good — only Windows can — but it does prove the checks
    themselves work, which is what would otherwise be discovered by a green CI run that
    tested nothing.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "antinode_main", os.path.join(ROOT, "windows", "antinode_main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.selftest() == 0


def test_workflow_builds_tests_and_verifies():
    """The workflow must do more than compile: a build that produces a broken exe and
    reports success is worse than no build at all."""
    wf = open(os.path.join(ROOT, ".github", "workflows", "windows-exe.yml"), encoding="utf-8").read()
    assert "windows-latest" in wf
    assert "run_tests.py" in wf, "CI must run the suite on Windows, not only freeze"
    assert "--selftest" in wf, "CI must actually run the exe it built"
    assert "Start-Process" in wf and "-Wait" in wf, (
        "a GUI-subsystem exe does not block the shell; without -Wait the exit code is lost")
    assert "upload-artifact" in wf
    # `push_tags:` is not a GitHub Actions trigger, and a typo'd key is silently ignored.
    assert "push_tags" not in wf
