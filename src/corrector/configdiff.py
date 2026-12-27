"""Does the RUNNING engine match the routing that was configured?

The question CLAUDE.md's opening exists because of. Three explanations for a 2.0-into-5.1 routing
were offered from reading the code and all three were wrong; one request to `/agent/engine` showed
`out 4 <- in 0` and settled it. And it is the question behind *"changing profile no longer causes
the music to pause, so I think the profile is not actually being applied"* -- a hot-swap goes over
the websocket and never rewrites `live.yml`, so the file on disk cannot answer it either.

Built from endpoints the appliance already serves -- `/agent/config` for the routing, `/agent/engine`
for what each engine is actually running, `/agent/snapshot` for which inputs are live -- so it needs
no change to the appliance and therefore no restart, and it is safe to run while the user is
listening.

The routing must come from `/agent/config` and NOT from the snapshot's `routing` block: that block
is a summary and omits the crossovers. Built against the summary first, this tool reported five
false differences on its first live run -- every main "has a high-pass the routing does not ask
for" -- because it could not see crossovers the routing had all along. **A diff is only as truthful
as the completeness of both sides**, and the incomplete side was the one that looked authoritative.

**The trap this had to be built around.** The running config is the NARROWED variant of the
configured routing: `for_active_inputs` drops sends from inputs that are silent, so on a stereo
programme a 5.1 routing legitimately runs with its rears unrouted. Measured on the appliance while
writing this -- outputs 4 and 5 had empty sends and nothing was wrong. A diff that did not know
that would report two dead speakers every time somebody played an album, and a tool that cries wolf
is a tool nobody reads.

**What is flagged and what is only reported.** Flagged: sends, crossovers, and whether a corrected
strip has its correction -- all of which the routing fully determines. Reported without judgement:
per-channel gain and delay, because the compiler FOLDS the measurement's level trims and alignment
delays into the strip's own numbers, so the live value legitimately differs from the routing's and
the difference is information rather than a fault.
"""
from __future__ import annotations

#: dB / Hz tolerance. Gains round-trip through JSON and the compiler rounds trims to 2 dp.
TOL = 0.05


def _resolved(strip: dict) -> tuple:
    """(device, local channel) for a strip dict, matching `HardwareConfig.resolved_output`."""
    ch = strip.get("device_channel", -1)
    ch = int(ch) if ch is not None and int(ch) >= 0 else int(strip.get("out", 0))
    return strip.get("device") or "", ch


def _muted(strip: dict) -> bool:
    """Whether this strip is muted, from either shape.

    `/agent/config` spells it `mute` (the dataclass field); the snapshot's summary spells it
    `muted`. Reading only one silently never detects a mute in the other -- which is the whole
    point of the check, since muting was once honoured in a comment and not in the code, so a muted
    channel went on playing.
    """
    return bool(strip.get("mute") or strip.get("muted"))


def _send_inputs(strip: dict) -> list:
    """Input indices this strip takes, from either shape.

    `/agent/config` gives sends as dicts (`{input, gain_db, invert}`); the snapshot's summary
    flattens them to bare ints. Accepting both means a caller cannot silently compare the wrong one.
    """
    out = []
    for s in (strip.get("sends") or []):
        out.append(int(s.get("input", 0)) if isinstance(s, dict) else int(s))
    return out


def _narrowed_sends(strip: dict, active) -> list:
    """The sends this strip should still have, given which inputs are carrying signal.

    `active` of None means "do not narrow" -- used when the programme block is unavailable, where
    reporting an honest "cannot tell" beats inventing an answer.
    """
    sends = _send_inputs(strip)
    if active is None:
        return sends
    return [s for s in sends if s in active]


def differences(routing: dict, engine: dict, active=None, snapshot: dict | None = None) -> list:
    """Lines describing where the running engines differ from the routing. [] when they agree.

    `routing` is `/agent/config` -- the FULL HardwareConfig, crossovers included. `engine` is
    `/agent/engine`. `active` is the set of live input indices; without it, `snapshot`'s programme
    block is consulted, and failing that no narrowing is assumed.
    """
    out: list = []
    strips = routing.get("strips") or []
    engines = engine.get("engines") or {}
    if not strips:
        return ["the appliance reports no routing at all, so there is nothing to compare"]
    if not engines:
        return ["no engine is running, so there is no running config to compare against"]

    if active is None and snapshot:
        prog = snapshot.get("programme") or {}
        inputs = prog.get("inputs")
        # `programme.inputs` is a list of ROLE names in active order, not indices, so it cannot be
        # used directly; the active count is what it reliably gives. Falling back to "do not
        # narrow" would manufacture false positives, which is the one thing this must not do.
        active = None if inputs is None else set(range(len(inputs)))

    for dev in sorted(engines):
        eng = engines[dev] or {}
        # A send is [channel, gain] or [channel, gain, inverted]. Indexed rather than unpacked so
        # the older two-element shape keeps parsing -- a snapshot captured during a fault is
        # re-judged by this code later, and one that predates the polarity flag must still load.
        # Polarity is carried into the comparison because it is a real difference: a send at
        # -6 dB and the same send inverted at -6 dB are opposite designs, not a formatting choice.
        route = {int(m["out"]): [(int(x[0]), float(x[1]), bool(x[2]) if len(x) > 2 else False)
                                 for x in (m.get("from") or [])]
                 for m in (eng.get("route") or [])}
        chain = {int(c): list(st.get("names") or [])
                 for st in (eng.get("chain") or []) for c in (st.get("ch") or [])}
        params = eng.get("params") or {}

        for strip in strips:
            sdev, ch = _resolved(strip)
            if sdev != dev:
                continue
            name = strip.get("name") or f"out {strip.get('out')}"
            want_sends = sorted(_narrowed_sends(strip, active))
            live_sends = sorted(x[0] for x in route.get(ch, []))
            if _muted(strip):
                if live_sends:
                    out.append(f"{dev} {name}: muted in the routing but the engine still feeds it "
                               f"from input(s) {live_sends}")
                continue
            if want_sends != live_sends:
                out.append(f"{dev} {name} (channel {ch}): routing sends {want_sends}, "
                           f"engine has {live_sends}")

            names = chain.get(ch, [])
            corrected = strip.get("source") == "corrected" and strip.get("role") in ("main", "sub")
            has_conv = any(params.get(n) is not None and n.startswith("corr_") for n in names)
            if corrected and not has_conv:
                out.append(f"{dev} {name} (channel {ch}): the routing says corrected, but the "
                           f"engine is playing it UNCORRECTED")
            if not corrected and has_conv:
                out.append(f"{dev} {name} (channel {ch}): the routing does not ask for correction, "
                           f"but the engine is convolving one")

            for label, key in (("high-pass", "highpass"), ("low-pass", "lowpass")):
                want = strip.get(key)
                prefix = "hp_" if key == "highpass" else "lp_"
                live = params.get(f"{prefix}{ch}")
                if want and not live:
                    out.append(f"{dev} {name} (channel {ch}): routing has a {label} at "
                               f"{float(want.get('freq', 0)):.0f} Hz; the engine has none")
                elif live and not want:
                    out.append(f"{dev} {name} (channel {ch}): the engine has a {label} at "
                               f"{float(live.get('freq', 0)):.0f} Hz that the routing does not ask "
                               f"for")
                elif want and live:
                    wf, lf = float(want.get("freq", 0)), float(live.get("freq", 0))
                    if abs(wf - lf) > TOL:
                        out.append(f"{dev} {name} (channel {ch}): {label} is {lf:.0f} Hz in the "
                                   f"engine, {wf:.0f} Hz in the routing")
    return out


def notes(routing: dict, engine: dict) -> list:
    """Differences that are EXPECTED, reported so they are not mistaken for faults.

    The compiler folds the measurement's level trims and alignment delays into each strip's own
    gain and delay, so the running numbers legitimately differ from the routing's. Saying so is
    useful -- it is how "why is this speaker 6 dB down" gets answered -- but calling it a mismatch
    would bury the real ones.
    """
    out: list = []
    strips = routing.get("strips") or []
    for dev, eng in sorted((engine.get("engines") or {}).items()):
        params = (eng or {}).get("params") or {}
        for strip in strips:
            sdev, ch = _resolved(strip)
            if sdev != dev:
                continue
            name = strip.get("name") or f"out {strip.get('out')}"
            lvl = params.get(f"lvl_{ch}")
            if lvl is not None:
                out.append(f"{dev} {name} (channel {ch}): engine gain "
                           f"{float(lvl.get('gain', 0.0)):+.2f} dB "
                           f"(routing's own gain plus the measurement's level trim)")
            dly = params.get(f"dly_{ch}")
            if dly is not None:
                out.append(f"{dev} {name} (channel {ch}): engine delay "
                           f"{float(dly.get('delay', 0.0)):.3f} "
                           f"{dly.get('unit', 'ms')} (alignment, not from the routing)")
    return out


def fetch(host: str, timeout: float = 15.0) -> tuple:
    import json
    import urllib.error
    import urllib.request

    if "://" not in host:
        host = "http://" + host
    if ":" not in host.split("//", 1)[1]:
        host += ":8080"
    base = host.rstrip("/")

    def get(path):
        try:
            with urllib.request.urlopen(base + path, timeout=timeout) as r:
                return json.load(r)
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
            raise SystemExit(f"could not reach {base}{path}: {e}")

    return get("/agent/config"), get("/agent/engine"), get("/agent/snapshot")


def main(argv=None) -> int:
    import sys

    argv = list(sys.argv[1:] if argv is None else argv)
    host = argv[0] if argv else "antinode.local"
    routing, eng, snap = fetch(host)
    diffs = differences(routing, eng, snapshot=snap)
    for line in diffs:
        print("DIFF  " + line)
    if not diffs:
        print("the running engines match the configured routing")
    extra = notes(routing, eng)
    if extra:
        print("\nexpected differences (the measurement's trims and delays, folded in):")
        for line in extra:
            print("  " + line)
    return 1 if diffs else 0
