/* antinode-display: the appliance's own face, on a Raspberry Pi Touch Display 2.
 *
 * Full-screen landscape on the panel's native 720x1280 portrait framebuffer, straight onto
 * DRM/KMS with GBM and GLES2 -- no X, no Wayland, no browser, and no Python anywhere in the
 * rendering path. Spec and reasoning: docs/display-plan.md. Contract:
 * docs/changes/2026-09-18-touch-display.md.
 *
 * ================================================================================
 * THE THREE RULES THIS PROGRAM EXISTS UNDER
 * ================================================================================
 *
 * 1. **It is a CLIENT.** Rendering a frame writes nothing -- not to the appliance's state, not to
 *    the filesystem, not to the engine. The desktop is nominally a client too and persists fifteen
 *    of the appliance's own facts anyway, which is the bug class the user has reported at least six
 *    times ("opening the Playback tab changed the volume"). A screen redraws sixty times a second,
 *    so it is the worst possible place to repeat that. `display-feed.c` has no write path at all,
 *    which is the enforcement rather than the intention.
 *
 * 2. **The filesystem is an SD card and the audio is real-time.** Measured on this Pi: 1982 writes
 *    costing 73.6 s of device time, so 37 ms of device time for an average write and far worse in
 *    the tail -- long enough to be audible. So: nothing in the render loop touches the filesystem
 *    or stderr, counters accumulate on the loop and are formatted on the housekeeping thread, and
 *    the mode file is written once per GESTURE, two seconds after the hand stops. `antinode-tee.c`
 *    learned this the hard way and `knob.py` pays the same two-second cost for the same reason.
 *
 * 3. **Dark means dark, and dark must be free.** The backlight goes off AND the live stream is
 *    closed, because the appliance's telemetry tap is reference-counted and only stops when its
 *    last client goes. A screen that is off and still costs CPU would be the worst of both, and
 *    that CPU lands on cores 0-1 beside spdif-decode -- cores 2-3 are isolcpus and this program is
 *    confined away from them by ANTINODE_CPU_DISPLAY in linux/cpu-plan.conf.
 */
#define _GNU_SOURCE

#include "display-constants.h"
#include "display-feed.h"
#include "display-gfx.h"
#include "display-room.h"

#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <gbm.h>
#include <linux/input.h>
#include <math.h>
#include <poll.h>
#include <stdint.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <xf86drm.h>
#include <xf86drmMode.h>

/* ------------------------------------------------------------------ palette
 *
 * gui_theme._HEX, so the panel and the desktop are the same product. These are the only colours
 * in this program; anything that wants a new one adds it to the theme first. */
#define RGB(h) ((gfx_rgba){ (float)((0x##h >> 16) & 0xFF) / 255.0f, \
                            (float)((0x##h >> 8) & 0xFF) / 255.0f,  \
                            (float)(0x##h & 0xFF) / 255.0f, 1.0f })
static gfx_rgba alpha(gfx_rgba c, float a) { c.a = a; return c; }

#define C_INK        RGB(0E1012)
#define C_PANEL      RGB(1E2226)
#define C_PANEL2     RGB(191D20)
#define C_PLOT       RGB(121517)
#define C_BORDER     RGB(2C3238)
#define C_BORDER_SOFT RGB(242A2F)
#define C_ZERO       RGB(39424A)
#define C_ACCENT     RGB(33C7BC)
#define C_ACCENT_LO  RGB(26A79D)
#define C_TEXT       RGB(E4E8EA)
#define C_MUTED      RGB(7E888F)
#define C_WARNING    RGB(E7A94A)
#define C_DANGER     RGB(E5544B)
#define C_CORR       RGB(4C9BE8)
/* _vu_analog's dial, which is not the app palette: it is a warm mechanical object on purpose. */
#define C_FACE       RGB(E9DFC5)
#define C_DIALINK    RGB(28231C)
#define C_DIALRED    RGB(B6372C)
#define C_NEEDLE     RGB(1A1814)
#define C_HUB        RGB(48423A)
#define C_DIALBRAND  RGB(786E5C)

#define LW AND_PANEL_W
#define LH AND_PANEL_H

/* --------------------------------------------------------------------- state */

typedef enum { M_BRIDGE = 0, M_LAB, M_SPOTLIGHT, M_NOWPLAYING, M_COMPACT, M_STAGE, M_HAZE,
               M_ROOM, M_SLEEP, M_COUNT } mode_t_;
static const char *MODE_NAME[M_COUNT] = { "bridge", "lab", "spotlight", "nowplaying", "compact",
                                          "stage", "haze", "room", "sleep" };
/* SLEEP is not in the swipe cycle: it is a STATE the ladder enters, not a mode anyone chooses. */
#define M_CYCLE 8

typedef enum { W_AWAKE = 0, W_DIM, W_DARK } wake_t;

static struct {
    volatile sig_atomic_t quit;
    int mode, panel;                    /* panel: which cell SPOTLIGHT shows */
    int spot_from;                      /* the mode a tap in SPOTLIGHT goes back to */
    wake_t wake;
    double last_touch, last_active;
    /* the waterfall history, one ring, advanced by the clock and never by the frame rate */
    float *hist;                        /* AND_WF_FRAMES rows of AND_WF_GRID_N */
    int hist_head, hist_fill;
    double next_row, next_texrow;
    /* the spectrogram's scrolling texture: one texel row per displayed pixel row, scrolled with a
     * FRACTIONAL v offset. The desktop oversamples four to one because implot's heatmap is
     * nearest-neighbour sampled and cannot express a subpixel offset; a GL texture can, so the
     * workaround is not needed here and the rows are the pixels. */
    GLuint spg_tex;
    int spg_head;
    double spg_frac;
    float gon_lim;
    double gon_quiet_since;
    float gon_trail[AND_GON_TRAILS][FEED_GON * 2];
    int gon_trail_head, gon_trail_n;
    double gon_trail_next;
    float vu_in, vu_out;                /* needle positions, time-constant smoothed */
    float ylo, yhi;                     /* the live spectrum's expand-only range */
    char state_path[512];
    bool dirty;
    double dirty_at;
    int brightness_pct, rotate;
    /* STAGE: each speaker's energy averaged over AND_STAGE_TAU_S, the image dot on its spring, a
     * short time-sampled trail, peak holds, and the rings a transient throws off a speaker. */
    float st_en[FEED_OUTS], st_pk[FEED_OUTS], st_prev[FEED_OUTS];
    float st_x, st_y, st_vx, st_vy, st_focus;
    float st_trail[45][2];
    int st_trail_n, st_trail_head;
    double st_trail_next;
    struct { int i; float r, a; } st_ring[16];
    float dlg_ce, dlg_se;               /* dialogue: centre and surround power, averaged */
    bool dlg_have_c, dlg_have_s;
    float hz_db[FEED_PROG][AND_HAZE_BANDS];   /* HAZE: each band's glow, instant rise, timed fall */
    unsigned long room_nospec;                /* ROOM frames with a level and no spectrum to shape it */
    /* counters, written on the render loop and read by housekeeping */
    unsigned long frames, late;
    double draw_s, draw_max_ms, last_present;
    /* The interval between presents, bucketed, with min and max over the window. `late` alone is
     * one comparison against one threshold, and COMPACT reported late=300 of 600 frames at a
     * steady 60.0 fps -- which is only possible if intervals alternate short and long. A single
     * count cannot say which half is real; the distribution can. */
    unsigned long pi_b[6];              /* <8, 8-14, 14-20, 20-30, 30-40, >=40 ms */
    double pi_min_ms, pi_max_ms;
} S;

static struct {
    int fd;
    drmModeModeInfo mode;
    uint32_t conn, crtc;
    drmModeCrtc *saved;
    struct gbm_device *gbm;
    struct gbm_surface *surf;
    EGLDisplay egl;
    EGLContext ctx;
    EGLSurface esurf;
    struct gbm_bo *bo;
    uint32_t fb;
} D;

static struct { char path[512]; int max; } BL;   /* a sysfs name can be long; 256 truncated */
static struct { int minx, maxx, miny, maxy; } TOUCH = { 0, 0, 0, 0 };
static int touch_fd = -1, knob_fd = -1;
static gfx_font *F13, *F16, *F20, *F26, *F34, *F52, *F96;
static gfx_font *B16, *B20, *B26, *B34, *B52, *B96;

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

/* CPU actually consumed by this process, all threads. NOT wall time.
 *
 * The first report divided a WALL-CLOCK frame time by the window and called it CPU. At 60 fps with
 * vsync almost all of a frame is spent blocked in the page flip, so it read "cpu=99.9%" for a
 * program that a /proc/<pid>/stat delta measured at 9% of one core. An instrument claiming a fault
 * where there is none is how a morning goes into optimising something that was never slow --
 * CLAUDE.md rule 6, suspect the instrument before the system. */
static double cpu_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static void on_signal(int s) { (void)s; S.quit = 1; }

/* SIGUSR1 asks for one frame as a file. "What is the screen showing?" is otherwise only
 * answerable by walking into the room, and this appliance is usually answered from an ssh
 * session. The handler only raises a flag; the readback happens in the loop, where GL is legal.
 *
 * It writes to /dev/shm, which is tmpfs on this machine (`findmnt -no SOURCE,FSTYPE /dev/shm`) --
 * a 3.7 MB frame dropped on the SD card would be exactly the wear this appliance has rules about.
 * A binary PPM rather than a PNG: no zlib in this process, and the reader is a script. */
static volatile sig_atomic_t want_shot;
static void on_usr1(int s) { (void)s; want_shot = 1; }

/* The screenshot, split across the two threads. The pixels can only be read where the GL context
 * is, so `grab_shot` runs on the render thread; the file is written by `write_shot` on housekeeping.
 *
 * It used to do both on the render thread: a 3.7 MB readback plus 900 thousand fwrite calls, a
 * measured 48 ms frame. That one stall is what exposed the flip-tracking bug in `present` -- the
 * panel then ran at 30 fps until the process restarted (2026-09-27; see present). An instrument must
 * not become the fault, and this one was the only thing ever seen to trigger it. */
static unsigned char *shot_px;
static int shot_w, shot_h;
static volatile int shot_ready;

static void grab_shot(int w, int h)
{
    if (shot_ready) return;                       /* the last one has not been written yet */
    if (!shot_px) shot_px = malloc((size_t)w * h * 4);
    if (!shot_px) return;
    glReadPixels(0, 0, w, h, GL_RGBA, GL_UNSIGNED_BYTE, shot_px);
    shot_w = w; shot_h = h;
    __sync_synchronize();
    shot_ready = 1;
}

static void write_shot(void)
{
    if (!shot_ready) return;
    __sync_synchronize();
    int w = shot_w, h = shot_h;
    FILE *f = fopen("/dev/shm/antinode-display.ppm", "wb");
    if (f) {
        fprintf(f, "P6\n%d %d\n255\n", w, h);
        /* glReadPixels gives bottom-up; PPM is top-down. */
        unsigned char *row = malloc((size_t)w * 3);
        for (int y = h - 1; row && y >= 0; y--) {
            for (int x = 0; x < w; x++)
                memcpy(row + x * 3, shot_px + ((size_t)y * w + x) * 4, 3);
            fwrite(row, 1, (size_t)w * 3, f);
        }
        free(row);
        fclose(f);
        printf("display: wrote /dev/shm/antinode-display.ppm (%dx%d, framebuffer orientation)\n", w, h);
        fflush(stdout);
    }
    shot_ready = 0;
}

/* ============================================================== the backlight
 *
 * Written ONLY from the housekeeping thread. It is a sysfs write, so it is a syscall that can
 * block, and the render loop may not make one. */

static bool backlight_find(void)
{
    DIR *d = opendir("/sys/class/backlight");
    if (!d) return false;
    struct dirent *e;
    while ((e = readdir(d))) {
        if (e->d_name[0] == '.') continue;
        char p[512];
        snprintf(p, sizeof p, "/sys/class/backlight/%s/max_brightness", e->d_name);
        FILE *f = fopen(p, "r");
        if (!f) continue;
        int mx = 0;
        if (fscanf(f, "%d", &mx) == 1 && mx > 0) {
            BL.max = mx;
            snprintf(BL.path, sizeof BL.path, "/sys/class/backlight/%s/brightness", e->d_name);
        }
        fclose(f);
        if (BL.max) break;
    }
    closedir(d);
    return BL.max > 0;
}

static void backlight_set(int pct)
{
    if (!BL.max) return;
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
    int v = BL.max * pct / 100;
    int fd = open(BL.path, O_WRONLY);
    if (fd < 0) return;
    char b[16];
    int n = snprintf(b, sizeof b, "%d", v);
    ssize_t ignored = write(fd, b, (size_t)n);
    (void)ignored;
    close(fd);
}

/* ==================================================================== input */

static int open_input(bool want_touch)
{
    DIR *d = opendir("/dev/input");
    if (!d) return -1;
    struct dirent *e;
    int found = -1;
    while ((e = readdir(d)) && found < 0) {
        if (strncmp(e->d_name, "event", 5)) continue;
        char p[512];
        snprintf(p, sizeof p, "/dev/input/%s", e->d_name);
        int fd = open(p, O_RDONLY | O_NONBLOCK);
        if (fd < 0) continue;
        unsigned long abs_bits[(ABS_MAX + 8 * sizeof(long)) / (8 * sizeof(long))];
        unsigned long key_bits[(KEY_MAX + 8 * sizeof(long)) / (8 * sizeof(long))];
        memset(abs_bits, 0, sizeof abs_bits);
        memset(key_bits, 0, sizeof key_bits);
        ioctl(fd, EVIOCGBIT(EV_ABS, sizeof abs_bits), abs_bits);
        ioctl(fd, EVIOCGBIT(EV_KEY, sizeof key_bits), key_bits);
#define BIT(a, n) ((a)[(n) / (8 * sizeof(long))] & (1UL << ((n) % (8 * sizeof(long)))))
        bool is_touch = BIT(abs_bits, ABS_MT_POSITION_X) && BIT(abs_bits, ABS_MT_POSITION_Y);
        bool is_knob = BIT(key_bits, KEY_VOLUMEUP) || BIT(key_bits, KEY_VOLUMEDOWN);
#undef BIT
        if (want_touch && is_touch) {
            struct input_absinfo ai;
            if (ioctl(fd, EVIOCGABS(ABS_MT_POSITION_X), &ai) == 0) {
                TOUCH.minx = ai.minimum; TOUCH.maxx = ai.maximum;
            }
            if (ioctl(fd, EVIOCGABS(ABS_MT_POSITION_Y), &ai) == 0) {
                TOUCH.miny = ai.minimum; TOUCH.maxy = ai.maximum;
            }
            found = fd;
        } else if (!want_touch && is_knob && !is_touch) {
            found = fd;
        } else {
            close(fd);
        }
    }
    closedir(d);
    /* NEVER EVIOCGRAB. knob.py makes the same promise for the same reason: the knob must keep
     * working as an ordinary input for everything else on the machine, and this program reading it
     * for a wake signal must not take it away from the process that acts on it. */
    return found;
}

/* A touch gesture, reduced to what the panel actually uses: a swipe left or right, or a tap. The
 * first touch after the screen has gone dim or dark is CONSUMED by the wake -- otherwise brushing
 * a sleeping screen does something you did not ask for. */
/* Raw touch -> the panel's framebuffer -> LOGICAL landscape, undoing the same rotation the
 * projection applies. The evdev ranges come from the device itself rather than from an assumed
 * resolution: a touch panel's coordinate space is its own, and assuming it matches the display's
 * is a classic way to end up with a screen whose taps land an inch from the finger. */
static void touch_to_logical(int rx, int ry, float *lx, float *ly)
{
    float u = TOUCH.maxx > TOUCH.minx ? (float)(rx - TOUCH.minx) / (TOUCH.maxx - TOUCH.minx) : 0;
    float v = TOUCH.maxy > TOUCH.miny ? (float)(ry - TOUCH.miny) / (TOUCH.maxy - TOUCH.miny) : 0;
    float px = u * D.mode.hdisplay, py = v * D.mode.vdisplay;
    switch (((S.rotate % 360) + 360) % 360) {
    case 90:  *lx = py; *ly = (float)D.mode.hdisplay - px; break;
    case 270: *lx = (float)D.mode.vdisplay - py; *ly = px; break;
    case 180: *lx = (float)D.mode.hdisplay - px; *ly = (float)D.mode.vdisplay - py; break;
    default:  *lx = px; *ly = py; break;
    }
}

static int compact_panel_at(float lx, float ly);

/* Gesture counters. A component must be able to say what it did NOT do: "my swipe did nothing"
 * and "the panel never saw my finger" are different faults with different fixes, and without
 * these the only way to tell them apart is to sit on the floor with evtest. */
static struct { unsigned long downs, taps, swipes, wakes, unrecognised; } TG;
/* How often the drawn signal state changed. "Flips too aggressively" is a rate, so it gets one. */
static unsigned long SIG_FLIPS;

static void finish_gesture(float lx, float ly, float lx0, float ly0, double held)
{
    float dx = lx - lx0, dy = ly - ly0;
    if (fabsf(dx) > 120 && fabsf(dx) > fabsf(dy) * 2) {
        /* Swipe left goes forward through the modes, right goes back -- the direction a page
         * moves under the finger. SLEEP is not in the cycle: it is a state the ladder enters,
         * never one anybody chooses. */
        S.mode = (S.mode + (dx > 0 ? M_CYCLE - 1 : 1)) % M_CYCLE;
        S.dirty = true; S.dirty_at = now_s();
        TG.swipes++;
    } else if (held < 0.6 && fabsf(dx) < 40 && fabsf(dy) < 40) {
        if (S.mode == M_LAB) {
            /* Promote the cell under the finger. The bounds are mode_lab's grid exactly. */
            S.panel = (ly > 390 ? 2 : 0) + (lx > 640 ? 1 : 0);
            S.spot_from = M_LAB;
            S.mode = M_SPOTLIGHT;
            S.dirty = true; S.dirty_at = now_s();
        } else if (S.mode == M_COMPACT) {
            int pnl = compact_panel_at(lx, ly);      /* -1 over the meters or the left column */
            if (pnl >= 0) {
                S.panel = pnl;
                S.spot_from = M_COMPACT;
                S.mode = M_SPOTLIGHT;
                S.dirty = true; S.dirty_at = now_s();
            }
        } else if (S.mode == M_SPOTLIGHT) {
            /* Back to where it was promoted FROM. Always returning to LAB was fine while LAB was
             * the only way in; with two, it would drop somebody into a view they never chose. */
            S.mode = (S.spot_from == M_COMPACT) ? M_COMPACT : M_LAB;
            S.dirty = true; S.dirty_at = now_s();
        }
        TG.taps++;
    } else {
        TG.unrecognised++;
    }
}

/* One finger, on a five-slot type-B multitouch panel.
 *
 * **The tracking id arrives BEFORE the first position report for that touch.** Latching the start
 * point when the id appears therefore captured whatever `tx,ty` happened to hold -- the PREVIOUS
 * gesture's release point, or (-1,-1) on the first touch ever -- so `dx` was measured between two
 * unrelated places and swipes did whatever the last one had left behind. Found by reading the
 * device's own axes rather than the code: ABS_MT_SLOT max 4, ABS_MT_TRACKING_ID present, so this
 * is protocol B and a position is only complete at SYN_REPORT.
 *
 * Slot 0 only. A second finger is not a gesture this panel has, and letting slot 1 write the same
 * x,y is how a two-finger rest turns into a swipe. */
static void handle_touch(void)
{
    static int slot = 0, tx = -1, ty = -1;
    static float lx0 = 0, ly0 = 0;
    static bool down = false, have_start = false;
    static double down_t = 0;
    struct input_event ev;
    while (touch_fd >= 0 && read(touch_fd, &ev, sizeof ev) == (ssize_t)sizeof ev) {
        if (ev.type == EV_ABS) {
            switch (ev.code) {
            case ABS_MT_SLOT:
                slot = ev.value;
                break;
            case ABS_MT_POSITION_X: case ABS_X:
                if (slot == 0) tx = ev.value;
                break;
            case ABS_MT_POSITION_Y: case ABS_Y:
                if (slot == 0) ty = ev.value;
                break;
            case ABS_MT_TRACKING_ID:
                if (slot != 0) break;
                if (ev.value >= 0) {
                    down = true; have_start = false; down_t = now_s();
                    TG.downs++;
                } else if (down) {
                    down = false;
                    /* A touch on a dim or dark screen is CONSUMED by the wake. Otherwise brushing
                     * a sleeping panel does something nobody asked for. */
                    bool asleep = (S.wake != W_AWAKE);
                    S.last_touch = now_s();
                    if (asleep || !have_start) { TG.wakes++; break; }
                    float lx, ly;
                    touch_to_logical(tx, ty, &lx, &ly);
                    finish_gesture(lx, ly, lx0, ly0, now_s() - down_t);
                }
                break;
            }
        } else if (ev.type == EV_SYN && ev.code == SYN_REPORT) {
            if (down && !have_start && tx >= 0 && ty >= 0) {
                touch_to_logical(tx, ty, &lx0, &ly0);
                have_start = true;
            }
        }
    }
    /* The knob is a WAKE signal only. Turning it changes the appliance's volume through the
     * process that owns that decision; this program never acts on it beyond lighting the screen. */
    while (knob_fd >= 0 && read(knob_fd, &ev, sizeof ev) == (ssize_t)sizeof ev)
        if (ev.type == EV_KEY && ev.value) S.last_touch = now_s();
}

/* ========================================================== persisted state
 *
 * The mode and the brightness are APPLIANCE FACTS: it is the appliance's own screen, they must
 * survive a reboot, and the desktop must never impose one. So they live beside volume.json on the
 * appliance and never in the desktop's settings.json. AGENTS.md, "Where state lives". */

static void state_load(void)
{
    FILE *f = fopen(S.state_path, "r");
    if (!f) return;
    char b[512] = "";
    size_t n = fread(b, 1, sizeof b - 1, f);
    b[n] = 0;
    fclose(f);
    /* The VALUE, matched whole. It was `strstr(rest_of_file, name)`, which only worked because no
     * mode name happened to occur inside another or inside a later key -- a property one new
     * name away from breaking silently, and this change adds one. */
    char *m = strstr(b, "\"mode\"");
    char *q = m ? strchr(m + 6, '"') : NULL;
    char *e = q ? strchr(q + 1, '"') : NULL;
    if (q && e) {
        size_t len = (size_t)(e - q - 1);
        for (int i = 0; i < M_CYCLE; i++)
            if (strlen(MODE_NAME[i]) == len && !strncmp(q + 1, MODE_NAME[i], len)) {
                S.mode = i;
                break;
            }
    }
    /* Which analyser SPOTLIGHT enlarges is part of the mode choice, so it survives a reboot with
     * it. It did not: a restart always came back on the spectrum, whatever had been enlarged. */
    char *pn = strstr(b, "\"panel\"");
    if (pn && strchr(pn, ':')) {
        int v = atoi(strchr(pn, ':') + 1);
        if (v >= 0 && v <= 3) S.panel = v;
    }
    char *br = strstr(b, "\"brightness\"");
    if (br && strchr(br, ':')) {
        int v = atoi(strchr(br, ':') + 1);
        if (v >= 5 && v <= 100) S.brightness_pct = v;
    }
}

static void state_save(void)
{
    /* Written from the housekeeping thread only, and debounced to one write per gesture. A power
     * cut inside the debounce window loses the last mode change, which is cheaper than the SD wear
     * and the input-thread jitter that writing per event caused on the volume knob. */
    char tmp[600];
    snprintf(tmp, sizeof tmp, "%s.tmp", S.state_path);
    FILE *f = fopen(tmp, "w");
    if (!f) return;
    fprintf(f, "{\"mode\": \"%s\", \"panel\": %d, \"brightness\": %d}\n",
            MODE_NAME[S.mode < M_CYCLE ? S.mode : 0], S.panel & 3, S.brightness_pct);
    fclose(f);
    rename(tmp, S.state_path);
}

/* ================================================================= DRM / EGL */

static bool drm_open(const char *want_card)
{
    char path[64];
    for (int i = 0; i < 8; i++) {
        if (want_card) snprintf(path, sizeof path, "%s", want_card);
        else snprintf(path, sizeof path, "/dev/dri/card%d", i);
        D.fd = open(path, O_RDWR | O_CLOEXEC);
        if (D.fd < 0) { if (want_card) return false; else continue; }
        drmModeRes *res = drmModeGetResources(D.fd);
        if (res) {
            for (int c = 0; c < res->count_connectors; c++) {
                drmModeConnector *conn = drmModeGetConnector(D.fd, res->connectors[c]);
                if (!conn) continue;
                if (conn->connection == DRM_MODE_CONNECTED && conn->count_modes > 0) {
                    D.conn = conn->connector_id;
                    D.mode = conn->modes[0];          /* index 0 is the preferred mode */
                    drmModeEncoder *enc = conn->encoder_id
                        ? drmModeGetEncoder(D.fd, conn->encoder_id) : NULL;
                    if (enc) { D.crtc = enc->crtc_id; drmModeFreeEncoder(enc); }
                    if (!D.crtc && res->count_crtcs) D.crtc = res->crtcs[0];
                    drmModeFreeConnector(conn);
                    drmModeFreeResources(res);
                    return true;
                }
                drmModeFreeConnector(conn);
            }
            drmModeFreeResources(res);
        }
        close(D.fd);
        D.fd = -1;
        if (want_card) return false;
    }
    return false;
}

static bool egl_init(void)
{
    D.gbm = gbm_create_device(D.fd);
    if (!D.gbm) return false;
    D.surf = gbm_surface_create(D.gbm, D.mode.hdisplay, D.mode.vdisplay, GBM_FORMAT_XRGB8888,
                                GBM_BO_USE_SCANOUT | GBM_BO_USE_RENDERING);
    if (!D.surf) { fprintf(stderr, "display: gbm_surface_create failed\n"); return false; }
    D.egl = eglGetDisplay((EGLNativeDisplayType)D.gbm);
    if (!eglInitialize(D.egl, NULL, NULL)) return false;
    eglBindAPI(EGL_OPENGL_ES_API);
    EGLint attr[] = { EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8,
                      EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 0,
                      EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT, EGL_NONE };
    EGLConfig cfg = NULL;
    EGLint n = 0, want = (EGLint)GBM_FORMAT_XRGB8888;
    EGLConfig all[64];
    if (!eglChooseConfig(D.egl, attr, all, 64, &n) || n == 0) return false;
    for (EGLint i = 0; i < n; i++) {
        EGLint id = 0;
        eglGetConfigAttrib(D.egl, all[i], EGL_NATIVE_VISUAL_ID, &id);
        if (id == want) { cfg = all[i]; break; }
    }
    if (!cfg) cfg = all[0];
    /* ROOM needs ES 3; everything else is ES 2 and an ES 3 context runs it unchanged. */
    EGLint ca[] = { EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE };
    D.ctx = eglCreateContext(D.egl, cfg, EGL_NO_CONTEXT, ca);
    if (D.ctx == EGL_NO_CONTEXT) {
        ca[1] = 2;
        D.ctx = eglCreateContext(D.egl, cfg, EGL_NO_CONTEXT, ca);
    }
    if (D.ctx == EGL_NO_CONTEXT) return false;
    D.esurf = eglCreateWindowSurface(D.egl, cfg, (EGLNativeWindowType)D.surf, NULL);
    if (D.esurf == EGL_NO_SURFACE) return false;
    return eglMakeCurrent(D.egl, D.esurf, D.esurf, D.ctx);
}

/* Page flips, tracked by ID, and what the KERNEL says about each one.
 *
 * **The bug this replaced, measured 2026-09-27.** The handler cleared a `bool waiting` through a
 * pointer to `present`'s stack -- the same address every frame -- so one event arriving a frame late
 * cleared the NEXT frame's flag. From then on each successful flip returned at once by consuming
 * the previous flip's event, the next drmModePageFlip found that flip still pending and failed with
 * EBUSY, and the fallback was a blocking drmModeSetCrtc. The panel's own counters, across one
 * screenshot (a 48 ms frame):
 *
 *     before   vblanks/flip 1=601 2=0    pageflip failed=0            present 14-20ms=601
 *     after    vblanks/flip 1=0   2=301  pageflip failed=301 errno 16  present <8ms=300 30-40ms=300
 *
 * i.e. a true 30 fps that looked like 60 in the frame count, and it lasted until the process
 * restarted. Now each flip carries an ID as its user data, only that ID's event completes it, a
 * stray one is counted instead of obeyed, and a flip still in flight is waited for rather than
 * collided with.
 *
 * The vblank sequence delta is kept as the instrument: our own wake-up times can alternate while the
 * panel still updates every vblank, or the panel can really drop to every other one, and only the
 * kernel's sequence number tells those apart. */
static struct { unsigned last; unsigned long d1, d2, d3, d0; double swap_max_ms, wait_max_ms;
                unsigned long swap_slow, flip_fail, setcrtc, stale, timeouts, eintr; int last_errno; } FL;
static struct { unsigned next_id, want_id; bool pending; } PF;

static void flip_handler(int fd, unsigned f, unsigned sec, unsigned usec, void *data)
{
    (void)fd; (void)sec; (void)usec;
    if (FL.last) {
        unsigned d = f - FL.last;
        if (d == 1) FL.d1++; else if (d == 2) FL.d2++; else if (d == 0) FL.d0++; else FL.d3++;
    }
    FL.last = f;
    if ((unsigned)(uintptr_t)data == PF.want_id) PF.pending = false;
    else FL.stale++;
}

/* Until the outstanding flip's OWN event arrives, or 200 ms -- never block forever on a flip. */
static void wait_flip(void)
{
    drmEventContext ectx;
    memset(&ectx, 0, sizeof ectx);
    ectx.version = 2;
    ectx.page_flip_handler = flip_handler;
    struct pollfd pfd = { .fd = D.fd, .events = POLLIN };
    double t0 = now_s();
    while (PF.pending) {
        int r = poll(&pfd, 1, 200);
        /* EINTR is a signal, not a timeout. Treating it as one is how this broke: SIGUSR1 (the
         * screenshot) cut a wait short, the flip's real event arrived a frame later and completed
         * the NEXT flip, and the loop stayed a frame out of step until restart. Measured as
         * `timeouts=1 stale=1` on every screenshot while no wait ever exceeded 16 ms. */
        if (r < 0 && errno == EINTR) { FL.eintr++; continue; }
        if (r <= 0) { FL.timeouts++; PF.pending = false; break; }
        drmHandleEvent(D.fd, &ectx);
    }
    double wt = (now_s() - t0) * 1000.0;
    if (wt > FL.wait_max_ms) FL.wait_max_ms = wt;
}

static int issue_flip(uint32_t fb)
{
    PF.want_id = ++PF.next_id;
    int rc = drmModePageFlip(D.fd, D.crtc, fb, DRM_MODE_PAGE_FLIP_EVENT,
                             (void *)(uintptr_t)PF.want_id);
    if (rc == 0) PF.pending = true;
    return rc;
}

static bool present(void)
{
    double ts0 = now_s();
    eglSwapBuffers(D.egl, D.esurf);
    double sw = (now_s() - ts0) * 1000.0;
    if (sw > FL.swap_max_ms) FL.swap_max_ms = sw;
    if (sw > 8.0) FL.swap_slow++;
    struct gbm_bo *bo = gbm_surface_lock_front_buffer(D.surf);
    if (!bo) return false;
    uint32_t handles[4] = { gbm_bo_get_handle(bo).u32, 0, 0, 0 };
    uint32_t pitches[4] = { gbm_bo_get_stride(bo), 0, 0, 0 };
    uint32_t offsets[4] = { 0, 0, 0, 0 };
    uint32_t fb = 0;
    if (drmModeAddFB2(D.fd, gbm_bo_get_width(bo), gbm_bo_get_height(bo), GBM_FORMAT_XRGB8888,
                      handles, pitches, offsets, &fb, 0) != 0) {
        gbm_surface_release_buffer(D.surf, bo);
        return false;
    }
    if (!D.bo) {
        drmModeSetCrtc(D.fd, D.crtc, fb, 0, 0, &D.conn, 1, &D.mode);
    } else {
        wait_flip();                                /* nothing of ours may still be in flight */
        int rc = issue_flip(fb);
        if (rc != 0 && errno == EBUSY) {
            /* The kernel has a flip we are not tracking. Take its event (counted as stale), then
             * try once more -- a one-frame hiccup, where the old fallback made it permanent. */
            FL.flip_fail++;
            FL.last_errno = errno;
            PF.pending = true;
            PF.want_id = 0;                         /* no ID of ours matches: wait for any event */
            wait_flip();
            rc = issue_flip(fb);
        }
        if (rc == 0) {
            wait_flip();
        } else {
            FL.flip_fail++;
            FL.last_errno = errno;
            FL.setcrtc++;
            drmModeSetCrtc(D.fd, D.crtc, fb, 0, 0, &D.conn, 1, &D.mode);
        }
        drmModeRmFB(D.fd, D.fb);
        gbm_surface_release_buffer(D.surf, D.bo);
    }
    D.bo = bo;
    D.fb = fb;
    return true;
}

/* ================================================================== helpers */

static float clampf(float v, float lo, float hi) { return v < lo ? lo : v > hi ? hi : v; }

/* SILENT and STALE are different faults and must not look the same.
 *
 * "The plots stop updating between songs" -- reported from the room, and the panels were drawing
 * nothing whenever `db` was null, which is how the service says SILENCE. Meanwhile the feed was a
 * measured 15.0/s throughout, so the picture was frozen by this program and not by any absence of
 * data. Silence is a fact about the music and must be DRAWN; a dead feed is a fact about the
 * appliance and must be NAMED. Showing one as the other is the "quiet log proves nothing" trap
 * with pixels instead of a log. */
/* `sigstate`, not `sig_t`: glibc's <signal.h> already has that name. */
typedef enum { SIG_LIVE, SIG_SILENT, SIG_NOTAP, SIG_STALE } sigstate;

/* THREE ways for a panel to have nothing to draw, and they are three different facts.
 *
 * SILENT   the programme is quiet. Draw it: a floor trace, a point at the origin.
 * NOTAP    the engine is PLAYING and the tap hears nothing, so the tap is not on the programme.
 * STALE    no frames are arriving at all. That one is about this appliance, not its music.
 *
 * NOTAP exists because of a real evening: the panels went blank mid-session and read "silence"
 * while the speakers were playing. The appliance had moved to analog direct -- the engine captures
 * the ADC, nothing writes the loopback bus, and the tap is a fan-out of that bus. Every component
 * was working and the panel was the only thing that could see the gap, and it said the wrong word.
 *
 * The panel reports what it OBSERVES and never names the routing mode: which mode is in force is
 * the appliance's own fact and /agent/sources already states it in its own words. */
/* Is the ENGINE making sound? The one answer to that question, for both of its askers: the no-tap
 * state and the wake ladder. Two copies of it would drift, and the symptom would be the panel
 * saying "no tap" at a level where it is also deciding nothing is playing.
 *
 * PRE-FADER: `out_peak_db` is measured after the master volume, so the fader comes off it --
 * otherwise turning the room down would put the screen to sleep mid-song. And a stopped engine is
 * not playing: its peak array comes back empty and the parser leaves the last reading standing. */
static bool engine_playing(const feed_snapshot *s)
{
    return s->running && (s->out_peak_db - s->volume_db) > AND_ENGINE_PLAYING_DB;
}

static sigstate signal_state(const feed_snapshot *s)
{
    if (s->live_age_s > 1.0) return SIG_STALE;      /* 15 frames a second: one second is 15 missed */
    if (s->have_spectrum) return SIG_LIVE;
    if (engine_playing(s)) return SIG_NOTAP;
    return SIG_SILENT;
}

/* The picture the instantaneous panels draw: the snapshot, with its last LIVE spectrum and stereo
 * block held for AND_SIGNAL_HOLD_S after the tap goes quiet. See display_constants.SIGNAL_HOLD_S
 * for why, and why the history panels are deliberately NOT given this: they are fed from
 * push_history with the real snapshot, before this runs. */
static void apply_hold(const feed_snapshot *s, feed_snapshot *d, double t)
{
    static float held_db[FEED_BANDS], held_l[FEED_GON], held_r[FEED_GON];
    static double spec_t = -1e9, st_t = -1e9;
    *d = *s;
    if (s->have_spectrum) {
        memcpy(held_db, s->db, sizeof held_db);
        spec_t = t;
    } else if (t - spec_t < AND_SIGNAL_HOLD_S) {
        memcpy(d->db, held_db, sizeof held_db);
        d->have_spectrum = true;
    }
    if (s->have_stereo) {
        memcpy(held_l, s->l, sizeof held_l);
        memcpy(held_r, s->r, sizeof held_r);
        st_t = t;
    } else if (t - st_t < AND_SIGNAL_HOLD_S) {
        memcpy(d->l, held_l, sizeof held_l);
        memcpy(d->r, held_r, sizeof held_r);
        d->have_stereo = true;
    }
}

static const char *sig_label(sigstate k)
{
    return k == SIG_LIVE ? "" : k == SIG_SILENT ? "silence"
         : k == SIG_NOTAP ? "no tap" : "no feed";
}

/* Absolute dBFS -> dial position, 0..1. `display_constants.db_to_frac` is the owner; this is the
 * same arithmetic against the same generated constant.
 *
 * It was `(dbfs + 20) / 20 * 0.80` -- a second mapping invented here, with the dial's bottom at
 * -20 dBFS. Programme material on this appliance sits around -21 dBFS, so BOTH needles clamped to
 * exactly zero and the meters looked dead while the desktop's showed the music. Eight days, found
 * in one minute against the running appliance; reasoning from the source would not have found it,
 * because each mapping is perfectly sensible on its own. */
/* RMS of the tap's own stereo block, in dBFS. The INPUT needle's data at 15 Hz instead of 2.
 *
 * `/api/state` costs a measured 11.7 ms median on this appliance, so polling it at meter rate is
 * several per cent of a core for a number the live stream is already carrying the samples for.
 * RMS and not peak, deliberately: `/api/state`'s `capture` is an RMS, a VU dial's ballistics imply
 * a quasi-RMS, and swapping in a peak here would put a different quantity behind the same face. */
static double tap_rms_db(const feed_snapshot *s)
{
    if (!s->have_stereo) return -1000.0;
    double acc = 0.0;
    for (int i = 0; i < FEED_GON; i++)
        acc += (double)s->l[i] * s->l[i] + (double)s->r[i] * s->r[i];
    double rms = sqrt(acc / (2.0 * FEED_GON));
    return rms > 1e-7 ? 20.0 * log10(rms) : -1000.0;
}

static float vu_pos(double dbfs)
{
    return clampf((float)((dbfs - AND_VU_FLOOR_DB) / (0.0 - AND_VU_FLOOR_DB)), 0.0f, 1.0f);
}

/* Log frequency -> x within a plot. The wire grid is geometric, so this is a plain log map.
 *
 * The two endpoint logs are CONSTANTS and were being recomputed on every call -- three log10() per
 * point, 1440 a frame for a 480-point spectrum, two of them for 20 and 20000. The panel measured
 * 339 us a frame against the goniometer's 68 us for MORE vertices, which is what pointed here
 * rather than at the vertex count. Breakdown first, optimisation second. */
#define FX_A 1.3010299956639813        /* log10(20) */
#define FX_SPAN 3.0                    /* log10(20000) - log10(20) */

static float fx(double hz, float x0, float w)
{
    return x0 + (float)((log10(hz < 20 ? 20 : hz) - FX_A) / FX_SPAN) * w;
}

static gfx_rgba wf_color(double t)
{
    t = t < 0 ? 0 : t > 1 ? 1 : t;
    for (int i = 0; i + 1 < AND_WF_STOPS; i++) {
        double a = and_wf_stops[i][0], b = and_wf_stops[i + 1][0];
        if (t <= b || i + 2 == AND_WF_STOPS) {
            double u = (b > a) ? (t - a) / (b - a) : 0.0;
            u = u < 0 ? 0 : u > 1 ? 1 : u;
            gfx_rgba c;
            c.r = (float)(and_wf_stops[i][1] + (and_wf_stops[i + 1][1] - and_wf_stops[i][1]) * u);
            c.g = (float)(and_wf_stops[i][2] + (and_wf_stops[i + 1][2] - and_wf_stops[i][2]) * u);
            c.b = (float)(and_wf_stops[i][3] + (and_wf_stops[i + 1][3] - and_wf_stops[i][3]) * u);
            c.a = 1.0f;
            return c;
        }
    }
    return C_TEXT;
}

/* implot's jet, which is what the desktop's spectrogram uses. Keeping the same colormap matters
 * more than whether jet is a good one: two views of the same audio that look different send people
 * hunting for a fault that is only a palette. */
static void jet(double t, unsigned char *out)
{
    static const double stops[6][4] = {
        { 0.000, 0, 0, 131 }, { 0.125, 0, 60, 170 }, { 0.375, 5, 255, 255 },
        { 0.625, 255, 255, 0 }, { 0.875, 250, 0, 0 }, { 1.000, 128, 0, 0 },
    };
    t = t < 0 ? 0 : t > 1 ? 1 : t;
    for (int i = 0; i + 1 < 6; i++) {
        if (t <= stops[i + 1][0] || i + 2 == 6) {
            double a = stops[i][0], b = stops[i + 1][0];
            double u = (b > a) ? (t - a) / (b - a) : 0.0;
            for (int k = 0; k < 3; k++)
                out[k] = (unsigned char)(stops[i][k + 1] + (stops[i + 1][k + 1] - stops[i][k + 1]) * u);
            out[3] = 255;
            return;
        }
    }
}

/* ============================================================ the VU dial
 *
 * _vu_analog's dial, drawn at any size. The radius is constrained by BOTH axes and the dial block
 * is then centred in the face: the desktop takes it from the height alone, which is safe only
 * because its box is always about 1.7:1. Drawn into a squarer box that way, the +-50 degree arc
 * runs outside the dial face and takes the -20 and +3 labels with it -- which is exactly what the
 * first cut of the panel layout did, and what the user caught in review. sin(50 deg) is 0.766, so
 * the arc's half-width is 0.766 R however much height there is to spare. */
static void draw_vu(float x, float y, float w, float h, float level, bool hot)
{
    const float DEG = (float)AND_VU_ARC_DEG * 3.14159265f / 180.0f;
    float fx0 = x + 30, fy0 = y + 30, fx1 = x + w - 30, fy1 = y + h - 30;
    float fw = fx1 - fx0, fh = fy1 - fy0;
    float S_ = sinf(DEG);
    float R = fminf((fw / 2.0f - 0.09f * fw) / S_, fh / 1.22f);
    float k = R / 103.0f;
    float cx = (fx0 + fx1) / 2.0f;
    float cy = fy0 + (fh - 1.22f * R) / 2.0f + 0.13f * R + R;

    gfx_rrect(x, y, w, h, 13 * k * 0.6f, RGB(111316));
    gfx_rrect_line(x + 7, y + 7, w - 14, h - 14, 11 * k * 0.6f, 2.0f, alpha(C_ACCENT, 0.45f));
    gfx_rrect(fx0, fy0, fw, fh, 7 * k * 0.6f, C_FACE);
    gfx_vgrad(fx0 + 3, fy0 + 3, fw - 6, fh * 0.42f,
              (gfx_rgba){ 1, 1, 1, 0.18f }, (gfx_rgba){ 1, 1, 1, 0.0f });

    /* -90 degrees puts angle 0 at the top; the dial sweeps +-AND_VU_ARC_DEG about it. */
    float a0 = -1.5707963f - DEG, a1 = -1.5707963f + DEG;
    gfx_arc(cx, cy, R, a0, a1, 2.0f * k, C_DIALINK);
    gfx_arc(cx, cy, R, a0 + (a1 - a0) * (float)AND_VU_RED_FROM, a1, 3.5f * k, C_DIALRED);

    /* Every TICK is drawn; a LABEL is skipped when it would overlap the last one drawn.
     *
     * The scale's -7 and -5 sit 11 degrees apart. On BRIDGE's big dial that is 50 px of arc and
     * both labels fit; on COMPACT's desktop-sized dial it is 16 px for two 13 px labels, and they
     * printed as "-7-5". Dropping whichever collides, measured rather than listed, keeps every label
     * on a dial with room for it and never hard-codes which ones a small dial may lose. The ends
     * and the red 0 / +3 are never the ones dropped: they are drawn first. */
    gfx_font *lf = k > 2.2f ? F34 : k > 1.4f ? F20 : F13;
    static const int order[] = { 0, 6, 5, 1, 3, 2, 4 };   /* -20, +3, 0, -10, -5, -7, -3 */
    float lxs[AND_VU_TICKS], lws[AND_VU_TICKS];
    int drawn = 0;
    for (int oi = 0; oi < AND_VU_TICKS && oi < (int)(sizeof order / sizeof order[0]); oi++) {
        int i = order[oi];
        float t = (float)and_vu_ticks[i].at;
        float a = a0 + (a1 - a0) * t;
        bool red = and_vu_ticks[i].label[0] == '0' || and_vu_ticks[i].label[0] == '+';
        gfx_rgba c = red ? C_DIALRED : C_DIALINK;
        gfx_line(cx + (R - 9 * k) * cosf(a), cy + (R - 9 * k) * sinf(a),
                 cx + R * cosf(a), cy + R * sinf(a), 2.0f * k, c);
        float lxp = cx + (R - 21 * k) * cosf(a);
        float lw_ = gfx_text_w(lf, and_vu_ticks[i].label);
        bool clash = false;
        for (int d = 0; d < drawn; d++)
            if (fabsf(lxp - lxs[d]) < (lw_ + lws[d]) * 0.5f + 3.0f) { clash = true; break; }
        if (clash) continue;
        lxs[drawn] = lxp; lws[drawn] = lw_; drawn++;
        gfx_text_mid(lf, lxp, cy + (R - 21 * k) * sinf(a) + gfx_text_h(lf) * 0.32f,
                     and_vu_ticks[i].label, c);
    }
    gfx_font *vf = k > 2.2f ? B34 : k > 1.4f ? B20 : B16;
    gfx_text_mid(vf, cx, cy - 30 * k, "VU", C_DIALINK);
    gfx_font *bf = k > 2.2f ? F26 : F13;
    gfx_text(bf, fx0 + 8 * k, fy1 - 11 * k, "ANTINODE", C_DIALBRAND);

    float lx = fx1 - 15 * k, ly = fy0 + 15 * k;
    if (hot) gfx_circle(lx, ly, 9 * k, alpha(C_DANGER, 0.30f));
    gfx_circle(lx, ly, 4.5f * k, hot ? C_DIALRED : RGB(604A46));
    gfx_text_right(bf, lx - 9 * k, ly + gfx_text_h(bf) * 0.30f, "PK", C_DIALBRAND);

    float a = a0 + (a1 - a0) * clampf(level, 0.0f, 1.0f);
    gfx_line(cx, cy, cx + R * 0.95f * cosf(a), cy + R * 0.95f * sinf(a), 2.6f * k, C_NEEDLE);
    gfx_circle(cx, cy, 7 * k, C_HUB);
    gfx_circle(cx, cy, 3 * k, C_NEEDLE);
}

/* ============================================================== the panels */

static void panel_spectrum(const feed_snapshot *s, float x, float y, float w, float h)
{
    gfx_rect(x, y, w, h, C_PLOT);
    gfx_rrect_line(x, y, w, h, 0, 1.0f, C_BORDER);
    for (int d = -36; d <= 12; d += 12) {
        float yy = y + h * (1.0f - ((float)d - S.ylo) / (S.yhi - S.ylo));
        if (yy < y || yy > y + h) continue;
        gfx_line(x, yy, x + w, yy, 1.0f, C_BORDER_SOFT);
    }
    for (int i = 0; i < 3; i++) {
        double f = i == 0 ? 100.0 : i == 1 ? 1000.0 : 10000.0;
        float xx = fx(f, x, w);
        gfx_line(xx, y, xx, y + h, 1.0f, C_BORDER_SOFT);
        gfx_text_mid(F13, xx, y + h - 6, i == 0 ? "100" : i == 1 ? "1k" : "10k", C_MUTED);
    }
    sigstate k = signal_state(s);
    if (k != SIG_LIVE) {
        /* A floor trace is only honest for SILENCE -- the tap gates below -70 dBFS, so the floor
         * is where a quiet programme genuinely sits. Drawing one for NOTAP would assert that the
         * programme is quiet when the room is loud, which is the fault this whole state exists to
         * stop telling. */
        if (k == SIG_SILENT || k == SIG_STALE) {
            float yy = y + h - 2;
            float flat[4] = { x, yy, x + w, yy };
            gfx_polyline(flat, 2, 2.0f, alpha(C_ACCENT, k == SIG_SILENT ? 0.45f : 0.15f));
        }
        gfx_text_mid(k == SIG_NOTAP ? B20 : F16, x + w / 2, y + h / 2 - 8, sig_label(k),
                     k == SIG_NOTAP ? C_WARNING : alpha(C_MUTED, k == SIG_SILENT ? 0.7f : 1.0f));
        if (k == SIG_NOTAP)
            gfx_text_mid(F13, x + w / 2, y + h / 2 + 14,
                         "the engine is playing; the tap hears nothing", C_MUTED);
        return;
    }
    /* Each band's x depends only on the GRID and the panel's geometry, and neither changes
     * between frames -- the grid arrives once per connection and is then constant. So the
     * remaining log10() calls are cached and the inner loop is the y axis and nothing else. */
    static float xc[FEED_BANDS];
    static int xc_valid = 0;
    static float xc_x, xc_w, xc_f0;
    if (!xc_valid || xc_x != x || xc_w != w || xc_f0 != s->grid[0]) {
        for (int i = 0; i < FEED_BANDS; i++) {
            double hz = s->grid[i];
            xc[i] = (hz < 20.0 || hz > 20000.0) ? -1.0f : fx(hz, x, w);
        }
        xc_x = x; xc_w = w; xc_f0 = s->grid[0]; xc_valid = 1;
    }
    static float pts[FEED_BANDS * 2];
    int n = 0;
    const float span = S.yhi - S.ylo, lo = S.ylo;
    for (int i = 0; i < FEED_BANDS; i++) {
        if (xc[i] < 0.0f) continue;
        pts[2 * n] = xc[i];
        pts[2 * n + 1] = y + h * (1.0f - (clampf(s->db[i], lo, S.yhi) - lo) / span);
        n++;
    }
    gfx_polyline(pts, n, 2.0f, C_ACCENT);
}

/* ---------------------------------------------------------------- the waterfall
 *
 * **A trace is a finished picture. It is drawn once and then only slides backwards.**
 *
 * The first version rebuilt all 32 traces every frame: 6144 stroked segments, 36894 vertices, a
 * measured 437 us -- half of the whole frame -- to redraw pictures that had not changed. Each
 * trace now goes into a retained mesh at birth, in plain screen coordinates at age zero, and the
 * recession is three uniforms: a scale toward the centre of the log axis, a lift, and an alpha.
 * Per frame the panel is 31 draw calls and no vertex work at all.
 *
 * **The trap this design has to avoid**, and it is the reason for `frac`. Baked geometry only
 * changes when a trace is reborn, every `WF_STEP` rows -- about three times a second. If the
 * TRANSFORM also stepped at that rate the whole stack would jerk backwards three times a second,
 * which is the "nervous" fault the GL_LINES experiment was reverted for, wearing a different
 * costume. So the geometry advances discretely and the age advances CONTINUOUSLY: each trace's
 * age carries the fraction of the way to the next birth, so it slides smoothly and only its shape
 * refreshes periodically.
 *
 * The live trace at the front is NOT baked -- it is the current spectrum, it changes every frame
 * by definition, and it keeps its heavier stroke because that emphasis is what says which one is
 * now. One trace's worth of vertices a frame instead of thirty-two. */
#define WF_STEP 80                      /* history rows between births: 80/240 s, about 3 Hz */
#define WF_VERTS_PER_TRACE (AND_WF_BANDS * ((AND_WF_GRID_N / AND_WF_BANDS) + 1) * 6)

static gfx_mesh *WF_MESH;
static int wf_ring_head, wf_baked;
static int wf_since;                    /* history rows since the last birth */
static int wf_row[32];                  /* the history row each slot was baked from */
static float wf_geo_x, wf_geo_y, wf_geo_w, wf_geo_h, wf_geo_lo, wf_geo_hi;

/* Stage one trace's geometry from a history row, at age zero: no compression, no lift. */
static void wf_bake(const float *r, float x, float y, float w, float h)
{
    const float lift = h * (float)AND_WF_LIFT_FRAC;
    const float span = S.yhi - S.ylo, lo = S.ylo;
    const int per = AND_WF_GRID_N / AND_WF_BANDS;
    gfx_mesh_reset(WF_MESH);
    for (int b = 0; b < AND_WF_BANDS; b++) {
        int i0 = b * per, i1 = (b + 1) * per + 1;
        if (i1 > AND_WF_GRID_N) i1 = AND_WF_GRID_N;
        if (i1 - i0 < 2) continue;
        double sum = 0;
        for (int i = i0; i < i1; i++) sum += r[i];
        /* Colour follows the band's LEVEL, so a loud bass note reads red at the bottom while a
         * quiet top octave stays blue. Alpha is left at 1 here: the per-trace fade is a uniform. */
        gfx_rgba c = wf_color((sum / (i1 - i0) - lo) / span);
        static float pts[AND_WF_GRID_N * 2];
        int n = 0;
        for (int i = i0; i < i1; i++) {
            pts[2 * n] = x + (float)i / (float)(AND_WF_GRID_N - 1) * w;
            pts[2 * n + 1] = y + (h - lift) * (1.0f - (clampf(r[i], lo, S.yhi) - lo) / span);
            n++;
        }
        gfx_mesh_polyline(WF_MESH, pts, n, 1.3f, c);
    }
}

/* Baked geometry is in SCREEN coordinates, so it is only valid for the rectangle and the dB range
 * it was baked against. Switching LAB -> SPOTLIGHT changes both, and the naive answer -- throw the
 * stack away and refill over ten seconds -- would show an empty panel every time somebody promoted
 * it. The history rows are still there, so every trace is simply baked again at the new size. */
static void wf_regeometry(float x, float y, float w, float h)
{
    if (wf_geo_x == x && wf_geo_y == y && wf_geo_w == w && wf_geo_h == h &&
        wf_geo_lo == S.ylo && wf_geo_hi == S.yhi)
        return;
    wf_geo_x = x; wf_geo_y = y; wf_geo_w = w; wf_geo_h = h;
    wf_geo_lo = S.ylo; wf_geo_hi = S.yhi;
    for (int k = 0; k < wf_baked; k++) {
        int slot = (wf_ring_head - 1 - k + 64) % 32;
        wf_bake(&S.hist[(size_t)wf_row[slot] * AND_WF_GRID_N], x, y, w, h);
        gfx_mesh_upload(WF_MESH, slot);
    }
}

/* Called from push_history when the history has advanced far enough for a new trace.
 *
 * It bakes ONE trace, at the size the stack is already baked at. It used to bake at LAB's
 * rectangle and call `wf_regeometry` to get there, which in any other mode re-baked all 32 slots
 * to LAB size -- after which the panel re-baked them all back. SPOTLIGHT paid 64 bakes per birth,
 * three births a second. A size change is the panel's to notice, once; a birth only adds. */
static void wf_birth(void)
{
    if (!WF_MESH) {
        WF_MESH = gfx_mesh_create(32, WF_VERTS_PER_TRACE);
        if (!WF_MESH) return;
    }
    if (wf_geo_w <= 0.0f) {                     /* nothing drawn yet: LAB's is as good as any */
        wf_geo_x = 652.0f; wf_geo_y = 96.0f; wf_geo_w = 604.0f; wf_geo_h = 262.0f;
        wf_geo_lo = S.ylo; wf_geo_hi = S.yhi;
    }
    int row = (S.hist_head - 1 + AND_WF_FRAMES) % AND_WF_FRAMES;
    wf_bake(&S.hist[(size_t)row * AND_WF_GRID_N], wf_geo_x, wf_geo_y, wf_geo_w, wf_geo_h);
    gfx_mesh_upload(WF_MESH, wf_ring_head);
    wf_row[wf_ring_head] = row;
    wf_ring_head = (wf_ring_head + 1) % 32;
    if (wf_baked < 32) wf_baked++;
}

static void panel_waterfall(const feed_snapshot *s, float x, float y, float w, float h)
{
    gfx_rect(x, y, w, h, C_PLOT);
    gfx_rrect_line(x, y, w, h, 0, 1.0f, C_BORDER);
    if (!WF_MESH) return;
    wf_regeometry(x, y, w, h);          /* LAB and SPOTLIGHT are different rectangles */
    const float lift = h * (float)AND_WF_LIFT_FRAC;
    const float xc = x + w * 0.5f;
    const float frac = (float)wf_since / (float)WF_STEP;
    const int NTR = 32;

    /* Newest baked first is wrong: the stack has to be painted back to front so a nearer trace
     * covers the one behind it. k counts backwards from the oldest. */
    for (int k = wf_baked - 1; k >= 0; k--) {
        float age = ((float)k + frac) / (float)(NTR - 1);
        if (age > 1.0f) continue;                       /* off the back of the stack */
        int slot = (wf_ring_head - 1 - k + 64) % 32;
        float kx = 1.0f - (float)AND_WF_PERSPECTIVE * age;
        float yoff = lift * (1.0f - age);
        float a = 0.92f * powf(1.0f - age, 1.6f) + 0.05f;
        gfx_mesh_draw(WF_MESH, slot, kx, xc, yoff, (gfx_rgba){ 1, 1, 1, a });
    }

    /* The live trace, drawn fresh: it is the current spectrum and it moves every frame. */
    if (!s->have_spectrum || S.hist_fill < 1) return;
    const float span = S.yhi - S.ylo, lo = S.ylo;
    const int per = AND_WF_GRID_N / AND_WF_BANDS;
    int row = (S.hist_head - 1 + AND_WF_FRAMES) % AND_WF_FRAMES;
    const float *r = &S.hist[(size_t)row * AND_WF_GRID_N];
    for (int b = 0; b < AND_WF_BANDS; b++) {
        int i0 = b * per, i1 = (b + 1) * per + 1;
        if (i1 > AND_WF_GRID_N) i1 = AND_WF_GRID_N;
        if (i1 - i0 < 2) continue;
        double sum = 0;
        for (int i = i0; i < i1; i++) sum += r[i];
        gfx_rgba c = wf_color((sum / (i1 - i0) - lo) / span);
        c.a = 0.97f;
        static float pts[AND_WF_GRID_N * 2];
        int n = 0;
        for (int i = i0; i < i1; i++) {
            pts[2 * n] = x + (float)i / (float)(AND_WF_GRID_N - 1) * w;
            pts[2 * n + 1] = y + (h - lift) * (1.0f - (clampf(r[i], lo, S.yhi) - lo) / span)
                             + lift;
            n++;
        }
        gfx_polyline(pts, n, 2.6f, c);
    }
}

static void panel_spectrogram(float x, float y, float w, float h)
{
    /* The texture is a ring: rows are written at the head and the quad samples a window ending at
     * the head, with a fractional offset from the clock. GL_REPEAT does the wrap, LINEAR does the
     * subpixel, and the scroll rate is therefore AND_PX_PER_S exactly whatever the frame rate. */
    /* NEWEST AT THE TOP, scrolling down -- which is what the desktop draws ("row 0 = newest, at
     * the top", gui_feat_playback._spectrogram) and what the "now <- N s" caption describes. The
     * first version sampled v0 (the oldest row) at the top edge, so the panel scrolled UP while the
     * laptop scrolled down: two views of the same audio moving in opposite directions, the drift
     * display_constants exists to stop. v1 is the newest row, so it goes to the top edge. */
    float v1 = ((float)S.spg_head + (float)S.spg_frac) / 1024.0f;
    float v0 = v1 - h / 1024.0f;
    gfx_blit_tex(S.spg_tex, x, y, w, h, 0.0f, v1, 1.0f, v0);
    gfx_rrect_line(x, y, w, h, 0, 1.0f, C_BORDER);
}

static void panel_gonio(const feed_snapshot *s, float x, float y, float w, float h)
{
    gfx_rect(x, y, w, h, C_PLOT);
    gfx_rrect_line(x, y, w, h, 0, 1.0f, C_BORDER);
    float cx = x + w / 2, cy = y + h / 2, rad = fminf(w, h) / 2 - 14;
    /* Circular studio graticule + Mid/Side crosshairs + 45-degree L / R diagonal axes. */
    const float TWO_PI = 6.2831853f;
    gfx_arc(cx, cy, rad, 0.0f, TWO_PI, 1.0f, C_BORDER_SOFT);
    gfx_arc(cx, cy, rad * 0.5f, 0.0f, TWO_PI, 1.0f, alpha(C_BORDER_SOFT, 0.65f));
    gfx_line(cx, cy - rad, cx, cy + rad, 1.0f, C_ZERO);
    gfx_line(cx - rad, cy, cx + rad, cy, 1.0f, C_ZERO);
    float diag = rad * 0.70710678f;
    gfx_line(cx - diag, cy - diag, cx + diag, cy + diag, 1.0f, alpha(C_ZERO, 0.65f));
    gfx_line(cx + diag, cy - diag, cx - diag, cy + diag, 1.0f, alpha(C_ZERO, 0.65f));
    gfx_text_mid(F13, cx - diag - 10, cy - diag - 2, "L", C_MUTED);
    gfx_text_mid(F13, cx + diag + 10, cy - diag - 2, "R", C_MUTED);

    sigstate k = signal_state(s);
    if (!s->have_stereo || k != SIG_LIVE) {
        S.gon_trail_n = 0;
        /* Silence in a vectorscope is a POINT at the origin, not an empty box. It is the honest
         * figure and it keeps the panel distinguishable from a frozen one. */
        if (k == SIG_SILENT) gfx_circle(cx, cy, 3.0f, alpha(C_CORR, 0.6f));
        else gfx_text_mid(k == SIG_NOTAP ? B20 : F16, cx, cy - 10, sig_label(k),
                          k == SIG_NOTAP ? C_WARNING : C_MUTED);
        return;
    }
    static float pts[FEED_GON * 2];
    float peak = 1e-4f;
    for (int i = 0; i < FEED_GON; i++) {
        float m = (s->l[i] + s->r[i]) * 0.70710678f;
        float sd = (s->r[i] - s->l[i]) * 0.70710678f;
        float r = hypotf(sd, m);
        if (r > peak) peak = r;
    }
    /* Quantised, and expand-ONCE-then-release. A decaying peak hold was the desktop's earlier
     * attempt and still tracked the music, because peaks arrive every few frames and anything
     * that follows them at all keeps breathing. So: expand at once, and come back down only in
     * whole octaves, and only after the programme has stayed two octaves inside the axis for
     * AND_GON_RELEASE_S. */
    while (peak > S.gon_lim) S.gon_lim *= 2.0f;
    double tnow = now_s();
    if (peak * 4.0f < S.gon_lim && S.gon_lim > (float)AND_GON_INIT) {
        if (S.gon_quiet_since == 0.0) S.gon_quiet_since = tnow;
        else if (tnow - S.gon_quiet_since > AND_GON_RELEASE_S) {
            S.gon_lim *= 0.5f;
            if (S.gon_lim < (float)AND_GON_INIT) S.gon_lim = (float)AND_GON_INIT;
            S.gon_quiet_since = tnow;
        }
    } else {
        S.gon_quiet_since = 0.0;
    }
    float lim = fminf(S.gon_lim, (float)AND_GON_MAX);

    /* Normalise with perceptual radial compression (r_disp = (r/lim)^gamma) preserving exact
     * phase angle: mono stays vertical (M), pure Left sits on -45 deg (L), pure Right on +45 deg
     * (R), and quiet stereo ambience fills the circle instead of collapsing to a center speck. */
    float norm[FEED_GON * 2];
    const float gamma = (float)AND_GON_GAMMA;
    for (int i = 0; i < FEED_GON; i++) {
        float m = (s->l[i] + s->r[i]) * 0.70710678f;
        float sd = (s->r[i] - s->l[i]) * 0.70710678f;
        float r = hypotf(sd, m);
        if (r > 1e-6f) {
            float rn = fminf(r / lim, 1.0f);
            float rd = powf(rn, gamma);
            norm[2 * i] = (sd / r) * rd;
            norm[2 * i + 1] = -(m / r) * rd;
        } else {
            norm[2 * i] = 0.0f;
            norm[2 * i + 1] = 0.0f;
        }
    }

    /* Advance phosphor persistence ring at ~30 Hz (matching live stream rate). */
    if (S.gon_trail_n == 0 || tnow >= S.gon_trail_next) {
        memcpy(S.gon_trail[S.gon_trail_head], norm, sizeof(norm));
        S.gon_trail_head = (S.gon_trail_head + 1) % AND_GON_TRAILS;
        if (S.gon_trail_n < AND_GON_TRAILS) S.gon_trail_n++;
        S.gon_trail_next = tnow + 0.033;
    }

    /* Draw oldest -> newest trails with smooth phosphor decay. */
    int n = S.gon_trail_n;
    int oldest = (S.gon_trail_head - n + AND_GON_TRAILS) % AND_GON_TRAILS;
    for (int t = 0; t < n; t++) {
        int slot = (oldest + t) % AND_GON_TRAILS;
        float age = (n > 1) ? (float)t / (float)(n - 1) : 1.0f; /* 0 = oldest, 1 = newest */
        const float *src = S.gon_trail[slot];
        for (int i = 0; i < FEED_GON; i++) {
            pts[2 * i] = cx + src[2 * i] * rad;
            pts[2 * i + 1] = cy + src[2 * i + 1] * rad;
        }
        float a = 0.08f + 0.68f * age * age;
        float lw = 1.0f + 0.45f * age;
        gfx_polyline(pts, FEED_GON, lw, alpha(age > 0.7f ? C_CORR : C_ACCENT, a));
    }
}

static double correlation(const feed_snapshot *s)
{
    if (!s->have_stereo) return 0.0;
    double ml = 0, mr = 0;
    for (int i = 0; i < FEED_GON; i++) { ml += s->l[i]; mr += s->r[i]; }
    ml /= FEED_GON; mr /= FEED_GON;
    double num = 0, dl = 0, dr = 0;
    for (int i = 0; i < FEED_GON; i++) {
        double a = s->l[i] - ml, b = s->r[i] - mr;
        num += a * b; dl += a * a; dr += b * b;
    }
    return (dl > 1e-12 && dr > 1e-12) ? num / sqrt(dl * dr) : 0.0;
}

static void bar_meter(float x, float y, float w, float h, float frac, const char *label)
{
    gfx_text(F13, x, y - 7, label, C_MUTED);
    gfx_rrect(x, y, w, h, 3, C_PANEL2);
    gfx_rrect_line(x, y, w, h, 3, 1.0f, C_BORDER);
    const int segs = 44;
    float gap = 2.0f, sw = (w - 4 - gap * (segs - 1)) / segs;
    int lit = (int)(segs * clampf(frac, 0, 1));
    for (int i = 0; i < segs; i++) {
        float t = (float)i / (segs - 1.0f);
        gfx_rgba c = t < 0.74f ? C_ACCENT_LO : t < 0.90f ? C_WARNING : C_DANGER;
        gfx_rect(x + 2 + i * (sw + gap), y + 2, sw, h - 4, alpha(c, i < lit ? 1.0f : 0.13f));
    }
}

/* ================================================================= the modes */

/* Cut `buf` until it fits `maxw` with "..." on the end. It needs 4 bytes to spare. */
static void ellipsize(gfx_font *f, char *buf, float maxw)
{
    size_t m = strlen(buf);
    while (m > 0 && gfx_text_w(f, buf) + gfx_text_w(f, "...") > maxw) buf[--m] = 0;
    strcat(buf, "...");
}

/* Word-wrap into at most `maxlines` lines of `maxw`, breaking at spaces. Returns the y after the
 * last line drawn. Out of lines, it ends on "..." rather than cutting a word in half -- the
 * arbiter's `why` runs to a hundred characters and is worth reading whole where there is room. */
static float text_wrapped(gfx_font *f, float x, float y, float maxw, float lh, int maxlines,
                          const char *str, gfx_rgba c)
{
    const char *p = str;
    char one[2] = { 0, 0 };
    for (int line = 0; p && *p && line < maxlines; line++) {
        while (*p == ' ') p++;
        float w = 0.0f;
        int n = 0, brk = -1;
        while (p[n]) {
            one[0] = p[n];
            float cw = gfx_text_w(f, one);
            if (w + cw > maxw) break;
            w += cw;
            if (p[n] == ' ') brk = n;
            n++;
        }
        int take = (p[n] && brk > 0) ? brk : n;
        if (take <= 0) take = 1;
        char buf[256];
        int m = take < (int)sizeof buf - 4 ? take : (int)sizeof buf - 4;
        memcpy(buf, p, (size_t)m);
        buf[m] = 0;
        if (line == maxlines - 1 && p[take]) {
            ellipsize(f, buf, maxw);
        }
        gfx_text(f, x, y, buf, c);
        y += lh;
        p += take;
    }
    return y;
}

/* The largest face that fits: a long profile name shrinks instead of running off the column. */
static gfx_font *font_fit(gfx_font **fonts, int n, const char *str, float maxw)
{
    for (int i = 0; i < n; i++)
        if (fonts[i] && gfx_text_w(fonts[i], str) <= maxw) return fonts[i];
    return fonts[n - 1];
}

static void mode_bridge(const feed_snapshot *s)
{
    const float MW = 604, MH = 453, MY = 74;
    gfx_text(F16, 24, 52, "INPUT   from apps", C_MUTED);
    gfx_text_right(F16, 1256, 52, "OUTPUT   to speakers", C_MUTED);
    draw_vu(24, MY, MW, MH, S.vu_in, S.vu_in > (float)AND_VU_RED_FROM);
    draw_vu(652, MY, MW, MH, S.vu_out, S.vu_out > (float)AND_VU_RED_FROM);
    gfx_line(24, MY + MH + 42, 1256, MY + MH + 42, 1.0f, C_BORDER_SOFT);

    /* Three columns, and each text stays in its own: 24..464 the source, 480..800 the profile, the
     * volume on the right. `why` is a sentence of up to 200 characters. On one line it ran 1000 px
     * and was printed straight under the middle column. */
    const float COL_L = 440, CW = 320;
    gfx_font *big[] = { B34, B26, B20 }, *mid[] = { B34, B26, B20, B16 };
    char buf[256];
    snprintf(buf, sizeof buf, "%s", s->source[0] ? s->source : "not playing");
    gfx_font *f = font_fit(big, 3, buf, COL_L);
    if (gfx_text_w(f, buf) > COL_L) ellipsize(f, buf, COL_L);
    gfx_text(f, 24, MY + MH + 100, buf, C_TEXT);
    text_wrapped(F16, 24, MY + MH + 130, COL_L, 20, 3, s->why, C_MUTED);
    snprintf(buf, sizeof buf, "%s", s->profile[0] ? s->profile : "-");
    f = font_fit(mid, 4, buf, CW);
    if (gfx_text_w(f, buf) > CW) ellipsize(f, buf, CW);
    gfx_text_mid(f, 640, MY + MH + 100, buf, C_ACCENT);
    /* The profile is not the layout. Measured on the appliance: profile "7.1", routing "6.1",
     * programme actually driving "2.1" -- three different true facts, and showing only the first
     * had the panel reading "7.1" at somebody watching a 2.1 come out of the speakers. The one a
     * listener can act on is what is being DRIVEN, so it goes beside it. */
    if (s->playing_layout[0] && s->full_layout[0] &&
        strcmp(s->playing_layout, s->full_layout) != 0)
        snprintf(buf, sizeof buf, "%s  -  driving %s of %s",
                 s->run_mode[0] ? s->run_mode : "stopped", s->playing_layout, s->full_layout);
    else
        snprintf(buf, sizeof buf, "%s  -  %s", s->run_mode[0] ? s->run_mode : "stopped",
                 s->playing_layout[0] ? s->playing_layout : "-");
    gfx_text_mid(F20, 640, MY + MH + 136, buf, s->narrowed ? C_WARNING : C_MUTED);
    snprintf(buf, sizeof buf, "%.1f dB", s->volume_db);
    gfx_text_right(B34, 1256, MY + MH + 100, buf, C_TEXT);
    gfx_text_right(F20, 1256, MY + MH + 136, "master", C_MUTED);
}

/* Where a frame's time goes, per panel, accumulated on the loop and divided on the tick.
 *
 * "The graphs are expensive" is not a finding, it is a prompt to guess. `_LIVE_COST` splits the
 * Python telemetry frame into three numbers for the same reason: a total tells you there is a
 * cost, and only a breakdown tells you whose. Five clock_gettime calls a frame through the vDSO
 * is a rounding error against the 1.6 ms being measured. */
enum { P_SPEC, P_WF, P_SPG, P_GON, P_CHROME, P_STAGE, P_HAZE, P_ROOM, P_N };
static const char *PNAME[P_N] = { "spec", "wf", "spg", "gon", "chrome", "stage", "haze", "room" };
static double PCOST[P_N];
static unsigned long PVERT[P_N];

#define TIMED(part, expr) do { \
    double _t = now_s(); unsigned long _v = gfx_pushed(); \
    expr; \
    PCOST[part] += now_s() - _t; PVERT[part] += gfx_pushed() - _v; \
} while (0)

static void cell_title(float x, float y, float w, const char *t, const char *sub)
{
    gfx_text(B16, x, y - 10, t, C_TEXT);
    if (sub) gfx_text_right(F13, x + w, y - 10, sub, C_MUTED);
}

static void mode_lab(const feed_snapshot *s)
{
    char buf[512];    /* source + profile + level, each independently long */
    TIMED(P_CHROME, bar_meter(24, 34, 604, 26, S.vu_in, "INPUT");
                    bar_meter(652, 34, 604, 26, S.vu_out, "OUTPUT"));
    const float PW = 604, PH = 262;
    sigstate k = signal_state(s);
    cell_title(24, 96, PW, "LIVE SPECTRUM",
               k == SIG_LIVE ? "programme, uncorrected" : sig_label(k));
    TIMED(P_SPEC, panel_spectrum(s, 24, 96, PW, PH));
    snprintf(buf, sizeof buf, "%.1f s of history", S.hist_fill / AND_ROWS_PER_S);
    cell_title(652, 96, PW, "WATERFALL", buf);
    TIMED(P_WF, panel_waterfall(s, 652, 96, PW, PH));
    snprintf(buf, sizeof buf, "now  <-  %.1f s", PH / AND_PX_PER_S);
    cell_title(24, 404, PW, "SPECTROGRAM", buf);
    TIMED(P_SPG, panel_spectrogram(24, 404, PW, PH));
    double c = correlation(s);
    if (k != SIG_LIVE || !s->have_stereo) snprintf(buf, sizeof buf, "%s", sig_label(k));
    else snprintf(buf, sizeof buf, "correlation %+.2f   %s", c,
                  c < AND_GON_POLARITY ? "CHECK POLARITY" :
                  c < AND_GON_WIDE ? "wide" : c > AND_GON_MONO ? "mono" : "");
    cell_title(652, 404, PW, "GONIOMETER", buf);
    TIMED(P_GON, panel_gonio(s, 652, 404, PW, PH));
    snprintf(buf, sizeof buf, "%s   %s   %.1f dB",
             s->source[0] ? s->source : "not playing", s->profile, s->volume_db);
    gfx_text(F13, 24, 706, buf, C_MUTED);
    gfx_text_right(F13, 1256, 706, "LAB", C_ACCENT);
}

static void mode_spotlight(const feed_snapshot *s)
{
    char buf[128];
    static const char *NM[4] = { "LIVE SPECTRUM", "WATERFALL", "SPECTROGRAM", "GONIOMETER" };
    gfx_text(B16, 24, 34, NM[S.panel & 3], C_TEXT);
    snprintf(buf, sizeof buf, "now  <-  %.1f s", 620.0 / AND_PX_PER_S);
    gfx_text_right(F16, 1256, 34, S.panel == 2 ? buf : (s->source[0] ? s->source : "not playing"),
                   C_MUTED);
    switch (S.panel & 3) {
    case 0: panel_spectrum(s, 0, 52, LW, 620); break;
    case 1: panel_waterfall(s, 0, 52, LW, 620); break;
    case 2: panel_spectrogram(0, 52, LW, 620); break;
    default: panel_gonio(s, 0, 52, LW, 620); break;
    }
    gfx_text(F13, 24, 700, "20 Hz", C_MUTED);
    gfx_text_mid(F13, 640, 700, "1 kHz", C_MUTED);
    gfx_text_right(F13, 1256, 700, "20 kHz", C_MUTED);
}

/* The single line a fault gets, or NULL. ONE owner, shared by NOW PLAYING and COMPACT: the full
 * diagnostic picture lives in /agent/engine and prove-chain, and two screens deciding separately
 * which fault deserves the line is how they end up disagreeing about whether anything is wrong. */
static const char *fault_line(const feed_snapshot *s, char *buf, size_t n)
{
    if (s->problem[0]) return s->problem;
    if (s->clipped > 0) { snprintf(buf, n, "%ld clipped samples", s->clipped); return buf; }
    return NULL;
}

/* ---------------------------------------------------------------- COMPACT
 *
 * NOW PLAYING's facts in a column on the left, and the six instruments on the right: the two VU
 * meters above LAB's four panels. The view for somebody who wants everything and has the screen
 * close enough to read it.
 *
 * THE GEOMETRY HAS ONE OWNER: `compact_cell`. The drawing and the tap handler both ask it, so a
 * finger on the spectrogram can never promote the goniometer because two copies of the grid drifted.
 * Two columns by three rows, 416 x 190 plot area each: wide enough that a VU dial keeps the
 * proportions of the desktop's (1.7:1, radius about 103 px -- the Mac's own size) and the spectra
 * keep a usable frequency axis. A three-by-two grid was the alternative and makes every cell tall
 * and narrow, which is the wrong shape for all six. */
#define CPT_LX 24.0f
#define CPT_LW 360.0f

static void compact_cell(int row, int col, float *x, float *y, float *w, float *h)
{
    *w = 416.0f;
    *h = 190.0f;
    *x = 408.0f + (float)col * (416.0f + 16.0f);
    *y = 24.0f + (float)row * 229.0f + 24.0f;        /* 24 above each plot for its title */
}

/* Which LAB panel (0 spectrum, 1 waterfall, 2 spectrogram, 3 goniometer) is under the finger, or
 * -1. The meters' row is not promotable: SPOTLIGHT has no VU view. */
static int compact_panel_at(float lx, float ly)
{
    for (int row = 1; row <= 2; row++)
        for (int col = 0; col <= 1; col++) {
            float x, y, w, h;
            compact_cell(row, col, &x, &y, &w, &h);
            if (lx >= x && lx <= x + w && ly >= y - 24.0f && ly <= y + h)
                return (row - 1) * 2 + col;
        }
    return -1;
}

static void mode_compact(const feed_snapshot *s)
{
    char buf[256], fbuf[96];
    const float lx = CPT_LX, lw = CPT_LW;

    /* --- left: what is playing, and through what --- */
    gfx_text(F13, lx, 38, "PLAYING", C_MUTED);
    gfx_font *big[] = { B52, B34, B26 };
    const char *src = s->source[0] ? s->source : "nothing";
    gfx_text(font_fit(big, 3, src, lw), lx, 92, src, C_TEXT);
    float y = text_wrapped(F13, lx, 118, lw, 17, 3, s->why, C_MUTED);
    float dy = y + 8 > 190 ? y + 8 : 190;
    gfx_line(lx, dy, lx + lw, dy, 1.0f, C_BORDER_SOFT);

    gfx_font *val[] = { B34, B26, B20 };
    float ry = dy + 30;
    gfx_text(F13, lx, ry, "PROFILE", C_MUTED);
    const char *prof = s->profile[0] ? s->profile : "-";
    gfx_text(font_fit(val, 3, prof, lw), lx, ry + 36, prof, C_ACCENT);
    gfx_text(F16, lx, ry + 60, s->run_mode[0] ? s->run_mode : "stopped", C_MUTED);

    ry += 100;
    gfx_text(F13, lx, ry, "PROGRAMME", C_MUTED);
    gfx_text(B34, lx, ry + 36, s->playing_layout[0] ? s->playing_layout : "-", C_TEXT);
    snprintf(buf, sizeof buf, "through a %s routing", s->full_layout[0] ? s->full_layout : "-");
    gfx_text(F16, lx, ry + 60, buf, s->narrowed ? C_WARNING : C_MUTED);

    ry += 100;
    gfx_text(F13, lx, ry, "VOLUME", C_MUTED);
    snprintf(buf, sizeof buf, "%.1f dB", s->volume_db);
    gfx_text(B34, lx, ry + 36, buf, C_TEXT);
    gfx_text(F16, lx, ry + 60, "master", C_MUTED);

    const char *fault = fault_line(s, fbuf, sizeof fbuf);
    if (fault) {
        float fy = ry + 90;
        gfx_rect(lx, fy, lw, 74, alpha(C_DANGER, 0.12f));
        gfx_rrect_line(lx, fy, lw, 74, 4, 1.0f, alpha(C_DANGER, 0.55f));
        gfx_rect(lx, fy, 5, 74, C_DANGER);
        text_wrapped(B16, lx + 16, fy + 26, lw - 28, 20, 3, fault, C_DANGER);
    }
    gfx_text(F13, lx, 706, "COMPACT", C_ACCENT);

    /* --- right: the six instruments --- */
    float x, cy, w, h;
    compact_cell(0, 0, &x, &cy, &w, &h);
    cell_title(x, cy, w, "INPUT", "from apps");
    TIMED(P_CHROME, draw_vu(x, cy, w, h, S.vu_in, S.vu_in > (float)AND_VU_RED_FROM));
    compact_cell(0, 1, &x, &cy, &w, &h);
    cell_title(x, cy, w, "OUTPUT", "to speakers");
    TIMED(P_CHROME, draw_vu(x, cy, w, h, S.vu_out, S.vu_out > (float)AND_VU_RED_FROM));

    sigstate k = signal_state(s);
    compact_cell(1, 0, &x, &cy, &w, &h);
    cell_title(x, cy, w, "LIVE SPECTRUM", k == SIG_LIVE ? "uncorrected" : sig_label(k));
    TIMED(P_SPEC, panel_spectrum(s, x, cy, w, h));

    compact_cell(1, 1, &x, &cy, &w, &h);
    snprintf(buf, sizeof buf, "%.1f s of history", S.hist_fill / AND_ROWS_PER_S);
    cell_title(x, cy, w, "WATERFALL", buf);
    TIMED(P_WF, panel_waterfall(s, x, cy, w, h));

    compact_cell(2, 0, &x, &cy, &w, &h);
    snprintf(buf, sizeof buf, "now  <-  %.1f s", h / AND_PX_PER_S);
    cell_title(x, cy, w, "SPECTROGRAM", buf);
    TIMED(P_SPG, panel_spectrogram(x, cy, w, h));

    compact_cell(2, 1, &x, &cy, &w, &h);
    double c = correlation(s);
    if (k != SIG_LIVE || !s->have_stereo) snprintf(buf, sizeof buf, "%s", sig_label(k));
    else snprintf(buf, sizeof buf, "correlation %+.2f  %s", c,
                  c < AND_GON_POLARITY ? "CHECK POLARITY" :
                  c < AND_GON_WIDE ? "wide" : c > AND_GON_MONO ? "mono" : "");
    cell_title(x, cy, w, "GONIOMETER", buf);
    TIMED(P_GON, panel_gonio(s, x, cy, w, h));
}


/* ============================================================== STAGE: the room from above
 *
 * Every speaker of the routing at its place around the listener, lit by its own output level; a
 * faint polygon joining those levels along each speaker's axis (the RTW surround analyser's
 * picture); and a dot for where the mains' energy points, with a short trail. Speakers the
 * programme is not driving are outlines, so "driving 2.1 of 6.1" is visible in the room itself.
 *
 * What it knows comes from the service and nothing is re-derived here: the names, angles, sub
 * flags and which speakers are driven arrive as the live stream's "o" descriptor, the levels as
 * "or"/"op" by LOGICAL output. See remote_telemetry.stage_layout.
 *
 * Only the dot is smoothed. The owner found the first mockup's dot "very nervous" -- its direction
 * was recomputed from the meters' fast levels every frame -- and picked 300 ms from a slider. The
 * meters and the rings stay fast, because a speaker that lights late looks broken. */

#define ST_CX 410.0f
#define ST_CY 380.0f
#define ST_R 250.0f

static float st_frac(float db) { return db != db ? 0.0f : fmaxf(0.0f, fminf(1.0f, (db + 60.0f) / 60.0f)); }

static gfx_rgba st_col(float db)
{
    return db > -6.0f ? C_DANGER : db > -12.0f ? C_WARNING : C_ACCENT;
}

static void st_pos(float deg, float r, float *x, float *y)
{
    float q = deg * 3.14159265f / 180.0f;
    *x = ST_CX + sinf(q) * r;
    *y = ST_CY - cosf(q) * r;
}

static void stage_update(const feed_snapshot *s, double dt)
{
    int n = s->n_out < FEED_OUTS ? s->n_out : FEED_OUTS;
    float k = 1.0f - expf(-(float)dt / (float)AND_STAGE_TAU_S);
    float ex = 0, ey = 0, e_sum = 0;
    for (int i = 0; i < n; i++) {
        float rms = s->have_outs ? s->out_rms[i] : NAN;
        float pk = s->have_outs ? s->out_peak[i] : NAN;
        bool placed = s->out_on[i] && !s->out_sub[i] && s->out_ang[i] == s->out_ang[i];
        /* ITU-R BS.1770's weight, from the service: surrounds count 1.41, the fronts 1.0. */
        float e = (placed && rms == rms) ? s->out_w[i] * powf(10.0f, rms / 10.0f) : 0.0f;
        S.st_en[i] += (e - S.st_en[i]) * k;
        if (placed) {
            float q = s->out_ang[i] * 3.14159265f / 180.0f;
            ex += S.st_en[i] * sinf(q);
            ey += S.st_en[i] * cosf(q);
            e_sum += S.st_en[i];
        }
        /* Peak hold falls at 20 dB/s. A transient -- 3 dB over the last frame's peak, and loud
         * enough to be one -- throws a ring. */
        if (pk == pk) {
            if (pk > S.st_prev[i] + 3.0f && pk > -40.0f && s->out_on[i]) {
                for (int r = 0; r < 16; r++)
                    if (S.st_ring[r].a <= 0.0f) {
                        S.st_ring[r].i = i; S.st_ring[r].r = 0.0f; S.st_ring[r].a = st_frac(pk);
                        break;
                    }
            }
            S.st_pk[i] = fmaxf(pk, S.st_pk[i] - 20.0f * (float)dt);
            S.st_prev[i] = pk;
        } else {
            S.st_pk[i] = -120.0f;
            S.st_prev[i] = -120.0f;
        }
    }
    float tx = e_sum > 0 ? ex / e_sum : 0.0f, ty = e_sum > 0 ? ey / e_sum : 0.0f;
    S.st_focus = sqrtf(tx * tx + ty * ty);
    /* Exact analytical critically damped spring toward (tx, ty) -- unconditionally stable for any
     * dt > 0 (including 0.5-0.9 s dimmed frames, where symplectic Euler exploded to NaN). */
    if (!isfinite(S.st_x) || !isfinite(S.st_vx)) { S.st_x = tx; S.st_vx = 0.0f; }
    if (!isfinite(S.st_y) || !isfinite(S.st_vy)) { S.st_y = ty; S.st_vy = 0.0f; }
    float w = 2.2f / (float)AND_STAGE_TAU_S, h = (float)dt;
    float d = expf(-w * h);
    float ex0 = S.st_x - tx, ey0 = S.st_y - ty;
    float jx = S.st_vx + w * ex0, jy = S.st_vy + w * ey0;
    S.st_x = tx + d * (ex0 + jx * h);
    S.st_vx = d * (S.st_vx - w * jx * h);
    S.st_y = ty + d * (ey0 + jy * h);
    S.st_vy = d * (S.st_vy - w * jy * h);
    for (int r = 0; r < 16; r++)
        if (S.st_ring[r].a > 0.0f) {
            S.st_ring[r].r += 130.0f * (float)dt;
            if (S.st_ring[r].r > 70.0f) S.st_ring[r].a = 0.0f;
        }
    /* Dialogue against ambience, each side averaged in POWER over the same time constant as the
     * dot. NAN from the service means "not applicable" -- no centre in this programme -- and is
     * shown as that, never as a very negative number. */
    S.dlg_have_c = s->dlg_c == s->dlg_c;
    S.dlg_have_s = s->dlg_s == s->dlg_s;
    float ce = S.dlg_have_c ? powf(10.0f, s->dlg_c / 10.0f) : 0.0f;
    float se = S.dlg_have_s ? powf(10.0f, s->dlg_s / 10.0f) : 0.0f;
    S.dlg_ce += (ce - S.dlg_ce) * k;
    S.dlg_se += (se - S.dlg_se) * k;
}

static void stage_trail(double t)
{
    if (t < S.st_trail_next) return;
    S.st_trail_next = t + 1.0 / 15.0;            /* sampled by the clock: 3 s at any frame rate */
    S.st_trail[S.st_trail_head][0] = ST_CX + S.st_x * ST_R * 0.92f;
    S.st_trail[S.st_trail_head][1] = ST_CY - S.st_y * ST_R * 0.92f;
    S.st_trail_head = (S.st_trail_head + 1) % 45;
    if (S.st_trail_n < 45) S.st_trail_n++;
}

static void st_dashed_circle(float x, float y, float r, gfx_rgba c)
{
    for (int k = 0; k < 12; k++) {
        float a0 = (float)k * 0.5235988f;
        gfx_arc(x, y, r, a0, a0 + 0.30f, 2.0f, c);
    }
}

static void mode_stage(const feed_snapshot *s)
{
    char buf[96];
    int n = s->n_out < FEED_OUTS ? s->n_out : FEED_OUTS;

    gfx_rrect(24, 24, 772, 672, 14, C_PLOT);
    gfx_rrect_line(24, 24, 772, 672, 14, 1.5f, C_BORDER);
    st_dashed_circle(ST_CX, ST_CY, ST_R * 0.5f, alpha(C_ZERO, 0.8f));
    st_dashed_circle(ST_CX, ST_CY, ST_R, alpha(C_ZERO, 0.8f));
    gfx_text_mid(F13, ST_CX, 48, "SCREEN", C_MUTED);
    gfx_line(ST_CX - 150, 58, ST_CX + 150, 58, 3.0f, C_BORDER);

    if (n == 0) {
        gfx_text_mid(F20, ST_CX, ST_CY, "no speaker layout from the appliance", C_MUTED);
    } else {
        /* A phantom centre when no speaker sits dead ahead: the centre channel is folded into the
         * fronts, and this is where it should image. */
        bool centre = false;
        for (int i = 0; i < n; i++)
            if (!s->out_sub[i] && s->out_ang[i] == s->out_ang[i] && fabsf(s->out_ang[i]) < 1.0f)
                centre = true;
        if (!centre) {
            float px, py;
            st_pos(0.0f, ST_R, &px, &py);
            st_dashed_circle(px, py, 13, C_ZERO);
            gfx_text_mid(F13, px, py + 32, "phantom C", C_MUTED);
        }

        /* The level polygon, in angle order, across ACTIVE non-sub speakers only. Skipping
         * inactive speakers (e.g. a silent physical C during 2.0 stereo) prevents a zero-radius
         * vertex at 0 deg from pulling the front edge back to the origin into two sharp spikes. */
        float poly[2 * (FEED_OUTS + 2)];
        int idx[FEED_OUTS], m = 0;
        for (int i = 0; i < n; i++)
            if (s->out_on[i] && !s->out_sub[i] && s->out_ang[i] == s->out_ang[i]) idx[m++] = i;
        for (int a = 1; a < m; a++)
            for (int b = a; b > 0 && s->out_ang[idx[b]] < s->out_ang[idx[b - 1]]; b--) {
                int tmp = idx[b]; idx[b] = idx[b - 1]; idx[b - 1] = tmp;
            }
        if (m >= 2 && s->have_outs) {
            int k = 0;
            for (int j = 0; j < m; j++) {
                int i = idx[j];
                float r = ST_R * fmaxf(0.04f, st_frac(s->out_rms[i]));
                st_pos(s->out_ang[i], r, &poly[2 * k], &poly[2 * k + 1]);
                k++;
            }
            if (m == 2) {
                /* Two active speakers (e.g. 2.0 stereo): anchor at listener center for a clean triangle. */
                poly[2 * k] = ST_CX;
                poly[2 * k + 1] = ST_CY;
                k++;
            }
            poly[2 * k] = poly[0];
            poly[2 * k + 1] = poly[1];
            gfx_polyline(poly, k + 1, 2.0f, alpha(C_ACCENT, 0.35f));
        }

        for (int r = 0; r < 16; r++) {
            if (S.st_ring[r].a <= 0.0f) continue;
            int i = S.st_ring[r].i;
            if (i >= n || s->out_sub[i] || s->out_ang[i] != s->out_ang[i]) continue;
            float x, y;
            st_pos(s->out_ang[i], ST_R, &x, &y);
            gfx_arc(x, y, 24.0f + S.st_ring[r].r, 0.0f, 6.2831853f, 2.0f,
                    alpha(C_ACCENT, S.st_ring[r].a * (1.0f - S.st_ring[r].r / 70.0f) * 0.8f));
        }

        int subs = 0;
        for (int i = 0; i < n; i++) {
            float lv = s->have_outs ? s->out_rms[i] : NAN;
            float x, y;
            if (s->out_sub[i]) {
                x = ST_CX - 190.0f + (float)subs * 70.0f;
                y = ST_CY - 180.0f;
                subs++;
            } else if (s->out_ang[i] == s->out_ang[i]) {
                st_pos(s->out_ang[i], ST_R, &x, &y);
            } else {
                continue;                               /* no known place: listed, not drawn */
            }
            float rad = s->out_sub[i] ? 18.0f : 24.0f;
            if (s->out_on[i]) {
                float f = st_frac(lv);
                gfx_rgba c = st_col(lv);
                gfx_circle(x, y, rad + (s->out_sub[i] ? f * 16.0f : 0.0f), alpha(c, 0.10f + 0.85f * f));
                gfx_arc(x, y, rad, 0.0f, 6.2831853f, 2.0f, c);
            } else {
                st_dashed_circle(x, y, rad, C_ZERO);
            }
            if (s->out_sub[i]) {
                gfx_text_mid(B16, x, y + 6, s->out_name[i], C_TEXT);
            } else {
                float lx, ly;
                st_pos(s->out_ang[i], ST_R + 50.0f, &lx, &ly);
                gfx_text_mid(B20, lx, ly + 7, s->out_name[i], s->out_on[i] ? C_TEXT : C_MUTED);
                if (!s->out_on[i]) gfx_text_mid(F13, lx, ly + 26, "not driven", C_MUTED);
            }
        }

        gfx_circle(ST_CX, ST_CY, 6, C_MUTED);
        if (s->have_outs) {
            for (int j = 1; j < S.st_trail_n; j++) {
                int a = (S.st_trail_head - S.st_trail_n + j - 1 + 45) % 45;
                int b = (a + 1) % 45;
                gfx_line(S.st_trail[a][0], S.st_trail[a][1], S.st_trail[b][0], S.st_trail[b][1],
                         2.0f, alpha(C_ACCENT, (float)j / (float)S.st_trail_n * 0.35f));
            }
            float dx = ST_CX + S.st_x * ST_R * 0.92f, dy = ST_CY - S.st_y * ST_R * 0.92f;
            gfx_circle(dx, dy, 20.0f + (1.0f - S.st_focus) * 90.0f, alpha(C_ACCENT, 0.10f));
            gfx_circle(dx, dy, 10.0f, C_ACCENT);
        } else {
            gfx_text_mid(F16, ST_CX, ST_CY + 40, "no output levels", C_MUTED);
        }
    }

    /* --- right: what is playing, and every output as a bar --- */
    const float px = 846.0f;
    gfx_rrect(820, 24, 436, 672, 14, C_PANEL);
    gfx_rrect_line(820, 24, 436, 672, 14, 1.5f, C_BORDER);
    gfx_text(F13, px, 62, "PROGRAMME", C_MUTED);
    gfx_text(B34, px, 106, s->playing_layout[0] ? s->playing_layout : "-", C_TEXT);
    snprintf(buf, sizeof buf, "driving %s of %s", s->playing_layout[0] ? s->playing_layout : "-",
             s->full_layout[0] ? s->full_layout : "-");
    gfx_text(F16, px, 134, buf, s->narrowed ? C_WARNING : C_MUTED);
    gfx_text(F16, px, 158, s->source[0] ? s->source : "nothing", C_MUTED);
    gfx_font *val[] = { B20, B16 };
    const char *prof = s->profile[0] ? s->profile : "-";
    gfx_text(font_fit(val, 2, prof, 390), px, 190, prof, C_ACCENT);

    float rowh = n > 7 ? 300.0f / (float)n : 42.0f;
    for (int i = 0; i < n; i++) {
        float y = 222.0f + (float)i * rowh;
        bool on = s->out_on[i];
        gfx_text(B16, px, y + 16, s->out_name[i], on ? C_TEXT : C_MUTED);
        gfx_rrect(900, y, 270, 20, 4, C_PLOT);
        float lv = s->have_outs ? s->out_rms[i] : NAN;
        if (on && lv == lv) {
            gfx_rrect(900, y, fmaxf(2.0f, 270.0f * st_frac(lv)), 20, 4, st_col(lv));
            gfx_rect(900 + 270.0f * st_frac(S.st_pk[i]) - 1.0f, y - 2, 2, 24, C_TEXT);
            snprintf(buf, sizeof buf, "%.0f", lv < -99.0f ? -99.0f : lv);
            gfx_text(F13, 1184, y + 16, buf, C_MUTED);
        } else {
            gfx_text(F13, 1184, y + 16, on ? "--" : "off", C_MUTED);
        }
    }
    /* Dialogue against ambience (RTW's "dialog too low compared to the ambience"). */
    float dy = 222.0f + (float)(n > 8 ? 8 : n) * rowh + 22.0f;
    gfx_text(F13, px, dy, "DIALOGUE vs AMBIENCE", C_MUTED);
    float cdb = 10.0f * log10f(S.dlg_ce + 1e-12f), sdb = 10.0f * log10f(S.dlg_se + 1e-12f);
    if (!S.dlg_have_c) {
        gfx_text(F16, px, dy + 28, "no centre channel in this programme", C_MUTED);
    } else if (cdb < -60.0f) {
        gfx_text(F16, px, dy + 28, "no dialogue right now", C_MUTED);
    } else if (!S.dlg_have_s) {
        gfx_text(F16, px, dy + 28, "no surrounds to compare against", C_MUTED);
    } else {
        float diff = cdb - sdb;
        gfx_rgba c = diff > (float)AND_DIALOGUE_CLEAR_DB ? C_ACCENT :
                     diff > (float)AND_DIALOGUE_CLOSE_DB ? C_WARNING : C_DANGER;
        snprintf(buf, sizeof buf, "%+.0f dB", diff);
        gfx_text(B26, px, dy + 34, buf, c);
        gfx_text(B16, px + 110, dy + 32,
                 diff > (float)AND_DIALOGUE_CLEAR_DB ? "clear" :
                 diff > (float)AND_DIALOGUE_CLOSE_DB ? "close" : "buried", c);
        gfx_rrect(px, dy + 46, 386, 10, 4, C_PLOT);
        float f = fmaxf(0.0f, fminf(1.0f, (diff + 12.0f) / 30.0f));
        gfx_rrect(px, dy + 46, fmaxf(3.0f, 386.0f * f), 10, 4, c);
    }
    if (s->have_outs && n > 0) {
        float deg = atan2f(S.st_x, S.st_y) * 180.0f / 3.14159265f;
        float mag = sqrtf(S.st_x * S.st_x + S.st_y * S.st_y);
        if (mag < 0.08f) snprintf(buf, sizeof buf, "image centre");
        else snprintf(buf, sizeof buf, "image %s %.0f deg", deg > 0 ? "R" : "L", fabsf(deg));
        gfx_text(F16, px, 674, buf, C_MUTED);
        snprintf(buf, sizeof buf, "focus %.0f%%", S.st_focus * 100.0f);
        gfx_text_right(F16, 1232, 674, buf, C_MUTED);
    }
    gfx_text(F13, 24, 714, "STAGE", C_ACCENT);
}

/* ================================================================ HAZE: where each band sits
 *
 * NUGEN Halo Vision's "frequency haze", for playback. A top-down room where every PROGRAMME channel
 * owns a wedge around its position, low frequencies at the centre and high ones at the edge, and
 * each band glows with its power. The LFE fills the inner rings all the way round, because low bass
 * has no direction. It shows the source as it arrives on the bus -- before routing and correction --
 * which is why the wedges sit at the stream's angles (5.1 surrounds at +-110), not at this room's
 * speakers. See remote_telemetry.programme_layout.
 *
 * The transforms run in the service only while this view is on screen: the feed asks for them with
 * `?haze=1`, and the tap stops computing two seconds after the last ask. */

#define HZ_R0 46.0f
#define HZ_R1 270.0f

static float hz_band_r(float b) { return HZ_R0 + (HZ_R1 - HZ_R0) * b / (float)AND_HAZE_BANDS; }

static void haze_update(const feed_snapshot *s, double dt)
{
    float fall = 1.0f - expf(-(float)dt / (float)AND_HAZE_RELEASE_S);
    int n = s->n_prog < FEED_PROG ? s->n_prog : FEED_PROG;
    for (int i = 0; i < n; i++)
        for (int b = 0; b < AND_HAZE_BANDS; b++) {
            float v = (s->have_haze && s->prog_on[i]) ? s->haze[i][b] : -120.0f;
            if (v > S.hz_db[i][b]) S.hz_db[i][b] = v;
            else S.hz_db[i][b] += (v - S.hz_db[i][b]) * fall;
        }
}

/* A band's glow: -72 dBFS is dark, -12 is the top of the ramp. Band powers sit well below a
 * channel's full level, because each band holds only its share. */
static float hz_frac(float db) { return fmaxf(0.0f, fminf(1.0f, (db + 72.0f) / 60.0f)); }

static void mode_haze(const feed_snapshot *s)
{
    char buf[96];
    int n = s->n_prog < FEED_PROG ? s->n_prog : FEED_PROG;
    const float cx = ST_CX, cy = ST_CY;
    gfx_rrect(24, 24, 772, 672, 14, C_PLOT);
    gfx_rrect_line(24, 24, 772, 672, 14, 1.5f, C_BORDER);
    gfx_text_mid(F13, cx, 48, "SCREEN", C_MUTED);

    /* Wedge edges: halfway to each neighbour around the circle, from ALL the programme's channels
     * so the wedges do not jump when the programme narrows. */
    int idx[FEED_PROG], m = 0;
    for (int i = 0; i < n; i++)
        if (s->prog_kind[i] != 2 && s->prog_ang[i] == s->prog_ang[i]) idx[m++] = i;
    for (int a = 1; a < m; a++)
        for (int b = a; b > 0 && s->prog_ang[idx[b]] < s->prog_ang[idx[b - 1]]; b--) {
            int t = idx[b]; idx[b] = idx[b - 1]; idx[b - 1] = t;
        }
    const float d2r = 3.14159265f / 180.0f, bw = (HZ_R1 - HZ_R0) / (float)AND_HAZE_BANDS;
    for (int j = 0; j < m; j++) {
        int i = idx[j];
        float a = s->prog_ang[i];
        float lo = m > 1 ? (a + s->prog_ang[idx[(j + m - 1) % m]] - (j == 0 ? 360.0f : 0.0f)) * 0.5f
                         : a - 179.0f;
        float hi = m > 1 ? (a + s->prog_ang[idx[(j + 1) % m]] + (j == m - 1 ? 360.0f : 0.0f)) * 0.5f
                         : a + 179.0f;
        lo += 1.5f; hi -= 1.5f;
        for (int b = 0; b < AND_HAZE_BANDS; b++) {
            float f = hz_frac(S.hz_db[i][b]);
            if (f < 0.02f) continue;
            gfx_rgba c = alpha(wf_color(f), 0.15f + 0.85f * f);
            gfx_arc(cx, cy, hz_band_r((float)b + 0.5f), lo * d2r - 1.5707963f, hi * d2r - 1.5707963f,
                    bw * 0.92f, c);
        }
    }
    /* This room's speakers, as STAGE draws them: a circle at each position, lit by its output
     * level, an outline where the programme is not driving it, and the sub as a pad. They were
     * missing at first -- the view labelled only the programme's channels, so SL, SR, SUB and the
     * real rears never appeared ("Haze is missing indicators for some speakers"). */
    int nsp = s->n_out < FEED_OUTS ? s->n_out : FEED_OUTS, subs = 0;
    for (int i = 0; i < nsp; i++) {
        float lv = s->have_outs ? s->out_rms[i] : NAN;
        if (s->out_sub[i]) {
            float x = cx - 190.0f + (float)subs * 70.0f, y = cy - 180.0f;
            subs++;
            if (s->out_on[i]) {
                gfx_circle(x, y, 16.0f + st_frac(lv) * 12.0f, alpha(st_col(lv), 0.10f + 0.6f * st_frac(lv)));
                gfx_arc(x, y, 16.0f, 0.0f, 6.2831853f, 2.0f, st_col(lv));
            } else {
                st_dashed_circle(x, y, 16.0f, C_ZERO);
            }
            gfx_text_mid(B16, x, y + 6, s->out_name[i], C_TEXT);
            continue;
        }
        float a = s->out_ang[i];
        if (a != a) continue;
        float x = cx + sinf(a * d2r) * (HZ_R1 + 18.0f), y = cy - cosf(a * d2r) * (HZ_R1 + 18.0f);
        if (s->out_on[i]) {
            gfx_circle(x, y, 10.0f, alpha(st_col(lv), 0.15f + 0.85f * st_frac(lv)));
            gfx_arc(x, y, 10.0f, 0.0f, 6.2831853f, 2.0f, st_col(lv));
        } else {
            st_dashed_circle(x, y, 10.0f, C_ZERO);
        }
        float lx = cx + sinf(a * d2r) * (HZ_R1 + 46.0f), ly = cy - cosf(a * d2r) * (HZ_R1 + 46.0f);
        gfx_text_mid(B20, lx, ly + 7, s->out_name[i], s->out_on[i] ? C_TEXT : C_MUTED);
    }
    /* A programme channel with no speaker at its position gets a small label of its own: the
     * phantom centre, and a 5.1 stream's surrounds at +-110, named Ls/Rs so "RL" never means two
     * different places on one screen. */
    for (int j = 0; j < m; j++) {
        int i = idx[j];
        float a = s->prog_ang[i];
        bool placed = false;
        for (int k = 0; k < nsp; k++)
            if (!s->out_sub[k] && s->out_ang[k] == s->out_ang[k] && fabsf(s->out_ang[k] - a) < 5.0f)
                placed = true;
        if (placed) continue;
        const char *nm = s->prog_name[i];
        if (s->prog_kind[i] == 3 && fabsf(fabsf(a) - 110.0f) < 1.0f) nm = a < 0 ? "Ls" : "Rs";
        float lx = cx + sinf(a * d2r) * (HZ_R1 + 18.0f), ly = cy - cosf(a * d2r) * (HZ_R1 + 18.0f);
        gfx_text_mid(F16, lx, ly + 6, nm, s->prog_on[i] ? C_ACCENT : C_MUTED);
    }
    /* The LFE, all the way round, below 200 Hz where it carries anything. */
    for (int i = 0; i < n; i++) {
        if (s->prog_kind[i] != 2) continue;
        for (int b = 0; b < AND_HAZE_BANDS; b++) {
            double fb = AND_HAZE_F0 * pow(AND_HAZE_F1 / AND_HAZE_F0, (b + 0.5) / AND_HAZE_BANDS);
            if (fb > 200.0) break;
            float f = hz_frac(S.hz_db[i][b]);
            if (f < 0.02f) continue;
            gfx_arc(cx, cy, hz_band_r((float)b + 0.5f), 0.0f, 6.2831853f, bw * 0.92f,
                    alpha(wf_color(f), (0.15f + 0.85f * f) * 0.8f));
        }
    }
    static const float marks[3] = { 100.0f, 1000.0f, 10000.0f };
    static const char *mlab[3] = { "100 Hz", "1 kHz", "10 kHz" };
    for (int k = 0; k < 3; k++) {
        float b = (float)AND_HAZE_BANDS * logf(marks[k] / (float)AND_HAZE_F0) /
                  logf((float)(AND_HAZE_F1 / AND_HAZE_F0));
        st_dashed_circle(cx, cy, hz_band_r(b), alpha(C_ZERO, 0.9f));
        gfx_text_mid(F13, cx, cy - hz_band_r(b) + 16, mlab[k], C_MUTED);
    }
    gfx_circle(cx, cy, HZ_R0 - 2, C_PLOT);
    gfx_text_mid(F13, cx, cy + 5, "20 Hz", C_MUTED);
    if (n == 0) gfx_text_mid(F20, cx, cy + 60, "no programme layout from the appliance", C_MUTED);
    else if (!s->have_haze) gfx_text_mid(F16, cx, cy + 60, "no haze data", C_MUTED);

    const float px = 846.0f;
    gfx_rrect(820, 24, 436, 672, 14, C_PANEL);
    gfx_rrect_line(820, 24, 436, 672, 14, 1.5f, C_BORDER);
    gfx_text(F13, px, 62, "FREQUENCY HAZE", C_MUTED);
    gfx_text(B34, px, 106, s->source[0] ? s->source : "nothing", C_TEXT);
    snprintf(buf, sizeof buf, "driving %s of %s", s->playing_layout[0] ? s->playing_layout : "-",
             s->full_layout[0] ? s->full_layout : "-");
    gfx_text(F16, px, 134, buf, s->narrowed ? C_WARNING : C_MUTED);
    static const char *lines[] = {
        "Wedges: the programme's channels,", "as they arrive, before routing and",
        "correction. Bass at the centre,", "treble at the edge; brightness is", "the power in that band.", "",
        "Circles: this room's speakers, lit by", "what they are playing.", "",
        "The LFE fills the inner rings all", "the way round: low bass has no", "direction." };
    for (int k = 0; k < (int)(sizeof lines / sizeof lines[0]); k++)
        gfx_text(F16, px, 186 + (float)k * 24, lines[k], C_MUTED);
    gfx_text(F13, px, 500, "BAND POWER", C_MUTED);
    for (int k = 0; k < 386; k += 2) gfx_rect(px + (float)k, 512, 2, 14, wf_color((double)k / 386.0));
    gfx_text(F13, px, 546, "-72 dBFS", C_MUTED);
    gfx_text_right(F13, px + 386, 546, "-12 dBFS", C_MUTED);
    gfx_text(F13, 24, 714, "HAZE", C_ACCENT);
}

/* ================================================================ ROOM: the room in 3D
 *
 * STAGE and HAZE in one picture. Every speaker stands in the room as a column of 24 bands, bass at
 * the floor, and sends its bass, mid and treble across a floor of dots as ripples; STAGE's level
 * polygon, dot and trail lie on that floor. The drawing is in display-room.c; this fills in what
 * is true.
 *
 * **What is measured and what is not.** A tower's LEVEL is that output's own meter. Its SHAPE is
 * the programme's: the service sends no spectrum per output, so the level is split between the
 * bands the way the nearest programme channels are (display-room-math.h). With a level and no
 * spectrum -- a silent tap in analog direct -- the tower is a plain level column. */

_Static_assert(ROOM_SPK == FEED_OUTS && ROOM_PROG == FEED_PROG, "the room and the feed disagree about sizes");

static gfx_rgba room_col(float ang, bool sub)
{
    float a = fabsf(ang);
    return sub ? C_DANGER : a < 1.0f ? RGB(BFEFE6) : a < 60.0f ? C_ACCENT : a < 120.0f ? C_CORR : C_WARNING;
}

/* A band's height on the ramp: -84 dBFS is dark, -24 the top. Lower than HAZE's -72..-12, because
 * these are what LEAVES for the speakers, after the fader: speech at a normal level measured -41
 * dBFS a speaker, and each band holds only its share of that. */
static float room_frac(float db) { return fmaxf(0.0f, fminf(1.0f, (db + 84.0f) / 60.0f)); }

static void room_at(float deg, float r, float *x, float *z)
{
    float q = deg * 3.14159265f / 180.0f;
    *x = sinf(q) * r;
    *z = -cosf(q) * r;
}

/* The scene, kept so the labels are placed from the same positions the towers were. */
static room_scene RSC;
static int RSC_SLOT[FEED_OUTS];          /* which of its speakers an output is, or -1: no known place */

static void room_scene_from(const feed_snapshot *s, room_scene *o, int *slot)
{
    memset(o, 0, sizeof *o);
    o->accent = C_ACCENT; o->line = C_ZERO; o->text = C_TEXT;
    int n = s->n_out < FEED_OUTS ? s->n_out : FEED_OUTS, np = s->n_prog < FEED_PROG ? s->n_prog : FEED_PROG;
    float w[ROOM_SPK][ROOM_PROG];
    room_weights(np, s->prog_ang, s->prog_kind, s->prog_on, n, s->out_ang, s->out_sub, s->out_on, w);
    o->phantom_c = n > 0;
    int subs = 0, idx[FEED_OUTS], m = 0;
    bool nospec = false;
    for (int i = 0; i < n; i++) {
        slot[i] = -1;
        if (!s->out_sub[i] && s->out_ang[i] != s->out_ang[i]) continue;   /* no known place */
        room_spk *k = &o->spk[o->n];
        slot[i] = o->n++;
        k->sub = s->out_sub[i];
        k->on = s->out_on[i];
        k->col = room_col(s->out_ang[i], k->sub);
        if (k->sub) {
            k->x = (subs & 1 ? 1.35f : -1.35f) * (1.0f + (float)(subs / 2)); k->z = -4.75f;
            subs++;
        } else {
            room_at(s->out_ang[i], ROOM_R, &k->x, &k->z);
            if (fabsf(s->out_ang[i]) < 1.0f) o->phantom_c = false;
            idx[m++] = i;
        }
        float lv = s->have_outs && k->on ? s->out_rms[i] : NAN, db[ROOM_BANDS];
        k->level = st_frac(lv);
        bool shaped = room_bands(lv, w[i], S.hz_db, k->sub, db);
        if (!shaped) nospec = true;
        int nb = k->sub ? ROOM_SUB_BANDS : ROOM_BANDS;
        for (int b = 0; b < nb; b++) {
            float v = shaped ? room_frac(db[b]) : (float)b < k->level * (float)nb ? k->level : 0.0f;
            k->band[b] = v;
            k->band_col[b] = wf_color(v);
            int e = b < 8 ? 0 : b < 17 ? 1 : 2;                 /* to 200 Hz, to 2.7 kHz, above */
            /* Squared: a steady programme must leave the floor room to move when something hits. */
            k->env[e] = fmaxf(k->env[e], v * v);
        }
    }
    if (nospec) S.room_nospec++;
    /* STAGE's polygon: the level along each speaker's axis, in angle order. */
    for (int a = 1; a < m; a++)
        for (int b = a; b > 0 && s->out_ang[idx[b]] < s->out_ang[idx[b - 1]]; b--) {
            int t = idx[b]; idx[b] = idx[b - 1]; idx[b - 1] = t;
        }
    if (m >= 3 && s->have_outs)
        for (int j = 0; j < m; j++, o->n_poly++)
            room_at(s->out_ang[idx[j]], ROOM_R * fmaxf(0.04f, o->spk[slot[idx[j]]].level), &o->poly[j][0], &o->poly[j][1]);
    /* ...its dot and trail, which are stored in STAGE's own pixels. */
    const float px = ROOM_R / ST_R;
    o->have_dot = s->have_outs;
    o->dot[0] = S.st_x * ROOM_R * 0.92f;
    o->dot[1] = -S.st_y * ROOM_R * 0.92f;
    o->focus = S.st_focus;
    for (int j = 0; j < S.st_trail_n; j++) {
        const float *p = S.st_trail[(S.st_trail_head - S.st_trail_n + j + 45) % 45];
        o->trail[o->n_trail][0] = (p[0] - ST_CX) * px;
        o->trail[o->n_trail++][1] = (p[1] - ST_CY) * px;
    }
    for (int r = 0; r < 16; r++) {
        int i = S.st_ring[r].i;
        if (S.st_ring[r].a <= 0.0f || i >= n || slot[i] < 0) continue;
        const room_spk *k = &o->spk[slot[i]];
        o->ring[o->n_ring].x = k->x; o->ring[o->n_ring].z = k->z; o->ring[o->n_ring].col = k->col;
        o->ring[o->n_ring].u = S.st_ring[r].r / 70.0f; o->ring[o->n_ring++].a = S.st_ring[r].a;
    }
}

static void mode_room(const feed_snapshot *s)
{
    char buf[96];
    int n = s->n_out < FEED_OUTS ? s->n_out : FEED_OUTS;
    room_composite();
    if (!room_ok()) gfx_text_mid(F20, 480, 360, "this GPU cannot draw the 3D view", C_WARNING);
    else if (n == 0) gfx_text_mid(F20, 532, 130, "no speaker layout from the appliance", C_MUTED);

    float sx, sy;
    for (int i = 0; i < n && room_ok(); i++) {
        if (RSC_SLOT[i] < 0) continue;
        const room_spk *k = &RSC.spk[RSC_SLOT[i]];
        room_project(k->x, !k->on ? 0.85f : k->sub ? 1.55f : 3.15f, k->z, &sx, &sy);
        gfx_text_mid(B16, sx, sy + 5, s->out_name[i], k->on ? C_TEXT : C_MUTED);
    }
    if (n && RSC.phantom_c && room_ok()) {
        room_project(0.0f, 0.85f, -ROOM_R, &sx, &sy);
        gfx_text_mid(F13, sx, sy + 5, "phantom C", C_TEXT);
    }

    gfx_text(F13, 24, 42, "PROGRAMME", C_MUTED);
    gfx_text(B34, 24, 84, s->playing_layout[0] ? s->playing_layout : "-", C_TEXT);
    snprintf(buf, sizeof buf, "of %s", s->full_layout[0] ? s->full_layout : "-");
    if (s->narrowed) gfx_text(F16, 24 + gfx_text_w(B34, s->playing_layout) + 12, 84, buf, C_WARNING);
    gfx_text(F16, 24, 112, s->source[0] ? s->source : "nothing", C_MUTED);

    const float x = 962.0f;
    float rowh = n > 8 ? 304.0f / (float)n : 38.0f;
    for (int i = 0; i < n; i++) {
        float y = 212.0f + (float)i * rowh, lv = s->have_outs ? s->out_rms[i] : NAN;
        bool on = s->out_on[i];
        gfx_text(B16, x, y + 15, s->out_name[i], on ? C_TEXT : C_MUTED);
        gfx_rect(x + 52, y, 200, 18, alpha(C_PLOT, 0.9f));
        if (on && lv == lv) {
            gfx_rect(x + 52, y, 200.0f * st_frac(lv), 18, st_col(lv));
            gfx_rect(x + 51 + 200.0f * st_frac(S.st_pk[i]), y - 2, 2, 22, C_TEXT);
            snprintf(buf, sizeof buf, "%.0f", lv < -99.0f ? -99.0f : lv);
        }
        gfx_text(F13, x + 262, y + 14, !on ? "off" : lv == lv ? buf : "--", C_MUTED);
    }
    if (s->have_outs && n > 0) {
        float deg = atan2f(S.st_x, S.st_y) * 180.0f / 3.14159265f;
        if (hypotf(S.st_x, S.st_y) < 0.08f) snprintf(buf, sizeof buf, "image centre");
        else snprintf(buf, sizeof buf, "image %s %.0f deg", deg > 0 ? "R" : "L", fabsf(deg));
        gfx_text(F16, x, 212.0f + (float)n * rowh + 34.0f, buf, C_TEXT);
    }
    gfx_text(F13, 24, 706, "ROOM", C_ACCENT);
}

static void mode_nowplaying(const feed_snapshot *s)
{
    char buf[256];
    gfx_text(F16, 64, 92, "PLAYING", C_MUTED);
    gfx_text(B96, 64, 196, s->source[0] ? s->source : "nothing", C_TEXT);
    gfx_text(F20, 64, 240, s->why, C_MUTED);
    gfx_line(64, 300, 1216, 300, 1.0f, C_BORDER_SOFT);

    gfx_text(F16, 64, 356, "PROFILE", C_MUTED);
    gfx_text(B52, 64, 424, s->profile[0] ? s->profile : "-", C_ACCENT);
    gfx_text(F20, 64, 458, s->run_mode[0] ? s->run_mode : "stopped", C_MUTED);

    gfx_text(F16, 448, 356, "PROGRAMME", C_MUTED);
    gfx_text(B52, 448, 424, s->playing_layout[0] ? s->playing_layout : "-", C_TEXT);
    snprintf(buf, sizeof buf, "through a %s routing", s->full_layout[0] ? s->full_layout : "-");
    gfx_text(F20, 448, 458, buf, s->narrowed ? C_WARNING : C_MUTED);

    gfx_text(F16, 832, 356, "VOLUME", C_MUTED);
    snprintf(buf, sizeof buf, "%.1f dB", s->volume_db);
    gfx_text(B52, 832, 424, buf, C_TEXT);
    gfx_text(F20, 832, 458, "master", C_MUTED);

    /* One line, and only when there is one. The full diagnostic picture lives in /agent/engine and
     * prove-chain; a second, smaller copy of it here would be the second owner this project keeps
     * paying for, and a panel that cries wolf stops being read. */
    const char *fault = fault_line(s, buf, sizeof buf);
    if (fault) {
        gfx_rect(64, 536, 1152, 76, alpha(C_DANGER, 0.12f));
        gfx_rrect_line(64, 536, 1152, 76, 4, 1.0f, alpha(C_DANGER, 0.55f));
        gfx_rect(64, 536, 6, 76, C_DANGER);
        gfx_text(B26, 96, 584, fault, C_DANGER);
    }
    gfx_text(F13, 64, 686, "NOW PLAYING", C_MUTED);
}

static void mode_sleep(const feed_snapshot *s)
{
    /* Drawn on BLACK, not on the app's ink. #0E1012 at ten per cent backlight still reads as a lit
     * grey rectangle in a dark room, which is the difference between "dim" and "off" being real. */
    time_t t = time(NULL);
    struct tm tm;
    localtime_r(&t, &tm);
    char buf[64];
    strftime(buf, sizeof buf, "%H:%M", &tm);
    gfx_text(B96, 64, 388, buf, RGB(1E2226));
    gfx_text(F20, 64, 440, s->source[0] ? s->source : "nothing playing", RGB(171A1D));
}

/* ========================================================== the history feed */

static void push_history(const feed_snapshot *s, double t)
{
    /* Time-based, so the scroll runs at AND_PX_PER_S whatever the frame rate does and the time axis
     * has a stated length. A slow frame repeats the current spectrum across the rows it owes:
     * duplicating data on purpose, because there is one measurement for that instant and the
     * alternative is a visible hitch. */
    if (S.next_row == 0) S.next_row = t;
    int due = (int)((t - S.next_row) / AND_ROW_DT) + 1;
    if (due <= 0) return;
    if (due > AND_OVERSAMPLE * 60) { due = 1; S.next_row = t; }      /* stalled: resync */
    else S.next_row += due * AND_ROW_DT;
    if (due > AND_WF_FRAMES) due = AND_WF_FRAMES;

    float row[AND_WF_GRID_N];
    for (int i = 0; i < AND_WF_GRID_N; i++) {
        /* Resample the 480-point wire grid onto the 200-point history grid, which is what the
         * desktop stores so both hold the same thing. */
        double hz = AND_WF_GRID_F0 * pow(AND_WF_GRID_F1 / AND_WF_GRID_F0,
                                         (double)i / (AND_WF_GRID_N - 1.0));
        if (!s->have_spectrum) { row[i] = -60.0f; continue; }
        int lo = 0, hi = FEED_BANDS - 1;
        while (lo < hi - 1) {
            int mid = (lo + hi) / 2;
            if (s->grid[mid] <= hz) lo = mid; else hi = mid;
        }
        double f0 = s->grid[lo], f1 = s->grid[hi];
        double u = (f1 > f0) ? (hz - f0) / (f1 - f0) : 0.0;
        row[i] = (float)(s->db[lo] + (s->db[hi] - s->db[lo]) * u);
    }
    for (int d = 0; d < due; d++) {
        memcpy(&S.hist[(size_t)S.hist_head * AND_WF_GRID_N], row, sizeof row);
        S.hist_head = (S.hist_head + 1) % AND_WF_FRAMES;
        if (S.hist_fill < AND_WF_FRAMES) S.hist_fill++;
        /* One birth per WF_STEP rows. `wf_since` is what `frac` divides, so the stack's
         * recession stays continuous between births. */
        if (++wf_since >= WF_STEP) {
            wf_since = 0;
            wf_birth();
        }
    }

    /* The spectrogram texture advances at one row per PIXEL row, which is AND_PX_PER_S. */
    if (S.next_texrow == 0) S.next_texrow = t;
    int tdue = (int)((t - S.next_texrow) / (1.0 / AND_PX_PER_S)) + 1;
    if (tdue > 0) {
        if (tdue > 240) { tdue = 1; S.next_texrow = t; }
        else S.next_texrow += tdue * (1.0 / AND_PX_PER_S);
        unsigned char px[AND_SPECTROGRAM_COLS * 4];
        int per = AND_WF_GRID_N / AND_SPECTROGRAM_COLS;
        if (per < 1) per = 1;
        for (int c = 0; c < AND_SPECTROGRAM_COLS; c++) {
            double sum = 0;
            int n = 0;
            for (int i = c * per; i < (c + 1) * per && i < AND_WF_GRID_N; i++) { sum += row[i]; n++; }
            double v = n ? sum / n : -90.0;
            jet((v - AND_SPECTROGRAM_LO_DB) / (AND_SPECTROGRAM_HI_DB - AND_SPECTROGRAM_LO_DB),
                &px[c * 4]);
        }
        glBindTexture(GL_TEXTURE_2D, S.spg_tex);
        for (int d = 0; d < tdue && d < 64; d++) {
            glTexSubImage2D(GL_TEXTURE_2D, 0, 0, S.spg_head, AND_SPECTROGRAM_COLS, 1,
                            GL_RGBA, GL_UNSIGNED_BYTE, px);
            S.spg_head = (S.spg_head + 1) % 1024;
        }
    }
    S.spg_frac = (t - S.next_texrow) * AND_PX_PER_S;
}

/* ============================================================== housekeeping
 *
 * Everything that costs a syscall lives here, off the render loop: the backlight, the mode file,
 * and the counter report. */

static void *housekeeping(void *arg)
{
    (void)arg;
    double next_report = now_s() + AND_REPORT_TICK_S;
    double last_cpu = cpu_s();
    wake_t applied = (wake_t)-1;
    while (!S.quit) {
        double t = now_s();
        write_shot();
        feed_snapshot s;
        feed_snapshot_get(&s);

        /* "Playing" is a source the arbiter has chosen AND the engine making sound.
         *
         * It was the arbiter alone, and in analog direct that never ends: the ADC is the default
         * input and always produces samples, so the answer is always "HDMI" and the panel never
         * slept. Never the TAP, though -- in analog direct that is the TV's optical copy, and it
         * went silent for half an hour one evening while the ADC played on.
         *
         * A quiet passage cannot blank the screen this way: the level is judged only against the
         * minute-long DIM_AFTER_S, and the threshold is 34 dB above the chain's own floor. */
        bool playing = s.source_active && engine_playing(&s);
        if (playing) S.last_active = t;
        double idle = t - (S.last_active > S.last_touch ? S.last_active : S.last_touch);
        wake_t want = (playing || idle < AND_TOUCH_WAKE_S) ? W_AWAKE
                    : (idle > AND_DARK_AFTER_S) ? W_DARK
                    : (idle > AND_DIM_AFTER_S) ? W_DIM : W_AWAKE;
        if (want != applied) {
            const char *why = playing ? "playing"
                            : (idle < AND_TOUCH_WAKE_S) ? "touch"
                            : !s.source_active ? "no source" : "silent";
            backlight_set(want == W_AWAKE ? S.brightness_pct
                          : want == W_DIM ? AND_DIM_BRIGHTNESS_PCT : 0);
            /* The dark stage CLOSES the live stream. The appliance's tap is reference-counted, so
             * this is what makes a dark screen cost nothing rather than merely show nothing. */
            feed_live(want != W_DARK);
            feed_status_rate(want == W_AWAKE ? 2.0 : 0.2);
            printf("display: wake %s -> %s (%s, idle %.0f s)\n",
                   applied == (wake_t)-1 ? "start" :
                   applied == W_AWAKE ? "awake" : applied == W_DIM ? "dim" : "dark",
                   want == W_AWAKE ? "awake" : want == W_DIM ? "dim" : "dark", why, idle);
            fflush(stdout);
            applied = want;
            S.wake = want;
        }

        if (S.dirty && t - S.dirty_at > AND_PERSIST_DEBOUNCE_S) {
            state_save();
            S.dirty = false;
        }

        if (t >= next_report) {
            double win = AND_REPORT_TICK_S;
            next_report = t + win;
            feed_counters fc;
            feed_counters_take(&fc);
            unsigned long verts = 0, flushes = 0;
            gfx_stats(&verts, &flushes);
            unsigned long fr = S.frames, late = S.late;
            double draw = S.draw_s, dmax = S.draw_max_ms;
            S.frames = S.late = 0;
            S.draw_s = 0;
            S.draw_max_ms = 0;
            double c = cpu_s();
            double cpu_pct = (c - last_cpu) / win * 100.0;
            last_cpu = c;
            /* One aggregated line per window, with the window stated, and min/max rather than the
             * current value -- a `fill 2048` and a `fill 2048 (0..4096)` are different facts and
             * only the second one is a fact about the system. A line per frame here would be the
             * same mistake the tee made when it was 86 per cent of this machine's log volume. */
            printf("display: %.0fs mode=%s fps=%.1f late=%lu cpu=%.1f%% draw=%.2fms dmax=%.1fms "
                   "verts=%lu flush=%lu | feed=%.1f/s recon=%lu gaps<50=%lu <100=%lu <200=%lu "
                   "<500=%lu >=500=%lu max=%.0fms | poll=%lu err=%lu"
                   " | touch down=%lu swipe=%lu tap=%lu unrecognised=%lu wake=%lu"
                   " | sig flips=%lu nolv=%lu\n",
                   win, MODE_NAME[S.mode], fr / win, late, cpu_pct,
                   fr ? draw / fr * 1000.0 : 0.0, dmax,
                   verts, flushes, fc.frames / win, fc.reconnects,
                   fc.gap_lt50, fc.gap_lt100, fc.gap_lt200, fc.gap_lt500, fc.gap_ge500,
                   fc.gap_max_ms, fc.status_polls, fc.status_errors,
                   TG.downs, TG.swipes, TG.taps, TG.unrecognised, TG.wakes, SIG_FLIPS,
                   fc.no_levels);
            memset(&TG, 0, sizeof TG);
            SIG_FLIPS = 0;
            if (fr) {
                printf("display: parts/frame");
                for (int i = 0; i < P_N; i++)
                    printf(" %s=%.0fus/%luv", PNAME[i], PCOST[i] / fr * 1e6, PVERT[i] / fr);
                printf(" total=%lu\n", verts / fr);
                fflush(stdout);
            }
            unsigned long rcols = 0, rgaps = 0;
            room_counters_take(&rcols, &rgaps);
            if (S.mode == M_ROOM || !room_ok())
                printf("display: room 3d=%s columns=%.1f/s clock gaps=%lu frames with no spectrum=%lu\n",
                       room_ok() ? "up" : "UNAVAILABLE", (double)rcols / win, rgaps, S.room_nospec);
            S.room_nospec = 0;
            printf("display: present intervals <8=%lu 8-14=%lu 14-20=%lu 20-30=%lu 30-40=%lu "
                   ">=40=%lu (%.1f..%.1f ms)\n", S.pi_b[0], S.pi_b[1], S.pi_b[2], S.pi_b[3],
                   S.pi_b[4], S.pi_b[5], S.pi_min_ms, S.pi_max_ms);
            printf("display: vblanks/flip 1=%lu 2=%lu 3+=%lu 0=%lu | swap max %.1fms slow=%lu | "
                   "flip wait max %.1fms | pageflip failed=%lu (errno %d) setcrtc=%lu stale=%lu "
                   "timeouts=%lu eintr=%lu\n",
                   FL.d1, FL.d2, FL.d3, FL.d0, FL.swap_max_ms, FL.swap_slow, FL.wait_max_ms,
                   FL.flip_fail, FL.last_errno, FL.setcrtc, FL.stale, FL.timeouts, FL.eintr);
            FL.d1 = FL.d2 = FL.d3 = FL.d0 = FL.swap_slow = FL.flip_fail = FL.setcrtc = 0;
            FL.stale = FL.timeouts = FL.eintr = 0;
            FL.last_errno = 0;
            FL.swap_max_ms = FL.wait_max_ms = 0.0;
            memset(S.pi_b, 0, sizeof S.pi_b);
            S.pi_min_ms = S.pi_max_ms = 0.0;
            memset(PCOST, 0, sizeof PCOST);
            memset(PVERT, 0, sizeof PVERT);
            fflush(stdout);
        }
        usleep(250000);
    }
    if (S.dirty) state_save();
    backlight_set(S.brightness_pct);
    return NULL;
}

/* ===================================================================== probe
 *
 * One command that answers the four questions a display bring-up otherwise spends four sessions
 * guessing at. "Build the instrument first" applied to this component's own installation. */
static int probe(void)
{
    printf("== DRM ==\n");
    for (int i = 0; i < 8; i++) {
        char p[64];
        snprintf(p, sizeof p, "/dev/dri/card%d", i);
        int fd = open(p, O_RDWR | O_CLOEXEC);
        if (fd < 0) continue;
        drmModeRes *res = drmModeGetResources(fd);
        if (res) {
            for (int c = 0; c < res->count_connectors; c++) {
                drmModeConnector *conn = drmModeGetConnector(fd, res->connectors[c]);
                if (!conn) continue;
                printf("  %s connector %u type %u: %s, %d mode(s)\n", p, conn->connector_id,
                       conn->connector_type,
                       conn->connection == DRM_MODE_CONNECTED ? "CONNECTED" : "disconnected",
                       conn->count_modes);
                for (int m = 0; m < conn->count_modes && m < 3; m++)
                    printf("      mode %d: %ux%u @ %u Hz%s\n", m, conn->modes[m].hdisplay,
                           conn->modes[m].vdisplay, conn->modes[m].vrefresh,
                           m == 0 ? "  (preferred)" : "");
                drmModeFreeConnector(conn);
            }
            drmModeFreeResources(res);
        }
        close(fd);
    }
    printf("== backlight ==\n");
    if (backlight_find()) printf("  %s, max_brightness %d\n", BL.path, BL.max);
    else printf("  NONE under /sys/class/backlight -- the dim/dark ladder cannot work\n");
    printf("== input ==\n");
    int t = open_input(true), k = open_input(false);
    printf("  touch: %s\n", t >= 0 ? "found" : "NOT FOUND");
    printf("  knob:  %s\n", k >= 0 ? "found (wake only)" : "not found");
    if (t >= 0) close(t);
    if (k >= 0) close(k);
    return 0;
}

/* ====================================================================== main */

int main(int argc, char **argv)
{
    const char *host = "127.0.0.1", *card = NULL;
    const char *font = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf";
    const char *fontb = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf";
    int port = 8080, rotate = 90;
    snprintf(S.state_path, sizeof S.state_path, "%s/.corrector/display.json",
             getenv("HOME") ? getenv("HOME") : "/tmp");
    S.brightness_pct = AND_AWAKE_BRIGHTNESS_PCT;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--probe")) return probe();
        else if (!strcmp(argv[i], "--host") && i + 1 < argc) host = argv[++i];
        else if (!strcmp(argv[i], "--port") && i + 1 < argc) port = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--rotate") && i + 1 < argc) rotate = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--card") && i + 1 < argc) card = argv[++i];
        else if (!strcmp(argv[i], "--font") && i + 1 < argc) font = argv[++i];
        else if (!strcmp(argv[i], "--font-bold") && i + 1 < argc) fontb = argv[++i];
        else if (!strcmp(argv[i], "--state") && i + 1 < argc)
            snprintf(S.state_path, sizeof S.state_path, "%s", argv[++i]);
        else {
            fprintf(stderr, "antinode-display [--probe] [--host H] [--port P] [--rotate 0|90|180|270]\n"
                            "                 [--card /dev/dri/cardN] [--font TTF] [--font-bold TTF]\n"
                            "                 [--state PATH]\n");
            return 2;
        }
    }

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGUSR1, on_usr1);

    if (!drm_open(card)) { fprintf(stderr, "display: no connected DRM output. Try --probe\n"); return 1; }
    if (!egl_init()) { fprintf(stderr, "display: EGL/GBM setup failed\n"); return 1; }
    fprintf(stderr, "display: %ux%u @ %u Hz, drawing %dx%d rotated %d\n",
            D.mode.hdisplay, D.mode.vdisplay, D.mode.vrefresh, LW, LH, rotate);
    S.rotate = rotate;
    if (!gfx_init(D.mode.hdisplay, D.mode.vdisplay, LW, LH, rotate)) return 1;

    if (!room_init(D.mode.hdisplay, D.mode.vdisplay))
        fprintf(stderr, "display: the ROOM view is unavailable; every other view is unaffected\n");

    F13 = gfx_font_open(font, 13); F16 = gfx_font_open(font, 16);
    F20 = gfx_font_open(font, 20); F26 = gfx_font_open(font, 26);
    F34 = gfx_font_open(font, 34); F52 = gfx_font_open(font, 52);
    F96 = gfx_font_open(font, 96);
    B16 = gfx_font_open(fontb, 16); B20 = gfx_font_open(fontb, 20);
    B26 = gfx_font_open(fontb, 26); B34 = gfx_font_open(fontb, 34);
    B52 = gfx_font_open(fontb, 52); B96 = gfx_font_open(fontb, 96);
    if (!F13 || !B96) { fprintf(stderr, "display: no usable font; pass --font\n"); return 1; }
    (void)F52;

    S.hist = calloc((size_t)AND_WF_FRAMES * AND_WF_GRID_N, sizeof(float));
    if (!S.hist) return 1;
    glGenTextures(1, &S.spg_tex);
    glBindTexture(GL_TEXTURE_2D, S.spg_tex);
    unsigned char *zero = calloc(AND_SPECTROGRAM_COLS * 1024, 4);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, AND_SPECTROGRAM_COLS, 1024, 0, GL_RGBA,
                 GL_UNSIGNED_BYTE, zero);
    free(zero);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);

    S.gon_lim = (float)AND_GON_INIT;
    S.spot_from = M_LAB;
    S.ylo = -30.0f; S.yhi = 6.0f;
    S.last_touch = S.last_active = now_s();
    backlight_find();
    state_load();
    touch_fd = open_input(true);
    knob_fd = open_input(false);
    if (!feed_start(host, port)) { fprintf(stderr, "display: feed thread failed\n"); return 1; }

    pthread_t hk;
    pthread_create(&hk, NULL, housekeeping, NULL);

    double last = now_s();
    while (!S.quit) {
        double t0 = now_s();
        handle_touch();
        if (S.wake == W_DARK) {
            /* Nothing is drawn and nothing is submitted. The panel is off; spending a frame on it
             * would be spending CPU on cores that are also carrying the optical decode. */
            usleep(200000);
            last = now_s();
            continue;
        }
        feed_snapshot s;
        feed_snapshot_get(&s);
        double dt = t0 - last;
        last = t0;
        if (dt > 0.5) dt = 0.5;

        /* Needle ballistics as a TIME CONSTANT, not a per-frame coefficient. The desktop lerps a
         * fixed fraction per frame, so its needle's speed depends on the frame rate and a dropped
         * frame changes the physics; a panel that runs at 60, 30 or 1 fps cannot do that. */
        float a = 1.0f - expf(-(float)dt / (float)AND_VU_TAU_S);
        S.vu_in += (vu_pos(s.have_stereo ? tap_rms_db(&s) : s.in_peak_db) - S.vu_in) * a;
        S.vu_out += (vu_pos(s.out_peak_db) - S.vu_out) * a;

        if (s.have_spectrum) {
            /* Expand-only and FLOORED: a quiet band in a normalised spectrum can sit 90 dB down,
             * and because the range only ever grows, one quiet passage would otherwise pin the
             * axis there for the rest of the session. */
            for (int i = 0; i < FEED_BANDS; i++) {
                if (s.grid[i] < 20 || s.grid[i] > 20000) continue;
                if (s.db[i] < S.ylo) S.ylo = fmaxf((float)AND_LIVE_YLIM_FLOOR_DB,
                                                   floorf(s.db[i] / 3) * 3 - 3);
                if (s.db[i] > S.yhi) S.yhi = ceilf(s.db[i] / 3) * 3 + 3;
            }
        }

        /* The OUTPUT needle is the only thing left on the poll: `playback_peak` comes from the
         * engine's websocket and the live stream does not carry it. 4 Hz while a meter is on
         * screen, 0.5 Hz otherwise.
         *
         * 4 and not more: `/api/state` costs a MEASURED 11.7 ms median (40 ms worst) on this
         * appliance, so each hertz is about 1.2% of a core on the pair that also carries
         * spdif-decode. 4 Hz puts a sample inside the needle's own 300 ms time constant, which is
         * the point at which more stops being visible. Putting the peak on the live frame is the
         * better end state and wants `PLAY.levels()` measured first -- docs/display-plan.md. */
        bool meters = (S.mode == M_BRIDGE || S.mode == M_LAB || S.mode == M_COMPACT);
        feed_status_rate(meters && S.wake == W_AWAKE ? 4.0 : 0.5);
        if (S.mode == M_LAB || S.mode == M_SPOTLIGHT || S.mode == M_COMPACT)
            push_history(&s, t0);
        const bool room = S.mode == M_ROOM && S.wake == W_AWAKE;
        if (S.mode == M_STAGE || S.mode == M_ROOM) {
            TIMED(P_STAGE, stage_update(&s, dt));
            stage_trail(t0);
        }
        feed_live_haze((S.mode == M_HAZE || S.mode == M_ROOM) && S.wake == W_AWAKE);
        if (S.mode == M_HAZE || S.mode == M_ROOM) TIMED(P_HAZE, haze_update(&s, dt));

        /* History above used the REAL snapshot; everything drawn below sees the held one. */
        feed_snapshot d;
        apply_hold(&s, &d, t0);
        {
            static int last_sig = -1;
            int now_sig = (int)signal_state(&d);
            if (last_sig >= 0 && now_sig != last_sig) SIG_FLIPS++;
            last_sig = now_sig;
        }

        if (room) {
            /* Off screen, and before the panel's own frame is started: a tiled GPU would otherwise
             * have to save and reload that one in the middle. */
            TIMED(P_ROOM, (room_scene_from(&d, &RSC, RSC_SLOT), room_render(&RSC, t0)));
        }
        gfx_begin();
        gfx_clear(S.wake == W_DIM ? (gfx_rgba){ 0, 0, 0, 1 } : C_INK);
        switch (S.wake == W_DIM ? M_SLEEP : S.mode) {
        case M_BRIDGE: mode_bridge(&d); break;
        case M_LAB: mode_lab(&d); break;
        case M_SPOTLIGHT: mode_spotlight(&d); break;
        case M_NOWPLAYING: mode_nowplaying(&d); break;
        case M_COMPACT: mode_compact(&d); break;
        case M_STAGE: TIMED(P_STAGE, mode_stage(&d)); break;
        case M_HAZE: TIMED(P_HAZE, mode_haze(&d)); break;
        case M_ROOM: TIMED(P_ROOM, mode_room(&d)); break;
        default: mode_sleep(&d); break;
        }
        gfx_end();
        if (want_shot) {
            /* Before the flip, while this frame is still the bound surface. Off the normal path
             * entirely: a flag test a frame, and nothing else until somebody asks. */
            want_shot = 0;
            grab_shot(D.mode.hdisplay, D.mode.vdisplay);
        }
        /* Building and submitting -- everything this program actually decides. The vblank wait
         * inside present() is deliberately OUTSIDE it: waiting for the panel is not work. */
        double draw = now_s() - t0;
        if (!present()) break;
        double tp = now_s();
        S.frames++;
        S.draw_s += draw;
        if (draw * 1000.0 > S.draw_max_ms) S.draw_max_ms = draw * 1000.0;
        /* Late means a frame the PANEL did not get on time: an interval between presents longer
         * than one and a half refreshes. Comparing our own draw time against the period reported
         * 119 late frames in a window measured at 60.1 fps, which is a subtraction against the
         * wrong quantity rather than a fault. */
        double period = 1.0 / (double)(D.mode.vrefresh ? D.mode.vrefresh : 60);
        if (S.last_present > 0.0 && tp - S.last_present > period * 1.5) S.late++;
        if (S.last_present > 0.0) {
            double ms = (tp - S.last_present) * 1000.0;
            S.pi_b[ms < 8 ? 0 : ms < 14 ? 1 : ms < 20 ? 2 : ms < 30 ? 3 : ms < 40 ? 4 : 5]++;
            if (S.pi_min_ms == 0.0 || ms < S.pi_min_ms) S.pi_min_ms = ms;
            if (ms > S.pi_max_ms) S.pi_max_ms = ms;
        }
        S.last_present = tp;
        if (S.wake == W_DIM) usleep(900000);          /* one frame a second is enough for a clock */
    }

    S.quit = 1;
    pthread_join(hk, NULL);
    feed_stop();
    if (D.saved) drmModeFreeCrtc(D.saved);
    gfx_shutdown();
    return 0;
}
