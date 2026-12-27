"""The appliance service's mutable state, as ONE object with ONE owner.

These fifteen values used to be module-level names in `remote.py`, each rebound from inside a
function with a `global` statement. That works exactly as long as `remote.py` stays one file --
and `remote.py` is 2800 lines, which is the reason a split keeps being proposed and the reason it
kept being refused.

**Why a module global cannot survive a split.** `from .other import VOLUME_DB` binds a *copy* of
the name. Rebinding it in one module leaves every other module holding the old value, and nothing
raises: the appliance keeps playing with a stale master level, a stale format tracker, a stale
tap-client count. That is this project's signature failure -- a value with two owners that silently
diverge -- and splitting these across module boundaries would have manufactured fifteen fresh
instances of it in the service that runs the user's stereo. An object imported by name is shared by
REFERENCE, so `STATE.volume_db` is the same slot from every module that can see `STATE`.

**`slots=True` is not tidiness.** Without it `STATE.volume_bd = -20` succeeds silently and creates
a sixteenth piece of state that one writer updates and no reader ever sees -- the same bug in
miniature, reintroduced by a typo. With it, that line raises where it is written.

**What does NOT belong here.** Anything the appliance persists (the routing, the engaged profile,
the master level on disk) has a store and this is a cache of it, not its home; and anything a card
or the engine owns is read back rather than mirrored. The one field that looks like an exception,
`volume_db`, is the in-memory copy of `volume.json` -- `remote._load_volume()` fills it at import
and `_save_volume` writes it back, debounced, because the SD card charges ~37 ms of device time
per write.
"""
from __future__ import annotations

from dataclasses import dataclass, field


#: The playback watchdog's retry schedule for an engine that will not start, in seconds: the first
#: retry after `RESUME_BASE_S`, doubling to `RESUME_CAP_S`. A repeat of a failure is logged at most
#: once per `RESUME_LOG_WINDOW_S`, with the count it stands for.
RESUME_BASE_S, RESUME_CAP_S, RESUME_LOG_WINDOW_S = 5.0, 600.0, 3600.0


@dataclass(slots=True)
class ResumeBackoff:
    """What the playback watchdog remembers about its own failed resumes. Seconds, monotonic.

    Found on the owner's Mac on 2026-09-27: a service orphaned for a week had written 194,779
    copies of one line -- `watchdog: engine was down -> Playback error: Failed to find matching
    physical playback format.` -- into a 29 MB log, and every one was a CamillaDSP spawn that opened
    a CoreAudio input, so macOS showed the microphone in use all week. The watchdog retried every
    5 s and remembered nothing between attempts. On the Pi the same loop is SD-card wear.

    **The delay grows with consecutive failures whatever their text.** An error carrying a pid or a
    device index changes every time, and resetting on a new text would let it defeat the backoff
    completely. The text decides only the LOG: a new one is printed at once, a repeat waits for the
    hourly summary. So lines are bounded by attempts and attempts by the schedule.

    **It never gives up.** The fault may clear -- a DAC plugged back in, a tee that starts writing --
    and one attempt per `RESUME_CAP_S` costs nothing. An episode ends when the engine is found
    running or playback is no longer wanted (`clear`).
    """

    attempts: int = 0            # lifetime, monotonic
    failures: int = 0            # lifetime, monotonic
    consecutive: int = 0         # failures in the current episode
    last_error: str = ""
    first_at: float = 0.0        # when the current episode's first failure happened
    next_at: float = 0.0         # no attempt before this
    logged_at: float = 0.0       # when a line last went out for this episode
    unlogged: int = 0            # repeats since that line

    def due(self, now: float) -> bool:
        return now >= self.next_at

    def record(self, now: float, error: str) -> str:
        """Note one attempt's outcome. Returns the line to log for it, or ""."""
        self.attempts += 1
        if not error:
            return self.clear(now)
        self.failures += 1
        self.consecutive += 1
        if self.consecutive == 1:
            self.first_at = now
        delay = min(RESUME_BASE_S * 2 ** (self.consecutive - 1), RESUME_CAP_S)
        self.next_at = now + delay
        new = self.consecutive == 1 or error != self.last_error
        self.last_error = error
        if new or now - self.logged_at >= RESUME_LOG_WINDOW_S:
            n, self.unlogged, self.logged_at = self.unlogged + 1, 0, now
            if new:
                return (f"engine was down -> {error} "
                        f"(attempt {self.consecutive}; next try in {delay:.0f} s)")
            return (f"engine still down -> {error} ({n} attempts since the last line, "
                    f"{self.consecutive} over {now - self.first_at:.0f} s; next try in "
                    f"{delay:.0f} s)")
        self.unlogged += 1
        return ""

    def clear(self, now: float) -> str:
        """End the episode: the engine is up, or nobody wants it. The line to log, or ""."""
        n, since = self.consecutive, now - self.first_at
        self.consecutive, self.unlogged, self.next_at, self.logged_at = 0, 0, 0.0, 0.0
        return f"engine resumed after {n} failed attempts over {since:.0f} s" if n else ""

    def view(self, now: float) -> dict:
        """For `/agent/engine` and `/agent/snapshot`, which both render THIS, not their own copy."""
        return {"attempts": self.attempts, "failures": self.failures,
                "consecutive": self.consecutive, "last_error": self.last_error,
                "backing_off": self.consecutive > 0,
                "failing_for_s": round(now - self.first_at, 1) if self.consecutive else 0.0,
                "next_try_s": round(max(0.0, self.next_at - now), 1) if self.consecutive else 0.0}


@dataclass(slots=True)
class ServiceState:
    """One instance of this exists: `STATE`, below. Constructing a second is a bug.

    The field comments are the ones that were attached to the module globals; they are the reason
    each value is not a constant, and every one of them records a fault that has actually happened.
    """

    #: Program source for playback. NOT a constant: this used to be hardcoded to "BlackHole 2ch",
    #: which exists only on macOS, so /api/play and /api/passthrough both failed on the very
    #: machine this server is meant for -- a headless Pi. The platform default is a guess too, so
    #: `remote --capture` overrides it, and for the analog-input case it wants to be the ADC
    #: (something like "hw:1,0") rather than any loopback at all. Filled in at import by
    #: `remote.py`, which is where the platform default lives.
    capture: str = ""

    #: Where the live tap reads, when it must differ from the engine's capture. With the loopback
    #: tee (linux/antinode-tee) the engine reads one fanout subdevice and the tap reads ANOTHER, so
    #: neither shares a ring with the other. Empty means "same as capture" (the desktop case, where
    #: a virtual device takes multiple readers and no tee is involved).
    tap_capture: str = ""

    #: Preferred output, when a request does not name one. Without it the server picks whatever
    #: device enumerates first, which on a Pi is as likely to be HDMI as the DAC.
    playback: str = ""

    #: Port we are serving on, reported in `hello` so a probe reply can name it.
    port: int = 8080

    #: In-flight measurement jobs on this host live in `remote._JOBS`; this is the one
    #: `LocalRuntime` that owns them. One for the whole server so job ids stay valid between
    #: requests -- each HTTP request is a new handler instance, so per-request state would lose the
    #: job the moment the client polled it.
    rt: object | None = None

    #: Whether the appliance SHOULD be playing. True by default (an appliance plays continuously);
    #: set False only by an explicit /api/stop, back True by any play/start/reset. The watchdog
    #: resumes the engine whenever this is True but the engine is not running -- recovering a
    #: failed or exited engine that the process staying alive hides from systemd's Restart=always.
    want_playback: bool = True

    #: The watchdog's memory of its own failed resumes, so an engine that cannot start costs an
    #: attempt every ten minutes rather than every five seconds. See `ResumeBackoff`.
    resume: ResumeBackoff = field(default_factory=ResumeBackoff)

    #: Whether anyone CHOSE `capture` -- `remote --capture` -- rather than it being the platform's
    #: guess. A desktop's service is spawned with no `--capture`, and on 2026-09-27 that guess is
    #: what a week of unattended resumes kept opening on the owner's Mac. See `remote._boot_resume`.
    capture_chosen: bool = False

    #: The persisted master volume, restored after every (re)start -- CamillaDSP resets its fader
    #: to 0 dB on a fresh spawn, so without this a restart jumped to full and a hot-swap kept a
    #: stale level. Filled in at import by `remote.py` so the very first resume already carries it.
    volume_db: float = 0.0

    #: Where mute came FROM, so unmute returns there rather than to a fixed guess.
    pre_mute_db: float = -20.0

    #: The persisted makeup gain, the other half of the level this appliance plays at -- `export`
    #: builds the volume filter at `volume_db + makeup_db`. It used to be a desktop slider that
    #: travelled with every `/api/start`, so a Pi-only resume played the same profile quieter.
    #: Filled in at import by `remote.py` from the same file as `volume_db`.
    makeup_db: float = 0.0

    #: The `SpectrumMonitor` on the tap device, started on the first client, and how many clients
    #: are holding it. Reference-counted rather than started per client because ALSA will not hand
    #: the same hardware to a second process.
    tap: object | None = None
    tap_clients: int = 0

    #: The volume knob's worker, once started. It owns APPLYING the level and PERSISTING it, so
    #: neither happens on the evdev reader thread -- a synchronous file write per detent blocked
    #: the reader and made the knob feel laggy.
    knob: object | None = None

    #: `busmeter.BusMeter` reading a spare tee fan-out, or None.
    bus: object | None = None

    #: The Home Assistant MQTT bridge, once started, or None. Held here rather than in a module
    #: global for the reason this whole object exists -- and `/agent/*` reads its `error` to say
    #: why the appliance is not in Home Assistant, which is the question anyone will actually ask.
    ha: object | None = None

    #: The capture device direct mode last handed the engine, or "" before the first start.
    #:
    #: Direct mode changes which DEVICE CamillaDSP opens, and a device change cannot be a config
    #: hot-swap the way a mixer change can -- the engine has to reopen it. So something has to
    #: notice that the optical input has gained or lost the bus, and that requires remembering what
    #: the engine was last told. `_overlay_current_routing` is the single place the decision is
    #: made and every start path goes through it, so it is also the single place this is written.
    #:
    #: A failed start leaves this claiming a device the engine is not on. That is deliberate and
    #: self-healing rather than tracked: the watchdog resumes playback whenever `want_playback` is
    #: true and the engine is not running, that resume goes back through the same overlay, and the
    #: value is recomputed from the live source. Tracking success separately would be a second
    #: owner for the same fact.
    direct_capture: str = ""

    #: The correction the owner CHOSE, and the one the engine is actually playing. They differ
    #: only while direct mode substitutes the low-latency design for the optical input.
    #:
    #: Two fields rather than one because the substitution must never be mistaken for a choice:
    #: `engaged.json` keeps the owner's selection, `direct_profile_base` mirrors it, and
    #: `direct_profile` is what is loaded right now. Collapsing them would make a television
    #: playing look exactly like the owner having picked the fast correction, and the next thing
    #: to write `engaged.json` would make that permanent.
    direct_profile_base: str = ""
    direct_profile: str = ""

    #: `srcformat.Tracker`, once playback with a routing is up.
    format: object | None = None
    #: The input set the engines are ACTUALLY routed for, or None if unknown.
    format_active: object | None = None
    #: When that was last successfully applied (monotonic).
    format_at: float = 0.0
    #: The programme label (`srcformat.describe`) the format follower last computed, so every path
    #: that engages a profile asks `direct.wanted_profile` the same question. "" until classified.
    programme_label: str = ""
    #: Engine starts through `_play`, since the service started. A counter, not a state: two rules
    #: fighting over the profile show as this climbing while nothing is being chosen, which the
    #: profile itself cannot show -- it only ever reads as whichever rule won last.
    profile_plays: int = 0
    #: The profile `_play` last ENGAGED, whichever rule asked for it -- the owner's pick, the width
    #: rule's substitute, the optical input's low-latency profile. `engaged.json` is what the owner
    #: SELECTED and is right to keep; this is what the engine is RUNNING, and the remote showed the
    #: first as though it were the second. Written in one place: `_play`'s success return.
    running_profile: str = ""
    #: The layout the SOURCE last declared, which the tracker was seeded from. A CEILING, not an
    #: answer: the bitstream says how wide the container is, the levels say what is in it, and a
    #: television wrapping stereo music in a 5.1 AC-3 stream means both at once.
    format_declared: object | None = None

    def forget_format(self) -> None:
        """Forget what the engines are routed for. Call wherever playback is (re)started.

        Not "reset the tracker": the POLICY (which channels the programme uses) is still valid
        across an engine restart -- what is no longer true is the belief about what the engine is
        doing.

        It lives here, on the state it resets, rather than as a function in `remote.py`. That is
        not tidiness either: as a free function it was called by the playback paths and defined
        beside the source-format tracker, which made those two modules mutually dependent and was
        the last cycle standing in the way of splitting them (docs/agent-todo.md D4).
        """
        self.format_active = None


#: The one instance. Import THIS, never the class: two `ServiceState()` objects are the divergence
#: this module exists to prevent, wearing a type annotation.
STATE = ServiceState()
