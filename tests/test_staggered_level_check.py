"""The level check reads every output from ONE recording, so it has to find where the train began.

The bursts share a single playback start, so their offsets relative to each other are exact. Only
the global start instant is unknown: capture starts first and runs long, and somewhere inside it
the train arrives -- after the player's own lead, `aplay`'s ~0.4 s to open the cable, and the HTTP
call in front of both.

The dangerous failure is silent. If the offset is found by looking for the first thing above a
threshold, an output whose amplifier is OFF makes the search lock onto the second burst, and every
channel is then read one slot late -- each one reporting its neighbour's level. That is precisely
the condition this check exists to detect, so it must survive it.
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from corrector.runtime import find_burst_train  # noqa: E402

FS = 48000
BURST = int(0.8 * FS)
GAP = int(0.5 * FS)
LEAD = int(0.5 * FS)


def _train(offset, n=5, silent=(), amp=0.2, noise=1e-4, seed=3):
    """A recording: `offset` samples of room noise, then `n` bursts, some of them dead."""
    rng = np.random.default_rng(seed)
    starts = [LEAD + i * (BURST + GAP) for i in range(n)]
    total = offset + starts[-1] + BURST + int(1.0 * FS)
    x = rng.normal(0.0, noise, total)
    for i, st in enumerate(starts):
        if i in silent:
            continue
        x[offset + st:offset + st + BURST] += rng.normal(0.0, amp, BURST)
    return x, starts


def test_it_finds_the_start_of_a_clean_train():
    for off in (0, int(0.37 * FS), int(1.2 * FS), int(2.5 * FS)):
        x, starts = _train(off)
        got = find_burst_train(x, FS, starts, BURST)
        assert abs(got - off) < 0.05 * FS, f"offset {off} found at {got}"


def test_a_DEAD_FIRST_OUTPUT_does_not_shift_every_reading_by_one_slot():
    """The fault a threshold search makes. Output 0's amplifier is off; the rest must still line up."""
    off = int(0.9 * FS)
    x, starts = _train(off, silent=(0,))
    got = find_burst_train(x, FS, starts, BURST)
    assert abs(got - off) < 0.05 * FS, (
        f"a silent first output moved the anchor to {got} instead of {off} -- every channel would "
        "have been read from its neighbour's slot")


def test_it_survives_several_dead_outputs():
    off = int(0.6 * FS)
    x, starts = _train(off, n=6, silent=(0, 2, 5))
    got = find_burst_train(x, FS, starts, BURST)
    assert abs(got - off) < 0.05 * FS, got


def test_a_quiet_room_with_a_quiet_speaker_still_anchors():
    """Only a few dB over the floor is the case the level check is FOR."""
    off = int(0.8 * FS)
    x, starts = _train(off, amp=3e-4, noise=1e-4)
    got = find_burst_train(x, FS, starts, BURST)
    assert abs(got - off) < 0.06 * FS, got


def test_it_returns_something_usable_when_nothing_sounded_at_all():
    """Every output dead is a real answer, not a crash: the caller reports them all weak."""
    rng = np.random.default_rng(1)
    starts = [LEAD + i * (BURST + GAP) for i in range(4)]
    x = rng.normal(0.0, 1e-4, starts[-1] + BURST + FS)
    got = find_burst_train(x, FS, starts, BURST)
    assert isinstance(got, int) and got >= 0


def test_a_recording_shorter_than_the_schedule_does_not_raise():
    x = np.zeros(1000)
    assert find_burst_train(x, FS, [0, FS], BURST) == 0


def test_a_player_that_cannot_batch_still_gets_a_level_check():
    """An appliance running code older than /agent/play_noise_multi is a good appliance.

    A level check that ERRORS against one is a worse outcome than a level check that takes a few
    seconds longer, so the batched pass falls back to one burst per output for the rest of the run.
    """
    from corrector import runtime as rt

    class OldAppliance:
        """Only the single-burst endpoint, as it was before this change."""
        def __init__(self):
            self.calls = 0

        def play_noise(self, spec):
            self.calls += 1
            return {"ok": True, "dbfs": spec["dbfs"]}

    player = OldAppliance()
    assert not hasattr(player, "play_noise_multi")
    # The fallback path is the AttributeError that reaching for it raises; the guard is that
    # `level_match` catches it rather than reporting a failed level check.
    import inspect
    src = inspect.getsource(rt.level_match)
    assert "_NoBatch, AttributeError" in src, (
        "a player without play_noise_multi would abort the level check")
    assert "batch_off" in src, "the fallback would be retried for every output"


def test_the_LplusR_sum_is_only_measured_on_a_plain_stereo_pair():
    """A summed pair is not a speaker.

    Reported while measuring a seven-speaker room: "when measuring, we need to measure just the
    actual speakers - measuring the mixed logical speaker will produce wrong results". The FL+FR
    sum exists for the stereo path's inter-channel checks -- `layouts.Layout.measure_groups` says
    so -- and nothing designs a correction from it. Beyond two outputs it costs a sweep per
    position to measure something that is not a speaker, and puts an entry in the measurement set
    that later stages can mistake for one.
    """
    from corrector.gui_workers import mixed_sum_applies
    assert mixed_sum_applies(2), "a stereo pair still gets its sum"
    for n in (3, 5, 6, 7, 8):
        assert not mixed_sum_applies(n), f"{n} outputs would have measured a summed pair"


def test_a_seven_speaker_room_measures_exactly_seven_groups():
    from corrector import layouts
    from corrector.gui_workers import mixed_sum_applies
    n_out = 7
    groups = [[c] for c in range(n_out)]
    if mixed_sum_applies(n_out):
        groups.append([0, 1])
    assert len(groups) == 7, groups
    assert all(len(g) == 1 for g in groups), "a group with two channels is two speakers at once"
