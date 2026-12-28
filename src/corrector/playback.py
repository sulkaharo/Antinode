"""The appliance's playback engine — however many processes it actually takes.

One CamillaDSP per output card is a hardware fact, and it is one this module exists to keep to
itself. A card is a clock domain: its own crystal, drifting tens of ppm against every other, and
ALSA's `type multi` does no compensation, so several cards means several engines. That is a real
constraint, but it is not something the transport controls, the web remote, the meters or the
measurement flow should have to carry. They ask for playback; this decides how many processes that
takes and keeps them consistent.

What leaked before this existed, and why it mattered:

* `CAM.running()` was read as "is the appliance playing". It is not — it is the PRIMARY engine's
  state. A dead second card left the API reporting `corrected`, with no error and no hint that half
  the system had stopped.
* the meters showed the primary's `playback_peak` only, so a silent sub looked like a silent channel
  on a working system rather than a card that had stopped.
* every transport handler had to remember to reconcile the other cards by hand.

So the rule here is: **a caller names what it wants playing, never how many engines that is.** The
only things that legitimately take a device are the ones about hardware itself — reading a card's
volume, drawing the routing UI.
"""
from __future__ import annotations

import json
import os


def output_channels(cfg) -> list:
    """[(logical output, device, hardware channel)] for every strip, in the routing's strip order.

    The one statement of where each logical channel's LEVEL is read from. `peaks_by_out` and the
    panel's STAGE view both go through it, because the appliance's own routing puts SUB (logical 4)
    on hardware channel 3 and RL (logical 2) on channel 4 -- a second copy of this lookup that
    indexed by hardware channel would light the sub whenever the rear left played.
    """
    out = []
    for st in getattr(cfg, "strips", []):
        dev, ch = cfg.resolved_output(st)
        out.append((int(st.out), dev, int(ch)))
    return out


def peaks_by_out(cfg, per_device: dict) -> dict:
    """{logical channel -> dBFS} from {device -> that card's channels in order}.

    The routing already says where each logical channel lands (`resolved_output`), so this is a
    lookup rather than a calculation. A channel whose card reported nothing is simply absent, which
    a meter shows as "no reading" -- distinct from a channel that reported silence.
    """
    out = {}
    for o, dev, ch in output_channels(cfg):
        vals = per_device.get(dev) or []
        if 0 <= ch < len(vals):
            out[o] = float(vals[ch])
    return out


class PlaybackService:
    """Every CamillaDSP the routing needs, presented as one engine.

    `primary` is the engine that drives the routing's FIRST output card; additional cards get their
    own, on consecutive ports. Which card is primary is derived from the routing (see
    `HardwareConfig.output_devices`), never chosen separately.
    """

    def __init__(self, primary, base_port: int = 1235) -> None:
        self.primary = primary
        self._base_port = int(base_port)
        self._extra: dict = {}          # device -> Camilla
        self._saved: dict = {}          # device -> the config it ran before measurement

    # -- who is in the group ---------------------------------------------------

    def _routing(self):
        from . import hardware
        try:
            cfg = hardware.load()
        except Exception:
            return None
        return cfg if getattr(cfg, "enabled", False) else None

    def engine_for(self, device: str, index: int):
        """The engine that drives `device`; created on first use. Index 0 is the primary."""
        if index == 0:
            return self.primary
        if device not in self._extra:
            from .camilla import Camilla
            self._extra[device] = Camilla(port=self._base_port + index - 1)
        return self._extra[device]

    def engines(self) -> list:
        """[(device, engine)] for the routing's output cards, primary first.

        Falls back to just the primary when routing is not engaged -- a plain single-device setup is
        simply a group of one, so no caller needs a special case for it.
        """
        cfg = self._routing()
        if cfg is None:
            return [("", self.primary)]
        devs = cfg.output_devices()
        if not devs:
            return [("", self.primary)]
        return [(d, self.engine_for(d, i)) for i, d in enumerate(devs)]

    # -- state, for anyone who asks --------------------------------------------

    def running(self) -> str:
        """What is playing -- "" unless the WHOLE group is up.

        Anything less would report a half-dead system as healthy, which is exactly what it used to
        do when this was `CAM.running()`.
        """
        mode = self.primary.running()
        if not mode:
            return ""
        return mode if all(e.running() for _d, e in self.engines()) else ""

    def error(self) -> str:
        """The first thing wrong in the group, named by the card it belongs to."""
        if self.primary.error:
            return self.primary.error
        cfg = self._routing()
        for dev, eng in self.engines():
            label = cfg.device_label(dev) if (cfg is not None and dev) else "the engine"
            if eng.error:
                return f"{label}: {eng.error}"
            if self.primary.running() and not eng.running():
                return f"{label}: its engine is not running"
        return ""

    def levels(self) -> dict:
        """The primary's capture levels, and EVERY card's playback peaks in routing order.

        `playback_peak` is the cards' channels laid end to end, which is NOT the same order as the
        routing's logical channels and must not be indexed as though it were. A 2.1 whose sub sits
        on hardware channel 1 of its own card reports [mains 0, mains 1, sub 0, sub 1], so reading
        entry 2 for the third strip gives the sub card's UNUSED channel -- permanently silent.
        Reported as "the Routing view shows the SUB is not outputting anything" on a system whose
        sub was in fact playing.

        So the mapping is published alongside it, as `playback_peak_by_out`. It is built here
        because this is where both halves are known: which engine drives which card, and (through
        the routing) which hardware channel each logical channel lands on. A caller that has only
        the list cannot recover it -- it would have to know how many channels every card accepted,
        which is a fact of the machine the engines run on.
        """
        lv = dict(self.primary.levels() or {})
        peaks = list(lv.get("playback_peak") or [])
        per_device = {}
        engs = self.engines()
        if engs:
            per_device[engs[0][0]] = list(peaks)
        for dev, eng in engs[1:]:
            try:
                mine = list((eng.levels() or {}).get("playback_peak") or [])
            except Exception:
                mine = []
            per_device[dev] = mine
            peaks += mine
        if peaks:
            lv["playback_peak"] = peaks
        cfg = self._routing()
        if cfg is not None:
            lv["playback_peak_by_out"] = peaks_by_out(cfg, per_device)
        return lv

    def set_volume(self, db: float) -> None:
        """One master level across the group -- the cards are not separate volume controls."""
        for _dev, eng in self.engines():
            try:
                eng.set_volume(db)
            except Exception:
                pass

    def stop(self) -> None:
        for dev, eng in reversed(self.engines()):
            try:
                eng.stop()
            except Exception:
                pass

    # -- measurement, without touching a device --------------------------------

    def cap_sections(self) -> dict:
        """Modal decay shaping from the playback last engaged, {channel: [sections]}.

        Same shape and same reason as `lf_modes`: a secondary card's engine is assembled outside
        the correction pipeline and has nowhere else to learn what it should apply. Without this
        the subwoofer's modal shaping would be designed, saved, and then dropped on the floor --
        which is exactly what happened to the LF drive filters before that method existed.
        """
        try:
            from .store import home
            with open(os.path.join(home(), "last_playback.json"), encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return {}
        if raw.get("mode") != "corrected":
            return {}
        cap = raw.get("cap") or {}
        if not cap and raw.get("profile"):
            try:
                from .store import load_profile
                _, meta = load_profile(raw["profile"])
                cap = (meta or {}).get("cap") or {}
            except Exception:
                cap = {}
        return {int(k): v for k, v in cap.items() if v}

    def lf_modes(self) -> dict | None:
        """The low-frequency mode-null drives from the playback last engaged, as FILES. None if any.

        The same shape as `corrections()` and for the same reason: a secondary card's engine has to
        apply its own source's drive filter, and the drive is designed for every source at once.
        Without this the third source's filter was designed, saved into the playback, and then
        dropped on the floor -- which matters more here than anywhere else, because with only two
        sources the whole stage honestly declines to do anything at all.
        """
        from .runtime import Playback
        try:
            from .store import home
            with open(os.path.join(home(), "last_playback.json"), encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return None
        if raw.get("mode") != "corrected" or not raw.get("lf"):
            return None
        try:
            pb = Playback.from_dict(raw)
            if not (pb.lf or {}).get("firs"):
                return None
            from .camilla import _filters_dir
            from .export import save_lf_firs
            return {"crossover_hz": pb.lf["crossover_hz"],
                    "fir_files": save_lf_firs(_filters_dir(), pb.lf["firs"], pb.fs),
                    "delay_ms": pb.lf.get("delay_ms", 0.0),
                    "invert": bool(pb.lf.get("invert"))}
        except Exception:
            return None

    def measure_focus(self, only_out, build_pipeline) -> str:
        """Give `only_out` the signal on every engine (None = all live). '' or why not.

        A CONFIG swap, never a device change: `build_pipeline(live, cfg, device, only_out)` returns
        the running config with its processing replaced and its `devices` section carried over
        byte-for-byte, so CamillaDSP swaps the pipeline without reopening anything. That is what
        makes measurement immune to the loopback start race (see docs/backlog.md).
        """
        cfg = self._routing()
        if cfg is None:
            return "Routing is not engaged, so there are no logical channels to excite."
        for dev, eng in self.engines():
            try:
                live = self._saved.get(dev)
                if live is None:
                    live = json.loads(eng.ws._cmd("GetConfigJson"))
                    self._saved[dev] = live
                # Measurement legitimately rebuilds the whole chain -- that is what it is for.
                eng.ws.set_config_json(build_pipeline(live, cfg, dev, only_out),
                                       replaces_processing=True)
            except Exception as e:
                return f"could not switch {cfg.device_label(dev)} into measurement: {e}"
        return ""

    def reroute(self, routing, build_pipeline) -> str:
        """Swap every engine's processing to `routing`, keeping its devices. '' or why not.

        The same config hot-swap `measure_focus` uses -- devices carried over byte-for-byte, so
        CamillaDSP replaces the pipeline without reopening anything and the programme does not
        stop -- but for a routing CHANGE rather than a measurement.

        Deliberately does NOT touch `self._saved`. That dict is measurement's restore snapshot,
        and writing to it outside a measurement is how a stale entry survives to be restored later
        (docs/backlog.md records exactly that: an engine came back running a config from a previous
        measurement, its mode-null chain gone). It also refuses while a measurement is in progress,
        because the sweep owns the pipeline then and a reroute underneath it would change what is
        being measured halfway through.
        """
        if self.measuring:
            return "a measurement is using the engines"
        for dev, eng in self.engines():
            try:
                live = json.loads(eng.ws._cmd("GetConfigJson"))
                eng.ws.set_config_json(build_pipeline(live, routing, dev, None))
            except Exception as e:
                return f"could not re-route {routing.device_label(dev)}: {e}"
        return ""

    def measure_restore(self) -> None:
        """Put every engine back on exactly the config it was running before measurement."""
        for dev, eng in self.engines():
            live = self._saved.pop(dev, None)
            if live is not None:
                try:
                    eng.ws.set_config_json(live, replaces_processing=True)
                except Exception:
                    pass
        self._saved.clear()

    @property
    def measuring(self) -> bool:
        return bool(self._saved)

    # -- corrections the secondary cards need ----------------------------------

    def corrections(self) -> tuple:
        """(corr_files, makeup_db): the FIRs the PRIMARY is convolving right now, by channel.

        Read out of the primary's live config, because that is the only place the answer actually
        exists. This used to look for `corr_{ch}.wav` in the filters directory, a filename nothing
        has ever written -- the FIRs are saved as `fir_ch{n}_{hash}.wav`, and `last_playback.json`'s
        `firs` key holds base64 COEFFICIENTS rather than paths. So it returned {} every single time,
        silently, and two things quietly depended on that empty answer:

        * a secondary card's engine was built with no Conv filters at all, so the subwoofer in a 2.1
          has been running UNCORRECTED while the mains were corrected -- "the bass does not sound
          great ... it's pretty obvious the output is not corrected to be optimal for the 2.1 setup";
        * a verification pass asked for the corrected chain and got the bare one, so it would have
          measured and reported the wrong thing.

        It is materialised from the DESIGN rather than from the primary's config, because the
        primary's config cannot contain the answer: it drives a two-channel card, so it references
        channels 0 and 1 and has no reason to mention the subwoofer's channel 2 at all. Reading it
        would have quietly reproduced the same gap for the one channel that most needed the fix.
        `last_playback.json` holds every channel the design produced.

        Writing the files here is safe and idempotent: names are content hashes, so a FIR that has
        not changed resolves to the file already on disk and the primary's running filters are
        untouched.
        """
        from .runtime import Playback
        try:
            from .store import home
            with open(os.path.join(home(), "last_playback.json"), encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return {}, 0.0
        if raw.get("mode") != "corrected":
            return {}, 0.0
        try:
            from .camilla import _filters_dir
            from .export import save_corrections
            pb = Playback.from_dict(raw)
            if pb.firs:
                class _Fir:                 # what save_corrections needs, and nothing more
                    def __init__(self, fir, fs):
                        self.fir, self.fs = fir, fs

                files = save_corrections(_filters_dir(),
                                         {int(ch): _Fir(v[0], pb.fs) for ch, v in pb.firs.items()})
                return files, float(pb.makeup_db or 0.0)
            if raw.get("profile"):
                from .store import load_profile
                corrs, _meta = load_profile(raw["profile"])
                if corrs:
                    files = save_corrections(_filters_dir(), corrs)
                    return files, float(pb.makeup_db or 0.0)
            return {}, 0.0
        except Exception:
            return {}, 0.0
