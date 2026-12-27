/*
 * pio-calibrate -- prove the PIO capture path against a signal whose answer is known.
 *
 * WHY THIS EXISTS. Everything measured on 2026-09-05 -- a 5-13% "glitch" population on the TOSLINK
 * input, its flatness across 1-6 samples, its indifference to four hardware fixes -- came out of
 * spdif-capture.c, which had never been checked against a known signal. It has since been caught
 * returning 7.4x more samples than the sample clock can produce (1.0066 s of data in 0.1355 s of
 * wall clock, stable across rates and capture lengths). So the instrument is wrong, and every
 * conclusion drawn with it is suspended until something calibrates it. This is that something.
 *
 * The repository's own rule, which was applied to the decoder and skipped for the capture:
 * build the instrument first, and a passing test is not evidence until you have watched it run.
 *
 * HOW IT WORKS. One state machine generates a square wave on a spare GPIO; a second samples that
 * same pin through the identical DMA path spdif-capture uses. Both run from clk_sys at the same
 * divider, so the answer is exact and integral rather than statistical:
 *
 *     generator: `set pins,1 [d]` / `set pins,0 [d]`  -> half-period = (1+d) SM cycles
 *     sampler:   `in pins,1` autopush 32              -> one sample per SM cycle
 *
 * With d=7 every run in a faithful capture is EXACTLY 8 samples long. Not "about 8" -- exactly,
 * because generator and sampler share a clock. Any run that is not 8 samples is manufactured by
 * the capture path, and the rate of those is directly comparable to the "glitch rate" measured on
 * the real signal, because d=7 was chosen to mimic an S/PDIF half-cell at 8x oversampling.
 *
 * So this answers the question that matters in one number: if a known-perfect square wave comes
 * back with the same ~5-13% of wrong-length runs, the TOSLINK "noise" was never on the wire.
 *
 * SAFE: it drives only the GPIO named by --gen, which must be a pin with nothing connected to it.
 * It never touches the S/PDIF input pin.
 *
 * Build: gcc -O2 -I/usr/local/include/piolib -o pio-calibrate pio-calibrate.c -L/usr/local/lib -lpio
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "piolib.h"

/* SET encoding: 111 (opcode) | delay[12:8] | 000 (dest = PINS) | data[4:0].
 * Hand-encoded because pioasm is not packaged for this appliance and this is two instructions. */
static uint16_t gen_instr[2];
static struct pio_program gen_program = { .instructions = gen_instr, .length = 2, .origin = -1 };

/* IN encoding: 010 | delay 0 | 000 (source = PINS) | 00001 (one bit). */
static const uint16_t samp_instr[] = { 0x4001 };
static const struct pio_program samp_program = {
    .instructions = samp_instr, .length = 1, .origin = -1
};

int main(int argc, char **argv)
{
    unsigned gpio = 13;          /* nothing is connected to GPIO13 on this appliance */
    int delay = 7;               /* half-period = 8 SM cycles = 8 samples */
    double rate = 50e6;
    long want = 1 << 20;
    int chunk = 65536, nbufs = 4;
    /* Which end of the pushed word holds the EARLIEST sample. With shift_right the ISR takes each
     * bit at the MSB and walks it down, so after 32 shifts bit 0 should be the oldest -- that is
     * the assumption the whole capture rests on, and it has never been tested. */
    int msb_first = 0;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--gen") && i + 1 < argc) gpio = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--delay") && i + 1 < argc) delay = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--rate") && i + 1 < argc) rate = atof(argv[++i]);
        else if (!strcmp(argv[i], "--bytes") && i + 1 < argc) want = atol(argv[++i]);
        else if (!strcmp(argv[i], "--chunk") && i + 1 < argc) chunk = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--msb-first")) msb_first = 1;
        else {
            fprintf(stderr, "usage: pio-calibrate [--gen GPIO] [--delay N] [--rate HZ] [--bytes N]\n");
            return 2;
        }
    }
    if (delay < 0 || delay > 31) { fprintf(stderr, "--delay must be 0..31\n"); return 2; }

    gen_instr[0] = (uint16_t)(0xE000 | (delay << 8) | 1);   /* set pins, 1 [delay] */
    gen_instr[1] = (uint16_t)(0xE000 | (delay << 8) | 0);   /* set pins, 0 [delay] */

    PIO pio = pio0;
    if (!pio) { fprintf(stderr, "no pio0\n"); return 1; }

    uint32_t sys_hz = clock_get_hz(clk_sys);
    double div = sys_hz / rate;
    int half = delay + 1;                                   /* samples per half-period, exactly */

    int sm_gen = pio_claim_unused_sm(pio, true);
    int sm_cap = pio_claim_unused_sm(pio, true);
    if (sm_gen < 0 || sm_cap < 0) { fprintf(stderr, "need two free state machines\n"); return 1; }

    int off_gen = pio_add_program(pio, &gen_program);
    int off_cap = pio_add_program(pio, &samp_program);
    if (off_gen < 0 || off_cap < 0) { fprintf(stderr, "program load failed\n"); return 1; }

    fprintf(stderr, "clk_sys %u Hz, clkdiv %.4f -> %.0f MS/s; generator on GPIO%u, "
                    "half-period %d cycles => EVERY run should be exactly %d samples\n",
            sys_hz, div, (sys_hz / div) / 1e6, gpio, half, half);

    /* The pin is driven by the generator and read by the sampler. Only the generator sets the
     * direction; the sampler just reads the pad. */
    pio_gpio_init(pio, gpio);
    pio_sm_set_consecutive_pindirs(pio, sm_gen, gpio, 1, true);

    pio_sm_config cg = pio_get_default_sm_config();
    sm_config_set_set_pins(&cg, gpio, 1);
    sm_config_set_wrap(&cg, off_gen, off_gen + 1);
    sm_config_set_clkdiv(&cg, (float)div);

    pio_sm_config cc = pio_get_default_sm_config();
    sm_config_set_in_pins(&cc, gpio);
    sm_config_set_in_shift(&cc, true, true, 32);
    sm_config_set_fifo_join(&cc, PIO_FIFO_JOIN_RX);
    sm_config_set_wrap(&cc, off_cap, off_cap);
    sm_config_set_clkdiv(&cc, (float)div);

    if (pio_sm_config_xfer(pio, sm_cap, PIO_DIR_FROM_SM, chunk, nbufs)) {
        fprintf(stderr, "config_xfer failed: %s\n", strerror(errno));
        return 1;
    }
    /* THE FIX for this kernel's rp1-pio DMA underflow, and it must come AFTER config_xfer,
     * which is what writes DMACTRL in the first place.
     *
     * The driver sets the RX FIFO's DREQ threshold to 1 word (RP1_PIO_DMACTRL_DEFAULT & ~0x1f | 1)
     * while the DMA channel it is given bursts 8 words per request -- RP1 DMA channels 0 and 1
     * have snps,axi-max-burst-len = 8. So each request pulls one or two real words and then reads
     * the EMPTY FIFO six or seven more times, and those reads return stale data that is
     * indistinguishable from samples. 8 words per ~1.08 real is the 7.4x this capture was
     * measured returning.
     *
     * Fixed upstream by raspberrypi/linux f31ed0ba33 (2026-06-17); this appliance's kernel was
     * built 2026-06-09 from c8c74941, eight days too early. Threshold 8 is safe whether the
     * channel bursts 8 or 4: the PIO exposes empty/not-empty as well as the threshold signals, so
     * a FIFO that cannot serve a full burst still serves a single beat.
     *
     * Never call pio_sm_get_dmactrl to check this -- piolib's wrapper pio_panic()s and this
     * kernel has no GET_DMACTRL ioctl. */
    pio_sm_set_dmactrl(pio, sm_cap, false, 0x80000100 | 8);
    pio_sm_init(pio, sm_gen, off_gen, &cg);
    pio_sm_init(pio, sm_cap, off_cap, &cc);
    pio_sm_set_enabled(pio, sm_gen, true);
    pio_sm_set_enabled(pio, sm_cap, true);

    unsigned char *buf = malloc(chunk);
    long hist[256] = {0}, runs = 0, good = 0, done = 0;
    int last = -1, run = 0;

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    while (done < want) {
        if (pio_sm_xfer_data(pio, sm_cap, PIO_DIR_FROM_SM, chunk, buf)) {
            fprintf(stderr, "xfer failed at %ld bytes: %s\n", done, strerror(errno));
            break;
        }
        for (int i = 0; i < chunk; i += 4) {
            uint32_t w;
            memcpy(&w, buf + i, 4);
            for (int bi = 0; bi < 32; bi++) {
                int b = msb_first ? (31 - bi) : bi;
                int s = (w >> b) & 1;
                if (last < 0) { last = s; run = 1; continue; }
                if (s == last) { run++; continue; }
                if (run < 256) hist[run]++;
                runs++;
                if (run == half) good++;
                last = s; run = 1;
            }
        }
        done += chunk;
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);
    double wall = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    double stream = done * 8.0 / (sys_hz / div);

    fprintf(stderr, "\ncaptured %ld bytes = %.4f s of samples in %.4f s wall (%.0f%% of real time)\n",
            done, stream, wall, 100.0 * stream / wall);
    fprintf(stderr, "runs: %ld   exactly %d samples: %ld (%.3f%%)   WRONG: %ld (%.3f%%)\n",
            runs, half, good, 100.0 * good / runs, runs - good, 100.0 * (runs - good) / runs);
    /* THE number. The generator's period is known exactly in SM cycles, so counting its periods
     * against wall-clock time measures the state machine's real clock -- no assumption about
     * clkdiv, clk_sys, or the DMA. If this does not match the requested rate, every measurement
     * made with this capture path has been scaled by the ratio. */
    double periods = runs / 2.0;
    double measured_sm_hz = periods * 2.0 * half / wall;
    fprintf(stderr, "MEASURED SM CLOCK: %.1f MHz  (requested %.1f MHz, clkdiv %.3f, clk_sys %.0f MHz)\n",
            measured_sm_hz / 1e6, rate / 1e6, div, sys_hz / 1e6);
    fprintf(stderr, "  ratio measured/requested = %.2fx  %s\n",
            measured_sm_hz / rate,
            (measured_sm_hz / rate > 1.5) ? "<-- clkdiv is NOT being applied" : "");
    fprintf(stderr, "run-length histogram (a faithful capture has ONE bar, at %d):\n", half);
    for (int i = 1; i < 256; i++)
        if (hist[i]) fprintf(stderr, "  %3d: %ld\n", i, hist[i]);

    pio_sm_set_enabled(pio, sm_gen, false);
    pio_sm_set_enabled(pio, sm_cap, false);
    pio_sm_unclaim(pio, sm_gen);
    pio_sm_unclaim(pio, sm_cap);
    free(buf);

    /* Non-zero when the capture is not faithful, so this can gate anything downstream. */
    return (runs && good == runs && wall > 0 && stream / wall < 1.5) ? 0 : 1;
}
