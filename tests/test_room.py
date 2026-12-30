"""Guards for the panel's ROOM view (linux/display-room.c and mode_room).

The pure parts of the view -- which programme channels shape which speaker, and the clock that
writes the ripple history -- are compiled out of the real C and run, not pattern-matched.
"""
import os
import re
import shutil
import subprocess

import pytest

from test_display import FORBIDDEN_IN_FRAME, LINUX, body_of, source


def _cc(tmp_path, body: str) -> str:
    """Compile `body` against linux/display-room-math.h and return what it prints."""
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler here")
    src, exe = tmp_path / "t.c", tmp_path / "t"
    src.write_text('#include "display-room-math.h"\n#include <stdio.h>\nint main(void){' + body + "}\n")
    r = subprocess.run([cc, "-std=gnu11", "-Wall", "-Werror", "-I", LINUX, "-o", str(exe), str(src), "-lm"],
                       capture_output=True, text=True)
    if "xcrun" in r.stderr:
        pytest.skip("the toolchain could not be invoked here")
    assert r.returncode == 0, r.stderr
    return subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout


STEREO = """
 float pa[6]={-30,30,0,NAN,-110,110}; int pk[6]={0,0,1,2,3,3}; bool pon[6]={1,1,0,0,0,0};
 float oa[7]={-30,30,-150,150,NAN,-90,90}; bool sub[7]={0,0,0,0,1,0,0}, on[7]={1,1,0,0,1,0,0};
 float w[ROOM_SPK][ROOM_PROG]; room_weights(6,pa,pk,pon,7,oa,sub,on,w);
"""


def test_a_stereo_programme_shapes_only_the_speakers_it_drives(tmp_path):
    out = _cc(tmp_path, STEREO + 'for(int i=0;i<7;i++){for(int p=0;p<6;p++)printf("%.2f ",w[i][p]);puts("");}')
    w = [[float(x) for x in ln.split()] for ln in out.splitlines()]
    assert w[0] == [1, 0, 0, 0, 0, 0] and w[1] == [0, 1, 0, 0, 0, 0]
    assert all(sum(w[i]) == 0 for i in (2, 3, 5, 6)), "an undriven speaker must have no spectrum"
    assert w[4][0] > 0 and w[4][1] > 0, "with no LFE the sub is shaped by the mains' bass"


def test_an_undriven_speaker_gets_nothing_even_from_a_channel_at_its_own_place(tmp_path):
    out = _cc(tmp_path, STEREO.replace("{1,1,0,0,0,0}", "{1,1,1,1,1,1}")
              + 'for(int i=0;i<7;i++){float t=0;for(int p=0;p<6;p++)t+=w[i][p];printf("%.2f ",t);}')
    t = [float(x) for x in out.split()]
    assert [t[i] for i in (2, 3, 5, 6)] == [0, 0, 0, 0], "outlined speakers must not grow a tower"
    assert t[0] + t[1] == pytest.approx(5, abs=0.01), "what they would have carried moves to the driven pair"


def test_a_centre_with_no_speaker_is_shared_by_the_fronts_and_surrounds_by_their_neighbours(tmp_path):
    out = _cc(tmp_path, STEREO.replace("{1,1,0,0,0,0}", "{1,1,1,1,1,1}").replace("on[7]={1,1,0,0,1,0,0}", "on[7]={1,1,1,1,1,1,1}")
              + 'for(int i=0;i<7;i++){for(int p=0;p<6;p++)printf("%.3f ",w[i][p]);puts("");}')
    w = [[float(x) for x in ln.split()] for ln in out.splitlines()]
    assert w[0][2] == pytest.approx(0.5, abs=0.01) and w[1][2] == pytest.approx(0.5, abs=0.01)
    assert w[5][4] > w[2][4] > 0, "-110 lies between SL (-90) and RL (-150), nearer SL"
    assert w[3][4] == 0 and w[6][4] == 0, "a left surround must not light a right speaker"
    assert w[4][3] == 1, "the LFE belongs to the sub"


def test_a_towers_level_is_the_measured_output_and_only_its_shape_is_the_programme(tmp_path):
    out = _cc(tmp_path, """
 float hz[ROOM_PROG][ROOM_BANDS], w[ROOM_PROG]={1}, b[ROOM_BANDS];
 for(int p=0;p<ROOM_PROG;p++) for(int k=0;k<ROOM_BANDS;k++) hz[p][k]=-120;
 hz[0][10]=-20; hz[0][5]=-30;
 for(int j=0;j<2;j++){ bool ok=room_bands(-40-10*j,w,hz,false,b); double e=0;
  for(int k=0;k<ROOM_BANDS;k++) e+=pow(10,b[k]/10);
  printf("%d %.2f %.2f\\n",ok,10*log10(e),b[10]-b[5]); }
 for(int k=0;k<ROOM_BANDS;k++) hz[0][k]=-120;
 printf("%d\\n",room_bands(-40,w,hz,false,b));
""")
    a, b, none = out.splitlines()
    assert a.split()[0] == "1" and float(a.split()[1]) == pytest.approx(-40, abs=0.1)
    assert float(b.split()[1]) == pytest.approx(-50, abs=0.1), "the fader must move the tower"
    assert float(a.split()[2]) == pytest.approx(10, abs=0.1)
    assert none == "0", "a level with no spectrum must be reported, not drawn as silence"


def test_the_ripple_history_is_written_by_the_clock_and_never_by_the_frame_rate(tmp_path):
    out = _cc(tmp_path, """
 double fps[3]={60,30,7.3}; for(int f=0;f<3;f++){ room_clock c={0}; long n=0; bool g; double t=1000;
  room_columns(&c,t,&g); for(int i=0;i<(int)(fps[f]*20);i++){ t+=1/fps[f]; n+=room_columns(&c,t,&g); } printf("%ld\\n",n); }
 room_clock c={0}; bool g; room_columns(&c,10,&g); int n=room_columns(&c,10000,&g); printf("%d %d\\n",n,g);
 room_clock z={0}; room_columns(&z,0,&g); printf("%d %d %d\\n",room_slot(&z,0),room_slot(&z,511),room_slot(&z,1));
""")
    *n, gap, slots = out.splitlines()
    assert slots == "0 1 511", "a clock near zero must not ask for a negative column"
    assert all(abs(int(x) - 1200) <= 9 for x in n), n
    assert gap == "512 1", "after a long sleep the whole ring is stale: refill it, and count the gap"


def test_the_wave_field_is_seamless_where_its_clock_wraps():
    """The shader's time wraps with the 512-column ring. A frequency that is not a whole number of
    cycles per wrap makes every ripple jump once each 8.5 seconds."""
    with open(os.path.join(LINUX, "display-room-math.h")) as f:
        h = f.read()
    wrap = 512 / 60.0
    for name in ("ROOM_W_LO", "ROOM_W_MID"):
        cyc = float(re.search(rf"#define {name}_CYCLES (\S+)", h).group(1))
        assert cyc == int(cyc)
        assert 10 < cyc / wrap * 6.2831853 < 60
    with open(os.path.join(LINUX, "display-room.c")) as f:
        assert "ROOM_W_LO_CYCLES" in f.read()


def test_room_is_in_the_swipe_cycle_and_persists_by_name():
    with open(os.path.join(LINUX, "antinode-display.c")) as f:
        src = f.read()
    modes = [x.strip().split("=")[0].strip() for x in
             re.search(r"typedef enum \{([^}]*)\} mode_t_;", src).group(1).split(",")]
    cyc = int(re.search(r"#define M_CYCLE (\d+)", src).group(1))
    names = [x.strip().strip('"') for x in re.search(r"MODE_NAME\[M_COUNT\] = \{([^}]*)\}", src).group(1).split(",")]
    assert modes.index("M_ROOM") < cyc == modes.index("M_SLEEP")
    assert names[modes.index("M_ROOM")] == "room"


def test_drawing_the_room_does_no_io_and_allocates_nothing():
    room, disp = source("display-room.c"), source("antinode-display.c")
    for src, funcs in ((room, ["room_render", "room_composite", "room_project", "env_push", "build_scene",
                               "seg", "quad", "blur_pass"]),
                       (disp, ["mode_room", "room_scene_from"])):
        for fn in funcs:
            body = body_of(src, fn)
            for bad in FORBIDDEN_IN_FRAME + ["glCompileShader", "glGetUniformLocation", "glReadPixels", "glFinish"]:
                assert not re.search(rf"\b{bad}\b", body), f"{fn} calls {bad}"


def test_the_room_gives_the_gl_state_back_to_the_2d_layer():
    """display-gfx.c sets its blend mode once, at start-up. A 3D pass that leaves additive blending
    or its own framebuffer bound breaks every OTHER view, which is where nobody would look."""
    body = body_of(source("display-room.c"), "gl_restore")
    for need in (r"glBindFramebuffer\(GL_FRAMEBUFFER, 0\)", r"glBlendFunc\(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA\)",
                 r"glEnable\(GL_BLEND\)", r"glBindVertexArray\(0\)", r"glActiveTexture\(GL_TEXTURE0\)", "glViewport"):
        assert re.search(need, body), need
    for fn in ("room_render", "room_composite"):
        assert "gl_restore()" in body_of(source("display-room.c"), fn), fn


def test_the_installer_builds_the_room():
    with open(os.path.join(LINUX, "display-setup.sh")) as f:
        assert '"$REPO_DIR/linux/display-room.c"' in f.read()


def test_the_room_asks_for_the_band_spectra_and_names_its_own_failure():
    with open(os.path.join(LINUX, "antinode-display.c")) as f:
        src = f.read()
    assert re.search(r"feed_live_haze\([^;]*M_ROOM", src)
    assert "display: room" in src, "the ten-second report must say whether the 3D pass is up"
