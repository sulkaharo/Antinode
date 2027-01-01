"""Guards for the appliance's own screen (linux/antinode-display.c and friends).

**Every check here parses the C with its comments and string literals REMOVED**, and that is not
fastidiousness. This repository's comments are long and quote the very identifiers a guard looks
for -- `antinode-display.c`'s own header says the render loop "touches no filesystem", and a naive
grep for `fopen` would find the sentence promising not to call it. That mistake has been paid for
four times in one day here (AGENTS.md section 4, habit 4), so the stripper comes first.
"""
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINUX = os.path.join(ROOT, "linux")


def strip_c(src: str) -> str:
    """C source with comments and string literals blanked, newlines preserved.

    Blanked rather than deleted so a failure's line number still means something.
    """
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("".join(ch if ch == "\n" else " " for ch in src[i:j]))
            i = j
        elif c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            out.append("".join(ch if ch == "\n" else " " for ch in src[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def body_of(stripped: str, func: str) -> str:
    """The body of `func`, by brace matching. Raises if it is not there, because a guard that
    silently finds nothing is a guard that passes forever."""
    m = re.search(r"^[A-Za-z_][\w \*]*\b" + re.escape(func) + r"\s*\([^;{]*\)\s*\{",
                  stripped, re.M)
    assert m, f"{func} not found -- the guard is stale, not the code"
    i = stripped.index("{", m.start())
    depth = 0
    for j in range(i, len(stripped)):
        if stripped[j] == "{":
            depth += 1
        elif stripped[j] == "}":
            depth -= 1
            if depth == 0:
                return stripped[i:j + 1]
    raise AssertionError(f"unbalanced braces in {func}")


def source(name: str) -> str:
    with open(os.path.join(LINUX, name)) as f:
        return strip_c(f.read())


#: Everything reached while drawing one frame. If a function is added to the render path it goes
#: here; a guard that names a set is only as good as the set.
RENDER_PATH = ["draw_vu", "panel_spectrum", "panel_waterfall", "panel_spectrogram", "panel_gonio",
               "bar_meter", "cell_title", "mode_bridge", "mode_lab", "mode_spotlight",
               "mode_nowplaying", "mode_sleep", "push_history", "handle_touch",
               "mode_compact", "compact_cell", "compact_panel_at", "text_wrapped", "font_fit", "ellipsize",
               "fault_line", "finish_gesture", "apply_hold",
               "mode_stage", "stage_update", "stage_trail", "st_dashed_circle", "st_pos", "st_col",
               "st_frac", "mode_haze", "haze_update", "hz_band_r", "hz_frac"]

#: Anything that reaches the filesystem, the log or the allocator's slow paths.
#:
#: Matched on WORD BOUNDARIES, which is not pedantry: the first cut banned "printf" as a substring
#: and caught `snprintf` formatting a label into a stack buffer -- a caller that does no I/O at all.
#: A guard that fires on the wrong thing gets loosened by the next person in a hurry, and then it
#: is not a guard.
#:
#: `snprintf` into a caller-owned buffer is deliberately NOT here. It touches nothing outside the
#: frame and the panel has text to format.
FORBIDDEN_IN_FRAME = ["fopen", "fclose", "fprintf", "printf", "fwrite", "fread", "rename",
                      "unlink", "mkdir", "stat", "system", "state_save", "backlight_set",
                      "malloc", "calloc", "realloc", "free"]


def test_the_c_header_matches_the_python_constants():
    """One owner, across the language boundary.

    The panel renderer is C and cannot import `display_constants`, so it reads a GENERATED header.
    A copy that drifts would make the laptop and the panel draw the same audio differently, which
    is this project's most-repeated bug shape (AGENTS.md, "One owner per hardware fact" -- the
    display's reference level once had seven owners).
    """
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "gen_display_header", os.path.join(ROOT, "scripts", "gen-display-header.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with open(os.path.join(LINUX, "display-constants.h")) as f:
        on_disk = f.read()
    assert on_disk == mod.render(), (
        "linux/display-constants.h is out of date. Run:\n"
        "    uv run python scripts/gen-display-header.py\n"
        "and commit the result with the change to display_constants.py.")


def test_the_wire_width_the_renderer_assumes_is_the_wire_width_the_service_sends():
    """FEED_BANDS is a fixed-size array in C; WIRE_BANDS is what /agent/live actually puts on it.

    They are two statements of one fact, so they get a test rather than a comment. A mismatch is
    not a crash -- the frame is simply rejected for the wrong length and every graph stays dark,
    which is a fault that looks like "the feed is down".
    """
    from corrector.runtime_types import WIRE_BANDS
    with open(os.path.join(LINUX, "display-feed.h")) as f:
        m = re.search(r"#define\s+FEED_BANDS\s+(\d+)", f.read())
    assert m, "FEED_BANDS is not defined any more"
    assert int(m.group(1)) == WIRE_BANDS


def test_a_rendered_frame_writes_nothing():
    """Rendering is an OBSERVATION. An observation that changes the room is a bug however sensible
    its intent.

    This is `test_no_write_on_render.py`'s rule for the panel, and it exists for the same reported
    fault: opening the desktop's Playback tab once rebuilt the appliance's state from local values
    and moved a real room's volume. A screen redraws sixty times a second, so the same mistake here
    would be sixty times a second.

    It also carries the SD-card rule, which on this appliance is an audio fault and not a tidiness
    one: an average write parks the device for 37 ms, and the knob's evdev reader made a physical
    control feel laggy by writing a settings file per detent.
    """
    src = source("antinode-display.c")
    for func in RENDER_PATH:
        b = body_of(src, func)
        for bad in FORBIDDEN_IN_FRAME:
            assert not re.search(r"\b" + bad + r"\s*\(", b), (
                f"{func}() calls {bad!r}. Nothing on the render path may touch the filesystem, "
                f"the log or the allocator -- counters accumulate on the loop and housekeeping "
                f"formats them on a slow tick.")


def test_the_only_writer_of_persisted_state_is_the_housekeeping_thread():
    """The mode and the brightness are appliance facts, and they are written ONE PER GESTURE.

    Not per event: the volume knob wrote `volume.json` on every detent, which blocked its own
    reader and made a fast turn queue in the kernel buffer. The same debounce, for the same reason,
    and off the thread that draws.
    """
    src = source("antinode-display.c")
    hk = body_of(src, "housekeeping")
    assert "state_save" in hk and "backlight_set" in hk
    assert "AND_PERSIST_DEBOUNCE_S" in hk, "the mode file must be debounced, not written per change"
    for func in RENDER_PATH + ["present", "touch_to_logical"]:
        b = body_of(src, func)
        assert "state_save" not in b and "backlight_set" not in b, f"{func} writes persisted state"


def test_the_renderer_never_opens_an_audio_device():
    """The panel is a CLIENT of the telemetry tap, never a second reader of it.

    A `hw:` capture admits exactly one reader. If this program opened the tap's own fan-out cable
    it would fight `/agent/live` for it, and the loser draws -- or plays -- an empty cable while
    reporting success, which is a failure mode this project already has a name for.
    """
    for name in ("antinode-display.c", "display-feed.c", "display-gfx.c"):
        src = source(name)
        for bad in ("snd_pcm", "alsa/asoundlib", "/dev/snd", "hw:Loopback"):
            assert bad not in src, f"{name} reaches for an audio device ({bad!r})"


def test_the_dim_ladder_keys_off_the_arbiter_and_the_engine_never_the_tap():
    """"Playing" is a source the arbiter has chosen AND an engine making sound. Never the tap.

    It was the arbiter alone, and that rule was written to stop a quiet passage blanking the screen.
    It stopped the screen sleeping at all in analog direct: there the ADC is the default input and
    always produces samples, so the arbiter always answers "HDMI" and the log showed nothing but
    `start -> awake` for a whole day. So the ENGINE's level now counts too, through the one helper
    that also decides "no tap" -- two decisions asking the same question get one answer.

    Never the TAP (the spectrum, `db[]`, the bus meter's input level): in analog direct the tap is
    the television's optical copy, and it went silent for 31 minutes one evening while the ADC
    played on. A ladder that read it would have put the screen to sleep during the film.
    """
    hk = body_of(source("antinode-display.c"), "housekeeping")
    assert "source_active" in hk, "the ladder must still read the arbiter's answer"
    assert "engine_playing(" in hk, "the ladder must ask whether the engine is making sound"
    for tap in ("have_spectrum", "db[", "in_peak_db"):
        assert tap not in hk, f"the wake ladder reads the tap ({tap!r}); the TV's copy can be off"
    assert "out_peak_db" not in hk, (
        "the ladder reads the output level directly instead of through engine_playing -- a second "
        "owner of \"is the engine playing\", which is how it and the no-tap state would drift")


def test_is_the_engine_playing_is_judged_before_the_fader():
    """The knob must not put the screen to sleep.

    `playback_peak` is measured AFTER the master volume. Measured on the appliance: the programme at
    -34 dBFS out with the fader at -18, and the idle floor at -105 out with it at -10.5 -- the knob
    moved 7.5 dB between the two readings. A threshold on the output would move with it, and turning
    the room down far enough would dim the panel mid-song. Subtracting the fader reads the programme
    itself: about -16 dBFS playing, -94 idle, with the threshold at -60 between them.

    And a stopped engine is not playing, whatever its last reading was: the peak array comes back
    empty then, and the parser leaves the previous value standing.
    """
    ep = body_of(source("antinode-display.c"), "engine_playing")
    assert "volume_db" in ep, "the output level must have the fader taken off it"
    assert "running" in ep, "a stopped engine keeps its last peak; it must not read as playing"
    assert "AND_ENGINE_PLAYING_DB" in ep
    sig = body_of(source("antinode-display.c"), "signal_state")
    assert "engine_playing(" in sig and "out_peak_db" not in sig, (
        "the no-tap state must ask the same helper as the wake ladder")


def test_going_dark_closes_the_telemetry_stream():
    """A dark screen must cost NOTHING, not merely show nothing.

    The appliance's tap is reference-counted and stops when its last client disconnects, so leaving
    the stream open with the backlight off would keep a Python FFT running on cores 0-1 -- beside
    spdif-decode and every SD-card interrupt on the board -- for a screen nobody can see. That
    continuous cost is the single real risk in this whole component (docs/display-plan.md, "The
    cost nobody has paid yet"), and closing the stream is the mitigation.
    """
    hk = body_of(source("antinode-display.c"), "housekeeping")
    assert re.search(r"feed_live\s*\(\s*want\s*!=\s*W_DARK\s*\)", hk), (
        "the dark stage must close the live stream")


def test_the_panel_has_no_write_path_to_the_appliance_at_all():
    """The enforcement of "the desktop is a client", done properly this time.

    AGENTS.md says the desktop is a client and that this is "enforced almost nowhere", which is why
    a fact about the appliance stored on the desktop has been reported at least six times. So the
    panel's client has no write verb in it: every request it can make is a GET, and adding a POST
    means changing this test on purpose rather than discovering later that a screen moved
    somebody's volume.
    """
    src = source("display-feed.c")
    assert "GET %s HTTP" in open(os.path.join(LINUX, "display-feed.c")).read()
    for verb in ("POST", "PUT", "DELETE", "PATCH"):
        assert verb not in src, f"the panel's feed can issue a {verb}"


def test_the_ballistics_are_a_time_constant_and_not_a_per_frame_fraction():
    """A needle whose speed depends on the frame rate is not a VU meter.

    The desktop does `n += (level - n) * 0.18` once per frame, so a dropped frame changes the
    physics -- harmless at a steady 60 fps on a laptop, wrong on a panel that deliberately runs at
    60, 30 or 1 fps depending on whether anyone is looking at it. 0.30 s is the classic VU
    integration time.
    """
    from corrector import display_constants as dc
    assert abs(dc.VU_TAU_S - 0.30) < 1e-9
    src = source("antinode-display.c")
    assert "AND_VU_TAU_S" in src and "expf(" in src, (
        "the needle must integrate against measured dt, not a per-frame constant")


@pytest.mark.skipif(not os.path.exists("/usr/bin/gcc") and not os.path.exists("/usr/bin/cc"),
                    reason="no C compiler here")
def test_the_c_sources_at_least_parse():
    """A syntax check, when the platform can give one.

    Deliberately weak: the real build needs libdrm, gbm, EGL, GLES and FreeType, which a developer
    laptop does not have, and a test that silently skips on every machine is worse than an honest
    one. This catches the class of mistake that would otherwise be found on the appliance, at the
    cost of one second.
    """
    inc = subprocess.run(["pkg-config", "--cflags", "freetype2"],
                         capture_output=True, text=True).stdout.split()
    r = subprocess.run(["cc", "-fsyntax-only", "-I", LINUX, *inc,
                        os.path.join(LINUX, "display-feed.c")],
                       capture_output=True, text=True)
    if "xcrun" in r.stderr or "no such file or directory" in r.stderr.lower():
        # The compiler could not RUN, which says nothing about the source. Seen for real on this
        # project's own development Mac, where `cc` and `git` are xcrun shims that fail from a
        # pytest subprocess with "missing compatible architecture ... need 'x86_64'". Reporting
        # that as a source defect would be the instrument blaming the subject, which CLAUDE.md
        # rule 6 is entirely about.
        pytest.skip(f"the toolchain could not be invoked here: {r.stderr.splitlines()[0][:90]}")
    if "fatal error" in r.stderr and "include" in r.stderr:
        pytest.skip("the platform's headers are not those of the appliance")
    assert r.returncode == 0, r.stderr


def test_a_trace_birth_does_not_rebake_the_stack():
    """A new trace goes into the stack at the size the stack is ALREADY baked at.

    The retained mesh exists so the waterfall stops rebuilding finished pictures every frame. But
    `wf_birth` baked each newborn trace at LAB's rectangle and called `wf_regeometry` to get there
    -- which re-bakes all 32 slots to LAB size whenever the panel is drawn anywhere else, after
    which the panel re-bakes them all back to its own size. SPOTLIGHT paid 64 bakes per birth,
    three births a second, for nothing: the mesh's whole saving, thrown away in any mode but one.

    A size change is the PANEL's business and it re-bakes once when it notices. A birth only adds.
    """
    src = source("antinode-display.c")
    birth = body_of(src, "wf_birth")
    assert "wf_regeometry" not in birth, (
        "wf_birth re-bakes the whole stack; a birth must bake one trace at the current size")
    assert "WF_X" not in birth and "WF_W" not in birth, (
        "wf_birth bakes at LAB's hard-coded rectangle rather than the size the stack is drawn at")


def test_the_hold_never_reaches_the_history_panels():
    """The spectrum and the goniometer hold their last picture through a short gap; the waterfall
    and the spectrogram must NOT.

    Those two are records of what happened. Feeding them the held snapshot would paint three seconds
    of music that did not play into a history people read as a history. So push_history takes the
    real snapshot and runs BEFORE the hold is applied, and the ordering is the whole guarantee.
    """
    src = source("antinode-display.c")
    main = body_of(src, "main")
    i_hist = main.index("push_history(&s")
    i_hold = main.index("apply_hold(&s, &d")
    assert i_hist < i_hold, "the history must be fed before the hold is applied"
    assert "push_history(&d" not in main, "the history must never see the held snapshot"


def _flip_problems(src: str) -> list:
    """What is wrong with how `present` waits for its page flip, or []. Separate from the test so it
    can be run against the old source to prove it would have caught the bug."""
    out = []
    handler = body_of(src, "flip_handler")
    if "*(bool *)data" in handler:
        out.append("flip_handler completes a flip through a pointer to the caller's stack")
    if "want_id" not in handler:
        out.append("flip_handler does not check that the event belongs to the outstanding flip")
    if "EINTR" not in src[src.index("page_flip_handler = flip_handler"):]:
        out.append("the flip wait does not retry poll() on EINTR")
    return out


def test_a_page_flip_is_completed_only_by_its_own_event():
    """One late event must cost one frame, never the frame rate.

    Measured 2026-09-27. A screenshot (SIGUSR1) interrupted the flip wait's poll() with EINTR, which
    the loop took as a timeout. The flip's real event arrived a frame later and, because the handler
    cleared a flag through a pointer to `present`'s stack -- the same address every frame -- it
    completed the NEXT flip. From then on every other drmModePageFlip failed with EBUSY and fell
    back to a blocking modeset:

        before   vblanks/flip 1=601 2=0    pageflip failed=0
        after    vblanks/flip 1=0   2=301  pageflip failed=301 (errno 16)

    30 fps that the frame counter reported as 60, until the process restarted. It looked like an
    instability in whichever view was on screen when somebody took a picture of it.
    """
    probs = _flip_problems(source("antinode-display.c"))
    assert not probs, "; ".join(probs)


#: DejaVu advance widths for ASCII 32..126, in 1/2048 em: the fonts the panel opens.
_ADV = {
    "regular": [651, 821, 942, 1716, 1303, 1946, 1597, 563, 799, 799, 1024, 1716, 651, 739, 651, 690,
                1303, 1303, 1303, 1303, 1303, 1303, 1303, 1303, 1303, 1303, 690, 690, 1716, 1716, 1716, 1087,
                2048, 1401, 1405, 1430, 1577, 1294, 1178, 1587, 1540, 604, 604, 1343, 1141, 1767, 1532, 1612,
                1235, 1612, 1423, 1300, 1251, 1499, 1401, 2025, 1403, 1251, 1403, 799, 690, 799, 1716, 1024,
                1024, 1255, 1300, 1126, 1300, 1260, 721, 1300, 1298, 569, 569, 1186, 569, 1995, 1298, 1253,
                1300, 1300, 842, 1067, 803, 1298, 1212, 1675, 1212, 1212, 1075, 1303, 690, 1303, 1716],
    "bold": [713, 934, 1067, 1716, 1425, 2052, 1786, 627, 936, 936, 1071, 1716, 778, 850, 778, 748,
                1425, 1425, 1425, 1425, 1425, 1425, 1425, 1425, 1425, 1425, 819, 819, 1716, 1716, 1716, 1188,
                2048, 1585, 1561, 1503, 1700, 1399, 1399, 1681, 1714, 762, 762, 1587, 1305, 2038, 1714, 1741,
                1501, 1741, 1577, 1475, 1397, 1663, 1585, 2259, 1579, 1483, 1485, 936, 748, 936, 1716, 1024,
                1024, 1382, 1466, 1214, 1466, 1389, 891, 1466, 1458, 702, 702, 1362, 702, 2134, 1458, 1407,
                1466, 1466, 1010, 1219, 979, 1458, 1335, 1892, 1321, 1335, 1192, 1458, 748, 1458, 1716],
}

_FOOTER_HARNESS = r"""
#include <stdio.h>
#include <string.h>
#include <stdbool.h>
#include "display-feed.h"
typedef struct { int px; const int *adv; } gfx_font;
typedef struct { float r, g, b, a; } gfx_rgba;
static const int REG[95] = {%s}, BOLD[95] = {%s};
#define FONT(n, px, t) static gfx_font n##_ = { px, t }, *n = &n##_;
FONT(F13,13,REG) FONT(F16,16,REG) FONT(F20,20,REG) FONT(F26,26,REG) FONT(F34,34,REG)
FONT(B16,16,BOLD) FONT(B20,20,BOLD) FONT(B26,26,BOLD) FONT(B34,34,BOLD)
static gfx_rgba C_MUTED, C_TEXT, C_ACCENT, C_WARNING, C_BORDER_SOFT, C_DANGER;
static struct { float vu_in, vu_out; } S;
#define AND_VU_RED_FROM 0
static float gfx_text_w(gfx_font *f, const char *s) {
    float w = 0;
    for (; *s; s++) w += (float)f->adv[(*s < 32 || *s > 126 ? '?' : *s) - 32] * f->px / 2048.0f;
    return w;
}
static void gfx_text(gfx_font *f, float x, float y, const char *s, gfx_rgba c) {
    (void)c;
    if (*s) printf("%%.1f %%.1f %%.1f %%.1f %%s\n", x, x + gfx_text_w(f, s), y - 0.76f * f->px, y + 0.24f * f->px, s);
}
static void gfx_text_mid(gfx_font *f, float x, float y, const char *s, gfx_rgba c) { gfx_text(f, x - gfx_text_w(f, s) / 2, y, s, c); }
static void gfx_text_right(gfx_font *f, float x, float y, const char *s, gfx_rgba c) { gfx_text(f, x - gfx_text_w(f, s), y, s, c); }
static void gfx_line(float a, float b, float c, float d, float w, gfx_rgba k) { (void)a; (void)b; (void)c; (void)d; (void)w; (void)k; }
static void draw_vu(float x, float y, float w, float h, float v, bool p) { (void)x; (void)y; (void)w; (void)h; (void)v; (void)p; }
"""

_FOOTERS = {
    # the appliance on 2026-12-26, when docs/screens/panel-bridge.png was captured
    "analog direct": ("HDMI", "analog direct: the engine captures the HDMI extractor on the ADC, so the "
                      "TV is not in the audio path", "7.1"),
    "and the input is silent": ("HDMI", "analog direct: the engine captures the HDMI extractor on the ADC, "
                                "so the TV is not in the audio path; the input is silent",
                                "Living Room 7.1 (Vocal clarity)"),
    "as long as the feed allows": ("W" * 63, "word " * 39, "W" * 95),
}


def _real_function(src: str, name: str) -> str:
    """A function's text as written, strings included; "" when the source has no such function."""
    bare = strip_c(src)
    m = re.search(r"^static [^;{}\n]*\b" + name + r"\s*\([^;{]*\)\s*\{", bare, re.M)
    return src[m.start():bare.index("\n}\n", m.start()) + 3] if m else ""


@pytest.mark.parametrize("case", _FOOTERS)
def test_the_bridge_footer_never_prints_over_itself(case, tmp_path):
    """Two lines of the footer shared one baseline: the source's explanation, 1000 px of it, ran
    straight under the status in the middle. It shipped in the README's own screenshot."""
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler here")
    with open(os.path.join(LINUX, "antinode-display.c")) as f:
        src = f.read()
    funcs = "\n".join(_real_function(src, n) for n in ("ellipsize", "text_wrapped", "font_fit", "mode_bridge"))
    source_name, why, profile = _FOOTERS[case]
    main = """int main(void) { static feed_snapshot s;
      snprintf(s.source, sizeof s.source, "%%s", "%s"); snprintf(s.why, sizeof s.why, "%%s", "%s");
      snprintf(s.profile, sizeof s.profile, "%%s", "%s"); strcpy(s.run_mode, "corrected");
      strcpy(s.playing_layout, "2.1"); strcpy(s.full_layout, "6.1"); s.narrowed = true; s.volume_db = -60.5;
      mode_bridge(&s); return 0; }""" % (source_name, why, profile)
    head = _FOOTER_HARNESS % tuple(",".join(map(str, _ADV[k])) for k in ("regular", "bold"))
    c, exe = tmp_path / "footer.c", tmp_path / "footer"
    c.write_text(head + funcs + main)
    r = subprocess.run([cc, "-std=gnu11", "-Wno-unused", "-I", LINUX, "-o", str(exe), str(c)],
                       capture_output=True, text=True)
    if r.returncode and "xcrun" in r.stderr:
        pytest.skip("the compiler itself does not run here")
    assert r.returncode == 0, r.stderr
    out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout
    texts = [(*map(float, line.split(" ", 4)[:4]), line.split(" ", 4)[4]) for line in out.splitlines()]
    footer = [t for t in texts if t[3] > 560]
    assert len(footer) >= 6, out
    for x0, x1, _y0, y1, text in footer:
        assert x0 >= 23 and x1 <= 1257 and y1 <= 716, f"off the screen: {text!r} {x0}..{x1}, down to {y1}"
    for i, a in enumerate(footer):
        for b in footer[i + 1:]:
            apart = a[1] + 12 <= b[0] or b[1] + 12 <= a[0] or a[3] <= b[2] + 1 or b[3] <= a[2] + 1
            assert apart, f"{a[4]!r} (x {a[0]}..{a[1]}) prints over {b[4]!r} (x {b[0]}..{b[1]})"
