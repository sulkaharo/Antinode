#!/usr/bin/env bash
# UPnP/DLNA into the appliance, as a third streaming source. Run ON THE PI:
#
#     ./linux/upnp-setup.sh
#
# The chain it builds:  a controller --HTTP--> gmediarender --ALSA--> loopback card 2
#                       --> the source arbiter --> the bus --> the tee --> the engines
#
# Same shape as AirPlay and Bluetooth, and for the same reason: UPnP is not a playback device, it is
# where a signal ENTERS. It gets its own cable rather than the bus, because the bus admits exactly
# one writer and the arbiter decides who it is -- see docs/sources.md.
#
# ⚠️ THIS NEEDS A REBOOT. The first snd-aloop card is full (eight subdevices, all spoken for), so
# this adds a second one via a modprobe option, and a module already in use cannot be reloaded
# while the appliance is playing. Everything else here takes effect immediately.
#
# Home Assistant needs nothing installed: its built-in "DLNA Digital Media Renderer" integration
# discovers the SSDP announcement and offers a real media_player entity.
#
# Idempotent: safe to re-run.
set -euo pipefail
say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m    %s\033[0m\n' "$*"; }

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
USER_NAME="$(id -un)"

say "Installing gmediarender"
# A packaged renderer rather than our own: SSDP, SOAP, AVTransport, RenderingControl and a decoder
# for every container a controller might push is a protocol stack, not glue. What this project adds
# is the part nobody else can -- putting the result on a room-corrected bus.
sudo apt-get install -y -qq gmediarender

say "Adding a second snd-aloop card"
sudo cp "$HERE/antinode-loopback.conf" /etc/modprobe.d/antinode-loopback.conf

say "Installing antinode-upnp.service"
# Installed FROM the template with the real user substituted, never written out again here -- the
# same rule as every other unit in this directory. The friendly name is the appliance's hostname so
# two of them on one network are distinguishable in a controller's device list.
sed -e "s|^User=pi$|User=$USER_NAME|" \
    -e "s|--friendly-name=Antinode|--friendly-name=$(hostname)|" \
    "$HERE/antinode-upnp.service" | sudo tee /etc/systemd/system/antinode-upnp.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable antinode-upnp >/dev/null

if [ -d /proc/asound/Loopback2 ]; then
    say "Loopback2 is present; starting the renderer"
    sudo systemctl restart antinode-upnp
    sleep 2
    if systemctl is-active --quiet antinode-upnp; then
        echo "    antinode-upnp is running. It should appear in any DLNA controller as"
        echo "    '$(hostname)', and in Home Assistant under Settings -> Devices & services."
    else
        warn "It did not start. Why:"
        journalctl -u antinode-upnp -n 15 --no-pager | sed 's/^/    /'
        exit 1
    fi
else
    say "Reboot needed"
    echo "    The second loopback card does not exist yet -- snd-aloop is already loaded and in"
    echo "    use, so it cannot be reloaded while the appliance is playing."
    echo
    echo "        sudo reboot"
    echo
    echo "    After that, /proc/asound/Loopback2 appears and antinode-upnp starts on its own."
    echo "    Until then nothing has changed: the renderer is enabled but not running, and every"
    echo "    existing source is untouched."
fi
