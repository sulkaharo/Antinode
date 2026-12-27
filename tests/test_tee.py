"""Which source the loopback tee reads.

The tee is the appliance's single reader of the program: one capture in, private fan-outs out, so
each engine and the live tap get a stream nobody else shares. Which capture it read used to be fixed
in the service unit -- the AirPlay loopback -- so a routing that captured from anywhere else left
every fan-out silent. Reported as "the playback graphs aren't showing anything when routing input
uses the DAC for input"; the graphs read the tap, the tap reads a fan-out, the fan-outs had nothing.
"""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from corrector import tee


def test_a_display_name_is_resolved_to_something_alsa_can_open():
    """The capture picker stores what the TARGET opens, which for a PortAudio device is a display
    name. The tee is an ALSA program and cannot open one."""
    assert tee.source_for("USB HIFI Audio: Audio (hw:3,0)") == "hw:3,0"
    assert tee.source_for("Hifi Audio: USB Audio (hw:4,0)") == "hw:4,0"
    assert tee.source_for("hw:3,0") == "hw:3,0"
    assert tee.source_for("plughw:3,0") == "hw:3,0"


def test_a_card_index_becomes_the_cards_stable_name(tmp_path, monkeypatch):
    """Indices are assigned in probe order, so unplugging a USB DAC and plugging it back in can
    renumber it -- and the tee would then read whatever landed on the old number. The routing stores
    `hw:Audio` for exactly this reason; the tee's source follows the same rule."""
    real = open
    (tmp_path / "card3").mkdir()
    (tmp_path / "card3" / "id").write_text("Audio\n", encoding="utf-8")

    def fake_open(path, *a, **k):
        p = str(path)
        if p.startswith("/proc/asound/card3/"):
            return real(str(tmp_path / "card3" / os.path.basename(p)), *a, **k)
        return real(path, *a, **k)

    monkeypatch.setattr("builtins.open", fake_open)
    assert tee.source_for("USB HIFI Audio: Audio (hw:3,0)") == "hw:Audio,0"
    # An index no card claims stays an index rather than becoming a wrong name.
    assert tee.source_for("Ghost (hw:9,0)") == "hw:9,0"


def test_a_loopback_named_by_index_is_named_by_card_too(tmp_path, monkeypatch):
    """The capture picker's own label for the AirPlay loopback is "Loopback: PCM (hw:2,1)" -- the
    card by INDEX. It resolved to `hw:2,1,0`, which opens today and points at a different card the
    day the indices shuffle."""
    real = open
    (tmp_path / "card2").mkdir()
    (tmp_path / "card2" / "id").write_text("Loopback\n", encoding="utf-8")

    def fake_open(path, *a, **k):
        p = str(path)
        if p.startswith("/proc/asound/card2/"):
            return real(str(tmp_path / "card2" / os.path.basename(p)), *a, **k)
        return real(path, *a, **k)

    monkeypatch.setattr("builtins.open", fake_open)
    assert tee.source_for("Loopback: PCM (hw:2,1)") == "hw:Loopback,1,0"
    assert tee.source_for("hw:2,0") == "hw:Loopback,1,0"


def test_a_loopback_source_is_always_subdevice_zero():
    """The fan-outs ARE loopback subdevices, so a source of hw:Loopback,1,1 would be the tee reading
    its own output -- a feedback loop that presents as a hang. Subdevice 0 is where the program
    arrives; every other subdevice on that card belongs to the tee."""
    assert tee.source_for("plughw:Loopback,1,0") == "hw:Loopback,1,0"
    assert tee.source_for("Loopback: PCM (hw:Loopback,1,1)") == "hw:Loopback,1,0"
    for sub in tee.FANOUT_SUBDEVICES:
        got = tee.source_for(f"hw:Loopback,1,{sub}")
        assert got == "hw:Loopback,1,0", f"fan-out {sub} resolved to {got}, a loop"


def test_an_unresolvable_source_changes_nothing():
    """Applying a source restarts the tee, which is a gap in the audio. A name that cannot be
    resolved is not worth one -- and a tee reading a guessed device is worse than one reading the
    device it read before."""
    assert tee.source_for("") == ""
    assert tee.source_for("MacBook Pro Speakers") == ""
    assert tee.source_for("antinode_out") == ""
    # ...unless the device list says what it really is.
    devs = [{"name": "AirPlay", "source_device": "plughw:Loopback,1,0", "in": 2, "out": 0}]
    assert tee.source_for("AirPlay", devs) == "hw:Loopback,1,0"


def test_the_bus_is_only_rewritten_when_its_parameters_change(tmp_path, monkeypatch):
    """Writing the file is what restarts the tee, so it must be written only when something actually
    differs -- every config save would otherwise interrupt the audio.

    What is written changed on 2026-08-01, and the reason is worth keeping. The tee's SOURCE used to
    follow the routing's capture device; it is now always the bus, and how the program reaches the
    bus is feeder.py's job. That inversion is what stops everything sharing the tee -- measurement in
    particular -- from depending on where the music comes from.

    The bus's PARAMETERS still follow the program source, because snd-aloop pins a cable to whoever
    opens it first and the tee opens first: pin it to what the source produces and nothing has to
    resample.
    """
    from corrector import devices
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    monkeypatch.setattr(devices, "is_loopback", lambda card: str(card).startswith("Loopback"))
    monkeypatch.setattr(devices, "params",
                        lambda dev, capture=True: devices.Params(48000, "S24_3LE", 2))

    note = tee.ensure("USB HIFI Audio: Audio (hw:3,0)")
    assert tee.BUS_READ in note, note
    body = open(tee.env_path(), encoding="utf-8").read()
    assert f"ANTINODE_TEE_SOURCE={tee.BUS_READ}" in body, body
    assert "-r 48000" in body and "-f S24_3LE" in body, "the bus carries what the source produces"
    mtime = os.path.getmtime(tee.env_path())

    assert tee.ensure("USB HIFI Audio: Audio (hw:3,0)") == "", "nothing changed, nothing written"
    assert tee.ensure("hw:3,0") == "", "and the same device written another way is the same device"
    assert os.path.getmtime(tee.env_path()) == mtime, "the file was touched with nothing to say"

    # A source with DIFFERENT parameters does rewrite it -- that is the one case worth a restart.
    monkeypatch.setattr(devices, "params",
                        lambda dev, capture=True: devices.Params(96000, "S32_LE", 2))
    assert tee.ensure("Other: Card (hw:4,0)") != ""
    assert "-r 96000" in open(tee.env_path(), encoding="utf-8").read()


def test_the_unit_reads_the_file_and_the_tee_watches_it():
    """Three pieces have to agree or the source silently stays at the default: the unit must read
    tee.env, it must pass --watch, and the C must act on it."""
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "linux")
    unit = open(os.path.join(root, "antinode-tee.service"), encoding="utf-8").read()
    assert "EnvironmentFile=-" in unit and "tee.env" in unit
    assert "ANTINODE_TEE_SOURCE" in unit
    assert "--watch" in unit, "the app must be able to apply a change without root"
    # The installer used to carry its own copy of all three, which is two places to keep in step
    # and one of them untested on the machine it ships to. It now installs the file above.
    setup = open(os.path.join(root, "airplay-setup.sh"), encoding="utf-8").read()
    assert "antinode-tee.service" in setup, "the installer must install the unit that has them"
    c = open(os.path.join(root, "antinode-tee.c"), encoding="utf-8").read()
    assert "--watch" in c and "watch_mtime" in c
    assert "Restart=always" in open(os.path.join(root, "antinode-tee.service"),
                                    encoding="utf-8").read()


def test_the_source_is_opened_with_parameters_it_actually_offers():
    """The default is AirPlay's -- 44.1 kHz, S32_LE -- and this appliance's DAC optical input offers
    S16_LE and S24_3LE only, over 44.1-192 kHz. Assuming would have meant the tee failing to open it
    outright, so the fan-outs stay silent for a new reason instead of the old one. Parsed from
    `arecord --dump-hw-params`, which asks the driver without capturing anything."""
    dac = """FORMAT:  S16_LE S24_3LE
SUBFORMAT:  STD MSBITS_MAX
CHANNELS: 2
RATE: [44100 192000]
"""
    got = tee.parse_hw_params(dac)
    assert got == {"format": "S24_3LE", "rate": 48000, "channels": 2}, got

    # A single rate is a single rate -- a cheap USB card's 8 kHz mic input really does offer nothing
    # else, and picking 48000 anyway would fail to open.
    mic = "FORMAT:  S16_LE S24_3LE\nCHANNELS: 2\nRATE: 8000\n"
    assert tee.parse_hw_params(mic)["rate"] == 8000

    # 48 kHz when it is available, because that is what the correction runs at.
    assert tee.parse_hw_params("RATE: [8000 48000]\n")["rate"] == 48000
    assert tee.parse_hw_params("RATE: [8000 44100]\n")["rate"] == 44100
    # The widest format offered; nothing wider than 32-bit physical width fits the tee's buffer.
    assert tee.parse_hw_params("FORMAT:  S16_LE S32_LE\n")["format"] == "S32_LE"
    assert tee.parse_hw_params("FORMAT:  S16_LE\n")["format"] == "S16_LE"
    assert "format" not in tee.parse_hw_params("FORMAT:  FLOAT64_LE\n"), "wider than the buffer"
    # Nothing said means nothing claimed -- the caller keeps its default.
    assert tee.parse_hw_params("") == {}


def test_the_bus_parameters_come_from_the_source_not_from_the_cable(tmp_path, monkeypatch):
    """Pinning parameters here was once the bug and is now the fix, and the difference is WHICH
    device is measured.

    The old code probed the tee's own source. When that source was a cable the tee already held,
    /proc reported the tee's own choice back as if the device had said it -- circular -- and one
    wrong value (a channel range read as its minimum) pinned the cable to mono, which shairport then
    adapted to and which outlived the code fix.

    The bus's parameters now come from the PROGRAM SOURCE, which is a different device that the tee
    does not hold, so there is nothing circular about asking it. A loopback source is the exception:
    it IS the bus, so it is policy (AirPlay's, which shairport cannot vary) rather than measurement.
    """
    from corrector import devices
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    monkeypatch.setattr(devices, "is_loopback", lambda card: str(card).startswith("Loopback"))
    asked = []

    def fake_params(dev, capture=True):
        asked.append(dev)
        return devices.Params(48000, "S24_3LE", 2)

    monkeypatch.setattr(devices, "params", fake_params)
    tee.ensure("USB HIFI Audio: Audio (hw:3,0)")
    assert asked and all(tee.BUS_READ not in a for a in asked), (
        f"the bus must not be probed for its own parameters; asked {asked}")
    assert "hw:Audio,0" in asked[0] or "hw:3,0" in asked[0], asked


def test_a_loopback_source_pins_the_bus_to_airplays_parameters(tmp_path, monkeypatch):
    """A loopback source IS the bus, so its parameters cannot be measured from it -- probing returns
    whatever the tee last pinned. They are policy: AirPlay's 44.1 kHz S32_LE, which shairport cannot
    emit anything else at. Letting the tee choose instead put the cable at 48 kHz, and shairport's
    plug layer then resampled into it, displacing CamillaDSP's AsyncSinc -- the better resampler and
    the one the drift servo acts on.
    """
    from corrector import devices
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    monkeypatch.setattr(devices, "is_loopback", lambda card: str(card).startswith("Loopback"))
    tee.ensure("plughw:Loopback,1,0")
    body = open(tee.env_path(), encoding="utf-8").read()
    assert f"ANTINODE_TEE_SOURCE={tee.BUS_READ}" in body
    assert f"-r {devices.DEFAULT_RATE}" in body and f"-f {devices.DEFAULT_FORMAT}" in body, body


def test_the_bus_reports_the_parameters_that_were_DECIDED_not_the_cables_reflection(
        tmp_path, monkeypatch):
    """The fault, as reported: "the Routing view shows the SUB is not outputting anything and indeed
    I think bass is thin".

    A fan-out has no parameters of its own. snd-aloop pins a subdevice to whoever opens it first and
    reflects that back at the other end, so an engine that probes its fan-out to learn what the bus
    carries is asking a mirror -- if it got there before the tee, the cable answers with the engine's
    own guess. On the appliance that answer was 48000/S24_3LE (left over from the optical input),
    the tee wanted 44100/S32_LE, and `/proc/asound/Loopback/pcm0p/sub2/hw_params` read `closed` for
    a whole session while the sub DAC dutifully played an empty cable.

    So the answer must come from the decision -- the parameters `ensure` wrote and the tee will pin
    -- and never from probing the bus.
    """
    from corrector import devices
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    monkeypatch.setattr(devices, "is_loopback", lambda card: str(card).startswith("Loopback"))
    probed = []
    monkeypatch.setattr(devices, "params",
                        lambda d, capture=True: probed.append(d) or devices.Params(48000, "S24_3LE", 2))
    tee.ensure("plughw:Loopback,1,0")
    probed.clear()
    p = tee.bus_params()
    assert not probed, f"the bus must not be probed for what it carries; asked {probed}"
    assert (int(p.rate), str(p.format)) == (devices.DEFAULT_RATE, devices.DEFAULT_FORMAT), p


def test_a_bus_with_no_decision_behind_it_falls_back_to_asking(tmp_path, monkeypatch):
    """Probing is the fallback for a bus this has never configured -- there is no decision to read,
    and refusing to answer at all would be worse than measuring."""
    from corrector import devices
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "absent.env"))
    monkeypatch.setattr(devices, "params",
                        lambda d, capture=True: devices.Params(96000, "S32_LE", 2))
    assert int(tee.bus_params().rate) == 96000


def test_what_the_tee_HAS_open_beats_what_it_was_told_to_prefer(tmp_path, monkeypatch):
    """`-r/-f/-c` are preferences, and the bus can refuse them.

    shairport-sync holds the bus's WRITE side permanently, and snd-aloop keeps a cable at the
    parameters of whoever opened it first -- so a bus already pinned to AirPlay's 44100/S32_LE stays
    there however the tee is configured, and every fan-out inherits that pin. Reading the decision
    instead of the fact put a secondary engine on 48000/S24_3LE against a 44100/S32_LE fan-out,
    where it refused to start and the card went silent: the same failure the decision was introduced
    to fix, one level further along.

    Reading the bus is not the mirror problem. The tee is the one holding it open, so this is the
    tee's own answer -- and unlike a fan-out, no engine can get there first.
    """
    from corrector import devices
    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    monkeypatch.setattr(devices, "is_loopback", lambda card: str(card).startswith("Loopback"))
    monkeypatch.setattr(devices, "params",
                        lambda d, capture=True: devices.Params(48000, "S24_3LE", 2))
    tee.ensure("USB HIFI Audio: Audio (hw:3,0)")            # asks for the optical input's 48 kHz
    assert "-r 48000" in open(tee.env_path(), encoding="utf-8").read(), "precondition"

    # ...but the bus is already pinned, and that is what the fan-outs will carry.
    monkeypatch.setattr(devices, "running",
                        lambda d, direction="": (devices.Params(44100, "S32_LE", 2)
                                                 if "Loopback,1,0" in str(d) else devices.Params()))
    p = tee.bus_params()
    assert (int(p.rate), str(p.format)) == (44100, "S32_LE"), (
        f"the bus's actual pin must win over the preference that was written; got {p}")


def test_a_device_string_is_stored_by_card_NAME_and_not_by_index(monkeypatch):
    """`hw:3,0` means "whatever card is third today", and what is third changes.

    On 2026-08-30 a second snd-aloop card was added and the HiFiBerry moved from index 3 to 4.
    `hardware.json` held the program input as the ALSA listing string `'... (hw:3,0)'`, so the
    input silently repointed at the new loopback: digital silence on the bus, the signal path
    resolving 44100/2 from the wrong device, and the wrong parameters then cached in `tee.env` --
    so the damage outlived the cause and survived a reboot.

    `devices.card_id` had existed the whole time. `stable_device` is what makes using it the
    default rather than something each caller has to remember.
    """
    from corrector import devices as dev

    monkeypatch.setattr(dev, "card_id", lambda c: {"3": "sndrpihifiberry", "2": "Loopback"}.get(str(c), ""))
    listing = "snd_rpi_hifiberry_dac8x: HiFiBerry DAC8xADC8x HiFi snd-soc-dummy-dai-0 (hw:3,0)"
    assert dev.stable_device(listing) == "hw:sndrpihifiberry,0"
    assert dev.stable_device("hw:3,0") == "hw:sndrpihifiberry,0"
    assert dev.stable_device("plughw:2,0") == "plughw:Loopback,0"
    # A subdevice survives, because a fan-out address without one is a different cable.
    assert dev.stable_device("hw:2,1,3") == "hw:Loopback,1,3"


def test_a_name_that_has_no_card_is_left_alone(monkeypatch):
    """CoreAudio names, named PCMs and empty strings are already stable. Rewriting them would be
    this function inventing a device, which is worse than leaving a string it cannot improve."""
    from corrector import devices as dev

    monkeypatch.setattr(dev, "card_id", lambda c: "")
    for text in ("antinode_out", "MacBook Pro Speakers", "", "BlackHole 2ch"):
        assert dev.stable_device(text) == text
    # ...and an index /proc cannot name stays an index: a number beats a guess.
    assert dev.stable_device("hw:9,0") == "hw:9,0"


def test_the_routing_normalises_its_devices_on_the_way_in_and_out(monkeypatch):
    """Both directions, so a file written before this existed converges the first time it is saved.

    On the way IN as well, because a stale index has to be resolved while the card mapping is still
    whatever it is -- carrying the number forward means resolving it next boot, when it may mean a
    different card.
    """
    from corrector import devices as dev
    from corrector.hardware import HardwareConfig

    monkeypatch.setattr(dev, "card_id", lambda c: {"3": "sndrpihifiberry"}.get(str(c), ""))
    cfg = HardwareConfig.from_dict({"capture_device": "Something (hw:3,0)",
                                    "playback_device": "hw:3,0"})
    assert cfg.capture_device == "hw:sndrpihifiberry,0"
    assert cfg.playback_device == "hw:sndrpihifiberry,0"
    assert HardwareConfig(capture_device="hw:3,0").as_dict()["capture_device"] == \
        "hw:sndrpihifiberry,0"


def test_a_bus_pinned_against_the_decision_is_reported_rather_than_passed_over(monkeypatch):
    """Saying the right thing in a file is not the same as the bus carrying it.

    `ensure` returns early when `tee.env` already holds the wanted parameters -- and that early
    return was only safe if the tee had acted on them. On 2026-08-30 it had not: it started before
    that code ran, read an older file, and pinned the bus to 2ch/44100. Correcting the device then
    changed nothing, because the file now matched the decision and `ensure` returned "" while the
    bus stayed wrong, the feeder's plug layer silently converted 8 channels down to 2 to fit it,
    and the engine could not open its capture at all. Twelve minutes of silence in which every
    component reported success.

    Reported, not repaired: repairing means releasing every holder of a cable in dependency order,
    which is a deliberate interruption of the programme and not a thing to do from a start-up path
    on a guess.
    """
    from corrector import devices as _d, tee as t

    monkeypatch.setattr(t, "_bus_params", lambda cap, devs=None: ["-r", "48000", "-c", "8"])
    monkeypatch.setattr(t, "env_path", lambda: "/nonexistent/tee.env")

    class Live:
        rate, format, channels = 44100, "S32_LE", 2

    monkeypatch.setattr(_d, "running", lambda dev: Live())
    why = t._bus_disagrees(["-r", "48000", "-c", "8"])
    assert "WRONG parameters" in why and "44100" in why and "2 channels" in why, why
    assert "systemctl" in why, "the message must say how to clear it; it is not obvious"

    class Right:
        rate, format, channels = 48000, "S32_LE", 8

    monkeypatch.setattr(_d, "running", lambda dev: Right())
    assert t._bus_disagrees(["-r", "48000", "-c", "8"]) == "", "a healthy bus must say nothing"


def test_ensure_itself_reports_the_mismatch_and_not_just_the_helper(tmp_path, monkeypatch):
    """The wiring, not the arithmetic.

    The first version of the test above called `_bus_disagrees` directly -- which passes on the
    broken code too, because the defect was that `ensure` returned "" without ever calling it. Same
    shape as the remap guard earlier the same day: asserting that a function works proves nothing
    about whether anybody uses it.
    """
    from corrector import devices as _d

    monkeypatch.setattr(tee, "env_path", lambda: str(tmp_path / "tee.env"))
    monkeypatch.setattr(_d, "is_loopback", lambda card: str(card).startswith("Loopback"))
    monkeypatch.setattr(_d, "params", lambda dev, capture=True: _d.Params(48000, "S32_LE", 8))

    # First call writes the file and says what it did.
    assert tee.BUS_READ in tee.ensure("Card (hw:3,0)")

    # Second call: the file agrees, and so does the bus. Silence is correct.
    class Right:
        rate, format, channels = 48000, "S32_LE", 8

    monkeypatch.setattr(_d, "running", lambda dev: Right())
    assert tee.ensure("Card (hw:3,0)") == ""

    # Same file, but the bus is pinned to something else -- the 2026-08-30 outage exactly.
    class Wrong:
        rate, format, channels = 44100, "S32_LE", 2

    monkeypatch.setattr(_d, "running", lambda dev: Wrong())
    why = tee.ensure("Card (hw:3,0)")
    assert why and "WRONG parameters" in why, (
        f"ensure passed over a bus pinned against its own decision: {why!r}")


def test_pythons_idea_of_the_fanout_ring_matches_the_C():
    """A mirrored constant is two owners; this is the guard that makes it one.

    `TEE_LATENCY_US` in `linux/antinode-tee.c` is where the fan-out ring is actually sized, and
    Python needs the number because it constrains what the engine's servo may be asked to hold.
    Copying it is the pragmatic answer -- the C is compiled on the appliance and not importable --
    but an uncaught divergence here is silent and audible: the servo would target a queue depth the
    pipe cannot hold, the ring would pin full, and the tee would shed the tail of every block.
    """
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "linux")
    c = open(os.path.join(root, "antinode-tee.c"), encoding="utf-8").read()
    m = re.search(r"#define TEE_LATENCY_US\s+(\d+)", c)
    assert m, "TEE_LATENCY_US is gone from the C; the mirror below has nothing to track"
    assert int(m.group(1)) == tee.FANOUT_LATENCY_US, (
        f"the C sizes the fan-out at {int(m.group(1))} us and tee.FANOUT_LATENCY_US says "
        f"{tee.FANOUT_LATENCY_US}. Whatever depends on the Python value is now wrong.")
    # DERIVED from the constant, not pinned to one value of it. This line said `== 1920` with the
    # comment "48 kHz at 40 ms is 1920 frames", which is a guard that fails whenever the number it
    # is supposed to TRACK is deliberately changed -- so it reads as a regression instead of as the
    # edit it is, and the tempting fix is to retype the new literal. The invariant is the
    # arithmetic, and the sanity bound is that a fan-out ring must hold several copy blocks.
    want = int(tee.FANOUT_LATENCY_US * 48000 / 1_000_000)
    assert tee.fanout_ring_frames(48000) == want, (
        f"48 kHz at {tee.FANOUT_LATENCY_US} us is {want} frames")

    mf = re.search(r"#define FRAMES\s+(\d+)", c)
    assert mf, "FRAMES is gone from the C"
    frames = int(mf.group(1))
    assert want >= 3 * frames, (
        f"the fan-out ring is {want} frames and the copy block is {frames}: a block must be a small "
        "fraction of the buffer it is written into, or nearly every write lands on a nearly-full "
        "ring. That mistake produced 77 xruns per ten seconds in spdif-out."
    )


def test_one_cable_serves_exactly_one_consumer():
    """No two roles may name the same snd-aloop cable. A `hw:` capture admits ONE reader.

    Three places used to name cables independently and they disagreed (agent-todo G3):
    `remote_base._FANOUTS` gave a second output card `hw:Loopback,1,2`, `BUS_METER_DEVICE` WAS
    `hw:Loopback,1,2` under a docstring asserting the cable had "no consumer at all", and
    `_FANOUTS` also listed 1,4 and 1,5 which the unit never writes. Dormant only because this
    appliance has one output card; the day a second is added the meter and that engine fight for
    the cable, and the loser plays an empty one while reporting success.
    """
    from corrector import tee
    seen = {}
    for role, cables in tee.FANOUT_ROLES.items():
        for c in cables:
            assert c not in seen, (
                f"cable {c} is claimed by both {seen[c]!r} and {role!r}; a hw: capture "
                f"admits exactly one reader")
            seen[c] = role


def test_every_cable_a_consumer_reads_is_one_the_tee_actually_writes():
    """A role naming a cable outside the unit's output list is a consumer reading silence.

    `_FANOUTS` named `hw:Loopback,1,4` and `1,5` for a third and fourth output card, and
    `antinode-tee.service` is told to write 0,1 0,2 0,3 and nothing else. That is the "DAC
    dutifully plays an empty cable" failure, pre-wired.
    """
    import os
    from corrector import tee
    for role, cables in tee.FANOUT_ROLES.items():
        for c in cables:
            assert c in tee.TEE_OUTPUTS, (
                f"role {role!r} reads cable {c}, which linux/antinode-tee.service does not write")

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "linux", "antinode-tee.service"), encoding="utf-8") as fh:
        unit = fh.read()
    execs = [ln for ln in unit.splitlines() if ln.startswith("ExecStart=")]
    assert len(execs) == 1, execs
    written = tuple(sorted(
        int(tok.rsplit(",", 1)[1]) for tok in execs[0].split()
        if tok.startswith("hw:Loopback,0,")))
    assert written == tee.TEE_OUTPUTS, (
        f"the unit writes cables {written} but tee.TEE_OUTPUTS says {tee.TEE_OUTPUTS}")


def test_asking_for_an_engine_cable_that_does_not_exist_raises():
    """It must FAIL, not fall back. The code this replaces did

        cap = _FANOUTS[i] if i < len(_FANOUTS) else _FANOUTS[-1]

    which handed a second output card the FIRST card's cable: two CamillaDSP instances on one
    capture. Half the speakers go silent and every component reports success -- the same deadlock
    `tee.bus_params`'s docstring describes, reached from the other side.
    """
    import pytest
    from corrector import tee
    n = len(tee.FANOUT_ROLES["engine"])
    assert tee.fanout("engine", n - 1) == f"hw:Loopback,1,{tee.FANOUT_ROLES['engine'][n - 1]}"
    with pytest.raises(ValueError):
        tee.fanout("engine", n)


def test_the_two_consumers_derive_their_cables_from_the_map():
    """...rather than repeating a literal, which is how the three of them drifted apart."""
    from corrector import remote_base, remote_telemetry, tee
    assert remote_base._FANOUTS == [
        tee.fanout("engine", i) for i in range(len(tee.FANOUT_ROLES["engine"]))]
    assert remote_telemetry.BUS_METER_DEVICE == tee.fanout("busmeter")
    assert remote_telemetry.BUS_METER_DEVICE not in remote_base._FANOUTS
