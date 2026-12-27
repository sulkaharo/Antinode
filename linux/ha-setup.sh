#!/usr/bin/env bash
# Give the appliance its MQTT credentials, so it appears in Home Assistant. Run on your MAC:
#
#     ./linux/ha-setup.sh [host]
#
# Everything about the Home Assistant bridge is automated except one thing nobody can automate for
# you: the password. So this asks for it HERE, at your terminal, with the echo off -- it is never
# typed into a chat, never passed as a command-line argument (arguments are in `ps` for every user
# on the box), and never written anywhere but the one 0600 file that systemd reads.
#
# A stock Home Assistant Mosquitto refuses anonymous clients, which is why this exists at all. Any
# Home Assistant user account works; making a dedicated one (Settings -> People -> Add person, with
# "Allow login") means you can revoke the stereo without touching your own account.
#
# Idempotent: safe to re-run, and re-running is how you change the password.
#
# Override the defaults with env vars or the argument:
#   host: first argument, else $ANTINODE_PI_HOST, else antinode.local
#   user: $ANTINODE_PI_USER (default pi)
set -euo pipefail
say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m    %s\033[0m\n' "$*"; }

HOST="${1:-${ANTINODE_PI_HOST:-antinode.local}}"
PI_USER="${ANTINODE_PI_USER:-pi}"
TARGET="$PI_USER@$HOST"
ENVFILE="/home/$PI_USER/.corrector/mqtt.env"

say "Home Assistant MQTT credentials for $TARGET"
echo "    The password is read here and piped over ssh straight into $ENVFILE."
echo "    It is not echoed, not stored locally, and not visible in ps on either machine."
echo

read -r -p "    Home Assistant username: " MQTT_USER
[ -n "$MQTT_USER" ] || { warn "No username given; nothing was changed."; exit 1; }
read -r -s -p "    Password for '$MQTT_USER': " MQTT_PASS; echo
[ -n "$MQTT_PASS" ] || { warn "No password given; nothing was changed."; exit 1; }

# Written via stdin, never as an argument. `install -m 600` before the content lands, so the file
# is never briefly world-readable with a password in it.
say "Writing $ENVFILE"
printf 'ANTINODE_MQTT_USER=%s\nANTINODE_MQTT_PASS=%s\n' "$MQTT_USER" "$MQTT_PASS" \
    | ssh "$TARGET" "mkdir -p ~/.corrector && install -m 600 /dev/null '$ENVFILE' && cat > '$ENVFILE'"
unset MQTT_PASS

say "Restarting antinode-remote"
ssh "$TARGET" 'sudo systemctl restart antinode-remote' || {
    warn "Could not restart the service. Run it yourself:"
    warn "    ssh $TARGET sudo systemctl restart antinode-remote"
    exit 1
}

# Report what the APPLIANCE says, not what this script hopes. The bridge waits for the broker's
# CONNACK before it claims anything, so this line is the truth -- an earlier version of it said
# "published" while the broker was answering "Not authorized".
say "What the appliance says"
sleep 6
LINE="$(ssh "$TARGET" "journalctl -u antinode-remote -n 60 --no-pager | grep -i 'home assistant' | tail -1" || true)"
if [ -z "$LINE" ]; then
    warn "The service logged nothing about Home Assistant. Is it running?"
    exit 1
fi
echo "    ${LINE#*: }"
case "$LINE" in
    *"published to"*)
        say "Done."
        echo "    Home Assistant should now show a device called Antinode."
        echo "    Settings -> Devices & services -> MQTT. If it does not appear, check that the"
        echo "    MQTT integration is set up in HA -- discovery needs it to be listening." ;;
    *"Not authorized"*)
        warn "The broker rejected those credentials. Re-run this with the right ones."
        exit 1 ;;
    *)
        warn "Not connected. The line above is the appliance's own reason."
        exit 1 ;;
esac
