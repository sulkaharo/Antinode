"""Command-line entry point.

    python -m corrector.cli list-devices
    python -m corrector.cli measure --out "MacBook" --in "UMIK" --channels 2 \
        --active 0 1 --duration 8 --cal umik.txt -o room.npz
"""

from __future__ import annotations

import argparse
import json
import os

import numpy as np

from .sweep import make_sweep


def _cmd_list_devices(_args) -> None:
    from .measure import list_devices

    print(list_devices())


def _cmd_measure(args) -> None:
    from .measure import find_device, measure_positions

    out_dev = find_device(args.out, "output")
    in_dev = find_device(args.inp, "input")
    print(f"output: [{out_dev}]  input: [{in_dev}]")

    sweep = make_sweep(f1=args.f1, f2=args.f2, duration=args.duration, fs=args.fs)
    groups = [[c] for c in args.active]
    if args.mixed and len(args.active) >= 2:
        groups.append(list(args.active))
    per_pos, arrivals = measure_positions(
        sweep,
        out_device=out_dev,
        in_device=in_dev,
        n_out_channels=args.channels,
        groups=groups,
        n_positions=args.positions,
        ir_seconds=args.ir_seconds,
    )

    def _key(gi, pos):
        chans = groups[gi]
        return f"ir_c{chans[0]}_p{pos}" if len(chans) == 1 else f"ir_mix_p{pos}"

    payload = {"fs": args.fs, "positions": args.positions,
               "channels": np.array(args.active)}
    for gi, chans in enumerate(groups):        # per-channel arrivals for time alignment
        if len(chans) == 1 and gi in arrivals:
            payload[f"arrival_c{chans[0]}"] = np.array(arrivals[gi])
    for pos, gidict in per_pos.items():
        for gi, ir in gidict.items():
            payload[_key(gi, pos)] = ir
        peaks = {gi: int(np.argmax(np.abs(ir))) / args.fs * 1e3 for gi, ir in gidict.items()}
        print(f"  position {pos}: peaks(ms) " +
              " ".join(f"{'+'.join(map(str, groups[gi]))}={t:.2f}" for gi, t in peaks.items()))
    if args.cal:
        payload["cal_path"] = np.array(args.cal)
    np.savez(args.output, **payload)
    print(f"saved {args.output}")


def _cmd_design(args) -> None:
    import os

    from .design import design_channel
    from .export import (save_corrections, build_config, write_config,
                         inter_channel_align, headroom_volumes)
    from . import targets
    target_fn = targets.target_fn(args.target)

    data = np.load(args.room, allow_pickle=False)
    fs = int(data["fs"])
    channels = sorted({int(k.split("_c")[1].split("_p")[0])
                       for k in data.files if k.startswith("ir_c")})

    cal = None
    cal_path = args.cal or (str(data["cal_path"]) if "cal_path" in data.files else None)
    if cal_path:
        from .calibration import load_umik
        cal = load_umik(cal_path)
        print(f"using mic calibration: {cal_path}")

    def _band_dev(freqs, curve_db, target_db, lo, hi):
        m = (freqs >= lo) & (freqs <= hi)
        return float(np.std((curve_db - target_db)[m]))

    corrections = {}
    for ch in channels:
        irs = [data[k] for k in data.files if k.startswith(f"ir_c{ch}_p")]
        corr = design_channel(
            irs, fs, taps=args.taps, excess=not args.no_excess, cal=cal,
            target_fn=target_fn,
            protect_f=args.protect_f, robust_var_k=args.robust_var_k,
            smooth_lo=args.smooth_lo, smooth_hi=args.smooth_hi,
            excess_f_hi=args.excess_fhi, excess_cycles=args.excess_cycles,
            max_boost_db=args.max_boost, strength=args.strength, f_hi=args.curtain,
        )
        corrections[ch] = corr
        tgt = target_fn(corr.freqs)
        print(f"  channel {ch}: {len(irs)} positions, {corr.taps} taps, "
              f"{corr.latency_samples / fs * 1e3:.0f} ms latency")
        for name, lo, hi in (("20-200Hz", 20, 200), ("200-2kHz", 200, 2000),
                             ("2k-20kHz", 2000, 20000)):
            before = _band_dev(corr.freqs, corr.measured_db, tgt, lo, hi)
            after = _band_dev(corr.freqs, corr.predicted_db, tgt, lo, hi)
            print(f"      {name:>9}: deviation {before:4.1f} -> {after:4.1f} dB "
                  f"(mean correction weight {np.mean(corr.weight[(corr.freqs>=lo)&(corr.freqs<=hi)]):.2f})")

    files = save_corrections(args.out_dir, corrections)

    # inter-channel level match + time alignment
    arrivals = {ch: int(data[f"arrival_c{ch}"]) for ch in channels
                if f"arrival_c{ch}" in data.files}
    gains, delays = inter_channel_align(corrections, fs, arrivals or None)
    if any(abs(g) > 0.1 for g in gains.values()) or any(d > 0.05 for d in delays.values()):
        print("  inter-channel: " + " ".join(
            f"ch{ch} {gains.get(ch,0):+.1f}dB/{delays.get(ch,0):.2f}ms" for ch in channels))

    bass = None
    if args.sub_channel is not None:
        mains = [c for c in channels if c != args.sub_channel]
        bass = {"crossover_hz": args.crossover, "sub_channel": args.sub_channel,
                "main_channels": mains, "sub_from": mains,
                "sub_gain_db": args.sub_gain, "sub_delay_ms": args.sub_delay}
    loudness = ({"reference_level": args.loudness_ref, "low_boost": args.loudness_bass,
                 "high_boost": args.loudness_treble} if args.loudness else None)
    cvol, _, headroom = headroom_volumes(corrections)
    if headroom > 0.1:
        print(f"  headroom: −{headroom:.1f} dB baked into volume to prevent clipping")
    cfg = build_config(
        fs=fs, out_channels=args.out_channels, corr_files=files,
        capture_device=args.capture, playback_device=args.playback, bass=bass,
        channel_gains=gains, channel_delays=delays, loudness=loudness,
        volume_db=cvol,
    )
    cfg_path = os.path.join(args.out_dir, "camilla.yml")
    write_config(cfg_path, cfg)
    print(f"wrote {len(files)} FIR wavs and {cfg_path}")


def _cmd_passthrough(args) -> None:
    from .export import build_config, write_config

    cfg = build_config(
        fs=args.fs, out_channels=args.out_channels, corr_files={},
        capture_device=args.capture, playback_device=args.playback,
    )
    write_config(args.output, cfg)
    print(f"wrote passthrough config {args.output}\n"
          f"  run:   camilladsp {args.output}\n"
          f"  then set macOS system output to '{args.capture}' and play music.")


def _cmd_remote(args) -> None:
    from .remote import run
    run(port=args.port, capture=args.capture or "", playback=args.playback or "",
        lan=bool(args.lan), tap_capture=args.tap_capture or "",
        mqtt=getattr(args, "mqtt", "") or "",
        mqtt_user=getattr(args, "mqtt_user", "") or "",
        mqtt_pass=getattr(args, "mqtt_pass", "") or "")


def _cmd_discover(args) -> None:
    """List Antinode playback hosts on this network."""
    from .discover import find_agents
    hosts = find_agents(port=args.port, timeout=args.timeout)
    if not hosts:
        print("no Antinode hosts found.\n"
              "  - is `corrector remote` running on the Pi?\n"
              "  - same network and subnet? broadcast probes do not cross routers\n"
              "  - otherwise use the address directly: --host 192.168.1.x")
        raise SystemExit(1)
    for h in hosts:
        state = h.get("running") or "idle"
        print(f"{h['address']:<28} {h.get('hostname', '?'):<16} "
              f"v{h.get('version', '?')}  {state}  "
              f"{h.get('profiles', 0)} profiles")


def _cmd_export(args) -> None:
    import os
    from . import store, export
    corrections, _ = store.load_profile(args.profile)
    if args.format == "wav":
        export.export_fir_wav(args.output, corrections)
    elif args.format == "apo":
        export.export_equalizer_apo(args.output, corrections,
                                    os.path.dirname(args.output) or ".")
    elif args.format == "zip":
        store.export_profile_zip(args.profile, args.output)
    print(f"exported profile '{args.profile}' as {args.format} -> {args.output}")


def _cmd_gui(args) -> None:
    from . import web_app
    web_app.run(port=args.port, open_window=not args.web)


def _cmd_push(args) -> None:
    """Send a locally-designed profile to a playback host (e.g. a Pi) over HTTP.

    Uploads the profile zip to the host's built-in web remote, which imports it and
    (with --play) engages it immediately. No SSH keys, no remote paths: the Pi keeps
    its own device settings, so the same profile works regardless of what the
    calibrating machine was plugged into."""
    from . import store
    from .remote import push_profile
    if args.profile not in store.list_profiles():
        print(f"no such profile '{args.profile}'. have: {', '.join(store.list_profiles())}")
        raise SystemExit(1)
    target = args.host
    if not target:
        from .discover import find_agents
        hosts = find_agents(port=args.port)
        if not hosts:
            print("no Antinode host found - give one with --host, or run "
                  "`corrector discover` to see what is reachable")
            raise SystemExit(1)
        if len(hosts) > 1:
            print("several hosts found; name one with --host:")
            for h in hosts:
                print(f"  {h['address']}  ({h.get('hostname', '?')})")
            raise SystemExit(1)
        target = hosts[0]["address"]
        print(f"found {target} ({hosts[0].get('hostname', '?')})")
    msg = push_profile(args.profile, target, port=args.port, play=args.play)
    print(msg)
    if "failed" in msg:
        raise SystemExit(1)


def _cmd_play(args) -> None:
    """Headless boot-to-playback (Raspberry Pi appliance mode)."""
    import signal
    import sys
    import time
    from . import store
    from .runtime import LocalRuntime

    rt = LocalRuntime()
    mode = args.mode or "corrected"
    if mode == "passthrough":
        tp = rt.passthrough(output=args.playback or "")
    else:
        prof = args.profile or (store.list_profiles()[0] if store.list_profiles() else "")
        if not prof:
            print("no profile to play", file=sys.stderr)
            sys.exit(1)
        tp = rt.play(prof, output=args.playback or "")
    if tp.error:
        print(f"playback failed: {tp.error}", file=sys.stderr)
        sys.exit(1)
    stop = False

    def _sig(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    try:
        while not stop:
            time.sleep(0.5)
    finally:
        rt.stop()


def _cmd_mcp(args) -> None:
    from .mcp_server import serve_stdio
    serve_stdio(target=args.target)


from . import loudness as _loud  # noqa: E402


def main(argv=None) -> None:
    # This project prints arrows and dashes freely. On Windows a child process whose
    # stdout is a pipe or file gets cp1252, and the first non-ASCII print KILLS it with
    # UnicodeEncodeError — the background service died this way on its banner line, and
    # the GUI then waited 12 s for a service that was already dead. Harmless elsewhere:
    # macOS and Linux are UTF-8 already; errors="replace" keeps even exotic terminals alive.
    import sys
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    p = argparse.ArgumentParser(prog="corrector")
    sub = p.add_subparsers(required=True)

    p_list = sub.add_parser("list-devices", help="show audio devices")
    p_list.set_defaults(func=_cmd_list_devices)

    p_meas = sub.add_parser("measure", help="play sweeps and capture IRs")
    p_meas.add_argument("--out", required=True, help="output device name substring")
    p_meas.add_argument("--in", dest="inp", required=True, help="input device (UMIK)")
    p_meas.add_argument("--channels", type=int, default=2, help="output channel count")
    p_meas.add_argument("--active", type=int, nargs="+", default=[0, 1],
                        help="output channels to sweep, e.g. 0 1 for stereo")
    p_meas.add_argument("--duration", type=float, default=8.0)
    p_meas.add_argument("--f1", type=float, default=15.0)
    p_meas.add_argument("--f2", type=float, default=20_000.0)
    p_meas.add_argument("--fs", type=int, default=48_000)
    p_meas.add_argument("--ir-seconds", type=float, default=0.5)
    p_meas.add_argument("--positions", type=int, default=1,
                        help="number of mic positions (prompts to reposition)")
    p_meas.add_argument("--mixed", action="store_true",
                        help="also measure all active channels together (L+R sum)")
    p_meas.add_argument("--cal", help="UMIK-1 calibration file path")
    p_meas.add_argument("-o", "--output", default="room.npz")
    p_meas.set_defaults(func=_cmd_measure)

    p_des = sub.add_parser("design", help="design correction FIRs + CamillaDSP config")
    p_des.add_argument("room", help="room.npz from `measure`")
    p_des.add_argument("--out-dir", default="filters")
    p_des.add_argument("--taps", type=int, default=16384)
    from . import targets as _t
    p_des.add_argument("--target", choices=_t.names(), default=_t.DEFAULT,
                       help="in-room target curve")
    p_des.add_argument("--no-excess", action="store_true",
                       help="magnitude-only (skip excess-phase correction)")
    p_des.add_argument("--excess-fhi", type=float, default=500.0,
                       help="upper frequency for excess-phase (mixed-phase) correction (Hz)")
    p_des.add_argument("--excess-cycles", type=float, default=3.0,
                       help="bass FDW window in periods (higher = fuller LF phase correction)")
    p_des.add_argument("--protect-f", type=float, default=35.0,
                       help="no boost below this freq (excursion protection)")
    p_des.add_argument("--max-boost", type=float, default=6.0, help="max boost dB")
    p_des.add_argument("--strength", type=float, default=1.0,
                       help="correction strength 0..1 (1 = full)")
    p_des.add_argument("--curtain", type=float, default=20000.0,
                       help="correct only below this frequency (Hz)")
    p_des.add_argument("--robust-var-k", type=float, default=0.05,
                       help="how strongly inter-seat disagreement regularizes correction")
    p_des.add_argument("--smooth-lo", type=float, default=12.0,
                       help="bass smoothing (1/N octave; larger = finer, catches modes)")
    p_des.add_argument("--smooth-hi", type=float, default=1.0,
                       help="treble smoothing (1/N octave)")
    p_des.add_argument("--cal", help="override UMIK-1 calibration path")
    p_des.add_argument("--out-channels", type=int, default=2)
    p_des.add_argument("--capture", default="BlackHole 2ch")
    p_des.add_argument("--playback", default="2x4 HD")
    p_des.add_argument("--loudness", action="store_true",
                       help="add CamillaDSP dynamic equal-loudness compensation (tracks main volume)")
    p_des.add_argument("--loudness-ref", type=float, default=-20.0,
                       help="volume (dB) above which no loudness boost is applied")
    p_des.add_argument("--loudness-bass", type=float, default=_loud.LOW_BOOST,
                       help="max bass boost (dB) at low volume")
    p_des.add_argument("--loudness-treble", type=float, default=_loud.HIGH_BOOST,
                       help="max treble boost (dB) at low volume")
    p_des.add_argument("--sub-channel", type=int, default=None,
                       help="output channel index for the sub (enables bass mgmt)")
    p_des.add_argument("--crossover", type=float, default=80.0)
    p_des.add_argument("--sub-gain", type=float, default=-6.0)
    p_des.add_argument("--sub-delay", type=float, default=0.0)
    p_des.set_defaults(func=_cmd_design)

    p_pass = sub.add_parser("passthrough",
                            help="write a no-correction CamillaDSP config to test the chain")
    p_pass.add_argument("--capture", default="BlackHole 2ch")
    p_pass.add_argument("--playback", default="2x4 HD")
    p_pass.add_argument("--out-channels", type=int, default=2)
    p_pass.add_argument("--fs", type=int, default=48_000)
    p_pass.add_argument("-o", "--output", default="passthrough.yml")
    p_pass.set_defaults(func=_cmd_passthrough)

    p_play = sub.add_parser("play", help="headless boot-to-playback (Raspberry Pi appliance)")
    p_play.add_argument("--profile", help="correction profile to engage (default: last active)")
    p_play.add_argument("--mode", choices=["corrected", "passthrough"], default=None,
                        help="default: resume the last mode, else corrected")
    p_play.add_argument("--capture", help="capture device name (loopback carrying app audio)")
    p_play.add_argument("--playback", help="output device name")
    p_play.set_defaults(func=_cmd_play)

    p_push = sub.add_parser("push", help="upload a profile to a playback host (Pi) over HTTP")
    p_push.add_argument("profile", help="local profile name to send")
    p_push.add_argument("--host", help="host running the remote, e.g. antinode.local. "
                                       "Omit to discover it on the network.")
    p_push.add_argument("--port", type=int, default=8080, help="remote port (default 8080)")
    p_push.add_argument("--play", action="store_true", help="engage it immediately on arrival")
    p_push.set_defaults(func=_cmd_push)

    p_rem = sub.add_parser("remote", help="phone-friendly web remote for playback control")
    p_rem.add_argument("--port", type=int, default=8080)
    p_rem.add_argument("--capture", help="program source device (default: the platform "
                                         "loopback; on a Pi with analog in, the ADC)")
    p_rem.add_argument("--playback", help="output device to prefer when none is requested")
    p_rem.add_argument("--tap-capture", dest="tap_capture",
                       help="device for the live spectrum tap when it must differ from --capture "
                            "(the loopback tee gives the engine and the tap separate fanout "
                            "subdevices, e.g. --capture hw:Loopback,1,1 --tap-capture "
                            "hw:Loopback,1,2). Defaults to --capture.")
    p_rem.add_argument("--lan", action="store_true",
                       help="accept connections from other devices (phone remote, a desktop "
                            "driving this Pi). Off by default: the API has no authentication, "
                            "so anything that can reach it can control playback.")
    p_rem.add_argument("--mqtt", default="",
                       help="MQTT broker for Home Assistant discovery, host[:port]. Omitted, the "
                            "conventional .local names are tried; 'off' disables it entirely.")
    p_rem.add_argument("--mqtt-user", dest="mqtt_user", default="",
                       help="broker username (or $ANTINODE_MQTT_USER)")
    p_rem.add_argument("--mqtt-pass", dest="mqtt_pass", default="",
                       help="broker password (or $ANTINODE_MQTT_PASS -- prefer the environment, "
                            "so it is not in the process list)")
    p_rem.set_defaults(func=_cmd_remote)

    p_disc = sub.add_parser("discover", help="find Antinode playback hosts on this network")
    p_disc.add_argument("--port", type=int, default=8080)
    p_disc.add_argument("--timeout", type=float, default=1.0)
    p_disc.set_defaults(func=_cmd_discover)

    p_exp = sub.add_parser("export", help="export a saved profile to another format")
    p_exp.add_argument("profile")
    p_exp.add_argument("--format", choices=["wav", "apo", "zip"], default="wav")
    p_exp.add_argument("-o", "--output", required=True)
    p_exp.set_defaults(func=_cmd_export)

    p_gui = sub.add_parser("gui", help="launch the Antinode Studio UI (native window by default)")
    p_gui.add_argument("--port", type=int, default=8765)
    p_gui.add_argument("--web", action="store_true",
                       help="serve over HTTP without opening a native window")
    p_gui.add_argument("--imgui", action="store_true",
                       help="launch the legacy Dear ImGui desktop UI (imgui-bundle)")
    p_gui.set_defaults(func=_cmd_gui)

    p_mcp = sub.add_parser("mcp", help="run Antinode's read-only MCP server over stdio")
    p_mcp.add_argument("--target", default=None,
                       help="optional remote Antinode host (e.g. antinode.local:8080)")
    p_mcp.set_defaults(func=_cmd_mcp)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
