"""Guards for the Raspberry Pi install and deploy scripts.

These cannot be run here -- they provision a Pi and rsync over SSH -- so the tests check the
things that silently rot: a service that no longer starts the right command, a deploy that
stops excluding the venv (and so ships an x86 environment to an ARM box), a version pin that
drifts. Shell `bash -n` catches syntax; this catches meaning.
"""
import re
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _bash_can_parse():
    """True only if a real bash that can `-n` a script is on PATH.

    On Windows the `bash` on PATH is often the WSL stub, which exits nonzero with an empty
    stderr when no distribution is installed -- so `bash -n` fails with nothing to explain
    it, which is exactly how the CI EXE build broke. Any test that shells out to `bash -n`
    must gate on this, or it asserts on the host's bash setup rather than on our scripts.
    """
    try:
        probe = subprocess.run(["bash", "-c", "echo ok"], capture_output=True,
                               text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0 and "ok" in probe.stdout


def test_the_scripts_exist_and_are_executable():
    for rel in ("linux/pi-setup.sh", "linux/pi-deploy.sh", "linux/tee-rebuild.sh",
                "linux/pi-apply.sh", "linux/piolib-setup.sh", "linux/toslink-record.sh",
                "linux/antinode-remote.service"):
        p = os.path.join(ROOT, rel)
        assert os.path.isfile(p), f"missing {rel}"
    for rel in ("linux/pi-setup.sh", "linux/pi-deploy.sh", "linux/tee-rebuild.sh",
                "linux/pi-apply.sh", "linux/piolib-setup.sh", "linux/toslink-record.sh"):
        assert os.access(os.path.join(ROOT, rel), os.X_OK), f"{rel} is not executable"


def test_the_shell_parses():
    """bash -n on each script -- a syntax error would only surface on the Pi otherwise.

    Skipped where no working bash exists. On Windows the `bash` on PATH may be the WSL
    stub, which exits nonzero with an empty stderr when no distribution is installed --
    which is how this test failed on CI while saying nothing at all.
    """
    if not _bash_can_parse():
        print("  (skipped: no working bash on this machine)")
        return
    # Relative path with forward slashes and cwd=ROOT, not os.path.join: Git Bash
    # mangles a backslashed W:\-style absolute argument, and WSL cannot see it at all.
    for rel in ("linux/pi-setup.sh", "linux/pi-deploy.sh", "linux/tee-rebuild.sh",
                "linux/pi-apply.sh", "linux/piolib-setup.sh", "linux/toslink-record.sh"):
        r = subprocess.run(["bash", "-n", rel], cwd=ROOT,
                           capture_output=True, text=True)
        assert r.returncode == 0, f"{rel}: {r.stderr}"


def test_remote_service_starts_the_remote_command_on_the_lan():
    """The whole point of this unit is a LAN-reachable control API. If ExecStart drifts off
    `remote --lan`, the Pi boots into something a laptop cannot drive."""
    unit = _read("linux/antinode-remote.service")
    exec_line = next((l for l in unit.splitlines() if l.startswith("ExecStart=")), "")
    assert "corrector.cli remote" in exec_line, exec_line
    assert "--lan" in exec_line, "the service must expose the API on the LAN"
    assert "[Install]" in unit and "WantedBy=multi-user.target" in unit, (
        "without an [Install] section systemctl enable does nothing")
    # It plays audio at boot, so it must wait for the sound devices to exist.
    assert "sound.target" in unit


def test_the_installers_install_the_units_they_do_not_rewrite_them():
    """Every systemd unit has exactly ONE definition in this repo.

    Both installers used to write their own copy from a heredoc, so each unit existed twice -- and
    the copy a fresh appliance received was the one nobody edits. They had already drifted (the
    repo's remote unit was missing AmbientCapabilities), and it hid a real regression: the tee's
    scheduling fix went into the repo unit, so an appliance built by the installer would have kept
    the warbling one. The installers now substitute only what differs per machine.
    """
    for script, unit in (("linux/pi-setup.sh", "linux/antinode-remote.service"),
                         ("linux/airplay-setup.sh", "linux/antinode-tee.service")):
        setup, name = _read(script), unit.rsplit("/", 1)[-1]
        assert name in setup, f"{script} must install {name}"
        assert 's|^User=pi$|User=' in setup, f"{script} must substitute the real user"
    for script in ("linux/pi-setup.sh", "linux/airplay-setup.sh"):
        body = _read(script)
        assert "UNITEOF" not in body and "TEEEOF" not in body, (
            f"{script} writes its own copy of a unit that is already committed")


def test_setup_grants_the_low_port_capability_for_the_browser_remote():
    """The phone remote is served on port 80 too (http://<host> with no :8080), and a non-root
    service cannot bind a port below 1024 without this capability. remote.run degrades if it is
    absent, but the appliance should have it so the browser convenience actually works."""
    # Asserted on the UNIT, which is what pi-setup installs. It used to be asserted on the
    # installer's own heredoc copy -- and the repo unit, the one the docs tell you to cp by hand,
    # had quietly lost the line.
    assert "AmbientCapabilities=CAP_NET_BIND_SERVICE" in _read("linux/antinode-remote.service")
    remote = _read("src/corrector/remote.py")
    assert "port 80" in remote and ", 80), Handler" in remote, (
        "remote.run must also listen on port 80 when shared")


def test_setup_installs_the_deps_the_audio_stack_needs():
    """Miss libportaudio2 or libsndfile1 and capture/playback fail at runtime with an import
    error, not at install time -- so the list is asserted here."""
    setup = _read("linux/pi-setup.sh")
    for pkg in ("libportaudio2", "libsndfile1", "python3-dev"):
        assert pkg in setup, f"pi-setup does not install {pkg}"
    # It must fetch the engine ahead of first Play, and generate a service with the real
    # user/path rather than the committed /home/pi template.
    assert "ensure_engine" in setup
    assert "systemctl enable" in setup


def test_setup_generates_the_service_with_the_real_user_and_path():
    """A Pi cloned somewhere other than /home/pi, or running as a non-pi user, must still get
    a correct unit -- the committed template's /home/pi is only a fallback."""
    setup = _read("linux/pi-setup.sh")
    # The installer no longer writes the unit; it substitutes the machine-specific parts of the
    # committed one. Every path the template hard-codes must be covered by a substitution, or the
    # installed unit names a user or a directory that does not exist on this machine.
    assert 's|^User=pi$|User=$USER_NAME|' in setup, "the real user must be substituted in"
    assert 's|/home/pi/corrector|$ROOT|g' in setup, "the real clone path must be substituted in"
    unit = _read("linux/antinode-remote.service")
    assert "User=pi" in unit and "/home/pi/corrector" in unit, (
        "the template must carry the strings the installer substitutes, or it silently does nothing")
    assert "/home/pi/corrector/.venv/bin/python -m corrector.cli remote" in unit


def test_deploy_never_ships_the_venv_or_git():
    """rsyncing the Mac's .venv to an ARM Pi would ship x86/arm64-mac binaries that cannot
    run there; shipping .git is just waste. Both must stay excluded, and --delete must be
    present or removed files linger on the Pi."""
    deploy = _read("linux/pi-deploy.sh")
    assert "rsync" in deploy and "--delete" in deploy
    for excl in (".venv", ".git", "__pycache__"):
        assert f"'{excl}'" in deploy or f'"{excl}"' in deploy, f"deploy does not exclude {excl}"
    # The Pi's own live config and captures must never be overwritten from the dev machine.
    assert "filters" in deploy, "deploy must not clobber the Pi's filters/ directory"
    # It restarts the service it deployed, and surfaces a failure rather than reporting success.
    # Both now live in linux/pi-apply.sh -- see test_the_deploy_script_can_actually_reach_its_restart
    # for why the remote work stopped being an inline `bash -lc` block.
    apply_ = _read("linux/pi-apply.sh")
    assert "systemctl restart antinode-remote" in apply_
    assert "journalctl" in apply_


def test_deploy_targets_are_overridable():
    """A second Pi, a different user or clone path must not require editing the script."""
    deploy = _read("linux/pi-deploy.sh")
    assert "ANTINODE_PI_HOST" in deploy
    assert "ANTINODE_PI_USER" in deploy
    assert "ANTINODE_PI_DIR" in deploy


def test_tee_source_encodes_its_load_bearing_facts():
    """The tee sits in the audio path; a well-meaning edit that drops one of these silently
    reintroduces a bug we already paid for. Guard the facts that are not obvious from the code."""
    c = _read("linux/antinode-tee.c")
    # soft-resample OFF + explicit start: with soft_resample=1 the plug layer breaks snd-aloop's
    # capture auto-start and readi blocks forever (silence). This cost an afternoon to find.
    assert "snd_pcm_start" in c, "must start the capture explicitly (snd-aloop won't auto-start)"
    # Soft resampling is per-DIRECTION, not a blanket setting, and both halves are load-bearing.
    # OFF for the capture: the plug layer it inserts breaks snd-aloop's auto-start and readi blocks
    # forever (measured). ON for an output: the source arbiter feeds this binary from a 44.1 kHz
    # AirPlay cable into a bus pinned to a DAC's 48 kHz, and plughw converts format but refuses to
    # convert rate unless asked -- "Rate doesn't match (requested 44100Hz, get 48000Hz)" once a
    # second forever, with the room silent and every process reporting itself healthy.
    assert "g_open_ch, g_open_rate, soft_resample, TEE_LATENCY_US" in c, (
        "set_params must take the direction's soft-resample choice, not hard-code one")
    assert "set_params(h, 1)" in c, "an OUTPUT may have to rate-convert"
    assert "set_params(h, 0)" in c or "soft-resample stays OFF for the CAPTURE" in c, (
        "the capture must not get a plug layer -- snd-aloop then never auto-starts")
    # The parameters are NEGOTIATED with the source, not configured: -r/-f/-c are preferences and
    # what the device accepts wins. Without this a source that relocks to another rate (an S/PDIF
    # input when the TV changes stream, AirPlay reconnecting) fails to open forever.
    assert "negotiate(" in c, "the tee must ask the device what it accepts"
    assert "snd_pcm_hw_params_test_format" in c and "snd_pcm_hw_params_get_rate_min" in c
    # ...and when the answer changes, the fan-outs have to be reopened to carry it, or they hand the
    # engines samples that are no longer what they are labelled.
    assert "reopening the fan-outs to match" in c
    # Up to 8 channels, so one glue covers 2ch AirPlay and multichannel Pi HATs.
    assert "MAXCH   8" in c or "MAXCH 8" in c, "must support up to 8 channels"
    # The buffer is sized for 4 bytes/sample; a wider format would overflow it.
    assert "physical_width(g_fmt) > 32" in c, "must reject formats wider than 32-bit"
    # Self-healing: retries opens and re-opens a lost capture rather than dying.
    assert "open_capture" in c and "reopening" in c, "must re-open a lost capture, not exit"
    # A consumer that is merely LATE must not be treated as one that is behind. Dropping on the
    # first -EAGAIN conflates the two, and at a short buffer that is a steady trickle of discarded
    # audio -- the warble. One bounded wait costs nothing when nothing is wrong and recovers the
    # ordinary case; the bound is what stops a genuinely stuck consumer stalling its siblings.
    assert "snd_pcm_wait(out[i], budget)" in c, (
        "a late consumer must get one bounded wait before its block is dropped")
    # ...and the budget must come from the DEVICE, and specifically from its BUFFER.
    #
    # This assertion has now been wrong twice in the same way, which is the interesting part. A
    # flat 4 ms constant expired before a 10 ms period could free anything -- a retry that never
    # retries. So it became two periods, 20 ms, and this guard pinned `per * 2`. That is still a
    # guess about the CONSUMER's cadence written in the PRODUCER's units, and it was wrong by
    # 1.3 ms: CamillaDSP reads this ring in chunksize frames, 1024 at 48 kHz = 21.33 ms, so room
    # appears on a 21.33 ms cadence and a 20 ms wait expired just before every one of them.
    #
    # Measured 2026-09-05 with the drop counter split by cause: of every drop on all three
    # fan-outs, 100% were this wait timing out, ZERO were the capture-slack bail-out, ZERO were a
    # device error. Raising the budget to a full output ring DID zero the engine's drops (262/min
    # -> 7) and it bought them with capture xruns, so the period-derived number stays -- see
    # docs/agent-todo.md B8 for the five configurations measured. What changed for good is that
    # the wait is now clamped by the slack remaining, which no configuration should ever exceed.
    assert "snd_pcm_get_params" in c and "per * 2" in c, (
        "the retry budget must be derived from the output's own period")
    # ...and it must be BOUNDED by the capture slack that actually remains, not merely refused
    # when there is none left. An unbounded 40 ms wait ran clean past a 20 ms slack budget and
    # took 1.2-2.2 capture xruns a minute on an appliance that had taken none in five days. A
    # capture xrun is a gap for every consumer; a fan-out drop costs one.
    assert "slack_ms" in c and "budget" in c, (
        "the wait must be clamped to the capture's remaining slack, or the guard above is a test "
        "rather than a bound")
    # ...and a drop must be COUNTED. It is audible and reports no xrun, so without a number the
    # only instrument is the user saying it sounds wrong -- which is how the warble was found.
    # FRAMES, not blocks. Counting blocks conflated "lost a whole block" with "lost the tail of
    # one", so it read 44 in 75 s on a system that sounded clean -- an upper bound on the damage
    # rather than a measure of it. Three separate faults here were invisible to the counters
    # built to catch them, so a counter that overstates is not harmless either.
    assert "dropped %ld frames" in c, "dropped audio must be counted in frames"
    assert "drops[i] += (long)((snd_pcm_uframes_t)n - off)" in c, (
        "only the UNWRITTEN remainder is lost, not the whole block")
    # The tee asks for real-time scheduling ITSELF, and that is not redundant with the unit's
    # CPUSchedulingPolicy. The instance that writes the bus is spawned by the source feeder as a
    # child of the Python service, and a unit cannot give scheduling to a process it did not
    # start -- that copy ran at plain time-sharing while the unit's copy was real-time, so half
    # the audio path had the fix and half did not. Asking in the binary covers both launchers.
    assert "sched_setscheduler(0, SCHED_FIFO" in c, (
        "the tee must request real-time scheduling itself; the feeder's child gets no unit")
    # ...and must not DIE if it is refused. Without RLIMIT_RTPRIO headroom this fails, and a tee
    # that exits rather than passing audio is a far worse failure than one that may drop.
    assert "no real-time scheduling" in c, "a refused request must be reported, not fatal"


def test_tee_service_is_installed_and_wired():
    """The tee must run as its own always-on service, feeding the engine's and the tap's
    fanouts, and the engine must be ordered after it."""
    svc = _read("linux/antinode-tee.service")
    # The three fan-outs are fixed -- mains engine, sub engine, live tap -- but the SOURCE follows
    # the routing's capture device, so it comes from tee.env rather than from this line. Pinned
    # here, the tee copied a silent cable whenever the program arrived on anything but AirPlay.
    assert ("hw:Loopback,0,1 hw:Loopback,0,2 hw:Loopback,0,3" in svc), (
        "tee must fan the source out to the mains, sub and tap subdevices")
    assert "${ANTINODE_TEE_SOURCE}" in svc and "EnvironmentFile=-" in svc, (
        "the source must come from tee.env, which is what makes it follow the routing")
    assert "Environment=ANTINODE_TEE_SOURCE=hw:Loopback,1,0" in svc, (
        "AirPlay is still the default until a routing says otherwise")
    assert "--watch" in svc, "the app must be able to apply a change without root"
    assert "Restart=always" in svc, "the tee is in the audio path; it must be restarted"
    # Real-time CPU scheduling, not just a nice level. The tee is a copy loop between ALSA
    # buffers: unscheduled, it has nothing to hand its consumers, and its answer to that is to
    # drop the block. Nice is a hint; this is what actually keeps the path fed, and it is what
    # let the buffer come back down to 20 ms without a warble.
    assert "CPUSchedulingPolicy=fifo" in svc, "the tee must get real-time CPU scheduling"
    # An unprivileged process may only ask for SCHED_FIFO within RLIMIT_RTPRIO, which is 0 by
    # default -- so the binary's own request needs this headroom from whoever starts it. Both
    # units grant it, because the tee runs under both.
    assert "LimitRTPRIO=" in svc, "the tee's own SCHED_FIFO request needs RLIMIT_RTPRIO headroom"
    remote = _read("linux/antinode-remote.service")
    assert "LimitRTPRIO=" in remote, (
        "the feeder spawns the tee that writes the bus; without headroom here it runs unprivileged")
    ap = _read("linux/airplay-setup.sh")
    assert 'antinode-tee.c" -lasound' in ap, "airplay-setup must build the tee"
    assert "After=antinode-tee.service" in ap, "the engine must start after the tee"
    # ONE owner for the unit. The installer used to write its own copy from a heredoc, so a fresh
    # appliance got the unit nobody edits -- the scheduling fix above would have been absent
    # exactly where it was never tested. It now installs this file, substituting only the two
    # things that genuinely differ per machine.
    assert "antinode-tee.service" in ap and "TEEEOF" not in ap, (
        "the installer must install linux/antinode-tee.service, not a second copy of it")
    assert 's|^User=pi$|User=$(id -un)|' in ap and 's|/home/pi|$HOME|g' in ap, (
        "only the user and home directory may differ from the repo unit")


def test_airplay_setup_encodes_the_verified_recipe():
    """The two hard-won ALSA facts must survive in the script, or a future edit silently
    reintroduces the loopback lock that broke capture on the first Pi."""
    ap = _read("linux/airplay-setup.sh")
    assert "shairport-sync" in ap and "snd-aloop" in ap
    # output_rate = 48000 was the ORIGINAL recipe and it is WRONG: shairport rejects 48000
    # (only 44100 and its multiples), so it silently stayed at 44.1k and the engine's 48k
    # capture failed. The engine resamples 44.1->48k itself now; the installer must NOT ask
    # shairport for a rate it cannot produce.
    assert "output_rate = 48000;" not in ap, "shairport cannot output 48000; do not set it"
    # disable_standby_mode locks the loopback and kills capture -- it must NOT be set active.
    assert "disable_standby_mode" not in ap or "NO disable_standby" in ap
    # Cable 6, not the bus. The bus (cable 0) admits exactly one writer and the hardware input and
    # Bluetooth want it too, so shairport writing it directly made "whoever opened first wins" the
    # actual policy. Every source now has its own cable and the arbiter decides. See docs/sources.md.
    assert "plughw:Loopback,0,6" in ap, "shairport must write its OWN cable, not the shared bus"
    assert "plughw:Loopback,0,0" not in ap, (
        "writing the bus directly is what the source arbiter exists to stop")
    # The tee is the single reader of shairport's loopback; the engine and the live tap each read
    # a private fanout subdevice, so neither shares a ring (the dsnoop jitter that glitched audio).
    assert "antinode-tee" in ap, "the loopback tee must be built and installed"
    # The tee's DEFAULT source lives in linux/antinode-tee.service, which this script installs --
    # asserted where it is owned, in test_tee_service_is_installed_and_wired. Asserting it here
    # too is what a second copy of the unit looked like before there was one owner of it.
    assert "/etc/systemd/system/antinode-tee.service" in ap, (
        "the installer must put the tee unit in place")
    assert "--capture hw:Loopback,1,1" in ap, "the mains engine captures the tee's first fanout"
    assert "--tap-capture hw:Loopback,1,3" in ap, "the live tap captures the tee's third fanout"
    # The syntax check only runs where a real bash exists -- see _bash_can_parse. On the
    # Windows CI runner the WSL stub made this assert on the host, not on the script.
    if not _bash_can_parse():
        print("  (skipped bash -n: no working bash on this machine)")
        return
    r = subprocess.run(["bash", "-n", "linux/airplay-setup.sh"], cwd=ROOT,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_the_live_spectrum_is_not_interactive():
    """A zoomable live meter is a footgun -- the user zoomed it 'to hell' by accident. Every
    live panel must be no_inputs; the Live Spectrum was the one that was not."""
    import glob
    # The Live Spectrum plot lives in the Playback feature module now; find it across the gui
    # package rather than assuming gui_imgui.
    src = next(t for t in (open(f, encoding="utf-8").read()
                           for f in glob.glob(os.path.join(ROOT, "src", "corrector", "gui*.py")))
               if '"##live"' in t)
    i = src.index('"##live"')
    # A window past the identifier covers the whole multi-line call without trying to balance
    # parens (an inner tuple(...) tripped the naive "first )" slice).
    call = src[i:i + 220]
    assert "no_inputs=True" in call, "the Live Spectrum plot is still pan/zoomable"


def test_engine_pin_is_reachable_from_setup():
    """pi-setup fetches the engine through engine.ensure_engine, so the version it lands is
    whatever engine.py pins -- which test_engine already keeps in step with install.py. This
    just confirms the entry point pi-setup calls still exists."""
    from corrector import engine
    assert hasattr(engine, "ensure_engine")
    assert engine.CAMILLA_VERSION.startswith("v")


def test_provisioning_installs_the_ways_audio_gets_in():
    """A Pi provisioned without AirPlay and Bluetooth is a box that can correct a room and has
    nothing to correct. Both are invoked by pi-setup, both are skippable -- a Pi with no radio is a
    legitimate installation -- and Bluetooth is skipped automatically when there is no adapter."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    setup = (root / "linux" / "pi-setup.sh").read_text()
    assert "./linux/airplay-setup.sh" in setup, "AirPlay must be provisioned, not left to a manual step"
    assert "./linux/bluetooth-setup.sh" in setup, "and so must Bluetooth"
    assert "ANTINODE_SKIP_BLUETOOTH" in setup and "ANTINODE_SKIP_AIRPLAY" in setup, "both skippable"
    assert "/sys/class/bluetooth" in setup, "no adapter is a skip, not a failure"
    # Asserted on what GIT records, not on what the filesystem reports. The mode that matters is
    # the committed one -- that is what the Pi gets on checkout and what `pi-setup.sh` then runs --
    # and a Windows checkout cannot reproduce an exec bit at all, so `st_mode` there says 0o666 for
    # a file git stores as 100755. This went red on Windows CI while the repo was correct.
    import shutil
    import subprocess
    if not shutil.which("git") or not (root / ".git").exists():
        import pytest
        pytest.skip("not a git checkout, so the committed mode cannot be read")
    for name in ("airplay-setup.sh", "bluetooth-setup.sh"):
        mode = subprocess.run(["git", "ls-files", "-s", f"linux/{name}"], cwd=str(root),
                              capture_output=True, text=True).stdout.split(" ", 1)[0]
        assert mode == "100755", (
            f"{name} is committed as {mode or 'untracked'}; it must be 100755 or pi-setup.sh "
            f"cannot run it on a fresh checkout. Fix with: git update-index --chmod=+x "
            f"linux/{name}")


def test_bluetooth_setup_gives_bluez_alsa_sole_ownership_of_a2dp():
    """PipeWire's bluez monitor registers A2DP media endpoints with BlueZ and so does bluealsa;
    whichever registers first wins. Observed live: BlueZ created a transport on connect and
    bluealsa reported no PCM for it, so the appliance saw a connected device that never produced a
    sample -- and the same device had worked an hour earlier."""
    import pathlib
    bt = (pathlib.Path(__file__).resolve().parent.parent / "linux" / "bluetooth-setup.sh").read_text()
    assert "monitor.bluez = disabled" in bt, "two A2DP implementations cannot share the endpoint"
    assert "wireplumber" in bt
    assert "-p a2dp-sink" in bt, "bluealsa must be a sink; advertising both directions confuses phones"


def test_bluetooth_keeps_a_short_buffer_and_does_NOT_offer_aptx():
    """Two knobs in the Bluetooth delay budget; only one of them turned out to be usable.

    bluealsa-aplay defaults to a 500 ms ALSA buffer, which is the largest single delay in the chain
    that is ours to shrink -- A2DP's own encode/transmit budget is not. That one is worth taking.

    aptX is NOT, on this stack, and the test is here so nobody re-enables it from the help text.
    It is not a licensing matter: libfreeaptx is in Debian main and bluealsa is built against it.
    Traced with btmon against an LG webOS TV, offering `-c aptx` gives:

        TV advertises aptX caps 4f000000010013   (48 kHz, stereo|joint stereo)
        bluealsa selects        4f000000010012   (48 kHz, stereo) -- a valid subset
        AVDTP Set Configuration ... Accept
        AVDTP Open              ... Accept
        (ten seconds of nothing -- no AVDTP Start, ever)
        AVDTP Close

    The TV accepts a configuration it then will not stream, and a2dp_aptx_dec_thread exits on its
    FIRST read of the BT socket, before a byte is decoded. So the decoder is never reached and a
    different aptX library would change nothing -- the earlier "the decoder died" reading was a
    symptom of that, not the cause. SBC over the same device and socket streams fine.

    Offering it is worse than not offering it: the TV PREFERS aptX, then never streams, so the
    speaker connects and plays nothing -- indistinguishable from a broken speaker.
    """
    import pathlib
    bt = (pathlib.Path(__file__).resolve().parent.parent / "linux" / "bluetooth-setup.sh").read_text()
    assert "--pcm-buffer-time=" in bt and "--pcm-period-time=" in bt, "500 ms of default buffer"
    # The EXEC LINE, not the file: the comment above it necessarily quotes `-c aptX` to explain
    # why it is absent, and a naive substring check fails on its own explanation.
    execs = [l for l in bt.splitlines() if l.strip().startswith("ExecStart=/usr/bin/bluealsa ")]
    assert execs, "the bluealsa override must still be written"
    assert all("-c aptX" not in l for l in execs), (
        f"the TV accepts aptX and then never streams it: {execs}")
    # Default SBC, but reachable for devices that DO work with it without editing this file --
    # "rebuild to try a codec" is how a five-minute experiment becomes a project.
    assert "ANTINODE_BT_CODECS:-sbc}" in bt, "SBC is the default"
    assert "ANTINODE_BT_CODECS=" in bt, "aptX must be reachable without a code change"
    assert "a2dp_aptx_dec_thread" in bt, "the reason must travel with the decision"


def test_the_latency_chain_is_not_left_on_defaults():
    """A TV over Bluetooth carries A2DP's own ~100-200 ms before anything of ours runs, so lip sync
    has no headroom: "200ms still destroys lip sync". Every buffer below was at a default that cost
    more than it bought, and the whole chain measured ~700 ms.

    Measured on the Pi 5, zero xruns at each setting:
      CamillaDSP chunksize 4096 -> 341 ms of ALSA buffer at 1.0% CPU; 512 -> 43 ms at 2.2%
      bluealsa-aplay buffer 40 ms was still clean, 25 ms began logging underruns
      the tee's own buffer is paid twice, on the bus and on each fan-out
    """
    import pathlib
    from corrector.export import CHUNKSIZE
    root = pathlib.Path(__file__).resolve().parent.parent
    # 1024, and NOT 512. 512 measured clean on every instrument -- zero xruns, 5.6% of a core --
    # and was audibly wrong: the playback buffer is also what absorbs the uncompensated clock
    # drift between the bus and the DAC, and halving it doubled the rate at which the ring wraps.
    # "Multiple times a second, like a small electric disturbance." No counter saw it, because
    # nothing counts a ring wrap.
    assert 512 < CHUNKSIZE <= 1024, "512 halved the drift margin; 4096 cost a quarter-second"
    tee = (root / "linux" / "antinode-tee.c").read_text()
    # 40 ms, after 30 was tried on a measurement that could not see the fault. The write loop
    # treated a SHORT COUNT as success and discarded the rest of the block, so partial writes --
    # the normal answer from a rate-converting non-blocking device -- were invisible. Counting
    # them properly: 43 in 75 s at 30 ms against 26 at 40. The buffer is headroom for the
    # difference between what the tee produces and what an engine, whose rate-adjust servo is
    # actively varying its consumption, takes.
    # 40 ms. 30 was tried on a blind measurement and then re-measured properly (43 drops in 75 s
    # against 26); 12 ms was tried on 2026-09-06 with FRAMES at 192 to keep the block/buffer ratio
    # sane, and the COUNTERS could not decide it -- 456 frames in one 90 s window, 58 in the next
    # 120 s. The listener decided it in minutes, and the fault went away with the revert.
    assert "#define TEE_LATENCY_US 40000" in tee, "30 ms was blind; 12 ms was audible"
    assert "wait_ms_for(" in tee, "the retry budget must come from the period, not a constant"
    # A consumer that has refused several blocks in a row is not momentarily late -- it is gone,
    # and waiting on it spends time belonging to the consumers that are still listening.
    assert "ABSENT_AFTER" in tee, "a dead fan-out must stop costing its siblings a wait"
    bt = (root / "linux" / "bluetooth-setup.sh").read_text()
    # NOT reduced to 40, and that was measured rather than assumed. With audio flowing, 50 ms
    # logs about one ALSA underrun every 10-18 minutes; 40 ms logged one 35 s in plus two at
    # start-up. Real-time scheduling on this end cannot fix a phone's transmit jitter, which is
    # what this buffer is absorbing.
    assert "ANTINODE_BT_BUFFER_US:-50000" in bt, "40 ms measured ~17x the underrun rate"


def test_every_loop_in_the_audio_path_gets_real_time_scheduling():
    """Nice is a hint; SCHED_FIFO is what keeps a real-time path fed -- and it must be granted to
    the WHOLE chain, ranked by how little slack each stage has.

    Measured on the appliance, only antinode-tee had it: CamillaDSP, bluealsa, bluealsa-aplay and
    shairport-sync were all on plain time-sharing, so the DSP loop that writes the DAC was
    scheduled with less urgency than the tee feeding it. Ranking: sources 15 < tee 20 < engine 25,
    because a stage nearer the hardware has less room to recover from being late.
    """
    from corrector.camilla import RT_PRIORITY
    tee = _read("linux/antinode-tee.service")
    bt = _read("linux/bluetooth-setup.sh")
    ap = _read("linux/airplay-setup.sh")
    assert "CPUSchedulingPolicy=fifo" in tee
    # bluealsa OWNS the A2DP transport and decodes SBC; bluealsa-aplay writes the cable. Both are
    # in the path, so giving it only to the player leaves the decode unscheduled.
    assert bt.count("CPUSchedulingPolicy=fifo") >= 2, (
        "bluealsa and bluealsa-aplay must BOTH get real-time scheduling")
    assert "CPUSchedulingPolicy=fifo" in ap, "shairport-sync must get it too"
    # The order is the claim, not the numbers: check it holds rather than spot-checking one.
    assert RT_PRIORITY > 20 > 15, "engine must outrank the tee, which must outrank the sources"
    for script in (bt, ap):
        assert "CPUSchedulingPriority=15" in script, "sources sit at the bottom of the band"
    assert "CPUSchedulingPriority=20" in tee


def test_the_live_tap_never_shares_the_engines_fanout():
    """The tap must be given its OWN fan-out, or it silences the speakers.

    remote.py falls back to `STATE.tap_capture or STATE.capture`, so with --tap-capture absent the tap's
    arecord opens the same subdevice the mains engine captures -- and snd-aloop admits exactly one
    reader. The engine lost: 'snd_pcm_open failed with Device or resource busy (16)' on a loop, no
    engine, both DACs silent while every other part of the appliance reported itself healthy.
    """
    ap = _read("linux/airplay-setup.sh")
    assert "--tap-capture hw:Loopback,1,3" in ap, "the tap must get fan-out 3, not the engine's 1"
    assert "--capture hw:Loopback,1,1" in ap
    # Both rewrites are anchored to ExecStart. Unanchored, `--capture [^ ]*` also matches the word
    # after --capture in the unit's own comment ("--capture is the program source..."), which
    # rewrites prose into configuration.
    assert ap.count("/^ExecStart=/ s|") >= 2, "the unit rewrites must be anchored to ExecStart"
    remote = _read("src/corrector/remote.py")
    assert "STATE.tap_capture or STATE.capture" in remote, (
        "if this fallback goes, the assertions above are guarding a path that no longer exists")


def test_airplay_setup_never_asks_shairport_for_48k():
    """shairport-sync accepts only the 44.1 family, and asking for 48k fails QUIETLY.

    It warns once -- 'Invalid output rate "48000". It should be "auto", 44100, 88200...' -- and
    then carries on at 44.1, so a config with the line in it looks configured and is not. That has
    been set by mistake more than once, including live on the appliance, where it sat warning on
    every start while everyone assumed the chain was 48 kHz end to end.

    The consequence is architectural, not cosmetic: the 44.1 -> 48 conversion has to happen
    downstream, which makes it the only rate conversion in the appliance and therefore the only
    place a converting write returns partial counts. That is what cracked the AirPlay path.
    """
    ap = _read("linux/airplay-setup.sh")
    conf = ap[ap.index("shairport-sync.conf >/dev/null"):ap.index("\nCONF")]
    assert "output_rate" not in conf.replace("no output_rate", "").replace("NO output_rate", ""), (
        "shairport cannot do 48k; setting output_rate warns and is ignored")
    # ...and the reason travels with the decision, or the next person re-adds it.
    assert "44100" in ap and "Invalid output rate" in ap
    # The conversion it forces is audible, so the plug layer's converter is chosen, not defaulted.
    assert "samplerate_best" in ap, "the unavoidable conversion deserves the good resampler"


def test_setup_persists_the_audio_core_reservation_and_the_ram_journal():
    """A reboot must not silently undo the two fixes that keep the audio path off the OS's toes.

    Both were found the hard way (docs/backlog.md, "The scratches"): an SD card measured at 37 ms
    of device time per average write, with every mmc interrupt on CPU0 and nothing keeping the
    real-time threads off that core. An appliance that only sounds right until the next power cut
    is worse than one that never did, so this belongs in the installer rather than in a runbook.
    """
    setup = _read("linux/pi-setup.sh")
    # Journal in RAM, from the committed drop-in rather than a heredoc -- the same rule the units
    # follow, and for the same reason: two copies drift and the appliance gets the unedited one.
    assert "journald-antinode.conf" in setup, "pi-setup must install the journald drop-in"
    assert "Storage=volatile" in _read("linux/journald-antinode.conf")
    # Cores reserved, on the same line, backed up, and only where there are cores to spare.
    assert "isolcpus=2,3" in setup and "irqaffinity=0,1" in setup
    assert "antinode-bak" in setup, "cmdline.txt must be backed up before it is edited"
    assert 'nproc' in setup, "isolating half a dual-core would starve the OS"
    assert "REBOOT" in setup.upper(), "the user has to be told it needs a reboot"

    # And the units must pin themselves there, or isolcpus just idles two cores.
    for unit in ("linux/antinode-tee.service", "linux/antinode-remote.service"):
        assert "CPUAffinity=2 3" in _read(unit), f"{unit} must pin to the reserved cores"


def test_the_deploy_script_can_actually_reach_its_restart():
    """A deploy that prints "done" without restarting is the worst kind of broken.

    `pi-deploy.sh` sends its work as `ssh "$TARGET" "bash -lc '...'"` -- a double-quoted argument
    wrapping a single-quoted block. Two characters end it early, and both were typed on
    2026-08-30:

    * a **backtick** is command substitution on the LOCAL machine (it printed `ha: command not
      found`, which at least appeared);
    * a **single quote** closes the `bash -lc` string, so everything after it is dropped. The
      remote block then stops before `systemctl restart` and the script still prints "done" and
      exits 0. Two deploys in a row appeared to succeed while the appliance went on running the
      previous code -- and the comment that introduced it was a comment WARNING about the
      backticks, with the offending quotes around the error message it was describing.

    This used to check that the block contained no backticks and no single quotes. **The block is
    gone**, which is a stronger fix than auditing its contents: the remote work is
    `linux/pi-apply.sh`, a file bash parses once, so there is no nested quoting for a character to
    escape from. Guarding the hazard's ABSENCE beats guarding its contents -- the old assertion
    would have gone on passing against any new inline block that happened to avoid two characters.

    What still has to be true: the deploy reaches a restart, and the restart is somewhere a stray
    quote cannot truncate.
    """
    deploy = _read("linux/pi-deploy.sh")
    dcode = [ln for ln in deploy.splitlines() if not ln.lstrip().startswith("#")]
    assert not any("bash -lc" in ln for ln in dcode), (
        "the nested `ssh \"bash -lc '...'\"` block is back. Two deploys were silently truncated "
        "by one character inside it and both printed done; put the logic in linux/pi-apply.sh")

    apply_ = _read("linux/pi-apply.sh")
    acode = [ln for ln in apply_.splitlines() if not ln.lstrip().startswith("#")]
    assert any("systemctl restart antinode-remote" in ln for ln in acode), (
        "the deploy no longer restarts the service")
    assert any("pi-apply.sh" in ln for ln in dcode), (
        "pi-deploy.sh no longer invokes the remote script")
    assert any("antinode-remote is running" in ln for ln in acode), (
        "the deploy must SAY whether the service came back -- a silent deploy is how two of them "
        "in a row went unnoticed")


def test_the_ha_credential_script_never_exposes_the_password():
    """The one thing that cannot be automated is knowing it. Everything else here is automatable.

    Three ways a password leaks from a setup script, and this asserts against all three:

    * **as a command-line argument** -- arguments are in `ps` for every user on both machines, and
      in the shell history of whoever ran it;
    * **through a world-readable file**, even briefly: `install -m 600 /dev/null` creates the file
      with its permissions before any content lands, which `cat > file && chmod 600` does not;
    * **by being echoed**, into a terminal someone is sharing or a transcript someone is pasting.
      `read -s` is what keeps it off the screen.

    It also must report what the APPLIANCE says rather than what the script hopes -- the bridge's
    own `start()` claimed success against a broker answering "Not authorized" once already.
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    s = (root / "linux" / "ha-setup.sh").read_text(encoding="utf-8")

    assert "read -r -s -p" in s, "the password must be read with echo off"
    assert "install -m 600" in s, (
        "the env file must be created 0600 BEFORE the password lands in it")
    assert "| ssh " in s, "the password must travel on stdin, never as an argument"
    assert "--mqtt-pass" not in s, (
        "passing the password as a CLI flag puts it in ps on both machines; the env file exists "
        "precisely so it does not have to be")
    # The value must never appear in a position ssh would put in the remote process list.
    for line in s.splitlines():
        if line.strip().startswith("ssh ") or " | ssh " in line:
            assert "$MQTT_PASS" not in line, f"the password is an argument here: {line.strip()}"
    assert "journalctl" in s and "Not authorized" in s, (
        "the script must read back what the appliance actually reports, and recognise the refusal")


def test_the_unit_points_at_the_script_rather_than_at_a_recipe():
    """A comment describing five manual steps is a comment that will be done wrong once.

    The unit used to spell out `install -m 600 ...` and "put two lines in it". That is exactly the
    kind of by-hand recipe `pi-setup.sh` exists to replace, and the reason this repo installs from
    templates instead of documenting them.
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    unit = (root / "linux" / "antinode-remote.service").read_text(encoding="utf-8")
    assert "ha-setup.sh" in unit, (
        "the unit's mqtt.env comment should name the script that writes it, not a recipe")


def test_upnp_is_provisioned_rather_than_left_as_a_manual_recipe():
    """A third streaming source, installed the way the other two are.

    AirPlay and Bluetooth each have a setup script that installs a daemon, points it at its own
    loopback cable and enables a unit. UPnP is the same shape and gets the same treatment -- a
    feature that needs six commands typed by hand is a feature that exists on one machine.
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    setup = (root / "linux" / "upnp-setup.sh").read_text(encoding="utf-8")
    unit = (root / "linux" / "antinode-upnp.service").read_text(encoding="utf-8")
    conf = (root / "linux" / "antinode-loopback.conf").read_text(encoding="utf-8")

    assert "gmediarender" in setup, "the renderer must be installed, not assumed"
    assert "antinode-loopback.conf" in setup, (
        "the second snd-aloop card must be installed as a modprobe drop-in, or UPnP has no cable "
        "after the next reboot -- and this is exactly the class of fix that must survive one")
    assert "systemctl enable antinode-upnp" in setup, (
        "enabled, or it does not come back after a reboot")
    # Installed FROM the template, like every other unit here.
    assert 'linux/antinode-upnp.service' not in setup or "$HERE/antinode-upnp.service" in setup, (
        "the unit must be installed from the repo template rather than written out again")
    assert "s|^User=pi$|User=$USER_NAME|" in setup, (
        "the committed unit's User=pi is a placeholder the installer substitutes")

    assert "pcm_substreams=8,8" in conf and "id=Loopback,Loopback2" in conf, (
        "two named cards: the first is full, and names survive an index shuffle where numbers "
        "do not")
    assert "plughw:Loopback2,0,0" in unit, (
        "the renderer must write UPnP's own cable, never the bus -- the bus admits one writer and "
        "the arbiter decides who it is")


def test_the_upnp_renderers_volume_is_not_confused_with_the_master():
    """A controller's slider is a SOURCE TRIM. Saying so is the point of this test.

    `RenderingControl` attenuates the stream before it reaches the bus; the appliance's master
    fader is downstream, applies to every source, and has a physical knob on it. Two controls, two
    points in the chain, two jobs -- so this is *not* an instance of "a value with two owners", and
    the way to keep it that way is to never mirror one into the other.

    The unit therefore pins gmediarender's initial volume rather than trying to track the master.
    A future attempt to "fix" the fact that HA's volume slider does not move the room's level would
    be the bug, and this is the note it should run into.
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent
    unit = (root / "linux" / "antinode-upnp.service").read_text(encoding="utf-8")
    assert "--gstout-initial-volume-db=0" in unit, (
        "the renderer's own volume must start at unity and stay there")
    assert "source trim" in unit and "master" in unit, (
        "the reason has to be beside the flag; without it the next person mirrors the master into "
        "it and the room gains a second volume control")


def test_the_deploy_actually_deploys_the_tee():
    """The tee is C. rsyncing `antinode-tee.c` is not deploying it.

    Until 2026-09-05 `pi-deploy.sh` copied the tree and restarted the PYTHON service, so a change
    to the tee reached the Pi as source and the appliance went on running whatever
    `airplay-setup.sh` had compiled -- possibly weeks earlier. The deploy printed "done", the repo
    and the appliance disagreed, and nothing anywhere said so. It cost a wrong measurement in B8
    before it was noticed: two arms of an A/B that were the same binary.
    """
    # Non-comment lines only. The first version of this assertion was `"tee-rebuild.sh" in
    # deploy`, and it PASSED against a pi-deploy.sh whose call had been replaced by `true` --
    # because the six-line comment ABOVE the call still says the name. That is CLAUDE.md's
    # prose-vs-source trap, walked into while writing the guard for a bug caused by the same
    # class of mistake. Strip the comments before asserting on the code.
    apply_ = _read("linux/pi-apply.sh")
    code = [ln for ln in apply_.splitlines() if not ln.lstrip().startswith("#")]
    assert any("tee-rebuild.sh" in ln for ln in code), \
        "the deploy no longer rebuilds the tee"

    reb = _read("linux/tee-rebuild.sh")
    rcode = [ln for ln in reb.splitlines() if not ln.lstrip().startswith("#")]

    # It must gate on the SOURCE, not rebuild every time: a tee restart is a gap in the audio, and
    # putting one in the user's music on every deploy is not acceptable for a docstring change.
    assert any("sha256sum" in ln for ln in rcode), "tee-rebuild.sh must compare the source hash"
    assert any("antinode-tee.src.sha" in ln for ln in rcode), "tee-rebuild.sh must record what it built from"

    # It must install with `mv`, never `cp`. Overwriting a running executable is ETXTBSY, and
    # `systemctl stop` returning is NOT the process being gone -- stop-then-cp races and fails
    # intermittently, which is exactly how the first B8 A/B run died having measured nothing.
    assert any("mv -f" in ln for ln in rcode), "tee-rebuild.sh must install the binary with mv"
    for ln in rcode:
        assert not ln.lstrip().startswith("cp "), \
            f"tee-rebuild.sh installs with cp, which is ETXTBSY on a running binary: {ln!r}"


def test_a_failed_deploy_is_visible_and_recoverable():
    """The deploy could not fail and could not be rolled back (docs/agent-todo.md G5).

    Four faults, all of which made a broken deploy look like a good one:

      * `uv sync ... || true` swallowed the one failure that matters. A dependency that did not
        install means the service cannot start, and the deploy went on to report success.
      * the only verification was `systemctl is-active` after 1.5 s, **which passes during a
        restart LOOP** -- systemd reports a unit that is about to die again as active.
      * `rsync --delete` in place, with no `.git` on the Pi and no previous tree kept, so
        recovering from a bad deploy required the Mac. Which is what is not to hand when the
        stereo has stopped working.
      * the remote block was a double-quoted ssh argument wrapping a single-quoted `bash -lc`.
        Two deploys were silently truncated by a stray quote in it -- one of them by a quote
        inside the comment warning about quotes -- and both printed "done".
    """
    deploy = _read("linux/pi-deploy.sh")
    dcode = [ln for ln in deploy.splitlines() if not ln.lstrip().startswith("#")]
    apply_ = _read("linux/pi-apply.sh")
    acode = [ln for ln in apply_.splitlines() if not ln.lstrip().startswith("#")]

    # A dependency failure must stop the deploy, not be swallowed.
    assert not any("uv sync" in ln and "|| true" in ln for ln in acode), \
        "uv sync must not be `|| true`: a dependency failure means the service cannot start"
    assert any("uv sync" in ln for ln in acode), "the deploy must still sync dependencies"

    # Verification must ask the SERVICE, not systemd. An out-of-process client builds its own
    # PlaybackService with no engine attached and reads None for everything, which is why
    # /agent/engine exists at all.
    assert any("/agent/engine" in ln for ln in acode), \
        "the deploy must verify through /agent/engine, not systemctl is-active"
    assert any("servo" in ln for ln in acode), \
        "and it must read the SERVO: a config can be perfect while the engine drains"
    # ...and a servo at zero is a STARVING engine, not a healthy one. The first run of this check
    # reported `level=0 target=2048` as a success.
    assert any("lvl > 0" in ln for ln in acode), \
        "an empty servo must not be reported as healthy"

    # A previous tree must survive --delete.
    assert any("cp -al" in ln for ln in dcode), \
        "the deploy must keep a hardlinked previous tree before --delete removes anything"
    assert any(".prev" in ln for ln in dcode)

    # The remote work must live in a file, not in a nested quoted string.
    assert any("pi-apply.sh" in ln for ln in dcode), \
        "the remote block must be a script, not an inline bash -lc"
    # Non-comment lines. `bash -lc` appears in the comment EXPLAINING its own removal -- the
    # same prose-vs-source trap this repo documents, hit twice while writing guards today.
    assert not any("bash -lc" in ln for ln in dcode), \
        "the nested-quoting hazard is back; put the logic in linux/pi-apply.sh"


def test_the_stale_appliance_unit_is_gone():
    """`linux/antinode.service` described a superseded design and was referenced by zero tests.

    It told the reader to `sudo cp deploy/antinode.service` -- a path that has not existed for a
    long time -- while README.md and docs/backlog.md both pointed at it as though it were the
    appliance's unit. The real one is `antinode-remote.service`, which D3 taught to resume
    corrected playback at boot.
    """
    import os
    assert not os.path.exists(os.path.join(ROOT, "linux", "antinode.service")), \
        "the stale unit is back"
    for rel in ("README.md", "docs/backlog.md"):
        text = _read(rel)
        for ln in text.splitlines():
            if "antinode.service" in ln and "antinode-" not in ln:
                raise AssertionError(f"{rel} still points at the stale unit: {ln.strip()!r}")


def test_piolib_is_built_the_way_upstreams_cmakelists_builds_it():
    """The hand-rolled gcc build must carry what `piolib/CMakeLists.txt` sets, or it is a guess.

    `linux/piolib-setup.sh` deliberately does NOT use upstream's cmake: cmake is four packages on a
    box whose root filesystem is an SD card, and this project has measured SD writes as an audible
    fault in the audio path. The price of that choice is that the compile line is a TRANSCRIPTION,
    and a transcription can drop something invisible.

    `-DLIBRARY_BUILD=1` is the invisible one. `add_compile_definitions(LIBRARY_BUILD=1)` is a
    single line in the CMakeLists, it changes how the sources compile, and a build without it
    still links and still produces a `libpio.a` -- so nothing would report the difference until
    something misbehaved against /dev/pio0 at runtime.

    Written first as `"-DLIBRARY_BUILD=1" in source`, which PASSED with the define deleted from
    the compile line -- because the script's own header comment explains the define, so the string
    was still in the file. That is `docs/architecture.md` section 6 and CLAUDE.md's fourth habit,
    walked into while writing a guard against exactly this class of silent omission. The assertion
    is made against the COMPILE LINE with comments stripped.
    """
    s = _read("linux/piolib-setup.sh")
    code = "\n".join(l for l in s.splitlines() if not l.lstrip().startswith("#"))
    # Join backslash continuations, then take the one logical line that compiles the library.
    joined = code.replace("\\\n", " ")
    compile_lines = [" ".join(l.split()) for l in joined.splitlines()
                     if l.lstrip().startswith("gcc -c")]
    assert len(compile_lines) == 1, f"expected one `gcc -c` line, got {len(compile_lines)}"
    compile_line = compile_lines[0]
    assert "-DLIBRARY_BUILD=1" in compile_line, (
        "the COMPILE LINE must define LIBRARY_BUILD=1 -- CMakeLists.txt sets it with "
        "add_compile_definitions, and a build without it links fine and is wrong. "
        f"got: {compile_line[:200]}")
    for src in ("piolib.c", "library_piochips.c", "pio_rp1.c"):
        assert src in compile_line, f"the compile line must build {src} (CMakeLists' add_library list)"
    assert "-ffunction-sections" in compile_line, "CMakeLists adds -ffunction-sections for GNUCC"


def test_piolib_setup_is_gated_on_the_device_and_is_skippable():
    """A provisioning run on a Pi 4, or on a box with rp1_pio absent, must not fail over piolib.

    Gated on `/dev/pio0` rather than on a model string, because the node is exactly what the
    library needs at runtime: a host that fails the check could not have used it anyway.
    """
    s = _read("linux/piolib-setup.sh")
    assert "/dev/pio0" in s, "piolib-setup.sh must gate on the PIO device node"
    setup = _read("linux/pi-setup.sh")
    assert "piolib-setup.sh" in setup, "pi-setup.sh must install piolib"
    assert "ANTINODE_SKIP_PIOLIB" in setup, "the piolib step must be skippable, like AirPlay/Bluetooth"


def _shell_code(rel):
    """A script's executable lines, with comments stripped.

    Asserting against raw file text is this repository's most-repeated mistake: the docstrings and
    header comments quote the very strings the guard searches for, so the test passes while the
    code is broken. Caught three separate times on 2026-09-05 alone -- a guard that read its own
    comment, and this one, whose first version matched `ffmpeg -f spdif` in the script's header
    while the actual ffmpeg invocation had been sabotaged. docs/architecture.md section 6 has said
    so for months.
    """
    return "\n".join(l for l in _read(rel).splitlines() if not l.lstrip().startswith("#"))

def test_the_toslink_recorder_uses_ffmpeg_rather_than_its_own_decoder():
    """The chain must hand IEC 61937 to ffmpeg, not reimplement AC-3.

    AGENTS.md's tight-glue rule: use components as designed. ffmpeg's spdif demuxer is the same
    code `src/corrector/spdif.py` was transcribed from, it is already installed on the appliance,
    and it brings dialnorm, DRC, channel order (FL FR FC LFE SL SR), pause and null bursts and
    PCM/bitstream flapping -- every one of which docs/backlog.md lists as a trap. Our own code
    fills the gap ffmpeg cannot: a GPIO pin and a biphase-mark waveform.
    """
    s = _shell_code("linux/toslink-record.sh")
    assert "-f spdif" in s, "must use ffmpeg's IEC 61937 demuxer"
    assert "spdif-capture" in s and "spdif-decode" in s, "must use the PIO capture and biphase decode"
    assert "--pcm" in s, "the TV can send stereo PCM instead of a bitstream; that path must exist"


def test_the_toslink_recorder_captures_in_one_transfer_and_works_in_ram():
    """Two facts that were each paid for in lost samples.

    Chunking the capture with a write between costs samples at every DMA descriptor boundary --
    measured 1.0%, which corrupts nearly every AC-3 frame because one frame spans 3072 subframes
    and parity cannot see a subframe that never arrived. And the appliance's root filesystem is an
    SD card, so intermediates belong in RAM (CLAUDE.md, "Treat every write as expensive").
    """
    s = _shell_code("linux/toslink-record.sh")
    assert "/dev/shm" in s, "intermediates must live in RAM, not on the SD card"
    assert "--chunk 1572864" in s, "one large transfer, not a chunked loop with writes between"


def test_the_toslink_input_is_installed_by_the_setup_path_not_by_hand():
    """A fix that does not survive a reinstall is not a fix.

    Until 2026-09-05 `spdif-capture` and `spdif-decode` were on the appliance because somebody had
    typed a gcc line into an ssh session. Nothing in the repo built them, nothing started them, and
    a reimage would have produced a machine with a TOSLINK board and no way to use it -- the state
    CLAUDE.md's "A fix that does not survive a reboot is not a fix" section exists to prevent.
    This asserts the three binaries, the bridge and its unit all come from the install path.
    """
    s = _shell_code("linux/toslink-setup.sh")
    for binary in ("spdif-capture", "spdif-decode", "spdif-out"):
        assert f"{binary}.c" in s, f"toslink-setup.sh must compile {binary}"
        assert f'"$BUILD/{binary}"' in s, f"toslink-setup.sh must install {binary}"
    assert "antinode-spdif.service" in s, "the unit must be installed, not left to be copied by hand"
    setup = _shell_code("linux/pi-setup.sh")
    assert "toslink-setup.sh" in setup, "pi-setup.sh must run the TOSLINK setup"
    assert "ANTINODE_SKIP_TOSLINK" in setup, "the step must be skippable, like AirPlay/Bluetooth/piolib"


def test_the_toslink_unit_is_a_template_and_never_a_file_to_copy():
    """`User=pi` is a placeholder the installer substitutes.

    `cp`ing a repo unit template over a live appliance replaced a working tee's real capture
    arguments with the template's `--capture hw:1,0` placeholder and took playback down. The same
    trap is one line away here, so the substitution must be in the installer.
    """
    unit = _read("linux/antinode-spdif.service")
    assert "User=pi" in unit, "the template must carry the placeholder the installer replaces"
    s = _shell_code("linux/toslink-setup.sh")
    assert "s/^User=pi$/User=$USER_NAME/" in s, "the installer must substitute the real user"
    assert "cp " not in s.replace("cp ", "", 0) or "sudo cp linux/" not in s

    # A TV that is off is this service's normal idle state, not a fault: the gate finds no framing
    # and the script exits. systemd's default StartLimitBurst would then give up after five tries,
    # i.e. "the TV was off for a minute, so never come back".
    #
    # **Checked by SECTION, not by substring.** The first version of this guard asserted the string
    # was present and passed while the directive sat in [Service], where systemd silently ignores it
    # -- "Unknown key 'StartLimitIntervalSec' in section [Service], ignoring", logged once at start
    # and saying nothing about the consequence. The default stayed in force and the unit was one
    # fast failure loop away from never coming back. Found on a reboot with NRestarts already at 6.
    # This repo's rule about greping for text rather than meaning, in a config file this time.
    import configparser
    cfg = configparser.ConfigParser(strict=False)
    cfg.read_string(unit)
    assert cfg.get("Unit", "StartLimitIntervalSec", fallback=None) == "0", (
        "StartLimitIntervalSec=0 must be in [Unit] -- systemd ignores it in [Service], so an off TV "
        f"would eventually stop the unit for good. Sections found: {cfg.sections()}"
    )
    assert cfg.get("Service", "StartLimitIntervalSec", fallback=None) is None, (
        "a copy in [Service] is dead weight that reads as protection"
    )
    assert "Restart=always" in unit, "a format change tears the pipe down with exit 0"


def test_the_bridge_reconciles_the_two_clocks_rather_than_copying_them():
    """`aplay` at the end of this chain is a bug, not a simplification.

    The TV's S/PDIF crystal and the Pi's are independent, and the last stage of the bridge is the
    final point where the difference is still measurable -- after the write the samples are in a
    timer-driven snd-aloop cable and the TV's rate is gone. A 1:1 copy accumulates the error until
    the ring wraps (about every 17 minutes at 100 ppm on a 100 ms buffer). Nothing downstream can
    recover it: CamillaDSP's servo compares the cable against the DAC, and `PCM Rate Shift` retimes
    the cable, which is already the Pi's side of the boundary.
    """
    s = _shell_code("linux/antinode-spdif.sh")
    assert "spdif-out" in s, "the last stage must be the ASRC writer"
    assert "aplay" not in s, "aplay copies 1:1 and cannot bridge two clocks"
    assert "-f spdif" in s, "ffmpeg's IEC 61937 demuxer still does the decoding"
    assert "--stream" in s, "the decoder's batch path reads all input before emitting anything"
    assert "--cyclic" in s, "software-rearmed DMA loses ~0.3 of an AC-3 frame per handover"


def test_the_toslink_bridge_is_sized_for_lip_sync():
    """Buffering on the surround path is spent against a lip-sync budget, not free.

    A music source may buffer as deeply as it likes; the TOSLINK path carries the TV, so its audio
    has to stay with the picture. The first version of `spdif-out` targeted an 85 ms ring plus a
    50 ms primed ALSA buffer -- about 180 ms in that stage alone once the PIO period and ffmpeg's
    AC-3 block are counted, and before antinode-tee and CamillaDSP add theirs. Broadcast practice
    calls ~185 ms objectionable, so that was over budget before the rest of the chain was counted.

    The failure is silent: no xrun, no counter, no meter. Only somebody watching a face speak
    catches it, which is exactly why the sizing needs a guard rather than a comment.
    """
    src = _read("linux/spdif-out.c")
    body = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith(("*", "/*")))

    m = re.search(r"static unsigned BUFFER_US = (\d+);", body)
    assert m, "spdif-out must state its ALSA buffer size"
    alsa_ms = int(m.group(1)) / 1000.0

    m = re.search(r"static unsigned TARGET_MS = (\d+);", body)
    assert m, "spdif-out must state its ring target in milliseconds"
    ring_ms = int(m.group(1))

    # The ALSA ring is primed half full, so that half is what shows up as latency.
    stage_ms = ring_ms + alsa_ms / 2
    assert stage_ms <= 60, (
        f"this stage would add {stage_ms:.0f} ms; the whole chain's lip-sync budget is about "
        "100 ms and the PIO period, ffmpeg's AC-3 block, the tee and CamillaDSP are all charged "
        "to it too. See AGENTS.md's latency invariant before raising this."
    )
    assert "--target-ms" in body, "the target must be tunable without a rebuild"


def test_spdif_out_never_logs_from_the_audio_thread():
    """Periodic reporting belongs on a housekeeping thread, not in the write loop.

    An `fprintf(stderr)` from a real-time loop is a syscall plus a journald IPC round trip whose
    cost depends on how busy journald is -- and if journald's drop-in is ever lost, `Storage=auto`
    means persistent, so it becomes an SD-card write with a 37 ms average device time. `spdif-out`'s
    loop has a 2.7 ms deadline.

    `antinode-tee` already paid for this: its copy loop logged and stat()ed once a second, and its
    xruns arrived at exactly that cadence -- the match is what identified them. This guard keeps the
    same mistake from being re-made one file over.

    The single permitted exception is the fatal write error, which is immediately followed by
    `break` -- there is no deadline left to protect at that point.
    """
    src = _read("linux/spdif-out.c")
    # Anchor on the AUDIO loop specifically. The reader thread also opens with `for (;;) {`, and
    # anchoring on the first one swept in main()'s startup banners and failed on correct code --
    # a guard that is wrong in the safe direction still costs a debugging round.
    start = src.index("    for (;;) {\n        int block_dropout")
    end = src.index("atomic_store(&g_running, 0);")
    loop = "\n".join(
        l for l in src[start:end].splitlines() if not l.lstrip().startswith(("*", "/*", "//"))
    )
    logging_lines = [l.strip() for l in loop.splitlines() if "printf" in l]
    assert len(logging_lines) == 1 and "snd_strerror" in logging_lines[0], (
        "the audio loop must not write to stderr except on the fatal path; found: "
        f"{logging_lines}"
    )
    assert "static void *reporter(" in src, "periodic reporting needs its own thread"
    assert "pthread_create(&reptid, NULL, reporter" in src, "the reporter thread must be started"


def test_the_bridge_re_routes_when_the_tv_changes_format():
    """The TV picks its format from the material, so the bridge cannot decide once and stop.

    Stereo PCM for most things, a bitstream for surround, switched whenever the content does --
    the appliance's owner cannot lock it to one and would not want to. The two payloads need
    genuinely different pipelines: a bitstream goes through ffmpeg's IEC 61937 demuxer, while
    linear PCM is already audio the moment `spdif-decode` has it, and handing that to ffmpeg only
    adds a stage that cannot parse it.

    The behaviour of the detection itself is tested for real in `test_spdif_format_switch.py`,
    which compiles the decoder and runs it. This guards the wiring around it.
    """
    s = _shell_code("linux/antinode-spdif.sh")
    assert "--probe" in s, "the bridge must ask what the payload is rather than assume"
    assert "--expect bitstream" in s and "--expect pcm" in s, (
        "both pipelines must tell the decoder what they expect, or a format change is not noticed"
    )
    # The PCM path must not involve ffmpeg, and the bitstream path must.
    #
    # Located by the `--expect pcm` invocation rather than by splitting at the first `else`. The
    # old form broke the moment the script grew a front-end switch above the routing loop, because
    # that `else` came first and the slice then held every branch -- a green-to-red flip with no
    # change at all to the behaviour being guarded. The pipeline runs from that flag to the `fi`
    # that closes its branch.
    assert "--expect pcm" in s, "there must be a PCM pipeline to check"
    pcm_branch = s.split("--expect pcm", 1)[1].split("fi", 1)[0]
    assert "ffmpeg" not in pcm_branch, "linear PCM needs no demuxer; ffmpeg cannot parse it anyway"
    assert "--out-channels" in s, (
        "the PCM path must pad to the cable's width -- reopening the cable with a different channel "
        "count on every format change breaks whatever is reading it mid-stream"
    )
    assert "while :" in s or "while true" in s, "the bridge must loop and re-probe, not exit once"


def test_the_cpu_plan_is_installed_rather_than_typed_into_an_ssh_session():
    """Core placement must survive a reboot, like every other fix here.

    On 2026-09-06 the audio path's affinity was being set with `taskset` on live pids, which is
    exactly the state CLAUDE.md's "a fix that does not survive a reboot is not a fix" section
    exists to prevent. The plan is one declared file now, installed, and materialised into systemd
    drop-ins -- drop-ins rather than edits, because the installed unit carries machine-specific
    substitutions that copying a template over destroys, which took playback down once.
    """
    plan = _read("linux/cpu-plan.conf")
    for key in ("ANTINODE_CPU_TEE", "ANTINODE_CPU_ENGINE", "ANTINODE_CPU_DECODE",
                "ANTINODE_CPU_FFMPEG", "ANTINODE_CPU_SPDIF_OUT", "ANTINODE_CPU_CAPTURE"):
        assert key in plan, f"{key} must be declared in the plan"
    setup = _shell_code("linux/toslink-setup.sh")
    assert "/etc/antinode/cpu-plan.conf" in setup, "the plan must be installed"
    assert ".service.d" in setup and "CPUAffinity" in setup, (
        "systemd cannot read CPUAffinity from an EnvironmentFile, so it must be materialised"
    )
    bridge = _shell_code("linux/antinode-spdif.sh")
    assert "/etc/antinode/cpu-plan.conf" in bridge, "the bridge must read the plan"
    assert "$PIN_CAP" in bridge and "$PIN_DEC" in bridge, "each stage must be pinnable"


def test_both_bitstream_decoder_arms_exist_and_ffmpeg_is_the_default():
    """Two decoders side by side, so they can be compared rather than argued about.

    `spdif-ac3` deframes IEC 61937 in-process and calls libavcodec directly, which saves ~19 ms:
    ffmpeg's spdif demuxer skips the burst padding out to the next boundary BEFORE returning a
    packet, and on a pipe that skip blocks. Verified against ffmpeg on the same capture -- identical
    sample count, identical peak, maximum difference 1 LSB.

    **ffmpeg stays the default** because the native arm handles AC-3 only: a TV switching to DTS
    would go quiet on it rather than fall back, and this TV changes format with the material.
    """
    s = _shell_code("linux/antinode-spdif.sh")
    assert "ANTINODE_TOSLINK_DECODER:-ffmpeg" in s, "ffmpeg must remain the default arm"
    assert "spdif-ac3" in s and "-f spdif" in s, "both arms must be present"
    setup = _shell_code("linux/toslink-setup.sh")
    assert "spdif-ac3.c" in setup, "the installer must build the native decoder"
    # Optional, not required: a machine without libavcodec headers still gets a working input.
    assert "ffmpeg decoder arm still works" in _read("linux/toslink-setup.sh"), (
        "a missing dev package must cost 19 ms, not the optical input"
    )


def test_the_tee_propagates_the_clock_across_cards_for_its_capture_cable():
    """B8 again, one card over -- and the fix is an omitted test, which is easy to re-add by tidying.

    `propagate_shift()` required `!strcmp(card, refcard)` on the CAPTURE cable, which quietly
    excluded the whole second snd-aloop card: the feeder's copy runs
    `hw:Loopback2,1,1 -> plughw:Loopback,0,0`, so its reference is on `Loopback` and its capture on
    `Loopback2`, and the propagation skipped it every second for as long as that card has existed.
    Measured 2026-09-06 with a film playing: `Loopback` cables at 100005/100006 against `Loopback2`
    flat at 100000 -- 50-60 ppm across a plain copy, 144-173 frames a minute.

    The fan-out loop KEEPS its same-card test, so this guard checks the asymmetry rather than the
    absence of a string: removing it there would be a different topology nothing has measured.
    """
    src = _read("linux/antinode-tee.c")
    start = src.index("static void propagate_shift(")
    body = src[start:src.index("\n}", start)]
    code = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith(("*", "/*")))

    cap_branch = code[code.index("if (capname"):code.index("for (int i = 1")]
    assert "strcmp" not in cap_branch, (
        "the capture cable must be propagated to whatever card it is on; a same-card test here "
        "silently excludes the second snd-aloop card, which is where the optical input lives"
    )
    fan_branch = code[code.index("for (int i = 1"):]
    assert "strcmp(card, refcard)" in fan_branch, (
        "the fan-outs must keep their same-card test -- they are this tee's own outputs"
    )


def test_the_visualisation_tap_is_a_sibling_write_and_never_blocks_the_audio():
    """The direct path has no `antinode-tee`, so the spectrum and the bus meter need a feed.

    It comes from `spdif-out`, which already has the samples, as a SECOND cable written in parallel
    -- a sibling, not a hop, so the audio path stays one cable deep and pays no latency for it.

    **It cannot be fed from CamillaDSP's own level API instead**, which is the obvious idea and is
    circular: the engine reports only on channels its pipeline consumes, so an input the current
    mixer does not route reads exact digital zero however loud it really is. Narrowing the mixer
    then erases the evidence needed to widen it again -- and that stranded this appliance in 2.1
    with a 5.1 film playing. The meter needs the SOURCE, before the mixer, which is what this cable
    carries. No upstream change would fix that; it is inherent to measuring inside the pipeline.

    The audio thread's whole involvement must be a trylock and a copy. An ALSA write to a cable some
    visualiser may have stopped reading has no place on a loop with a 2.7 ms deadline -- that is
    `antinode-tee`'s lesson, and CLAUDE.md's rule that an instrument must not become the fault.
    """
    src = _read("linux/spdif-out.c")
    start = src.index("    for (;;) {\n        int block_dropout")
    end = src.index("atomic_store(&g_running, 0);")
    loop = "\n".join(
        l for l in src[start:end].splitlines() if not l.lstrip().startswith(("*", "/*", "//"))
    )
    assert "tap_offer(" in loop, "the audio loop must offer its frames to the tap"
    assert "snd_pcm_writei(tap_pcm" not in loop, (
        "the tap's ALSA write belongs on the tap thread, not on the loop with the deadline"
    )

    offer = src[src.index("static void tap_offer("):]
    offer = offer[:offer.index("\n}")]
    assert "pthread_mutex_trylock" in offer, (
        "tap_offer must TRY the lock and give up -- a plain lock lets a stalled tap thread hold the "
        "audio thread, which is the fault this design exists to avoid"
    )
    assert "tap_dropped" in offer, "frames the tap could not take must be counted, not silently lost"

    bridge = _shell_code("linux/antinode-spdif.sh")
    assert "ANTINODE_TOSLINK_TAP" in bridge and "--tap" in bridge, "the bridge must be able to enable it"


def test_the_decoder_does_not_hold_forty_milliseconds_of_audio_in_stdio():
    """glibc's BUFSIZ on a stereo stdout is 2048 frames -- 42.7 ms -- and it cost a day.

    `spdif-decode` writes 4 bytes a frame. Block-buffered at the default 8192, it emits NOTHING for
    2048 frames and then hands over 42.7 ms at once. `spdif-out`'s ring is targeted at 2064 frames,
    so ONE delivery period was the entire ring, and every symptom followed: fill reaching 0 in most
    windows, ~1.6 dropouts a second, 94 unlock-and-recentre events an hour, and the loop's ratio
    wandering -900..+100 ppm against the +/-200 its own header calls the operating range.

    Measured at the decoder's output, 500 reads of 1024 frames per arm, equal durations:

        8192 B : 232 gaps of 20-50 ms, 18 of 50-100, worst 51.6 ms
        1024 B :   0                 ,  0          , worst 10.2 ms   <- the DMA period, the floor

    The rule this guards is not "small buffers": it is that a stage on a latency path must not hold
    more audio than the stage downstream is sized to absorb, and that the syscall rate this was
    protecting never needed 42 ms of latency to achieve. 1024 bytes is 187 writes a second.
    """
    src = _read("linux/spdif-decode.c")
    m = re.search(r"static char outbuf_mem\[(\d+)\];", src)
    assert m, "the streaming decoder must set its own stdout buffer, not inherit BUFSIZ"
    size = int(m.group(1))
    assert "setvbuf(stdout, outbuf_mem, _IOFBF" in src, "it must be applied with setvbuf"
    # 4 bytes a frame at 48 kHz. Must stay well under the consumer's ring target (2064 frames).
    frames = size // 4
    assert frames <= 512, (
        f"{size} bytes is {frames} frames ({frames / 48.0:.1f} ms) held in stdio; spdif-out's ring "
        "targets 2064 frames, and a delivery period near that size empties it"
    )
    assert size >= 256, "unbuffered would be a write syscall per frame, 48000 a second"


def test_the_deframed_arm_drops_spdif_decode_and_stays_off_the_pcm_path():
    """Deframing on the Pico removes a process; it must not remove the PCM path's safety.

    Two things this guards, and the second is the one that would be found by ear at 11pm:

    * the deframed arm must not run `spdif-decode` at all -- if it does, the saving is a process
      that is still there and the claim in the log is wrong;
    * it must stay INSIDE the bitstream arm. On linear PCM the TV sends no IEC 61937 preambles, so
      the firmware's deframer emits nothing whatever and a deframed PCM path is silent. The PCM arm
      also keeps `spdif-decode` for a second reason: it bounds a raw burst that would otherwise be
      played as full-scale white noise at dialogue volume.
    """
    s = _shell_code("linux/antinode-spdif.sh")

    assert "--deframed" in s and "--framed" in s, "the deframed arm is not wired at all"
    assert 'DEFRAME="${ANTINODE_TOSLINK_DEFRAME:-0}"' in s, (
        "it must default OFF: the audio is verified bit-exact offline, but nothing here counts as "
        "working until it has been heard")
    assert '[ "$FRONTEND" = usb ] || DEFRAME=0' in s, (
        "the PIO front end has no firmware to ask for bursts")

    # The deframed pipeline, from its flag to the end of that branch.
    i = s.index("--deframed")
    branch = s[i:s.index("elif", i)]
    # `dec` is the FUNCTION that runs spdif-decode, and the arm never spells the binary out. A
    # first version of this guard asserted `"spdif-decode" not in branch` and passed happily with
    # `dec --expect bitstream` injected straight back into the pipeline -- it was checking for a
    # token that cannot appear there. Caught only by breaking the script on purpose.
    import re as _re
    assert not _re.search(r"\bdec\b", branch), (
        f"the deframed arm still runs spdif-decode via `dec`, so it deleted no process: {branch!r}")
    assert "--framed" in branch, "the decoder was not told the framing is already gone"

    # The PCM arm must be untouched by any of this.
    pcm = s[s.index("--expect pcm"):]
    assert "--deframed" not in pcm, "PCM has no preambles; a deframed PCM path is silent"


def test_the_display_is_installed_from_the_repo_and_not_typed_into_an_ssh_session():
    """A fix that does not survive a reboot is not a fix, and a screen is no exception.

    The failure this prevents is quiet rather than loud: the panel keeps working until the next
    reinstall, and then the backlight rule is gone and the screen is lit all night, or the unit is
    gone and there is no screen at all with nothing in the logs to say why. Everything the display
    needs is in the repo and laid down by an installer line.
    """
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    setup = (root / "linux" / "display-setup.sh").read_text()
    unit = (root / "linux" / "antinode-display.service").read_text()
    pi = (root / "linux" / "pi-setup.sh").read_text()
    plan = (root / "linux" / "cpu-plan.conf").read_text()

    assert "./linux/display-setup.sh" in pi, "provisioning must build and install the display"
    assert "ANTINODE_SKIP_DISPLAY" in pi, "a headless appliance must be able to skip it"

    # The unit is a TEMPLATE. Copying it verbatim onto a live appliance replaced a working
    # --capture with the placeholder once and took playback down, so the installer substitutes and
    # the template keeps the placeholders.
    assert "User=pi" in unit and "/home/pi/" in unit, "the unit is a template with placeholders"
    assert "sed -e" in setup and "systemd/system/antinode-display.service" in setup, \
        "the installer must substitute the user and paths, never cp the template"

    # The backlight is CHECKED, never "fixed". Raspberry Pi OS already ships the chgrp-to-video
    # rule this repo briefly duplicated (/usr/lib/udev/rules.d/60-backlight.rules, measured on the
    # appliance 2026-09-26), and a second copy of a mechanism that exists is the one-owner rule
    # broken in the install path. What must survive is the VERIFICATION, because a screen that
    # silently never dims is the failure nobody notices until the room is lit all night.
    assert "/sys/class/backlight" in setup, "the installer must check the backlight is writable"
    assert "never dim" in setup, "and must say so loudly when it is not"
    assert not (root / "linux" / "99-antinode-backlight.rules").exists(), \
        "the duplicated udev rule should stay deleted; Pi OS ships 60-backlight.rules"

    # Cores 2 and 3 are isolcpus and belong to the audio path. A screen may not be on them, and
    # the placement has to be a declared fact in the install path rather than a taskset somebody
    # typed -- which is where the audio pinning was on 2026-09-06, and it would have died at the
    # next reboot.
    assert "ANTINODE_CPU_DISPLAY=0-1" in plan
    assert "CPUAffinity=0-1" in unit, "the display may never share a core with the audio path"
    assert "Nice=5" in unit, "the display yields: a dropped frame is invisible, a dropped sample is not"

    # The generated header must not silently diverge on the appliance.
    assert "display-constants.h" in setup, "the installer must check the generated header"


def test_the_bridge_can_size_spdif_outs_own_ring():
    """`--buffer-us` must reach every arm, or the knob silently does nothing.

    This is the "cable write end" row of the latency budget -- 26 ms measured -- and it was a flag
    on `spdif-out` all along that the service script never passed. A drop-in setting the env var
    would have looked like it worked and changed nothing, which is the worst of both.

    The default must also be a value `spdif-out` will ACCEPT. It enforces four write periods of
    ALSA ring -- `--period 128` needs 512 frames, 10667 us -- and below that it refuses to start
    and says so on stderr. That refusal cost the room its audio on 2026-09-20: --buffer-us was
    walked down to 6000 and then 4000, spdif-out declined to start at both, and because the walk
    only summed fault counters it read the silence of a missing process as a perfect score. A
    default under the floor would ship that silently, so it is checked here against the same
    arithmetic the program uses.
    """
    s = _shell_code("linux/antinode-spdif.sh")
    m = re.search(r'BUFFER_US="\$\{ANTINODE_TOSLINK_BUFFER_US:-(\d*)\}"', s)
    assert m, "the knob is not readable from the env with a default"
    pm = re.search(r'PERIOD_OUT="\$\{ANTINODE_TOSLINK_PERIOD:-(\d*)\}"', s)
    assert pm, "the period knob is gone; the floor below depends on it"
    assert s.count("$PERIOD_ARG") == s.count("$BUFFER_ARG"), (
        "every arm carrying --buffer-us must also carry --period, or the floor they share is set "
        "by one value and enforced against another")
    if m.group(1):
        us = int(m.group(1))
        period = int(pm.group(1)) if pm.group(1) else 128   # spdif-out's own default
        floor = 4 * period * 1000000 // 48000     # four write blocks, in microseconds
        assert us >= floor, (
            f"the default --buffer-us {us} is below spdif-out's four-period floor of {floor} "
            f"for --period {period}; it "
            f"would refuse to start and the appliance would be silent with every counter at zero")
    assert s.count("$BUFFER_ARG") == s.count('--target-ms "$TARGET_MS"'), (
        "every arm that sets --target-ms must also carry --buffer-us, or the knob reaches only some")


def test_the_real_time_conditions_are_installed_not_typed():
    """Governor, USB autosuspend and threaded IRQs must survive a reboot.

    CPU pinning lived in an ssh session once and died at the next reboot; CLAUDE.md has a whole
    section on it ("A fix that does not survive a reboot is not a fix"). These are the settings
    that decide whether a small buffer is safe at all, so they belong in the install path.
    """
    setup = _shell_code("linux/pi-setup.sh")
    assert "antinode-rt.service" in setup, "the RT unit is not installed by the installer"
    assert "threadirqs" in setup, "threaded IRQs are not requested"
    # The cmdline is a single line and a newline there stops the machine booting. Whatever edits it
    # must keep the backup-and-check shape the isolcpus edit already uses.
    assert setup.count("antinode-bak") >= 2, (
        "every cmdline.txt edit needs the backup-and-restore guard, not just the first one")

    unit = (ROOT_P / "linux" / "antinode-rt.service").read_text() if False else \
        open(os.path.join(ROOT, "linux", "antinode-rt.service"), encoding="utf-8").read()
    assert "performance" in unit and "scaling_governor" in unit
    assert "power/control" in unit, "USB autosuspend is not disabled"
    assert "Type=oneshot" in unit and "RemainAfterExit" in unit
    # It must never be why the appliance fails to boot.
    assert unit.count("|| true") >= 2, "a board without a governor is not a failure"


def test_the_rt_kernel_never_overwrites_the_stock_one():
    """A kernel that does not boot cannot be fixed over ssh.

    Recovery means powering down, pulling the SD card and editing config.txt on another machine, so
    the install is built to make that unlikely and to make the fix one line: the stock kernel is
    never touched, the RT kernel gets its own name and its own module directory (LOCALVERSION), and
    selecting it is a single appended line that `revert` removes.
    """
    inst = _shell_code("linux/rt-kernel-install.sh")
    build = _shell_code("linux/rt-kernel-build.sh")

    assert "kernel-rt-antinode.img" in inst, "the RT kernel must have its own name"
    assert "LOCALVERSION" in build and "rt-antinode" in build, (
        "without a local version the RT modules collide with the stock kernel's")
    assert "antinode-prert-bak" in inst, "config.txt must be backed up before the first edit"
    assert "revert" in inst and "sed -i '/^kernel=kernel-rt-antinode.img/d'" in inst, (
        "revert must remove exactly the line install added, and nothing else")
    # Modules before the image: a kernel that boots without its modules comes up with no sound card
    # and no network, which is worse to debug from than not booting.
    assert inst.index("modules...") < inst.index("kernel image"), (
        "install the modules before the kernel image")

    # The overlays are what make the sound card work, and this script REPLACES them. It backed up
    # config.txt from the start and not these, so recovery meant reinstalling a Debian package --
    # a bad thing to discover while the appliance is silent.
    assert "antinode-boot-firmware-prert.tar.gz" in inst, "the overlays are overwritten unbacked"
    assert inst.index("backing up the stock device trees") < inst.index("kernel image"), (
        "the backup must happen BEFORE the thing it protects is overwritten")
    assert "/var/backups/" in inst, (
        "the backup must not live in /boot/firmware -- a backup stored inside the thing it "
        "protects is not a backup, and that partition is FAT and small")
    assert "restore-boot" in inst, "there is no way to put the stock overlays back"

    # The build must refuse to ship a kernel that is not actually RT -- that failure is invisible
    # until cyclictest says nothing improved.
    assert "CONFIG_PREEMPT_RT=y" in build and "refusing to build" in build, (
        "the build must verify the preemption model rather than assume olddefconfig kept it")
    # The other members of the preemption choice have to be turned OFF explicitly.
    for opt in ("PREEMPT_NONE", "PREEMPT_VOLUNTARY"):
        assert f"--disable {opt}" in build, f"{opt} must be disabled or the choice may not move"


def test_the_low_latency_settings_are_in_the_unit_not_a_drop_in():
    """What took the optical path from 178 ms to 97 must survive a reinstall.

    These are design, not per-machine: the same on any board. A hand-made drop-in survives a reboot
    and dies at the next `toslink-setup.sh`, which is the distinction CLAUDE.md's "a fix that does
    not survive a reboot is not a fix" section is about.
    """
    unit = open(os.path.join(ROOT, "linux", "antinode-spdif.service"), encoding="utf-8").read()

    assert "CPUSchedulingPolicy=fifo" in unit, "the bridge must get a real-time class"
    assert "CPUSchedulingPriority=10" in unit, "and it must sit BELOW the engine's 25 and tee's 20"
    assert "ANTINODE_TOSLINK_BUFFER_US=16000" in unit, "the measured ring floor is not persisted"

    # --target-ms keeps ONE owner: the script's default. Repeating it here would make two places to
    # change it, and 52 is a measured floor rather than a preference.
    assert "ANTINODE_TOSLINK_TARGET_MS" not in unit, (
        "target-ms belongs to antinode-spdif.sh's default, not to the unit")

    # The priority ordering is load-bearing: a feeder that preempts its consumer starves it.
    prio = int(unit.split("CPUSchedulingPriority=")[1].split()[0])
    assert prio < 20, f"priority {prio} would preempt the tee (20) and the engine (25)"


def test_the_ac3_decoder_choice_reaches_every_arm():
    """A flag the script never passes is a setting that silently does nothing.

    This exact failure happened on 2026-09-19: an A/B of the two decoders was run through an env
    var that nothing read, so both arms measured libavcodec and the result looked like "the change
    made no difference". The repo already records the same shape once -- a patch that matched
    nothing while the build hid it.
    """
    s = _shell_code("linux/antinode-spdif.sh")
    assert 'AC3_DECODER="${ANTINODE_TOSLINK_AC3_DECODER:-}"' in s, "the knob is not readable"
    # Every spdif-ac3 invocation must carry it, or the arm reached depends on the format detected.
    import re as _re
    calls = _re.findall(r"spdif-ac3[^|\n]*", s)
    assert calls, "no spdif-ac3 invocation found at all"
    for c in calls:
        assert "$AC3_ARG" in c, f"an spdif-ac3 arm cannot see the decoder choice: {c.strip()}"


def test_no_stage_paces_its_output_with_a_null_setvbuf_buffer():
    """`setvbuf(stream, NULL, _IOFBF, n)` does not give you n, and the call still returns 0.

    With a NULL buffer glibc allocates its own on the next write and sizes it from the stream's
    block size -- 8192 for a pipe. spdif-decode.c did exactly this, so a call whose comment claimed
    "5.3 ms of pacing" delivered 42.67 ms, and spdif-out's ring was sized around the resulting
    2048-frame lump for months. The failure is invisible at runtime, which is why this is checked
    in the source.
    """
    import re as _re
    for name in ("spdif-decode.c", "spdif-ac3.c", "spdif-out.c"):
        src = open(os.path.join(ROOT, "linux", name), encoding="utf-8").read()
        # Comments FIRST. The fix for this very bug quotes the broken call in its own comment, and
        # a regex over raw source then fails on the explanation rather than the code -- which is
        # the prose-versus-source trap CLAUDE.md names, and which caught this guard on its first
        # run.
        src = _re.sub(r"/\*.*?\*/", "", src, flags=_re.S)
        src = _re.sub(r"//[^\n]*", "", src)
        for call in _re.findall(r"setvbuf\s*\([^;]*\)", src):
            if "stdout" not in call:
                continue
            assert "NULL" not in call, (
                f"{name}: setvbuf with a NULL buffer ignores the size and leaves glibc's 8192 -- "
                f"pass a real array: {call}")


def test_no_loopback_cable_is_slaved_to_another_cards_clock():
    """`timer_source` is refused on both cards, because it welds the cable's period to the DAC's.

    Tried on 2026-09-19 on Loopback2, the cable between spdif-out and the engine. The intent was
    good -- both its ends already run on this appliance's DAC clock, so ticking it on the DAC's
    period interrupts rather than on 4 ms jiffies should have been free, and should have let
    --buffer-us follow the smaller tick down from 16000.

    It took all TOSLINK audio down instead. spdif-out would not start, and the kernel said why:

        snd_aloop: Period size (192 frames) of loopback device is not corresponding to
        timer resolution (10666666 nsec = 512 frames) of card timer 0,0,0.
        Use period size of 512 frames for loopback device.

    Slaving does not merely SUGGEST the timer's granularity, it REQUIRES the loopback period to
    equal it exactly. The DAC's period is chunk/2, so the cable's period becomes a function of
    CamillaDSP's chunksize -- and every future chunk change would silently kill the optical path
    with no counter to name it. That coupling is the reason this stays reverted, not the 4 ms.

    The buffer granularity it was bought for was real but small: --buffer-us 12000 fails with 427
    dropouts against 16000 clean, which is 4 ms of the 88.3 ms total.
    """
    conf = open(os.path.join(ROOT, "linux", "antinode-loopback.conf"), encoding="utf-8").read()
    line = [l for l in conf.splitlines() if l.startswith("options snd-aloop")]
    assert line, "the modprobe options line is gone"
    assert "timer_source" not in line[0], (
        "timer_source welds the loopback period to the timer card's period, and the DAC's period "
        "is chunksize/2 -- setting it means a later chunk change kills TOSLINK with no counter "
        f"saying so. Measured 2026-09-19; see the docstring for the kernel's own refusal: {line[0]}")


def test_the_runaway_threshold_clears_the_delivery_quantum_at_every_target():
    """spdif-out must not unlock on the sawtooth its own input arrives as.

    The ring's swing is set by the DELIVERY QUANTUM, not by the target: ffmpeg hands over a whole
    1536-frame AC-3 frame at once, because a frame cannot be decoded until it is complete. Measured
    on the appliance 2026-09-19 at target 1632: fill 512..2816 -- 1184 frames above target -- with
    313 input gaps per 10 s, a rate of 31.3 Hz against the 31.25 Hz AC-3 frame rate. No gap fell in
    the 5-20 ms or >50 ms buckets, so that swing is the codec and not a stall.

    The threshold was `target * 2`, which scales with the target while that swing does not. It had
    margin at 1632 and none at 1152, so it silently forbade the lower targets this path is being
    tuned toward -- and would have presented as unexplained unlocks on ordinary audio rather than as
    a refusal to run. Headroom above target must therefore be at least one full burst at EVERY
    target the option allows, which is what this checks by evaluating the real expression.
    """
    src = open(os.path.join(ROOT, "linux", "spdif-out.c"), encoding="utf-8").read()

    # The comparison must go through a named threshold -- inline arithmetic is how the bug read.
    assert len(re.findall(r"fill > RUNAWAY", src)) == 2, (
        "both the unlock and the recentre must test the same named threshold")
    assert not re.search(r"fill > target\s*\*", src), "the threshold is proportional to target again"

    burst = int(re.search(r"const size_t BURST\s*=\s*(\d+)", src).group(1))
    assert burst == 1536, f"BURST is one AC-3 frame, 6 blocks x 256 samples, not {burst}"

    expr = re.search(r"const size_t RUNAWAY\s*=\s*([^;]+);", src).group(1).strip()
    assert re.fullmatch(r"[\w\s*+/()-]+", expr), f"unexpected tokens in the threshold: {expr!r}"

    # 512 is the floor spdif-out clamps --target-ms to; 4096 is RING_FRAMES / 2, the ceiling.
    for target in (512, 768, 1024, 1152, 1632, 2064, 4096):
        value = eval(expr, {"__builtins__": {}}, {"target": target, "BURST": burst})
        assert value - target >= burst, (
            f"at target {target} the threshold leaves only {value - target} frames of headroom, "
            f"less than the {burst}-frame burst the input legitimately arrives in -- this unlocks "
            f"on ordinary audio")
        assert value < 8192, f"at target {target} the threshold {value} exceeds RING_FRAMES"


def test_the_declared_layout_hint_is_published_and_cleared_with_the_pipeline():
    """F14: `spdif-ac3` publishes the layout the bitstream declares, and it never outlives it.

    The hint means "a decoder is running right now and this is what it said". A file left behind by
    a stopped pipeline would tell the routing that a 5.1 programme is still playing long after the
    television went quiet, which is the same class of fault it was written to fix -- a layout
    asserted from something other than the stream in front of it.

    It lives in /dev/shm because that is tmpfs on this appliance and the root filesystem is an SD
    card; see CLAUDE.md on treating every write as expensive.
    """
    src = open(os.path.join(ROOT, "linux", "spdif-ac3.c"), encoding="utf-8").read()
    path = re.search(r'#define LAYOUT_PATH "([^"]+)"', src)
    assert path, "spdif-ac3 does not define the hint path"
    assert path.group(1).startswith("/dev/shm/"), (
        f"the hint must live in tmpfs, not on the SD card: {path.group(1)}")

    # Published only where the decoder has just noticed a CHANGE, never once per frame.
    body = src[src.index("avcodec_receive_frame"):]
    assert "publish_layout(nch);" in body, "the declared count is never published"
    # Only a layout the decoder can NAME. Measured 2026-09-20 across a real format change:
    # "AC-3 ? -- 5 channel(s)" for 32 ms, between two 5.1 readings. Publishing a count the decoder
    # itself labels unknown asserts a shape nothing declared, and could cost a routing rebuild on
    # a transient.
    assert "what[0] != '?'" in body[:body.index("publish_layout(nch);") + 40], (
        "an unnamed layout must not be published -- leave the last good declaration standing")
    guard = body[:body.index("publish_layout(nch);")]
    assert "nch != last_nch" in guard, (
        "publish_layout must sit inside the layout-change branch -- a write per frame would put "
        "the filesystem on a sample-carrying thread")

    unit = open(os.path.join(ROOT, "linux", "antinode-spdif.service"), encoding="utf-8").read()
    for directive in ("ExecStartPre", "ExecStopPost"):
        line = [l for l in unit.splitlines()
                if l.startswith(directive) and path.group(1) in l]
        assert line, f"{directive} does not clear {path.group(1)}; a stale hint would outlive it"
        assert line[0].startswith(f"{directive}=-"), (
            f"{directive} must tolerate the file being absent (leading '-'), or a first start "
            f"fails: {line[0]}")


def test_the_rt_kernel_is_built_with_a_1ms_tick():
    """CONFIG_HZ is a Kconfig CHOICE, so the losers must be disabled explicitly.

    bcm2712_defconfig leaves it at 250 -- a 4 ms tick, measured on the appliance 2026-09-20 from
    /proc/timer_list. snd-aloop's cables advance on that tick and cannot be serviced faster than
    it, which is exactly why `--buffer-us 12000` (a 144-frame period, 3 ms) fails with 427 dropouts
    while 16000 (192 frames, 4 ms) is clean. The boundary is the tick.

    The same file already carries this lesson for the preemption model: `olddefconfig` keeps the
    default member of a choice and the build looks fine, so the failure is invisible until
    something measures it. Asserted here rather than trusted, and the build script refuses to
    finish if it did not stick.
    """
    src = open(os.path.join(ROOT, "linux", "rt-kernel-build.sh"), encoding="utf-8").read()
    assert "--enable HZ_1000" in src, "the 1 ms tick is not selected"
    for loser in ("HZ_100", "HZ_250", "HZ_300"):
        assert f"--disable {loser}" in src, (
            f"{loser} is not disabled -- olddefconfig will keep it and silently build a 4 ms tick")
    assert "CONFIG_HZ=1000" in src, "the build does not verify the tick rate actually stuck"


def test_the_toslink_unit_does_not_second_guess_the_scripts_tuning_defaults():
    """`--target-ms` and `--buffer-us` have ONE owner: antinode-spdif.sh's defaults.

    The unit used to set ANTINODE_TOSLINK_BUFFER_US=16000, directly beneath a comment explaining
    that --target-ms is deliberately NOT set there for exactly that reason. It silently won:
    2026-09-20 the script's default was lowered to 12000 on the evidence of a 150 s clean run, the
    installer put it in place, and the appliance kept running 16000 because the unit overrode it.
    Nothing reported a conflict. The measurements live beside the defaults in the script, so the
    unit must not carry a copy that can drift away from them -- and the stale comment claiming the
    target default was 52, long after it had been 34 and then 28, is what that drift looks like.
    """
    unit = open(os.path.join(ROOT, "linux", "antinode-spdif.service"), encoding="utf-8").read()
    for var in ("ANTINODE_TOSLINK_BUFFER_US", "ANTINODE_TOSLINK_TARGET_MS"):
        bad = [l for l in unit.splitlines()
               if l.startswith("Environment=") and var in l]
        assert not bad, (
            f"{var} is set in the unit as well as in antinode-spdif.sh; the unit wins and the "
            f"script's measured default is silently discarded: {bad}")


def test_the_incremental_ac3_arm_never_guesses_and_never_hides_a_miss():
    """Block-at-a-time AC-3 decode: emit early only on a LEARNED threshold, and count every miss.

    An a52_block that reads past the bytes that have arrived produces about 5 ms of partly-padding
    samples, and nothing downstream can see it -- every other counter in the appliance reads clean
    while it happens. It also cannot be undone: the exponent and coupling state it reuses, and the
    IMDCT overlap, live in an allocation whose size is not public, so the decoder cannot be saved
    and restored around a speculative attempt.

    So the arm never attempts a block until a whole-frame decode has recorded how far liba52
    actually read (`state->buffer_start`, public in a52_state_t), plus a margin. Measured on 488
    captured frames of the real 640 kbps stream: 1949 blocks emitted early, 0 violations, and the
    output byte-identical to the whole-frame decode.
    """
    src = open(os.path.join(ROOT, "linux", "spdif-ac3.c"), encoding="utf-8").read()

    # rindex, not index: both functions are forward-declared before the deframer that calls
    # them, and slicing from the DECLARATION picks up an empty body that passes nothing.
    body = src[src.rindex("static int a52_inc_feed"):src.rindex("static int a52_inc_finish")]
    assert "if (!inc_need_frame || !inc_need[inc_next]) return 0;" in body, (
        "the incremental arm must refuse to run before its thresholds are learned; a speculative "
        "block cannot be rolled back")
    assert "inc_violations++" in body, "a block that read past the data must be counted"

    fin = src[src.rindex("static int a52_inc_finish"):]
    assert "if (want_t > inc_need[inc_next])" in fin, (
        "thresholds must only ever rise -- a compact frame lowering one that another frame proved "
        "too small makes the fault intermittent")

    # The counter has to be reachable from an OFFLINE run too, which is where this is verified
    # against the whole-frame decode; the ten-second tick never fires on a capture.
    assert src.count("incremental: %ld block(s) early") == 2, (
        "the violation counter must print on the tick AND at exit")


def test_the_optical_input_ships_the_libavcodec_decoder():
    """The block-at-a-time liba52 arm stays in the tree, but it is not the default.

    Measured on the appliance 2026-09-27: stereo music, wrapped by the television in a 5.1 AC-3
    stream, read from `spdif-out`'s own tap cable before the bus, both decoders on the same stream:

        block-at-a-time liba52   [-240.0, -94.8, -22.4, -240.0, -21.5, -94.8]   stereo on C, RL
        libavcodec               [ -22.1, -21.0, -94.9, -240.0, -94.9, -94.9]   stereo on FL, FR

    The arm's own gate had checked the channel map on real 5.1 content and could not clear stereo,
    because four channels were silent in both decoders. That was the hazard it named: the wrong
    speakers, days later, with every counter clean. In the room it made the graphs go dark and the
    goniometer draw nothing, and it held the routing on the wide layout because C and RL never went
    quiet. The 8.7 ms it saves is not worth a wrong map, so libavcodec is the default and the arm
    stays opt-in.
    """
    src = open(os.path.join(ROOT, "linux", "antinode-spdif.sh"), encoding="utf-8").read()
    assert 'AC3_INCREMENTAL="${ANTINODE_TOSLINK_INCREMENTAL:-0}"' in src, (
        "the block-at-a-time liba52 arm must be opt-in: on stereo-in-5.1 it puts the pair on C and "
        "RL (measured 2026-09-27)")
    assert 'AC3_DECODER="${ANTINODE_TOSLINK_AC3_DECODER:-}"' in src, (
        "empty means libavcodec, which is what ships")


def test_chain_latency_recognises_an_engine_capturing_the_card_it_plays_on():
    """Analog direct must be summed as ADC -> chunk -> DAC, not as the bus path.

    Before the `analog` case existed, chain-latency.sh saw an engine capture that was not
    Loopback2, concluded "engine on the tee fan-out", and summed the optical, bus and fan-out rows
    into 114.8 ms for a path measured at ~16 ms -- none of those buffers carries a sample the
    listener hears once the engine reads the ADC8x. It reported a seven-fold regression for the
    change that removed them. The path is decided by comparing the engine's capture and playback
    devices in its own live.yml, because same-card is the property that makes it analog direct.
    """
    s = _shell_code("scripts/chain-latency.sh")
    assert 'read -r ENGCAP ENGPB' in s, "the engine's playback device is not read beside its capture"
    assert '"$ENGPB") PATHK=analog' in s, "a capture on the playback card is not recognised"
    assert 'if (pathk == "analog")' in s, "the analog path is not summed on its own"
    # The decision must precede the first row, or the optical rows print untagged.
    assert s.index("PATHK=analog") < s.index('"$FE_LABEL" "$FE_MS"'), (
        "the path is decided after the optical rows are printed, so they cannot be tagged")
