#!/bin/sh
# stills.sh BIN SHEET.png T...   a contact sheet of single frames
B=$1; O=$2; shift 2
"$B" stills "$@" | ffmpeg -v error -y -f rawvideo -pix_fmt rgba -s 1920x1080 -i - \
  -vf "scale=960:-1:flags=area,tile=2x$(( ($# + 1) / 2 )):padding=6" -frames:v 1 "$O"
