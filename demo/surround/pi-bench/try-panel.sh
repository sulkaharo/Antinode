#!/bin/bash
# Build the panel app from this checkout in the Pi's RAM and run it on the real panel for SECS,
# with its own state file, then give the panel back to the installed one. Playback is not touched.
#   try-panel.sh [secs] [mode] [port]
cd "$(dirname "$0")/../../../linux" || exit 1
SECS=${1:-25} MODE=${2:-room} PORT=${3:-8080} H=${HOST:-sulka@antinode.local}
ssh $H 'mkdir -p /dev/shm/roomtry'
scp -q antinode-display.c display-*.c display-*.h $H:/dev/shm/roomtry/ || exit 1
ssh $H "cd /dev/shm/roomtry && P='libdrm gbm egl glesv2 freetype2' &&
gcc -O2 -Wall -Wextra -std=gnu11 \$(pkg-config --cflags \$P) -o t antinode-display.c display-gfx.c display-feed.c display-room.c \$(pkg-config --libs \$P) -lm -lpthread || exit 1
echo '{\"mode\": \"$MODE\", \"panel\": 0, \"brightness\": 100}' > s.json; rm -f /dev/shm/antinode-display.ppm
trap 'sudo systemctl start antinode-display; systemctl is-active antinode-display' EXIT
sudo systemctl stop antinode-display
nice -n 5 taskset -c 0-1 ./t --host 127.0.0.1 --port $PORT --rotate 90 --state /dev/shm/roomtry/s.json > log 2>&1 & p=\$!
sleep $SECS; for i in 1 2 3 4; do kill -USR1 \$p; sleep 1.3; cp /dev/shm/antinode-display.ppm shot\$i.ppm; done; kill \$p; wait \$p; tail -13 log"
O=${OUT:-/tmp}; for i in 1 2 3 4; do scp -q $H:/dev/shm/roomtry/shot$i.ppm "$O/" && ffmpeg -loglevel error -y -i "$O/shot$i.ppm" -vf transpose=2 "$O/$MODE$PORT-$i.png"; done
ffmpeg -loglevel error -y -i "$O/$MODE$PORT-%d.png" -vf "scale=960:-1,tile=2x2" -frames:v 1 "$O/$MODE$PORT.png"
