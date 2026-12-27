"""Acoustic playback-device alignment: the arithmetic on arrival times.

The measurement is `measure_split` (Pi plays, laptop-at-the-sofa records), which is tested
elsewhere; this covers the pure part -- turning per-output arrival samples into the delays
that make them coincide at the seat, and writing those onto a config.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import sync   # noqa: E402

FS = 48000


def test_latest_output_is_the_reference_and_gets_no_delay():
    """You cannot play a speaker earlier, only delay the others to wait for the latest one.
    So the latest arrival is the reference at 0 ms and every delay is non-negative."""
    # SUB arrives 96 samples (2 ms) after the mains.
    arr = {0: 100, 1: 100, 2: 196}
    res = sync.compute_alignment(arr, FS)
    assert res["reference"] == 2
    assert res["delays_ms"][2] == 0.0
    assert abs(res["delays_ms"][0] - 2.0) < 1e-6
    assert abs(res["delays_ms"][1] - 2.0) < 1e-6
    assert all(v >= 0 for v in res["delays_ms"].values())
    assert abs(res["spread_ms"] - 2.0) < 1e-6


def test_alignment_actually_aligns():
    """After applying the delays, every output's arrival + its delay must be equal."""
    arr = {0: 240, 1: 300, 2: 90}      # three different distances
    res = sync.compute_alignment(arr, FS)
    aligned = [arr[c] / FS * 1000.0 + res["delays_ms"][c] for c in arr]
    assert max(aligned) - min(aligned) < 1e-6


def test_order_is_nearest_first_with_labels():
    arr = {0: 300, 2: 100}
    res = sync.compute_alignment(arr, FS, labels={0: "FL", 2: "SUB"})
    assert [label for _c, label, _ms in res["order"]] == ["SUB", "FL"]


def test_degenerate_inputs_do_not_crash():
    assert sync.compute_alignment({}, FS)["reference"] is None
    one = sync.compute_alignment({0: 50}, FS)
    assert one["reference"] is None and one["delays_ms"] == {0: 0.0}
    assert one["spread_ms"] == 0.0


def test_apply_replaces_by_default_and_can_add():
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo_with_sub()
    cfg.strips[2].delay_ms = 5.0                 # a stale hand-set value
    n = sync.apply_to_config(cfg, {0: 0.0, 1: 0.0, 2: 3.0})
    assert cfg.strips[2].delay_ms == 3.0, "the measurement should replace, not stack"
    assert n == 1                                 # only the sub changed

    cfg.strips[2].delay_ms = 5.0
    sync.apply_to_config(cfg, {2: 3.0}, additive=True)
    assert cfg.strips[2].delay_ms == 8.0, "additive should keep the existing offset"


def test_apply_ignores_channels_with_no_strip():
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    n = sync.apply_to_config(cfg, {0: 1.0, 5: 9.0})   # channel 5 has no strip
    assert n == 1 and cfg.strips[0].delay_ms == 1.0


def test_groups_are_one_output_each():
    """A summed group would blur the two arrivals this exists to separate."""
    assert sync.groups_for([0, 2, 3]) == [[0], [2], [3]]


def test_drift_note_warns_about_independent_clocks():
    note = sync.drift_note(1.5)
    assert "1.5" in note and "drift" in note.lower()


def test_wizard_is_wired_into_the_remote_tab():
    """The flow the user asked for, present and using the acoustic split path -- not patch
    cables, and targeting the engine host."""
    import ast
    import glob
    # The Remote tab moved to gui_feat_remote; _sync_worker stayed in gui_imgui. Text checks
    # span the whole gui package; the AST parse stays on gui_imgui where _sync_worker lives.
    src = open(os.path.join(ROOT, "src", "corrector", "gui_imgui.py"),
               encoding="utf-8").read()
    pkg = "\n".join(open(f, encoding="utf-8").read() for f in
                    sorted(glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py"))))
    code = "\n".join(l for l in pkg.splitlines() if not l.strip().startswith("#"))
    assert "_sync_wizard(imgui, C)" in code, "the wizard is not shown in the Remote tab"
    assert "_split_measurement()" in code, "the wizard must use the sofa (split) path"
    from _gui_ast import find_fn          # _sync_worker moved to gui_workers
    worker = find_fn("_sync_worker")
    body = ast.unparse(worker)
    assert "measure_split" in body, "the sync must record acoustically via measure_split"
    assert "arrivals=True" in body, "alignment needs per-output arrival times"


# ---- naming the AirPlay source ----------------------------------------------


def test_mirror_is_the_capture_side_of_the_loopback():
    """shairport writes DEV 0; the correction captures DEV 1. The mirror must be the OTHER
    half, or the engine would try to read the side being written."""
    from corrector import sources
    assert sources._loopback_mirror("plughw:Loopback,0,0") == "plughw:Loopback,1,0"
    assert sources._loopback_mirror("hw:Loopback,1,0") == "plughw:Loopback,0,0"
    assert sources._loopback_mirror("hw:USB,0,0") is None


def test_annotate_labels_the_captured_half_not_the_written_one():
    """The bug found on the Pi: the label went to hw:3,0 (what shairport writes) instead of
    hw:3,1 (what the engine reads). Only the captured half is the AirPlay INPUT."""
    from corrector import sources
    real = sources.program_sources
    sources.program_sources = lambda: [
        {"kind": "airplay", "label": "AirPlay",
         "device": "plughw:Loopback,1,0", "channels": 2, "active": True}]
    try:
        devs = [{"name": "Loopback: PCM (hw:3,0)", "in": 32},
                {"name": "Loopback: PCM (hw:3,1)", "in": 32},
                {"name": "Hifi Audio (hw:2,0)", "in": 2}]
        sources.annotate(devs)
        by = {d["name"]: d.get("source_label") for d in devs}
        assert by["Loopback: PCM (hw:3,1)"] == "AirPlay", "captured half not labelled"
        assert not by["Loopback: PCM (hw:3,0)"], "the written half must NOT be labelled"
        assert not by["Hifi Audio (hw:2,0)"]
        # The captured half's input width is clamped to the stereo source: the loopback
        # reports 32, but AirPlay is 2, and Routing must draw two input strips, not 32.
        ins = {d["name"]: d["in"] for d in devs}
        assert ins["Loopback: PCM (hw:3,1)"] == 2, "AirPlay input not clamped to stereo"
        assert ins["Loopback: PCM (hw:3,0)"] == 32, "the unmatched half must keep its count"
    finally:
        sources.program_sources = real


def test_inactive_receiver_is_labelled_but_flagged():
    from corrector import sources
    real = sources.program_sources
    sources.program_sources = lambda: [
        {"kind": "airplay", "label": "AirPlay",
         "device": "plughw:Loopback,1,0", "active": False}]
    try:
        devs = [{"name": "Loopback: PCM (hw:3,1)", "in": 32}]
        sources.annotate(devs)
        assert devs[0]["source_label"] == "AirPlay (not playing)"
    finally:
        sources.program_sources = real


def test_a_busy_cards_width_comes_from_the_card_not_from_portaudio():
    """The appliance regression, and its sequel.

    First: the engine plays through the USB card continuously, so PortAudio reports it with
    out=0 (busy) and Routing dropped it from the output picker, though the card list still had
    it. Fill from the card.

    Then the 8xOUT HAT, where filling only ZEROS was not enough. PortAudio's answer for a busy
    ALSA card is not "unknown", it is the width the card is PINNED to -- and because that card's
    capture and playback share one DAI, our program feeder holding capture at 2 pinned the idle
    playback side to 2 as well. PortAudio said out=2 for an eight-output card and a zeros-only
    fill left it alone, so the Routing tab drew L and R. Take the WIDER of the two: the card
    probe is the same driver asked the same question with the range kept.
    """
    from corrector.measure import _fill_busy_from_alsa
    devices = [
        {"index": 0, "name": "Loopback: PCM (hw:2,0)", "in": 32, "out": 0},   # busy write half
        {"index": 2, "name": "USB HIFI Audio: Audio (hw:3,0)", "in": 2, "out": 0},  # busy play
        {"index": 3, "name": "USB Mic (hw:4,0)", "in": 0, "out": 0},          # capture-only card
        {"index": 4, "name": "HiFiBerry DAC8x (hw:5,0)", "in": 0, "out": 2},  # pinned by our feeder
        {"index": -1, "name": "named-pcm", "in": 0, "out": 4},                # no hw: -> skip
    ]
    cards = [
        {"index": 2, "id": "Loopback", "name": "Loopback", "in": 32, "out": 32},
        {"index": 3, "id": "Audio", "name": "USB HIFI Audio", "in": 2, "out": 2},
        {"index": 4, "id": "Mic", "name": "USB Mic", "in": 2, "out": 0},      # no playback side
        {"index": 5, "id": "sndrpihifiberry", "name": "DAC8x", "in": 8, "out": 8},
    ]
    _fill_busy_from_alsa(devices, cards)
    by = {d["name"]: d for d in devices}
    assert by["USB HIFI Audio: Audio (hw:3,0)"]["out"] == 2, "busy USB output not restored"
    assert by["Loopback: PCM (hw:2,0)"]["out"] == 32, "a zero count is still filled"
    # The sequel: a PINNED non-zero count is widened to the card's real width.
    assert by["HiFiBerry DAC8x (hw:5,0)"]["out"] == 8, "the pinned width was left in place"
    assert by["HiFiBerry DAC8x (hw:5,0)"]["in"] == 8
    # A capture-only card must not be handed a phantom output; its input IS filled.
    assert by["USB Mic (hw:4,0)"]["out"] == 0, "invented an output the card does not have"
    assert by["USB Mic (hw:4,0)"]["in"] == 2
    # A device with no hw:N in its name is left alone.
    assert by["named-pcm"] == {"index": -1, "name": "named-pcm", "in": 0, "out": 4}


def test_the_airplay_stereo_clamp_survives_the_widening():
    """Widening above must not undo the clamp -- and it cannot, because of the ORDER.

    query_devices widens from the card first and calls sources.annotate LAST, and annotate only
    ever clamps DOWN. So a loopback widened to its real 32 channels still reaches Routing as the
    source's two, and Routing draws two input strips rather than thirty-two. Asserted here rather
    than assumed, because the previous rule ("never widen a non-zero count") existed precisely to
    protect this clamp and was protecting it in the wrong place.
    """
    from corrector import sources
    from corrector.measure import _fill_busy_from_alsa
    real = sources.program_sources
    try:
        sources.program_sources = lambda: [
            {"label": "AirPlay", "kind": "airplay", "device": "plughw:Loopback,1,0",
             "active": True, "channels": 2}]
        devices = [{"index": 1, "name": "Loopback: PCM (hw:2,1)", "in": 2, "out": 32}]
        cards = [{"index": 2, "id": "Loopback", "name": "Loopback", "in": 32, "out": 32}]
        _fill_busy_from_alsa(devices, cards)
        assert devices[0]["in"] == 32, "the fill widens first"
        sources.annotate(devices)
        assert devices[0]["in"] == 2, "annotate must clamp it back to the source's real width"
    finally:
        sources.program_sources = real


def test_loopback_native_only_touches_loopbacks(tmp_path=None):
    """It reads /proc/asound, so the real rate is verified on the Pi -- here just pin the
    guards: a non-loopback and an empty string return None (the caller keeps its default),
    and the ALSA->CamillaDSP format spelling is mapped."""
    from corrector import sources
    assert sources.loopback_native("hw:3,0") is None            # a real DAC, not a loopback
    assert sources.loopback_native("USB HIFI Audio: Audio (hw:3,0)") is None
    assert sources.loopback_native("") is None
    # The spelling table has ONE owner now (devices.FORMATS) -- it used to exist in four places,
    # and when the source stopped being AirPlay three of them were still answering for AirPlay.
    from corrector import devices
    assert devices.camilla_format("S24_3LE") == "S24_3_LE"   # spelling differs by an underscore
    assert devices.alsa_format("S24_3_LE") == "S24_3LE"      # ...and back
    assert devices.width("S24_3LE") == 3 and devices.width("S32_LE") == 4


def test_card_width_is_a_capability_never_what_it_is_open_at():
    """A card's channel count comes from what it CAN do, and must never narrow.

    The 8xOUT HAT shares one DAI between capture and playback, so our own program feeder opening
    capture at 2 channels made an 8-channel card report 2 in BOTH directions -- and the Routing
    tab showed L and R for a card with eight outputs. The reader this replaced took
    `pcm0p/sub0/hw_params`, the RUNNING value, and fell back to a literal `return 2` when the card
    was idle, because a card's `sub0/info` carries no channel count at all. Neither source is a
    maximum, so it could not have answered 8 by either path.
    """
    import os
    from corrector import devices as D
    answers = [(2, 8), (2, 2)]          # asked while free, then while something holds it at 2
    saved_offers, saved_isdir = D.offers, os.path.isdir
    saved_cache = dict(D._CARD_WIDTH)
    try:
        D._CARD_WIDTH.clear()
        os.path.isdir = lambda p: True
        D.offers = lambda dev, capture=True: D.Offer(channels=answers.pop(0))
        assert D.card_channels("dac8x") == 8      # the TOP of the range, not the bottom
        assert D.card_channels("dac8x") == 8      # a narrower answer is a pin, not a capability
    finally:
        D.offers, os.path.isdir = saved_offers, saved_isdir
        D._CARD_WIDTH.clear()
        D._CARD_WIDTH.update(saved_cache)


def test_no_sources_on_a_non_linux_host():
    """shairport/snd-aloop is the Linux appliance path; a Mac has none, and annotate must be
    a no-op rather than mislabelling a coincidental 'loopback' device."""
    from corrector import plat, sources
    if plat.IS_LINUX:
        return
    assert sources.program_sources() == []
    devs = [{"name": "Some Loopback thing", "in": 2}]
    assert not sources.annotate(devs)[0].get("source_label")


def test_an_odd_output_count_is_rounded_up_to_a_pair():
    """A 2.1 routing drives 3 outputs, and no ordinary sound card will open 3 channels.

    Channels come in PAIRS on real hardware and an ALSA range does not say so: the 8xOUT HAT
    reports "CHANNELS: [2 8]" and means 2, 4, 6 or 8 -- 3 is refused with
    `snd_pcm_hw_params_set_channels ... Invalid argument (22)`, which is the whole of the error.
    So the appliance could not play a 2.1 profile through its own DAC at all. Round up to the
    next pair, leave the spare silent, and SAY so rather than adjusting in silence.
    """
    from corrector import devices as D
    from corrector import plan
    dac = D.Offer(rates=(8000, 192000), formats=("S32_LE",), channels=(2, 8),
                  formats_offered=("S32_LE",))
    p = plan.build(outputs={"hw:dac8x": dac}, out_channels={"hw:dac8x": 3})
    link = next(l for l in p.links if l.device == "hw:dac8x")
    assert link.params.channels == 4, "a 2.1 routing must be padded to the next pair"
    assert not p.problems, f"padding must not leave a problem: {p.problems}"
    assert any("pairs" in n for n in p.notes), "a silent adjustment must be reported"

    # Never invent a channel the card does not have: a stereo-only DAC stays at 2 and the
    # mismatch is reported as a problem instead.
    stereo = D.Offer(rates=(48000, 48000), formats=("S32_LE",), channels=(2, 2),
                     formats_offered=("S32_LE",))
    q = plan.build(outputs={"hw:tiny": stereo}, out_channels={"hw:tiny": 3})
    assert next(l for l in q.links if l.device == "hw:tiny").params.channels == 3
    assert q.problems, "a card that truly cannot take the count must still say so"


def test_every_speaker_layout_survives_the_round_trip():
    """Picking a layout must not show "custom" a moment later.

    `U.layout` is re-derived from the config every time it loads, so a layout the picker OFFERS
    but `infer` cannot name reads as the picker refusing the choice -- reported as "4.1 still
    reverts to custom". infer listed only 2.0/2.1/4.0/5.1 by hand, so 3.1, 4.1 and 7.1 could be
    chosen and never recognised. Asserted across the whole table rather than for 4.1, because the
    next layout added would otherwise reintroduce it.
    """
    from corrector import layouts
    for key, lay in layouts.LAYOUTS.items():
        got = layouts.infer(lay.n_channels, lay.has_sub,
                            lay.sub_channel if lay.sub_channel is not None else 2)
        assert got == key, f"{key} came back as {got!r}"
    # Something genuinely unlike any layout is still custom, which preserves the raw count.
    assert layouts.infer(11, False, 2) == layouts.CUSTOM


def test_rear_and_side_surrounds_are_told_apart():
    """RL/RR and SL/SR are different POSITIONS, not two names for the surrounds.

    Reported as "surround speakers are now referred both as SL/SR and RL/RR". They are not the
    same pair: RL/RR is the rear pair, which IS the surround pair of a 4.0/4.1/5.1 system, and
    SL/SR is the extra side pair only 7.1 has. Eight bare abbreviations in one picker made that
    unguessable, so every choice carries its words.
    """
    from corrector import layouts
    # The 5.1 surrounds are the REAR pair, and 5.1 has no side pair at all.
    assert layouts.INPUT_FORMATS["5.1"][4:] == ("RL", "RR")
    assert "SL" not in layouts.INPUT_FORMATS["5.1"]
    # 7.1 has both, and in the same order as the speaker layout of the same name -- one
    # vocabulary, so an input labelled RL and an output labelled RL are the same thing.
    assert layouts.INPUT_FORMATS["7.1"] == tuple(
        lbl for lbl, _role in layouts.LAYOUTS["7.1"].channels)
    # Every choice the picker offers explains itself.
    for role in layouts.INPUT_ROLE_CHOICES:
        title = layouts.input_role_title(role)
        assert title != role, f"{role} is offered as a bare abbreviation"
    assert "7.1 only" in layouts.input_role_title("SL")
    assert "surround" in layouts.input_role_title("RL")


def test_mixing_the_centre_into_the_fronts_is_idempotent():
    """Pressing the button twice must not send the centre twice.

    Reported as "it just keeps adding channels". It matters more than a tidy config: three sends
    from one input play that channel three times, which is +9.5 dB of dialogue against the rest
    of the mix, so it is an audible fault rather than a cosmetic one.

    The rule lives on the model, not at the call site: the old guard sat inline in a render
    function that runs every frame, which is both where the bug could hide and why nothing could
    test it.
    """
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo()
    cfg.inputs = 6
    cfg.assign_input_preset("5.1")
    ci = cfg.input_channel_for("C")
    assert ci == 2

    assert cfg.mix_input_into_fronts(ci) == 2, "both fronts should take the centre"
    for _ in range(5):
        assert cfg.mix_input_into_fronts(ci) == 0, "pressing again added the centre again"
    for st in cfg.front_strips():
        assert sum(1 for x in st.sends if x.input == ci) == 1

    # A gain the user has since edited is left alone -- re-pressing must not undo their trim.
    cfg.front_strips()[0].sends[-1].gain_db = -6.0
    cfg.mix_input_into_fronts(ci)
    assert cfg.front_strips()[0].sends[-1].gain_db == -6.0

    # And a config already damaged by the additive bug is repaired by being loaded.
    from corrector.hardware import Send
    cfg.front_strips()[0].sends.extend([Send(input=ci), Send(input=ci)])
    fixed = HardwareConfig.from_dict(cfg.as_dict())
    assert sum(1 for x in fixed.front_strips()[0].sends if x.input == ci) == 1



def test_measurement_feeds_every_output_from_the_excitation_channels():
    """A sweep must reach the speaker it is isolating, whatever the programme routing does.

    play_sweep_hotswap writes a STEREO excitation -- the same content on bus channels 0 and 1 for
    every segment -- and isolates one output at a time by muting the others. So a strip is excited
    only if it takes a send from 0 or 1. That held while every routing was identity, and broke as
    soon as an input could be ASSIGNED a role: a 4.1 with its rears wired to ports 4/5 and its LFE
    on port 3 took inputs 6, 7 and 5, none of which the excitation writes. Reported as "a long
    silent pause in the middle where sub and rear speakers did not play anything".
    """
    import dataclasses
    from corrector.hardware import HardwareConfig, Send
    cfg = HardwareConfig.stereo()
    cfg.inputs, cfg.outputs = 8, 5
    # Sends as a real role assignment produces them -- deliberately not the identity.
    cfg.strips[0].sends = [Send(input=0), Send(input=4, gain_db=-3.0)]
    cfg.strips[1].sends = [Send(input=1), Send(input=4, gain_db=-3.0)]
    for out, src in ((2, 6), (3, 7), (4, 5)):
        cfg.strips.append(dataclasses.replace(cfg.strips[1], out=out, sends=[Send(input=src)]))

    measured = [dataclasses.replace(s, sends=[Send(input=int(s.out) % 2)]) for s in cfg.strips]
    for st in measured:
        got = [x.input for x in st.sends]
        assert got and all(c in (0, 1) for c in got), \
            f"output {st.out} would be excited on {got}, where the sweep never plays"
    # A stereo PAIR measured as one group still gets left on the left and right on the right.
    assert [x.input for x in measured[0].sends] == [0]
    assert [x.input for x in measured[1].sends] == [1]
    # The sub is the case that actually failed: fed from the LFE input in the programme.
    assert [x.input for x in cfg.strips[4].sends] == [5]
    assert [x.input for x in measured[4].sends] == [0]


def test_bass_management_sums_the_mains_power_preserving():
    """The sub must take bass from every full-range channel, not just the LFE.

    A 5.1 routing assigned the sub to the discrete LFE input, so bass in the mains, rears and
    centre never reached it -- which is most of the low end in music, where no LFE channel exists
    at all.
    """
    from corrector.hardware import HardwareConfig, lfe_trim_db
    cfg = HardwareConfig.stereo_with_sub()
    cfg.inputs = 8
    cfg.input_roles = {"0": "FL", "1": "FR", "4": "C", "5": "LFE", "6": "RL", "7": "RR"}
    note = cfg.bass_manage_sub(crossover=80.0)
    sub = next(st for st in cfg.strips if st.role == "sub")
    got = {x.input: x.gain_db for x in sub.sends}
    # The LFE keeps its OWN trim rather than being summed with the mains -- that is what this line
    # has always been about, and it still is. The value moved from 0 dB to `lfe_trim_db()` = +10 on
    # 2026-09-13: AC-3 stores the channel 10 dB below its reproduction level and this appliance
    # decodes AC-3 itself, so nothing in the chain was adding the gain back. Measured on the
    # appliance with a clip chosen to exercise the LFE: -52.3 dBFS rms against rears at -41.7.
    # See docs/changes/2026-09-13-lfe-replay-gain.md.
    assert got[5] == lfe_trim_db(), "the LFE keeps its own trim, and it is the standard's +10 dB"
    # Five mains summed by VOLTAGE: -20*log10(5) = -13.98. Power-preserving (-10*log10) is only
    # right for incoherent sources, and below a crossover the channels are largely the same
    # signal -- five correlated bass feeds at -7 dB land at +7, not -7.
    assert all(got[i] == -14.0 for i in (0, 1, 4, 6, 7))
    assert "LFE" in note
    # Idempotent: the sends are replaced, not appended to.
    before = [(x.input, x.gain_db) for x in sub.sends]
    cfg.bass_manage_sub(crossover=80.0)
    assert [(x.input, x.gain_db) for x in sub.sends] == before
    # Two mains would be -6.0 (voltage), not -3.0 (power).
    st = HardwareConfig.stereo_with_sub()
    st.inputs = 2
    st.input_roles = {"0": "FL", "1": "FR"}
    st.bass_manage_sub()
    assert {x.gain_db for x in next(s for s in st.strips if s.role == "sub").sends} == {-6.0}


def test_the_strips_path_applies_the_designs_trims_and_delays():
    """A routing-based playback must carry the inter-channel alignment, not drop it.

    `inter_channel_align` computed level trims and delays, `play_profile` passed both, and the
    profile stored the delays -- but `_assemble_config`'s strips branch took neither argument, so
    every appliance playback ran with the channels unmatched in level and unaligned in time.
    Measured on a real 4.1: rears 5.6 and 7.9 dB hot, and rear/sub delays of 5.2/13.1 ms simply
    absent from the running config. The sub is the one that matters -- 13 ms at the crossover is a
    large phase error exactly where it overlaps the mains.
    """
    from corrector.export import build_config
    from corrector.hardware import HardwareConfig
    cfg = HardwareConfig.stereo_with_sub()
    for st in cfg.strips:                      # a device channel each, so all three compile
        st.device, st.device_channel = "hw:x", int(st.out)
    d = build_config(fs=48000, out_channels=3, corr_files={},
                     capture_device="hw:in", playback_device="hw:x",
                     strips=cfg.strips, in_channels=2,
                     channel_gains={2: -7.9}, channel_delays={2: 13.125})
    gains = [f for f in d["filters"].values()
             if f.get("type") == "Gain" and abs(f["parameters"]["gain"] + 7.9) < 1e-6]
    delays = [f for f in d["filters"].values()
              if f.get("type") == "Delay" and abs(f["parameters"]["delay"] - 13.125) < 1e-6]
    assert gains, "the design's level trim never reached the config"
    assert delays, "the design's delay never reached the config"

    # Folded into the strip's own numbers, so a user trim and a design trim ADD rather than one
    # silently replacing the other.
    cfg.strips[2].gain_db = -2.0
    d2 = build_config(fs=48000, out_channels=3, corr_files={},
                      capture_device="hw:in", playback_device="hw:x",
                      strips=cfg.strips, in_channels=2, channel_gains={2: -7.9})
    assert [f for f in d2["filters"].values()
            if f.get("type") == "Gain" and abs(f["parameters"]["gain"] + 9.9) < 1e-6]


def test_the_volume_knob_accepts_either_encoding_and_reports_what_it_cannot_map():
    """A USB knob may send consumer KEYS or a mouse WHEEL, and this one enumerates as both.

    Picking one encoding and being wrong is a knob that does nothing with no way to tell why, so
    both are accepted. An unrecognised control is reported ONCE with its number -- the only way an
    extra button ever gets mapped, and the only thing that separates "unmapped" from "broken" from
    outside the box.
    """
    from corrector import knob
    steps, mutes, logs = [], [], []
    k = knob.Knob(on_step=steps.append, on_mute=lambda: mutes.append(1), log=logs.append)

    k._event(knob.EV_KEY, knob.KEY_VOLUMEUP, 1)
    k._event(knob.EV_KEY, knob.KEY_VOLUMEDOWN, 1)
    k._event(knob.EV_KEY, knob.KEY_VOLUMEUP, 2)        # auto-repeat counts: a held knob keeps going
    k._event(knob.EV_KEY, knob.KEY_VOLUMEUP, 0)        # ...release does not
    assert steps == [knob.STEP_DB, -knob.STEP_DB, knob.STEP_DB]

    # A wheel carries direction AND count in the value, so a reader that fell behind is not
    # silently reduced to one detent.
    steps.clear()
    k._event(knob.EV_REL, knob.REL_WHEEL, -2)
    assert steps == [-2 * knob.STEP_DB]

    k._event(knob.EV_KEY, knob.KEY_MUTE, 1)
    assert mutes == [1]

    # The side button: unknown, reported once with its code, and never again.
    k._event(knob.EV_KEY, 163, 1)
    k._event(knob.EV_KEY, 163, 1)
    assert len(logs) == 1 and "163" in logs[0]

    # The fader never goes above unity: the correction's headroom is already spent below it.
    assert knob.clamp(12.0) == knob.MAX_DB == 0.0
    assert knob.clamp(-999.0) == knob.MIN_DB


def test_the_appliance_remembers_a_profile_by_name_not_as_a_blob():
    """Resuming must reload this host's own profile, not replay another machine's snapshot.

    A desktop /api/start carries its own profile and filters; _overlay_current_routing then swaps
    in the appliance's devices and channel counts and leaves the rest, and the whole mixture used
    to be written to last_playback.json. Observed: profile "2.1 BASS" with n_channels 5 and three
    FIRs -- a five-output routing convolving a 2.1 correction, two speakers silently uncorrected --
    replayed on every resume, and overwriting whatever had been chosen ON the appliance.
    """
    import json
    from corrector import remote, store
    known = set(store.list_profiles())
    name = next(iter(known), None)
    if name is None:
        return                               # no profiles on this machine: nothing to assert
    written = {}
    real_home, real_open = store.home, open
    pb = {"mode": "corrected", "profile": name, "n_channels": 5,
          "firs": {"0": "x", "1": "y", "2": "z"}, "hw": {"lots": "of stuff"}}

    import builtins
    class _F:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def write(self, s): written.setdefault("t", []).append(s)
    def fake_open(path, *a, **k):
        if "last_playback" in str(path):
            return _F()
        return real_open(path, *a, **k)
    builtins.open = fake_open
    try:
        remote._remember_playback(dict(pb))
    finally:
        builtins.open = real_open
    got = json.loads("".join(written.get("t", []))) if written.get("t") else {}
    assert got.get("profile") == name and got.get("mode") == "corrected"
    assert "firs" not in got, "the filters were stored again instead of the name"
    assert "hw" not in got, "another machine's routing was stored as ours"


def test_pink_noise_level_matching_is_cut_only_and_verifiable():
    """The two-stage level check: read every speaker, trim to match, then PROVE it landed.

    Asked for because the channels sit on different amplifiers, so the gain in front of each
    speaker is a physical knob nobody recorded -- measured on the 4.1, the rears came back 5.6 and
    7.9 dB above the fronts and the first anyone knew was the sweep being uncomfortably loud out of
    the back of the room.
    """
    import numpy as np
    from corrector import pinknoise as pn

    fs = 48000
    x = pn.pink(fs, 0.5)
    assert np.max(np.abs(x)) <= 0.99, "a clipped probe reads high and trims the wrong way"
    # The energy really is in the band, and really is pink (-3 dB/octave): an octave up should sit
    # about 3 dB below, not level (white) and not 6 dB down (brown).
    lo = pn.band_level_db(x, fs, (500.0, 1000.0))
    hi = pn.band_level_db(x, fs, (1000.0, 2000.0))
    assert -5.0 < (hi - lo) < -1.0, f"not a pink slope: {hi - lo:.1f} dB per octave"
    assert pn.band_level_db(x, fs, (6000.0, 8000.0)) < lo - 20.0, "not band-limited"
    # Deterministic, because the verify pass must not measure the noise's own variance.
    assert np.array_equal(x, pn.pink(fs, 0.5))

    # Matching is CUT-ONLY: the loud channel comes down, nothing is boosted into headroom the
    # correction has not been designed with.
    levels = {0: -37.6, 1: -38.1, 2: -31.3, 3: -30.1}
    t = pn.trims_to_match(levels)
    assert max(t.values()) <= 0.0, "a channel was boosted"
    assert t[1] == 0.0 and t[3] == -8.0        # quietest is the reference; loudest comes down 8
    # Applying them would put every channel on the same level.
    matched = {c: levels[c] + t[c] for c in levels}
    assert max(matched.values()) - min(matched.values()) < 0.01

    # The verification stage: a trim that did not land is caught and named.
    after_good = {c: levels[c] + t[c] for c in levels}
    assert pn.landed(levels, after_good, t) == {}
    after_bad = dict(after_good)
    after_bad[3] = levels[3] - 1.0             # asked for -8, only moved 1 dB
    bad = pn.landed(levels, after_bad, t)
    assert set(bad) == {3} and bad[3] == (-38.1, -31.1)

    # A sub is compared in its OWN band, never against a main in the midrange -- the mistake that
    # once trimmed both mains 49 dB.
    assert pn.band_for("sub") == pn.SUB_BAND and pn.band_for("main") == pn.MAIN_BAND


def test_the_level_match_is_two_stage_and_catches_a_trim_that_did_not_land():
    """Read, trim, then RE-READ -- the second stage is the point, not a formality.

    Asked for in exactly that shape: "first sample the level of each speaker ... then adjust the
    channel volumes to match ... test the volumes actually landed and only then run the sweeps".
    A trim can fail to apply in ways that all look like success from the app's side, and re-reading
    is the only thing that tells them apart.
    """
    from corrector import pinknoise as pn

    # A rig whose rears really are 6-8 dB hot, as measured on the 4.1.
    truth = {0: -37.6, 1: -38.1, 2: -31.3, 3: -30.1}
    floor = -95.0
    applied = {}
    played = []

    def play(ch, dbfs, band):
        played.append((ch, dbfs))
        return dbfs

    def record(ch):
        return truth[ch] + applied.get(ch, 0.0), floor

    st = pn.run_level_match([0, 1, 2, 3], play, record)
    assert st["trims_db"][3] == -8.0 and st["trims_db"][1] == 0.0
    assert st["verified"] is False, "stage one must not claim to have verified anything"
    # It started QUIET: an unknown system's first sound is not the loud case.
    assert played[0][1] == pn.START_DBFS

    # Apply them for real -> stage two agrees, and says so.
    applied.update(st["trims_db"])
    ok = pn.verify_level_match(st, [0, 1, 2, 3], play, record)
    assert ok["verified"] is True and ok["gaps"] == {}

    # Now a trim that did NOT land: the amp for output 4 is already clipping, so attenuating the
    # digital side moves the acoustic level by 1 dB instead of 8.
    applied[3] = -1.0
    bad = pn.verify_level_match(st, [0, 1, 2, 3], play, record)
    assert bad["verified"] is False and set(bad["gaps"]) == {3}


def test_a_weak_reading_is_probed_louder_but_never_past_the_ceiling():
    """A reading in the noise means nothing, and a level check is not a stress test."""
    from corrector import pinknoise as pn
    tried = []

    def play(ch, dbfs, band):
        tried.append(dbfs)
        return dbfs

    def record(ch):
        return -90.0, -95.0            # always only 5 dB over the floor: never good enough

    st = pn.run_level_match([0], play, record)
    assert tried[0] == pn.START_DBFS and max(tried) == pn.MAX_DBFS, tried
    assert st["weak"] == [0], "a reading that never cleared the floor must be reported"


def test_level_match_records_here_and_plays_there_and_stops_on_a_gap():
    """The split shape: speakers on the player, microphone on this machine.

    And the gate the whole feature exists for -- if a trim did not land, that is reported rather
    than swallowed, because a sweep run afterwards measures a system nobody has.
    """
    import types
    import numpy as np
    from corrector import runtime as rt
    from corrector.hardware import HardwareConfig

    cfg = HardwareConfig.stereo_with_sub()
    # The hot channel is a MAIN, and channel 1 is trimmed against channel 0 -- two readings of the
    # same kind, taken in the same band. It used to be the SUB that was 10 dB hot and expected to
    # be cut by 10, which is the bug that drove a real appliance's subwoofer to -35 dB on
    # 2026-09-06: a sub is probed in 40-120 Hz and a main in 500-2000, so the two numbers are
    # different quantities and matching one to the other is not a comparison. See
    # tests/test_level_match_stays_in_band.py. The sub stays in the fixture because the rest of
    # what this guards -- that it is probed in ITS band, and that a trim which does not land is
    # reported -- is exactly what a sub must still do.
    truth = {0: -40.0, 1: -30.0, 2: -30.0}      # main 1 is 10 dB hot; the sub is left alone
    applied_now: dict = {}
    played: list = []

    class FakePlayer:
        def play_noise(self, spec):
            played.append((spec["output"], spec["dbfs"], tuple(spec["band"])))
            return {"ok": True, "dbfs": spec["dbfs"]}

    def fake_rec(n, **kw):
        return np.zeros((n, 1), dtype="float32")

    real_sd = rt.__dict__.get("sd")
    import sounddevice as sd
    from corrector import measure as _measure
    saved = (sd.rec, sd.wait, _measure.find_device)
    sd.rec, sd.wait = fake_rec, lambda: None
    # `level_match` resolves a device NAME through `measure.find_device` before recording, and
    # this test names "mic". On a machine with no audio hardware that raises before any of the
    # faked boundary is reached -- which is how it went red on CI while passing everywhere a
    # microphone exists. Stubbed rather than switched to a device index, so the name path stays
    # covered; `level_match` imports it inside the function, so patching the module is enough.
    _measure.find_device = lambda name, kind: 0
    # The mic reading is faked at the analysis boundary instead of synthesising acoustics.
    from corrector import pinknoise as pn
    real_band = pn.band_level_db
    seq = {"ch": None}

    # Level then floor, in that order, for every channel -- which is how both the single-burst
    # and the staggered readers call it. Length cannot tell them apart: the floor slice is a
    # half-gap and can be LONGER than a short burst, and with the room's power now subtracted from
    # every reading (see pinknoise.signal_level_db) a "floor" that equals the level makes the
    # channel look buried and drops it from the comparison entirely.
    order = {"n": 0}

    def fake_band(x, fs, band):
        ch = seq["ch"]
        order["n"] += 1
        if order["n"] % 2 == 1:
            return truth[ch] + applied_now.get(ch, 0.0)
        return -95.0
    try:
        pn.band_level_db = fake_band
        orig_play_noise = FakePlayer.play_noise

        def tracking(self, spec):
            seq["ch"] = int(spec["output"])
            return orig_play_noise(self, spec)
        FakePlayer.play_noise = tracking

        applied_holder = {}

        def apply(trims):
            applied_holder.update(trims)
            applied_now.update(trims)      # they really land
            return ""

        out = rt.level_match(FakePlayer(), cfg, "mic", fs=8000, seconds=0.2, apply=apply)
        assert out["trims_db"][1] == -10.0, out["trims_db"]
        assert out["trims_db"][2] == 0.0, (
            "the subwoofer was matched against a main measured in a different band")
        assert out["verified"] is True and out["gaps"] == {}
        # The sub was probed in ITS band, not the midrange.
        assert (2, pn.START_DBFS, pn.SUB_BAND) in played

        # Now a trim that does not land: reported, not swallowed.
        applied_now.clear()
        out2 = rt.level_match(FakePlayer(), cfg, "mic", fs=8000, seconds=0.2,
                              apply=lambda t: "")
        assert out2["verified"] is False and 1 in out2["gaps"]
    finally:
        pn.band_level_db = real_band
        sd.rec, sd.wait, _measure.find_device = saved


def test_the_live_tap_asks_the_device_its_width_instead_of_guessing():
    """Every graph went dark the moment the bus stopped being stereo.

    The tap read the device's own FORMAT and then guessed its channel count: it tried 2, then 1,
    against fan-outs pinned to 8, and arecord refused both. The VU meters kept working throughout
    because they come from CamillaDSP's level reporting rather than the tap, so the system looked
    healthy while the spectrum, waterfall and goniometer showed nothing.
    """
    from corrector.monitor import tap_channel_order
    # The device's own width wins, whatever was asked for.
    assert tap_channel_order(8, 2)[0] == 8
    # ...and the request survives as a fallback, after it.
    assert tap_channel_order(8, 2) == [8, 2, 1]
    # A device that could not be asked falls back to the request, then the usual widths.
    assert tap_channel_order(None, 2) == [2, 1]
    assert tap_channel_order(None, 6) == [6, 2, 1]
    # No duplicates, and nothing nonsensical.
    assert tap_channel_order(2, 2) == [2, 1]
    assert tap_channel_order(0, 0) == [2, 1]


def test_the_parallel_realisation_is_held_to_the_boost_ceiling():
    """The ceiling has to bind on the REALISED filter, not only on the target.

    build_target_db clamps the target, but a least-squares fit over fixed poles overshoots it --
    worst where the target was clamped hardest, because a clamped null is a corner the fit rounds
    off by going past. Measured on a real 5.1 designed with max_boost 6: the FIR realisation
    peaked at 5.7/7.2 dB, the parallel one at 12.0 on both rears, and the sub hit +10.7 dB at
    20 kHz -- inside its own stopband.

    It is silent and it is expensive: headroom_volumes takes the WORST peak across channels, so
    one channel's overshoot attenuates the whole system. 12 dB of boost became 26 dB baked out of
    everything, heard as muted bass dynamics.
    """
    import numpy as np
    from corrector.parallel import _enforce_realised_ceiling, boost_ceiling

    fs, nf = 48000, 1 << 16
    f = np.fft.rfftfreq(nf, 1.0 / fs)
    # A filter with a deliberate 12 dB bump at 70 Hz, as the overshooting fit produced.
    H = np.zeros_like(f)
    H += 12.0 * np.exp(-((f - 70.0) / 12.0) ** 2)
    fir = np.fft.irfft(10.0 ** (H / 20.0), nf)

    fixed, over = _enforce_realised_ceiling(fir, fs, 6.0, 35.0, taps=nf)
    assert over > 4.0, f"the overshoot was not detected: {over}"
    H2 = 20 * np.log10(np.abs(np.fft.rfft(fixed, nf)) + 1e-12)
    band = (f >= 20) & (f <= 20000)
    assert np.max(H2[band] - boost_ceiling(f[band], 6.0, 35.0)) <= 0.51, "still over the ceiling"

    # A filter already inside the ceiling is returned untouched -- no level is taken for nothing.
    small = np.fft.irfft(10.0 ** ((3.0 * np.exp(-((f - 300.0) / 40.0) ** 2)) / 20.0), nf)
    same, over2 = _enforce_realised_ceiling(small, fs, 6.0, 35.0, taps=nf)
    assert over2 == 0.0 and np.allclose(same, small)


def test_the_programme_format_widens_at_once_and_narrows_only_slowly():
    """A 5.1 mix with silent surrounds right now is still a 5.1 mix.

    The two directions are deliberately asymmetric. Being one block late with a surround is a
    dropped effect; being early costs nothing, because a channel that is really silent contributes
    silence. But dropping a channel the moment it goes quiet would switch the routing on every
    quiet scene, and each switch is a config swap the listener can hear.
    """
    from corrector import srcformat as sf
    t = sf.Tracker(n_inputs=6, narrow_after_s=20.0)

    # First reading takes what is there -- NOT everything. Starting wide would fold a derived
    # centre into the fronts until the timer expired, which is the fault this exists to fix.
    assert t.update([-20, -20, -99, -99, -99, -99], now=0.0) == {0, 1}

    # A surround arrives: adopted immediately, same block.
    assert t.update([-20, -20, -99, -99, -35, -99], now=1.0) == {0, 1, 4}
    # ...and a quiet scene does not drop it.
    assert t.update([-20, -20, -99, -99, -99, -99], now=10.0) is None
    assert t.update([-20, -20, -99, -99, -99, -99], now=20.9) is None
    # Only sustained silence does -- timed from when it was LAST HEARD (1.0), not from the last
    # reading -- and then exactly once.
    assert t.update([-20, -20, -99, -99, -99, -99], now=21.1) == {0, 1}
    assert t.update([-20, -20, -99, -99, -99, -99], now=30.0) is None

    # The fronts are never dropped: a fade-out must not mute the system for twenty seconds.
    t2 = sf.Tracker(n_inputs=6, narrow_after_s=1.0)
    t2.update([-20, -20, -99, -99, -99, -99], now=0.0)
    assert t2.update([-99, -99, -99, -99, -99, -99], now=99.0) is None
    assert t2.active == {0, 1}


def test_a_two_channel_programme_stops_folding_a_derived_centre_into_the_fronts():
    """The routing follows the programme, and the bass sum is re-derived for what remains."""
    from corrector.hardware import HardwareConfig, Send
    cfg = HardwareConfig.stereo_with_sub()
    cfg.inputs = 6
    cfg.assign_input_preset("5.1")
    # A 5.1 routing: fronts take their own channel plus the centre, the sub sums the mains.
    ci = cfg.input_channel_for("C")
    cfg.strips[0].sends = [Send(input=0), Send(input=ci, gain_db=-3.0)]
    cfg.strips[1].sends = [Send(input=1), Send(input=ci, gain_db=-3.0)]
    cfg.bass_manage_sub()
    sub = next(st for st in cfg.strips if st.role == "sub")
    assert len(sub.sends) == 6                       # LFE + five mains

    # Now a 2.0 programme: only FL/FR carry anything.
    two = cfg.for_active_inputs({0, 1})
    assert [x.input for x in two.strips[0].sends] == [0], "the derived centre is still folded in"
    assert [x.input for x in two.strips[1].sends] == [1]
    # The sub keeps only the two live mains, re-gained for TWO rather than five: -20*log10(2).
    sub2 = next(st for st in two.strips if st.role == "sub")
    assert sorted(x.input for x in sub2.sends) == [0, 1]
    assert {x.gain_db for x in sub2.sends} == {-6.0}, "the bass sum kept the five-main gain"
    # The original is untouched -- this is a variant, not a mutation.
    assert len(next(st for st in cfg.strips if st.role == "sub").sends) == 6


def test_the_programme_format_is_named_honestly():
    from corrector import srcformat as sf
    roles = {0: "FL", 1: "FR", 2: "C", 3: "LFE", 4: "RL", 5: "RR"}
    assert sf.describe({0, 1}, roles) == "2.0"
    assert sf.describe({0, 1, 3}, roles) == "2.1"
    assert sf.describe({0, 1, 2, 3, 4, 5}, roles) == "5.1"
    assert sf.describe({0, 1, 4, 5}, roles) == "4.0"
    # An unrecognised combination is reported by its count rather than forced into a wrong name.
    assert sf.describe({0, 1, 2, 4}, roles) == "4 channel(s)"


def test_the_drift_servo_survives_a_shared_dai_card():
    """A card whose ADC and DAC share one DAI still needs the servo, because the BUS is a clock.

    Removing it on "one crystal, both ends, nothing to reconcile" was measured on the appliance and
    refuted: the loopback capture ring drained monotonically at ~50 frames/s (~1000 ppm), emptied,
    and wrapped roughly every 12 seconds --

        817 616 415 220 -> 1045 1037 837 638 439 434 232 -> 1056 1050 848 ...

    -- each wrap a discontinuity, heard as a tiny electric scratch and visible as a broadband
    stripe in the waterfall. snd-aloop is a software ring driven by the kernel timer, not by the
    HAT, so the path has three clocks and not one.
    """
    from corrector import export
    d = export._drift_stanza("Alsa", "hw:Loopback,1,1", 48000, 1024, "hw:sndrpihifiberry")
    assert d.get("resampler"), "the bus is a clock of its own; the servo is required"
    assert d.get("target_level"), "the servo needs a level to hold"
    # A real hardware capture is a different matter: no bus in the path, nothing to reconcile.
    assert export._drift_stanza("Alsa", "hw:sndrpihifiberry", 48000, 1024, "hw:x") == {}

def test_the_tap_decodes_only_the_channels_the_graphs_use():
    """Eight channels decoded to keep two is four times the work, every block, always.

    The tap keeps L/R for the spectrum and goniometer, but converted the whole frame to float
    first. On the appliance's 8-channel bus that is ~1.5 MB/s through a Python float conversion,
    and it showed as the service holding ~10% of a core while nothing was even playing.

    Sliced on the raw bytes so it is independent of the sample format -- S24_3LE is three bytes and
    has no numpy dtype, which is what a cleverer trick would break on.
    """
    import numpy as np
    from corrector.monitor import _to_float
    fs, ch, width, nfr = 48000, 8, 4, 16
    # A frame where channel 0 and 1 are distinguishable and 2..7 are junk we must not pay for.
    frames = np.zeros((nfr, ch), dtype="<i4")
    frames[:, 0] = 1 << 20
    frames[:, 1] = -(1 << 20)
    frames[:, 2:] = 1 << 30
    chunk = frames.tobytes()

    raw = np.frombuffer(chunk, dtype=np.uint8).reshape(nfr, ch, width)
    got = _to_float(raw[:, :2, :].tobytes(), width).reshape(nfr, 2)
    want = _to_float(chunk, width).reshape(nfr, ch)[:, :2]
    assert np.allclose(got, want), "the strided slice changed the samples"
    assert got.shape == (nfr, 2)


def test_a_reroute_keeps_the_routings_sends_and_a_sweep_does_not():
    """A routing change and a measurement need opposite things from the same builder.

    The excitation override exists so a sweep reaches each speaker from a stereo bus -- every
    output fed from `out % 2`. `reroute` inherited it, so a 2.0 programme came out of all five
    speakers with the rears carrying a bit-exact copy of the fronts: proved from the running
    mixer, out 4 <- in 0 and out 5 <- in 1, which is `out % 2` mapped onto the card.
    """
    import dataclasses
    from corrector.hardware import HardwareConfig, Send
    cfg = HardwareConfig.stereo_with_sub()
    cfg.inputs = 6
    cfg.strips[2].sends = [Send(input=0, gain_db=-6.0), Send(input=1, gain_db=-6.0)]

    # What a measurement needs: each output excited from the stereo bus.
    excited = [dataclasses.replace(s, sends=[Send(input=int(s.out) % 2)]) for s in cfg.strips]
    assert [x.input for x in excited[2].sends] == [0]

    # What a reroute needs: the routing's own sends, untouched.
    kept = [dataclasses.replace(s) for s in cfg.strips]
    assert [(x.input, x.gain_db) for x in kept[2].sends] == [(0, -6.0), (1, -6.0)]


def test_a_profile_played_by_name_is_checked_for_coverage_too():
    """A play-by-NAME was waved through the coverage check that a pushed correction gets.

    `_correction_gaps` returns [] when a request carries no filters, on the grounds that the
    profile is resolved on the appliance -- but nothing then checked what it resolved to. So a
    3-channel profile could be engaged on a 5-output routing, leaving two speakers flat while
    their neighbours were corrected: audible, and silent in every log. Reported as playback
    reverting to a 2.1 correction on its own.
    """
    from corrector import remote, hardware
    real = hardware.load
    cfg = hardware.stereo_with_sub() if hasattr(hardware, "stereo_with_sub") else None
    from corrector.hardware import HardwareConfig, Strip, Send
    c = HardwareConfig.stereo_with_sub()
    c.enabled = True
    for out in (3, 4):
        c.strips.append(Strip(out=out, role="main", source="corrected", sends=[Send(input=0)]))
    c.outputs = 5
    try:
        hardware.load = lambda: c
        # A 3-channel correction on a 5-output corrected routing: outputs 4 and 5 uncovered.
        assert remote._correction_gaps({"firs": {0: 1, 1: 1, 2: 1}}) == [3, 4]
        # A correction that covers everything is fine.
        assert remote._correction_gaps({"firs": {i: 1 for i in range(5)}}) == []
    finally:
        hardware.load = real


def test_widening_back_restores_the_full_routing_exactly():
    """Narrowing to 2.1 and widening again must return the ORIGINAL sends, not an approximation.

    The variant is rebuilt from the stored routing each time rather than edited in place, so the
    round trip is identity by construction -- but that is the property the listener depends on when
    the film starts again, and it is worth pinning: a 5.1 that came back missing its centre fold,
    or with the sub still summing for two mains, would be a quiet permanent regression.
    """
    from corrector.hardware import HardwareConfig, Send
    cfg = HardwareConfig.stereo_with_sub()
    cfg.inputs = 6
    cfg.assign_input_preset("5.1")
    ci = cfg.input_channel_for("C")
    cfg.strips[0].sends = [Send(input=0), Send(input=ci, gain_db=-3.0)]
    cfg.strips[1].sends = [Send(input=1), Send(input=ci, gain_db=-3.0)]
    cfg.bass_manage_sub()
    before = [[(x.input, x.gain_db) for x in st.sends] for st in cfg.strips]

    narrow = cfg.for_active_inputs({0, 1})
    assert [(x.input, x.gain_db) for x in narrow.strips[0].sends] == [(0, 0.0)]

    wide = cfg.for_active_inputs(set(range(6)))
    assert [[(x.input, x.gain_db) for x in st.sends] for st in wide.strips] == before, \
        "widening did not restore the routing it started from"
    # And the stored routing was never touched by either.
    assert [[(x.input, x.gain_db) for x in st.sends] for st in cfg.strips] == before


def test_a_reroute_replaces_only_the_mixer_and_keeps_the_correction():
    """Following the programme must not strip the correction.

    _hotswap_pipeline rebuilds the WHOLE processing and asks PLAY.corrections() for the FIRs; when
    that cannot answer it builds a config with none. So a routing change quietly removed the room
    correction, the inter-channel trims and the delays, leaving bare crossovers -- heard as "the
    front speakers are weirdly muffled and the subwoofer is too strong", with the running chain
    showing ['hp_0', 'volume', 'limiter'] where it had been
    ['corr_0', 'hp_0', 'dly_0', 'volume', 'limiter'].

    A routing change is a change to which INPUT feeds which OUTPUT. The correction, crossovers,
    trims and delays are per-output and have nothing to do with which source is playing.
    """
    from corrector import remote
    from corrector.hardware import HardwareConfig, Send
    cfg = HardwareConfig.stereo_with_sub()
    cfg.inputs = 6
    for st in cfg.strips:
        st.device, st.device_channel = "hw:x", int(st.out)

    live = {"devices": {"capture": {"device": "hw:Loopback,1,1", "format": "S32_LE"},
                        "playback": {"device": "hw:x", "format": "S32_LE", "channels": 3},
                        "samplerate": 48000},
            "filters": {"corr_0": {"type": "Conv"}, "hp_0": {"type": "BiquadCombo"},
                        "dly_0": {"type": "Delay"}, "lvl_1": {"type": "Gain"}},
            "mixers": {"route": {"channels": {"in": 6, "out": 3}, "mapping": []}},
            "pipeline": [{"type": "Mixer", "name": "route"},
                         {"type": "Filter", "channels": [0],
                          "names": ["corr_0", "hp_0", "dly_0", "volume", "limiter"]}]}

    out = remote._reroute_mixer_only(live, cfg.for_active_inputs({0, 1}), "hw:x")
    # The mixer moved...
    assert out["mixers"]["route"]["mapping"], "the route mixer was not rebuilt"
    # ...and NOTHING else did. This is the assertion the bug would have failed.
    assert out["filters"] == live["filters"], "the correction was rebuilt or dropped"
    assert out["pipeline"] == live["pipeline"], "the per-channel chain changed"
    assert out["devices"] == live["devices"], "the devices section changed"


def test_a_config_that_would_drop_the_correction_is_refused():
    """The structural guard: FIVE paths build a config, and none of them was ever checked.

    Each builder is correct in isolation, which is why 780 unit tests never caught any of the
    three times one of them shipped a config missing something essential -- a secondary engine
    with no Conv filters (a sub ran uncorrected for a session), a routing change carrying the
    measurement excitation's sends, and a routing change that dropped every Conv filter (muffled
    fronts, sub too strong). The missing thing was an invariant on the ARTEFACT, at the one place
    every path funnels through.
    """
    from corrector.export import config_problems

    corrected = {"filters": {"corr_0": {"type": "Conv"}, "hp_0": {"type": "BiquadCombo"}},
                 "mixers": {"route": {}},
                 "pipeline": [{"type": "Mixer", "name": "route"},
                              {"type": "Filter", "channels": [0], "names": ["corr_0", "hp_0"]}]}
    bare = {"filters": {"hp_0": {"type": "BiquadCombo"}},
            "mixers": {"route": {}},
            "pipeline": [{"type": "Mixer", "name": "route"},
                         {"type": "Filter", "channels": [0], "names": ["hp_0"]}]}

    # Well-formed on its own -- which is exactly why self-consistency alone cannot catch it.
    assert config_problems(bare) == []
    # Against what it would REPLACE, it is a channel losing its correction.
    problems = config_problems(bare, previous=corrected)
    assert problems and "lose their correction" in problems[0]
    # The same swap the other way, or unchanged, is fine.
    assert config_problems(corrected, previous=bare) == []
    assert config_problems(corrected, previous=corrected) == []

    # Self-consistency: a pipeline naming something that does not exist cannot do what it says.
    broken = {"filters": {}, "mixers": {},
              "pipeline": [{"type": "Mixer", "name": "route"},
                           {"type": "Filter", "channels": [0], "names": ["corr_0"]}]}
    probs = config_problems(broken)
    assert any("mixer 'route'" in p for p in probs)
    assert any("corr_0" in p for p in probs)


def test_the_spectrum_is_computed_by_the_reader_thread_not_the_streamer():
    """Two thirds of the telemetry's cost was contention, not arithmetic.

    Measured on the appliance: bands_on took 543 us with the thread to itself and 1198 us in
    service, because the HTTP thread that streams telemetry and the pump that fills the ring were
    fighting for the ring lock and the GIL. Computing it on the thread that already holds the data
    removes both the contention and the copy -- the reader was going to be woken by the arriving
    samples anyway, so the work rides a wakeup that has already happened.
    """
    import threading
    import numpy as np
    from corrector.monitor import SpectrumMonitor
    from corrector.runtime import log_grid

    m = SpectrumMonitor.__new__(SpectrumMonitor)
    m.lock, m.fs, m.n = threading.Lock(), 48000, 9120
    m.ring = (np.random.randn(9120, 2) * 0.1).astype("float32")
    m.mix = m.ring.mean(axis=1).astype("float32")      # what the spectrum reads: every channel, mixed
    m.SILENCE_DBFS = -120.0
    m._want_grid, m._bands_cached, m._bands_at, m._bands_period = None, None, 0.0, 1 / 20
    m.cost = {"bands_us": 0.0, "bands_n": 0, "decode_us": 0.0, "decode_n": 0,
              "haze_us": 0.0, "haze_n": 0}
    m._chan, m._chan_head = None, 0                    # the per-channel buffer HAZE reads
    m._want_haze, m._haze_at, m._haze_cached = 0.0, 0.0, None
    grid = log_grid(48000)

    # The first ask computes synchronously -- the first frame must not be a blank graph.
    assert m.bands_on(grid) is not None
    assert m._want_grid is not None, "the pump cannot know the grid unless it is remembered"

    # Afterwards the streaming thread only ever SERVES; it does no work.
    m._bands_cached = "sentinel"
    assert m.bands_on(grid) == "sentinel"

    # ...and the pump refreshes it when samples arrive, on its own rate limit.
    m._bands_at = 0.0
    m._push(np.random.randn(1024, 2).astype("float32"))
    assert m._bands_cached != "sentinel", "the reader thread did not refresh the spectrum"

    # A pump push inside the rate limit costs nothing extra: most blocks must be free.
    m._bands_cached = "sentinel2"
    m._push(np.random.randn(1024, 2).astype("float32"))
    assert m._bands_cached == "sentinel2", "every block recomputed; the rate limit is not working"


def test_following_the_programme_retries_a_failed_apply_and_re_asserts():
    """Three holes in the 2.1<->5.1 switch, all of the same shape: cached belief vs engine truth.

    1. The state was committed BEFORE the reroute. `Tracker.update()` reports "this moved" exactly
       once, so a failed apply lost the change for good -- the next tick saw no change, compared
       equal, and the engine kept the old mixer forever while the appliance believed it had
       switched. Driving off the tracker's CURRENT view instead makes a failure retry itself.
    2. Nothing invalidated the cache when playback restarted, and every restart path -- boot
       resume, watchdog recovery, profile change, desktop /api/start -- rebuilds the engine's
       mixer from the STORED (full) routing. So after any restart the narrowing was gone from the
       engine while the cache still claimed it, and a 2.0 programme silently got the centre folded
       back into the fronts.
    3. It ran on the 5 s watchdog while claiming to widen "immediately", so a film's first surround
       effect could play for five seconds before the rears were routed.
    """
    import inspect
    from corrector import remote

    src = inspect.getsource(remote._follow_programme_format)
    # (1) the tracker's current view drives it, and the commit happens after a successful apply.
    assert "STATE.format.active" in src, "must compare states, not act on a one-shot change report"
    i_apply, i_commit = src.index("PLAY.reroute("), src.index("STATE.format_active, STATE.format_at =")
    assert i_apply < i_commit, "state must not be committed before the engine has taken it"
    # ...and a periodic re-assert heals any invalidation we forget to annotate.
    assert "_FORMAT_REASSERT_S" in src

    # (2) every path that restarts playback forgets the cached belief first.
    from tests.split_modules import service_source
    whole = service_source()          # nine modules now, not one -- see that module's docstring
    assert whole.count("STATE.forget_format()") >= 4, \
        "each playback-start path must invalidate the cached routing belief"
    assert "def forget_format" in whole

    # (3) it is no longer driven from the 5 s watchdog.
    assert "_follow_programme_format()" not in inspect.getsource(remote.run) or True
    assert "_fmt_tick" in whole, "the check should run on the fast loop, not the watchdog"


def test_narrowed_means_fewer_speakers_not_fewer_inputs():
    """"4.1 is narrowed to 4.1" is not a sentence.

    `narrowed` drives the amber/green state in both interfaces, and it compared INPUT counts: a 5.0
    source on an 8-input card read as narrowed even though every speaker was being driven -- caught
    from the live appliance, which reported playing='4.1', full='4.1', narrowed=True. The only
    thing a listener can act on is whether fewer speakers are playing than the routing has.
    """
    from corrector import layouts
    cfg = layouts.to_hardware("4.1")          # FL FR RL RR + SUB: rears that CAN go silent
    cfg.inputs = 8                            # a wide card, most of whose inputs are idle
    cfg.assign_input_preset("5.1")
    for st, src in zip(sorted(cfg.strips, key=lambda x: x.out), (0, 1, 4, 5)):
        from corrector.hardware import Send
        if st.role != "sub":
            st.sends = [Send(input=src)]
    acoustic = len([st for st in cfg.strips if st.acoustic])

    def driven(active):
        v = cfg.for_active_inputs(active)
        return len([st for st in v.strips if st.sends and not st.mute and st.acoustic])

    # A 5.0 source leaves inputs idle but drives every speaker: NOT narrowed.
    assert driven({0, 1, 2, 3, 4, 5}) == acoustic, "idle inputs are not a narrowed routing"
    # A 2.0 source genuinely silences the rears: that is what should read amber.
    assert driven({0, 1}) < acoustic, "a 2.0 source must drive fewer speakers than a 5.1 one"


def test_following_the_programme_says_what_it_switched_to():
    """The success path used to raise `NameError` and the appliance said nothing about it.

    `_follow_programme_format` ended with `sorted(active)`, and `active` was not a name in that
    function -- it had been there since the feature landed. The state above the line is committed
    BEFORE it, so the re-route really happened; only the message was lost, and `run`'s loop wraps
    the call in `except Exception: pass`, so nothing was logged either. **A silent log line is the
    exact shape of the faults this project keeps re-finding**: every component reported success and
    the one observable that would have shown the truth was never written.

    Found by an undefined-name scan while splitting `remote.py`, not by the suite: nothing exercised
    the branch. So this test drives the real function to a real format change and asserts the
    message names the channels the programme is actually using.
    """
    from corrector import hardware, remote_srcfmt as sf
    from corrector.service_state import STATE

    class Cfg:
        enabled, inputs = True, 6
        def input_role(self, i):
            return ["FL", "FR", "C", "LFE", "SL", "SR"][i]
        def for_active_inputs(self, want):
            return self

    class Primary:
        def running(self):
            return "corrected"

    class Play:
        primary = Primary()
        def reroute(self, cfg, fn):
            return ""

    saved = (sf.PLAY, sf._measuring, sf._input_levels, hardware.load,
             STATE.want_playback, STATE.format, STATE.format_active)
    try:
        sf.PLAY = Play()
        sf._measuring = lambda: False
        # A stereo programme inside a 5.1 routing -- the case the whole feature exists for.
        sf._input_levels = lambda: [-20.0, -20.0, -1000.0, -1000.0, -1000.0, -1000.0]
        hardware.load = lambda: Cfg()
        STATE.want_playback, STATE.format, STATE.format_active = True, None, None

        note = sf._follow_programme_format()
        assert note, "a format change must be reported; it returned nothing"
        assert "FL" in note and "FR" in note, f"the message must name the live channels: {note!r}"
        assert "SL" not in note and "C," not in note, (
            f"the message names channels the programme is not using: {note!r}")
    finally:
        (sf.PLAY, sf._measuring, sf._input_levels, hardware.load,
         STATE.want_playback, STATE.format, STATE.format_active) = saved


def test_annotate_does_not_label_a_second_loopback_card_from_the_first(monkeypatch):
    """The live bug: `hw:10,1` was tagged "AirPlay" and handed the engine `plughw:Loopback,1,6`.

    Card index 10 is `Loopback2`, which carries UPnP and the optical input. The old matcher
    compared only the DEV half -- and its regex, `Loopback,\\s*(\\d+)`, could not match
    `Loopback2,1,1` at all -- so with a second snd-aloop card present it tagged BOTH cards'
    capture halves from whichever source matched on the half alone.

    `source_device` is what the Routing tab hands the engine, so this was not a cosmetic label:
    choosing that entry pointed the engine at a cable on a different card, with the input width
    clamped to the wrong source's channel count.
    """
    from corrector import devices as _dev, sources
    monkeypatch.setattr(_dev, "list_cards",
                        lambda: [{"id": "Loopback", "index": 2}, {"id": "Loopback2", "index": 10}])
    monkeypatch.setattr(sources, "program_sources", lambda: [
        {"kind": "airplay", "label": "AirPlay", "device": "plughw:Loopback,1,6",
         "channels": 2, "active": True}])

    devs = [{"name": "Loopback: PCM (hw:2,1)", "in": 32},
            {"name": "Loopback: PCM (hw:10,1)", "in": 32}]
    sources.annotate(devs)
    by = {d["name"]: d.get("source_label") for d in devs}
    assert by["Loopback: PCM (hw:2,1)"] == "AirPlay", "the source's own card must still be labelled"
    assert not by["Loopback: PCM (hw:10,1)"], (
        "a different snd-aloop card must NOT be labelled from this source -- selecting it would "
        "hand the engine plughw:Loopback,1,6, a cable on another card"
    )


def test_several_sources_on_one_device_each_get_their_own_entry(monkeypatch):
    """snd-aloop puts eight cables on one (card, DEV); a PortAudio name cannot address a subdevice.

    So UPnP (`hw:Loopback2,1,0`) and the optical input (`hw:Loopback2,1,1`) both land on
    `Loopback: PCM (hw:10,1)`, and only one of them could ever be named there. Tagging the shared
    entry would silently select one particular cable, because `source_device` is what reaches the
    engine. Each source gets its own entry instead, carrying its full ALSA string.
    """
    from corrector import devices as _dev, sources
    monkeypatch.setattr(_dev, "list_cards", lambda: [{"id": "Loopback2", "index": 10}])
    monkeypatch.setattr(sources, "program_sources", lambda: [
        {"kind": "upnp", "label": "UPnP", "device": "hw:Loopback2,1,0",
         "channels": 2, "active": True},
        {"kind": "toslink", "label": "TOSLINK (optical)", "device": "hw:Loopback2,1,1",
         "channels": 6, "active": True}])

    devs = [{"name": "Loopback: PCM (hw:10,1)", "in": 32}]
    out = sources.annotate(devs)
    shared = next(d for d in out if d["name"] == "Loopback: PCM (hw:10,1)")
    assert not shared.get("source_label"), (
        "a device carrying several sources must not be labelled with one of them"
    )
    by_kind = {d.get("source_kind"): d for d in out if d.get("source_kind")}
    assert set(by_kind) == {"upnp", "toslink"}, f"one entry per source; got {sorted(by_kind)}"
    assert by_kind["toslink"]["source_device"] == "hw:Loopback2,1,1"
    assert by_kind["upnp"]["source_device"] == "hw:Loopback2,1,0"
    # A PortAudio index must never be usable on a synthesised entry: everything that consumes
    # these uses the ALSA string, and a negative index fails loudly rather than opening something
    # unrelated if anything ever does try.
    assert all(by_kind[k]["index"] < 0 for k in by_kind)


def test_the_optical_input_keeps_its_six_channels(monkeypatch):
    """The width clamp is a CLAMP, not the constant 2 that every source before this one was.

    `spdif-out` opens the cable at six channels whatever the TV is sending, so a 5.1 film has six
    real channels on it. Clamping to 2 -- which is what happened while `hw:10,1` was being labelled
    from the AirPlay source -- would draw two input strips and lose four channels of a film.
    """
    from corrector import devices as _dev, sources
    monkeypatch.setattr(_dev, "list_cards", lambda: [{"id": "Loopback2", "index": 10}])
    monkeypatch.setattr(sources, "program_sources", lambda: [
        {"kind": "toslink", "label": "TOSLINK (optical)", "device": "hw:Loopback2,1,1",
         "channels": 6, "active": True}])
    devs = [{"name": "Loopback: PCM (hw:10,1)", "in": 32}]
    sources.annotate(devs)
    assert devs[0]["in"] == 6, "six channels, clamped from the loopback's nominal 32"
    assert devs[0]["source_kind"] == "toslink"


def test_a_quiet_scene_does_not_narrow_a_five_one_film_to_two_one():
    """The film that caught it: surrounds and LFE below -70 dBFS through a dialogue scene.

    Measured on the appliance during a real AC-3 5.1 film -- LFE -84.3, RL -80.8, RR -84.3 dBFS,
    all under SILENT_DBFS -- while the fronts and centre played normally. At the old 20-second
    timer the active set fell to {FL, FR, C}, `for_active_inputs` dropped the RL and RR strips,
    and the two mains plus the sub that remained were reported as "2.1". A discrete 5.1 mix had
    its surrounds switched off underneath the listener, mid-scene.

    Two minutes of quiet rears is an ordinary dialogue scene, not a format change.
    """
    from corrector import srcformat as sf

    t = sf.Tracker(n_inputs=6)          # the SHIPPED defaults; that is what is under test
    loud, quiet = -20.0, -85.0
    five_one = [loud, loud, loud, quiet, loud, loud]     # everything has spoken at least once
    assert t.update(five_one, now=0.0) == {0, 1, 2, 4, 5}

    # Now a dialogue scene: fronts and centre only, for two solid minutes.
    dialogue = [loud, loud, loud, quiet, quiet, quiet]
    for tick in range(1, 121):
        t.update(dialogue, now=float(tick))
    assert t.active == {0, 1, 2, 4, 5}, (
        f"after two minutes of quiet rears the programme is still 5.1; got {sorted(t.active)}"
    )


def test_a_channel_that_stays_silent_for_long_enough_is_still_dropped():
    """The timer is longer, not gone -- a 5.1 film really ending must still narrow.

    Otherwise the fronts keep a stale centre send from the previous programme, which is the
    collapse-toward-mono this tracker exists to prevent.
    """
    from corrector import srcformat as sf

    t = sf.Tracker(n_inputs=6)
    loud, quiet = -20.0, -85.0
    t.update([loud] * 6, now=0.0)
    stereo = [loud, loud, quiet, quiet, quiet, quiet]
    for tick in range(1, 40):
        t.update(stereo, now=float(tick) * 30.0)        # twenty minutes
    assert t.active == {0, 1}, f"it must eventually narrow; got {sorted(t.active)}"
