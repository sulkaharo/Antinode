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
