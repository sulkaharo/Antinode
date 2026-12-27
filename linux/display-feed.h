/* What the panel knows about the appliance, and how it finds out.
 *
 * **The panel is a client.** Everything here is a GET. Nothing in this file writes to the
 * appliance, and nothing it returns is cached state the renderer is allowed to push back: the rule
 * that the engine owns its own state and the UI reflects it (CLAUDE.md, "Rendering a view must
 * never write to the appliance") is only worth anything if the client genuinely has no write path,
 * so this one has none.
 *
 * Two streams, because they answer two different questions at two different rates:
 *
 *   /agent/live    NDJSON at 15 Hz -- the spectrum and a stereo block. Meter-rate data.
 *   /api/state     polled -- profile, volume, peaks, faults. Slow data.
 *   /agent/sources polled slowly -- WHAT is playing and WHY it won the bus. This is the one the
 *                  dim/dark ladder keys off, because `arbiter`'s question is "is a WRITER
 *                  streaming", and a level threshold would blank the screen during a quiet
 *                  passage.
 *
 * The live stream is PAUSABLE and the dark stage pauses it. That matters more than it looks:
 * the Python tap on the appliance is reference-counted and stops when its last client goes, so a
 * dark screen must cost nothing rather than merely draw nothing.
 */
#ifndef ANTINODE_DISPLAY_FEED_H
#define ANTINODE_DISPLAY_FEED_H

#include <stdbool.h>
#include "display-constants.h"

#define FEED_BANDS 480                   /* runtime_types.WIRE_BANDS; asserted at startup */
#define FEED_GON AND_GON_FRAMES
#define FEED_OUTS 12                     /* logical outputs the STAGE view can draw */
#define FEED_PROG 8                      /* programme channels: FL FR C LFE RL RR SL SR */

typedef struct {
    /* --- from /agent/live --- */
    bool have_spectrum;                  /* false = silence, which is an explicit "nothing to show" */
    float grid[FEED_BANDS];              /* Hz, log-spaced; sent once at the head of the stream */
    float db[FEED_BANDS];                /* normalised to the 200 Hz - 2 kHz median */
    bool have_stereo;
    float l[FEED_GON], r[FEED_GON];
    double live_age_s;                   /* how long since a frame arrived; > 1 s means the feed is gone */
    /* The STAGE view's speakers, from the live stream's "o" descriptor: LOGICAL output order,
     * names as the routing gives them. Sent only when it changes, so kept across frames. `ang` is
     * NAN for a speaker with no known position; `on` is whether the programme drives it. */
    int n_out;
    char out_name[FEED_OUTS][12];
    float out_ang[FEED_OUTS];
    bool out_sub[FEED_OUTS], out_on[FEED_OUTS];
    float out_w[FEED_OUTS];              /* the dot's BS.1770 weight; 1 when the service sent none */
    /* ...and every frame's levels for them, post-fader dBFS, NAN = that card reported nothing. */
    bool have_outs;
    float out_rms[FEED_OUTS], out_peak[FEED_OUTS];
    /* The PROGRAMME's channels, from the "p" descriptor: the source as it arrives, before routing
     * and correction. kind: 0 front, 1 centre, 2 LFE, 3 surround (remote_telemetry.KIND_*). */
    int n_prog;
    char prog_name[FEED_PROG][12];
    float prog_ang[FEED_PROG];
    int prog_kind[FEED_PROG];
    bool prog_on[FEED_PROG];
    /* Dialogue readout: programme centre and surround power, dBFS, NAN when not applicable. */
    float dlg_c, dlg_s;
    /* HAZE: band power per programme channel, dBFS, only on a stream opened with ?haze=1. */
    bool have_haze;
    float haze[FEED_PROG][AND_HAZE_BANDS];

    /* --- from /api/state --- */
    /* `running` is a STRING there -- "corrected", "passthrough", or empty when stopped -- and it
     * was read with a boolean parser, which matched neither "true" nor "false" and so left the
     * field at its default. The panel said "engaged, stopped" while the room was playing. */
    bool running;
    char run_mode[32];
    char profile[96];
    double volume_db;
    double out_peak_db;                  /* max playback_peak: what is leaving for the speakers */
    double in_peak_db;                   /* max capture: what arrived from the programme */
    long clipped;
    char problem[220];                   /* the FIRST path problem, empty when there are none */

    /* --- from /agent/sources --- */
    bool source_active;                  /* a WRITER is streaming. The ladder keys off THIS */
    char source[64];
    char why[200];

    /* --- from /api/state's programme block --- */
    char playing_layout[16];             /* "2.0" -- what is actually being driven */
    char full_layout[16];                /* "5.1" -- what the routing has */
    bool narrowed;
} feed_snapshot;

bool feed_start(const char *host, int port);
void feed_stop(void);

/* A consistent copy, taken under the lock. Called once per frame; never call the getters below
 * expecting them to agree with a snapshot taken separately. */
void feed_snapshot_get(feed_snapshot *out);

/* The dark stage calls feed_live(false), which closes the stream so the appliance's tap stops. */
void feed_live(bool want);
/* Ask for the HAZE spectra. A change reconnects the live stream with or without `?haze=1`, so the
 * appliance computes the per-channel transforms only while the view is on screen. */
void feed_live_haze(bool want);

/* Status polling costs real CPU on the appliance -- /api/state was once 30 per cent of a core at
 * 4 Hz, and although the expensive line in it is cached now, the cost is NOT measured on this
 * hardware yet (docs/display-plan.md section 12, item 6). So the renderer asks for the rate it
 * actually needs: fast while a meter is on screen, slow otherwise. */
void feed_status_rate(double hz);

/* Counters for the housekeeping tick. `gap_*` are the inter-arrival buckets of the LIVE stream:
 * timing the INPUT rather than our own state is what turns "the picture stutters" into "the feed
 * stalls", and it is the lesson spdif-out cost a day to learn. */
typedef struct {
    unsigned long frames, reconnects, parse_errors, status_polls, status_errors;
    unsigned long no_levels;             /* live frames that carried no per-output levels */
    unsigned long gap_lt50, gap_lt100, gap_lt200, gap_lt500, gap_ge500;
    double gap_max_ms;
} feed_counters;
void feed_counters_take(feed_counters *out);   /* reads and resets */

#endif
