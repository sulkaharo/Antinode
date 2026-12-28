#!/bin/sh
# package_tv.sh WORKDIR OUTDIR   for streaming to a TV: AC-3 5.1 (optical can carry it), video capped at 20 Mbit/s
set -e
ffmpeg -v error -y -i "$1/picture.mp4" -i "$1/prog.wav" -map 0:v -map 1:a \
  -c:v libx264 -preset fast -crf 20 -maxrate 20M -bufsize 20M -profile:v high -level 4.2 -pix_fmt yuv420p -g 120 \
  -colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv \
  -af "pan=5.1|FL=0.8*FL|FR=0.8*FR|FC=0.8*FC|LFE=0.8*LFE|BL=0.64*BL+0.64*SL|BR=0.64*BR+0.64*SR" -c:a ac3 -b:a 640k \
  -movflags +faststart -metadata title="Antinode surround demo 5.1" "$2/antinode-surround-tv.mp4"
