"""Who owns the single bus writer slot.

All of this is a function of its arguments, so none of it needs a Pi, a phone or a turntable: the
situations that are awkward to produce in a living room -- two people streaming at once, a gap
between tracks, a session ending -- are three lines each here.
"""
from corrector.arbiter import STREAM_KINDS, Decision, HOLD_S, Source, pick


def _hw(name="Optical in"):
    return Source(name=name, kind="hardware", device="hw:Audio,0")


def _stream(name, kind, active=False, since=0.0):
    return Source(name=name, kind=kind, device=f"hw:Loopback,1,{6 if kind == 'airplay' else 7}",
                  active=active, since=since)


def test_with_nothing_streaming_the_selected_input_plays():
    d, _hold = pick([_hw(), _stream("AirPlay", "airplay"), _stream("Bluetooth", "bluetooth")],
                    now=100.0)
    assert d.name == "Optical in" and d.device == "hw:Audio,0"
    assert "nothing is streaming" in d.why


def test_a_stream_takes_the_bus_from_the_hardware_input():
    """The whole point: someone starting AirPlay has made an unambiguous request, and the turntable
    has not asked for anything."""
    d, hold = pick([_hw(), _stream("AirPlay", "airplay", active=True, since=100.0)], now=101.0)
    assert d.name == "AirPlay"
    assert hold == 101.0 + HOLD_S


def test_the_most_recent_streamer_wins_rather_than_a_fixed_ranking():
    """Two people in a room, and the second to press play expects it to work. Ranking AirPlay above
    Bluetooth would make the answer depend on which app the winner happened to use."""
    srcs = [_hw(), _stream("AirPlay", "airplay", active=True, since=100.0),
            _stream("Bluetooth", "bluetooth", active=True, since=140.0)]
    d, _ = pick(srcs, now=150.0)
    assert d.name == "Bluetooth", d.why
    assert "started after AirPlay" in d.why
    # ...and the other way round, so it really is recency and not an alphabetical accident.
    srcs = [_hw(), _stream("AirPlay", "airplay", active=True, since=200.0),
            _stream("Bluetooth", "bluetooth", active=True, since=140.0)]
    assert pick(srcs, now=210.0)[0].name == "AirPlay"


def test_a_gap_between_tracks_does_not_hand_the_room_back_to_the_turntable():
    """shairport keeps its cable open between tracks and lingers after a session; Bluetooth drops
    briefly on a track change. Without the hold, every gap starts the turntable and the next track
    stops it again -- which is worse than either source on its own."""
    idle = [_hw(), _stream("AirPlay", "airplay", active=False, since=100.0)]
    d, hold = pick(idle, now=101.0, holding="AirPlay", held_until=100.0 + HOLD_S)
    assert d.name == "AirPlay", d.why
    assert "held for" in d.why
    assert hold == 100.0 + HOLD_S, "the claim's expiry must not be extended by merely checking it"


def test_when_the_hold_expires_the_hardware_input_comes_back():
    idle = [_hw(), _stream("AirPlay", "airplay", active=False, since=100.0)]
    d, hold = pick(idle, now=100.0 + HOLD_S + 0.1, holding="AirPlay", held_until=100.0 + HOLD_S)
    assert d.name == "Optical in", d.why
    assert hold == 0.0


def test_a_live_stream_beats_another_stream_that_is_merely_being_held():
    """The hold keeps a source that has gone quiet; it must not outrank one that is actually
    playing, or starting Bluetooth during an AirPlay pause would do nothing."""
    srcs = [_hw(), _stream("AirPlay", "airplay", active=False, since=100.0),
            _stream("Bluetooth", "bluetooth", active=True, since=102.0)]
    d, _ = pick(srcs, now=103.0, holding="AirPlay", held_until=100.0 + HOLD_S)
    assert d.name == "Bluetooth", d.why


def test_a_hardware_input_is_available_but_never_active():
    """Nothing can be asked whether anyone is listening to a turntable, so a hardware source that
    claimed to be active could never be preempted -- which is exactly the bug the arbiter exists to
    remove."""
    hw = Source(name="Optical in", kind="hardware", device="hw:Audio,0", active=True, since=999.0)
    d, _ = pick([hw, _stream("AirPlay", "airplay", active=True, since=100.0)], now=1000.0)
    assert d.name == "AirPlay", "an 'active' hardware input must not outrank a real stream"


def test_with_no_input_selected_and_nothing_streaming_there_is_no_answer_and_it_says_so():
    """A silent appliance that says why is a different thing from one that has quietly failed."""
    d, hold = pick([_stream("AirPlay", "airplay")], now=10.0)
    assert d.source is None and d.device == "" and hold == 0.0
    assert "no input is selected" in d.why


def test_the_decision_always_explains_itself():
    """A source change is audible -- the feeder restarts its child -- so "why did the music stop"
    needs a better answer than "it switched"."""
    for srcs, holding in (([_hw()], ""),
                          ([_hw(), _stream("AirPlay", "airplay", active=True, since=1.0)], ""),
                          ([_hw(), _stream("AirPlay", "airplay")], "AirPlay")):
        d, _ = pick(srcs, now=2.0, holding=holding, held_until=100.0)
        assert d.why and isinstance(d.why, str), d


def test_activity_asks_about_the_WRITER_and_not_about_the_cable(monkeypatch):
    """The trap that made the first live test never release the bus.

    snd-aloop mirrors a cable's two ends, so asking whether "hw:Loopback,0,6" is open without saying
    which side matches the capture side too -- and the feeder is holding that open, because copying
    the cable to the bus is its whole job. The arbiter then detects ITSELF: the source never looks
    idle, the hold never expires, and the hardware input can never come back. Observed live: the
    tone stopped and cable 6 still reported streaming.
    """
    from corrector import devices, feeder
    asked = []

    def spy(dev, direction=""):
        asked.append((dev, direction))
        return False

    monkeypatch.setattr(devices, "stream_open", spy)
    feeder.sources("")
    assert asked, "it has to ask about something"
    assert all(d == "p" for _dev_, d in asked), (
        f"every activity check must name the playback side; asked {asked}")


def test_the_adapter_name_is_the_one_a_phone_would_show():
    """BlueZ prints both `Name` (the system hostname) and `Alias` (what is advertised). An
    alternation matches whichever comes first in the output, which is Name -- so a speaker
    advertising itself as "Antinode" was reported as "antinode"."""
    from corrector import bluetooth as bt
    txt = ("Controller 88:A2:9E:96:D1:47 (public)\n"
           "\tName: antinode\n\tAlias: Antinode\n\tPowered: yes\n"
           "\tDiscoverable: yes\n\tPairable: yes\n")
    bt._run = lambda *a, **k: txt
    got = bt.adapter()
    assert got["name"] == "Antinode", got
    assert got["powered"] and got["discoverable"] and got["pairable"]


def test_forget_refuses_anything_that_is_not_an_address():
    """`bluetoothctl remove` takes whatever it is given; the mac arrives over HTTP."""
    from corrector import bluetooth as bt
    ran = []
    bt._run = lambda *a, **k: ran.append(a) or ""
    assert "not a Bluetooth address" in bt.forget("; rm -rf /")
    assert not ran, "nothing may reach bluetoothctl until it looks like an address"


def test_a_device_we_are_using_stays_in_the_picker():
    """Reported as: selecting the Mains DAC as the program input made it disappear from the input
    selection. The feeder then holds it open continuously, and PortAudio probes a device by OPENING
    it -- so a busy capture device is not listed with zero channels, it is gone. The picker could no
    longer show the selection it had just been given, which reads as the setting being rejected.

    The name has to be remembered, not rebuilt: PortAudio renders one USB card as
    "USB HIFI Audio: Audio" (its card ID) and another as "Hifi Audio: USB Audio" (its PCM name),
    from the same driver.
    """
    from corrector import measure
    measure._SEEN.clear()
    cards = [{"index": 3, "id": "Audio", "in": 2, "out": 2},
             {"index": 4, "id": "Audio_1", "in": 2, "out": 2}]
    full = [{"index": 0, "name": "USB HIFI Audio: Audio (hw:3,0)", "in": 2, "out": 2},
            {"index": 1, "name": "Hifi Audio: USB Audio (hw:4,0)", "in": 2, "out": 2}]
    measure._remember(full)

    # Now it is busy, so PortAudio drops it entirely.
    live = [{"index": 0, "name": "Hifi Audio: USB Audio (hw:4,0)", "in": 2, "out": 2}]
    got = measure._restore_busy(list(live), cards)
    names = [d["name"] for d in got]
    assert "USB HIFI Audio: Audio (hw:3,0)" in names, names
    assert any(d.get("busy") for d in got if "HIFI" in d["name"])

    # ...but a card that is genuinely GONE stays gone: the cache resurrects what is busy, never
    # what has been unplugged.
    got2 = measure._restore_busy(list(live), [c for c in cards if c["index"] != 3])
    assert "USB HIFI Audio: Audio (hw:3,0)" not in [d["name"] for d in got2]


def test_a_connected_but_silent_stream_does_not_take_the_bus(monkeypatch):
    """Stated as a requirement: "Bluetooth being connected should not capture the audio -- only if
    audio is actually being played to the device."

    bluealsa-aplay opens its cable when a phone CONNECTS, not when it plays, and a Mac paired to
    the appliance keeps an A2DP link up streaming digital silence for as long as it is connected.
    Treating an open cable as activity handed the bus to an idle laptop permanently and the selected
    hardware input never played again -- which also made the volume control look dead, because there
    was nothing to hear at any setting.
    """
    from corrector import devices, feeder
    feeder._HEARD.clear(); feeder._LAST_LISTEN.clear()
    monkeypatch.setattr(devices, "stream_open", lambda d, direction="": True)   # both cables open
    monkeypatch.setattr(feeder, "source", lambda: "")
    monkeypatch.setattr(devices, "peak_dbfs", lambda d, **k: -200.0)            # ...and both silent
    srcs = feeder.sources("hw:Audio,0", now=100.0)
    assert not any(s.active for s in srcs if s.is_stream), (
        "an open but silent cable is a connected device, not a playing one")
    d, _ = feeder.pick_now("hw:Audio,0", now=100.0)
    assert d.kind_is_hardware if hasattr(d, "kind_is_hardware") else d.source.kind == "hardware", (
        f"the selected input must keep playing; got {d.name} -- {d.why}")


def test_a_stream_that_is_actually_playing_does_take_the_bus(monkeypatch):
    from corrector import devices, feeder
    feeder._HEARD.clear(); feeder._LAST_LISTEN.clear()
    monkeypatch.setattr(devices, "stream_open", lambda d, direction="": "1,7" in str(d) or "0,7" in str(d))
    monkeypatch.setattr(feeder, "source", lambda: "")
    monkeypatch.setattr(devices, "peak_dbfs", lambda d, **k: -20.0)
    feeder.sources("hw:Audio,0", now=200.0)                # first listen: not yet convincing
    srcs = feeder.sources("hw:Audio,0", now=202.5)         # second: programme material
    bt = next(s for s in srcs if s.kind == "bluetooth")
    assert bt.active, "a cable making sound twice running is a playing device"
    d, _ = feeder.pick_now("hw:Audio,0", now=202.5)
    assert d.name == "Bluetooth", d.why


def test_a_quiet_passage_does_not_drop_a_playing_stream(monkeypatch):
    """Music has quiet moments and tracks have gaps. Dropping the stream at the first silent sample
    would switch the room back to the turntable mid-album."""
    from corrector import devices, feeder
    feeder._HEARD.clear(); feeder._LAST_LISTEN.clear()
    monkeypatch.setattr(devices, "stream_open", lambda d, direction="": True)
    monkeypatch.setattr(feeder, "source", lambda: "")
    monkeypatch.setattr(devices, "peak_dbfs", lambda d, **k: -20.0)
    feeder.sources("hw:Audio,0", now=298.0)
    feeder.sources("hw:Audio,0", now=300.0)                       # heard at t=300
    monkeypatch.setattr(devices, "peak_dbfs", lambda d, **k: -200.0)   # now silent
    srcs = feeder.sources("hw:Audio,0", now=300.0 + feeder.HEARD_FOR_S - 1)
    assert any(s.active for s in srcs if s.kind == "airplay"), "still within the heard window"
    srcs = feeder.sources("hw:Audio,0", now=300.0 + feeder.HEARD_FOR_S + 1)
    assert not any(s.active for s in srcs if s.is_stream), "past it, the stream has stopped"


def test_slow_state_is_polled_off_the_transport_thread():
    """The transport poller feeds the VU meters and decides whether the transport buttons read as
    playing -- it is the UI's heartbeat. `bluetooth()` shells out to `bluetoothctl` several times
    with multi-second timeouts, and putting it on that thread froze the meters and left
    Stop/Corrected looking dead. Anything that can block belongs on its own thread."""
    import inspect
    from corrector import gui_core
    src = inspect.getsource(gui_core._start_transport_poller)
    body = src[src.index("def loop("):src.index("def slow_loop(")]
    for slow in ("bluetooth()", "sources()", "_adopt_engine_layout"):
        assert slow not in body, f"{slow} must not run on the transport poller"
    assert 'name="sources-poll"' in src, "slow state needs its own thread"


def test_the_level_probe_is_not_fooled_by_silence_dressed_as_audio(monkeypatch):
    """Replaces two source-greps with the thing they were standing in for.

    Both bugs are reproduced here as BYTES, because that is what the function actually consumes:

    * arecord writes a WAV when its output is stdout, and the 44-byte RIFF header read as int16
      peaks at -1.4 dBFS -- so every cable measured as loud, including one nothing was writing;
    * a capture's first period after opening carries whatever was left in the ring, so an idle
      cable read as loud every couple of seconds and the arbiter flapped once a second, 26 opens
      of the DAC in a boot.

    A grep for `-t raw` and for a slice expression could not tell either story, and would pass for
    an implementation that did the textually-right thing wrongly.
    """
    import struct
    from corrector import devices

    class R:
        def __init__(self, out): self.stdout = out

    # A WAV header followed by pure digital silence. Read naively, the header is loud.
    header = b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + b"\x10\x00\x00\x00" + b"\x01\x00" * 14
    monkeypatch.setattr("subprocess.run", lambda *a, **k: R(header + b"\x00" * 8000))
    assert devices.peak_dbfs("hw:X") < devices.SILENCE_DBFS, (
        "a WAV header is not programme material")

    # Loud first period, silent afterwards: the stale ring, which must not count as playing.
    loud = struct.pack("<h", 20000) * 2000
    monkeypatch.setattr("subprocess.run",
                        lambda *a, **k: R(loud + b"\x00" * (len(loud) * 3)))
    assert devices.peak_dbfs("hw:X") < devices.SILENCE_DBFS, (
        "the period delivered at open is stale, not a stream starting")

    # ...and real audio throughout is still heard.
    monkeypatch.setattr("subprocess.run", lambda *a, **k: R(loud * 4))
    assert devices.peak_dbfs("hw:X") > devices.SILENCE_DBFS



def test_an_excitation_pauses_the_feeder_so_it_can_reach_the_bus(monkeypatch):
    """Before the arbiter, nothing wrote the bus unless a hardware input was selected, so a
    measurement could just write it. Now the feeder is on it whenever anything plays -- and the
    probe got EBUSY, reported as "the program source is busy -- stop AirPlay and try again" with
    no AirPlay in the room.

    Driven through the real call rather than grepped for, so it also pins the ORDER (pause before
    the write) and that the feeder is put back on the way out however the play ended.
    """
    import numpy as np
    from corrector import feeder, remote, remote_measure
    order = []
    monkeypatch.setattr(feeder, "pause", lambda: order.append("pause") or "paused")
    monkeypatch.setattr(feeder, "resume", lambda: order.append("resume") or "")
    monkeypatch.setattr(remote_measure, "_focus", lambda out, corrected=False: "")
    monkeypatch.setattr(remote_measure, "_play_buffer_alsa",
                        lambda buf, fs, dev: order.append("play") or "")
    monkeypatch.setattr(remote.PLAY, "measure_restore", lambda: None)
    monkeypatch.setattr(remote_measure, "_await_program", lambda stop, timeout, quiet_db=-70.0: 0.0)

    remote._hotswap_play(np.zeros((480, 2), "float32"), 48000, [0], [0])
    assert order == ["pause", "play", "resume"], order

    # ...and the feeder comes back even when the write fails.
    order.clear()
    monkeypatch.setattr(remote_measure, "_play_buffer_alsa",
                        lambda buf, fs, dev: order.append("play") or "no device")
    remote._hotswap_play(np.zeros((480, 2), "float32"), 48000, [0], [0])
    assert order == ["pause", "play", "resume"], order



def test_one_loud_reading_does_not_start_a_switch(monkeypatch):
    """The flap: 47 source changes and 26 opens of the DAC in a single boot, in a one-second cycle
    between the hardware input and an idle Bluetooth cable. A capture's first period after opening
    carries whatever was left in the ring, so an idle cable read as loud every couple of seconds --
    the arbiter switched to it, found silence, switched back, and repeated. That churn is the most
    likely thing to have wedged the DAC's capture endpoint."""
    from corrector import devices, feeder
    feeder._HEARD.clear(); feeder._LAST_LISTEN.clear(); feeder._PENDING.clear()
    monkeypatch.setattr(devices, "stream_open", lambda d, direction="": True)
    monkeypatch.setattr(feeder, "source", lambda: "")
    monkeypatch.setattr(devices, "peak_dbfs", lambda d, **k: -10.0)
    assert not any(s.active for s in feeder.sources("hw:Audio,0", now=10.0) if s.is_stream), (
        "one loud reading is a transient, not a stream starting")
    assert any(s.active for s in feeder.sources("hw:Audio,0", now=12.5) if s.is_stream), (
        "two in a row is programme material")


def test_a_capture_endpoint_is_not_assumed_to_be_an_optical_input():
    """The belief that cost an evening: this project assumed a DAC's capture endpoint carried its
    optical input. The appliance's own mains DAC (SAVITECH 262a:9123) declares no S/PDIF INPUT at
    all -- its only S/PDIF terminal is an OUTPUT, and the capture endpoint is fed from an analogue
    Line Connector:

        IN  0x0101 USB Streaming    OUT 0x0605 SPDIF interface
        IN  0x0603 Line Connector   OUT 0x0101 USB Streaming   <- what the host reads

    So optical audio never reached the host; it was decoded to the DAC's own outputs and heard
    directly, which sounds identical to a working chain until the volume control does nothing.
    The docstrings said otherwise for months, so this pins the correction in place.
    """
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent / "src" / "corrector"
    claims = []
    for f in root.glob("*.py"):
        for i, line in enumerate(f.read_text().splitlines(), 1):
            low = line.lower()
            if "optical" in low and ("offers" in low or "dictates" in low):
                claims.append(f"{f.name}:{i}: {line.strip()}")
    assert not claims, (
        "a capture's capabilities are the CAPTURE's, not an optical input's:\n  "
        + "\n  ".join(claims))
    assert "There is no S/PDIF INPUT terminal" in (root / "feeder.py").read_text(), (
        "the finding has to stay written down where a hardware source is described")


def test_the_level_probe_asks_arecord_for_raw_samples():
    """Deliberately a source-grep, and it earns it -- kept after a mutation experiment showed the
    behavioural test above CANNOT catch this: a faked `subprocess.run` returns the same bytes
    whatever arguments it is given, so nothing short of running arecord can see the flag.

    arecord writes a WAV when its output is stdout. Without -t raw the 44-byte RIFF header comes
    back as samples and peaks at -1.4 dBFS, so every cable measures as loud -- including one
    nothing is writing -- and an idle Bluetooth device takes the bus for ever.
    """
    import inspect
    from corrector import devices
    assert '"-t", "raw"' in inspect.getsource(devices.peak_dbfs), (
        "arecord must be asked for raw samples; the default container is WAV")


def test_the_level_probe_does_not_demand_a_cables_exact_format(monkeypatch):
    """Reported as "Bluetooth played, hot switch to AirPlay not working", and the asymmetry was
    the whole clue.

    snd-aloop pins each cable to whatever its writer opened: shairport's is S32_LE, bluealsa's is
    S16_LE. The probe asked `hw:` for a fixed S16_LE, so it opened Bluetooth's cable and failed on
    AirPlay's with "Sample format non available" -- returning -200 dBFS, which reads as silence.
    AirPlay could therefore never look active and was never switched to, while Bluetooth worked.

    A probe wants a LEVEL, not bit-exactness. Asserted on the call rather than the source, because
    the device string is an observable argument.
    """
    from corrector import devices
    seen = {}

    class R:
        stdout = b"\x00" * 4000

    def spy(argv, **kw):
        seen["dev"] = argv[argv.index("-D") + 1]
        return R()

    monkeypatch.setattr("subprocess.run", spy)
    devices.peak_dbfs("hw:Loopback,1,6")
    assert seen["dev"].startswith("plughw:"), (
        f"a level probe must let ALSA convert; asked for {seen['dev']!r}")
    devices.peak_dbfs("plughw:Loopback,1,7")
    assert seen["dev"] == "plughw:Loopback,1,7", "an explicit plughw is left alone"


def test_the_remote_page_shows_what_is_playing_and_offers_profiles_as_a_menu():
    """The remote listed profiles as a stack of buttons and said nothing about the source, which is
    the one thing that matters now that sources switch by themselves: "nothing is playing" and
    "playing over Bluetooth" looked identical. Reported as "the profile picker in the remote is
    terrible, it should be a pulldown menu" and "you never implemented the listed remote
    improvements"."""
    from corrector.remote import PAGE
    assert '<select id="prof"' in PAGE, "profiles belong in a menu, not a stack of buttons"
    assert "/agent/sources" in PAGE, "the page must say what is playing and why"
    assert "path_problems" in PAGE, "the plan-vs-reality check belongs in front of a user"
    assert "/agent/live" in PAGE and "<canvas" in PAGE, "live spectrum"
    assert "bMute" in PAGE, "mute existed in the desktop and not here"


def test_unknown_bus_level_does_not_end_a_stream_hold(monkeypatch):
    """"Nobody to ask" is not "the music stopped".

    The cable being fed cannot be sampled -- the feeder holds it -- so the ACTIVE source's level
    comes from the engines. When the engines are restarting, or a measurement has them, there is
    no answer at all. That used to arrive as -200 dBFS, indistinguishable from silence, so the
    stream lost its hold: the arbiter switched to the hardware input, the feeder restarted (a hard
    gap in the audio), the cable came free, the next listen heard the stream and it switched back.
    Measured flapping every ~13 s during an engine restart, audibly glitching once per switch.
    """
    from corrector import feeder

    monkeypatch.setattr(feeder, "source", lambda: "hw:Loopback,1,6")
    for d in (feeder._HEARD, feeder._PENDING, feeder._LAST_LISTEN):
        d.clear()

    # Heard clearly, twice, so the hold is established.
    monkeypatch.setattr(feeder, "_bus_level", lambda: -20.0)
    assert feeder._has_signal("AirPlay", "hw:Loopback,1,6", 100.0) is False   # first listen arms
    assert feeder._has_signal("AirPlay", "hw:Loopback,1,6", 102.0) is True

    # Engines gone. The hold must survive: no evidence is not evidence of absence.
    monkeypatch.setattr(feeder, "_bus_level", lambda: None)
    assert feeder._has_signal("AirPlay", "hw:Loopback,1,6", 104.0) is True
    assert feeder._has_signal("AirPlay", "hw:Loopback,1,6", 106.0) is True

    # ...and a real, MEASURED silence still ends it, or the hold would never release.
    for d in (feeder._HEARD, feeder._PENDING, feeder._LAST_LISTEN):
        d.clear()
    monkeypatch.setattr(feeder, "_bus_level", lambda: -200.0)
    assert feeder._has_signal("AirPlay", "hw:Loopback,1,6", 200.0) is False


def test_upnp_is_a_stream_and_competes_with_the_others_on_the_same_terms():
    """A third streaming source must be arbitrated, not special-cased.

    `STREAM_KINDS` is what makes a source eligible to take the bus from the hardware input and to
    be compared against another stream by which started most recently. A kind missing from it is a
    source that can never win the bus, which is silent and looks like "UPnP does not work".
    """
    assert "upnp" in STREAM_KINDS
    assert Source(name="UPnP", kind="upnp", device="hw:Loopback2,1,0").is_stream


def test_upnp_takes_the_bus_from_the_hardware_input_like_any_other_stream():
    """The user's rule, applied to the new source: streaming wins over the selected input."""
    hw = Source(name="sndrpihifiberry", kind="hardware", device="hw:sndrpihifiberry,0")
    up = Source(name="UPnP", kind="upnp", device="hw:Loopback2,1,0", active=True, since=10.0)
    d, _held = pick([hw, up], now=11.0)
    assert d.device == "hw:Loopback2,1,0", d.why


def test_the_most_recent_stream_wins_whichever_two_they_are():
    """Priority between streams is recency, and adding a kind must not introduce a pecking order.

    Asserted both ways round: a test that only checks UPnP beating AirPlay would also pass if UPnP
    had simply been given the highest priority, which is the thing this must NOT be.
    """
    air = Source(name="AirPlay", kind="airplay", device="a", active=True, since=10.0)
    up = Source(name="UPnP", kind="upnp", device="u", active=True, since=20.0)
    assert pick([air, up], now=21.0)[0].device == "u"

    air_later = Source(name="AirPlay", kind="airplay", device="a", active=True, since=30.0)
    up_earlier = Source(name="UPnP", kind="upnp", device="u", active=True, since=20.0)
    assert pick([air_later, up_earlier], now=31.0)[0].device == "a"


def test_toslink_is_a_stream_and_competes_with_the_others_on_the_same_terms():
    """The optical input must be arbitrated, not special-cased.

    `STREAM_KINDS` is what makes a source eligible to take the bus from the hardware input and to
    be compared against another stream by which started most recently. A kind missing from it is a
    source that can never win the bus -- silent, and indistinguishable from "the TOSLINK does not
    work". That is exactly the state this input was in until 2026-09-05: a bridge locked to the TV's
    clock, writing a cable that nothing would ever route.
    """
    assert "toslink" in STREAM_KINDS
    assert Source(name="TOSLINK", kind="toslink", device="hw:Loopback2,1,1").is_stream


def test_toslink_takes_the_bus_from_the_hardware_input_like_any_other_stream():
    """Turning the TV on should interrupt the selected input, as any stream does."""
    hw = Source(name="sndrpihifiberry", kind="hardware", device="hw:sndrpihifiberry,0")
    tv = Source(name="TOSLINK", kind="toslink", device="hw:Loopback2,1,1", active=True, since=10.0)
    d, _held = pick([hw, tv], now=11.0)
    assert d.device == "hw:Loopback2,1,1", d.why


def test_the_newest_stream_wins_whether_it_is_the_tv_or_airplay():
    """No priority between stream kinds -- the tie-break is which started most recently.

    Written both ways round deliberately. A rule that happens to favour whichever kind is listed
    first in `STREAM_KINDS` would pass a one-directional test and then behave as a hidden priority
    the moment somebody reorders the tuple.
    """
    ap = Source(name="AirPlay", kind="airplay", device="a", active=True, since=10.0)
    tv = Source(name="TOSLINK", kind="toslink", device="t", active=True, since=20.0)
    d, _held = pick([ap, tv], now=25.0)
    assert d.device == "t", d.why

    ap_later = Source(name="AirPlay", kind="airplay", device="a", active=True, since=30.0)
    d, _held = pick([ap_later, tv], now=35.0)
    assert d.device == "a", d.why
