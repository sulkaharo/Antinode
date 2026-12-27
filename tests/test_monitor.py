"""The live tap's capture backend selection.

The Pi tap reads a tee fanout SUBDEVICE (hw:Loopback,1,2). PortAudio's device model stops at
card,device -- it cannot address a subdevice -- so on Linux the tap must go through arecord,
which can. The desktop's named PortAudio devices (BlackHole) keep PortAudio. This guards that
routing so a refactor cannot quietly send the Pi tap back through PortAudio (where it lands on
the wrong, silent subdevice -- the bug that kept every remote graph dark).
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _mon(dev):
    from corrector import monitor
    m = monitor.SpectrumMonitor(dev, 44100)
    called = {}
    m._start_arecord = lambda d: called.setdefault("arecord", d) or True
    m._start_portaudio = lambda: called.setdefault("portaudio", True) or True
    return m, called


def test_linux_alsa_subdevice_goes_through_arecord():
    m, called = _mon("hw:Loopback,1,2")
    saved = sys.platform
    try:
        sys.platform = "linux"
        m.start()
    finally:
        sys.platform = saved
    assert called.get("arecord") == "hw:Loopback,1,2", "Pi ALSA tap must use arecord"
    assert "portaudio" not in called, "must NOT use PortAudio for an ALSA subdevice"


def test_named_portaudio_device_keeps_portaudio():
    m, called = _mon("BlackHole 2ch")
    saved = sys.platform
    try:
        sys.platform = "linux"          # even on Linux, a non-hw: name is a PortAudio device
        m.start()
    finally:
        sys.platform = saved
    assert called.get("portaudio") is True
    assert "arecord" not in called


def test_ring_push_keeps_two_channels_and_upmixes_mono():
    """The ring is always (n, 2): stereo is kept for the goniometer, mono is duplicated."""
    import numpy as np
    from corrector import monitor
    m = monitor.SpectrumMonitor("x", 44100)
    m._push(np.ones((64, 1), dtype=np.float32))        # mono in
    assert np.allclose(m.ring[-1], [1.0, 1.0]), "mono must feed both channels"
    st = np.column_stack([np.full(64, 0.2, np.float32), np.full(64, -0.3, np.float32)])
    m._push(st)                                        # stereo in
    assert np.allclose(m.ring[-1], [0.2, -0.3]), "stereo L/R must be kept distinct"


def test_the_spectrum_hears_every_channel_not_just_the_first_two():
    """The graphs must see the programme wherever it sits on the bus.

    The ring keeps channels 0 and 1 for the goniometer, and both spectra used to be folded from
    those same two -- the pump even sliced the other channels away before decoding them. On a stereo
    bus that is the whole programme. On the appliance's 6-channel bus it is not: measured 2026-09-27
    with the optical input decoding AC-3, a film AND a stereo album both arrived on bus channels 2
    and 4, and the screen, the web remote and the desktop all showed silence while the room played
    -- "no tap: the engine is playing; the tap hears nothing".

    A spectrum of everything playing is correct whatever the channel map is, so the spectrum reads a
    mix of EVERY channel. The goniometer still reads 0 and 1: a vectorscope means left and right.
    """
    import numpy as np
    from corrector import monitor
    from corrector.runtime_types import log_grid

    fs = 48000
    m = monitor.SpectrumMonitor("x", fs)
    t = np.arange(m.n) / fs
    block = np.zeros((m.n, 6), dtype=np.float32)
    block[:, 2] = 0.1 * np.sin(2 * np.pi * 440.0 * t)   # the programme, on bus channel 2 only
    m._push(block)

    assert m._bands_now(log_grid(fs)) is not None, (
        "the telemetry spectrum read silence with the programme on channel 2")
    assert m.bands() is not None, "the local spectrum read silence with the programme on channel 2"
    # The goniometer's contract is unchanged: channels 0 and 1, which are silent here.
    st = m.stereo(512)
    assert st is None or (not np.any(st[0]) and not np.any(st[1])), (
        "the goniometer must keep reading left and right, not a mix")
