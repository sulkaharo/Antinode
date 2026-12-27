"""Fetch the CamillaDSP engine at runtime, for builds where install.py never ran.

A frozen Windows .exe has no installer step, so the engine has to arrive some other way. It
cannot simply be bundled: CamillaDSP is GPLv3 and this project is Apache-2.0, so shipping the
two in one binary would put the whole thing under the GPL. Downloading it on first run into
`~/.corrector/bin` keeps the two separate, which is the same arrangement the installer
produces and the reason the engine has never been vendored here.

⚠️ This duplicates the download logic in `install.py` rather than sharing it, deliberately.
`install.py` must run on a bare system Python before anything is installed, so it may not
import from this package — `tests/test_install.py` enforces that. The version pin is asserted
to match by `tests/test_engine.py`, so the two cannot drift silently.

stdlib only, for the same reason install.py is: this can run very early.
"""
from __future__ import annotations

import os
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile

from . import plat

#: Keep in step with install.py's CAMILLA_VERSION. Asserted equal by the tests, because the
#: exporter emits a schema that a different major will reject outright — a 3.x engine refuses
#: 4.x sample-format names and simply fails to start.
CAMILLA_VERSION = "v4.1.3"
CAMILLA_BASE = "https://github.com/HEnquist/camilladsp/releases/download"


def engine_url() -> str | None:
    """Download URL for this machine's engine build, or None if unpublished for it."""
    asset = plat.camilla_release_asset()
    if asset is None:
        return None
    return f"{CAMILLA_BASE}/{CAMILLA_VERSION}/{asset[0]}"


def ensure_engine(progress=None) -> tuple[str | None, str]:
    """(path to the engine, message). Downloads it only if it is not already there.

    Never raises: a failure returns (None, reason) so the caller can show it rather than
    dying. The reason is written for someone reading it in a status bar, and always says what
    to do by hand.
    """
    def say(msg):
        if progress:
            try:
                progress(msg)
            except Exception:
                pass

    have = plat.find_camilla_binary()
    if have:
        return have, f"engine present: {have}"

    asset = plat.camilla_release_asset()
    url = engine_url()
    if asset is None or url is None:
        return None, ("no CamillaDSP build is published for this platform and CPU -- build it "
                      "from source and put it in " + plat.bin_dir())
    dest_dir = plat.bin_dir()
    name = plat.camilla_binary_name()
    dest = os.path.join(dest_dir, name)
    try:
        os.makedirs(dest_dir, exist_ok=True)
        say(f"downloading {asset[0]}")
        with tempfile.TemporaryDirectory() as td:
            archive = os.path.join(td, asset[0])
            with urllib.request.urlopen(url, timeout=120) as r, open(archive, "wb") as fh:
                shutil.copyfileobj(r, fh)
            say("extracting")
            if asset[1] == "zip":
                with zipfile.ZipFile(archive) as z:
                    z.extractall(td)
            else:
                # filter="data" refuses absolute paths and traversal in the archive. Default
                # on 3.14, explicit here because this runs on whatever the user has.
                with tarfile.open(archive) as t:
                    t.extractall(td, filter="data")
            found = None
            for root, _dirs, files in os.walk(td):
                if name in files:
                    found = os.path.join(root, name)
                    break
            if not found:
                return None, f"{asset[0]} did not contain {name}"
            shutil.copy2(found, dest)
        if not plat.IS_WIN:
            os.chmod(dest, 0o755)
    except (urllib.error.URLError, OSError, zipfile.BadZipFile, tarfile.TarError) as e:
        return None, (f"could not fetch the audio engine ({e}). Download {asset[0]} from "
                      f"{CAMILLA_BASE}/{CAMILLA_VERSION}/ by hand and put it in {dest_dir}")
    return dest, f"audio engine installed to {dest}"
