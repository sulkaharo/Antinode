"""Tests for the CamillaDSP process controller.

This file exists because there were none, and the gap had a cost: `_spawn` referenced
`plat.popen_kwargs()` while `plat` was only ever imported *locally* in four other
methods, so pressing Play raised `NameError: name 'plat' is not defined` at the moment
the engine launched. Nothing in the suite touched that path.

These tests deliberately avoid opening audio devices or requiring a real engine binary.
They exercise the launch path far enough to catch a missing name, a bad argv, or a
config that fails to serialise — which is the class of bug that actually shipped.
"""
from __future__ import annotations

import os
import sys
import types
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [_ROOT, os.path.join(_ROOT, "src")]   # src layout

import numpy as np

from corrector import camilla, plat
from corrector.design import Correction

FS = 48000


def _corrs(n=2):
    out = {}
    for ch in range(n):
        fir = np.zeros(1024)
        fir[0] = 1.0
        out[ch] = Correction(fir=fir, fs=FS, taps=1024, latency_samples=0,
                             budget_taps=1024, level_db=-20.0)
    return out


def test_module_resolves_plat_at_import_time():
    """The regression itself: every `plat.` reference in this module must resolve from
    module scope, not from a local import someone can forget in the next method."""
    assert camilla.plat is plat
    for name in ("popen_kwargs", "camilla_backend", "camilla_binary_name",
                 "find_camilla_binary", "terminate_pid", "pid_alive",
                 "find_pids_by_binary"):
        assert hasattr(plat, name), name


def test_spawn_reports_a_missing_binary_instead_of_raising():
    """The whole launch path up to Popen, with a binary that cannot exist. It must come
    back False with a readable reason — any NameError/TypeError in config assembly,
    argv construction or popen_kwargs surfaces here instead of in the user's log."""
    with tempfile.TemporaryDirectory() as home:
        os.environ["CORRECTOR_HOME"] = home
        try:
            cam = camilla.Camilla(binary=os.path.join(home, "no-such-camilladsp"))
            # Assign AFTER construction on purpose. find_camilla_binary() documents a
            # search order that falls through an unusable explicit path to the installed
            # engine, so the constructor would hand us the real binary and this test
            # would launch it and grab the audio devices.
            cam.binary = os.path.join(home, "no-such-camilladsp")
            cfg = cam._config("corrected", FS, 2, _corrs(), "cap", "out",
                              channel_gains=None, channel_delays=None,
                              loudness=None, bass=None)
            # Stub the first-run engine fetch. Without this the missing-binary path now tries to
            # DOWNLOAD the engine (right for a frozen build with no installer, wrong in a test:
            # it would either hit the network or, worse, find the developer's real engine and
            # launch it, grabbing the audio devices).
            from corrector import engine
            real = engine.ensure_engine
            engine.ensure_engine = lambda progress=None: (None, "engine not found (stubbed)")
            try:
                assert cam._spawn(cfg, "corrected") is False
                assert "not found" in cam.error, cam.error
                assert cam.proc is None and cam.mode == ""
            finally:
                engine.ensure_engine = real
        finally:
            os.environ.pop("CORRECTOR_HOME", None)


def test_config_assembles_for_both_modes():
    """`_config` pulls in export, plat and the headroom calculation. Passthrough and
    corrected take different branches through all three."""
    with tempfile.TemporaryDirectory() as home:
        os.environ["CORRECTOR_HOME"] = home
        try:
            cam = camilla.Camilla(binary=os.path.join(home, "x"))
            for mode in ("passthrough", "corrected"):
                cfg = cam._config(mode, FS, 2, _corrs(), "cap", "out",
                                  channel_gains=None, channel_delays=None,
                                  loudness=None, bass=None)
                assert cfg["devices"]["capture"]["device"] == "cap"
                assert cfg["devices"]["playback"]["device"] == "out"
                assert cfg["devices"]["samplerate"] == FS
                # the backend must be this platform's, not a hardcoded one
                assert plat.camilla_backend() in repr(cfg["devices"])
        finally:
            os.environ.pop("CORRECTOR_HOME", None)


def test_hotswap_key_separates_volume_from_structure():
    """A volume change must hot-swap (same content key); a filter change must not.
    Getting this backwards either restarts the stream on every volume nudge or applies
    a new filter set without reloading it."""
    with tempfile.TemporaryDirectory() as home:
        os.environ["CORRECTOR_HOME"] = home
        try:
            cam = camilla.Camilla(binary=os.path.join(home, "x"))
            base = cam._config("corrected", FS, 2, _corrs(), "cap", "out",
                               channel_gains=None, channel_delays=None,
                               loudness=None, bass=None)
            louder = cam._config("corrected", FS, 2, _corrs(), "cap", "out",
                                 channel_gains=None, channel_delays=None,
                                 loudness=None, bass=None, makeup_db=6.0)
            restructured = cam._config("corrected", FS, 2, _corrs(), "cap", "other-out",
                                       channel_gains=None, channel_delays=None,
                                       loudness=None, bass=None)
            d0, c0 = cam._keys(base)
            d1, c1 = cam._keys(louder)
            d2, c2 = cam._keys(restructured)
            assert (d0, c0) == (d1, c1), "a gain change should not force a restart"
            assert d0 != d2, "a device change must force a restart"
        finally:
            os.environ.pop("CORRECTOR_HOME", None)


def test_sample_format_names_track_the_engine_version():
    """CamillaDSP RENAMED the sample formats in 4.0 and the two sets are mutually
    exclusive, not aliases. Emitting the wrong set fails config parsing outright, and the
    only symptom is "Invalid config file!" - so this must come from the binary, not a
    constant. 3.x: FLOAT32LE/S32LE/...  4.x: F32/S32/...
    """
    assert plat._FORMATS_V4[0] == "F32"
    assert plat._FORMATS_V3[0] == "FLOAT32LE"
    assert not set(plat._FORMATS_V3) & set(plat._FORMATS_V4), "the sets must not overlap"
    # And the 4.x names are BACKEND-dependent on top of version-dependent: Alsa wants
    # explicit-endianness spellings and rejects the CoreAudio/WASAPI ones. Found the first
    # time a config reached a Pi's engine -- "unknown variant `F32`" from the pinned version.
    assert plat._FORMATS_V4_ALSA[0] == "F32_LE"
    assert not set(plat._FORMATS_V4_ALSA) & set(plat._FORMATS_V4), "Alsa names are distinct"

    # camilla_formats picks by major version; exercise both without needing two binaries
    saved = plat._fmt_cache.copy()
    try:
        plat._fmt_cache.clear()
        plat._fmt_cache["/fake/v3"] = list(plat._FORMATS_V3)
        plat._fmt_cache["/fake/v4"] = list(plat._FORMATS_V4)
        assert plat.camilla_formats("/fake/v3")[0] == "FLOAT32LE"
        assert plat.camilla_formats("/fake/v4")[0] == "F32"
    finally:
        plat._fmt_cache.clear()
        plat._fmt_cache.update(saved)


def test_release_asset_uses_upstreams_amd64_spelling():
    """Upstream names 64-bit Intel assets "amd64", never "x86_64". We had x86_64 for
    Windows and Intel macOS, so both downloads 404'd - the Windows installer could not
    have worked. Verified against the v4.1.3 asset list."""
    a = plat.camilla_release_asset()
    assert a is not None
    assert "x86_64" not in a[0], a[0]
    known = {
        "camilladsp-windows-amd64.zip", "camilladsp-macos-aarch64.tar.gz",
        "camilladsp-macos-amd64.tar.gz", "camilladsp-linux-aarch64.tar.gz",
        "camilladsp-linux-amd64.tar.gz", "camilladsp-linux-armv7.tar.gz",
        "camilladsp-linux-armv6.tar.gz",
    }
    assert a[0] in known, a[0]


def test_installer_pins_an_engine_the_exporter_targets():
    """The installer pinned v3.0.1 while the config we emit is 4.x schema, so a fresh
    install downloaded an engine that refused to start. Keep the major in step."""
    import re
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "install.py"), encoding="utf-8").read()
    m = re.search(r'CAMILLA_VERSION\s*=\s*"v(\d+)\.(\d+)\.(\d+)"', src)
    assert m, "CAMILLA_VERSION not found"
    assert int(m.group(1)) >= 4, f"pinned v{m.group(0)}; the exporter emits 4.x names"


def test_engine_log_goes_to_a_file_not_an_undrained_pipe():
    """stderr=PIPE with no reader deadlocks the engine once ~64 KB of log accumulates: it
    blocks on write, stops passing audio, and cannot answer terminate() - which is why
    quitting appeared to hang. It must be a real file, and readable after the fact."""
    with tempfile.TemporaryDirectory() as home:
        os.environ["CORRECTOR_HOME"] = home
        try:
            cam = camilla.Camilla()
            cam.binary = os.path.join(home, "no-such-camilladsp")
            cfg = cam._config("corrected", FS, 2, _corrs(), "cap", "out",
                              channel_gains=None, channel_delays=None,
                              loudness=None, bass=None)
            # Stub the first-run engine fetch, same as the missing-binary test above:
            # unstubbed, the retry path downloads and LAUNCHES a real engine, which then
            # holds camilladsp.log open — on Windows that alone fails the temp-dir
            # cleanup, and on every platform it is a network call in a unit test.
            from corrector import engine
            real = engine.ensure_engine
            engine.ensure_engine = lambda progress=None: (None, "engine not found (stubbed)")
            try:
                cam._spawn(cfg, "corrected")
            finally:
                engine.ensure_engine = real
            assert cam._log is None or not isinstance(cam._log, int)
            assert cam._logpath.endswith("camilladsp.log")
            assert isinstance(cam.read_log(), str)
        finally:
            os.environ.pop("CORRECTOR_HOME", None)


def test_best_error_surfaces_the_real_cause_not_the_generic_followup():
    """Every AirPlay capture failure read as the same opaque 'Message channel error' because
    the engine returned the LAST error line, and CamillaDSP logs a generic follow-up after the
    real reason. _best_error must return the specific cause instead -- the fix that stops these
    from needing a live camilladsp run to diagnose."""
    from corrector.camilla import _best_error
    log = ("2026 INFO [x] <a> Using AsyncSinc resampler\n"
           "2026 ERROR [camilladsp] <bin.rs:337> Capture error: ALSA function "
           "'snd_pcm_hw_params_set_rate' failed with error 'Invalid argument (22)'\n"
           "2026 ERROR [camillalib::processing] <p.rs:143> Message channel error: receiving "
           "on an empty and disconnected channel\n"
           "2026 INFO [camillalib::processing] <p.rs:146> Playback thread has already stopped.")
    msg = _best_error(log)
    assert "snd_pcm_hw_params_set_rate" in msg, f"the real ALSA cause was lost: {msg!r}"
    assert "Message channel error" not in msg, "still surfacing the generic follow-up"
    # A fatal config error keeps its detail from the following line.
    cfg = ("2026 ERROR [camilladsp] <bin.rs:99> Invalid config file!\n"
           "devices: unknown variant `F32`, expected one of ...")
    assert "unknown variant" in _best_error(cfg), "config detail on the next line is dropped"
    # All-generic -> fall back to the last error rather than nothing.
    assert "Message channel error" in _best_error(
        "2026 ERROR [x] <a> Message channel error: disconnected")


def test_alsa_device_resolves_display_names_but_leaves_alsa_strings():
    """The Alsa backend can only open an ALSA device string. A desktop picks a device by its
    PortAudio display name, and driving a remote (Pi) engine sent that name to a host that
    could not open it -- 'playback failed' with snd_pcm_open. Pull hw:CARD,DEV out of a
    display name; leave anything already openable alone, ESPECIALLY plughw (the loopback needs
    it to resample AirPlay's 44.1k)."""
    from corrector.camilla import _alsa_device
    assert _alsa_device("USB HIFI Audio: Audio (hw:3,0)") == "hw:3,0"
    assert _alsa_device("Loopback: PCM (hw:2,1)") == "hw:2,1"
    # Already-ALSA strings must pass through untouched -- rewriting plughw to hw: is the exact
    # thing that could not open the 44.1k loopback at 48k.
    assert _alsa_device("plughw:Loopback,1,0") == "plughw:Loopback,1,0"
    assert _alsa_device("hw:3,0") == "hw:3,0"
    assert _alsa_device("hw:Audio") == "hw:Audio"
    assert _alsa_device("my-merged-4ch") == "my-merged-4ch"    # a named PCM
    assert _alsa_device("") == ""                              # engine uses its own default


def test_per_device_config_compiles_one_card_from_the_patchbay():
    """Each output card compiles to its OWN config from the same strips model: the card's logical
    channels are remapped to its local hardware channels, and it captures its own loopback-tee
    fanout with rate-adjust so it disciplines its own DAC clock. A sub is just a strip with a
    low-pass and an L+R sum -- no special-case sub config."""
    from corrector.export import build_device_config
    from corrector.hardware import HardwareConfig, Strip, Send, Crossover
    cfg = HardwareConfig(inputs=2, outputs=3, enabled=True, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="Audio", device_channel=1),
        Strip(out=2, name="Sub", role="sub", lowpass=Crossover(freq=80, order=4),
              sends=[Send(input=0, gain_db=-6.02), Send(input=1, gain_db=-6.02)],
              device="Audio_1", device_channel=0)])
    corr = {0: "/f/c0.wav", 1: "/f/c1.wav"}

    mains = build_device_config(cfg, "Audio", corr, capture_device="hw:Loopback,1,1",
                                capture_samplerate=44100, out_channels=2)
    assert mains["devices"]["playback"]["device"] == "Audio"
    assert mains["devices"]["capture"]["device"] == "hw:Loopback,1,1", "its OWN tee fanout"
    assert mains["devices"]["enable_rate_adjust"] is True, "each engine disciplines its own DAC"
    assert {"corr_0", "corr_1"} <= set(mains["filters"]), "mains convolve their corrections"

    sub = build_device_config(cfg, "Audio_1", corr, capture_device="hw:Loopback,1,2",
                              capture_samplerate=44100, out_channels=2)
    assert sub["devices"]["playback"]["device"] == "Audio_1", "the sub drives its OWN card"
    assert sub["devices"]["capture"]["device"] == "hw:Loopback,1,2", "a DIFFERENT fanout"
    # The sub's logical channel 2 is remapped to ITS card's channel 0, low-passed, L+R summed.
    assert sub["filters"]["lp_0"]["parameters"]["type"] == "LinkwitzRileyLowpass"
    assert sub["filters"]["lp_0"]["parameters"]["freq"] == 80
    srcs = sub["mixers"]["route"]["mapping"][0]["sources"]
    assert len(srcs) == 2, "the sub sums both inputs"


def test_loopback_capture_is_taken_at_its_native_rate_and_resampled():
    """AirPlay's loopback is stuck at 44.1k (shairport cannot emit 48k), so demanding 48k of
    it failed snd_pcm_hw_params. The engine must instead capture at the loopback's own rate
    with a RAW hw: device (no ALSA resample) and let CamillaDSP resample to fs -- with
    enable_rate_adjust ON so it disciplines the loopback's rate-shift to the DAC clock, the
    bounded drift compensation the fixed-ratio resample lacked (the tee's raw single-reader
    fanout supports rate-shift where the old plug/dsnoop capture could not)."""
    from corrector import camilla, plat, sources
    saved = (plat.camilla_backend, plat.camilla_formats, sources.loopback_native)
    try:
        plat.camilla_backend = lambda: "Alsa"
        plat.camilla_formats = lambda binary=None: ["F32_LE", "S32_LE", "S24_3_LE", "S16_LE"]
        sources.loopback_native = lambda dev: (44100, "S32_LE") if "loop" in dev.lower() else None
        cam = camilla.Camilla()
        d = cam._config("passthrough", 48000, 2, {}, "plughw:Loopback,1,0",
                        "USB HIFI Audio: Audio (hw:3,0)",
                        channel_gains=None, channel_delays=None, loudness=None, bass=None)
        dev = d["devices"]
        assert dev["capture"]["device"] == "hw:Loopback,1,0", "must capture RAW hw, not plughw"
        assert dev["capture"]["format"] == "S32_LE", "must use the loopback's native format"
        assert dev["capture_samplerate"] == 44100 and dev["samplerate"] == 48000
        assert dev["resampler"]["type"] == "AsyncSinc"
        assert dev["enable_rate_adjust"] is True, "rate-adjust must be ON to compensate clock drift"
        # The USB DAC display name is still resolved to an ALSA string.
        assert dev["playback"]["device"] == "hw:3,0"
    finally:
        plat.camilla_backend, plat.camilla_formats, sources.loopback_native = saved


def test_format_fallback_reads_the_whole_log_not_just_the_last_line():
    """The regression that silently killed AirPlay: CamillaDSP logs the real cause first and
    a generic 'Message channel error' last, and poll_error only sees the last line. If the
    fallback loop classifies from that last line alone, a genuine format failure looks
    non-format-shaped, the loop breaks after the first (stale-cached) format, and a USB card
    that only does S16/S24 never gets its S24_3_LE tried -- so nothing plays.

    _format_worth_retrying takes the WHOLE log, so the buried cause is seen and the loop
    continues. This is the guard: break the classifier back to last-line-only and it fails.
    """
    # The exact shape that shipped: format cause on an early line, generic error last.
    buried = ("snd_pcm_hw_params_set_format failed: Invalid argument\n"
              "Backend error\n"
              "Message channel error")           # <- the only line poll_error would surface
    assert camilla._format_worth_retrying(buried), (
        "a format failure buried above the last line must still trigger the next format")
    assert camilla._format_worth_retrying("Sample format S32LE is unsupported by the device")
    assert camilla._format_worth_retrying("requested samplerate not available")

    # A device that will simply never open is NOT worth cycling formats over -- that cost ~8 s
    # of apparent hang per start before this classification was added.
    assert not camilla._format_worth_retrying("Device or resource busy")
    assert not camilla._format_worth_retrying("No such device")
    # A missing engine binary is never a format problem.
    assert not camilla._format_worth_retrying("CamillaDSP binary not found; download it first")
    assert not camilla._format_worth_retrying("")


def test_wasapi_loopback_reaches_the_config():
    """capture_loopback was accepted by build_config and never passed by anything, so it
    defaulted to False on every start and the WASAPI loopback path was dead code -- the
    one feature whose entire purpose is capturing system audio on Windows with NO virtual
    cable installed. Thread it end to end, and keep it a documented no-op elsewhere."""
    from corrector.export import _capture_stanza
    win = _capture_stanza("Wasapi", "Speakers", 2, "F32", True)
    assert win["loopback"] is True
    assert win["exclusive"] is False, "WASAPI loopback is shared-mode only"
    assert "loopback" not in _capture_stanza("Wasapi", "Speakers", 2, "F32", False)
    # CoreAudio/ALSA reach system audio through a loopback DEVICE, not a flag
    assert "loopback" not in _capture_stanza("CoreAudio", "BlackHole 2ch", 2, "F32", True)

    with tempfile.TemporaryDirectory() as home:
        os.environ["CORRECTOR_HOME"] = home
        try:
            cam = camilla.Camilla()
            cam.binary = os.path.join(home, "x")
            for want in (False, True):
                cfg = cam._config("corrected", FS, 2, _corrs(), "cap", "out",
                                  channel_gains=None, channel_delays=None, loudness=None,
                                  bass=None, capture_loopback=want)
                got = cfg["devices"]["capture"].get("loopback", False)
                # only asserts on Windows, where the backend is Wasapi; elsewhere the flag
                # is correctly ignored, which is the other half of the contract
                if plat.IS_WIN:
                    assert got == want, (want, got)
                else:
                    assert got is False
        finally:
            os.environ.pop("CORRECTOR_HOME", None)

def test_capture_open_race_matches_the_snd_aloop_toggle_only():
    """The shared-capture retry hinges on this: a dsnoop-over-snd-aloop open alternates
    open/EINVAL ("unable to open slave"), so start() re-spawns on exactly that error and lands
    on the working attempt. It must NOT match an ordinary dead-device failure, or a genuinely
    unopenable device would hang through every retry instead of failing fast."""
    from corrector.camilla import _capture_open_race
    assert _capture_open_race("ALSA lib pcm_dsnoop.c:622:(snd_pcm_dsnoop_open) unable to open slave")
    assert _capture_open_race("Capture error: ALSA function 'snd_pcm_open' failed with error "
                              "'Invalid argument (22)'")
    assert not _capture_open_race("Playback error: Device or resource busy")
    assert not _capture_open_race("no matching physical playback format")
    assert not _capture_open_race("")


def test_engine_captures_the_loopback_directly_not_a_shared_dsnoop():
    """The shared-capture (dsnoop) experiment was reverted: two readers on one dsnoop ring
    jittered CamillaDSP's capture rate (40-48 kHz excursions, underruns) and glitched playback.
    The engine must capture the loopback DIRECTLY -- guard against the shared-capture creeping
    back into the start path."""
    import inspect
    src = inspect.getsource(camilla.Camilla.start)
    assert "capshare" not in src and "shared_capture" not in src, \
        "the engine must not route its capture through the shared dsnoop"


def test_the_capture_format_follows_the_device_even_when_the_rate_matches():
    """The capture format was read from the device only when its RATE also differed from the
    correction's. That held while the source was always AirPlay -- 44.1 kHz against 48 kHz, so the
    branch always ran -- and broke the day the tee's source became a 48 kHz card: rates equal, format
    left at the default F32_LE, and a fan-out carrying S24_3LE refused it with
    "snd_pcm_hw_params_set_format failed with error 'Invalid argument'". Nothing played at all.
    """
    from corrector import camilla, plat, sources
    cam = camilla.Camilla()
    real_native, real_fmts, real_backend = (sources.loopback_native, plat.camilla_formats,
                                           plat.camilla_backend)
    try:
        plat.camilla_backend = lambda: "Alsa"
        plat.camilla_formats = lambda binary: ["F32_LE", "S32_LE", "S24_3_LE", "S16_LE"]
        # Same rate as the correction, narrower format: the 48 kHz hardware source through the tee.
        sources.loopback_native = lambda dev: (48000, "S24_3_LE")
        cfg = cam._config("passthrough", 48000, 2, {}, "hw:Loopback,1,1", "hw:Audio",
                          None, None, None, None)
        assert cfg["devices"]["capture"]["format"] == "S24_3_LE", cfg["devices"]["capture"]
        # Rates match -- and that does NOT mean there is one clock. This is a LOOPBACK: the bus is
        # written on the source's clock and read by an engine that writes a DAC on its own, so a
        # matched RATE still leaves two crystals to reconcile. It got a 1:1 resampler for the
        # rate-adjust servo to trim, which is the only thing in the chain that tracks the drift.
        assert cfg["devices"]["capture_samplerate"] == 48000
        assert cfg["devices"].get("resampler"), "a loopback needs a ratio to trim, even at 1:1"
        assert cfg["devices"].get("enable_rate_adjust")

        # A DIFFERENT rate still brings the resampler and the clock discipline with it.
        sources.loopback_native = lambda dev: (44100, "S32_LE")
        cfg = cam._config("passthrough", 48000, 2, {}, "plughw:Loopback,1,1", "hw:Audio",
                          None, None, None, None)
        assert cfg["devices"]["capture"]["format"] == "S32_LE"
        assert cfg["devices"]["capture_samplerate"] == 44100
        assert cfg["devices"]["enable_rate_adjust"] is True
        assert cfg["devices"]["capture"]["device"] == "hw:Loopback,1,1", "plughw cannot rate-shift"

        # Nothing knowable about the device: keep the engine's own first choice.
        sources.loopback_native = lambda dev: None
        cfg = cam._config("passthrough", 48000, 2, {}, "hw:Audio,0", "hw:Audio",
                          None, None, None, None)
        assert cfg["devices"]["capture"]["format"] == "F32_LE"
    finally:
        sources.loopback_native, plat.camilla_formats = real_native, real_fmts
        plat.camilla_backend = real_backend


def test_the_engine_gets_real_time_scheduling_but_never_at_the_cost_of_starting(monkeypatch):
    """CamillaDSP is spawned under `chrt`, and ONLY when chrt is known to work here.

    It is the DSP loop that writes the DAC -- the process in this chain closest to the hardware,
    and so the one with the least slack -- and it ran at plain time-sharing while the tee feeding
    it ran real-time. It takes no scheduling flag of its own, so the class is applied at spawn.

    The guard is the point. An unprivileged process may only ask for SCHED_FIFO within
    RLIMIT_RTPRIO; where that is too low `chrt` exits non-zero, and as a command PREFIX that means
    the engine never starts at all. Silence is a far worse failure than jitter, so a refusal must
    cost nothing.
    """
    from corrector import camilla

    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(camilla, "_rt_ok", None)
    monkeypatch.setattr(camilla.subprocess, "run", fake_run)
    assert camilla._rt_prefix() == ["chrt", "-f", str(camilla.RT_PRIORITY)]
    # It asks chrt to do the real thing on a harmless command first, rather than assuming.
    assert calls and calls[0][:3] == ["chrt", "-f", str(camilla.RT_PRIORITY)]
    # Probed once: the answer is a property of the service's limits, not of this call.
    camilla._rt_prefix()
    assert len(calls) == 1

    # Refused (limit too low): no prefix, so the engine still starts.
    monkeypatch.setattr(camilla, "_rt_ok", None)
    monkeypatch.setattr(camilla.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=1))
    assert camilla._rt_prefix() == []

    # No chrt at all (macOS, a stripped image): same, and no exception escapes.
    monkeypatch.setattr(camilla, "_rt_ok", None)
    monkeypatch.setattr(camilla.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert camilla._rt_prefix() == []

    # The engine ranks above the tee (20), which ranks above the sources (15): the process
    # nearest the hardware has the least room to recover.
    assert camilla.RT_PRIORITY > 20
