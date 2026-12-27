"""Prove the WHOLE chain still works: source, tee, every engine, every card.

AGENTS.md section 4 says it in words -- *"Before changing the audio path, know how you will prove
the WHOLE chain still works, and run that proof before and after."* Words get done differently
every time, or not at all, and the failures they were meant to catch are all the same shape: every
component reports success and the system is broken between them. A subwoofer played an empty cable
for a whole session that way. A secondary engine ran with no Conv filters for another.

So this is that paragraph as a command. It reads `/agent/snapshot` -- one call, no ad-hoc ssh -- and
turns it into a list of judgements with a pass, a fail, or an honest "cannot tell".

**Why "cannot tell" is a verdict and not a failure.** Half the traps in this project are quiet
instruments read as evidence: `avail_max` is a high-water mark, a `snd_pcm_recover` with the silent
flag heals an xrun and tells nobody, and a meter reading -100 dBFS with nothing playing is correct
rather than broken. A checker that turned silence into FAIL would be wrong every time the user
paused the music, and a checker that turned it into PASS would report a dead system as healthy.
Both are worse than saying which one it cannot distinguish.

The judgement is separated from the fetching on purpose: `checks()` is a pure function of a
snapshot dict, so the interesting half is testable without a Pi, and a snapshot captured during a
fault can be re-judged later.
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: A bus level above this means programme material is present, so the output meters MUST move.
#: Below it, nothing can be concluded from a quiet output -- see the module docstring.
PROGRAMME_DBFS = -80.0

#: How far below full scale an output may sit and still count as "playing". Generous: this is
#: separating "signal" from "digital silence", not judging level.
OUTPUT_DBFS = -90.0

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "----"


@dataclass
class Check:
    """One judgement, with the reason attached. `state` is PASS, FAIL or UNKNOWN."""
    name: str
    state: str
    detail: str = ""

    def line(self) -> str:
        return f"[{self.state}] {self.name}" + (f" -- {self.detail}" if self.detail else "")


@dataclass
class Report:
    checks: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """UNKNOWN is not a failure. It is the absence of evidence, said out loud."""
        return not any(c.state == FAIL for c in self.checks)

    def lines(self) -> list:
        return [c.line() for c in self.checks]


def _manual_channels(snapshot) -> dict:
    """{device: {hardware channel}} for strips the routing marks `manual`.

    The mirror of `_corrected_channels`. `manual` means the strip's own crossover and PEQ apply and
    no correction FIR does -- a legitimate choice, and the only honest one for a speaker that has
    not been measured. It is reported so that "the chain is OK" cannot quietly mean "and two of
    your speakers are playing flat".
    """
    out: dict = {}
    for st in ((snapshot.get("routing") or {}).get("strips") or []):
        if str(st.get("source")) != "manual" or st.get("mute"):
            continue
        dev = str(st.get("device") or "")
        ch = st.get("device_channel")
        if dev and ch is not None:
            out.setdefault(dev, set()).add(int(ch))
    return out


def _corrected_channels(snapshot: dict) -> dict:
    """{device: {logical channels that should be corrected}} from the ROUTING, not the engine.

    The routing is the intent and the engine is the artefact; comparing the two is the whole point.
    Asking the engine what it corrects and then checking the engine corrects it proves nothing.
    """
    want: dict = {}
    for st in ((snapshot.get("routing") or {}).get("strips") or []):
        if st.get("source") != "corrected" or st.get("muted"):
            continue
        if st.get("role") not in ("main", "sub"):
            continue                                  # a tactile output is never corrected
        dev = st.get("device") or ""
        if dev:
            want.setdefault(dev, set()).add(int(st.get("device_channel", -1)))
    return want



def _outputs_expected_to_sound(snapshot: dict) -> set:
    """LOGICAL outputs that should be audible right now. Two corrections, both found live.

    **`playback_peak_by_out` is keyed by LOGICAL output; `want` is keyed by DEVICE CHANNEL.**
    Comparing them was meaningless, and on the reference appliance -- where the sub is logical 4 on
    hardware 3, and the rears are logical 2 and 3 on hardware 4 and 5 -- it reported the RIGHT REAR
    as a broken output because the SUB's hardware number happened to be in the set. The same
    logical-versus-hardware confusion that put a modal filter on a silent speaker earlier the same
    day; `HardwareConfig.remapped_for_device` owns that mapping precisely so this stops happening.

    **And a narrowed programme is not a fault.** A stereo album on a 5.1 routing plays as 2.1: the
    rears are deliberately unrouted by `for_active_inputs`, and the stored routing still lists them
    because the user's routing has to survive the film ending. Judging against the STORED routing
    therefore reports CHAIN BROKEN on a perfectly healthy system every time someone plays music --
    and an instrument that cries wolf during normal operation is one people stop reading.

    So the question asked here is the narrow one the engine can answer: does the RUNNING mixer
    actually feed this output? An output with an empty source list is silent on purpose.
    """
    routing = (snapshot.get("routing") or {}).get("strips") or []
    corrected, hw_of = set(), {}
    for st in routing:
        out = st.get("out")
        if out is None:
            continue
        hw_of[str(out)] = int(st.get("device_channel", out))
        if (st.get("source") == "corrected" and not st.get("muted")
                and st.get("role") in ("main", "sub")):
            corrected.add(str(out))

    fed = set()
    for eng in (snapshot.get("engines") or {}).values():
        for row in (eng.get("route") or []):
            if row.get("from"):
                fed.add(int(row.get("out", -1)))
    if not fed:                       # no mixer in the snapshot: judge on the routing alone
        return corrected
    return {o for o in corrected if hw_of.get(o, -1) in fed}

#: Above this, the programme is loud enough that a band-limited output producing NOTHING across a
#: whole window is a fault rather than a quiet passage. Well clear of `PROGRAMME_DBFS`, which only
#: asks whether anything is playing at all.
LOUD_DBFS = -50.0
#: How many snapshots the command takes, and how far apart. Sized from the measured burstiness of
#: film bass rather than chosen: the reference appliance's healthy subwoofer crossed the output
#: threshold within about ten seconds.
SAMPLES = 6
SAMPLE_GAP_S = 2.0


def _feeding_inputs(snapshot: dict) -> dict:
    """{logical output: {input indices the running mixer sends it}}.

    From the RUNNING mixer, so it follows a narrowed programme and a matrix routing alike. Keyed
    by LOGICAL output to match `playback_peak_by_out`, which is why `device_channel` is inverted
    here -- the mixer speaks in device channels and mixing the two up has already reported the
    wrong speaker as broken once.
    """
    strips = (snapshot.get("routing") or {}).get("strips") or []
    logical_of = {int(st.get("device_channel", st.get("out", -1))): str(st.get("out"))
                  for st in strips if st.get("out") is not None}
    fed: dict = {}
    for eng in (snapshot.get("engines") or {}).values():
        for row in (eng.get("route") or []):
            hw = int(row.get("out", -1))
            key = logical_of.get(hw, str(hw))
            # A send is [channel, gain] or [channel, gain, inverted].
            fed.setdefault(key, set()).update(int(x[0]) for x in (row.get("from") or []))
    return fed


def _loudest_input(snap: dict) -> float:
    lv = ((snap.get("live") or {}).get("levels") or {}).get("capture_rms") or []
    vals = [x for x in lv if isinstance(x, (int, float))]
    return max(vals) if vals else -1000.0


def _profile_check(snapshot: dict, later=None) -> Check:
    """Is the engine running the profile the rules choose?

    Two rules substitute for the owner's selection -- the optical input's low-latency design and
    mode.json's `width_profiles` -- and on 2026-09-27 they undid each other: the engine ran '7.1'
    for fifteen minutes of stereo music while the rules chose '7.1 FIR for 2.1', every other check
    here passed, and the log said the FIR had been engaged. A config that is correct for the WRONG
    correction is still correct, so nothing else in this module could see it.

    A disagreement can be real for one arbiter tick while a change is being applied, so a later
    sample that agrees wins: a fault is a disagreement that is still there when we look again.
    """
    tail = ([] if later is None else
            list(later) if isinstance(later, (list, tuple)) else [later])
    last = (tail[-1] if tail else snapshot).get("playing") or {}
    run, want = last.get("running_profile"), last.get("wanted_profile")
    name = "the engine runs the profile the rules choose"
    if not run or not want:
        return Check(name, UNKNOWN, "the appliance does not report running and wanted profiles")
    if run == want:
        why = last.get("running_why") or ""
        return Check(name, PASS, f"{run!r}" + (f" ({why})" if why else ""))
    prog = (snapshot.get("programme") or {}).get("name") or "?"
    return Check(name, FAIL, f"running {run!r}, but for programme {prog} the rules choose {want!r}")


def checks(snapshot: dict, later=None) -> Report:
    """Judge a `/agent/snapshot` payload. Pure: no I/O, no clock, no appliance.

    `later` is any number of further samples -- one dict, or a list of them. More than one because
    of the subwoofer: see the output check at the end.
    """
    out: list = []
    engines = snapshot.get("engines") or {}
    if not isinstance(engines, dict) or "error" in engines:
        out.append(Check("engines reachable", FAIL,
                         str(engines.get("error") if isinstance(engines, dict) else engines)))
        return Report(out)
    if not engines:
        out.append(Check("engines reachable", FAIL, "the group reports no engines at all"))
        return Report(out)

    # -- the plan: where the machine differs from the path it is supposed to be running ----------
    plan = snapshot.get("plan") or {}
    if "error" in plan:
        out.append(Check("signal path checked", UNKNOWN, str(plan["error"])))
    else:
        problems = list(plan.get("problems") or [])
        out.append(Check("signal path agrees with the plan",
                         FAIL if problems else PASS, "; ".join(problems)))

    out.append(_profile_check(snapshot, later))

    # -- per engine ------------------------------------------------------------------------------
    want = _corrected_channels(snapshot)
    for dev in sorted(engines):
        eng = engines[dev] or {}
        running = eng.get("running")
        out.append(Check(f"{dev}: engine running",
                         PASS if running is True else FAIL, "" if running is True else str(running)))
        # Is anything WRITING the cable this engine reads? Structural, so unlike every level check
        # below it is decidable while the appliance is IDLE -- the tee copies its fan-outs
        # continuously, silence included, so a fan-out with no writer is a fault at any hour.
        #
        # Added 2026-09-06, after an hour of silence that every other check here called healthy:
        # the engine was RUNNING, its config valid, its filters loaded, the tee up and reporting
        # matched cable clocks -- while `tee.env` was pinned to 2 channels against the engine's 8,
        # so `antinode-tee` failed to open that fan-out about twice a second and the engine read a
        # cable nobody wrote. Nothing on either side is shaped to notice that; this is.
        cap = eng.get("capture") or {}
        fed = cap.get("fed")
        if fed is not None:
            # Reported on PASS as well as FAIL. A detector that is silent when healthy cannot be
            # distinguished from one that did not run -- and this is a check whose whole value is
            # being trusted on the day the room goes quiet.
            out.append(Check(
                f"{dev}: something is writing the cable it captures",
                PASS if fed else FAIL,
                f"{cap.get('device')} at {cap.get('channels')}ch/{cap.get('rate')}" if fed else
                f"nothing is writing {cap.get('device')}, which this engine reads at "
                f"{cap.get('channels')}ch/{cap.get('rate')}. Check that antinode-tee can open it: "
                f"a tee pinned to different parameters fails on this cable alone and says so only "
                f"in its own log ('Channels count ... not available for PLAYBACK')."))
        if eng.get("config_error"):
            out.append(Check(f"{dev}: config readable", FAIL, str(eng["config_error"])))
            continue
        out.append(Check(f"{dev}: config would be accepted",
                         FAIL if eng.get("problems") else PASS,
                         "; ".join(eng.get("problems") or [])))

        # The one that has shipped three times, and is silent every time.
        got = {int(c) for c in (eng.get("conv_channels") or [])}
        expect = want.get(dev, set())
        missing = sorted(expect - got)
        out.append(Check(
            f"{dev}: every corrected speaker has its correction",
            FAIL if missing else PASS,
            f"channel(s) {', '.join(str(c) for c in missing)} are playing UNCORRECTED"
            if missing else f"{len(got)} channel(s)"))

        # A strip set to `manual` is not a fault -- it is a deliberate "this speaker has its
        # crossover and no room correction", which is the honest state of one that has never been
        # measured. But it must be SAID. The check above only counts the channels that promised a
        # correction, so a speaker moved to `manual` disappears from this report entirely and the
        # chain reads clean while part of the room plays flat.
        #
        # Added 2026-09-06, when a side-surround pair was added and the appliance rightly refused
        # to start until they were marked `manual` -- after which nothing mentioned them again.
        # `----` rather than PASS or FAIL: it is a state to know about, not a verdict.
        manual = _manual_channels(snapshot).get(dev, set())
        if manual:
            out.append(Check(
                f"{dev}: uncorrected speakers",
                UNKNOWN,
                f"channel(s) {', '.join(str(c) for c in sorted(manual))} play their crossover "
                f"only -- no room correction. Measure them, or say why not."))

    # -- levels, which can only be judged when there is programme to judge them against ----------
    live = snapshot.get("live") or {}
    levels = live.get("levels") or {}
    cap = [x for x in (levels.get("capture_rms") or []) if isinstance(x, (int, float))]
    heard = max(cap) if cap else None
    if heard is None:
        out.append(Check("programme present", UNKNOWN, "no capture levels in the snapshot"))
        return Report(out)
    if heard < PROGRAMME_DBFS:
        out.append(Check("programme present", UNKNOWN,
                         f"nothing is playing (loudest input {heard:.0f} dBFS) -- a quiet output "
                         f"proves nothing, so the output checks are not attempted"))
        return Report(out)

    out.append(Check("programme present", PASS, f"loudest input {heard:.0f} dBFS"))
    peaks = levels.get("playback_peak_by_out") or {}
    if not peaks:
        out.append(Check("sound is leaving the box", UNKNOWN, "no per-output peaks reported"))
        return Report(out)
    # Silent in BOTH samples, when a second one was taken.
    #
    # A subwoofer is band-limited, and `AGENTS.md` already says a band-limited output is never
    # judged by a full-range measure -- `test_align.py` and `test_gain_conservation.py` both guard
    # that in the design path, and this was the one place that did not. Watched live on
    # 2026-08-30 with music playing: mains at -44 dBFS while the sub swung between -105 and -69 as
    # bass came and went. Against a flat -90 that reads as a dead subwoofer, so the tool said
    # CHAIN BROKEN during ordinary listening -- and **an instrument that fails during normal
    # operation stops being read**, which is the same reason the narrowed-programme false positive
    # was worth fixing.
    #
    # Two samples rather than a looser threshold, because loosening it would let a genuinely dead
    # sub through. A passage with no bass cannot be silent a second later; an unplugged speaker is.
    silent = sorted(ch for ch, db in peaks.items()
                    if isinstance(db, (int, float)) and db < OUTPUT_DBFS)
    #: Every sample, so "silent" means silent in ALL of them rather than in the one that happened
    #: to be taken. A dict is accepted as well as a list because that is what this took before.
    tail = ([] if later is None else
            list(later) if isinstance(later, (list, tuple)) else [later])
    for nxt in tail:
        then = ((nxt.get("live") or {}).get("levels") or {}).get("playback_peak_by_out") or {}
        if then:
            silent = [c for c in silent
                      if isinstance(then.get(c), (int, float)) and then[c] < OUTPUT_DBFS]
    driven = _outputs_expected_to_sound(snapshot)
    silent_and_driven = [c for c in silent if c in driven] if driven else silent

    # A SUBWOOFER cannot be judged by a broadband peak, and this is where that finally bit. Its
    # passband is a small fraction of the programme's bandwidth, so its peak sits far below a
    # full-range channel's at all times -- measured on the reference appliance, -81 to -96 dBFS
    # against mains at -57, on a subwoofer proven healthy in the same session (a -30 dBFS burst in
    # its own 30-70 Hz band came out at -45, only 7 dB more loss than a main at 500-2000 Hz).
    #
    # AGENTS.md has said a band-limited output is never judged by a full-range measure since long
    # before this; `gui_plots._compute_fr` learned it, `pinknoise.trims_to_match` learned it the
    # hard way by driving a subwoofer to -35 dB, and this check had a two-sample mitigation that
    # was simply too short. Film bass is BURSTY: the window here was 1 second, and the appliance's
    # sub crossed the threshold within about ten.
    #
    # So the window is longer, and the answer is honest at the end of it. If the programme was
    # loud throughout and a band-limited output produced nothing at all, that is a real fault --
    # a loud film with a dead subwoofer for ten seconds is not a quiet passage. If the programme
    # itself was quiet, the question cannot be decided, and `----` is what this file means by
    # that. Loosening the threshold instead would have let a genuinely dead sub through, which is
    # the one thing this check exists to catch.
    # Judged against the INPUTS THAT FEED IT, which is the only content-independent question
    # available: is this output silent while something loud is being sent to it?
    #
    # A fixed output threshold cannot work, because the programme's own level moves over 60 dB and
    # every output moves with it. Two false positives came out of pretending otherwise, both on a
    # provably healthy system:
    #
    #  * the SUBWOOFER, because its passband is a fraction of the programme's bandwidth, so its
    #    broadband peak sits far below a full-range channel's at all times -- measured at -81 to
    #    -96 dBFS against mains at -57, while a -30 dBFS burst in its own 30-70 Hz band came out
    #    at -45, only 7 dB more loss than a main. AGENTS.md has said a band-limited output is
    #    never judged by a full-range measure since long before this.
    #  * all four SURROUNDS during a dialogue scene, where the surround inputs sat at -70 dBFS and
    #    the outputs followed them down. Nothing was wrong; there was simply nothing to play.
    #
    # An output whose inputs are loud and which produces nothing is a fault at any content. An
    # output whose inputs are quiet cannot be judged, and `----` is what this file means by that.
    # Loosening the threshold instead would have let a genuinely dead speaker through, which is
    # the one thing this check exists to catch.
    feeds = _feeding_inputs(snapshot)
    caps = [((s.get("live") or {}).get("levels") or {}).get("capture_rms") or []
            for s in [snapshot] + tail]
    def _fed_loudly(ch: str) -> bool:
        src = feeds.get(ch)
        if not src:                      # no mixer detail: fall back to the whole programme
            return max((_loudest_input(s) for s in [snapshot] + tail), default=-1000.0) > LOUD_DBFS
        best = -1000.0
        for lv in caps:
            for i in src:
                if 0 <= i < len(lv) and isinstance(lv[i], (int, float)):
                    best = max(best, float(lv[i]))
        return best > LOUD_DBFS
    failing = [c for c in silent_and_driven if _fed_loudly(c)]
    undecided = [c for c in silent_and_driven if c not in failing]
    out.append(Check("every driven output is making sound",
                     FAIL if failing else PASS,
                     f"output(s) {', '.join(failing)} are silent while programme plays"
                     if failing else f"{len(peaks) - len(silent)} output(s) active"))
    if undecided:
        out.append(Check(
            "outputs with nothing to play", UNKNOWN,
            f"output(s) {', '.join(undecided)} produced nothing over {len(tail) + 1} sample(s), "
            f"and nothing above {LOUD_DBFS:.0f} dBFS was sent to them -- a passage that gives an "
            f"output no signal cannot tell a working speaker from a dead one"))
    return Report(out)


def fetch(host: str, timeout: float = 15.0) -> dict:
    """The snapshot from `host`. Raises with a readable message rather than a stack trace."""
    import json
    import urllib.error
    import urllib.request

    if "://" not in host:
        host = "http://" + host
    if ":" not in host.split("//", 1)[1]:
        host += ":8080"
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/agent/snapshot", timeout=timeout) as r:
            return json.load(r)
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
        raise SystemExit(f"could not reach {host}/agent/snapshot: {e}")


def main(argv=None) -> int:
    import sys
    import time

    argv = list(sys.argv[1:] if argv is None else argv)
    host = argv[0] if argv else "antinode.local"
    # SEVERAL snapshots over about ten seconds, because film bass is bursty and a subwoofer
    # cannot be judged in one. Measured on the reference appliance: a healthy sub sat between -81
    # and -96 dBFS against a -90 threshold, crossing it within roughly ten seconds -- so the old
    # pair one second apart decided the question on two correlated samples and called a working
    # subwoofer dead. Each fetch after the first is best-effort: fewer samples is a weaker answer,
    # not an error, and an appliance that answers once and not again is a different fault with its
    # own message.
    #
    # This makes the tool take ten seconds instead of one. It is run before and after an audio
    # change to prove a chain, not in a loop, and a wrong answer in one second is worth less than
    # a right one in ten.
    first = fetch(host)
    later = []
    for _ in range(SAMPLES - 1):
        try:
            time.sleep(SAMPLE_GAP_S)
            later.append(fetch(host))
        except Exception:
            break
    report = checks(first, later)
    for line in report.lines():
        print(line)
    print("\nCHAIN OK" if report.ok else "\nCHAIN BROKEN")
    return 0 if report.ok else 1
