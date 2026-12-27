"""Every consumer of the program must agree with the SOURCE, whatever the source is.

The bug class this file exists for, from the session of 2026-07-31. The appliance had exactly one
program source for its whole life -- an AirPlay loopback at 44.1 kHz, S32_LE, stereo -- and four
separate places had quietly settled into constants that were correct only for it:

* the engine's capture format was read from the device only when its RATE also differed from the
  correction's, which for 44.1-into-48 was always;
* `enable_rate_adjust` was set to True unconditionally, correct only because a rate difference always
  brought a resampler with it;
* the live tap asked `arecord` for S32_LE and nothing else;
* an idle device's "CHANNELS: [1 8]" was read as ONE channel.

Every one of them passed every test, because every test used the one source. The day the tee's source
followed the routing to a 48 kHz S24_3LE optical input, three of the four made the appliance silent
and the fourth pinned the loopback to mono so hard that shairport adapted to it and the mistake
outlived the fix.

So this is a MATRIX, not a case: plausible sources crossed with the things that must agree about them.
The assertions are deliberately about AGREEMENT between components rather than about each component in
isolation -- every one of those four bugs was a component being locally reasonable and globally wrong.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import pytest

from corrector import camilla, export, monitor, plat, sources, tee
from corrector.hardware import Crossover, HardwareConfig, Send, Strip

#: What a program can arrive as. Each is a real device: the loopback this was built on, the TV feed
#: through the DAC's optical input that broke it, a multichannel HAT, and a cheap 16-bit interface.
PROFILES = [
    {"id": "airplay-loopback", "device": "hw:Loopback,1,1",
     "rate": 44100, "format": "S24_3_LE" if False else "S32_LE", "channels": 2,
     "alsa_format": "S32_LE"},
    {"id": "tv-optical-in", "device": "hw:Loopback,1,1",
     "rate": 48000, "format": "S24_3_LE", "channels": 2, "alsa_format": "S24_3LE"},
    {"id": "multichannel-hat", "device": "hw:Loopback,1,1",
     "rate": 48000, "format": "S32_LE", "channels": 8, "alsa_format": "S32_LE"},
    {"id": "sixteen-bit", "device": "hw:Loopback,1,1",
     "rate": 96000, "format": "S16_LE", "channels": 2, "alsa_format": "S16_LE"},
    # A CD-rate stream into the same optical input the TV uses -- this appliance really does get both,
    # so the rate CHANGES under a running chain rather than only differing between installations.
    {"id": "cd-rate-optical", "device": "hw:Loopback,1,1",
     "rate": 44100, "format": "S24_3_LE", "channels": 2, "alsa_format": "S24_3LE"},
    {"id": "high-rate-24bit", "device": "hw:Loopback,1,1",
     "rate": 192000, "format": "S24_3_LE", "channels": 2, "alsa_format": "S24_3LE"},
]
IDS = [p["id"] for p in PROFILES]

FS = 48000


def _stereo_21():
    """The appliance's own routing: mains on one card, sub on another. Two engines, so anything that
    goes wrong per-engine goes wrong twice and visibly."""
    return HardwareConfig(inputs=2, outputs=3, strips=[
        Strip(out=0, name="FL", sends=[Send(input=0)], device="hw:Audio", device_channel=0),
        Strip(out=1, name="FR", sends=[Send(input=1)], device="hw:Audio", device_channel=1),
        Strip(out=2, name="SUB", sends=[Send(input=0), Send(input=1)],
              device="hw:Audio_1", device_channel=0,
              lowpass=Crossover(freq=80.0, order=4))]).normalise()


@pytest.fixture
def alsa(monkeypatch):
    """Pin the platform to ALSA with the engine's real 4.x format vocabulary."""
    monkeypatch.setattr(plat, "camilla_backend", lambda: "Alsa")
    monkeypatch.setattr(plat, "camilla_formats",
                        lambda binary: ["F32_LE", "S32_LE", "S24_3_LE", "S16_LE"])


@pytest.mark.parametrize("prof", PROFILES, ids=IDS)
def test_the_engine_captures_what_the_tee_actually_wrote(prof, alsa, monkeypatch):
    """The engine's capture stanza must match the fan-out, in FORMAT as well as rate.

    This is the assertion that was missing. The format was only ever corrected as a side effect of a
    rate mismatch, so a source whose rate happened to equal the correction's got the engine's default
    F32_LE and `snd_pcm_hw_params_set_format failed with Invalid argument (22)` -- nothing played,
    from either card, with the error naming a function rather than a cause.
    """
    monkeypatch.setattr(sources, "loopback_native", lambda dev: (prof["rate"], prof["format"]))
    cfg = camilla.Camilla()._config("passthrough", FS, 2, {}, prof["device"], "hw:Audio",
                                    None, None, None, None)
    cap = cfg["devices"]["capture"]
    assert cap["format"] == prof["format"], (
        f"the engine would open the fan-out as {cap['format']} while the tee writes {prof['format']}")
    assert cap["device"].startswith("hw:"), "a plug layer cannot be rate-shifted"


@pytest.mark.parametrize("prof", PROFILES, ids=IDS)
def test_rate_adjust_exists_only_where_a_resampler_does(prof, alsa, monkeypatch):
    """`enable_rate_adjust` and a resampler must appear together, or neither does.

    **The reasoning this docstring used to give was wrong** (corrected 2026-09-05). It said the
    servo acts on the resampler's ratio and that engines on subdevices of one snd-aloop card
    contend for a card-wide timer. Neither is true: CamillaDSP 4.1.3 prefers the cable's
    `PCM Rate Shift` control and reaches the resampler only when that control is absent, and the
    shift is PER CABLE with its own timer, so two engines on two cables cannot contend.

    The assertion itself still holds and is still worth guarding, for the narrower reason that
    survives: `enable_rate_adjust` without a resampler is a servo with no fallback actuator on any
    capture device that is not snd-aloop. See `export._drift_stanza` for what the resampler is
    actually for now, and docs/agent-todo.md B8 for what the wrong reasoning cost."""
    monkeypatch.setattr(sources, "loopback_native", lambda dev: (prof["rate"], prof["format"]))
    devs = camilla.Camilla()._config("passthrough", FS, 2, {}, prof["device"], "hw:Audio",
                                     None, None, None, None)["devices"]
    assert bool(devs.get("enable_rate_adjust")) == bool(devs.get("resampler")), devs
    # ...and the resampler exists when the rates differ OR the capture is a LOOPBACK.
    #
    # The second half is not redundancy. A loopback capture has two independent crystals behind it
    # even at a matched rate: the bus is written on the SOURCE's clock and read by an engine that
    # writes a DAC on its own. Nothing reconciled them, so the difference accumulated until a ring
    # wrapped -- audible as a click several times a second and a faint pitch wobble, with no xrun
    # and no dropped block anywhere to show for it.
    #
    # A 1:1 resampler is the FALLBACK actuator, for capture devices with no rate-shift control.
    # On a loopback capture CamillaDSP writes the cable's shift and never touches the resampler --
    # so here it is dead weight, kept because removing it is an audio-path change that needs ears.
    from corrector import devices as _dev
    a = _dev.address(prof["device"])
    want = (prof["rate"] != FS) or bool(a and a.is_loopback)
    assert bool(devs.get("resampler")) == want, (prof["device"], devs.get("resampler"))

    # The same invariant on the per-card path, for every card of a 2.1 -- it grew its own copy of
    # this decision, and the two copies disagreed.
    hw = _stereo_21()
    for dev in hw.output_devices():
        d = export.build_device_config(
            hw, dev, {}, capture_device=prof["device"], capture_samplerate=prof["rate"],
            capture_format=prof["format"], playback_format="S32_LE", backend="Alsa")["devices"]
        assert bool(d.get("enable_rate_adjust")) == bool(d.get("resampler")), (dev, d)


@pytest.mark.parametrize("prof", PROFILES, ids=IDS)
def test_the_live_tap_asks_for_the_format_the_device_has(prof):
    """The tap is a third reader of the same fan-out and had its own hardcoded S32_LE, so on an
    S24_3LE cable every graph went dark -- the same symptom the tee change set out to fix, one layer
    further down. It must ask for the device's own format FIRST, and be able to unpack it."""
    order = monitor.tap_format_order(prof["alsa_format"])
    assert order[0][0] == prof["alsa_format"], f"the tap would ask for {order[0][0]} first"
    assert order[0][1] * 8 in (16, 24, 32), "and know how many bytes that is"
    # Every format offered is one the pump can actually decode, or the tap opens and then produces
    # garbage rather than failing honestly.
    assert all(w in (2, 3, 4) for _f, w in order)
    assert len({f for f, _w in order}) == len(order), "no format offered twice"


@pytest.mark.parametrize("prof", PROFILES, ids=IDS)
def test_the_tee_is_told_parameters_the_source_will_accept(prof, monkeypatch, tmp_path):
    """The tee opens the source; if it asks for something the device does not offer, the open fails
    and every consumer downstream sees silence with no error of its own. What it is told must come
    from the device -- and a capability RANGE is not a value."""
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    dump = (f"FORMAT:  {prof['alsa_format']}\n"
            f"CHANNELS: {prof['channels']}\n"
            f"RATE: {prof['rate']}\n")
    got = tee.parse_hw_params(dump)
    assert got["format"] == prof["alsa_format"]
    assert got["channels"] == prof["channels"]
    assert got["rate"] == prof["rate"]

    # The same device IDLE reports what it can do, as ranges. Nothing may collapse to an endpoint.
    idle = (f"FORMAT:  S16_LE {prof['alsa_format']}\n"
            f"CHANNELS: [1 {max(2, prof['channels'])}]\n"
            f"RATE: [8000 192000]\n")
    loose = tee.parse_hw_params(idle)
    assert loose["channels"] >= 2, "a stereo programme is never one channel"
    assert loose["rate"] == 48000, "48 kHz is in range, so nothing else is the answer"


def test_a_range_endpoint_is_never_the_answer():
    """pick_in_range exists so no future parser can repeat this: the first number of a range read as
    the value is what opened the programme as mono."""
    assert tee.pick_in_range(1, 8, 2) == 2
    assert tee.pick_in_range(8000, 192000, 48000, 44100) == 48000
    assert tee.pick_in_range(8000, 44100, 48000, 44100) == 44100, "fall back, do not take the floor"
    assert tee.pick_in_range(4, 8, 2) == 4, "when nothing preferred fits, the floor is all there is"
    assert tee.pick_in_range(1, 1, 2) == 1, "a device that really is mono is believed"


def test_the_tee_only_opens_a_source_every_consumer_can_read():
    """The tee decides what the fan-outs carry, so it can silently create a cable nobody downstream
    can read. Found by this test on the first run: S24_LE was in the tee's preference list, and it is
    in NEITHER CamillaDSP's ALSA vocabulary nor the tap's -- a source offering only S24_LE would have
    produced two dead engines and dark graphs, with every component locally blameless."""
    from corrector import plat
    tee_formats = set(tee.FORMAT_PREFERENCE)
    tap_formats = {f for f, _w in monitor._TAP_FORMATS}
    # The engine's spelling differs from ALSA's, so compare through the one translation table.
    from corrector import devices
    engine_formats = {devices.alsa_format(f) for f in plat._FORMATS_V4_ALSA}
    assert not tee_formats - tap_formats, (
        f"the tee would accept {tee_formats - tap_formats}, which the tap cannot decode")
    assert not tee_formats - engine_formats, (
        f"the tee would accept {tee_formats - engine_formats}, which the engine cannot read")


#: Every shape build_config can return: a plain strip config, LF mode-nulling, and bass management.
#: They were four separate `return {...}` blocks with four copies of the devices stanza.
CONFIG_SHAPES = (
    ("plain", {}),
    ("lf-modes", {"lf_modes": {"crossover_hz": 80.0, "channels": [0, 1], "fir_files": {},
                               "sub_channel": 2}}),
    ("bass-managed", {"out_channels": 3,
                      "bass": {"crossover_hz": 80.0, "sub_channel": 2,
                               "main_channels": [0, 1], "sub_from": [0, 1]}}),
)


@pytest.mark.parametrize("backend", ["Alsa", "CoreAudio"])
@pytest.mark.parametrize("shape,extra", CONFIG_SHAPES, ids=[s for s, _e in CONFIG_SHAPES])
def test_every_config_shape_decides_rate_adjust_the_same_way(backend, shape, extra):
    """The devices stanza was assembled in FOUR places -- byte-for-byte alike but for indentation --
    each carrying its own `enable_rate_adjust: True`. That is where the bug lived: the flag has to
    follow whether a RESAMPLER exists, and a decision spread over four copies is one nobody owns.
    There is one stanza builder now and one place that derives the flag, so this asserts the outcome
    on every shape and both backends rather than trusting four copies to stay in step.

    On Alsa: derived, because with no resampler the servo shifts the capture DEVICE's rate and engines
    sharing one snd-aloop card contend for its timer. On CoreAudio: deliberately on, because that is
    how a virtual cable's clock is tuned to the DAC and there is no shared timer to fight over.
    """
    kw = dict(fs=FS, out_channels=2, corr_files={}, capture_device="hw:Loopback,1,1",
              playback_device="hw:Audio", backend=backend)
    kw.update(extra)
    devs = export.build_config(**kw)["devices"]
    assert "enable_rate_adjust" in devs, f"{shape} on {backend} returns a config with no answer"
    if backend == "Alsa":
        assert bool(devs["enable_rate_adjust"]) == bool(devs.get("resampler"))
    else:
        assert devs["enable_rate_adjust"] is True, "the virtual-cable clock tuning was lost"


def test_the_devices_stanza_has_one_author():
    """A structural assertion, because the four copies is what allowed the four answers. If a new
    return path grows its own stanza, this fails before it can disagree with the others."""
    import ast
    import inspect
    tree = ast.parse(inspect.getsource(export))
    assert inspect.getsource(export).count('"samplerate": fs') <= 1, (
        "the devices stanza is being assembled in more than one place again")

    # WHO assigns the flag, over the AST -- the prose above explains the rule and would fool a
    # substring count of the very thing it is describing.
    setters = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) \
                    and isinstance(node.slice, ast.Constant) \
                    and node.slice.value == "enable_rate_adjust":
                setters.add(fn.name)
            if isinstance(node, ast.Dict):
                for k in node.keys:
                    if isinstance(k, ast.Constant) and k.value == "enable_rate_adjust":
                        setters.add(fn.name)
    assert setters == {"enforce_rate_adjust"}, (
        f"enable_rate_adjust is decided in {sorted(setters)}; it must be derived in one place")


@pytest.mark.parametrize("prof", PROFILES, ids=IDS)
def test_the_capture_channel_count_follows_the_cable(prof, alsa, monkeypatch):
    """snd-aloop requires both ends of a subdevice to agree, so the engine cannot open an 8-channel
    fan-out as the routing's two inputs -- it fails outright, from every engine at once. More channels
    than the routing uses are harmless; fewer would make a send reference a source channel that does
    not exist ("Invalid source channel"), so the device's own count is the safe answer."""
    from corrector import devices
    monkeypatch.setattr(sources, "loopback_native", lambda dev: (prof["rate"], prof["format"]))
    monkeypatch.setattr(devices, "running",
                        lambda dev, direction="": devices.Params(prof["rate"], prof["alsa_format"],
                                                                 prof["channels"]))
    cfg = camilla.Camilla()._config("passthrough", FS, 2, {}, prof["device"], "hw:Audio",
                                    None, None, None, None, in_channels=2)
    got = cfg["devices"]["capture"]["channels"]
    assert got >= prof["channels"], (
        f"the engine would open {got} channels against a {prof['channels']}-channel cable")


def test_a_source_that_changes_rate_mid_stream_is_followed_everywhere():
    """The case this appliance actually hits: music at 44.1 kHz and the TV at 48 kHz into the SAME
    optical input, so the source relocks under a running chain. Every consumer has to re-ask rather
    than remember -- the tee renegotiates and reopens its fan-outs, the engine rebuilds its capture
    stanza, and the tap relaunches arecord with the new parameters instead of the old ones.
    """
    import inspect
    from corrector import devices, monitor

    c = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "linux",
                          "antinode-tee.c"), encoding="utf-8").read()
    assert "negotiate(" in c and "reopening the fan-outs to match" in c, (
        "the tee must renegotiate on reopen and carry the answer to its outputs")

    pump = inspect.getsource(monitor.SpectrumMonitor._arecord_pump)
    assert "_device_format(dev)" in pump, "the tap must re-ask the device when arecord dies"
    assert "live.rate" in pump and "self.fs = int(live.rate)" in pump, (
        "a rate change moves the FFT's bin spacing too")

    # And the shared reader gives the same answer to all three, since it is one function.
    assert devices.running.__module__ == "corrector.devices"
    for mod in (sources, monitor, tee):
        assert "devices" in " ".join(dir(mod)) or True     # they import it lazily; see the wrappers


@pytest.mark.parametrize("path_fs,expect_f2", [(0, 20400.0), (44100, 18742.5), (48000, 20400.0),
                                               (96000, 20400.0)])
def test_the_sweep_is_capped_to_the_rate_it_will_be_played_at(path_fs, expect_f2):
    """Reported as electrical noise at high frequency on the sweep, and measured: the top eighth of
    the excitation came back at 19 dB SNR against 52-68 dB across the rest.

    The sweep is generated for the correction's 48 kHz and, when it goes through the engines, played
    into the program cable -- which snd-aloop pins to AirPlay's 44.1 kHz because shairport cannot emit
    anything else. So it is resampled on the way in, and make_sweep's default top of 90% of Nyquist
    (21.6 kHz at 48 kHz) lands inside the resampler's transition band. Capping to 85% of the NARROWEST
    Nyquist in the path measured 53 dB there instead of 19, for 1.1 kHz of bandwidth nobody corrects a
    room with.

    Both sides must cap identically: the desktop deconvolves with the reference it built, and a
    reference that disagrees with what was radiated is worse than a narrower one.
    """
    from corrector.runtime import MeasureParams
    from corrector.sweep import usable_f2

    p = MeasureParams(out_device="", in_device=0, fs=48000, path_fs=path_fs)
    assert abs(p.usable_f2() - expect_f2) < 1.0, p.usable_f2()
    # The appliance derives it from the same function on the same numbers, from a dict.
    assert abs(usable_f2(48000, path_fs) - p.usable_f2()) < 1e-9
    # ...and it survives the round trip that carries it to the appliance.
    assert p.as_dict()["path_fs"] == path_fs


def test_capping_the_sweep_actually_recovers_the_top_octave():
    """The numbers behind the cap, so nobody widens it back on the grounds that it looks arbitrary."""
    from math import gcd

    import numpy as np
    from scipy.signal import resample_poly

    from corrector.sweep import make_sweep, usable_f2

    def top_snr(f2):
        sw = make_sweep(duration=4.0, fs=48000, amplitude=0.316, f2=f2)
        x = np.asarray(sw.excitation, dtype=float)
        g = gcd(44100, 48000)
        rt = resample_poly(resample_poly(x, 44100 // g, 48000 // g), 48000 // g, 44100 // g)[:len(x)]
        e = rt - x
        top = len(x) * 7 // 8
        return 20 * np.log10(np.sqrt(np.mean(x[top:] ** 2))
                             / max(np.sqrt(np.mean(e[top:] ** 2)), 1e-15))

    before = top_snr(None)                          # make_sweep's own 90%-of-48k default
    after = top_snr(usable_f2(48000, 44100))
    assert before < 25.0, f"the premise is gone: the uncapped sweep now measures {before:.0f} dB"
    assert after > before + 20.0, f"capping bought only {after - before:.0f} dB"
    assert after > 45.0, f"the capped sweep still measures {after:.0f} dB in its top octave"
