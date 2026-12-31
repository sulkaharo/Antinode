# Surround demo film

A 96-second 1080p60 film with a discrete 7.1 soundtrack. Both are generated from this folder: the
music is synthesised in `src/score.rs`, and the picture (`src/film.rs`) is drawn from analysis of
that soundtrack.

The mixing gains are not copied by hand. `dump_routing.py` writes `routing.json` from
`corrector.hardware` and `corrector.layouts`: the 2.1 narrowing (`for_active_inputs`), bass
management at 80 Hz (`bass_manage_sub`), and the 5.1 to 7.1 surround matrix (`matrix_surrounds`).

| time | chapter | from the project |
|---|---|---|
| 0:07 | each speaker alone, clockwise, then the sub | |
| 0:17 | 2.1: only FL and FR carry signal; the sub is derived | WATERFALL, GONIOMETER |
| 0:27 | one bass note falling through the crossover | the LR4 crossover |
| 0:37 | the room opens to 7.1, front to back | |
| 0:42 | one sound circling, then three on separate paths | STAGE |
| 1:02 | 5.1 to 7.1: identical surrounds, then independent rain | HAZE |
| 1:15 | everything | STAGE, HAZE's bands as towers |

The sub is not baked into the 2.1 chapter: the LFE channel is silent there, so the playback system
has to derive it. The meters in the picture show what this project's routing sends to each speaker.

    python dump_routing.py                      # after a routing change
    cargo build --release
    ./render.sh target/release/surround-film WORK && ./package.sh WORK OUT
    python check_audio.py WORK/prog.wav WORK/out.wav
    python check_film.py WORK OUT
    python check_flash.py WORK/picture.mp4

Needs macOS (Metal, Helvetica Neue) and ffmpeg.

`package.sh` writes three files. The 7.1 MKV is lossless. The 5.1 MP4 is E-AC-3, which browsers and
Chromium-based app previews play silently, without an error. The stereo AAC MP4 is for those.

`package_tv.sh WORK OUT` writes the TV streaming version: AC-3 5.1, with the video capped at 20 Mbit/s.

`--features panel` renders a concept of a lighter version for the appliance's 1280x720 screen (45,000
points, three glow levels, no depth of field, no comets). It runs on the Mac's GPU, so it shows the look,
not the Pi's speed. Set `DEJAVU_DIR` to the folder holding DejaVuSans.ttf, the panel's font.

## On the panel

The room view became the display's ROOM mode (`linux/display-room.c`). `pi-bench/` holds the tools
used on the way: `roombench.c` times the drawing off screen, `ab.sh` alternates it with rest while
reading the audio counters, `try-panel.sh` runs this checkout's display on the real panel from RAM
and hands it back, and `fake-feed.py` stands in for the service with every speaker driven.

## The room correction explainer

`src/explain.rs` and `src/explain_sound.rs` make a second film, 9 min 30 s, for people who have never
heard of room correction. Caption times come from word counts (`SCRIPT`, `hold`), so a new line cannot
go by too fast. The curves, decay times and room sound come from a real three-seat capture run through
`design_profile`; the "after" is calculated, not measured again. The eight notes are ones this room
changes a lot. The bright and dark floor, the car, the tuning rounds, the seven speakers' own responses
and the subwoofer handover are simulations.

`studio.py` builds the living room in Blender and renders each camera view once, as a still with its
depth. The film draws the sound and the people over those stills, and the depth lets the furniture hide
them. The people are clear glass figures in a T-shirt and trousers, on a real body's surface: `body.py`
made `src/skin.bin` from the male body in Blender's Human Base Meshes bundle v1.4.1 (CC0), and
`src/body.rs` poses it.

    MIC_CAL=cal.txt python room_data.py WORK SEAT1.npz SEAT2.npz SEAT3.npz
    for v in title voice curtain claps leave one walk dusk two mic pair chain sur sur2; do
        blender -b -P studio.py -- WORK/set $v 1920 100; done   # about 9 minutes
    ./explain.sh target/release/surround-film WORK OUT.mp4      # about 4 minutes

Keep WORK out of the repository: it holds a measurement of somebody's home.
