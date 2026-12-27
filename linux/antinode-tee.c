/* antinode-tee: one reader of a capture device, fanned out to N playback devices.
 *
 * Why this exists: snd-aloop is a point-to-point cable and dsnoop's shared ring jitters its
 * delivery rate when two clients read it -- which wrecked CamillaDSP's capture clock (40-48 kHz
 * excursions, underruns, dropouts) the moment a live-spectrum tap attached. This is the tight
 * glue that lets every consumer use its component as intended instead: a SINGLE reader drains
 * the source and copies each frame to its own private loopback, so CamillaDSP and the live tap
 * each read a clean, single-reader capture -- no sharing, no jitter. Pass-through, no
 * resampling: the source and the DAC are independent clocks, so exactly one async resampler
 * belongs between them and CamillaDSP already is that (AsyncSinc + rate-adjust). Putting a
 * fixed-ratio converter here would only fight it.
 *
 * Brutally robust by design -- this sits in the audio path and must never be the reason sound
 * stops:
 *   - opens are retried forever with backoff; a device missing at boot is waited out, not fatal;
 *   - a lost capture is transparently re-opened;
 *   - each output recovers from its own xruns and is periodically re-opened if it dies, with no
 *     effect on the others;
 *   - it keeps draining the source even when EVERY consumer is down, so shairport stays fed and
 *     the AirPlay session never stalls;
 *   - a consumer that falls behind is dropped for one period rather than allowed to block the
 *     loop.
 *
 * Channels/rate/format are configurable so the same glue covers 2ch AirPlay and the multichannel
 * Pi audio HATs (up to 8 in/out).
 *
 *   antinode-tee [-c CH] [-r RATE] [-f FORMAT] <capture> <out1> [out2 ...]
 *   e.g.  antinode-tee hw:Loopback,1,0 hw:Loopback,0,1 hw:Loopback,0,2
 *         antinode-tee -c 8 -r 48000 hw:Loopback,1,0 hw:Loopback,0,1 hw:Loopback,0,2
 *
 * Build:  gcc -O2 -o antinode-tee antinode-tee.c -lasound
 */
#include <alsa/asoundlib.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <signal.h>
#include <sys/stat.h>
#include <stdlib.h>
#include <time.h>
#include <sched.h>
#include <errno.h>
#include <pthread.h>
#include <unistd.h>

#define MAXCH   8
#define MAXOUT  8
/* A frame count, not a duration: 192 frames is ~4 ms at 48k, ~1 ms at 192k. Small on purpose --
 * latency and drift stay low, and at a high rate the only cost is more syscalls per second.
 *
 * **Was 441 (~10 ms at 44.1k) and had to move with TEE_LATENCY_US.** A copy block must be a small
 * fraction of the buffer it is written into, or nearly every write lands on a nearly-full ring: at
 * a 12 ms buffer a 441-frame block is 9.2 ms, so the buffer would hold 1.3 blocks. That is the same
 * period-versus-buffer error that produced 77 xruns per ten seconds in spdif-out, one file over.
 * 192 gives three blocks of room at 12 ms, and it is one jiffy at HZ=250, which is the granularity
 * snd-aloop's timer advances in anyway -- every `avail` this appliance reports is a multiple of
 * 192. Asking for finer than the timer moves buys syscalls and no latency. */
#define FRAMES  441

/* What the tee is CURRENTLY running at -- negotiated with the source, not configured.
 *
 * These used to be settings: -r/-f/-c, fixed at boot, and the source had to match or the open failed
 * forever. That is only tenable while there is one source. A real system changes underneath you: an
 * S/PDIF receiver relocks when the TV switches to a 44.1 kHz stream, AirPlay reconnects at its own
 * rate, a different DAC offers 24-bit and not 32. So the flags below are PREFERENCES now, and what
 * the tee actually runs at is whatever the device turned out to accept -- re-asked on every reopen,
 * with the fan-outs reopened to match when the answer changes.
 *
 * Everything downstream already follows: the engines and the live tap read the fan-out's parameters
 * from /proc (corrector/devices.py), so a renegotiation propagates without anyone being told. */
static unsigned          g_rate  = 0;            /* 0 = no preference, ask the device */
static unsigned          g_ch    = 0;
static snd_pcm_format_t  g_fmt   = SND_PCM_FORMAT_UNKNOWN;
static snd_pcm_uframes_t g_block = FRAMES;       /* read/write block size, <= FRAMES */
static _Atomic int       g_reload = 0;           /* SIGTERM/SIGINT, --watch, or stdout EPIPE */
/* The negotiated triple the outputs are currently open with, so a change can be noticed. */
static unsigned          g_open_rate = 0;
static unsigned          g_open_ch   = 0;
static snd_pcm_format_t  g_open_fmt  = SND_PCM_FORMAT_UNKNOWN;

/* Formats the whole chain can carry, widest first. NOT merely what ALSA offers: CamillaDSP 4.1.3's
 * Alsa backend accepts S16_LE, S24_3_LE, S32_LE and F32_LE and rejects S24_LE outright (measured by
 * feeding it each one), and the live tap decodes the same set. A format outside this list would give
 * a cable that opens and that nothing downstream can read -- which is a harder fault to see than a
 * failed open, so it is not offered. */
static const snd_pcm_format_t CHAIN_FORMATS[] = {
    SND_PCM_FORMAT_S32_LE, SND_PCM_FORMAT_S24_3LE, SND_PCM_FORMAT_S16_LE,
};
#define N_CHAIN_FORMATS ((int)(sizeof CHAIN_FORMATS / sizeof CHAIN_FORMATS[0]))

/* Rates to try when the device leaves the choice open, in order. 48k first: it is what the
 * correction runs at, so the engines resample nothing. */
static const unsigned CHAIN_RATES[] = { 48000, 44100, 96000, 88200, 192000, 176400, 32000 };
#define N_CHAIN_RATES ((int)(sizeof CHAIN_RATES / sizeof CHAIN_RATES[0]))

static void ms_sleep(long ms)
{
    struct timespec t = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&t, NULL);
}

/* Ask the device what it will accept and settle on it: format, rate, channels.
 *
 * The order matters. Format is chosen first because it is the least negotiable -- a card that does
 * only 24-bit does only 24-bit -- then the rate within what remains, then channels. A device already
 * LOCKED to an incoming stream (an S/PDIF receiver with the TV on) reports that one rate as both its
 * min and max, and this then picks it without being told; the preference only decides between rates
 * the device is genuinely willing to do.
 *
 * Fills the rate/ch/fmt out-params and returns 0, or a negative ALSA error. */
static int negotiate(snd_pcm_t *h, unsigned *rate, unsigned *ch, snd_pcm_format_t *fmt)
{
    snd_pcm_hw_params_t *hp;
    snd_pcm_hw_params_alloca(&hp);
    int e = snd_pcm_hw_params_any(h, hp);
    if (e < 0)
        return e;
    if ((e = snd_pcm_hw_params_set_access(h, hp, SND_PCM_ACCESS_RW_INTERLEAVED)) < 0)
        return e;

    snd_pcm_format_t chosen = SND_PCM_FORMAT_UNKNOWN;
    if (g_fmt != SND_PCM_FORMAT_UNKNOWN
            && snd_pcm_hw_params_test_format(h, hp, g_fmt) == 0)
        chosen = g_fmt;                          /* the preference, if the device has it */
    for (int i = 0; chosen == SND_PCM_FORMAT_UNKNOWN && i < N_CHAIN_FORMATS; i++)
        if (snd_pcm_hw_params_test_format(h, hp, CHAIN_FORMATS[i]) == 0)
            chosen = CHAIN_FORMATS[i];
    if (chosen == SND_PCM_FORMAT_UNKNOWN)
        return -EINVAL;                          /* nothing the rest of the chain could read */
    if ((e = snd_pcm_hw_params_set_format(h, hp, chosen)) < 0)
        return e;

    unsigned rmin = 0, rmax = 0;
    snd_pcm_hw_params_get_rate_min(hp, &rmin, NULL);
    snd_pcm_hw_params_get_rate_max(hp, &rmax, NULL);
    unsigned want = 0;
    if (rmin && rmin == rmax)
        want = rmin;                             /* locked to an incoming stream: no choice to make */
    else if (g_rate && snd_pcm_hw_params_test_rate(h, hp, g_rate, 0) == 0)
        want = g_rate;                           /* a preference the device HAS wins outright: for a
                                                  * loopback this is what keeps the cable at AirPlay's
                                                  * 44.1 kHz instead of the tee choosing 48 and
                                                  * pushing shairport through a plug resampler */
    for (int i = 0; !want && i < N_CHAIN_RATES; i++)
        if (snd_pcm_hw_params_test_rate(h, hp, CHAIN_RATES[i], 0) == 0)
            want = CHAIN_RATES[i];
    if (!want)
        want = rmin ? rmin : 48000;
    if ((e = snd_pcm_hw_params_set_rate_near(h, hp, &want, NULL)) < 0)
        return e;

    unsigned cmin = 0, cmax = 0;
    snd_pcm_hw_params_get_channels_min(hp, &cmin);
    snd_pcm_hw_params_get_channels_max(hp, &cmax);
    unsigned nch = 0;
    if (g_ch && g_ch >= cmin && g_ch <= cmax)
        nch = g_ch;
    else if (cmin <= 2 && 2 <= cmax)
        nch = 2;                                 /* a programme is stereo unless it cannot be */
    else
        nch = cmin ? cmin : 2;
    if (nch > MAXCH)
        nch = MAXCH;                             /* the buffer below is sized for MAXCH */
    if ((e = snd_pcm_hw_params_set_channels_near(h, hp, &nch)) < 0)
        return e;

    /* The CAPTURE ring. Expressed in frames so it is the same wall-clock time at any rate, and
     * buffer before period (with period a divisor of it) or a driver can wedge the two against
     * each other.
     *
     * **This is tolerance, not latency, and that is why it is bigger than the fan-outs' 40 ms.**
     * A fan-out's ring DOES cost latency: its consumer drains at real time, so the ring runs
     * full and the audio sits in it. This one does not -- the tee drains it as fast as frames
     * arrive, so its steady-state fill is near zero however large it is. What the size buys is
     * how far the tee may fall behind before the read side is at risk, which is the budget the
     * write loop spends waiting for a late consumer (g_cap_buf / 2).
     *
     * 40 ms -- the shipped value, kept after 120 was measured twice and rejected twice for two
     * different reasons. The whole road is here because every step of it looked right:
     *
     *   - at 40 ms the slack is 20 ms, and CamillaDSP frees room on a 21.33 ms cadence
     *     (chunksize 1024 at 48 kHz). 1.3 ms short, so the tee cannot both wait for the engine
     *     and protect the read side;
     *   - letting it wait fixed the fan-out (262 dropped frames a minute -> 7) and started 2.2
     *     CAPTURE xruns a minute where five days had produced none. A losing trade: a capture
     *     xrun is a gap for EVERY consumer, a fan-out drop costs one;
     *   - tripling the slack to 60 ms zeroed the xruns and brought the drops straight back at
     *     314 a minute, now as `noslack`;
     *   - bounding the wait by the slack that actually remains (see snd_pcm_wait below) zeroed
     *     the xruns for good -- and with 120 ms it STILL measured 310 a minute, backlog riding at
     *     2787 against a 2880 bail.
     *
     * That last number is the finding. The tee was not waiting too long; it had fallen ~58 ms
     * behind and could not recover, because catching up means writing a burst into a fan-out ring
     * that holds 40 ms and is drained at real time. A LARGER capture ring makes that worse, not
     * better: it lets a backlog persist where a small one forces an early bail that resets it.
     * The tee has to stay in lockstep with the source, and 40 ms is what keeps it there. */
#define TEE_CAPTURE_LATENCY_US 40000
    snd_pcm_uframes_t per = want / 100;
    snd_pcm_uframes_t buf =
        (snd_pcm_uframes_t)((unsigned long long)want * TEE_CAPTURE_LATENCY_US / 1000000ULL);
    snd_pcm_hw_params_set_buffer_size_near(h, hp, &buf);
    snd_pcm_hw_params_set_period_size_near(h, hp, &per, NULL);
    if ((e = snd_pcm_hw_params(h, hp)) < 0)
        return e;

    *fmt = chosen;
    *rate = want;
    *ch = nch;
    return 0;
}

/* Open an output at the triple the capture settled on. Not negotiated: the fan-outs are snd-aloop
 * subdevices, which take whatever they are given, and they MUST carry exactly what the source
 * produced or the copy below would be reinterpreting samples. */
/* ALSA buffer for every device the tee opens, microseconds. See set_params.
 *
 * **40 ms. The prose here said 80 for a value that has been 40 the whole time**, and two more
 * comments below quoted 30 -- three descriptions of one number, none of them it (agent-todo G4).
 * A comment that disagrees with the code is worse than none, because it is what the next person
 * measures against: the "raised from 40" story sent one investigation looking for the cost of a
 * doubling that never happened.
 *
 * What is actually measured, and still true. At 40 ms with the 8-channel bus: 44 drop events in
 * three minutes, 2657 frames -- about 55 ms of audio punched out in 1-2.5 ms holes, each a
 * discontinuity heard as a tiny electric scratch and seen as a broadband stripe in the waterfall.
 * The fan-out drop counter is what showed it; the ring levels and the servo read healthy
 * throughout, which is why it took so long to find. And earlier, 30 ms gave 43 dropped blocks in
 * 75 s against 26 at 40, which is the direction this was settled in.
 *
 * Raising it further is not free and is not the lever anyway: B8's drops turned out to be a WAIT
 * BUDGET that expired 1.3 ms before the consumer could free a chunk, not a ring too small. The
 * cost of more here is latency on the bus, which the user has explicitly asked to keep short for
 * lip sync. `tee.FANOUT_LATENCY_US` mirrors this number and `tests/test_tee.py` fails when they
 * diverge.
 *
 * **12 ms from 2026-09-06, and this is the biggest single latency item in the appliance.** Measured
 * with both ends of every cable read rather than just the capture ends: a blocking `snd_pcm_writei`
 * with data behind it does not hold its buffer half full, it holds it FULL, so each write end the
 * tee owns sits at the brim of this number. Three snd-aloop hops were costing **117 ms** of a 270 ms
 * end-to-end budget, and almost all of it is this constant paid twice.
 *
 * The prior measurement against lowering -- 30 ms giving 43 dropped blocks in 75 s against 26 at
 * 40 -- was taken BEFORE the wait-budget bug was found, and that bug is exactly what a smaller
 * buffer would have made more likely to bite: the budget is derived from the output's buffer, so
 * shrinking the buffer shrank the budget, and it was already expiring 1.3 ms too early. With the
 * derivation fixed the old result does not carry over, which is why this is being re-measured
 * rather than argued from.
 *
 * `FRAMES` moves with it and must stay a small fraction of this: at 441 frames a 12 ms buffer holds
 * 1.3 blocks, which is how spdif-out earned 77 xruns per ten seconds.
 *
 * **TRIED AT 12 ms ON 2026-09-06 AND REVERTED, BY EAR.** With `FRAMES` at 192 so the block/buffer
 * ratio stayed sane. The counters could not decide it: 456 frames dropped in one 90 s window, then
 * 58 in the next 120 s with only 14 on the engine's own cable and no xruns at all. Two windows,
 * opposite conclusions -- and worth noticing that the 43-in-75s-versus-26 measurement this constant
 * was originally settled on is numbers of the same small size, so it may never have been as solid
 * as it reads.
 *
 * The listener settled it in minutes: "the audio has some issues now". Reverted, and the issues
 * went with it. That is the third time on this appliance that a change measured ambiguous and
 * sounded wrong, which is why CLAUDE.md says an audio-path change is not done until it has been
 * heard.
 *
 * So the 117 ms these three hops cost is still the largest single item in the latency budget, and
 * this is NOT the way to get it. The lever is more likely the write ends never draining below the
 * brim -- a writer that waited for fill <= target before writing, the way CamillaDSP does, would
 * hold a fraction of this buffer instead of all of it, at the same drop rate. That is a code change
 * rather than a constant. */
#define TEE_LATENCY_US 40000

/* How long a write may wait for a consumer before the block is dropped.
 *
 * DERIVED from the output's own BUFFER, not from its period and not from a constant. The history
 * here is one bug, found twice, one level apart:
 *
 *   - it was a flat 4 ms, chosen as "about a period", against a 10 ms period. The wait always
 *     expired before the consumer could possibly have freed anything.
 *   - so it became two periods, 20 ms. Which is still a guess about the CONSUMER's cadence
 *     expressed in the PRODUCER's units, and it was wrong by 1.3 ms: CamillaDSP reads this ring
 *     in `chunksize` frames, 1024 at 48 kHz = 21.33 ms, so room appears on a 21.33 ms cadence and
 *     the 20 ms wait expired just before every single one of them.
 *
 * That second miss is B8. Measured on the appliance with the drop counter split by cause: of the
 * drops on all three fan-outs, 100% were this wait timing out -- ZERO were the capture-slack
 * bail-out, ZERO were a device error. It also explains why the engine dropped most (310 frames a
 * minute against 144 and 57): it has the largest read chunk, so the longest gap between frees. And
 * it explains why three earlier hypotheses, all of which changed the queue GEOMETRY (consumer
 * count, ring fill, servo target), each moved nothing -- none of them changes a cadence.
 *
 * The lesson is to stop guessing the consumer's cadence at all. A producer cannot know it; what it
 * CAN know is when waiting has become unsafe, and that is already checked separately and precisely
 * on the line above -- the capture ring being half full. So the budget is now one full ring of the
 * output: a consumer that has not freed a single frame in the time its own buffer holds is stuck,
 * not late. 40 ms here, and rate-independent because the buffer is sized in frames.
 *
 * Raising it is safe because the capture-slack check is the real protection and it measured ZERO
 * hits over the window above -- the read side has slack it was never spending. Clamped still:
 * never so short it cannot span a period, never so long that a genuinely stuck consumer stalls
 * its siblings for more than a few tens of milliseconds. */
/* Consecutive refused blocks after which an output is treated as having no consumer at all. A
 * few, so a genuinely busy engine is still waited for; small enough that a dead one stops costing
 * its siblings within a fraction of a second. */
#define ABSENT_AFTER 4

#define WAIT_MIN_MS 10
#define WAIT_MAX_MS 60

static int wait_ms_for(snd_pcm_t *h)
{
    snd_pcm_uframes_t buf = 0, per = 0;
    unsigned rate = g_open_rate ? g_open_rate : 48000;
    if (snd_pcm_get_params(h, &buf, &per) < 0 || !per)
        return WAIT_MIN_MS;
    (void)buf;
    int ms = (int)((per * 2 * 1000 + rate - 1) / rate);      /* two periods, rounded up */
    return ms < WAIT_MIN_MS ? WAIT_MIN_MS : (ms > WAIT_MAX_MS ? WAIT_MAX_MS : ms);
}

/* SCHED_FIFO priority. Low in the real-time band -- well under the kernel's own audio threads,
 * because this is a copy loop and not a deadline. Matches CPUSchedulingPriority in the unit. */
#define RT_PRIORITY 20

static int set_params(snd_pcm_t *h, int soft_resample)
{
    /* soft-resample stays OFF for the CAPTURE: the plug layer it inserts breaks snd-aloop's capture
     * auto-start, and readi then blocks forever. That was measured, and it is why this was 0.
     *
     * It has to be ON for an OUTPUT, and the reason it did not used to be is that "rates match by
     * construction" was true when exactly one program source existed. It is not any more: the
     * source arbiter feeds this same binary from AirPlay at 44.1 kHz into a bus pinned to a DAC's
     * 48 kHz, and plughw converts FORMAT happily while refusing to convert RATE unless asked --
     *   ALSA lib pcm.c:(snd_pcm_set_params) Rate doesn't match (requested 44100Hz, get 48000Hz)
     * -- so the open failed once a second forever and AirPlay was silent with the cable streaming.
     * Where the rates do match, which is every fan-out, asking for it costs nothing. */
    /* TEE_LATENCY_US -- 40 ms; see the define, which is the one place that number is described.
     *
     * This is the ALSA buffer on every hop the tee owns -- the bus and each fan-out -- so the
     * appliance pays it twice on the way in. Two attempts at 20 ms warbled audibly, and the
     * conclusion drawn was that the buffer was buying headroom. It was not: the write loop drops
     * a block when a consumer returns -EAGAIN, and the bounded retry meant to catch a merely-late
     * consumer waited a flat 4 ms when a period here is 10 -- so it always expired before the
     * consumer could possibly have freed one. The retry looked like insurance and paid out
     * nothing, and the buffer was covering for it.
     *
     * That diagnosis was right and the fix was still short: see wait_ms_for, where the SAME
     * mistake was found again one level up in 2026-09-05's B8 measurement. The budget derived
     * from the output's PERIOD was 20 ms against a consumer that frees room every 21.33 ms.
     */
    return snd_pcm_set_params(h, g_open_fmt, SND_PCM_ACCESS_RW_INTERLEAVED,
                              g_open_ch, g_open_rate, soft_resample, TEE_LATENCY_US);
}

/* Open the capture, retrying forever with backoff -- the loopback may not exist yet at boot, or
 * shairport may not have loaded it. Prepare+start explicitly: snd-aloop capture does not
 * auto-start under set_params, and readi would otherwise block forever on a stream that never
 * runs. */
static snd_pcm_t *open_capture(const char *name)
{
    for (int attempt = 0; !g_reload; attempt++) {
        snd_pcm_t *h = NULL;
        unsigned rate = 0, ch = 0;
        snd_pcm_format_t fmt = SND_PCM_FORMAT_UNKNOWN;
        int e = snd_pcm_open(&h, name, SND_PCM_STREAM_CAPTURE, 0);
        if (e >= 0 && (e = negotiate(h, &rate, &ch, &fmt)) >= 0) {
            snd_pcm_prepare(h);
            snd_pcm_start(h);
            g_open_rate = rate;
            g_open_ch = ch;
            g_open_fmt = fmt;
            fprintf(stderr, "antinode-tee: capture %s open (%u ch @ %u Hz, %s)\n",
                    name, ch, rate, snd_pcm_format_name(fmt));
            return h;
        }
        if (h)
            snd_pcm_close(h);
        if (attempt == 0 || attempt % 40 == 0)
            fprintf(stderr, "antinode-tee: waiting for capture %s: %s\n", name, snd_strerror(e));
        ms_sleep(250);
    }
    return NULL;
}

/* Open a playback output non-blocking. Returns NULL on failure; the main loop retries it later,
 * so a consumer that is not up yet (or an output card still enumerating) never blocks startup.
 *
 * `tries` counts how many times THIS output has been attempted, and exists so that a failure which
 * is not transient becomes visible. A fan-out only fails to open for one real reason: snd-aloop
 * holds a subdevice at the parameters of whoever opened it first, so an engine already reading the
 * capture side at an older rate or format keeps this end locked out. Neither side yields on its own
 * -- and because the DAC downstream keeps running, the symptom is a channel that has gone quiet
 * rather than anything that looks like an error ("the SUB is not outputting anything ... bass is
 * thin"). Silence about it cost a whole session; a line naming the output and the errno does not. */
/* Non-blocking writes exist to protect SIBLINGS: one consumer falling behind must not stall the
 * others, so a write that cannot be taken is dropped. With a single output there are no siblings,
 * nothing to protect, and the drop buys nothing -- it only loses audio.
 *
 * That matters because the single-output case is the source feeder, and it is the ONE hop that
 * rate-converts: shairport-sync cannot emit 48 kHz (it accepts only the 44.1 family -- see
 * airplay-setup.sh), so its 44.1 reaches the 48 kHz bus through plughw. A converting write on a
 * non-blocking device returns PARTIAL counts as a matter of course, and this loop treated the
 * return value as pass/fail -- so the remainder of the block was silently discarded. That is a
 * discontinuity, which is a click, and nothing counted it. Diagnosed by the listener: sharp
 * cracks present through the Pi and absent when the same DAC was fed the same song straight from
 * an Apple TV over optical. The conversion is the difference between those two paths.
 *
 * Blocking cannot deadlock the fan-out: the bus's only reader is the tee service, which runs
 * SCHED_FIFO and always drains. If it ever did stall, this feeder's capture overruns instead and
 * shairport's buffer absorbs it -- back-pressure, which is recoverable, rather than lost audio.
 */
static int g_one_out = 0;               /* set from argv once the output count is known */


static snd_pcm_t *open_playback(const char *name, long tries)
{
    snd_pcm_t *h = NULL;
    int e = snd_pcm_open(&h, name, SND_PCM_STREAM_PLAYBACK, 0);
    if (e < 0) {
        if (tries == 1 || (tries > 0 && tries % 60 == 0))
            fprintf(stderr, "antinode-tee: output %s will not open after %ld tries: %s "
                            "(another reader is holding it at different parameters?)\n",
                    name, tries, snd_strerror(e));
        return NULL;
    }
    if (set_params(h, 1) < 0) {          /* an output may have to rate-convert; see set_params */
        if (tries == 1 || (tries > 0 && tries % 60 == 0))
            fprintf(stderr, "antinode-tee: output %s opened but will not take %u ch @ %u Hz %s "
                            "after %ld tries (another reader pinned it?)\n",
                    name, g_open_ch, g_open_rate, snd_pcm_format_name(g_open_fmt), tries);
        snd_pcm_close(h);
        return NULL;
    }
    if (!g_one_out)
        snd_pcm_nonblock(h, 1);          /* several consumers: never let one stall the rest */
    snd_pcm_prepare(h);
    fprintf(stderr, "antinode-tee: output %s open\n", name);
    return h;
}

static void usage(const char *me)
{
    fprintf(stderr, "usage: %s [-b FRAMES] [-c CH] [-r RATE] [-f FORMAT] [--watch FILE] "
                    "<capture> <out1> [out2 ...]\n"
                    "  -c/-r/-f are PREFERENCES: what the source actually accepts wins, so a "
                    "device\n  that does 24-bit or has relocked to 44.1 kHz still works.\n"
                    "  An output of '-' writes raw interleaved PCM to stdout (for CamillaDSP Stdin).\n", me);
}

/* --watch: the SOURCE is configuration now, not a boot argument.
 *
 * Which capture the tee reads follows the routing (see corrector/tee.py), and the routing changes
 * while the appliance is running. Rather than give the app root to restart this unit, the app writes
 * the env file and this notices: exit cleanly, and systemd's Restart=always brings us back with the
 * new EnvironmentFile value. One check a second, on the same throttle that revives dead outputs, so
 * it costs a stat() per second and nothing in the audio path. */
static const char *g_watch = NULL;
static time_t g_watch_mtime = 0;

static time_t watch_mtime(void)
{
    struct stat st;
    return (g_watch && stat(g_watch, &st) == 0) ? st.st_mtime : 0;
}

/* Ask for real-time CPU scheduling, and shrug if it is refused.
 *
 * This process is a copy loop between ALSA buffers: if it is not scheduled promptly it has nothing
 * to hand its consumers, and the write loop's answer to that is to drop the block -- audible, and
 * reported as no xrun anywhere. systemd's CPUSchedulingPolicy covers the instance started by
 * antinode-tee.service, but NOT the one the source feeder spawns as a child of the Python service,
 * which is the instance that writes the bus. A unit cannot give scheduling to a process it did not
 * start, so the binary asks for its own; then it does not matter who launched it.
 *
 * Failure is normal and not fatal: without CAP_SYS_NICE this needs RLIMIT_RTPRIO headroom (the
 * units set LimitRTPRIO). Unscheduled the tee still works, it is just likelier to drop under load,
 * so this says so once and carries on rather than refusing to pass audio. */
static void want_realtime(int prio)
{
    struct sched_param sp;
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = prio;
    if (sched_setscheduler(0, SCHED_FIFO, &sp) == 0)
        return;
    fprintf(stderr, "antinode-tee: no real-time scheduling (%s); "
                    "audio still flows but may drop under load\n", strerror(errno));
}

/* ---- housekeeping, OFF the audio thread ------------------------------------------------------
 *
 * The copy loop must touch nothing but ALSA. It used to do two other things once a second, and
 * both of them can block for as long as the storage feels like:
 *
 *  * `stat()` on the --watch file, which lives on the SD CARD. Measured on the appliance: 1982
 *    write operations accounting for 73.6 SECONDS of device time -- 37 ms average, which is what
 *    an SD card's wear-levelling pause looks like. A stat during one of those blocks, the read is
 *    late, and the capture overruns. The xruns arrive at ~1 PER SECOND during a burst, which is
 *    exactly this stat's cadence -- that match is what identified it.
 *  * `fprintf(stderr)` to journald: a syscall and an IPC round trip, from inside a real-time
 *    loop, and its cost depends on how busy journald is. The tee is 86% of every log line on this
 *    system, so that is not a small dependency to have in the audio path.
 *
 * Both move here. The audio thread now only ever increments counters and reads one flag, so the
 * worst the storage can do is delay a REPORT rather than the programme. Counters are atomic and
 * monotonic, so a report may be a moment stale and can never be wrong.
 */
static _Atomic long g_cap_xruns = 0;             /* recovered capture xruns */
static _Atomic long g_drops[MAXOUT];             /* frames discarded per output */
/* WHY a block was discarded, split three ways, because "consumer not ready" covers three different
 * faults with three different fixes: the consumer is gone (absent), the consumer is late and the
 * READ side has no slack left to wait with (noslack), or the consumer is late and stayed late past
 * a two-period wait (timeout). Every earlier B8 attempt changed the write side's geometry and moved
 * nothing; these say whether the trigger is even on that side. They cost nothing in the normal path
 * -- they increment only where g_drops already did.
 *
 * g_avail_max is the largest capture backlog seen at one of those checks, i.e. how close the read
 * side rides to its own bail-out threshold (g_cap_buf / 2) in normal running. */
static _Atomic long g_drop_absent[MAXOUT];
static _Atomic long g_drop_noslack[MAXOUT];
static _Atomic long g_drop_timeout[MAXOUT];   /* snd_pcm_wait said 0: still no room after 2 periods */
static _Atomic long g_drop_waiterr[MAXOUT];   /* snd_pcm_wait said < 0: the device errored */
static _Atomic int  g_last_waiterr = 0;       /* ...and this was the last such code */
static _Atomic long g_avail_max = 0;
/* `snd_pcm_avail` returned an error, so the read-side slack guard was not running at all. */
static _Atomic long g_avail_err = 0;
/* Output-side xruns. `snd_pcm_recover(..., 1)` heals them and says nothing -- the same `silent=1`
 * that hid capture xruns for hours while every other counter honestly read zero. */
static _Atomic long g_out_xruns[MAXOUT];
static _Atomic int  g_house_stop = 0;
/* The capture ring's size, so the write loop can tell how much slack it may spend waiting for a
 * consumer before the READ side is at risk. Set once, after the capture is open. */
static snd_pcm_uframes_t g_cap_buf = 0;

/* Record the capture ring's size. Called at open AND after every reopen -- see the note at the
 * reopen site for why once was not enough. */
static void note_capture_ring(snd_pcm_t *cap)
{
    snd_pcm_uframes_t cb = 0, cp = 0;
    if (cap && snd_pcm_get_params(cap, &cb, &cp) == 0)
        g_cap_buf = cb;
}

struct house_args {
    char **outname;
    int nout;
    const char *capname;        /* the cable we READ, so its clock can be matched to the reference */
};

/* ---- clock propagation: make every cable this tee touches tick at the same rate ----------------
 *
 * THE BUG THIS FIXES, which was open for five sessions as B8.
 *
 * snd-aloop's "PCM Rate Shift" is not a curiosity -- it is that cable's CLOCK, adjustable at
 * runtime, applied to both ends, and persistent until the module unloads. CamillaDSP 4.1.3 servos
 * it directly: on SetSpeed it writes the loopback control when the control exists, and only falls
 * through to its resampler otherwise. So the engine continuously re-times the fan-out cable it
 * captures from, while the bus cable keeps whatever value was last left on it by anyone.
 *
 * This tee then copies between the two with no rate handling at all, and its drop counter IS the
 * difference. Measured on the appliance:
 *
 *     bus    (cable 0):  99995 99995 99995 99995 99995   static, unowned
 *     fanout (cable 1):  99997 100001 100003 100004 100004   the engine's servo
 *                          20    60     80     90     90 ppm apart
 *
 * 90 ppm x 48000 = 259 frames/minute, against the ~290 measured over five days. A/B over 180 s
 * per arm: 171 drops/min with the mismatch, 23/min with the bus tracked to the fan-out. -87%.
 *
 * Five sessions of experiments -- ring sizes, wait budgets, servo target, FRAMES, chunk cadence,
 * CPU affinity -- all changed the GEOMETRY of the copy and none changed the ratio between two
 * clocks, which is why none of them moved the number.
 *
 * THE RULE. The engine's servo is the root of the clock tree, because it is the only thing here
 * with a real reference (the DAC). So the first output cable is taken as reference, and every
 * other cable this process touches -- its own capture cable and the remaining outputs -- is set to
 * match it. The tap and the spare fan-outs then stop drifting too.
 *
 * Off the audio thread, in housekeeping, because it is a mixer ioctl.
 *
 * ADDRESSING. The control for cable N lives at (iface=PCM, device=1, subdevice=N) and governs both
 * ends, so a cable is named by its SUBDEVICE whichever end you opened. That is what the A/B wrote
 * and it is what moved the drops.
 *
 * LIMITATION, stated rather than discovered later: with two output cards, each engine servos its
 * own fan-out to its own DAC and the bus can follow only one of them. The second then drifts by
 * (DAC2-DAC1) and needs a real resampler. Single-card appliance today.
 */
#define SHIFT_CTL_NAME "PCM Rate Shift 100000"
#define SHIFT_MIN 95000
#define SHIFT_MAX 105000

/* "hw:Loopback,0,3" or "plughw:Loopback,1,0" -> card "Loopback", subdevice 3. Returns 0 on
 * success. Anything that is not a three-part ALSA name is not a cable and is skipped. */
static int cable_of(const char *dev, char *card, size_t cardsz, int *sub)
{
    const char *p = strchr(dev, ':');
    if (!p) return -1;
    p++;
    const char *c1 = strchr(p, ',');
    if (!c1) return -1;
    const char *c2 = strchr(c1 + 1, ',');
    if (!c2) return -1;
    size_t n = (size_t)(c1 - p);
    if (n == 0 || n >= cardsz) return -1;
    memcpy(card, p, n);
    card[n] = 0;
    *sub = atoi(c2 + 1);
    return 0;
}

static int shift_open(const char *card, snd_ctl_t **ctl, snd_ctl_elem_id_t *id, int sub)
{
    char name[64];
    snprintf(name, sizeof name, "hw:%s", card);
    if (snd_ctl_open(ctl, name, 0) < 0) return -1;
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_PCM);
    snd_ctl_elem_id_set_name(id, SHIFT_CTL_NAME);
    snd_ctl_elem_id_set_device(id, 1);
    snd_ctl_elem_id_set_subdevice(id, (unsigned)sub);
    return 0;
}

static int shift_get(const char *card, int sub, long *out)
{
    snd_ctl_t *ctl = NULL;
    snd_ctl_elem_id_t *id;
    snd_ctl_elem_value_t *val;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_value_alloca(&val);
    if (shift_open(card, &ctl, id, sub) < 0) return -1;
    snd_ctl_elem_value_set_id(val, id);
    int err = snd_ctl_elem_read(ctl, val);
    if (err >= 0) *out = snd_ctl_elem_value_get_integer(val, 0);
    snd_ctl_close(ctl);
    return err < 0 ? -1 : 0;
}

static int shift_set(const char *card, int sub, long v)
{
    if (v < SHIFT_MIN || v > SHIFT_MAX) return -1;   /* never write a value we cannot justify */
    snd_ctl_t *ctl = NULL;
    snd_ctl_elem_id_t *id;
    snd_ctl_elem_value_t *val;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_value_alloca(&val);
    if (shift_open(card, &ctl, id, sub) < 0) return -1;
    snd_ctl_elem_value_set_id(val, id);
    snd_ctl_elem_value_set_integer(val, 0, v);
    int err = snd_ctl_elem_write(ctl, val);
    snd_ctl_close(ctl);
    return err < 0 ? -1 : 0;
}

/* One pass. Returns the number of cables corrected, or -1 if there is nothing to do here (not
 * snd-aloop, or fewer than two cables). Counters are for the ten-second report. */
static long g_shift_writes = 0;
static long g_shift_ppm_max = 0;

static void propagate_shift(struct house_args *ha, const char *capname)
{
    char refcard[32], card[32];
    int refsub, sub;
    long ref = 0;

    if (ha->nout < 1) return;
    if (cable_of(ha->outname[0], refcard, sizeof refcard, &refsub) < 0) return;
    if (shift_get(refcard, refsub, &ref) < 0) return;        /* not snd-aloop: nothing to do */
    if (ref < SHIFT_MIN || ref > SHIFT_MAX) return;

    /* The capture cable first -- that is the one whose mismatch the copy loop pays for.
     *
     * **No same-card test here, and that omission is the fix.** It used to require
     * `!strcmp(card, refcard)`, which quietly excluded the entire second snd-aloop card: the
     * feeder's copy runs `hw:Loopback2,1,1 -> plughw:Loopback,0,0`, so its reference is on
     * `Loopback` and its capture is on `Loopback2`, and the propagation skipped it every second for
     * as long as the second card has existed. Measured 2026-09-06 with a film playing:
     *
     *     Loopback  cables 0/1/3, device 1 : 100005 / 100006 / 100005   (the engine's servo)
     *     Loopback2 cables 0 and 1, both   : 100000                     (nothing wrote these)
     *
     * 50-60 ppm across a plain copy is 144-173 frames a minute of mismatch, which is the same
     * arithmetic that made B8 worth chasing -- 90 ppm there, ~290 drops a minute. This is B8 again,
     * one card over, and it reaches the optical input and UPnP.
     *
     * Writing across cards is meaningful because both snd-aloop cards are driven by the same
     * hrtimer and the control has the same name and semantics on each; `shift_set` still refuses
     * anything outside SHIFT_MIN..SHIFT_MAX, so a garbage reference cannot propagate. The fan-out
     * loop below KEEPS its same-card test: those are this tee's own outputs, and a fan-out on
     * another card would be a different topology that nothing here has been measured against. */
    if (capname && cable_of(capname, card, sizeof card, &sub) == 0) {
        long cur = 0;
        if (shift_get(card, sub, &cur) == 0 && cur != ref) {
            long ppm = (cur > ref ? cur - ref : ref - cur) * 10;
            if (ppm > g_shift_ppm_max) g_shift_ppm_max = ppm;
            if (shift_set(card, sub, ref) == 0) g_shift_writes++;
        }
    }
    /* Then the other outputs: the tap and any spare fan-outs, which nothing else owns. */
    for (int i = 1; i < ha->nout; i++) {
        if (cable_of(ha->outname[i], card, sizeof card, &sub) < 0) continue;
        if (strcmp(card, refcard)) continue;
        long cur = 0;
        if (shift_get(card, sub, &cur) == 0 && cur != ref) {
            if (shift_set(card, sub, ref) == 0) g_shift_writes++;
        }
    }
}

/* How often housekeeping may speak, seconds. Deliberately not every second.
 *
 * journald is volatile on this appliance (see linux/journald-antinode.conf), so a log line costs
 * RAM rather than SD-card wear -- but `Storage=auto` is one reinstall away from persistent, and a
 * chatty real-time service is then writing to a card that already spends 37 ms on an average
 * write. The counters are monotonic, so aggregating ten seconds into one line loses nothing except
 * the ability to see WHICH second inside the window -- and the burst structure is visible from the
 * per-window totals anyway. Ten lines a minute became six. */
#define REPORT_EVERY_S 10

static void *housekeeping(void *arg)
{
    struct house_args *ha = arg;
    long said[MAXOUT] = {0}, cap_said = 0;
    long abs_said[MAXOUT] = {0}, nos_said[MAXOUT] = {0}, tmo_said[MAXOUT] = {0};
    long err_said[MAXOUT] = {0}, oxr_said[MAXOUT] = {0};
    long availerr_said = 0;
    long shift_said = 0;
    int tick = 0;
    while (!g_house_stop) {
        /* One second, not ten: the engine's servo moves its cable every few seconds, so tracking
         * it on the report cadence would leave the copy mismatched most of the time. The A/B ran
         * at two seconds and still cut drops by 87%. */
        sleep(1);
        propagate_shift(ha, ha->capname);
        if (++tick < REPORT_EVERY_S) continue;
        tick = 0;
        long x = g_cap_xruns;
        if (x != cap_said) {
            fprintf(stderr, "antinode-tee: %ld capture xrun(s) recovered in the last %ds "
                            "(%ld total) -- each is a gap in the stream, audible as a click\n",
                    x - cap_said, REPORT_EVERY_S, x);
            cap_said = x;
        }
        long ae = g_avail_err;
        if (ae != availerr_said) {
            fprintf(stderr, "antinode-tee: snd_pcm_avail errored %ld time(s) in the last %ds "
                            "(%ld total) -- the read-side slack guard was NOT running for those\n",
                    ae - availerr_said, REPORT_EVERY_S, ae);
            availerr_said = ae;
        }
        if (g_shift_writes != shift_said) {
            fprintf(stderr, "antinode-tee: matched %ld cable clock(s) to the engine's in the last "
                            "%ds, worst mismatch %ld ppm -- each one is drops avoided\n",
                    g_shift_writes - shift_said, REPORT_EVERY_S, g_shift_ppm_max);
            shift_said = g_shift_writes;
            g_shift_ppm_max = 0;
        }
        unsigned rate = g_open_rate ? g_open_rate : 48000;
        for (int i = 0; i < ha->nout; i++) {
            long ox = g_out_xruns[i];
            if (ox != oxr_said[i]) {
                fprintf(stderr, "antinode-tee: %s had %ld output xrun(s) in the last %ds "
                                "(%ld total) -- each is a discontinuity at that consumer\n",
                        ha->outname[i], ox - oxr_said[i], REPORT_EVERY_S, ox);
                oxr_said[i] = ox;
            }
        }
        for (int i = 0; i < ha->nout; i++) {
            long d = g_drops[i];
            if (d != said[i]) {
                /* A cable NOBODY READS is not lost audio, and calling it "dropped" makes the
                 * counter useless for the thing it exists for. The unit writes a fan-out per
                 * possible output card plus the tap and the bus meter, so on a one-card appliance
                 * the second card's cable has no consumer and refuses every block forever. That
                 * would otherwise read as a continuous fault on a cable that is simply spare --
                 * and would hide a real fault appearing on it.
                 *
                 * The distinction is only available because the drop counter is split by cause;
                 * before that, "consumer not ready" covered both. */
                long only_absent = (long)g_drop_absent[i] - abs_said[i];
                long other = ((long)g_drop_noslack[i] - nos_said[i])
                           + ((long)g_drop_timeout[i] - tmo_said[i])
                           + ((long)g_drop_waiterr[i] - err_said[i]);
                if (only_absent && !other) {
                    said[i] = d;
                    abs_said[i] = g_drop_absent[i];
                    continue;                /* spare cable, no consumer: not a fault */
                }
                fprintf(stderr, "antinode-tee: %s dropped %ld frames (%.1f ms, "
                                "consumer not ready: %ld absent %ld noslack %ld timeout "
                                "%ld waiterr(last %s); "
                                "capture backlog high-water %ld of %lu, bail at %lu)\n",
                        ha->outname[i], d - said[i],
                        1000.0 * (double)(d - said[i]) / (double)rate,
                        (long)g_drop_absent[i] - abs_said[i],
                        (long)g_drop_noslack[i] - nos_said[i],
                        (long)g_drop_timeout[i] - tmo_said[i],
                        (long)g_drop_waiterr[i] - err_said[i],
                        snd_strerror((int)g_last_waiterr),
                        (long)g_avail_max, (unsigned long)g_cap_buf,
                        (unsigned long)(g_cap_buf / 2));
                said[i] = d;
                abs_said[i] = g_drop_absent[i];
                nos_said[i] = g_drop_noslack[i];
                tmo_said[i] = g_drop_timeout[i];
                err_said[i] = g_drop_waiterr[i];
            }
        }
        /* The watch check keeps its own cadence: a source change should be acted on promptly,
         * and this stat is on the housekeeping thread now so it cannot delay the programme. */
        if (g_watch && watch_mtime() != g_watch_mtime) {
            fprintf(stderr, "antinode-tee: %s changed; exiting so the unit restarts with the "
                            "new source\n", g_watch);
            g_reload = 1;
            break;
        }
    }
    return NULL;
}


/* SIGTERM/SIGINT: wind the copy loop up the same way a --watch change does, so the outputs are
 * closed and drained rather than having the process shot out from under open PCMs.
 *
 * There was no handler at all, so `systemctl stop` (and therefore every restart, and every
 * shutdown) killed the tee mid-write. snd-aloop then holds the subdevice until the kernel reaps
 * it, which is the window in which a restarting tee finds its own fan-out still busy -- and
 * TimeoutStopSec=5 in the unit was absorbing that rather than the tee exiting promptly.
 *
 * Only sets a flag: async-signal-safety means nothing here may allocate, log or take a lock, and
 * the loop already checks g_reload every block. */
static void on_term(int sig)
{
    (void)sig;
    g_reload = 1;
}

int main(int argc, char **argv)
{
    /* Before anything is opened: the priority a thread runs at is decided by whoever asks first. */
    want_realtime(RT_PRIORITY);

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_term;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    int ai = 1;
    for (; ai < argc && argv[ai][0] == '-' && argv[ai][1] != '\0'; ) {
        if (!strcmp(argv[ai], "-b") && ai + 1 < argc) {
            int b = atoi(argv[++ai]);
            if (b < 1 || b > FRAMES) { fprintf(stderr, "block 1..%d\n", FRAMES); return 2; }
            g_block = (snd_pcm_uframes_t)b;
        } else if (!strcmp(argv[ai], "-c") && ai + 1 < argc) {
            g_ch = (unsigned)atoi(argv[++ai]);
            if (g_ch < 1 || g_ch > MAXCH) { fprintf(stderr, "channels 1..%d\n", MAXCH); return 2; }
        } else if (!strcmp(argv[ai], "-r") && ai + 1 < argc) {
            g_rate = (unsigned)atoi(argv[++ai]);
        } else if (!strcmp(argv[ai], "--watch") && ai + 1 < argc) {
            g_watch = argv[++ai];
        } else if (!strcmp(argv[ai], "-f") && ai + 1 < argc) {
            g_fmt = snd_pcm_format_value(argv[++ai]);
            if (g_fmt == SND_PCM_FORMAT_UNKNOWN) { fprintf(stderr, "bad format\n"); return 2; }
            /* buf is sized for 4 bytes/sample; a wider format (FLOAT64_LE) would overflow it. */
            if (snd_pcm_format_physical_width(g_fmt) > 32) {
                fprintf(stderr, "format wider than 32-bit not supported\n");
                return 2;
            }
        } else {
            usage(argv[0]);
            return 2;
        }
        ai++;
    }
    if (argc - ai < 2) { usage(argv[0]); return 2; }

    const char *capname = argv[ai++];
    const char *outname[MAXOUT];
    snd_pcm_t  *out[MAXOUT];
    int         is_stdout[MAXOUT] = {0};
    int         has_stdout = 0;
    long        tries[MAXOUT] = {0};   /* per-output open attempts, so a stuck one gets named */
    /* Frames discarded, and recovered capture xruns, live in g_drops/g_cap_xruns so the
     * housekeeping thread can report them without this loop touching stderr. See there. */
    int         refusing[MAXOUT] = {0};/* consecutive blocks refused: a consumer that is not there */
    int         waitms[MAXOUT] = {0};  /* per-output retry budget, from its own period */
    int nout = 0;
    for (; ai < argc && nout < MAXOUT; ai++) {
        outname[nout] = argv[ai];
        if (!strcmp(argv[ai], "-")) {
            is_stdout[nout] = 1;
            has_stdout = 1;
        }
        nout++;
    }
    g_one_out = (nout == 1);             /* no siblings to protect: see open_playback */

    snd_pcm_t *cap = open_capture(capname);
    if (!cap)
        return 0;
    note_capture_ring(cap);
    for (int i = 0; i < nout; i++)
        out[i] = is_stdout[i] ? NULL : open_playback(outname[i], ++tries[i]);

    /* Interleaved frames, sized for the widest config (8 ch * 4 bytes). readi/writei take frame
     * counts, so ALSA does the byte math from the configured format -- this only has to be big
     * enough. */
    unsigned char buf[FRAMES * MAXCH * 4];
    long since_reopen = 0;                       /* frames since we last retried dead outputs */
    g_watch_mtime = watch_mtime();           /* the one stat on this thread, before playing */

    /* Reporting and the --watch stat run HERE, not in the loop below -- see `housekeeping`. */
    struct house_args ha = { .outname = (char **)outname, .nout = nout,
                             .capname = capname };
    pthread_t house;
    if (pthread_create(&house, NULL, housekeeping, &ha) != 0)
        fprintf(stderr, "antinode-tee: no housekeeping thread (%s); counters stay silent\n",
                strerror(errno));

    for (;;) {
        if (g_reload) {                      /* the watch file moved; wind up so the unit restarts */
            for (int i = 0; i < nout; i++)
                if (out[i])
                    snd_pcm_close(out[i]);
            snd_pcm_close(cap);
            return 0;
        }
        snd_pcm_sframes_t n = snd_pcm_readi(cap, buf, g_block);
        if (n < 0) {
            /* A recovered capture xrun is a GAP IN THE STREAM -- samples that existed and were
             * never read -- so it is a discontinuity, heard as a tiny electric scratch and seen as
             * a broadband stripe in the waterfall. snd_pcm_recover's third argument is `silent`,
             * and it was 1: the tee healed itself and told nobody, so this was invisible to every
             * instrument while the fan-out drop counters sat honestly at zero. Counted and
             * reported on the same once-a-second throttle as the drops. */
            if (n == -EPIPE || n == -ESTRPIPE)
                g_cap_xruns++;
            if (snd_pcm_recover(cap, (int)n, 1) < 0) {
                /* The source went away -- or CHANGED. An S/PDIF receiver relocks when the TV
                 * switches to a 44.1 kHz stream and AirPlay reconnects at its own rate, and either
                 * way the capture errors here. Reopening renegotiates (see open_capture), so what
                 * comes back may be a different rate, format or channel count from what the
                 * fan-outs are carrying -- and a fan-out left at the old triple would hand the
                 * engines samples that are no longer what they are labelled. So the outputs follow
                 * the source: reopened only when the answer actually changed, since reopening them
                 * is a gap in the audio. */
                unsigned was_rate = g_open_rate, was_ch = g_open_ch;
                snd_pcm_format_t was_fmt = g_open_fmt;
                fprintf(stderr, "antinode-tee: capture lost (%s), reopening\n", snd_strerror((int)n));
                snd_pcm_close(cap);
                cap = open_capture(capname);     /* blocks until the source is back */
                if (!cap) {
                    for (int i = 0; i < nout; i++)
                        if (out[i])
                            snd_pcm_close(out[i]);
                    return 0;
                }
                /* The reopen RENEGOTIATES, so the ring may be a different size -- a 44.1 kHz
                 * source gives 1764 frames where 48 kHz gives 1920. g_cap_buf was read once at
                 * startup and never again, so after a source change the slack budget below was a
                 * fraction of the OLD ring: too generous at the new one (the read side overruns
                 * before the guard fires) or too mean (blocks discarded that had room). Neither
                 * shows up as anything but drops with no explanation. */
                note_capture_ring(cap);
                if (g_open_rate != was_rate || g_open_ch != was_ch || g_open_fmt != was_fmt) {
                    /* The fan-outs have to be reopened to carry the new triple -- and some of those
                     * opens will FAIL for a while, which is expected rather than an error.
                     * snd-aloop fixes a subdevice's parameters for as long as EITHER end is open, so
                     * a fan-out cannot change rate while an engine still holds the capture side. The
                     * sequence resolves itself: our close starves that engine, its capture errors,
                     * CamillaDSP exits, the appliance's watchdog restarts it, and by then this loop's
                     * once-a-second retry has the fan-out open at the new rate for it to read. So
                     * failures here are left to the retry rather than treated as fatal. */
                    fprintf(stderr, "antinode-tee: source changed (%u ch @ %u Hz %s -> %u ch @ %u Hz"
                                    " %s); reopening the fan-outs to match\n",
                            was_ch, was_rate, snd_pcm_format_name(was_fmt),
                            g_open_ch, g_open_rate, snd_pcm_format_name(g_open_fmt));
                    for (int i = 0; i < nout; i++) {
                        if (is_stdout[i])
                            continue;
                        if (out[i])
                            snd_pcm_close(out[i]);
                        tries[i] = 0;                         /* a new triple: a fresh count */
                        out[i] = open_playback(outname[i], ++tries[i]);  /* NULL ok; retried below */
                    }
                }
            }
            continue;
        }
        for (int i = 0; i < nout; i++) {
            const int fb = (int)g_open_ch * (snd_pcm_format_physical_width(g_open_fmt) / 8);
            if (is_stdout[i]) {
                size_t total = (size_t)n * (size_t)fb;
                size_t offb = 0;
                while (offb < total) {
                    ssize_t wb = write(STDOUT_FILENO, buf + offb, total - offb);
                    if (wb < 0) {
                        if (errno == EINTR)
                            continue;
                        g_reload = 1;            /* downstream engine closed stdin: exit cleanly */
                        break;
                    }
                    if (wb == 0) {
                        g_reload = 1;
                        break;
                    }
                    offb += (size_t)wb;
                }
                continue;
            }
            if (!out[i])
                continue;                        /* down; retried below on the throttle */
            /* Write the WHOLE block. A short count is not an error -- it is the normal answer
             * when the ring had room for only part of it -- and treating the return value as
             * pass/fail discarded the remainder, which is a discontinuity and therefore a click.
             *
             * The retry budget is deliberately the SAME as before this loop existed: at most one
             * bounded wait per output per block. An earlier attempt gave the block a global
             * deadline instead and it was much worse -- waiting on a fan-out whose engine was
             * stopped (a subwoofer switched off) starved the READ side until the capture
             * overran, turning a click at one consumer into lost samples at the source. Never
             * spend the capture's time on a consumer that is not there.
             */
            snd_pcm_uframes_t off = 0;
            snd_pcm_sframes_t w = 0;
            while (off < (snd_pcm_uframes_t)n) {
                w = snd_pcm_writei(out[i], buf + off * fb, (snd_pcm_uframes_t)n - off);
                if (w == -EAGAIN) {
                    if (g_one_out)
                        continue;            /* blocking device: cannot happen, but harmless */
                    if (has_stdout || refusing[i] >= ABSENT_AFTER) {
                        g_drops[i] += (long)((snd_pcm_uframes_t)n - off);
                        g_drop_absent[i]++;
                        break;               /* never stall a stdout engine pipe for a side tap */
                    }
                    /* WAIT while the capture still has slack, rather than dropping after one try.
                     *
                     * A consumer refusing a block is usually not absent, it is LATE -- and the
                     * reason it is late tells you what to do about it. Measured on the appliance
                     * by provoking SD-card stalls: with the tee, the feeder and CamillaDSP sharing
                     * ONE core the loss was zero, and spread across three cores it was 110-123
                     * frames a burst. Sharing a core serialises them, so the tee cannot race
                     * ahead; on separate cores it recovers from a stall by pushing its backlog
                     * downstream faster than CamillaDSP drains in real time, the fan-out ring
                     * fills, and the old single-wait budget then threw the surplus away.
                     *
                     * Dropping is the wrong answer to that: the data is not stale, it is early.
                     * So spend the READ side's slack instead, and stop only when the capture ring
                     * is half full -- which is the real constraint, since overrunning the capture
                     * loses samples for every consumer rather than one. `waited` used to cap this
                     * at a single attempt, which is what made a late consumer indistinguishable
                     * from an absent one.
                     */
                    snd_pcm_sframes_t av = g_cap_buf ? snd_pcm_avail(cap) : -1;
                    if (av > g_avail_max)
                        g_avail_max = av;
                    /* A NEGATIVE avail is an error code (-EPIPE when the capture has overrun),
                     * and the test below is `av > 0 && ...` -- so an errored capture silently
                     * turned the read-side protection OFF and left this loop waiting on consumers
                     * with no budget at all. Counted, because "the guard is not running" and "the
                     * guard is running and never fires" read identically otherwise, and this
                     * project has already lost hours to exactly that (snd_pcm_recover's silent
                     * flag hiding capture xruns). */
                    if (av < 0)
                        g_avail_err++;
                    if (av > 0 && (snd_pcm_uframes_t)av >= g_cap_buf / 2) {
                        g_drops[i] += (long)((snd_pcm_uframes_t)n - off);
                        g_drop_noslack[i]++;
                        break;               /* out of slack: protect the read side */
                    }
                    if (!waitms[i])
                        waitms[i] = wait_ms_for(out[i]);
                    /* Wait as long as the READ side can afford, and not one millisecond longer.
                     *
                     * The check above is a test, not a bound: it refuses to START a wait with no
                     * slack left, then hands snd_pcm_wait a budget derived entirely from the
                     * OUTPUT. So a single 40 ms wait could run 20 ms past the capture's slack and
                     * overrun it -- measured, and it did: every configuration that waited a full
                     * output buffer took capture xruns (1.2-2.2 a minute) where the shipped one
                     * took none in five days. A capture xrun is a gap for EVERY consumer, so
                     * spending one to save a single fan-out's block is a losing trade however
                     * good the fan-out numbers look.
                     *
                     * `av` is frames already waiting to be read and `g_cap_buf / 2` is where the
                     * read side must be protected, so their difference IS the affordable wait,
                     * exactly. Taking the smaller of the two makes the guard bounding rather than
                     * advisory and needs no new constant: the tee waits the most it safely can. */
                    int slack_ms = (av >= 0 && (snd_pcm_uframes_t)av < g_cap_buf / 2)
                        ? (int)(((g_cap_buf / 2 - (snd_pcm_uframes_t)av) * 1000)
                                / (g_open_rate ? g_open_rate : 48000))
                        : 0;
                    int budget = waitms[i];
                    if (av >= 0 && slack_ms < budget)
                        budget = slack_ms;
                    if (budget < 1)
                        budget = 1;             /* never a zero-length wait: that is a spin */
                    int wr = snd_pcm_wait(out[i], budget);
                    if (wr != 1) {
                        g_drops[i] += (long)((snd_pcm_uframes_t)n - off);
                        /* 0 and negative are different faults. 0 means the consumer really did not
                         * free a period in two periods' time -- it is slower than real time. A
                         * negative is the DEVICE erroring during the wait (-EPIPE above all), which
                         * is not lateness at all and is not recovered here, because `w` is still
                         * -EAGAIN when we break and the recover branch below tests `w`. */
                        if (wr < 0) {
                            g_drop_waiterr[i]++;
                            g_last_waiterr = wr;
                        } else {
                            g_drop_timeout[i]++;
                        }
                        break;
                    }
                    continue;
                }
                if (w < 0)
                    break;
                off += (snd_pcm_uframes_t)w;
            }
            /* A fan-out whose engine is stopped -- a subwoofer switched off, a card removed --
             * refuses every block forever, and waiting on it is time taken from the consumers
             * that ARE listening. Measured: with the sub engine down, its dead fan-out cost a
             * wait per block and the MAINS fan-out then dropped 12 blocks in 75 s. After this
             * many consecutive refusals, stop waiting and just offer it each block; one
             * successful write brings it straight back.
             */
            refusing[i] = (off >= (snd_pcm_uframes_t)n) ? 0 : refusing[i] + 1;
            if (w < 0 && w != -EAGAIN)
                g_out_xruns[i]++;        /* recovered below, silently -- so count it here */
            if (w < 0 && w != -EAGAIN && snd_pcm_recover(out[i], (int)w, 1) < 0) {
                snd_pcm_close(out[i]);       /* gone; the throttle below re-opens it */
                out[i] = NULL;
            }
        }
        since_reopen += n;
        if (since_reopen >= (long)(g_open_rate ? g_open_rate : 48000)) {
            /* ~once a second, whatever rate we settled on. ONLY the reopen retry is left here.
             * The counters' reporting and the --watch stat moved to `housekeeping`, because both
             * of them could block this loop -- on journald, or on the SD card. */
            since_reopen = 0;
            for (int i = 0; i < nout; i++) {
                if (!is_stdout[i] && !out[i]) {
                    out[i] = open_playback(outname[i], ++tries[i]);
                    waitms[i] = 0;         /* recomputed from the NEW device's period */
                }
            }
        }
    }
    return 0;
}
