#!/usr/bin/env bash
# Bluetooth audio into the appliance, as a second streaming source beside AirPlay.
#
# The chain it builds:  phone --A2DP--> bluealsa --> bluealsa-aplay --> ALSA loopback cable 7
#                       --> the source arbiter --> the bus --> the tee --> the engines
#
# Bluetooth is not a playback device; like AirPlay it is where a signal ENTERS. It gets its OWN
# loopback cable rather than writing the bus, because the bus admits exactly one writer and the
# hardware input and AirPlay both want it too -- see docs/sources.md. Which cable reaches the bus
# is decided by corrector/arbiter.py, not by whoever opened the device first.
#
# Idempotent: safe to re-run.
set -euo pipefail
say() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

BIN="$HOME/.corrector/bin"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CABLE=7                                   # see feeder.BLUETOOTH_CABLE
NAME="${ANTINODE_BT_NAME:-Antinode}"

say "Installing bluez-alsa (the A2DP sink)..."
sudo apt-get update -qq
# bluez-alsa-utils brings bluealsa (the daemon) and bluealsa-aplay (the player). BlueZ itself is
# already on a Raspberry Pi OS image; this is only the audio half.
sudo apt-get install -y -qq bluez-alsa-utils python3-dbus python3-gi

say "Making the adapter a discoverable, pairable loudspeaker..."
# Class 0x200414: Audio/Video major, Loudspeaker minor. Phones show it with a speaker icon and,
# more usefully, offer it as an audio destination rather than as an unknown peripheral.
sudo python3 - "$NAME" <<'PY'
import re, sys
name = sys.argv[1]
path = "/etc/bluetooth/main.conf"
want = {"Name": name, "Class": "0x200414", "DiscoverableTimeout": "0",
        "PairableTimeout": "0", "AlwaysPairable": "true"}
try:
    txt = open(path).read()
except OSError:
    txt = "[General]\n"
for key, value in want.items():
    line = f"{key} = {value}"
    # Replace the setting whether it is live or commented out; append if absent entirely.
    pat = re.compile(rf"^\s*#?\s*{key}\s*=.*$", re.M)
    txt = pat.sub(line, txt, count=1) if pat.search(txt) else txt.replace(
        "[General]", "[General]\n" + line, 1)
open(path, "w").write(txt)
print(f"  main.conf: {', '.join(f'{k} = {v}' for k, v in want.items())}")
PY

say "Giving bluez-alsa exclusive ownership of A2DP..."
# PipeWire's bluez monitor registers A2DP media endpoints with BlueZ, and so does bluealsa. Two
# implementations cannot both own the endpoint: whichever registers first wins, which made
# Bluetooth playback intermittent in exactly the way that is hardest to diagnose -- BlueZ created a
# transport on connect and bluealsa reported no PCM for it, so the appliance saw a connected device
# that never produced a sample. Turning the monitor off leaves one owner.
if command -v wireplumber >/dev/null 2>&1; then
    mkdir -p "$HOME/.config/wireplumber/wireplumber.conf.d"
    cat > "$HOME/.config/wireplumber/wireplumber.conf.d/50-antinode-no-bluetooth.conf" <<'WP'
# Antinode: bluez-alsa is this appliance's A2DP sink. See docs/sources.md.
wireplumber.profiles = {
  main = {
    monitor.bluez = disabled
    monitor.bluez.seat-monitoring = disabled
  }
}
WP
    systemctl --user restart wireplumber 2>/dev/null || true
fi

say "Installing the pairing agent..."
mkdir -p "$BIN"
install -m 0755 "$HERE/antinode-btagent.py" "$BIN/antinode-btagent.py"
sudo tee /etc/systemd/system/antinode-btagent.service >/dev/null <<UNIT
[Unit]
Description=Antinode Bluetooth pairing agent (open pairing, auto-trust)
After=bluetooth.service
Requires=bluetooth.service

[Service]
Type=simple
# The SYSTEM python3: it has python3-dbus and pygobject, and the project's venv deliberately does
# not. A daemon that only talks to BlueZ has no reason to live inside the audio venv.
ExecStart=/usr/bin/python3 $BIN/antinode-btagent.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT

say "Pointing the A2DP sink at loopback cable $CABLE..."
# bluealsa exposes A2DP as an ALSA PCM; bluealsa-aplay decodes whichever device is streaming and
# writes it here. plughw, not hw: a phone sends 44.1 kHz SBC and the cable may be pinned elsewhere,
# and converting at the edge is better than refusing to open.
sudo tee /etc/systemd/system/antinode-bluealsa-aplay.service >/dev/null <<UNIT
[Unit]
Description=Antinode Bluetooth audio -> loopback cable $CABLE
After=bluealsa.service bluetooth.service
Requires=bluealsa.service

[Service]
Type=simple
# --pcm: where decoded audio goes. --profile-a2dp: music, not the headset profile (which is
# 8 kHz mono and would be a strange thing to room-correct).
# Latency. bluealsa-aplay defaults to a 500 ms ALSA buffer with 100 ms periods, and that is the
# largest single delay in this chain that we control -- A2DP's own encode/transmit budget is
# ~100-200 ms and is not ours to shrink, while CamillaDSP adds one chunk (4096 @ 48k = 85 ms).
# 50/10 ms, and 40 was tried again after this got SCHED_FIFO (see the drop-in below) on the
# theory that scheduling was buying the margin. It is not: measured with audio flowing, 50 ms
# logs about one ALSA playback underrun every 10-18 minutes and 40 ms logged one 35 s in, plus
# two at start-up -- a ~17x increase for 10 ms. The A2DP link's own jitter is what this buffer
# absorbs, and real-time scheduling on this end cannot help with a phone's transmit timing.
# Raise ANTINODE_BT_BUFFER_US if the link is marginal and you hear dropouts. A2DP's own encode and transmit budget (~100-200 ms) is the floor and is not ours,
ExecStart=/usr/bin/bluealsa-aplay --pcm=plughw:Loopback,0,$CABLE --profile-a2dp \
    --pcm-buffer-time=${ANTINODE_BT_BUFFER_US:-50000} \
    --pcm-period-time=${ANTINODE_BT_PERIOD_US:-10000}
Restart=always
RestartSec=2
# Real-time scheduling, like every other loop in this chain. This one decodes SBC and writes an
# ALSA device on a deadline; missing it is a dropout at the very front of the path, where nothing
# downstream can recover it. 15 is below the tee (20) and the engine (25), which sit closer to the
# hardware -- a source that is late costs less than a sink that is late.
CPUSchedulingPolicy=fifo
CPUSchedulingPriority=15
IOSchedulingClass=realtime

[Install]
WantedBy=multi-user.target
UNIT

# bluealsa itself: A2DP SINK only. Without -p it advertises source and sink and a phone may connect
# the wrong way round, which presents as "it connects but nothing plays".
sudo mkdir -p /etc/systemd/system/bluealsa.service.d
# -c per codec, in the order preferred. Overridable without editing this file.
CODEC_ARGS=""
for c in ${ANTINODE_BT_CODECS:-sbc}; do CODEC_ARGS="$CODEC_ARGS -c $c"; done
# The heredoc stays QUOTED and the codecs go in afterwards by sed. Unquoting it so $CODEC_ARGS
# would expand also hands the shell the backticks and parentheses in the unit's own comments,
# which it then tries to execute -- `bluealsa --help` ran as a command, and the comment
# "A2DP Sink (apt-X) configured" was a syntax error.
sudo tee /etc/systemd/system/bluealsa.service.d/antinode.conf >/dev/null <<'UNIT'
[Service]
ExecStart=
# Codecs. SBC only by DEFAULT, and that is a measured decision rather than caution.
#
# It is not a licensing question, which is the natural assumption: libfreeaptx (LGPL, a clean-room
# reimplementation) is in Debian main, bluez-alsa is built against it, and `bluealsa --help` lists
# aptX under a2dp-sink. Nothing non-free, nothing to compile.
#
# What actually happens, traced with btmon on an LG webOS TV:
#
#   the TV advertises aptX caps 4f000000010013  (48 kHz, stereo|joint stereo)
#   bluealsa selects            4f000000010012  (48 kHz, stereo)  -- a valid subset
#   AVDTP Set Configuration ... Accept
#   AVDTP Open              ... Accept
#   (10 seconds of nothing -- no AVDTP Start, ever)
#   AVDTP Close
#
# The TV accepts an aptX configuration it then will not stream. bluealsa's a2dp_aptx_dec_thread
# starts, its FIRST read of the BT socket returns 0, and it exits before decoding a byte:
#     a2dp-aptx.c:292: PCM IO loop: EXIT: a2dp_aptx_dec_thread: A2DP Sink (apt-X)
# which is why the earlier reading of "the decoder died" was a symptom, not the cause. SBC over
# the same device, the same socket and the same session streams fine.
#
# So the decoder is never reached and rebuilding against Qualcomm's libopenaptx would change
# nothing. Offering aptX is worse than not offering it: the TV PREFERS it, then never streams, and
# the user sees a speaker that connects and plays nothing.
#
# For devices that do work with it, no rebuild is needed:
#     ANTINODE_BT_CODECS="sbc aptx" ./linux/bluetooth-setup.sh
ExecStart=/usr/bin/bluealsa -p a2dp-sink --io-rt-priority=15@CODECS@
# bluealsa is not just the endpoint registrar: it owns the A2DP transport and decodes SBC, so it
# is inside the real-time path and not beside it. Level with bluealsa-aplay, which reads what it
# produces; both sit below the tee (20) and the engine (25).
CPUSchedulingPolicy=fifo
CPUSchedulingPriority=15
IOSchedulingClass=realtime
UNIT
sudo sed -i "s|@CODECS@|$CODEC_ARGS|" /etc/systemd/system/bluealsa.service.d/antinode.conf

say "Starting everything..."
sudo systemctl daemon-reload
sudo systemctl enable --now bluetooth
sudo systemctl restart bluealsa
sudo systemctl enable --now antinode-btagent
sudo systemctl enable --now antinode-bluealsa-aplay
sudo systemctl restart antinode-btagent antinode-bluealsa-aplay

say "Done."
echo "   The appliance is discoverable as '$NAME'."
echo "   Pair from any phone -- no PIN, and it will reconnect on its own afterwards."
echo "   Logs:  journalctl -u antinode-btagent -f   and   journalctl -u bluealsa -f"
