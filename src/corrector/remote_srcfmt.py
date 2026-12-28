"""Follow the programme's actual channel layout, and re-route when it changes.

Split out of `remote.py`. The routing is built for a channel layout, but the programme's layout
changes while the system runs -- a stereo album after a 5.1 film -- and a 2.0 programme played
through a 5.1 routing gets the centre folded into the fronts.

**The belief about what the engine is routed for is a CACHE, and it goes stale silently.** Every
path that (re)starts playback rebuilds the mixer from the STORED routing, which is the full one, so
the narrowing is gone from the engine while the cache still says it is in force. Two things guard
that: `STATE.forget_format()` on each such path, and `_FORMAT_REASSERT_S` re-asserting periodically
for the paths nobody remembered to annotate.

**State is committed after the engine has taken it, never before.** `tests/test_sync.py` asserts
the order, because committing first means the cache claims a narrowing the engine refused.
"""
from __future__ import annotations

from .remote_base import _measuring
from .remote_play import _reroute_mixer_only
from .remote_telemetry import _input_levels
from .service_engine import PLAY
from .service_state import STATE

#: How often a narrowed routing is re-asserted even when nothing changed.
#:
#: Belt and braces for the desync this cache is exposed to: every path that (re)starts playback --
#: the boot resume, the watchdog recovery, a profile change, a desktop /api/start -- rebuilds the
#: engine's mixer from the STORED routing, which is the FULL one. The narrowing is then gone from
#: the engine while this cache still says it is in force, so nothing re-applies it and a 2.0
#: programme silently gets the centre folded back into the fronts. `STATE.forget_format()` covers the
#: paths we know about; this covers the ones we forget to annotate later.
_FORMAT_REASSERT_S = 30.0


def _follow_programme_format() -> str:
    """Re-route to the channels the programme is actually using. What changed, for the log.

    The routing is built for a channel layout, but the programme's layout changes while the system
    plays: a 5.1 film ends and a 2.0 stream starts. A 5.1 routing keeps every send it had, and
    because most decoders DERIVE a centre from 2.0 material, the fronts go on receiving
    `L + C(-3 dB)` where C already contains L+R -- the stereo image collapses toward mono.

    Reads the levels from the BUS, via `busmeter`, and NOT from the engine. The engine reports
    per-input capture RMS anyway for the meters, so reading it looks free; it is circular instead.
    CamillaDSP measures only the channels its pipeline consumes, so the moment this narrows the
    mixer, the inputs it dropped read exact digital zero however loud they really are -- and the
    evidence needed to widen again has been destroyed by the narrowing. Measured with a 5.1 film
    playing: the bus carried C at -20.9 dBFS and the rears at -35.6 and -37.7, and the engine
    reported -1000 for all three. It could not have widened again at any point.

    The decision itself is `srcformat.Tracker`: immediate to widen, slow to narrow, and asymmetric
    on purpose -- a 5.1 mix with silent surrounds right now is still a 5.1 mix, while switching on
    every quiet scene would be a config swap the listener can hear.

    Applies as a config hot-swap on the standing chain, so nothing is opened and the programme does
    not stop. The stored routing is NEVER touched: this is a view of it for the programme currently
    playing, and the user's own routing has to survive the film ending.
    """
    from . import hardware, srcformat
    import time as _t
    if not STATE.want_playback or _measuring() or not PLAY.primary.running():
        return ""
    cfg = hardware.load()
    if not getattr(cfg, "enabled", False) or int(cfg.inputs) < 3:
        return ""                      # a stereo input has no wider layout to fall back from
    # A source that DECLARES its layout does not get it guessed at. docs/agent-todo.md F14.
    #
    # Measured 2026-09-19: three seconds after an engine start, with the servo stuck at 2026
    # against a target of 512 -- a stream that was not running -- this decided "programme is 5.0"
    # off the levels, built a routing for it, widened to 5.1 two minutes later and rebuilt again
    # on the watchdog's restart. Three audible reconfigurations, reported by the listener as the
    # audio flipping between front and rear. The decoder knew it was 5.1 before the first one.
    #
    # Checked BEFORE the levels, not after, and that ordering is the point: `_input_levels` has
    # its own failure mode (F14's note on the bus meter dying and the engine reporting exact zero
    # for every input the mixer dropped, which closes the loop that would widen again). A declared
    # layout must not be reachable only when the instrument it replaces is healthy.
    from . import direct as _direct
    # The declaration is a CEILING, not an answer. This replaced the level tracker outright at
    # first, and that was too strong: a television wrapping stereo music in a 5.1 AC-3 stream
    # declares 5.1 honestly, so the routing could never narrow and the fronts kept a centre send
    # for a programme with nothing in the centre. Measured 2026-09-20 on 2.0 music through this
    # television: FL -23.2, FR -22.0, C -94.6, LFE -1000, RL -95.3, RR -94.3 -- 25 dB below
    # SILENT_DBFS on everything but the pair, with the hint still reading 6.
    #
    # The bitstream says how wide the CONTAINER is; the levels say what is in it. Both are true
    # and they are answers to different questions. So: seed the tracker from the declaration, let
    # the levels narrow within it on the slow timer, and never let anything widen past it.
    declared = srcformat.declared_active(int(cfg.inputs)) if _direct.owns_the_bus() else None
    levels = _input_levels()
    if declared is None and not levels:
        return ""
    if STATE.format is None or STATE.format.n != int(cfg.inputs):
        STATE.format = srcformat.Tracker(int(cfg.inputs))
        STATE.format_active = None
        STATE.format_declared = None
    now = _t.monotonic()
    if declared is None:
        STATE.format_declared = None
    elif declared != STATE.format_declared:
        # A new container: start from its full width so the first reading cannot decide the layout
        # off a stream that is not running yet, which is what produced three audible rebuilds on
        # 2026-09-19.
        STATE.format.assume(declared, now)
        STATE.format_declared = set(declared)

    if levels:
        # Drive off the tracker's CURRENT view, not off its change-return. `update()` reports "this
        # moved" exactly once, so acting on that and then failing to apply it lost the change for
        # good: the next tick saw no change, compared equal, and the engine kept the old mixer
        # forever while this believed it had switched. Comparing states instead retries itself.
        STATE.format.update(levels, now)
    want = set(STATE.format.active)
    if declared is not None:
        want &= declared            # nothing may be routed that the container does not carry
    if getattr(cfg, "surround_steer", False) and (want & {4, 5}):
        want |= {6, 7}              # antinode-steer synthesizes RL/RR on ch 6-7 from SL/SR (4-5)
    stale = (STATE.format_active is not None and len(STATE.format_active) < int(cfg.inputs)
             and now - STATE.format_at >= _FORMAT_REASSERT_S)
    if want == STATE.format_active and not stale:
        return ""

    roles = {i: cfg.input_role(i) for i in range(cfg.inputs)}
    name = srcformat.describe(want, roles)

    # The owner may map a programme WIDTH to a profile (mode.json `width_profiles`), so film and
    # music can have different realizations of the same target. See `direct.profile_for_width`.
    #
    # Engaged BEFORE the mixer re-route, not after, and that ordering is the whole of the care
    # here: `_play` rebuilds the chain from the STORED routing, so a profile engaged afterwards
    # would throw the narrowing away and leave the fronts folding a centre back in until
    # `_FORMAT_REASSERT_S` noticed thirty seconds later. Doing it first means the re-route below
    # lands on the new chain in the same tick.
    profile_note = ""
    from . import remote_profiles as _rp, direct as _d
    # The OWNER's selection, from engaged.json -- the thing a substitution defaults back to and
    # must never overwrite.
    owner_profile = str((_rp._load_engaged() or {}).get("profile") or "")
    # Recorded before anything is engaged, so the direct-mode follower -- which runs first on the
    # next tick -- composes the same answer instead of undoing this one.
    STATE.programme_label = name
    if owner_profile:
        # `wanted_profile`, not `profile_for_width`: the optical input's latency substitution
        # outranks the width rule, and there is exactly one place that says so. Compared against
        # `running_profile`, the FACT, not against a memo of what this rule last did -- that memo
        # stayed "FIR" for fifteen minutes on 2026-09-27 after another path had put the engine
        # back on the owner's profile, so this never re-engaged.
        wanted_profile = _d.wanted_profile(owner_profile, name)
        if wanted_profile != (STATE.running_profile or owner_profile):
            from . import remote_play
            r = remote_play._play(wanted_profile, cfg.playback_device,
                                  remember=False)
            if r.get("error"):
                # Not fatal: the correction the owner chose keeps playing. But it must be said --
                # a silent fallback here is "the music sounds different and nothing explains it".
                from .swallowed import swallowed
                swallowed("remote_srcfmt.width_profile",
                          RuntimeError(f"programme is {name} and mode.json asks for "
                                       f"{wanted_profile!r}: {r['error']}"))
            else:
                STATE.format_active = None        # the chain is new; re-assert the narrowing
                profile_note = f"; profile -> {wanted_profile!r}"

    err = PLAY.reroute(cfg.for_active_inputs(want), _reroute_mixer_only)
    if err:
        return f"could not follow the programme format: {err}"
    # Committed only now that the engine has actually taken it.
    changed = want != STATE.format_active
    STATE.format_active, STATE.format_at = set(want), now
    if not changed:
        return ""                      # a silent re-assert; nothing to tell the user about
    # `want`, not `active`: this said `sorted(active)` from the day the feature landed, and
    # `active` is not a name in this function. Every successful format change raised NameError
    # here, and `run`'s loop swallows it -- so the re-route happened (the state above is committed
    # before this line) and the appliance simply never said so. A quiet log proving nothing, again.
    return (f"programme is {name} (inputs "
            + ", ".join(roles.get(i) or str(i + 1) for i in sorted(want)) + ")" + profile_note)


def _driven_outputs(cfg) -> set:
    """The logical outputs the programme is actually driving: {strip.out}.

    Counted from the routing VARIANT the format follower applied -- strips it leaves with a send,
    not muted, radiating into the room. A 2.0 source drives the sub as well as the pair, because the
    sub is derived from the mains rather than sent. One owner: `_programme_state`'s "driving 2.1"
    and the panel's lit speakers both come from here, so they cannot disagree.
    """
    act = set(STATE.format_active) if STATE.format_active else set()
    var = cfg.for_active_inputs(act) if act else cfg
    return {int(st.out) for st in var.strips if st.sends and not st.mute and st.acoustic}


def _programme_state() -> dict:
    """{'name', 'inputs', 'routing'} -- the layout playing, vs the one the routing describes."""
    from . import hardware, srcformat
    try:
        cfg = hardware.load()
        roles = {i: cfg.input_role(i) for i in range(cfg.inputs)}
        act = sorted(STATE.format_active) if STATE.format_active else []
        # Only inputs the user has ASSIGNED a role. Counting the card's spare hardware inputs
        # made a 5.1 routing describe itself as "8 channel(s)", which is true of the card and
        # useless about the system.
        named = {i for i in range(cfg.inputs)
                 if roles.get(i) in srcformat.INPUT_ROLE_SET}
        full = srcformat.describe(named or set(range(cfg.inputs)), roles)
        # The layout ACTUALLY BEING DRIVEN, counted from the strips the variant leaves with a
        # source. That is the number the listener wants -- "is this playing 2.1 or 5.1" -- and it
        # is not the same as the source's layout: a 2.0 source drives 2.1, because the sub is
        # derived from the mains rather than sent.
        driven = _driven_outputs(cfg)
        live = [st for st in cfg.strips if int(st.out) in driven]
        mains = sum(1 for st in live if st.role != "sub")
        subs = sum(1 for st in live if st.role == "sub")
        allm = sum(1 for st in cfg.strips if st.acoustic and st.role != "sub")
        alls = sum(1 for st in cfg.strips if st.acoustic and st.role == "sub")
        return {"name": srcformat.describe(set(act), roles) if act else "",
                "inputs": [roles.get(i) or str(i + 1) for i in act],
                "routing": full,
                "playing": f"{mains}.{subs}",
                "full": f"{allm}.{alls}",
                "speakers": len(live),
                # Narrowed means FEWER SPEAKERS ARE DRIVEN than the routing has, which is the
                # only thing a listener can act on. It used to compare input counts, so a 5.0
                # source on an 8-input card read as narrowed even though every speaker was
                # playing -- the UI would then say "4.1 is narrowed to 4.1".
                "narrowed": f"{mains}.{subs}" != f"{allm}.{alls}"}
    except Exception:
        return {}

