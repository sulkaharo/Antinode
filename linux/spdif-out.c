/*
 * spdif-out -- write decoded PCM onto an ALSA cable, reconciling the TV's clock with the Pi's.
 *
 * Reads interleaved S16_LE on stdin (ffmpeg's output) and writes an ALSA device, with an
 * asynchronous sample-rate converter between them driven by a filtered PI loop on buffer depth.
 *
 * WHY THIS EXISTS RATHER THAN `aplay`.
 *
 * The TV's S/PDIF crystal and the Pi's are independent, and this is the last point in the chain
 * where the difference between them is still measurable: after the write the samples are in a
 * timer-driven snd-aloop cable and the TV's rate is gone. `aplay` copies 1:1, so the error
 * accumulates until the ring wraps -- about every 17 minutes at 100 ppm on a 100 ms buffer, with
 * lip-sync wandering by the buffer depth in between. Nothing downstream can recover it: CamillaDSP's
 * servo compares the cable against the DAC, and snd-aloop's `PCM Rate Shift` retimes the cable,
 * which is already the Pi's side of the boundary.
 *
 * WHAT IT MAY NOT DO. Not one dropped or inserted sample as a means of correction. 100 ppm applied
 * by dropping frames is about five clicks a second; applied by resampling it is inaudible.
 *
 * THE OPERATING RANGE, STATED FIRST, BECAUSE IT SIZES EVERYTHING BELOW. Two nominally-48 kHz
 * consumer crystals differ by tens of ppm; +/-200 ppm covers it with room to spare. That is the
 * disturbance this loop is built for. It is NOT built to acquire thousands of ppm, and it should
 * not be: an earlier version grew a whole feed-forward frequency estimator to survive a test that
 * clocked the input 2660 ppm off, which is twenty-five times anything real. Four rounds of bugs
 * later, all of them in that estimator rather than in the product, the estimator came out again.
 * Sources outside +/-500 ppm hit the clamp and are reported rather than tracked. See CLAUDE.md,
 * "A run of layered errors means the design is wrong".
 *
 * THE LOOP. The error is the ring's depth: if the TV is fast the ring grows and we must consume
 * more input per output frame, which is a LOWER ratio (libsamplerate's ratio is output/input).
 * Linearising about ratio 1,
 *
 *     e'' = -R*KP*e' - (R*KI)*e ,  R = 48000 frames/s,
 *
 * so KP sets the damping and KI the natural frequency. **The integrator accumulates in SECONDS,
 * not in blocks.** Written the obvious way -- `integ += e` once per block -- the natural frequency
 * is proportional to 1/sqrt(block period), so changing `--period` silently changes the damping:
 * dropping the period from 1024 to 256 frames would double omega_n and halve zeta to 0.5. A
 * controller specified in continuous time and then discretised has no such hidden coupling.
 * Worth doing on paper rather than by feel:
 * the first gains here were KP=4e-7, KI=2e-8, which is zeta = 0.045 -- 87% overshoot and a
 * 30-second oscillation taking seven minutes to settle. That is not a stability curiosity, it is
 * audible slow wow, the exact fault an ASRC exists to prevent.
 *
 * THE PHASE DETECTOR IS FILTERED, AND THAT IS NOT OPTIONAL EITHER. Measured on this appliance from
 * the real TV, 250 steady-state reads: ffmpeg writes **1536 frames every 32.4 ms**, worst gap
 * 52.2 ms. So the raw fill carries a +/-768-frame sawtooth at 30.8 Hz. KP alone would turn that
 * into some 1500 ppm of ratio modulation at 30.8 Hz -- squarely in the band the ear hears as
 * roughness. Two things suppress it: fill is accumulated over the whole block rather than sampled
 * once (a boxcar, whose nulls sit exactly where a once-per-block sample would alias the sawtooth's
 * harmonics down to DC), and then a one-pole at tau = 2 s. The pole sits far enough above the
 * loop's own 0.15 rad/s to barely move the damping. Every DLL of this shape has this filter; the
 * first version here had neither, and no meter in the chain would have shown what it was doing.
 *
 * That same measurement sizes the ring. To never starve, the target must cover half the sawtooth
 * (768 frames) plus the worst late arrival (52.2 - 32.4 ms = 950 frames): about 1718. 2048 frames,
 * 43 ms, is that with margin -- and is a measurement rather than a guess, which the 1536 it
 * replaced was not.
 *
 * THE PULL CALLBACK NEVER RETURNS 0, AND NEVER BLOCKS. Two separate findings, one line of code.
 *
 * Returning 0 from a libsamplerate callback means end of stream -- permanently, and destructively.
 * Measured against libsamplerate 0.2.2 with a six-block probe: after the callback returns 0 once,
 * the call it is in completes normally (1024 frames, error 0), and then the NEXT src_callback_read
 * never returns at all. It does not call the callback again either; it spins inside the sinc
 * converter forever. An earlier version returned 0 on a momentarily empty ring and had a recovery
 * path for it, and that path was unreachable -- the symptom was this program pegging a core at
 * 98.8% while its reader thread stopped draining stdin, which overran arecord's capture ring two
 * stages upstream.
 *
 * The obvious repair -- wait for frames instead -- is also wrong, and measured so: blocking inside
 * the callback stalls the ALSA writer, so every input hiccup became a cable underrun, 61 to 77
 * xruns per ten seconds with the loop pinned to its clamp. The writer must run unconditionally.
 *
 * So on an empty ring the callback returns SILENCE and says it did. The SRC and the ALSA writer
 * keep their cadence through any stall, the cable downstream never sees an xrun, and the dropout is
 * counted and reported rather than converted into a clock error.
 *
 * OUT OF LOCK IS THE REGIME THAT MATTERS, not in lock. In lock a +/-200 ppm crystal pair produces a
 * 24-frame excursion, which is a non-problem. What happens every evening is the other thing: ffmpeg
 * re-probing a format change, a pause burst, the TV switching source. Those present a phase step of
 * most of the ring, and no choice of gain walks that back in less than half a minute. A slow loop
 * cannot serve both regimes, so it does not try -- ACQUIRE re-centres the buffer outright while the
 * stream is silent anyway, and LOCKED runs the PI. Dropping frames is forbidden as a means of
 * CORRECTION; re-centring during a dropout is not correction, it is discarding audio that is
 * already gone.
 *
 * Build: gcc -O2 -o spdif-out spdif-out.c -lasound -lsamplerate -lpthread
 */
#include <alsa/asoundlib.h>
#include <pthread.h>
#include <stdatomic.h>
#include <samplerate.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <time.h>

static unsigned RATE = 48000;
static unsigned CH = 6;
static const char *DEV = "plughw:Loopback2,0,1";
/* Frames per ALSA write. Must be a small fraction of the ALSA ring: with a 40 ms (1920-frame)
 * buffer, writing 1024 at a time leaves under two periods of room and nearly every write lands on
 * a nearly-full ring -- measured at 77 xruns per 10 seconds, with the loop pinned to its clamp.
 * 128 frames is 2.7 ms, giving eleven periods of room in a 30 ms ring -- and the finer the write
 * granularity, the less of the lip-sync budget the ALSA side needs in the first place. */
static unsigned PERIOD = 128;
/* Sized for lip-sync, not for comfort. This program only ever carries the TV, and the TOSLINK path
 * is the surround path, so its audio has to stay with the picture -- see AGENTS.md's invariant.
 * Broadcast practice puts detectable lag near 100-125 ms and objectionable near 185 ms, and the
 * TV's own video processing spends part of that before this chain starts. Everything upstream
 * (PIO period ~10 ms, ffmpeg's 1536-frame AC-3 block ~32 ms) and downstream (antinode-tee,
 * CamillaDSP) is charged to the same budget, so this stage keeps its own share small. */
/* The ALSA ring only has to cover scheduler jitter now, not input stalls -- the callback returns
 * silence rather than blocking, so a stalled source never reaches the writer's cadence. */
static unsigned BUFFER_US = 30000;      /* primed half full: 15 ms of slack for scheduler jitter,
                                         * and >= 4 write periods, which the check below enforces */
static unsigned TARGET_MS = 43;         /* 2048 frames: see the sizing note above */
static const char *TAP_DEV = NULL;      /* --tap: a sibling cable for the spectrum and the meter */
static int verbose = 0;

/* The ring holds decoded frames waiting for the SRC. Target 4096 frames = 85 ms, comfortably over
 * two AC-3 frames, so the loop sees clock drift rather than ffmpeg's block quantisation.
 *
 * A power of two, and the fill arithmetic relies on it: size_t wraps modulo 2^64, a multiple of
 * 8192, so head-minus-tail stays correct across the wrap. */
#define RING_FRAMES 8192
#define MAX_CH 8
static float ring[RING_FRAMES * MAX_CH];
static size_t ring_head, ring_tail;     /* free-running frame counters */
static pthread_mutex_t ring_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ring_cv = PTHREAD_COND_INITIALIZER;
static int input_eof = 0, output_done = 0;

/* ---- arrival gaps: WHEN did the input stop, and for how long -------------------------------------
 *
 * The ring's fill tells you it emptied. It cannot tell you why, and for weeks that has been the
 * whole difficulty: `spdif-out` reports "fill 0..4352, 8 dropouts" and the honest reading of that is
 * "something upstream went quiet", with no way to say which stage or for how long.
 *
 * Measured over an hour on the classic path: 28% of ten-second windows contain dropouts, the loop
 * re-acquires 94 times an hour, and the ratio wanders -903..+100 ppm against a design range of
 * +/-200. The owner can hear it. The arithmetic says the ring drains at 48 frames/ms, so a target of
 * 2064 reaching zero means roughly 50-65 ms with nothing arriving, about every 30 seconds.
 *
 * So the reader times its own `fread`s. That converts a swinging buffer into a timestamped stall,
 * which is the difference between a symptom and a thing you can bisect: point the same measurement
 * at the decoder's output and at ffmpeg's and the stage that owns the gap is the one that stops
 * having it. Buckets rather than percentiles, because they cost one comparison and answer the only
 * question anyone asks -- how long, and how often. */
static _Atomic long gap_n, gap_lt5, gap_5_20, gap_20_50, gap_50_100, gap_100p, gap_max_us;
static _Atomic long gap_worst_at;      /* seconds into the run, so a log line can be lined up */

static size_t ring_fill(void) { return ring_head - ring_tail; }

/* ---- the visualisation tap ---------------------------------------------------------------------
 *
 * A SECOND cable carrying exactly what goes to the engine, so the live spectrum and the bus meter
 * keep working on the direct path -- where there is no `antinode-tee` and therefore no fan-outs.
 *
 * It is a SIBLING write, not a hop: the audio path is still one cable deep, and the tap costs it no
 * latency at all. What the tap must never do is cost it TIME, which is why the samples go through a
 * ring to a thread of their own rather than being written from the loop that has the deadline. The
 * audio thread's whole involvement is a `trylock` and a `memcpy`: if the tap thread happens to hold
 * the lock, the block is dropped and counted, and the deadline is never at the mercy of an ALSA
 * write to a device some visualiser may have stopped reading.
 *
 * That discipline is `antinode-tee`'s, and it was bought there: a consumer that has refused several
 * blocks in a row is not momentarily late, it is gone, and waiting on it spends time belonging to
 * the consumers that are still listening. Here the rule is simpler because the tap has no siblings
 * to protect -- it is best-effort, always, and the counter is the honest part.
 *
 * Why the samples come from HERE rather than from CamillaDSP's own level API, which would need no
 * cable at all: the engine can only report on channels its pipeline consumes, so an input the
 * current mixer does not route reads exact digital zero however loud it really is. Steering the
 * format follower off that is circular -- narrowing the mixer erases the evidence needed to widen
 * it again -- and it stranded this appliance in 2.1 with a 5.1 film playing. The meter needs the
 * SOURCE, before the mixer, which is what this cable carries. */
#define TAP_FRAMES 8192
static short *tap_ring;
static size_t tap_head, tap_tail;
static pthread_mutex_t tap_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t tap_cv = PTHREAD_COND_INITIALIZER;
static snd_pcm_t *tap_pcm;

/* ---- the pipe sink: the engine captures this instead of a loopback cable ------------------
 *
 * With `--pcm-out PATH` the corrected-side output goes to a FIFO that CamillaDSP reads as a
 * `RawFile` capture, and the snd-aloop cable disappears. Measured on the appliance, that cable's
 * two ends held 26.0 + 20.0 ms of audio and did no audio work at all: it existed only to connect
 * two processes.
 *
 * It also removes a rate adapter. With a cable there are three clocks and two adapters -- this
 * ASRC for TV->cable, and CamillaDSP's `enable_rate_adjust` for cable->DAC. A pipe has no clock of
 * its own, so CamillaDSP is pulled by the DAC and this ASRC reconciles TV->DAC directly. One
 * adapter, which is what CLAUDE.md's clock-domain rule asks for rather than a concession to speed.
 *
 * THE INVARIANT THAT BECOMES LOAD-BEARING: this program emits SILENCE rather than blocking when
 * its ring runs dry. With an ALSA sink that merely kept the device fed; with a pipe it is what
 * stops a starved decoder from blocking the engine straight into a playback xrun. Do not "fix"
 * the silence path into a wait.
 */
static int pcm_fd = -1;            /* the FIFO, when --pcm-out was given */
static const char *PCM_OUT;
static int pcm_out_errno;   /* set on the audio thread, reported off it */
static _Atomic long tap_dropped;      /* frames the audio thread could not hand over */
static _Atomic long tap_lost;         /* frames the tap thread could not place */

static void *tap_writer(void *unused)
{
    (void)unused;
    short *buf = malloc(sizeof(short) * 1024 * MAX_CH);
    if (!buf) return NULL;
    /* A consumer that has gone away must not become a busy loop: after this many consecutive
     * failures the tap sleeps before trying again, so a stopped visualiser costs nothing. */
    int fails = 0;
    while (!output_done) {
        pthread_mutex_lock(&tap_lock);
        while (tap_head == tap_tail && !output_done)
            pthread_cond_wait(&tap_cv, &tap_lock);
        size_t have = tap_head - tap_tail;
        size_t n = have > 1024 ? 1024 : have;
        for (size_t i = 0; i < n; i++)
            memcpy(buf + i * CH, tap_ring + ((tap_tail + i) % TAP_FRAMES) * CH,
                   CH * sizeof(short));
        tap_tail += n;
        pthread_mutex_unlock(&tap_lock);
        if (!n) continue;

        snd_pcm_sframes_t w = snd_pcm_writei(tap_pcm, buf, (snd_pcm_uframes_t)n);
        if (w < 0) {
            w = snd_pcm_recover(tap_pcm, (int)w, 1 /*silent*/);
            atomic_fetch_add(&tap_lost, (long)n);
            if (w < 0 && ++fails > 8) {
                struct timespec ts = { .tv_sec = 1, .tv_nsec = 0 };
                nanosleep(&ts, NULL);
                fails = 0;
            }
        } else {
            fails = 0;
            if ((size_t)w < n) atomic_fetch_add(&tap_lost, (long)(n - (size_t)w));
        }
    }
    free(buf);
    return NULL;
}

/* Called from the AUDIO thread. Never blocks: a trylock, a copy, and out. */
static void tap_offer(const short *frames, long n)
{
    if (!tap_pcm) return;
    if (pthread_mutex_trylock(&tap_lock) != 0) {   /* the tap thread has it; this block is not worth waiting for */
        atomic_fetch_add(&tap_dropped, n);
        return;
    }
    size_t space = TAP_FRAMES - 1 - (tap_head - tap_tail);
    size_t put = (size_t)n < space ? (size_t)n : space;
    for (size_t i = 0; i < put; i++)
        memcpy(tap_ring + ((tap_head + i) % TAP_FRAMES) * CH, frames + i * CH,
               CH * sizeof(short));
    tap_head += put;
    if (put < (size_t)n) atomic_fetch_add(&tap_dropped, (long)((size_t)n - put));
    pthread_cond_signal(&tap_cv);
    pthread_mutex_unlock(&tap_lock);
}

/* Fill accumulated over a block rather than sampled once at its edge. A single sample per block
 * aliases the arrival sawtooth's harmonics -- some of them down to within the loop's own bandwidth,
 * where no amount of low-pass filtering can separate them from drift. Averaging over the block is a
 * boxcar whose nulls land exactly on those components. Call with ring_lock held. */
static double fill_accum = 0.0;
static long fill_count = 0;
static void fill_sample(void) { fill_accum += (double)ring_fill(); fill_count++; }

/* Reader thread: stdin -> ring. Kept off the ALSA thread so a stall upstream -- ffmpeg re-probing
 * after the TV changes format, say -- cannot make us miss a period deadline. It shows up instead as
 * the ring draining, which is what the loop is built to see.
 *
 * When the ring is FULL the reader waits rather than dropping. Dropping would be a silent hole in
 * the audio to fix a problem the loop is already correcting; waiting applies backpressure up the
 * pipe for a few milliseconds while the loop drains the ring back to target. */
static void *reader(void *unused)
{
    (void)unused;
    static short buf[1024 * MAX_CH];
    struct timespec prev, now, t0;
    int have_prev = 0;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (;;) {
        /* 256 frames rather than 1024: a finer feed into the ring, and NOT a fix for anything.
         *
         * **The comment that was here claimed it removed the long input gaps. It does not, and the
         * measurement that said so was invalid.** Three gapmeter runs of 400 reads each at 4096,
         * 1024 and 256 bytes showed 14, 3 and 0 long gaps -- but 400 reads at those sizes span 8.5,
         * 2.1 and 0.53 seconds, so they were counts over unequal durations. The RATE is the same in
         * all three, about 1.5 a second, and the shortest run simply did not last long enough to
         * see one. Confirmed live within a minute of shipping it: at 256 frames the reader does
         * four times as many reads and logs the SAME 218 waits and 16 long waits per ten seconds.
         *
         * Comparing counts over unequal windows, in a session that had already been burned four
         * times by single-window comparisons. Kept only because a smaller read feeds the ring more
         * evenly and costs one lock per two output blocks, which is cheap and mildly good.
         *
         * What is actually known about the long gaps, so the next attempt starts further along:
         * they arrive ~1.6 times a second at 50-100 ms; the capture stage is clean at exactly its
         * 10.7 ms DMA period; ffmpeg is not the cause (the decoder's own output already has them);
         * and pinning the decoder to an isolated core and giving it SCHED_FIFO changes nothing.
         * There are ~23.4 wait events a second whatever the read size, which is one per ~2050
         * frames of audio -- and nothing in the chain is known to deliver in 2050-frame units. That
         * number is the next thread to pull. */
        size_t got = fread(buf, CH * sizeof(short), 256, stdin);
        clock_gettime(CLOCK_MONOTONIC, &now);
        if (have_prev) {
            long us = (now.tv_sec - prev.tv_sec) * 1000000L
                    + (now.tv_nsec - prev.tv_nsec) / 1000L;
            atomic_fetch_add(&gap_n, 1);
            if (us < 5000) atomic_fetch_add(&gap_lt5, 1);
            else if (us < 20000) atomic_fetch_add(&gap_5_20, 1);
            else if (us < 50000) atomic_fetch_add(&gap_20_50, 1);
            else if (us < 100000) atomic_fetch_add(&gap_50_100, 1);
            else atomic_fetch_add(&gap_100p, 1);
            if (us > atomic_load(&gap_max_us)) {
                atomic_store(&gap_max_us, us);
                atomic_store(&gap_worst_at, (long)(now.tv_sec - t0.tv_sec));
            }
        }
        prev = now;
        have_prev = 1;
        if (got == 0) {
            pthread_mutex_lock(&ring_lock);
            input_eof = 1;
            pthread_cond_broadcast(&ring_cv);
            pthread_mutex_unlock(&ring_lock);
            return NULL;
        }
        pthread_mutex_lock(&ring_lock);
        for (size_t i = 0; i < got; i++) {
            while (ring_fill() >= RING_FRAMES - 1 && !output_done)
                pthread_cond_wait(&ring_cv, &ring_lock);
            if (output_done) { pthread_mutex_unlock(&ring_lock); return NULL; }
            src_short_to_float_array(buf + i * CH, ring + (ring_head % RING_FRAMES) * CH, (int)CH);
            ring_head++;
        }
        fill_sample();
        pthread_cond_broadcast(&ring_cv);
        pthread_mutex_unlock(&ring_lock);
    }
}

/* libsamplerate pulls input through this. It waits for at least one frame and returns 0 ONLY at
 * genuine end of input -- see the header: a mid-stream 0 hangs the library on the following call.
 *
 * How long it waited is reported back, because the controller must tell apart two situations that
 * both look like an empty ring. Sub-millisecond waits mean the TV is running slower than the cable,
 * which is exactly the error this loop exists to correct. Hundreds of milliseconds mean the source
 * stopped -- the TV muted, ffmpeg re-probing a format change -- and integrating through that would
 * wind the loop up against a drought and then unwind it in the listener's ears. */
struct pull_state { float *chunk; long chunk_frames; long silence; };

static long src_pull(void *cb_data, float **data)
{
    struct pull_state *ps = cb_data;
    pthread_mutex_lock(&ring_lock);
    fill_sample();
    size_t avail = ring_fill();
    long n = (long)(avail < (size_t)ps->chunk_frames ? avail : (size_t)ps->chunk_frames);
    for (long i = 0; i < n; i++) {
        memcpy(ps->chunk + i * CH, ring + (ring_tail % RING_FRAMES) * CH, CH * sizeof(float));
        ring_tail++;
    }
    pthread_cond_broadcast(&ring_cv);
    pthread_mutex_unlock(&ring_lock);

    /* A SHORT read is normal and fine -- libsamplerate simply calls back again. Only a genuinely
     * EMPTY ring needs manufactured silence, and then the whole chunk of it: never 0, which ends
     * the stream and hangs the next call, and never a wait, which stalls the ALSA writer and
     * underruns the cable.
     *
     * Padding a short read instead of returning it is a real bug and was measured as one: topping
     * every partial chunk up to 256 frames injected silence whenever the ring dipped below that,
     * which was 1216 blocks in ten seconds -- a third of them -- and kept the loop permanently in
     * ACQUIRE. The ring had frames; this function was throwing them away. */
    if (n == 0) {
        memset(ps->chunk, 0, (size_t)ps->chunk_frames * CH * sizeof(float));
        ps->silence += ps->chunk_frames;
        n = ps->chunk_frames;
    }
    *data = ps->chunk;
    return n;
}

/* ---- reporting, OFF the audio thread ---------------------------------------------------------
 *
 * The write loop must touch nothing but ALSA. `fprintf(stderr)` from inside it is a syscall plus a
 * journald IPC round trip whose cost depends on how busy journald is, and this loop has a 2.7 ms
 * deadline. `antinode-tee` already paid for this lesson: its copy loop logged and stat()ed once a
 * second, and its xruns arrived at exactly that cadence.
 *
 * Worth being precise about the storage, because it is easy to blame the wrong thing: on this
 * appliance `/tmp` and `/dev/shm` are both tmpfs and journald is `Storage=volatile`, so these lines
 * reach RAM and not the SD card. The syscall and the IPC round trip are the cost here, not
 * wear-levelling -- but the rule is the same either way, and a machine whose journald fell back to
 * `Storage=auto` would be writing to an SD card with a 37 ms average device time from the audio
 * path. Do not rely on the deployment to make this safe.
 *
 * The audio thread only ever updates counters under a short mutex -- no syscall, no allocation --
 * so the worst the logger can do is delay a REPORT rather than the programme.
 */
struct stats {
    long blocks, dropouts, unlocks, recentred, xruns;
    size_t fill, fill_min, fill_max, target;
    double ratio, ratio_min, ratio_max, e_filt, ef_min, ef_max;
    int locked;
};
static struct stats g_st;
static pthread_mutex_t stats_lock = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int g_running = 1;

static void *reporter(void *unused)
{
    (void)unused;
    while (atomic_load(&g_running)) {
        struct timespec ts = { .tv_sec = 10, .tv_nsec = 0 };
        nanosleep(&ts, NULL);
        if (!atomic_load(&g_running)) break;

        struct stats w;
        pthread_mutex_lock(&stats_lock);
        w = g_st;
        /* Reset the window, not the totals: a min/max means nothing without the window it spans. */
        g_st.dropouts = g_st.unlocks = g_st.recentred = g_st.xruns = 0;
        g_st.fill_min = g_st.fill_max = g_st.fill;
        g_st.ratio_min = g_st.ratio_max = g_st.ratio;
        g_st.ef_min = g_st.ef_max = g_st.e_filt;
        pthread_mutex_unlock(&stats_lock);
        if (w.blocks == 0) continue;

        fprintf(stderr, "spdif-out: %s, fill %zu (%zu..%zu) of %zu, ratio %+.1f ppm (span %.1f), "
                        "%ld dropout(s), %ld unlock(s), %ld recentre(s), %ld xrun(s) in 10s\n",
                w.locked ? "locked" : "ACQUIRING", w.fill, w.fill_min, w.fill_max, w.target,
                (w.ratio - 1.0) * 1e6, (w.ratio_max - w.ratio_min) * 1e6,
                w.dropouts, w.unlocks, w.recentred, w.xruns);
        fprintf(stderr, "spdif-out:   filtered error %+.0f frames (%+.0f..%+.0f)\n",
                w.e_filt, w.ef_min, w.ef_max);
        long n = atomic_exchange(&gap_n, 0);
        if (n) {
            long a = atomic_exchange(&gap_lt5, 0), b = atomic_exchange(&gap_5_20, 0);
            long cc = atomic_exchange(&gap_20_50, 0), dd = atomic_exchange(&gap_50_100, 0);
            long e = atomic_exchange(&gap_100p, 0);
            long mx = atomic_exchange(&gap_max_us, 0), at = atomic_load(&gap_worst_at);
            /* WHAT THE RING ACTUALLY HAS TO COVER, which is not the worst gap.
             *
             * A first version of this line printed `target - worst gap` and called it margin. That
             * is wrong, and wrong in the direction that stops you lowering the target: at 43 ms
             * against a 47.3 ms worst gap it reported -4 while the stream in fact had headroom and
             * was dropping nothing.
             *
             * The decoder emits one AC-3 frame -- 1536 frames, 32 ms -- as a LUMP, because that is
             * when the data exists. So most of that "gap" is the block period itself, not lateness:
             * of 1872 reads in ten seconds, the 234 in the 20-50 ms bucket are ~75% of the 312
             * blocks that arrived. Treating the block cadence as a transport tail is what made a
             * USB fix look like it would buy milliseconds; it will not.
             *
             * The ring has to hold half a block of sawtooth, plus however late a block actually
             * ran, plus margin:
             *
             *     target >= 768 frames + (worst gap - 32 ms) x 48 + margin
             *
             * which is the sizing the header of this file already derives. Printed as the TROUGH,
             * because the trough is what a sample experiences and what reaching zero means.
             *
             * `fill_min` on the line above is the ground truth and always was; this is the
             * arithmetic that says how far the target can be lowered before fill_min matters. */
            double late_ms = (mx / 1000.0) - 32.0; if (late_ms < 0) late_ms = 0;
            double trough_ms = (double)TARGET_MS - 16.0 - late_ms;
            fprintf(stderr, "spdif-out:   ring: target %u ms - 16 ms block sawtooth - %.1f ms "
                            "lateness = %.1f ms trough%s\n",
                    TARGET_MS, late_ms, trough_ms,
                    trough_ms < 5.0 ? "   <- under 5 ms; lower the target no further" : "");
            fprintf(stderr, "spdif-out:   input gaps of %ld reads: <5ms %ld, 5-20 %ld, 20-50 %ld, "
                            "50-100 %ld, >100 %ld; worst %.1f ms at t+%lds\n",
                    n, a, b, cc, dd, e, mx / 1000.0, at);
        }
        long td = atomic_exchange(&tap_dropped, 0), tl = atomic_exchange(&tap_lost, 0);
        if (td || tl)
            fprintf(stderr, "spdif-out:   tap best-effort: %ld frame(s) not offered, %ld not placed"
                            " -- the visualisation missed them, the audio did not\n", td, tl);
    }
    return NULL;
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--device") && i + 1 < argc) DEV = argv[++i];
        else if (!strcmp(argv[i], "--rate") && i + 1 < argc) RATE = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--channels") && i + 1 < argc) CH = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--pcm-out") && i + 1 < argc) PCM_OUT = argv[++i];
        else if (!strcmp(argv[i], "--period") && i + 1 < argc) PERIOD = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--buffer-us") && i + 1 < argc) BUFFER_US = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--target-ms") && i + 1 < argc) TARGET_MS = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--tap") && i + 1 < argc) TAP_DEV = argv[++i];
        else if (!strcmp(argv[i], "--verbose")) verbose = 1;
        else {
            fprintf(stderr, "usage: spdif-out [--device D] [--rate R] [--channels N] "
                            "[--period F] [--buffer-us US] [--target-ms MS] [--tap DEVICE] "
                            "[--verbose]\n");
            return 2;
        }
    }
    if (CH < 1 || CH > MAX_CH) { fprintf(stderr, "channels must be 1..%d\n", MAX_CH); return 2; }
    if (PERIOD < 64 || PERIOD > RING_FRAMES / 4) { fprintf(stderr, "--period out of range\n"); return 2; }

    snd_pcm_t *pcm = NULL;
    int err = 0;
    if (PCM_OUT) {
        /* STDOUT, and a FIFO is not an option -- measured, not assumed. CamillaDSP 4.1.3's
         * `RawFile` capture does not sustain a stream from a FIFO: it exits inside a second
         * whether the writer is already feeding or not, and the writer then takes EPIPE. `Stdin`
         * works and is byte-exact. So the engine must be this process's CHILD or share its pipe,
         * which is the real cost of deleting the cable and is stated in the contract.
         *
         * `-` is spelled out rather than implied so the intent is visible in `ps`. */
        if (strcmp(PCM_OUT, "-") != 0) {
            fprintf(stderr, "spdif-out: --pcm-out takes '-' (stdout). A FIFO does not work: "
                            "CamillaDSP's RawFile capture ends within a second of starting.\n");
            return 2;
        }
        pcm_fd = STDOUT_FILENO;
        fprintf(stderr, "spdif-out: writing PCM to stdout (no ALSA sink, no loopback cable)\n");
    } else
    {
        err = snd_pcm_open(&pcm, DEV, SND_PCM_STREAM_PLAYBACK, 0);
        if (err < 0) { fprintf(stderr, "open %s: %s\n", DEV, snd_strerror(err)); return 1; }
        err = snd_pcm_set_params(pcm, SND_PCM_FORMAT_S16_LE, SND_PCM_ACCESS_RW_INTERLEAVED,
                                 CH, RATE, 1 /*soft resample*/, BUFFER_US);
        if (err < 0) { fprintf(stderr, "set_params: %s\n", snd_strerror(err)); return 1; }
    }

    /* The tap is opened AFTER the engine's device, and its failure is never fatal: a visualisation
     * cable that will not open must cost the spectrum, not the audio. */
    pthread_t tapid;
    int tap_running = 0;
    if (TAP_DEV) {
        if (snd_pcm_open(&tap_pcm, TAP_DEV, SND_PCM_STREAM_PLAYBACK, 0) < 0) {
            fprintf(stderr, "spdif-out: tap %s would not open -- continuing without it\n", TAP_DEV);
            tap_pcm = NULL;
        } else if (snd_pcm_set_params(tap_pcm, SND_PCM_FORMAT_S16_LE,
                                      SND_PCM_ACCESS_RW_INTERLEAVED, CH, RATE, 1,
                                      200000 /* generous: nothing on this cable has a deadline */) < 0) {
            snd_pcm_close(tap_pcm);
            tap_pcm = NULL;
            fprintf(stderr, "spdif-out: tap %s would not take our format -- continuing without it\n",
                    TAP_DEV);
        } else {
            tap_ring = malloc(sizeof(short) * TAP_FRAMES * CH);
            if (tap_ring && pthread_create(&tapid, NULL, tap_writer, NULL) == 0) {
                tap_running = 1;
                if (verbose) fprintf(stderr, "spdif-out: tap -> %s (%u ch)\n", TAP_DEV, CH);
            } else {
                snd_pcm_close(tap_pcm);
                tap_pcm = NULL;
            }
        }
    }

    int serr = 0;
    struct pull_state ps = { .chunk = malloc(sizeof(float) * PERIOD * 2 * CH),
                             .chunk_frames = PERIOD * 2, .silence = 0 };
    /* SINC_MEDIUM is the quality/CPU knee for this job: >100 dB SNR, and the ratios asked for are
     * within a few hundred ppm of unity, where every sinc variant is transparent. FASTEST is not --
     * it is a linear interpolator whose error grows with distance from a simple ratio. */
    SRC_STATE *src = src_callback_new(src_pull, SRC_SINC_MEDIUM_QUALITY, (int)CH, &serr, &ps);
    if (!src || !ps.chunk) { fprintf(stderr, "src_callback_new: %s\n", src_strerror(serr)); return 1; }

    float *outf = malloc(sizeof(float) * PERIOD * CH);
    short *outs = malloc(sizeof(short) * PERIOD * CH);
    if (!outf || !outs) { fprintf(stderr, "out of memory\n"); return 1; }

    pthread_t rt;
    pthread_create(&rt, NULL, reader, NULL);

    /* Prime before the first write, so the loop starts at zero error rather than mistaking a
     * startup transient for drift and winding the integrator up against it. */
    /* One AC-3 frame (1536 frames, 32 ms) by default. ffmpeg delivers in blocks that size, so the
     * fill sawtooths +/-768 around this; the ring itself is far larger, and the headroom above the
     * target is what absorbs a hiccup rather than what the loop aims for. */
    size_t target = (size_t)TARGET_MS * RATE / 1000;
    if (target < 512) target = 512;
    if (target > RING_FRAMES / 2) target = RING_FRAMES / 2;
    pthread_mutex_lock(&ring_lock);
    while (ring_fill() < target && !input_eof)
        pthread_cond_wait(&ring_cv, &ring_lock);
    pthread_mutex_unlock(&ring_lock);
    if (verbose)
        fprintf(stderr, "spdif-out: %s %uch @%u, primed to %zu frames (%zu ms), target %zu\n",
                DEV, CH, RATE, ring_fill(), ring_fill() * 1000 / RATE, target);

    /* Prime the ALSA ring too. `snd_pcm_writei` blocks only when the ring is FULL, so a stream that
     * starts with it empty runs permanently at zero underrun margin, and the first pull that waits
     * longer than a period underruns the cable -- measured, with the output cable in XRUN within
     * seconds. This is the one place frames are manufactured and it is honest: it happens before
     * any audio is written, so it is startup latency rather than corruption. */
    snd_pcm_uframes_t abuf = 0, aper = 0;
    /* None of this exists for the pipe sink, and that absence is most of the point: there is no
     * ALSA ring to size, none to prime, and therefore no 15 ms of manufactured silence at startup.
     * The engine's own playback ring is the only one left downstream of here. */
    if (!PCM_OUT) snd_pcm_get_params(pcm, &abuf, &aper);
    if (abuf > 0 && PERIOD * 4 > abuf) {
        fprintf(stderr, "spdif-out: --period %u needs an ALSA ring of at least %u frames but "
                        "--buffer-us %u gives %lu; every write would land on a nearly-full ring\n",
                PERIOD, PERIOD * 4, BUFFER_US, (unsigned long)abuf);
        return 2;
    }
    if (abuf > 0) {
        snd_pcm_uframes_t pre = abuf / 2;
        short *quiet = calloc(pre * CH, sizeof(short));
        if (quiet) {
            snd_pcm_writei(pcm, quiet, pre);
            free(quiet);
            if (verbose)
                fprintf(stderr, "spdif-out: ALSA ring %lu frames, primed %lu (%lu ms) of silence\n",
                        (unsigned long)abuf, (unsigned long)pre, (unsigned long)(pre * 1000 / RATE));
        }
    }

    if (verbose)
        fprintf(stderr, "spdif-out: this stage adds %lu ms of latency (%zu ms ring + %lu ms ALSA); "
                        "the TOSLINK path is the surround path and must hold lip-sync\n",
                (unsigned long)(target * 1000 / RATE + (abuf / 2) * 1000 / RATE),
                target * 1000 / RATE, (unsigned long)((abuf / 2) * 1000 / RATE));

    /* zeta = 1.0, omega_n = 0.15 rad/s: ~27 s to settle and, for a 200 ppm step, a peak buffer
     * excursion around 24 frames against a 4096-frame target. The loop's own motion is 0.024 Hz,
     * far below the 0.5-6 Hz the ear hears as wow. */
    const double KP = 6.25e-6;             /* 2*zeta*omega_n / R */
    const double KI = 4.69e-7;             /* omega_n^2 / R, per SECOND of accumulated error */
    /* Phase-detector filter. The pole at 1/TAU must stay well ABOVE the loop's own omega_n or it
     * eats the phase margin the damping was designed with: at TAU = 2 s the pole is 0.5 rad/s,
     * only 3.3x omega_n = 0.15, and the ratio wandered +/-400 ppm with a ~1000 ppm span -- the loop
     * hunting, not noise getting through. At 1 s the separation is 6.7x and 30 Hz is still
     * attenuated ~195x, which is what this filter is actually for. */
    const double TAU = 1.0;
    const double MAX_SLEW = 470e-6;        /* per second: a clamp on step size, not a smoother --
                                            * libsamplerate already interpolates the ratio across
                                            * each block, so continuity is not this line's job */
    const double CLAMP = 0.002;            /* +/-2000 ppm in lock. Real crystal error is under 200;
                                            * past this is an unlock event, not a tracking task */
    const double INTEG_CLAMP = 0.001 / KI; /* the integrator alone may not exceed 1000 ppm */

    /* The runaway threshold, in FRAMES ABOVE TARGET rather than as a multiple of it.
     *
     * It was a multiple, and that is the bug the comment below describes without catching: the
     * threshold scaled with the target while the swing under it did not. The swing is set by the
     * DELIVERY QUANTUM -- ffmpeg hands over a whole 1536-frame AC-3 frame at once, because a frame
     * cannot be decoded until it is complete -- so fill sawtooths by BURST however low the target
     * goes. Measured 2026-09-19 at target 1632: fill 512..2816, i.e. 1184 frames above target, with
     * 313 input gaps per 10 s at 31.3 Hz, which is the 31.25 Hz AC-3 frame rate exactly.
     *
     * Doubling the target put the threshold at 2x1152 = 2304 for a target of 1152, against that
     * same ~2300 peak -- it would have unlocked on ordinary audio. So the old form silently
     * forbade the lower targets this path is being tuned toward, and would have presented as
     * unexplained unlocks rather than as a refusal.
     *
     * 2 x BURST clears the measured excursion with 1888 frames to spare, and still catches a real
     * stall inside 64 ms, because a stalled output grows fill monotonically to RING_FRAMES. */
    const size_t BURST = 1536;             /* one AC-3 frame: 6 blocks x 256 samples */
    const size_t RUNAWAY = target + 2 * BURST;

    double ratio = 1.0, integ = 0.0, e_filt = 0.0;
    int locked = 0;                        /* ACQUIRE until the buffer is where it belongs */
    g_st.fill_min = g_st.fill_max = g_st.fill = target;
    g_st.ratio_min = g_st.ratio_max = g_st.ratio = 1.0;
    g_st.target = target;
    pthread_t reptid;
    if (verbose && pthread_create(&reptid, NULL, reporter, NULL) != 0)
        fprintf(stderr, "spdif-out: no reporter thread; running without counters\n");

    for (;;) {
        int block_dropout = 0, block_unlock = 0, block_recentre = 0, block_xrun = 0;
        pthread_mutex_lock(&ring_lock);
        size_t fill = ring_fill();
        int eof = input_eof;
        double mean_fill = fill_count ? fill_accum / (double)fill_count : (double)fill;
        fill_accum = 0.0; fill_count = 0;
        pthread_mutex_unlock(&ring_lock);
        if (eof && fill == 0) break;

        const double dt = (double)PERIOD / (double)RATE;
        /* Record the extreme BEFORE the state machine can re-centre it away: the whole point of a
         * min/max is to show the excursion that triggered the correction. */
        if (verbose) {
            pthread_mutex_lock(&stats_lock);
            if (fill < g_st.fill_min) g_st.fill_min = fill;
            if (fill > g_st.fill_max) g_st.fill_max = fill;
            pthread_mutex_unlock(&stats_lock);
        }

        /* ---- lock state ---------------------------------------------------------------------
         * A phase error of most of the ring is not drift and must not be walked back by a loop
         * whose whole design is to move slowly: at omega_n = 0.15 that is half a minute of audible
         * detune to recover from something that took 300 ms to happen. Re-centre instead, and only
         * ever while the stream is already silent, so nothing audible is discarded. */
        /* Unlock on EVIDENCE, never on a threshold sitting inside the normal swing. Input arrives
         * in 1536-frame bursts, so fill legitimately sawtooths +/-768 around target and wider with
         * jitter -- measured 256..3072 against a target of 2064. An earlier low-side threshold at
         * 0.75*target fell inside that band and fired ~150 times per ten seconds, zeroing the
         * integrator each time, so the loop could never accumulate a frequency estimate at all: it
         * sat at +7 ppm against an offset needing -200. Starvation already announces itself as a
         * dropout below, which is the real low-side evidence; this catches only the other
         * direction, a buffer running away because output has stalled. */
        if (locked && fill > RUNAWAY) {
            locked = 0;
            block_unlock = 1;
        }
        if (!locked) {
            integ = 0.0;
            e_filt = 0.0;
            /* Excess buffered audio after a stall is stale by definition -- it is the backlog that
             * built up while nothing was being played. Discard down to target rather than carry a
             * permanent extra delay on a path that has to hold lip-sync. */
            if (fill > RUNAWAY) {
                pthread_mutex_lock(&ring_lock);
                size_t drop = ring_fill() > target ? ring_fill() - target : 0;
                ring_tail += drop;
                fill = ring_fill();
                pthread_cond_broadcast(&ring_cv);
                pthread_mutex_unlock(&ring_lock);
                block_recentre = 1;
            }
            if (fill >= target - target / 4 && fill <= target + target / 2) {
                locked = 1;
                ratio = 1.0;
            }
        }

        if (locked) {
            /* One-pole low pass on the boxcar-averaged phase detector. dt is the NOMINAL block
             * period; using the measured one would fold a stall into the filter's time constant. */
            const double a = dt / (TAU + dt);
            e_filt += a * ((mean_fill - (double)target) - e_filt);

            double u = KP * e_filt + KI * integ;
            /* Anti-windup: integrate only while the correction is off both clamps. */
            if (u > -CLAMP && u < CLAMP && integ > -INTEG_CLAMP && integ < INTEG_CLAMP)
                integ += e_filt * dt;
            u = KP * e_filt + KI * integ;

            double want = 1.0 - u;
            if (want < 1.0 - CLAMP) want = 1.0 - CLAMP;
            if (want > 1.0 + CLAMP) want = 1.0 + CLAMP;
            const double max_step = MAX_SLEW * dt;
            if (want - ratio > max_step) want = ratio + max_step;
            if (ratio - want > max_step) want = ratio - max_step;
            ratio = want;
        }
        ps.silence = 0;
        long got = src_callback_read(src, ratio, (long)PERIOD, outf);
        if (ps.silence > 0) {
            block_dropout = 1;
            locked = 0;          /* the buffer emptied: whatever the loop believed is now stale */
        }
        if (got <= 0) break;     /* EOF only: the callback cannot return 0 mid-stream any more */
        src_float_to_short_array(outf, outs, (int)(got * CH));

        /* Offered BEFORE the engine's write, deliberately: the spectrum should show what the
         * appliance produced even in the moment the output device is stalling, because that is
         * exactly when somebody is looking at it. `tap_offer` cannot block -- see its definition. */
        tap_offer(outs, got);

        snd_pcm_sframes_t w;
        if (pcm_fd >= 0) {
            /* A short write here would split a frame across two flushes and shift every channel
             * by one for the rest of the stream, so the whole block goes or the program leaves. */
            const unsigned char *b = (const unsigned char *)outs;
            size_t want = (size_t)got * CH * sizeof(short), off = 0;
            while (off < want) {
                ssize_t n = write(pcm_fd, b + off, want - off);
                if (n < 0) {
                    if (errno == EINTR) continue;
                    /* EPIPE means the engine went away -- a restart, not a fault in this program,
                     * and the supervisor brings both back.
                     *
                     * The errno is CARRIED OUT rather than printed here. There is exactly one
                     * stderr write allowed in this loop and it is the ALSA sink's fatal path;
                     * `tests/test_pi_scripts.py` counts them, and it caught this line when it was
                     * a second. Formatting and I/O belong off the deadline even when the deadline
                     * is one we are about to stop meeting. */
                    pcm_out_errno = errno;
                    goto out_done;
                }
                off += (size_t)n;
            }
            w = (snd_pcm_sframes_t)got;
        } else {
            w = snd_pcm_writei(pcm, outs, (snd_pcm_uframes_t)got);
        }
        if (w < 0) {
            block_xrun = 1;
            w = snd_pcm_recover(pcm, (int)w, 1 /*silent*/);
            /* The one stderr write left in this loop, and deliberately: the device is gone, we
             * are leaving on the next line, and a fatal cause is worth more than a clean deadline
             * we are no longer going to meet. Everything periodic goes through `reporter`. */
            if (w < 0) { fprintf(stderr, "write: %s\n", snd_strerror((int)w)); break; }
        }
        if (0) { out_done: break; }   /* the pipe sink's exit, sharing the loop's teardown */

        /* Publish counters and let the reporter thread do the talking. A short mutex, no
         * syscall, no allocation -- the audio thread never touches stderr. */
        if (verbose) {
            pthread_mutex_lock(&stats_lock);
            g_st.blocks++;
            g_st.locked = locked;
            g_st.target = target;
            g_st.fill = fill;
            if (fill < g_st.fill_min) g_st.fill_min = fill;
            if (fill > g_st.fill_max) g_st.fill_max = fill;
            g_st.ratio = ratio;
            if (ratio < g_st.ratio_min) g_st.ratio_min = ratio;
            if (ratio > g_st.ratio_max) g_st.ratio_max = ratio;
            g_st.e_filt = e_filt;
            if (e_filt < g_st.ef_min) g_st.ef_min = e_filt;
            if (e_filt > g_st.ef_max) g_st.ef_max = e_filt;
            g_st.dropouts += block_dropout;
            g_st.unlocks += block_unlock;
            g_st.recentred += block_recentre;
            g_st.xruns += block_xrun;
            pthread_mutex_unlock(&stats_lock);
        }
    }

    atomic_store(&g_running, 0);
    pthread_mutex_lock(&ring_lock);
    output_done = 1;
    pthread_cond_broadcast(&ring_cv);
    pthread_mutex_unlock(&ring_lock);
    if (tap_running) {
        pthread_mutex_lock(&tap_lock);
        pthread_cond_broadcast(&tap_cv);      /* output_done is set; release the tap thread */
        pthread_mutex_unlock(&tap_lock);
    }
    if (tap_pcm) snd_pcm_close(tap_pcm);
    if (pcm_out_errno)
        fprintf(stderr, "spdif-out: writing to %s failed: %s\n",
                PCM_OUT ? PCM_OUT : "(pipe)", strerror(pcm_out_errno));
    if (pcm_fd >= 0) {
        /* stdout is not ours to close beyond flushing: the shell owns it. */
    } else {
        snd_pcm_drain(pcm);
        snd_pcm_close(pcm);
    }
    src_delete(src);
    return 0;
}
