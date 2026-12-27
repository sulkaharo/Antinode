"""The GUI's core: the shared UI state (U), the engine handle (CAM), the runtime selectors
(RT / HW_RT / REC), the split/mic-host logic, and the _bg background dispatcher.

Extracted from gui_imgui so the tab modules can import U/RT/_bg without pulling in the whole
GUI (and without a circular import). Nothing here depends back on gui_imgui -- only on runtime,
service and camilla (imported lazily inside the functions that use them). Everything is
re-exported from gui_imgui, so the ~1000 call sites and the tests are unaffected. Guarded by
test_gui_core.
"""
from __future__ import annotations

from . import display_constants as _dc

import os
import threading
import time

from .camilla import Camilla


class UI:
    def __init__(self) -> None:
        self.devices: list[dict] = []
        self.out_names: list[str] = []
        self.in_names: list[str] = []
        self.out_map: list[int] = []
        self.in_map: list[int] = []
        self.out_sel = 0
        self.in_sel = 0
        self.pcap_sel = 0
        self.pout_sel = 0
        self.n_channels = 2
        self.layout = "2.0"            # speaker setup key from layouts.LAYOUTS, or "custom"
        #: True once the USER picked the layout from the combo, as opposed to it being the
        #: default or inferred from a loaded config. A picked layout OWNS the channel count and a
        #: wide card must not overwrite it; an inferred one is only a description of what is
        #: there, so autodetect is still free to size the routing from the device.
        self.layout_chosen = False
        #: Match the channels with pink noise before sweeping. On by default: the failure it
        #: prevents (a sweep at full level out of an amplifier 8 dB hotter than its neighbours)
        #: is unpleasant and costs SNR on every other channel, and the check is quiet and short.
        self.level_match = True
        self.cal_path = ""            # UMIK-1 calibration .txt (mic response removed)
        #: Why the chosen calibration is unusable, shown under the field. Empty when it is fine.
        self.cal_note = ""
        self.remote_host = ""        # host:port of a measurement agent (headless Pi)
        #: Which machine has the CALIBRATION MIC. False = this computer (the common case once
        #: a Pi is wired to the system); True = the playback host itself. The speakers are
        #: always on the playback host, so this is the only degree of freedom worth exposing.
        self.mic_on_player = False
        self.host_info = None          # last hello() from the engine host, for the Remote tab
        self.sync_step = 0             # 0 idle, 1 wiring shown, 2 measuring, 3 result
        self.sync_msg = ""
        self.sync_result = None        # {delays_ms, reference, spread_ms, order}
        self.sync_channels: list = []  # output channels being aligned
        self.sync_step_name = ""       # which run_alignment step is running ("levels"/"sweep"/...)
        self.sync_progress = ""        # a line of detail for the current step
        self.sync_record = None        # the whole alignment record (levels, solve, verify, message)
        self.alignment = None          # the PERSISTED alignment, for "last aligned N days ago"
        self.hosts_found = []        # discovery results: [{address, hostname, version, ...}]
        self.hosts_msg = ""          # what the last search found, or why it found nothing
        # What is TYPED in the address field, before it is committed. None = show the committed
        # host. Editing has to be separable from choosing, because choosing a host is expensive
        # (see _set_engine_host) and every intermediate string a person types past on the way to
        # "antinode.local" is a host that does not exist.
        self.host_edit = None
        self.hosts_busy = False      # a search is running (it takes ~1s on the network)
        self.push_msg = ""           # result of the last send-to-Pi
        self.fs = 48_000
        self.duration = 4.0
        self.excess_fhi = 500.0
        # Which rule sizes the excess-phase windows, and so the latency. "cycles" is
        # the shipping default (85 ms); "erb" matches each band to the ear's own
        # temporal resolution and lands at 22 ms, which is what makes a phase-
        # correcting filter usable on a TV path. See algorithms.excess_phase.
        self.excess_fdw = "audibility"
        self.strength = 1.0            # correction-strength macro
        self.max_boost = 6.0           # max boost (dB) the inversion may apply to a dip
        # Optional driver data. Empty = the safe default (auditory/ERB boost cap, which
        # is all you can justify knowing nothing about the loudspeaker). Filled in, the
        # excursion physics replaces that proxy: far more boost where the cone has travel
        # to spare, far less below a dipole's knee where it does not.
        self.driver = {"name": "", "sd_cm2": "", "xmax_mm": "", "baffle_cm": "",
                       "n_drivers": "1", "ref_spl": "90"}
        self.curtain = 20000.0         # correct only below this frequency
        self.gd: dict = {}             # channel -> (f, gd_meas, gd_corr)
        self.csd: dict = {}            # channel -> (freqs, meas_slices, corr_slices, times)
        self.csd_show = "measured"
        self.corr_view = "Group delay"   # which secondary analysis graph is shown
        self.seats: dict = {}            # per-seat corrected views {ch: {f, mags, pf, phs, ...}}
        self.live_ylim = [-30.0, 6.0]    # expand-only range for the live spectrum
        self.wf: list = []               # waterfall history, oldest first
        self.wf_t: list = []             # monotonic timestamp per history row, for the span
        self.wf_next = None             # when the next source row falls due (monotonic)
        # Goniometer axis: doubles as needed, never shrinks within a programme. The base is
        # deliberately small -- at 0.0625 a normal mix drew a figure a fraction of the panel,
        # because the quantised limit is an upper bound and most material sits well under it.
        self.gon_lim = _dc.GON_INIT
        self.gon_corr = None             # last correlation, shown in the panel's title
        self.diag = None                 # last Diagnosis (room-diagnosis findings)
        self.room = None                 # top-down room geometry (speakers/reflections)
        self.listen_m = 2.2              # nearest-speaker distance (absolute-scale anchor)
        self.room_chan = None            # room-map: which channel's reflections to show (None=all)
        self.dist_override: dict = {}    # channel -> user-set distance (m); overrides the map
        self.verified: dict = {}       # channel -> (f, db) measured through the chain
        self.verify: dict | None = None  # last verification scores (target/model error)
        self.refined = False           # filters have had a measured-residual pass
        self.blind = None              # blind A/B state
        self.target_sel = 1            # index into targets.names() (Harman)
        self.loudness = False          # dynamic equal-loudness compensation
        self.loudness_ref = -20.0      # volume (dB) above which no boost
        self.volume = -20.0            # master output level (dB, CamillaDSP Main fader)
        self.makeup = 0.0              # makeup gain (dB) to recover correction loudness
        self.muted = False
        self.play_mode = ""            # last transport mode, for resume-on-launch
        # bass management
        self.bass_enabled = False
        self.sub_channel = 2
        self.crossover = 80.0
        self.sub_gain = -6.0
        self.sub_delay = 0.0
        self.measure_mixed = True
        self.spl_ref = 120.0           # dB SPL at 0 dBFS (calibrate against a meter)
        self.n_plan = 5                # planned capture positions (1/3/5)
        self.tab = int(os.environ.get("ANTINODE_TAB", "0"))  # start tab; ANTINODE_TAB is for verifying a view renders
        self.level = 0.0               # input (capture) level 0..1 for the VU
        self.play_level = 0.0          # playback level 0..1
        self.clipped = 0               # CamillaDSP clipped-sample count
        self.meas_monitor: dict = {}   # live during a sweep
        self.meas_cancel = False       # set by the Cancel button, polled by the job loop
        from .runtime import Transport
        self.tport = Transport()       # transport snapshot, refreshed by a poller thread
        #: The same, for the instance whose ROUTING is being edited -- which need not be the one
        #: driving the speakers. Identical object when they are the same host.
        self.hw_tport = Transport()
        #: The automatic tuning run's story: one line per pass plus why it stopped. Kept so a run
        #: that decided to throw its last pass away can say so, rather than silently shipping
        #: something different from what was measured last.
        self.tune_log: list = []
        #: The crossover alignment a run found, if any: {channel, delay_ms, invert, gain_db}.
        self.tune_alignment: dict = {}
        self.tune_passes: int = 5      # the run's ceiling; it usually stops sooner
        #: (freqs, dB) of EVERYTHING playing together -- the only thing a listener is
        #: exposed to, and the only measurement where sources sharing a band interact.
        self.verify_sum = None
        #: What the appliance's source arbiter reports, and its paired Bluetooth devices. Polled
        #: off the render thread: both are HTTP round trips against a Pi.
        self.src_state: dict = {}
        self.bt_state: dict = {}
        #: {profile: "a"|"b"|"same"|"differ"} from runtime.compare_libraries, and what the last
        #: send did. Held rather than recomputed per frame: comparing hashes a whole library.
        self.profile_cmp: dict = {}
        self.profile_sync_msg: str = ""
        self.service_note = ""         # why we fell back to an in-process engine, if we did
        self.hw = None                 # HardwareConfig being edited in the Routing tab
        self.hw_note = ""              # result of the last save, or why a read failed
        self.hw_dirty = False          # edited since it was loaded or applied
        self.hw_edit = None            # which strip's detail panel is open
        self.hw_detected = ""          # what the selected devices report they can do
        #: WHICH instance's routing we are editing. Independent of the audio engine, so the
        #: local machine stays configurable while a Pi is driving the speakers.
        self.hw_host = ""
        # The ENGINE's routing, cached. Render paths need it every frame and must not make a network
        # call to get it; refreshed when the engine host changes and when a flow that depends on it
        # starts. See engine_routing().
        self.engine_hw = None
        # How each output's arrival was established, for the outputs that had no transient to time
        # directly -- shown rather than kept, because "your subwoofer looks polarity-inverted" is the
        # single most useful thing a measurement can tell you about a 2.1.
        self.arrival_notes = []
        self.cards = None              # last /agent/cards for hw_host
        self.hw_devices = None         # device list of the instance being CONFIGURED (HW_RT)
        self.cards_msg = ""
        self.spectrum = None           # SpectrumMonitor while playing
        self.headless = False          # Pi/daemon playback: no GUI, no spectrum tap
        self.groups: list[list[int]] = []
        self.positions: dict[int, dict[int, np.ndarray]] = {}   # slot -> {group: ir}
        self.sel_pos = 0                           # selected position slot
        self.arrivals: dict[int, int] = {}         # channel -> direct-sound arrival
        self.latency_s = None                      # measured buffering delay (s) for abs. distance
        self.capture_count = 0                     # total sweeps captured (diagnostic)
        self.main_seat_boost = 1.0                 # weight the main (first) seat higher in design
        self.pair_match = True                     # match L/R to each other (auditory domain)
        self.modal_enabled = True                  # CAP modal decay control (on: it is the
                                           # most audible LF stage and now unencumbered)
        self.modal_note = ""                       # last modal-analysis summary
        # ON by default: every gate downstream of it is conservative, so a system it cannot help
        # sees no change at all. It needs three measured positions, at least two sources that
        # actually radiate below the crossover, and a mode that is confidently nullable with the
        # drive to the seat surviving -- and it returns None rather than guess. Off by default it
        # was simply never reached, which is why "are we even trying to do the room mode
        # correction?" had "no" for an answer on a system with three bass sources in the room.
        self.lfmode_enabled = True                   # multi-source LF mode control
        self.lfmode_note = ""                        # last LF-analysis summary
        self.lfmode_xo = 120.0                       # LF crossover (Hz)
        self.lf_algo = "mode-null"     # LF stage variant; more appear if a plugin registers them
        self.algo_sel: dict = {}       # stage kind -> chosen variant (blank = pinned default)
        self.realization = "fir"       # "fir" | "parallel" | "parallel-phase"
        self.par_phase = 0.4           # excess-phase strength for parallel-phase
        self.suite_axes: dict = {}     # axis -> set of enabled values
        self.modenull_report = None    # per-mode coupling/nullability table
        self.place_advice: list = []   # physical suggestions where no filter can help
        # Per-output-channel role for the generic bass routing. Every channel
        # with a non-"off" role is an independent LF source the solve drives
        # jointly below the crossover (mains also carry full range, high-passed).
        self.ch_roles: dict[int, str] = {0: "main_l", 1: "main_r"}
        self.fr: dict[str, tuple] = {}
        self.ba: dict[int, tuple] = {}
        self.result: dict | None = None            # active profile's before/after + flatness
        self.etc: dict[int, tuple] = {}
        self.chan_sel = 0
        self.busy = ""
        self.status = "ready"
        self.progress = None           # (stage_label, fraction) while designing
        self.themed = False
        # persistence
        self.meas_name = ""
        self.profile_name = ""
        self.store_meas: list[str] = []
        self.store_profiles: list[str] = []
        self.prof_sel = 0              # selected row in the Profiles tab
        self.prof_creating = False     # True when "+ New Profile" creator is open in Profiles
        self.play_monitor_view = "meters"  # "meters" | "spectrum" | "waterfall" in Play
        self.host_input = ""           # manual host:port entry in top-bar Host popover
        self.prof_src_sel = 0          # capture chosen to regenerate a profile from
        self.prof_src_for = ""         # which profile that choice belongs to
        self.prof_confirm = ""         # profile awaiting delete confirmation
        self.prof_curve_cache: dict = {}   # name -> filter-response curve
        self.profile_sel = 0
        self.active_profile = ""       # currently loaded profile name
        # One-shot: the Playback picker adopts the first saved profile when nothing is
        # loaded and nothing is designed, so it never sits on an empty selection.
        self.ph: dict = {}             # ch -> coherent excess-phase before/after
        self.profile_autoloaded = False
        # Re-design a loaded profile when the design code has changed since it was saved.
        # On by default: the alternative is silently playing filters that no longer match
        # what the app would produce from the same measurement.
        self.auto_rebuild = True
        self.stale_note = None         # (profile, [changed modules]) for the UI
        # Lab: candidate designs held in memory, keyed by combination name. Built on
        # demand and cached, so switching back to one you already heard is instant and
        # nothing is written to disk until you ask for it.
        self.lab: dict = {}
        self.lab_playing = ""          # which candidate is engaged right now
        # Windows only: capture what an OUTPUT device is playing (WASAPI loopback)
        # instead of routing through a virtual cable. Off by default because it needs a
        # second, unused output device and is shared-mode only. See export._capture_stanza.
        self.win_loopback = False
        self.profile_delays: dict | None = None   # from a loaded profile
        # Loudest the alignment's test bursts are allowed to get, dBFS RMS. Default is deliberately
        # polite -- the check plays out of the speakers at whatever gain the amplifier is on, with
        # the user sitting in front of them -- and raising it is what a system that only clears the
        # room noise by a few dB needs. Clamped on use to what the burst can actually deliver
        # (sweep.reachable_max_dbfs); see sync.PROBE_MAX_DBFS.
        self.probe_max_dbfs = -13.0

    def refresh(self, rescan: bool = False) -> None:
        # Through the runtime, so this reads the same whether the devices are on this
        # machine or on a Pi across the room. `.as_dict()` keeps the rest of the GUI on the
        # dict shape it already uses; converting that too is a separate change.
        self.devices = [d.as_dict()
                        for d in RT().devices(rescan=rescan and not self.busy)]
        outs = [d for d in self.devices if d["out"] > 0]
        # Inputs come from whichever machine holds the MIC, which need not be the one holding
        # the speakers. Listing the player's inputs there would offer devices the recording
        # will never open.
        if _split_measurement():
            try:
                mic_devs = [d.as_dict() for d in REC().devices(rescan=False)]
            except Exception:
                mic_devs = []
            ins = [d for d in mic_devs if d["in"] > 0]
        else:
            ins = [d for d in self.devices if d["in"] > 0]
        self.out_names = [d["name"] for d in outs]
        self.out_map = [d["index"] for d in outs]
        self.in_names = [d["name"] for d in ins]
        self.in_map = [d["index"] for d in ins]
        self.out_sel = min(self.out_sel, max(0, len(outs) - 1))
        self.in_sel = min(self.in_sel, max(0, len(ins) - 1))
        self.pout_sel = min(self.pout_sel, max(0, len(outs) - 1))
        self.pcap_sel = next((i for i, n in enumerate(self.in_names) if "BlackHole" in n), 0)


U = UI()
CAM = Camilla()

#: Cached runtimes, keyed by address ("" = local). The local one wraps the CAM above rather
#: than building its own engine -- two Camilla instances is precisely the bug the Runtime
#: boundary exists to prevent.
_RT_CACHE: dict = {}


def _hw_tport():
    """The transport of the instance whose ROUTING is on screen.

    Not `_tport()`, which follows the audio ENGINE. The Routing tab configures a chosen instance,
    and its meters have to be that instance's: with a Pi as the engine and the Mac selected for
    editing, every strip showed the Pi's levels. Reported as "the dB meters show the Pi audio
    volumes when the Mac is selected -- Routing view data is not isolated to the device that's
    selected". Same reasoning as HW_RT() itself, which already exists for the device list.
    """
    return U.hw_tport


def _tport():
    """The latest transport snapshot, refreshed off the UI thread.

    Cached rather than asked per frame: against a Pi every read is an HTTP round trip, and
    sixty of those a second would be both slow and rude. The poller runs at 4 Hz, which is
    faster than anyone notices a transport state change.
    """
    return U.tport


def _running() -> str:
    return _tport().running


def _cam_error() -> str:
    return _tport().error


def _start_transport_poller() -> None:
    """One background thread keeping U.tport current. Started on first use."""
    import threading
    import time
    if getattr(_start_transport_poller, "started", False):
        return
    _start_transport_poller.started = True

    def loop():
        from .runtime import Transport
        synced = None
        synced_profile = None
        while True:
            try:
                U.tport = RT().transport()
            except Exception as e:                # never let the poller die silently
                U.tport = Transport(error=str(e))
            # The Routing tab may be editing a DIFFERENT instance, and its meters belong to that
            # one. Only a second read when the two actually differ, so the ordinary case (editing
            # the machine that is playing) costs nothing extra.
            try:
                hw, eng = HW_RT(), RT()
                if hw is eng or (getattr(hw, "kind", "local") == getattr(eng, "kind", "local")
                                 and getattr(hw, "address", "") == getattr(eng, "address", "")):
                    U.hw_tport = U.tport
                else:
                    U.hw_tport = hw.transport()
            except Exception as e:
                U.hw_tport = Transport(error=str(e))
            # Reflect the ENGINE's own master volume rather than imposing this laptop's default:
            # pushing U.volume (which defaults to -20 dB) on connect dropped the Pi to near
            # silence a second after the app opened. Sync ONCE per host from what it reports, so
            # the slider shows the appliance's level and later drags still push to it; syncing
            # every poll would fight the user mid-drag.
            key = (getattr(RT(), "kind", "local"), (U.remote_host or "").strip())
            vol = getattr(U.tport, "volume_db", None)
            if vol is not None and key != synced:
                U.volume = float(vol)
                U.makeup = float(getattr(U.tport, "makeup_db", 0.0) or 0.0)
                synced = key
            # WHICH CORRECTION IS ENGAGED is the same kind of fact as the master volume, and was
            # not being treated like one. The appliance persists it in `engaged.json` and reports
            # it in `/api/state`; the desktop kept its own `active_profile` in `settings.json`,
            # restored it at launch and applied it -- so a profile made and engaged on the
            # appliance was replaced by whatever that laptop last had. Reported as "the 7.1
            # profile appeared as being used in Playback immediately after it had been made, but
            # restarting antinode on the mac caused the setting to flip to previous".
            #
            # Adopted ONCE per host, exactly as the volume is: syncing every poll would fight the
            # user the instant they picked a different one. `_apply_profile` is a pure state
            # update -- it loads the corrections into the local design slot and touches no engine
            # -- which matters, because an adopt that fell through to a hot-swap is the scar
            # CLAUDE.md carries about this very tab.
            prof = str(getattr(U.tport, "profile", "") or "")
            if prof and key != synced_profile:
                synced_profile = key
                if prof != U.active_profile:
                    try:
                        from . import store
                        from .gui_workers import _apply_profile
                        if prof in store.list_profiles():
                            _apply_profile(prof, auto_rebuild=False)
                    except Exception:
                        pass
            # 15 Hz locally, where a read is a couple of in-process calls and the VU meters
            # want the rate; 4 Hz against a Pi, where each one is an HTTP round trip.
            time.sleep(1 / 15.0 if getattr(RT(), "kind", "local") == "local" else 0.25)

    threading.Thread(target=loop, daemon=True, name="transport-poll").start()

    def slow_loop():
        """Source and Bluetooth state, on their OWN thread.

        These were on the transport poller, which is the UI's heartbeat: it feeds the VU meters and
        decides whether the transport buttons read as playing. `bluetooth()` shells out to
        `bluetoothctl` several times with timeouts measured in seconds, so putting it there stalled
        the meters and left Stop/Corrected looking dead -- reported exactly that way. Anything that
        can block belongs off that thread.

        Bluetooth is asked far less often than the source: a paired-device list changes when someone
        pairs something, and the arbiter's choice changes when someone presses play.
        """
        import time
        last_bt = 0.0
        while True:
            # Keep the app's idea of the SYSTEM following the engine, not a saved setting: at
            # startup U.layout is whatever was last written to disk, a fact about the tab that
            # happened to be open when the app closed. Stale at "2.0" on a 2.1 appliance, bass
            # management forces itself off and the crossover control is never drawn. It asks the
            # engine over the network, so it belongs here and not on the heartbeat. Idempotent:
            # it writes only when the answer actually changes.
            try:
                from .gui_imgui import _adopt_engine_layout, _engine_out_channels
                _adopt_engine_layout(_engine_out_channels())
            except Exception:
                pass
            try:
                U.src_state = HW_RT().sources() or {}
            except Exception as e:
                U.src_state = {"error": str(e), "sources": []}
            if time.monotonic() - last_bt > 20.0:
                last_bt = time.monotonic()
                try:
                    U.bt_state = HW_RT().bluetooth() or {}
                except Exception:
                    U.bt_state = {"available": False, "devices": []}
            time.sleep(3.0)

    threading.Thread(target=slow_loop, daemon=True, name="sources-poll").start()


def RT():
    """The runtime the UI drives. The ONLY place the GUI decides what it is talking to.

    Even with no remote host configured this is normally a RemoteRuntime, pointed at a local
    audio service on 127.0.0.1. The UI is a client always, which is what stops the networked
    path from being the one nobody exercises -- and it is what lets the engine outlive a
    crashed or force-quit window.

    The in-process runtime remains as the fallback. If the service will not start, playing
    music matters more than architectural consistency, so the UI drives CAM directly and
    U.service_note says why.
    """
    from .runtime import LocalRuntime, RemoteRuntime
    key = (U.remote_host or "").strip()
    r = _RT_CACHE.get(key)
    if r is not None:
        return r
    if key:
        r = RemoteRuntime(key)
    else:
        addr, why = _local_service()
        r = RemoteRuntime(addr) if addr else LocalRuntime(cam=CAM)
        U.service_note = why
    _RT_CACHE[key] = r
    return r


def REC():
    """The runtime that will RECORD the sweep -- where the calibration mic is.

    Separate from RT(), which is where the speakers are. When both are the same machine the
    measurement runs entirely there (one process, one clock); when they differ the sweep plays
    on RT() and is captured on REC(), which is `measure_split`.
    """
    if U.mic_on_player or not (U.remote_host or "").strip():
        return RT()
    from .runtime import LocalRuntime
    return LocalRuntime(cam=CAM)


def _split_measurement() -> bool:
    """True when the speakers and the microphone are on different machines."""
    return bool((U.remote_host or "").strip()) and not U.mic_on_player


def _local_service() -> tuple[str, str]:
    """Address of this machine's audio service, starting it if needed. Tried once.

    Once per session, not per call: a failed spawn takes seconds, and retrying it on every
    RT() would turn a broken service into a frozen interface.
    """
    if getattr(_local_service, "tried", False):
        return _local_service.addr, _local_service.why
    _local_service.tried = True
    if os.environ.get("ANTINODE_NO_SERVICE"):
        _local_service.addr, _local_service.why = "", "in-process (ANTINODE_NO_SERVICE set)"
        return _local_service.addr, _local_service.why
    from . import service
    addr, why = service.ensure()
    _local_service.addr = addr
    _local_service.why = why if not addr else ""
    if not addr:
        print(f"[antinode] {why}; running the engine in-process", flush=True)
    return _local_service.addr, _local_service.why




def _bg(fn, *args) -> None:
    if U.busy:
        return
    U.busy = "working"

    def run():
        # Clear busy HERE, not in each worker. _bg is what sets it, so _bg must be what
        # guarantees it is released -- and a worker that forgot the finally jammed every
        # other _bg button, since a stuck U.busy makes this return early forever. That is
        # exactly what a Remote-tab worker with no `finally: U.busy = ""` did on boot: the
        # startup host-info scan left busy set and Design/Diagnose silently did nothing.
        try:
            fn(*args)
        finally:
            U.busy = ""

    threading.Thread(target=run, daemon=True).start()


def engine_routing(cached_ok: bool = False):
    """The routing of the machine that DRIVES THE SPEAKERS, whatever the Routing tab is showing.

    `cached_ok` is for RENDER paths, which run every frame and so cannot ask over the network: they
    get the last refreshed answer, or None. Acting paths leave it False and ask.

    Whose speakers are being played, measured or aligned is not a function of which instance happens
    to be on screen, and reading `U.hw` for it went wrong twice in one session: a 2.1 appliance was
    measured as 2.0 because the tab was showing this Mac's routing, and playback was built from that
    same 2.0 while the Pi was the engine.

    `U.hw` is still the right answer when the tab IS the engine's own machine -- and better than
    asking, because it includes edits that have not been saved yet, which is what makes "change the
    crossover and press play" work. Otherwise the engine is asked.

    Returns None when nothing can be established, so callers keep whatever they would have done with
    no routing at all rather than acting on another machine's.
    """
    same = (U.hw_host or "").strip() == (U.remote_host or "").strip()
    if same and U.hw is not None:
        return U.hw
    if cached_ok:
        # A render path: every frame, so asking over the network is not an option. Whatever the last
        # refresh found, else nothing -- never this machine's routing standing in for another's.
        return U.engine_hw
    try:
        cfg = RT().get_config()
        U.engine_hw = cfg
        return cfg
    except Exception:
        return U.engine_hw or (U.hw if same else None)


def engine_out_channels(default: int = 2, cached_ok: bool = False) -> int:
    """How many outputs the machine that drives the speakers has."""
    cfg = engine_routing(cached_ok)
    try:
        n = max((int(st.out) for st in cfg.strips), default=-1) + 1
        return n if n > 0 else int(default)
    except Exception:
        return int(default)


def HW_RT():
    """The runtime whose ROUTING we are editing.

    Deliberately not RT(): the machine you are configuring need not be the one currently
    driving the speakers. Without this the Routing tab silently followed the audio engine, so
    a Pi set as the engine made the laptop's own routing unreachable.
    """
    from .runtime import LocalRuntime, RemoteRuntime
    addr = (U.hw_host or "").strip()
    if not addr:
        return LocalRuntime(cam=CAM)
    r = _RT_CACHE.get("hw:" + addr)
    if r is None:
        r = RemoteRuntime(addr)
        _RT_CACHE["hw:" + addr] = r
    return r


def _mic_host() -> str:
    """Address of the machine holding the microphone. "" means this computer."""
    return (U.remote_host or "").strip() if U.mic_on_player else ""
