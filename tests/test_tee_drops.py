"""The drop instrument must not repeat the measurement errors B8 was made of.

`docs/agent-todo.md` B8 records four hand-rolled measurements of the same quantity and two wrong
answers extracted from them. Neither wrong answer came from the tee; both came from how the window
was taken. So the guards here are about the ARITHMETIC OF THE WINDOW, not about log formats:

* a rate divided by the span between the first and last reported line silently excludes every
  quiet minute, and the tee reports only when a counter moved;
* a window short enough to be one sample of a high-variance quantity must not be presented as a
  result -- 60 s once measured 0 on a configuration that five minutes then measured at 292/min;
* "no cause recorded" (a line predating the cause split) and "cause recorded as zero" are
  different answers, and folding the first into the second is how a fixed fault reads as absent.
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import teedrops                                       # noqa: E402

#: Real lines, copied from antinode.local on 2026-09-05. The cause-split format.
SPLIT = """\
2026-09-05T09:29:15+03:00 antinode antinode-tee[879949]: antinode-tee: hw:Loopback,0,1 dropped 74 frames (1.5 ms, consumer not ready: 0 absent 0 noslack 4 timeout 0 waiterr(last Success); capture backlog high-water 1059 of 1920, bail at 960)
2026-09-05T09:29:15+03:00 antinode antinode-tee[879949]: antinode-tee: hw:Loopback,0,3 dropped 99 frames (2.1 ms, consumer not ready: 0 absent 0 noslack 6 timeout 0 waiterr(last Success); capture backlog high-water 1059 of 1920, bail at 960)
2026-09-05T09:29:25+03:00 antinode antinode-tee[879949]: antinode-tee: hw:Loopback,0,1 dropped 26 frames (0.5 ms, consumer not ready: 0 absent 0 noslack 2 timeout 0 waiterr(last Success); capture backlog high-water 1059 of 1920, bail at 960)
"""

#: The older format, from before the cause split shipped.
UNSPLIT = """\
2026-09-05T00:00:02+03:00 antinode antinode-tee[697]: antinode-tee: hw:Loopback,0,1 dropped 84 frames (1.8 ms, consumer not ready)
2026-09-05T00:00:12+03:00 antinode antinode-tee[697]: antinode-tee: hw:Loopback,0,1 dropped 102 frames (2.1 ms, consumer not ready)
"""


def test_both_log_formats_parse():
    drops, _, _ = teedrops.parse(SPLIT + UNSPLIT)
    assert len(drops) == 5
    assert {d.out for d in drops} == {"hw:Loopback,0,1", "hw:Loopback,0,3"}
    assert sum(d.frames for d in drops) == 74 + 99 + 26 + 84 + 102


def test_a_rate_is_over_the_window_the_CALLER_measured():
    """Not over the span between the first and last line.

    The three SPLIT lines span 10 seconds. Dividing by that span reports a rate six times the
    truth for a window of a minute, and the error grows with how quiet the window was -- which is
    exactly backwards, since a quiet window is the one you are trying to detect.
    """
    s = teedrops.summarize(SPLIT, window_s=600.0)
    row = s.outputs["hw:Loopback,0,1"]
    assert row["frames"] == 100
    assert row["per_min"] == 10.0            # 100 frames over 10 minutes
    # The first-to-last span is 10 s; a rate computed from it would be 600/min.
    assert row["per_min"] < 20.0


def test_a_short_window_is_not_presented_as_a_result():
    short = teedrops.summarize(SPLIT, window_s=60.0)
    assert short.short is True
    assert "not a result" in teedrops.render(short)
    long = teedrops.summarize(SPLIT, window_s=teedrops.SHORT_WINDOW_S * 2)
    assert long.short is False
    assert "not a result" not in teedrops.render(long)


def test_no_cause_recorded_is_not_the_same_as_a_cause_of_zero():
    s = teedrops.summarize(UNSPLIT, window_s=600.0)
    row = s.outputs["hw:Loopback,0,1"]
    assert row["unsplit"] == 2
    assert row["causes"] == {}
    assert teedrops.dominant_cause(row) == ""
    assert "predate the cause split" in teedrops.render(s)


def test_the_dominant_cause_is_named_and_not_left_to_the_reader():
    s = teedrops.summarize(SPLIT, window_s=600.0)
    row = s.outputs["hw:Loopback,0,1"]
    assert row["causes"] == {"absent": 0, "noslack": 0, "timeout": 6, "waiterr": 0}
    assert teedrops.dominant_cause(row).startswith("timeout (100%)")


def test_a_captured_window_is_refused_without_its_span():
    """A rate without the window it came from is the trap, so the instrument may not guess one."""
    assert teedrops.main(["--file", os.devnull]) == 2


def test_the_capture_backlog_high_water_is_reported_against_its_bail_threshold():
    s = teedrops.summarize(SPLIT, window_s=600.0)
    assert s.highwater == (1059, 1920, 960)
    # 1059 is past the 960 bail threshold, and a reader must not have to do that subtraction.
    assert "at or past the bail threshold" in teedrops.render(s)


def test_the_journal_read_is_never_a_relative_window():
    """`--since "45 sec ago"` re-counts across overlapping trials; three consecutive trials once
    returned exactly 332 frames, which is what exposed it."""
    cmd = teedrops.journal_cmd("'2026-09-05 09:28:35'")
    assert "journalctl" in cmd and "--since" in cmd
    assert not any("ago" in part for part in cmd)
