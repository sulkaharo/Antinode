#!/bin/sh
# explain.sh BIN WORKDIR OUT.mp4   the room correction explainer. WORKDIR holds room_data.py's output.
# Three stretches are drawn at once and joined; stereo AAC and a 20 Mbit/s cap, so TVs can stream it.
set -e
B=$1; W=$2
END=$("$B" explain "$W" script | awk '/^end/ {print $2}')
A=$(awk "BEGIN {print int($END / 3)}")
part() { "$B" explain "$W" video "$2" "$3" | ffmpeg -v error -y -f rawvideo -pix_fmt rgba -s 1920x1080 -r 60 -i - \
  -vf "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p" -c:v libx264 -preset medium -crf 18 -maxrate 20M -bufsize 20M -level 4.2 -g 120 \
  -colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv "$W/part$1.mp4"; }
"$B" explain "$W" audio &
part 1 0 "$A" & part 2 "$A" $((2 * A)) & part 3 $((2 * A)) "$END" &
wait
printf "file 'part%d.mp4'\n" 1 2 3 > "$W/parts.txt"
ffmpeg -v error -y -f concat -safe 0 -i "$W/parts.txt" -i "$W/explain.wav" -map 0:v -map 1:a -c:v copy -c:a aac -b:a 320k \
  -movflags +faststart -metadata title="Why music sounds different in every room" "$3"
