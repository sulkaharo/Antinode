/* The parts of the ROOM view that are arithmetic and not drawing, kept apart from GL so
 * tests/test_room.py can compile and run them. */
#ifndef ANTINODE_DISPLAY_ROOM_MATH_H
#define ANTINODE_DISPLAY_ROOM_MATH_H

#include <math.h>
#include <stdbool.h>
#include "display-constants.h"

#define ROOM_SPK 12                      /* FEED_OUTS; asserted in antinode-display.c */
#define ROOM_PROG 8                      /* FEED_PROG */
#define ROOM_BANDS AND_HAZE_BANDS
#define ROOM_SUB_BANDS 8                 /* 24 bands over three decades: the first 8 are 20-200 Hz */
#define ROOM_COLS 512                    /* ripple history: 8.5 s at ... */
#define ROOM_COL_HZ 60                   /* ...60 columns a second */
#define ROOM_WRAP_S ((double)ROOM_COLS / ROOM_COL_HZ)
/* The two waves, in WHOLE cycles per wrap of that ring, so the field is seamless when the
 * shader's clock wraps. 21 and 63 are 2.5 and 7.4 Hz. */
#define ROOM_W_LO_CYCLES 21
#define ROOM_W_MID_CYCLES 63

/* How much of each programme channel's spectrum shapes each speaker's tower.
 *
 * This is a PICTURE, not the routing: the service owns the routing and sends no output spectrum. A
 * channel shapes the driven speaker at its own angle; one with no speaker there is shared between
 * its two neighbours by angle, so a phantom centre lights both fronts. Subs take every channel,
 * and room_bands keeps only their bass. An undriven speaker gets nothing. */
static inline void room_weights(int np, const float *pa, const int *pk, const bool *pon,
                                int no, const float *oa, const bool *sub, const bool *on,
                                float w[ROOM_SPK][ROOM_PROG])
{
    for (int i = 0; i < ROOM_SPK; i++)
        for (int p = 0; p < ROOM_PROG; p++) w[i][p] = 0.0f;
    for (int p = 0; p < np && p < ROOM_PROG; p++) {
        if (!pon[p]) continue;
        for (int i = 0; i < no && i < ROOM_SPK; i++)
            if (sub[i] && on[i]) w[i][p] = 1.0f;
        if (pk[p] == 2 || pa[p] != pa[p]) continue;             /* the LFE belongs to the subs */
        int l = -1, r = -1;
        float dl = 1e9f, dr = 1e9f;
        for (int i = 0; i < no && i < ROOM_SPK; i++) {
            if (!on[i] || sub[i] || oa[i] != oa[i]) continue;
            float cw = fmodf(oa[i] - pa[p] + 720.0f, 360.0f);   /* clockwise from the channel */
            float cc = fmodf(360.0f - cw, 360.0f);
            if (cw < dr) { dr = cw; r = i; }
            if (cc < dl) { dl = cc; l = i; }
        }
        if (l < 0 || r < 0) continue;
        if (l == r || dl < 5.0f) w[l][p] = 1.0f;
        else if (dr < 5.0f) w[r][p] = 1.0f;
        else { w[l][p] = dr / (dl + dr); w[r][p] = dl / (dl + dr); }
    }
}

/* One tower: dBFS per band, summing to `rms`, the speaker's MEASURED output. `hz` only decides how
 * that is split. False when there is a level and no spectrum to split it by. */
static inline bool room_bands(float rms, const float *w, float hz[][ROOM_BANDS], bool sub, float *out)
{
    float pw[ROOM_BANDS], sum = 0.0f;
    int n = sub ? ROOM_SUB_BANDS : ROOM_BANDS;
    for (int b = 0; b < ROOM_BANDS; b++) {
        pw[b] = 0.0f;
        out[b] = -120.0f;
        for (int p = 0; b < n && p < ROOM_PROG; p++)
            if (w[p] > 0.0f && hz[p][b] > -110.0f) pw[b] += w[p] * powf(10.0f, hz[p][b] / 10.0f);
        sum += pw[b];
    }
    if (!(rms > -90.0f)) return true;                           /* silent, or no reading: dark */
    if (sum <= 0.0f) return false;
    for (int b = 0; b < n; b++)
        if (pw[b] > 0.0f) out[b] = fmaxf(-120.0f, rms + 10.0f * log10f(pw[b] / sum));
    return true;
}

/* How many columns of ripple history are due at time `t`: by the clock, whatever the frame rate. */
typedef struct { bool started; long long col; } room_clock;

static inline int room_columns(room_clock *c, double t, bool *gap)
{
    long long now = (long long)floor(t * ROOM_COL_HZ), n = c->started ? now - c->col : ROOM_COLS;
    *gap = c->started && n > ROOM_COLS;
    c->started = true;
    c->col = now;
    return n < 0 ? 0 : n > ROOM_COLS ? ROOM_COLS : (int)n;
}

/* Where in the ring the column `back` columns ago lives. Never negative, also just after boot. */
static inline int room_slot(const room_clock *c, int back)
{
    return (int)(((c->col - back) % ROOM_COLS + ROOM_COLS) % ROOM_COLS);
}

#endif
