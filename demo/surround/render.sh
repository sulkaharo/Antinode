#!/bin/sh
# render.sh BIN WORKDIR   every frame to WORKDIR/picture.mp4, soundtrack to WORKDIR/*.wav
set -e
"$1" audio "$2/prog.wav" "$2/out.wav"
"$1" video | ffmpeg -v error -y -f rawvideo -pix_fmt rgba -s 1920x1080 -r 60 -i - \
  -vf "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p" -c:v libx264 -preset medium -crf 18 -maxrate 36M -bufsize 36M -level 4.2 -g 120 \
  -colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv "$2/picture.mp4"
