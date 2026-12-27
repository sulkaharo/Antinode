"""Shared capture: ONE dsnoop open of the loopback, fanned out to the engine AND the tap.

The bug this closes: an snd-aloop capture subdevice is point-to-point, so the live-spectrum
tap opened alongside CamillaDSP landed on a different, empty subdevice and every remote graph
read digital silence. capshare routes both readers through one bare dsnoop. The reliability
piece -- clearing an ORPHANED SysV ring a hard-killed engine leaves behind -- is what makes it
safe for the always-on appliance. These pin the pure parts; the ALSA sharing is verified on
the Pi.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from corrector import capshare, plat   # noqa: E402


def test_the_block_is_two_bare_dsnoops_on_one_ipc_key():
    """Two bare dsnoop names on ONE ipc_key: the engine (NAME) creates the ring, the tap (SNOOP)
    attaches to it. Two NAMES because a second opener of the same name fails "unable to open
    slave" (the snd-aloop slave is exclusive); a different name on the same key attaches. Bare
    (not a plug) so PortAudio enumerates the tap's; a plug over the dsnoop broke the engine."""
    blk = capshare._block("hw:Loopback,1,0", 44100, "S32_LE", 2)
    assert f"pcm.{capshare.NAME} {{" in blk and f"pcm.{capshare.SNOOP} {{" in blk
    assert "type plug" not in blk, "a plug over the dsnoop is what conflicted; keep it bare"
    assert blk.count("type dsnoop") == 2, "one dsnoop name per reader, sharing the ring"
    assert blk.count(f"ipc_key {capshare._IPC_KEY}") == 2, "same key -> one shared ring"
    assert blk.count('slave { pcm "hw:Loopback,1,0"; rate 44100; format S32_LE; channels 2 }') == 2
    assert blk.strip().startswith(capshare.BEGIN) and blk.strip().endswith(capshare.END)


def test_loopback_hw_recognises_the_loopback_and_ignores_a_dac():
    """A loopback yields its raw hw: endpoint for the dsnoop slave; a USB DAC yields None so
    shared_capture leaves it untouched."""
    assert capshare._loopback_hw("plughw:Loopback,1,0") == "hw:Loopback,1,0"
    assert capshare._loopback_hw("hw:Loopback,1,0") == "hw:Loopback,1,0"
    assert capshare._loopback_hw("hw:USB,0,0") is None
    assert capshare._loopback_hw("") is None


def test_non_loopback_and_non_linux_pass_through_unchanged():
    """Only the loopback is exclusive in the way that starved the tap. An analog ADC, or any
    non-Linux host, must get its device back verbatim -- for both the engine and the tap."""
    assert capshare.shared_capture("hw:USB,0,0") == "hw:USB,0,0"
    assert capshare.tap_capture("hw:USB,0,0") == ("hw:USB,0,0", 0), "tap: device as-is, rate 0"
    if not plat.IS_LINUX:
        assert capshare.shared_capture("plughw:Loopback,1,0") == "plughw:Loopback,1,0"
        assert capshare.tap_capture("plughw:Loopback,1,0") == ("plughw:Loopback,1,0", 0)


def test_default_params_are_airplays_native_when_proc_is_unreadable():
    """When the loopback is not open yet (nothing streaming), /proc has no hw_params, so the
    dsnoop falls back to shairport's native 44.1k/S32_LE/stereo -- what the loopback locks to
    the moment AirPlay plays."""
    assert capshare._slave_params("hw:NoSuchCard,1,0") == (44100, "S32_LE", 2)


def test_parse_ipcs_pulls_key_id_and_attach_count():
    """clear_stale_ring reads `ipcs -m`: key (hex), id, then nattch as the 6th column. Parse it
    positionally and skip anything that is not a data row."""
    sample = ("------ Shared Memory Segments --------\n"
              "key        shmid      owner  perms  bytes  nattch  status\n"
              "0x00000cf0 65536      sulka  600    88200  0\n"
              "0x00000cf0 65537      sulka  600    88200  2\n"
              "0xdeadbeef 65538      sulka  600    4096   1\n")
    import subprocess
    saved = subprocess.run
    subprocess.run = lambda *a, **k: type("R", (), {"stdout": sample})()
    try:
        rows = capshare._parse_ipcs("shm")
    finally:
        subprocess.run = saved
    # key 0xcf0 == 3312, and both attach counts are read
    ours = [(i, n) for k, i, n in rows if k == capshare._IPC_KEY]
    assert (65536, 0) in ours and (65537, 2) in ours, ours


def test_clear_stale_ring_removes_only_an_orphaned_ring_never_a_live_one():
    """The gate that makes the cleanup safe: if ANY shm segment for our key still has a reader
    attached (a live tap), touch NOTHING and let the engine join the ring. Only when nothing is
    attached is the orphaned shm (and its semaphore) removed -- the stale segment that made a
    restart's open fail EINVAL."""
    if not plat.IS_LINUX:
        return
    import subprocess
    calls = []

    def fake_run(cmd, *a, **k):
        calls.append(cmd)
        if cmd[:1] == ["ipcs"]:
            if cmd[1] == "-m":                   # shared memory table
                return type("R", (), {"stdout": fake_run.shm})()
            return type("R", (), {"stdout":      # semaphore table (no nattch column)
                "key        semid  owner perms nsems\n0x00000cf0 5 sulka 600 1\n"})()
        return type("R", (), {"stdout": ""})()   # ipcrm

    saved = subprocess.run
    subprocess.run = fake_run
    try:
        # (1) a LIVE ring (nattch 1) -> nothing removed
        calls.clear()
        fake_run.shm = "key        shmid owner perms bytes nattch\n0x00000cf0 42 sulka 600 8 1\n"
        capshare.clear_stale_ring()
        assert not any(c[:1] == ["ipcrm"] for c in calls), "removed a ring a tap was holding"
        # (2) an ORPHANED ring (nattch 0) -> shm AND sem removed
        calls.clear()
        fake_run.shm = "key        shmid owner perms bytes nattch\n0x00000cf0 42 sulka 600 8 0\n"
        capshare.clear_stale_ring()
        rm = [c for c in calls if c[:1] == ["ipcrm"]]
        assert ["ipcrm", "-m", "42"] in rm, "orphaned shm not cleared"
        assert ["ipcrm", "-s", "5"] in rm, "orphaned semaphore not cleared"
    finally:
        subprocess.run = saved
