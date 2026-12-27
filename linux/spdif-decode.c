/*
 * spdif-decode -- biphase-mark decode of oversampled S/PDIF, to interleaved S16_LE stereo.
 *
 * Reads what spdif-capture writes: raw pin samples, 32 per little-endian word, earliest sample in
 * bit 0. Writes 16-bit stereo PCM on stdout, and a report on stderr.
 *
 * C, not Python, and not because C is nicer: at 4x oversampling this chews 24.576 million samples
 * a second, and AGENTS.md section 2 is unambiguous -- "Python never touches a sample in real time".
 * This is the same rule antinode-tee.c lives under.
 *
 * ## How biphase-mark falls out of run lengths
 *
 * BMC puts a transition at every bit boundary, and an EXTRA one mid-bit for a 1. So with the pin
 * sampled at 4x the 6.144 MHz half-cell rate, the interval between transitions is only ever:
 *
 *     ~4 samples  = one half-cell   -> half of a `1`
 *     ~8 samples  = one bit period  -> a `0`
 *     ~12 samples = three half-cells -> ILLEGAL in data, and that is the point
 *
 * The 12 never occurs in encoded data, which is exactly why the standard uses it for the preamble:
 * the subframe markers deliberately violate the coding so they cannot be counterfeited by any
 * payload. Measured on the first real capture from GPIO12, the runs came out at 4 and 8 exactly as
 * predicted, which is what confirmed the wiring before a single sample was decoded.
 *
 * The three preambles, as run lengths in half-cells (all 8 half-cells long, all starting with the
 * 3 that cannot appear in data):
 *
 *     B / Z : 3 1 1 3   start of a 192-frame block, and channel A
 *     M / X : 3 3 1 1   channel A (left)
 *     W / Y : 3 2 1 2   channel B (right)
 *
 * ## Why parity is the gate for PCM
 *
 * docs/backlog.md's gate ("zero CRC failures") is an AC-3 test, and there is no CRC in linear PCM.
 * There IS a parity bit: slot 31 is set so slots 4..31 hold an even number of ones. It covers every
 * subframe rather than every 1536 samples, so for a PCM bring-up it is a STRONGER check than the
 * AC-3 gate, not a weaker substitute. A decoder that is subtly out of alignment produces plausible
 * audio and fails parity immediately.
 *
 * Build: gcc -O2 -o spdif-decode spdif-decode.c
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <math.h>

/* Nominal samples per half-cell: 24.576 MHz / 6.144 MHz. Overridable, because the TV's clock is
 * its own and the capture rate is ours -- they are never exactly 4.000 apart. */
static double cell = 4.0;
static int histogram = 0;
static int quiet = 0;
static double srate = 24576000.0;   /* the capture rate, for the frame-rate check */
/* Runs this short cannot be a half-cell (nominally 4 samples) and are treated as noise: the run
 * and its neighbours are merged back into one. Measured on the first GPIO12 capture, runs of 1-2
 * samples accounted for 40k of 825k transitions and were destroying roughly 19 subframes in 20.
 * 0 disables, which is how you tell a noisy input from a decoder bug. */
static int deglitch = 2;
static int dump_runs = 0;
static int discover = 0;
static int context = 0;
static int glitch_ctx = 0;
static int forensics = 0;
static long chunk_samples = 262144;  /* 32768-byte chunk = 8192 words = 262144 samples */
/* Clock recovery instead of naive run-length classification. See the block comment on
 * recover_clock() for why this exists and what it fixes. */
static int pll = 0;
static int selftest = 0;
/* Process as the samples arrive instead of after EOF. The batch path reads the WHOLE input into a
 * run-length array before decoding a single subframe, which is right for analysis -- histograms,
 * preamble discovery, glitch forensics all want the whole capture in hand -- and useless for a
 * daemon, where EOF never comes and nothing is ever emitted. That is not a theoretical concern: it
 * is exactly how the bridge failed, with ffmpeg reporting "could not find codec parameters"
 * because it had been handed nothing at all. */
static int stream_mode = 0;
static int from_s16 = 0;
/* --probe: decide what the TV is actually sending, and say so, instead of letting ffmpeg fail.
 *
 * The payload of an S/PDIF frame is either linear PCM -- in which case the subframe samples ARE the
 * audio -- or an IEC 61937 bitstream, in which case they are a container whose bursts begin
 * Pa=0xF872, Pb=0x4E1F. Nothing in the biphase layer distinguishes them; only the payload does, and
 * this program is the one that has the payload.
 *
 * It exists because the TV silently switched from AC-3 to PCM between two sessions, and the whole
 * chain then failed in a way that named nothing: ffmpeg's spdif demuxer found no codec parameters
 * and produced no output, so `spdif-out` sat in its priming wait having never printed a line, while
 * the capture and decode stages both reported perfect health. Four processes alive, zero audio, and
 * no error anywhere. */
static int probe_mode = 0;
static long probe_samples = 96000;      /* one second of stereo frames */

/* --expect: what the caller has already decided this stream is, so that a CHANGE can be acted on.
 *
 * The TV picks its output format from the material -- stereo PCM for most things, a bitstream for
 * surround -- and switches whenever the content does. A format decided once at startup is therefore
 * wrong within the hour, and the two failures are not symmetrical:
 *
 *   * PCM path fed a bitstream: **a raw AC-3 burst interpreted as PCM is full-scale white noise.**
 *     That is the loudest sound this appliance can make, into a corrected room, at whatever volume
 *     the listener had set for dialogue. It must be caught in the audio path, not by a supervisor
 *     noticing later, so the first burst header MUTES immediately and a second one confirms and
 *     exits. A lone false positive costs a few hundred milliseconds of silence; at two specific
 *     16-bit values in sequence its rate is about one per twelve hours per stream.
 *   * bitstream path fed PCM: ffmpeg simply stops producing, which is silence. No hazard, so this
 *     one only has to be reasonably prompt.
 */
static int expect_bitstream = -1;       /* -1 = no expectation, 0 = pcm, 1 = bitstream */
static int out_channels = 2;
static int inject = 0;   /* glitches per 1000 samples, for the selftest generator */
static double reject = 0.80;   /* an edge closer than this * T to the last ACCEPTED edge is noise */
static double loop_gain = 1.0 / 64.0;

/* Run-length classification. Boundaries sit between the nominal 1, 2 and 3 half-cell lengths
 * rather than at them, so ordinary jitter cannot reclassify a run. */
static int classify(int run)
{
    if (run < cell * 1.5) return 1;
    if (run < cell * 2.5) return 2;
    if (run < cell * 3.5) return 3;
    return 4;                        /* too long to be S/PDIF at all: lost lock */
}

struct stats {
    long transitions, runs_bad;
    long pre_b, pre_m, pre_w, pre_unknown;
    long subframes, parity_err, invalid;
    long resyncs;
    long fail_short, fail_violation, fail_three, fail_framing, fail_parity;
    long bits_at_fail[32];
    long best_chain;
};

/* One decoded subframe: 28 data bits, slots 4..31. */
static int decode_subframe(const int *rl, int n, int *used, uint32_t *out_bits)
{
    /* rl is the run-length stream in half-cells, starting just after a preamble. Consume until 28
     * bits are decoded: a 2 is one `0` bit; two consecutive 1s are one `1` bit. */
    int bits = 0, i = 0;
    uint32_t v = 0;
    while (bits < 28) {
        if (i >= n) { *used = bits; return -1; }  /* ran out of input mid-subframe */
        if (rl[i] == 2) {
            i++;                                   /* a 0 */
        } else if (rl[i] == 1) {
            if (i + 1 >= n) { *used = bits; return -1; }
            if (rl[i + 1] != 1) { *used = bits; return -2; }  /* lone half-cell: coding violation */
            v |= 1u << bits;
            i += 2;
        } else {
            *used = bits;                          /* report how far we got */
            return -3;                             /* a 3 here means the preamble was misplaced */
        }
        bits++;
    }
    *used = i;
    *out_bits = v;
    return 0;
}

/* Clock recovery: turn raw sample-run lengths into half-cell counts, ignoring noise.
 *
 * WHY THE NAIVE VERSION CANNOT WORK. Classifying each run independently trusts every edge, so a
 * single spurious transition splits one real interval into two false ones and corrupts the stream
 * until the next resync. Measured on this hardware: a 5% glitch rate destroyed ~95% of subframes,
 * and four separate hardware fixes (output-stability cap, supply decoupling, a genuinely miswired
 * gate, and 101 ohm of series termination) moved that rate not at all -- 5.43, 5.09, 5.96, 5.39
 * percent. The signal is as good as it is going to get; the decoder has to stop being fragile.
 *
 * WHAT EVERY REAL RECEIVER DOES. Recover the bit clock, then sample the CENTRE of each cell. A
 * glitch that occurs between sampling instants is never seen at all. This is the software form of
 * that: intervals are measured from the last ACCEPTED edge, not from the last edge, and an edge
 * arriving closer than `reject` * T is discarded as noise. Because the interval keeps accumulating
 * across a discarded edge, a glitch PAIR -- a transition and its partner back to the same level --
 * merges transparently into the real interval it interrupted. No special case is needed for it.
 *
 * WHY THIS NEEDS 8x SAMPLING. At 4x a half-cell is 4 samples and jitters over 3-5, while glitches
 * run 1-3: the distributions OVERLAP and no threshold separates them. That is why deglitching at 2
 * barely helped and at 3 made things worse by eating real data. At 8x a half-cell sits at 7-9 and
 * the noise is flat across 1-6, so a threshold at 0.8 * T cleanly rejects the noise and keeps every
 * real half-cell. The extra bandwidth (6.14 MB/s) is what buys the separation.
 *
 * T adapts slowly, because the TV's clock is its own and the capture clock is ours -- they are
 * never exactly 8.000 samples per half-cell, and a fixed T would drift out of tolerance.
 */
static size_t recover_clock(int *rl, size_t n, double T0, long *rejected, long *lost, double *T_out)
{
    double T = T0, d = 0;
    size_t w = 0;
    for (size_t k = 0; k < n; k++) {
        d += rl[k];
        if (d < reject * T) { (*rejected)++; continue; }   /* noise: keep accumulating */
        int q = (int)(d / T + 0.5);                        /* nearest whole half-cell */
        if (q < 1) q = 1;
        if (q > 3) { rl[w++] = 4; (*lost)++; d = 0; continue; }
        rl[w++] = q;
        /* Only learn from intervals that already agree with the current estimate. Under noise a
         * corrupted interval drags T down, which lowers the rejection threshold, which admits more
         * noise -- a runaway that made the first version of this WORSE than no clock at all
         * (115 subframes against the naive decoder's 697, measured). */
        double per = d / q;
        if (per > 0.85 * T && per < 1.15 * T)
            T += loop_gain * (per - T);
        if (T < T0 * 0.5) T = T0 * 0.5;                    /* never let the loop run away */
        if (T > T0 * 2.0) T = T0 * 2.0;
        d = 0;
    }
    *T_out = T;
    return w;
}

/* Try to read ONE subframe starting at run `i`, ASSUMING NOTHING about the preamble pattern.
 *
 * The only thing taken on trust is the length: a preamble occupies 4 of the 32 time slots, so it
 * is 8 half-cells, however many runs that turns out to be. Everything else -- which run patterns
 * are legal, how many runs a preamble spans -- is left for the data to say.
 *
 * Returns runs consumed, or -1. Writes the preamble's run pattern into `pat` as digits.
 */
static int try_subframe(const int *rl, size_t n, size_t i, char *pat, uint32_t *bits)
{
    int hc = 0;
    size_t j = i;
    int np = 0;
    while (j < n && hc < 8 && np < 8) { hc += rl[j]; pat[np++] = (char)('0' + rl[j]); j++; }
    pat[np] = 0;
    if (hc != 8) return -1;                 /* did not land on a slot boundary */
    int used = 0;
    if (decode_subframe(&rl[j], n - j, &used, bits)) return -1;
    return (int)(j - i) + used;
}

/* Match the four run lengths after a leading 3 against the preamble table. */
static char preamble_of(const int *rl)
{
    if (rl[0] != 3) return 0;
    if (rl[1] == 1 && rl[2] == 1 && rl[3] == 3) return 'B';
    if (rl[1] == 3 && rl[2] == 1 && rl[3] == 1) return 'M';
    if (rl[1] == 2 && rl[2] == 1 && rl[3] == 2) return 'W';
    return '?';
}

/* Generate a known-good S/PDIF sample stream, so the decoder can be tested against ground truth.
 *
 * Every measurement so far has been against a signal whose correct answer nobody knows: when the
 * decode failed there was no way to tell a decoder bug from a dirty wire, and I spent four hardware
 * changes finding out it was the decoder. This closes that gap. It emits exactly what the standard
 * says, at a chosen samples-per-half-cell, with optional injected glitches -- so "does the decoder
 * work" and "is the signal clean" become separate questions with separate answers.
 *
 * Encoding is the definition of biphase-mark: toggle at the start of every bit, and toggle again
 * mid-bit for a 1. Preambles are emitted as their half-cell run patterns, which is the one place
 * the coding is deliberately violated.
 */
static const int PRE_B[4] = {3,1,1,3};
static const int PRE_M[4] = {3,3,1,1};
static const int PRE_W[4] = {3,2,1,2};

struct enc { unsigned char *buf; size_t cap, n; int level; double T, frac; };

static void emit_halfcells(struct enc *e, int count)
{
    /* One run of `count` half-cells at the current level, then flip. */
    double want = count * e->T + e->frac;
    long ns = (long)(want + 0.5);
    e->frac = want - ns;
    for (long i = 0; i < ns; i++) {
        if (e->n == e->cap) { e->cap *= 2; e->buf = realloc(e->buf, e->cap); }
        e->buf[e->n++] = (unsigned char)e->level;
    }
    e->level ^= 1;
}

static void emit_bit(struct enc *e, int bit)
{
    if (bit) { emit_halfcells(e, 1); emit_halfcells(e, 1); }
    else     { emit_halfcells(e, 2); }
}

static void emit_subframe(struct enc *e, const int *pre, uint32_t audio24)
{
    for (int i = 0; i < 4; i++) emit_halfcells(e, pre[i]);
    uint32_t bits = audio24 & 0xFFFFFFu;         /* slots 4..27 */
    /* V=0 U=0 C=0, then P so that slots 4..31 hold an even number of ones. */
    int ones = __builtin_popcount(bits);
    bits |= ((ones & 1) ? 1u : 0u) << 27;        /* parity bit */
    for (int b = 0; b < 28; b++) emit_bit(e, (bits >> b) & 1);
}

/* Embed IEC 61937 burst headers in the generated payload, so the format-change SAFETY path can be
 * tested without waiting for the TV to switch. The decoder takes its sample as bits[23:8], so a
 * subframe payload of 0xF87200 arrives as 0xF872 and 0x4E1F00 as 0x4E1F -- Pa then Pb, which is
 * exactly what it watches for. Real AC-3 sends a header every 1536 frames; 64 here keeps the
 * 400-frame generator short while still producing several. */
static int selftest_bursts = 0;

static int run_selftest(double T, int glitch_per_1000)
{
    struct enc e = { malloc(1 << 20), 1 << 20, 0, 0, T, 0.0 };
    const int FRAMES = 400;
    uint32_t *sent = malloc(sizeof(uint32_t) * FRAMES * 2);
    unsigned seed = 12345;
    for (int f = 0; f < FRAMES; f++) {
        seed = seed * 1103515245u + 12345u;
        uint32_t a = (seed >> 8) & 0xFFFFFFu;
        seed = seed * 1103515245u + 12345u;
        uint32_t b = (seed >> 8) & 0xFFFFFFu;
        if (selftest_bursts && f % 64 == 0) { a = 0xF87200u; b = 0x4E1F00u; }
        sent[f*2] = a; sent[f*2+1] = b;
        emit_subframe(&e, (f % 192 == 0) ? PRE_B : PRE_M, a);
        emit_subframe(&e, PRE_W, b);
    }
    /* Noise modelled on what was actually MEASURED on the wire, not on what is easy to generate.
     * The real glitch population is flat across 1-6 samples wide, so inverting a single sample
     * (the obvious model) understates the damage badly: it makes the naive decoder look 96%
     * healthy at a glitch rate where the real signal yields 7%. Width is what destroys a decode,
     * because a wide glitch can swallow a whole half-cell. */
    long injected = 0;
    if (glitch_per_1000 > 0) {
        for (size_t i = 1; i + 8 < e.n; i++) {
            seed = seed * 1103515245u + 12345u;
            if ((seed >> 16) % 1000 < (unsigned)glitch_per_1000) {
                seed = seed * 1103515245u + 12345u;
                int width = 1 + (int)((seed >> 16) % 6);      /* 1..6, flat, as measured */
                for (int k = 0; k < width; k++) e.buf[i + k] ^= 1;
                injected++;
                i += width;
            }
        }
    }
    /* Pack to the wire format spdif-capture writes: 32 samples per LE word, bit 0 earliest. */
    size_t words = e.n / 32;
    uint32_t *w = malloc(words * 4);
    for (size_t i = 0; i < words; i++) {
        uint32_t v = 0;
        for (int b = 0; b < 32; b++) if (e.buf[i*32 + b]) v |= 1u << b;
        w[i] = v;
    }
    fprintf(stderr, "selftest: %d frames, T=%.3f, %ld glitches injected, %zu samples\n",
            FRAMES, T, injected, e.n);
    FILE *out = fopen("/tmp/spdif_selftest.bin", "wb");
    fwrite(w, 4, words, out);
    fclose(out);
    fprintf(stderr, "wrote /tmp/spdif_selftest.bin -- decode it to check\n");
    free(e.buf); free(sent); free(w);
    return 0;
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--cell") && i + 1 < argc) cell = atof(argv[++i]);
        else if (!strcmp(argv[i], "--histogram")) histogram = 1;
        else if (!strcmp(argv[i], "--quiet")) quiet = 1;
        else if (!strcmp(argv[i], "--rate") && i + 1 < argc) srate = atof(argv[++i]);
        else if (!strcmp(argv[i], "--deglitch") && i + 1 < argc) deglitch = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--dump-runs") && i + 1 < argc) dump_runs = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--discover")) discover = 1;
        else if (!strcmp(argv[i], "--context") && i + 1 < argc) context = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--glitch-context") && i + 1 < argc) glitch_ctx = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--forensics") && i + 1 < argc) forensics = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--chunk-samples") && i + 1 < argc) chunk_samples = atol(argv[++i]);
        else if (!strcmp(argv[i], "--pll")) pll = 1;
        else if (!strcmp(argv[i], "--selftest")) selftest = 1;
        else if (!strcmp(argv[i], "--selftest-bitstream")) { selftest = 1; selftest_bursts = 1; }
        else if (!strcmp(argv[i], "--stream")) stream_mode = 1;
        else if (!strcmp(argv[i], "--from-s16")) { from_s16 = 1; stream_mode = 1; }
        else if (!strcmp(argv[i], "--probe")) { probe_mode = 1; stream_mode = 1; }
        else if (!strcmp(argv[i], "--expect") && i + 1 < argc) {
            const char *w = argv[++i];
            if (!strcmp(w, "pcm")) expect_bitstream = 0;
            else if (!strcmp(w, "bitstream")) expect_bitstream = 1;
            else { fprintf(stderr, "--expect takes pcm or bitstream\n"); return 2; }
        }
        else if (!strcmp(argv[i], "--out-channels") && i + 1 < argc)
            out_channels = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--probe-samples") && i + 1 < argc)
            probe_samples = atol(argv[++i]);
        else if (!strcmp(argv[i], "--inject") && i + 1 < argc) inject = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--reject") && i + 1 < argc) reject = atof(argv[++i]);
        else if (!strcmp(argv[i], "--gain") && i + 1 < argc) loop_gain = atof(argv[++i]);
        else {
            fprintf(stderr, "usage: spdif-decode [--cell N] [--histogram] [--quiet] < raw > pcm\n");
            return 2;
        }
    }

    if (selftest) return run_selftest(cell, inject);

    /* ---- --from-s16: the same stream, entered one stage later -------------------------------
     *
     * A USB front end (the Pico board) delivers the S/PDIF subframe payload as S16_LE stereo
     * ALREADY -- it did the biphase decode itself. So everything above this point is redundant for
     * it, but one thing below is not, and it is the reason this mode lives in THIS program rather
     * than in a new one.
     *
     * `spdif-decode` owns two jobs. The first, turning a biphase waveform into subframes, genuinely
     * does not apply to a USB source. The second is the bitstream/PCM decision AND the hazard bound
     * on getting it wrong: **a raw AC-3 burst interpreted as linear PCM is full-scale white noise**,
     * the loudest sound this appliance can make, into a corrected room, at a volume the listener set
     * for dialogue. The mute below is per sample, so the exposure is ONE SAMPLE rather than however
     * long a supervising loop takes to notice, and the exit codes are the same 10 and 11 the shell
     * loop already re-routes on.
     *
     * Writing a separate small tool for the USB path would have quietly left that behind. Keeping it
     * here means one implementation of the rule, and one guard judging both entry points.
     *
     * Channel order needs no work: pico_spdif_rx block-aligns its FIFO to sync-B, so the words
     * arrive already interleaved A,B -- left, right -- and this only has to count them.
     */
    if (from_s16) {
        /* A REAL BUFFER, not NULL. `setvbuf(stdout, NULL, _IOFBF, 1024)` does not give you 1024:
         * with a NULL buffer glibc allocates its own on the next write and takes the length from
         * the stream's block size, which for a pipe is 8192. This call returned 0 and paced
         * nothing, so the stage downstream received 2048-frame lumps 42.67 ms apart -- measured
         * with `strace -e trace=write` on 2026-09-19, 8192 bytes every time.
         *
         * That is the same 2050-frame number c0d208b went looking for and thought it had fixed.
         * The sibling call further down always passed a real array, which is why the probe path
         * paced correctly and this one did not. */
        static char s16_outbuf[1024];
        setvbuf(stdout, s16_outbuf, _IOFBF, sizeof s16_outbuf);   /* 5.3 ms of pacing */
        if (out_channels < 2 || out_channels > 8) {
            fprintf(stderr, "--out-channels must be 2..8\n");
            return 2;
        }
        int16_t w, outbuf[8];
        uint16_t prev = 0;
        long nsub = 0, bursts = 0, last_burst = 0, mute_since = 0;
        int muted = 0, have_left = 0;
        int16_t pending_left = 0;
        int probe_peak = 0;

        while (fread(&w, 2, 1, stdin) == 1) {
            uint16_t cur = (uint16_t)w;
            nsub++;
            if (prev == 0xF872u && cur == 0x4E1Fu) { bursts++; last_burst = nsub; }
            prev = cur;

            if (probe_mode) {
                int mag = (int16_t)cur < 0 ? -(int)(int16_t)cur : (int)(int16_t)cur;
                if (mag > probe_peak) probe_peak = mag;
                if (nsub >= probe_samples) {
                    fprintf(stderr, "format: %s (%ld burst headers in %ld subframes, peak %d)\n",
                            bursts ? "bitstream" : "pcm", bursts, nsub, probe_peak);
                    return bursts ? 0 : 1;
                }
                continue;
            }

            /* The mute is the safety and it is per sample. The exit below is the decision. */
            if (expect_bitstream == 0 && bursts > 0 && !muted) { muted = 1; mute_since = nsub; }

            if (!have_left) { pending_left = (int16_t)cur; have_left = 1; }
            else {
                have_left = 0;
                outbuf[0] = pending_left;
                outbuf[1] = (int16_t)cur;
                for (int c = 2; c < out_channels; c++) outbuf[c] = 0;
                if (muted) memset(outbuf, 0, (size_t)out_channels * sizeof(int16_t));
                fwrite(outbuf, sizeof(int16_t), (size_t)out_channels, stdout);
            }

            if (expect_bitstream == 0 && bursts >= 2) {
                fflush(stdout);
                fprintf(stderr, "format changed: PCM -> bitstream (%ld burst headers); "
                                "muted and exiting so the caller can re-route\n", bursts);
                return 10;
            }
            if (expect_bitstream == 0 && muted && nsub - mute_since > 96000) {
                muted = 0; bursts = 0;      /* one burst and no second: a fluke, not a switch */
            }
            if (expect_bitstream == 1 && nsub - last_burst > 192000) {
                fflush(stdout);
                fprintf(stderr, "format changed: bitstream -> PCM (no burst header in ~2 s); "
                                "exiting so the caller can re-route\n");
                return 11;
            }
        }
        fflush(stdout);
        if (probe_mode) {
            /* End of input before the sample budget -- a file, or a source that stopped. Report
             * what was actually seen. Returning "no framing" here because the budget was not
             * reached would say the TV is off when the evidence says otherwise; only ZERO
             * subframes means no framing. */
            if (nsub == 0) {
                fprintf(stderr, "format: no framing (no data)\n");
                return 2;
            }
            fprintf(stderr, "format: %s (%ld burst headers in %ld subframes, peak %d)\n",
                    bursts ? "bitstream" : "pcm", bursts, nsub, probe_peak);
            return bursts ? 0 : 1;
        }
        return 0;
    }

    if (stream_mode) {
        /* Runs are classified the moment they close, so the array is always decodable and no
         * second pass is needed. Deglitching and clock recovery are deliberately absent here: both
         * want a whole capture to reason over, and with the DMA underflow fixed the signal no
         * longer needs them -- 13 spurious runs in a 20 s capture, against 31341 before.
         *
         * A subframe is 4 preamble runs plus at most 56 data runs, so keeping a tail of 128
         * guarantees a subframe is never split across a flush. */
        enum { CAP = 1 << 16, TAIL = 128 };
        static int rl[CAP];
        size_t n = 0, i = 0;
        int last = -1, run = 0;
        int16_t pending_left = 0;
        int have_left = 0;
        long subframes = 0, parity_bad = 0, resyncs = 0;
        uint32_t word;

        /* A ten-second tick, matching spdif-capture's. Without it this stage reports only at exit,
         * so a resync -- the optical link losing biphase lock -- cannot be lined up against the
         * bridge's dropouts, and each looks like an unexplained event to the other. That
         * correlation is the whole question when a burst of starvation has no other cause:
         * measured on 2026-09-05, a 300x SD-card provocation produced zero dropouts while a burst
         * of 16 arrived during total disk quiet, and this run logged exactly one resync.
         *
         * Counters are monotonic and the window is stated, so aggregating loses only which second
         * inside it -- and stderr here is a pipe stage's, not an audio thread's. */
        /* **The stdout buffer is 5.3 ms of audio, not glibc's default 8192 bytes, and that one
         * line is the fault this appliance spent a day chasing.**
         *
         * Stereo at 4 bytes a frame, block-buffered at BUFSIZ, means this stage emits NOTHING for
         * 2048 frames and then hands over 42.7 ms of audio at once. Downstream, `spdif-out`'s ring
         * is targeted at 2064 frames -- 43 ms -- so a single delivery period was the entire ring.
         * Every symptom followed from it: fill reaching 0 in most windows, ~1.6 dropouts a second,
         * the loop unlocking and re-centring 94 times an hour, and its ratio wandering -900..+100
         * ppm against a design range of +/-200 that the header still describes as the operating
         * case.
         *
         * Measured at this stage's output, 500 reads of 1024 frames per arm -- EQUAL durations,
         * which the first attempt at this comparison got wrong:
         *
         *     stdout buffer 8192 B : 232 gaps of 20-50 ms, 18 of 50-100, worst 51.6 ms
         *     stdout buffer 1024 B :   0                 ,  0          , worst 10.2 ms
         *     unbuffered           :   0                 ,  0          , worst  6.3 ms
         *
         * 10.2 ms is `spdif-capture`'s DMA period, which is the floor and cannot be crossed here.
         *
         * The comment this replaces said "the default block buffering is what keeps the syscall
         * rate sane", and it was right about the danger and wrong about the size: unbuffered would
         * be a write syscall per frame, 48000 a second. 1024 bytes is 256 frames, one write every
         * 5.3 ms, 187 a second -- nothing -- and it is the same granularity the consumer's own ring
         * is fed at. The sane rate never required 42 ms of latency to get.
         *
         * It is deliberately NOT applied in probe or batch mode: those write nothing to stdout, or
         * write once at the end, and a small buffer there is pure syscalls. */
        static char outbuf_mem[1024];
        setvbuf(stdout, outbuf_mem, _IOFBF, sizeof outbuf_mem);

        long probe_bursts = 0, probe_seen = 0;
        int probe_peak = 0, probe_prev = 0;
        long watch_bursts = 0, watch_last_burst = 0, mute_since = 0;
        int watch_prev = 0, muted = 0;
        int16_t outbuf[8];
        if (out_channels < 2 || out_channels > 8) {
            fprintf(stderr, "--out-channels must be 2..8\n");
            return 2;
        }
        struct timespec tick0, tickn;
        long last_sub = 0, last_par = 0, last_res = 0;
        unsigned long tick_words = 0;
        clock_gettime(CLOCK_MONOTONIC, &tick0);

        while (fread(&word, 4, 1, stdin) == 1) {
            /* Only look at the clock every 64K words -- about 42 ms at this stage's 1.56M words a
             * second. Checking per word would be 1.5 MILLION clock reads a second to service a
             * ten-second tick, which is the instrument becoming the load it is measuring. */
            if ((++tick_words & 0xFFFFu) == 0 &&
                (clock_gettime(CLOCK_MONOTONIC, &tickn), tickn.tv_sec - tick0.tv_sec >= 10)) {
                fprintf(stderr, "spdif-decode: %ld subframes, %ld parity error(s), "
                                "%ld resync(s) in 10s\n",
                        subframes - last_sub, parity_bad - last_par, resyncs - last_res);
                last_sub = subframes; last_par = parity_bad; last_res = resyncs;
                tick0 = tickn;
            }
            for (int b = 0; b < 32; b++) {
                int sm = (word >> b) & 1;
                if (last < 0) { last = sm; run = 1; continue; }
                if (sm == last) { run++; continue; }
                if (n < CAP) rl[n++] = classify(run);
                last = sm; run = 1;
            }
            /* Decode everything now complete. */
            while (i + 4 + 60 < n) {
                char p = preamble_of(&rl[i]);
                if (!p || p == '?') {
                    i++; resyncs++;
                    while (i < n && rl[i] != 3) i++;
                    continue;
                }
                int used = 0;
                uint32_t bits = 0;
                if (decode_subframe(&rl[i + 4], n - (i + 4), &used, &bits)) {
                    i += 4;
                    while (i < n && rl[i] != 3) i++;
                    continue;
                }
                if (__builtin_parity(bits)) parity_bad++;
                subframes++;
                int16_t sample = (int16_t)(((bits & 0xFFFFFFu) >> 8) & 0xFFFF);
                if (probe_mode) {
                    /* A burst header is Pa then Pb in CONSECUTIVE subframes, which may straddle the
                     * left/right boundary -- so compare against the previous sample whatever
                     * channel it came from, rather than against out[0]/out[1]. */
                    if ((uint16_t)probe_prev == 0xF872u && (uint16_t)sample == 0x4E1Fu)
                        probe_bursts++;
                    probe_prev = sample;
                    int mag = sample < 0 ? -(int)sample : (int)sample;
                    if (mag > probe_peak) probe_peak = mag;
                    if (++probe_seen >= probe_samples) goto probe_done;
                    i += 4 + used;
                    continue;
                }
                /* Watch for the format changing under us, on every sample, in the audio path.
                 * One comparison per sample is the whole cost. */
                if (expect_bitstream >= 0) {
                    if ((uint16_t)watch_prev == 0xF872u && (uint16_t)sample == 0x4E1Fu) {
                        watch_bursts++;
                        watch_last_burst = subframes;
                    }
                    watch_prev = sample;
                }

                if (p == 'W') {
                    if (have_left) {
                        /* Constant channel count on the wire whatever the TV is sending: stereo
                         * goes in 0 and 1 and the rest are silent. The cable is opened ONCE with
                         * this width, so a format change does not reopen it underneath the feeder
                         * that is reading it -- which is the difference between a switch the
                         * listener hears as a brief gap and one that breaks the consumer's stream. */
                        outbuf[0] = pending_left;
                        outbuf[1] = sample;
                        for (int c = 2; c < out_channels; c++) outbuf[c] = 0;
                        if (muted) memset(outbuf, 0, (size_t)out_channels * sizeof(int16_t));
                        fwrite(outbuf, sizeof(int16_t), (size_t)out_channels, stdout);
                    }
                    have_left = 0;
                } else {
                    pending_left = sample; have_left = 1;
                }
                i += 4 + used;
            }
            /* Act on a format change. Checked here rather than per sample so the decision is made
             * on a whole buffer's evidence, but the MUTE above is per sample -- the mute is the
             * safety, this is the exit. */
            if (expect_bitstream == 0 && watch_bursts > 0) {
                if (!muted) { muted = 1; mute_since = subframes; }
                if (watch_bursts >= 2) {
                    fflush(stdout);
                    fprintf(stderr, "format changed: PCM -> bitstream (%ld burst headers); "
                                    "muted and exiting so the caller can re-route\n", watch_bursts);
                    return 10;
                }
                /* One burst and no second within ~500 ms of audio: a fluke, not a switch. */
                if (subframes - mute_since > 96000) { muted = 0; watch_bursts = 0; }
            } else if (expect_bitstream == 1 && subframes - watch_last_burst > 192000) {
                fflush(stdout);
                fprintf(stderr, "format changed: bitstream -> PCM (no burst header in ~2 s); "
                                "exiting so the caller can re-route\n");
                return 11;
            }

            /* Slide the unconsumed tail to the front. Nothing is flushed explicitly here: the
             * stdout buffer set above (1024 bytes, 5.3 ms) does the pacing, and it is sized so the
             * syscall rate stays sane WITHOUT holding 42 ms of audio to achieve it. */
            if (i > TAIL) {
                memmove(rl, rl + i - TAIL, (n - (i - TAIL)) * sizeof(int));
                n -= (i - TAIL);
                i = TAIL;
            } else if (n >= CAP - 4096) {           /* no progress and nearly full: lost lock */
                memmove(rl, rl + n - TAIL, TAIL * sizeof(int));
                n = TAIL; i = 0; resyncs++;
            }
        }
    probe_done:
        if (probe_mode) {
            struct timespec tend;
            clock_gettime(CLOCK_MONOTONIC, &tend);
            double el = (tend.tv_sec - tick0.tv_sec) + (tend.tv_nsec - tick0.tv_nsec) / 1e9;
            double fps = el > 0 ? (double)subframes / 2.0 / el : 0.0;
            double peak_db = probe_peak > 0 ? 20.0 * log10((double)probe_peak / 32768.0) : -200.0;
            /* The verdict rests on BURSTS alone, and the level is reported beside it as evidence
             * rather than folded into it. "Silent" is not a third format: a silent PCM stream is
             * zeros, but a silent BITSTREAM still carries IEC 61937 pause bursts, so a level test
             * would call that PCM and hand a bitstream to the wrong path. What silence does mean is
             * that the arbiter should not give this source the bus, and that is `_has_signal`'s
             * decision to make, not this one's.
             *
             * No subframes at all is different again -- that is no light on the fibre, and the
             * caller must not read it as "PCM". */
            fprintf(stderr, "format: %s  bursts %ld  samples %ld  peak %.1f dBFS  rate %.0f Hz\n",
                    probe_seen == 0 ? "none" : (probe_bursts > 0 ? "bitstream" : "pcm"),
                    probe_bursts, probe_seen, peak_db, fps);
            if (probe_seen == 0) return 2;          /* no framing: the TV is off or unplugged */
            return probe_bursts > 0 ? 0 : 1;        /* 0 = bitstream, 1 = linear PCM */
        }
        fflush(stdout);
        fprintf(stderr, "stream ended: %ld subframes, %ld parity errors, %ld resyncs\n",
                subframes, parity_bad, resyncs);
        return 0;
    }

    /* Pass 1 happens inline: turn the sample stream into run lengths. A whole capture of run
     * lengths is far smaller than the samples it came from, and having them as an array is what
     * makes preamble hunting and resynchronisation simple. */
    size_t cap = 1u << 20, n = 0;
    int *rl = malloc(cap * sizeof(int));
    unsigned char *lvl = malloc(cap);          /* the LEVEL each run sat at */
    long *pos = malloc(cap * sizeof(long));    /* absolute sample index each run started at */
    long hist[64] = {0};
    if (!rl) { fprintf(stderr, "out of memory\n"); return 1; }

    struct stats st;
    memset(&st, 0, sizeof(st));

    int last = -1, run = 0;
    long total_samples = 0;
    uint32_t word;
    while (fread(&word, 4, 1, stdin) == 1) {
        total_samples += 32;
        for (int b = 0; b < 32; b++) {            /* bit 0 is the earliest sample */
            int s = (word >> b) & 1;
            if (last < 0) { last = s; run = 1; continue; }
            if (s == last) { run++; continue; }
            if (run < 64) hist[run]++;
            if (n == cap) {
                cap *= 2;
                int *bigger = realloc(rl, cap * sizeof(int));
                unsigned char *bl = realloc(lvl, cap);
                long *bp = realloc(pos, cap * sizeof(long));
                if (!bigger || !bl || !bp) { fprintf(stderr, "out of memory\n"); return 1; }
                rl = bigger; lvl = bl; pos = bp;
            }
            lvl[n] = (unsigned char)last;
            pos[n] = total_samples - 32 + b - run;
            rl[n++] = run;                        /* raw sample count; classified below */
            st.transitions++;
            last = s; run = 1;
        }
    }

    /* Merge away runs too short to be a half-cell. A glitch is a transition and an immediate
     * transition back, so the run before it, the glitch, and the run after it are all the same
     * level and collapse into one. Done on RAW sample counts, before classification, because a
     * 1-sample spike inside an 8-sample run must become an 8, not two 1-half-cell runs. */
    long glitches = 0;
    if (!pll && deglitch > 0 && n > 2) {
        size_t w = 0;
        for (size_t r = 0; r < n; r++) {
            if (w > 0 && r + 1 < n && rl[r] <= deglitch) {
                rl[w - 1] += rl[r] + rl[r + 1];
                r++;                               /* the partner run is absorbed too */
                glitches++;
                continue;
            }
            rl[w++] = rl[r];
        }
        n = w;
    }
    /* Four histograms over the short runs, each of which separates a different mechanism.
     * All run on RAW sample counts, before any classification or deglitching. */
    if (forensics) {
        long lo = 0, hi = 0, tot = 0;
        long m32[32] = {0}, m32all[32] = {0};
        long mfr[64] = {0}, mfrall[64] = {0};
        long mchunk[16] = {0}, mchunkall[16] = {0};
        long prev_hist[40] = {0};
        for (size_t k = 1; k < n; k++) {
            int g = rl[k] <= forensics;
            long p = pos[k];
            m32all[p & 31]++;
            mfrall[(p % 1024) * 64 / 1024]++;
            mchunkall[(p % chunk_samples) * 16 / chunk_samples]++;
            if (!g) continue;
            tot++;
            if (lvl[k]) hi++; else lo++;
            m32[p & 31]++;
            mfr[(p % 1024) * 64 / 1024]++;
            mchunk[(p % chunk_samples) * 16 / chunk_samples]++;
            if (rl[k-1] < 40) prev_hist[rl[k-1]]++;
        }
        fprintf(stderr, "\n=== FORENSICS on %ld runs of <=%d samples ===\n", tot, forensics);
        fprintf(stderr, "1. POLARITY  high=%ld (%.1f%%)  low=%ld (%.1f%%)\n",
                hi, 100.0*hi/tot, lo, 100.0*lo/tot);
        fprintf(stderr, "   symmetric (~50/50) = coupling or crosstalk; one-sided = a driver output stage\n");

        double worst = 0; int wi = 0;
        fprintf(stderr, "2. POSITION mod 32 (DMA word alignment), glitch%% per bin vs uniform:\n   ");
        for (int i = 0; i < 32; i++) {
            double r = m32all[i] ? 100.0*m32[i]/m32all[i] : 0;
            if (fabs(r - 100.0*tot/(double)n) > worst) { worst = fabs(r - 100.0*tot/(double)n); wi = i; }
            if (i % 8 == 0 && i) fprintf(stderr, "\n   ");
            fprintf(stderr, "%5.2f ", r);
        }
        fprintf(stderr, "\n   baseline %.2f%%, worst bin %d deviates %.2f points\n",
                100.0*tot/(double)n, wi, worst);

        fprintf(stderr, "3. POSITION mod chunk (%ld samples), 16 bins:\n   ", chunk_samples);
        for (int i = 0; i < 16; i++)
            fprintf(stderr, "%5.2f ", mchunkall[i] ? 100.0*mchunk[i]/mchunkall[i] : 0);
        fprintf(stderr, "\n   a spike in the last bin = the missing DMA read-ahead losing data\n");

        fprintf(stderr, "4. POSITION mod 1024 samples (one 48kHz frame), 64 bins:\n   ");
        double fmin = 1e9, fmax = 0;
        for (int i = 0; i < 64; i++) {
            double r = mfrall[i] ? 100.0*mfr[i]/mfrall[i] : 0;
            if (r < fmin) fmin = r;
            if (r > fmax) fmax = r;
            if (i % 16 == 0 && i) fprintf(stderr, "\n   ");
            fprintf(stderr, "%5.2f ", r);
        }
        fprintf(stderr, "\n   spread %.2f to %.2f -- a stable peak = periodic coupling (the HAT I2S clocks)\n",
                fmin, fmax);

        fprintf(stderr, "5. LENGTH OF THE PRECEDING RUN (top 6):\n");
        for (int pass = 0; pass < 6; pass++) {
            int b = -1; long bv = 0;
            for (int i2 = 0; i2 < 40; i2++) if (prev_hist[i2] > bv) { bv = prev_hist[i2]; b = i2; }
            if (b < 0 || !bv) break;
            fprintf(stderr, "   prev=%-3d %ld (%.1f%%)\n", b, bv, 100.0*bv/tot);
            prev_hist[b] = 0;
        }
        free(rl); free(lvl); free(pos);
        return 0;
    }

    /* Where do the short runs SIT? Random noise lands anywhere; ringing on a real edge lands
     * immediately after a legal interval. Histogramming the run that PRECEDES each short run
     * separates the two without touching the hardware. */
    if (glitch_ctx) {
        long before[64] = {0}, after[64] = {0}, total = 0;
        for (size_t k = 1; k + 1 < n; k++) {
            if (rl[k] <= glitch_ctx) {
                total++;
                if (rl[k-1] < 64) before[rl[k-1]]++;
                if (rl[k+1] < 64) after[rl[k+1]]++;
            }
        }
        fprintf(stderr, "%ld runs of <=%d samples. Length of the run BEFORE each (top 8):\n",
                total, glitch_ctx);
        for (int pass = 0; pass < 8; pass++) {
            int b = -1; long bv = 0;
            for (int g = 0; g < 64; g++) if (before[g] > bv) { bv = before[g]; b = g; }
            if (b < 0 || !bv) break;
            fprintf(stderr, "   prev=%-3d %ld (%.0f%%)\n", b, bv, 100.0*bv/total);
            before[b] = 0;
        }
        fprintf(stderr, "  and the run AFTER each (top 6):\n");
        for (int pass = 0; pass < 6; pass++) {
            int b = -1; long bv = 0;
            for (int g = 0; g < 64; g++) if (after[g] > bv) { bv = after[g]; b = g; }
            if (b < 0 || !bv) break;
            fprintf(stderr, "   next=%-3d %ld (%.0f%%)\n", b, bv, 100.0*bv/total);
            after[b] = 0;
        }
        free(rl);
        return 0;
    }

    long pll_rejected = 0, pll_lost = 0;
    double T_final = cell;
    if (pll) {
        n = recover_clock(rl, n, cell, &pll_rejected, &pll_lost, &T_final);
        fprintf(stderr, "clock recovery: %ld edges rejected as noise, %ld intervals lost, "
                        "T settled at %.3f samples/half-cell (started %.3f)\n",
                pll_rejected, pll_lost, T_final, cell);
    } else {
        for (size_t k = 0; k < n; k++) rl[k] = classify(rl[k]);
    }

    /* THE structural measurement. A subframe is 32 slots = 64 half-cells: 8 of preamble and 28
     * data bits at 2 half-cells each. So consecutive coding violations (the only place a 3 may
     * appear) must sit 64 half-cells apart, whatever the preamble table says. If that spacing
     * holds, the framing is sound and any remaining fault is in the preamble matching -- which is
     * a table to fix, not a signal to doubt. Measuring this beats arguing about the table. */
    {
        long gap_hist[200] = {0}, since = -1, viols = 0;
        for (size_t k = 0; k < n; k++) {
            if (rl[k] == 3) {
                viols++;
                if (since >= 0 && since < 200) gap_hist[since]++;
                since = 0;
            } else if (since >= 0) {
                since += rl[k];              /* accumulate in HALF-CELLS */
            }
            if (rl[k] == 3 && since == 0) since = 3;   /* the violation is itself 3 half-cells */
        }
        fprintf(stderr, "violations %ld; half-cell gaps between them (top 12):\n", viols);
        for (int pass = 0; pass < 12; pass++) {
            int best = -1; long bv = 0;
            for (int g = 0; g < 200; g++) if (gap_hist[g] > bv) { bv = gap_hist[g]; best = g; }
            if (best < 0 || !bv) break;
            fprintf(stderr, "  gap %3d : %ld\n", best, bv);
            gap_hist[best] = 0;
        }
    }

    if (dump_runs) {
        fprintf(stderr, "first %d classified runs (1=half-cell 2=bit 3=violation 4=lost):\n  ", dump_runs);
        for (int k = 0; k < dump_runs && (size_t)k < n; k++) {
            fprintf(stderr, "%d", rl[k]);
            if ((k + 1) % 80 == 0) fprintf(stderr, "\n  ");
        }
        fprintf(stderr, "\n");
    }

    if (histogram) {
        fprintf(stderr, "run-length histogram (samples between transitions):\n");
        for (int i = 1; i < 64; i++)
            if (hist[i]) fprintf(stderr, "  %2d: %ld\n", i, hist[i]);
    }

    /* Raw context around each coding violation. No table, no parity, no assumption -- just what
     * the stream looks like where the only unforgeable marker occurs. */
    if (context) {
        int shown = 0;
        long prev_hc = -1, hc = 0;
        for (size_t k = 0; k < n && shown < context; k++) {
            if (rl[k] == 3) {
                fprintf(stderr, "viol @run %-7zu hc_gap=%-5ld  ", k, prev_hc < 0 ? -1 : hc - prev_hc);
                for (int d = -4; d <= 10; d++) {
                    long q = (long)k + d;
                    if (q < 0 || (size_t)q >= n) { fprintf(stderr, " "); continue; }
                    fprintf(stderr, "%s%d%s", d == 0 ? "[" : "", rl[q], d == 0 ? "]" : "");
                }
                fprintf(stderr, "\n");
                prev_hc = hc;
                shown++;
            }
            hc += rl[k];
        }
        free(rl);
        return 0;
    }

    /* Discovery: find the preamble patterns FROM the data instead of from a table.
     *
     * A single parity-clean subframe is not evidence -- parity is one bit, so a wrong alignment
     * passes it half the time. A CHAIN of consecutive parity-clean subframes is: four in a row is
     * a 1-in-16 coincidence per candidate, and a wrong alignment also has to keep landing on
     * 8-half-cell boundaries to get that far. Whatever patterns come out of this are what the TV
     * is actually sending, which is the only authority that matters. */
    if (discover) {
        struct { char pat[10]; long n; } tab[64];
        int ntab = 0;
        const int CHAIN = 4;
        for (size_t i0 = 0; i0 + 40 < n; i0++) {
            size_t pos = i0;
            char pats[8][10];
            int ok = 0;
            for (int k = 0; k < CHAIN; k++) {
                uint32_t b = 0;
                int r = try_subframe(rl, n, pos, pats[k], &b);
                if (r < 0 || __builtin_parity(b)) break;
                pos += r; ok++;
            }
            if (ok < CHAIN) continue;
            for (int k = 0; k < CHAIN; k++) {
                int f = -1;
                for (int t = 0; t < ntab; t++) if (!strcmp(tab[t].pat, pats[k])) { f = t; break; }
                if (f < 0 && ntab < 64) { f = ntab++; snprintf(tab[f].pat, 10, "%s", pats[k]); tab[f].n = 0; }
                if (f >= 0) tab[f].n++;
            }
        }
        fprintf(stderr, "preamble patterns discovered from %d-deep parity-clean chains:\n", CHAIN);
        for (int pass = 0; pass < 12; pass++) {
            int best = -1; long bv = 0;
            for (int t = 0; t < ntab; t++) if (tab[t].n > bv) { bv = tab[t].n; best = t; }
            if (best < 0 || !bv) break;
            fprintf(stderr, "  %-10s %ld\n", tab[best].pat, tab[best].n);
            tab[best].n = 0;
        }
        free(rl);
        return 0;
    }

    /* Pass 2: find preambles and decode. Resynchronise by scanning for the next 3, which is the
     * only run length that cannot occur inside data. */
    size_t i = 0;
    long left = 0, right = 0, chain = 0;
    int16_t pending_left = 0;
    int have_left = 0;
    while (i + 4 < n) {
        char p = preamble_of(&rl[i]);
        if (!p || p == '?') {
            /* Not at a subframe boundary. Skip to the next possible one. */
            i++;
            st.resyncs++;
            while (i < n && rl[i] != 3) i++;
            continue;
        }
        if (p == 'B') st.pre_b++; else if (p == 'M') st.pre_m++; else st.pre_w++;

        int used = 0;
        uint32_t bits = 0;
        int rc = decode_subframe(&rl[i + 4], n - (i + 4), &used, &bits);
        /* A candidate preamble is NOT trusted on its pattern alone.
         *
         * The pattern table is ambiguous against data: a B preamble (3,1,1,3) whose trailing 3 is
         * followed by the data runs 2,1,2 reads as a perfectly good W (3,2,1,2) one run later. The
         * greedy "resync on the next 3" scan finds those phantoms constantly -- measured, 19416
         * violation pairs exactly 8 half-cells apart, two per frame, against a real preamble count
         * of one. The decode then fails at bit 0 on an unexpected 3, which is the phantom's real
         * preamble arriving.
         *
         * So a candidate must survive three checks, not one: the 28 bits must decode, the parity
         * must close, and the NEXT subframe must start on a violation. Parity alone is a 1-in-2
         * filter; all three together are what makes the lock stick. */
        if (!rc && __builtin_parity(bits))
            rc = -5;                               /* parity says this is not a real subframe */
        if (rc) {
            st.runs_bad++;
            if (rc == -1) st.fail_short++;
            else if (rc == -2) st.fail_violation++;
            else if (rc == -3) st.fail_three++;
            else if (rc == -4) st.fail_framing++;
            else st.fail_parity++;
            if (used >= 0 && used < 32) st.bits_at_fail[used]++;
            if (chain > st.best_chain) st.best_chain = chain;
            chain = 0;
            i += 4;
            while (i < n && rl[i] != 3) i++;
            continue;
        }
        st.subframes++;
        chain++;

        /* Slots 4..31 are bits 0..27 here: 24 bits of audio field, then V U C P. */
        uint32_t audio24 = bits & 0xFFFFFFu;
        int v = (bits >> 24) & 1;
        int p_bit = (bits >> 27) & 1;

        /* Even parity over slots 4..31, i.e. over all 28 bits including P itself. */
        if (__builtin_parity(bits)) st.parity_err++;
        (void)p_bit;
        if (v) st.invalid++;                       /* V=1 means "not suitable for conversion" */

        int16_t sample = (int16_t)((audio24 >> 8) & 0xFFFF);

        if (p == 'W') {                            /* channel B: right */
            right++;
            if (have_left && !quiet) {
                int16_t pair[2] = { pending_left, sample };
                fwrite(pair, sizeof(pair), 1, stdout);
            }
            have_left = 0;
        } else {                                   /* B or M: channel A, left */
            left++;
            pending_left = sample;
            have_left = 1;
        }
        i += 4 + used;
    }

    free(rl);
    fflush(stdout);

    fprintf(stderr,
        "transitions %ld\n"
        "subframes   %ld  (left %ld, right %ld)\n"
        "preambles   B=%ld M=%ld W=%ld unknown=%ld\n"
        "resyncs     %ld\n"
        "parity err  %ld\n"
        "validity=1  %ld\n"
        "bad runs    %ld\n"
        "glitches    %ld merged (--deglitch %d)\n"
        "fail: ranout=%ld lone-half=%ld unexpected-3=%ld framing=%ld parity=%ld  longest chain=%ld\n",
        st.transitions, st.subframes, left, right,
        st.pre_b, st.pre_m, st.pre_w, st.pre_unknown, st.resyncs, st.parity_err,
        st.invalid, st.runs_bad, glitches, deglitch,
        st.fail_short, st.fail_violation, st.fail_three, st.fail_framing, st.fail_parity,
        st.best_chain);
    fprintf(stderr, "bits decoded before failure: ");
    for (int k = 0; k < 32; k++) if (st.bits_at_fail[k]) fprintf(stderr, "%d:%ld ", k, st.bits_at_fail[k]);
    fprintf(stderr, "\n");

    /* The single most informative number here. A frame is one left+right pair, so a correct
     * decode of a 48 kHz TV output must land on 48000 -- and nothing else in this program has to
     * be right for the run lengths to look plausible. Alignment errors, a wrong cell width and a
     * misread preamble table all show up as a frame rate that is not a standard one. */
    double secs = total_samples / srate;
    if (st.subframes && secs > 0) {
        double frames = (left < right ? left : right);
        fprintf(stderr, "frame rate   %.1f Hz over %.4f s of capture\n", frames / secs, secs);
    }
    return st.subframes ? 0 : 1;
}
