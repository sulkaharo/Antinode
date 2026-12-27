#!/bin/sh
# package.sh WORKDIR OUTDIR
set -e
T="-metadata title=Antinode_surround_demo"
# 7.1: lossless, every channel discrete
ffmpeg -v error -y -i "$1/picture.mp4" -i "$1/prog.wav" -map 0:v -map 1:a -c:v copy -c:a flac -sample_fmt s32 -disposition:a:0 default -metadata:s:a:0 title="7.1 FLAC" $T "$2/antinode-surround-7.1.mkv" &
# 5.1: side and rear pairs folded together, for players and TVs that stop at 5.1
ffmpeg -v error -y -i "$1/picture.mp4" -i "$1/prog.wav" -map 0:v -map 1:a -c:v copy \
  -af "pan=5.1|FL=0.8*FL|FR=0.8*FR|FC=0.8*FC|LFE=0.8*LFE|BL=0.64*BL+0.64*SL|BR=0.64*BR+0.64*SR" -c:a eac3 -b:a 1024k -movflags +faststart $T "$2/antinode-surround-5.1.mp4" &
# stereo AAC: browsers and app previews have no E-AC-3 decoder and play the 5.1 file SILENTLY
ffmpeg -v error -y -i "$1/picture.mp4" -i "$1/prog.wav" -map 0:v -map 1:a -c:v copy \
  -af "pan=stereo|FL=0.5*FL+0.354*FC+0.354*LFE+0.354*BL+0.354*SL|FR=0.5*FR+0.354*FC+0.354*LFE+0.354*BR+0.354*SR,volume=3dB,alimiter=limit=0.89:level=false" \
  -c:a aac -b:a 320k -ar 48000 -movflags +faststart $T "$2/antinode-surround-stereo-preview.mp4" &
wait
