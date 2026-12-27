"""Entry point for the frozen Windows build. Not used by source installs.

A source install runs `python -m corrector.cli gui --imgui` through a shortcut, so this file
exists only to give PyInstaller a script to analyse and to paper over two things that are
true of a windowed frozen app and of nothing else:

* `sys.stdout` and `sys.stderr` are **None** when there is no console, so the first `print()`
  anywhere in the app raises AttributeError and the window never appears. Everything is
  redirected to a log file before any of our code is imported.
* a double-clicked exe gets no arguments, so the GUI has to be the default rather than the
  usage message the CLI would otherwise print to a stream that does not exist.
"""
import os
import sys


def _log_path() -> str:
    home = os.environ.get("CORRECTOR_HOME") or os.path.join(
        os.path.expanduser("~"), ".corrector")
    os.makedirs(home, exist_ok=True)
    return os.path.join(home, "antinode.log")


def _redirect_output() -> None:
    """Point stdout/stderr at a log file when they do not exist.

    Truncated per run, not appended: the useful question is always "why did it fail just
    now", and an unbounded log in a directory nobody looks at is a slow leak.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        fh = open(_log_path(), "w", buffering=1, encoding="utf-8", errors="replace")
    except OSError:
        # Last resort: swallowing writes is survivable, an exception here is not — it would
        # kill the app before it opened, over a log file.
        import io
        fh = io.StringIO()
    if sys.stdout is None:
        sys.stdout = fh
    if sys.stderr is None:
        sys.stderr = fh


def selftest() -> int:
    """Check the things that *only* break when frozen. Exit code 0 if the build is sound.

    This is what CI runs, and it is the only check that can catch a bad bundle: a missing
    module or data file is invisible to the unit tests (which run from source, where every
    file is present) and reaches the user as a window that never opens.

    Each check corresponds to one of the collection problems documented in Antinode.spec.
    Deliberately touches no audio hardware — a CI runner has none.
    """
    bad = []

    def check(what, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        print(f"{'ok  ' if ok else 'FAIL'} {what}: {detail}")
        if not ok:
            bad.append(what)

    def _imgui():
        from imgui_bundle import hello_imgui, imgui, implot
        return bool(imgui and implot and hello_imgui), "imgui_bundle imports"

    def _gui_module():
        # Imported by string dispatch in cli.py, so PyInstaller cannot see it. This is the
        # single most likely thing to be missing from the bundle.
        from corrector import gui_imgui
        return hasattr(gui_imgui, "gui"), "corrector.gui_imgui imports"

    def _assets():
        from corrector import gui_imgui
        d = os.path.join(os.path.dirname(os.path.abspath(gui_imgui.__file__)), "assets")
        return os.path.isdir(d), d

    def _drivers():
        from corrector import drivers
        p = drivers._data_path()
        return os.path.isfile(p), p

    def _fingerprint():
        # The subtle one: hashing works but returns "missing" for every module if the design
        # sources were not bundled, which would silently mark every saved profile as stale.
        from corrector import fingerprint
        per = fingerprint.per_module()
        gone = sorted(k for k, v in per.items() if v == "missing")
        return not gone, (f"{fingerprint.design_fingerprint()} over {len(per)} modules"
                          if not gone else f"unhashable: {gone}")

    def _audio_libs():
        # The DLLs, not the devices: importing these loads PortAudio and libsndfile.
        import sounddevice
        import soundfile
        return True, f"portaudio {sounddevice.get_portaudio_version()[0]}, {soundfile.__libsndfile_version__}"

    def _design():
        # Really design a filter from a synthetic impulse response, so a broken scipy in the
        # bundle shows up here rather than the first time someone measures a room. A single
        # channel of a short IR is well under a second.
        import numpy as np
        from corrector import design
        fs = 48000
        rng = np.random.default_rng(0)
        ir = np.zeros(8192)
        ir[64] = 1.0
        ir[300:800] += 0.05 * rng.standard_normal(500)   # a little decay to correct
        c = design.design_channel([ir], fs, taps=2048)
        n = len(np.asarray(c.fir).ravel())
        return n > 0, f"designed a {n}-tap filter"

    check("imgui_bundle", _imgui)
    check("gui module", _gui_module)
    check("assets", _assets)
    check("driver database", _drivers)
    check("design fingerprint", _fingerprint)
    check("audio libraries", _audio_libs)
    check("numerics", _design)

    print(f"selftest FAILED: {', '.join(bad)}" if bad else "selftest passed")
    return 1 if bad else 0


def main() -> None:
    import multiprocessing
    multiprocessing.freeze_support()   # or a child process re-runs this whole app, forever

    _redirect_output()
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())
    if len(sys.argv) == 1:
        sys.argv += ["gui", "--imgui"]
    try:
        from corrector.cli import main as cli_main
        cli_main()
    except Exception:
        # With no console the traceback would vanish, and "nothing happened when I
        # double-clicked it" is the least debuggable bug report there is.
        import traceback
        traceback.print_exc()
        try:
            sys.stderr.flush()
        except Exception:
            pass
        raise SystemExit(f"Antinode failed to start. Details: {_log_path()}")


if __name__ == "__main__":
    main()
