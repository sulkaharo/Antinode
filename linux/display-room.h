/* The ROOM view's 3D pass: a dot floor the speakers ripple, speaker towers, and STAGE's polygon,
 * dot and trail laid on that floor.
 *
 * It draws into its own off-screen HDR target, adds glow, and is then laid onto the panel as one
 * quad through display-gfx.c's matrix, so the panel's rotation has one owner. It decides nothing
 * about the appliance: antinode-display.c fills in a `room_scene` from what the service sent.
 *
 * World units: the listener at the origin, speakers on a circle of ROOM_R, x right, z towards the
 * BACK of the room, y up. Colours arrive as the palette's sRGB. */
#ifndef ANTINODE_DISPLAY_ROOM_H
#define ANTINODE_DISPLAY_ROOM_H

#include <stdbool.h>
#include "display-gfx.h"
#include "display-room-math.h"

#define ROOM_R 5.0f

typedef struct {
    float x, z;
    bool sub, on;
    gfx_rgba col;
    float level;                         /* 0..1, the measured output */
    float band[ROOM_BANDS];              /* 0..1 */
    gfx_rgba band_col[ROOM_BANDS];
    float env[3];                        /* 0..1: what bass, mid and treble send across the floor */
} room_spk;

typedef struct {
    int n;
    room_spk spk[ROOM_SPK];
    bool phantom_c;                      /* no speaker dead ahead */
    int n_poly;
    float poly[ROOM_SPK][2];
    bool have_dot;
    float dot[2], focus;
    int n_trail;
    float trail[45][2];
    int n_ring;
    struct { float x, z, u, a; gfx_rgba col; } ring[16];
    gfx_rgba accent, line, text;
} room_scene;

/* Builds everything the frame needs, including one trial frame. False, with the reason on stderr,
 * when this GPU cannot do it; the rest of the display then carries on without the view. */
bool room_init(int fb_w, int fb_h);
bool room_ok(void);
void room_render(const room_scene *s, double t);        /* off screen; before gfx_begin */
void room_composite(void);                              /* onto the panel; first thing drawn */
void room_project(float x, float y, float z, float *sx, float *sy);   /* logical pixels */

/* Reads and resets: columns of ripple history written, and times the clock jumped past the ring. */
void room_counters_take(unsigned long *cols, unsigned long *gaps);

#endif
