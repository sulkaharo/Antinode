"""Entry point for the frozen Windows Antinode Web/Desktop app (pywebview / Edge WebView2).

Redirects stdout/stderr to %USERPROFILE%\\.corrector\\antinode.log when running windowed
(no console), supports `--selftest` for CI verification, and launches the local HTTP
server + native Edge WebView2 desktop window on an auto-selected localhost port.
"""
from __future__ import annotations

import os
import sys


def _log_path() -> str:
    home = os.environ.get("CORRECTOR_HOME") or os.path.join(
        os.path.expanduser("~"), ".corrector"
    )
    os.makedirs(home, exist_ok=True)
    return os.path.join(home, "antinode.log")


def _redirect_output() -> None:
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        fh = open(_log_path(), "w", buffering=1, encoding="utf-8", errors="replace")
    except OSError:
        import io
        fh = io.StringIO()
    if sys.stdout is None:
        sys.stdout = fh
    if sys.stderr is None:
        sys.stderr = fh


def selftest() -> int:
    bad = []

    def check(what, fn):
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        print(f"{'ok  ' if ok else 'FAIL'} {what}: {detail}")
        if not ok:
            bad.append(what)

    def _webview():
        import webview
        return bool(webview), f"pywebview {getattr(webview, '__version__', '?')}"

    def _web_app():
        from corrector import web_app
        return web_app._DIST_DIR.is_dir(), str(web_app._DIST_DIR)

    def _ui_index():
        from corrector import web_app
        idx = web_app._DIST_DIR / "index.html"
        return idx.is_file(), str(idx)

    def _fingerprint():
        from corrector import fingerprint
        per = fingerprint.per_module()
        gone = sorted(k for k, v in per.items() if v == "missing")
        return not gone, (f"{fingerprint.design_fingerprint()} over {len(per)} modules"
                          if not gone else f"unhashable: {gone}")

    def _audio_libs():
        import sounddevice
        import soundfile
        return True, f"portaudio {sounddevice.get_portaudio_version()[0]}, {soundfile.__libsndfile_version__}"

    check("pywebview", _webview)
    check("web_app", _web_app)
    check("ui/dist/index.html", _ui_index)
    check("design fingerprint", _fingerprint)
    check("audio libraries", _audio_libs)

    print(f"selftest FAILED: {', '.join(bad)}" if bad else "selftest passed")
    return 1 if bad else 0


def main() -> None:
    import multiprocessing
    multiprocessing.freeze_support()

    _redirect_output()
    if "--selftest" in sys.argv:
        raise SystemExit(selftest())
    try:
        from corrector import web_app
        web_app.run(host="127.0.0.1", port=0, open_window=True)
    except Exception:
        import traceback
        traceback.print_exc()
        try:
            sys.stderr.flush()
        except Exception:
            pass
        raise SystemExit(f"Antinode failed to start. Details: {_log_path()}")


if __name__ == "__main__":
    main()
