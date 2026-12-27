/*
 * spdif-capture -- oversample a GPIO with RP1 PIO and write the raw bits to stdout.
 *
 * WHY THIS IS THE DUMBEST POSSIBLE PIO PROGRAM, on purpose.
 *
 * The TOSLINK front end (docs/toslink-hardware.md) needs biphase-mark decode. The obvious move is
 * to write that decode as a PIO program -- elehobica/pico_spdif_rx does exactly that, and
 * docs/backlog.md sizes it as front end 3's main event. It is also the move that makes the first
 * bring-up depend on getting a PIO program, a DMA path and a bit-level decoder all right at once,
 * with no way to tell which one is wrong when nothing comes out.
 *
 * So this does the opposite: PIO samples the pin at a fixed rate and pushes raw bits. One
 * instruction. Everything clever -- transition timing, biphase decode, subframe alignment,
 * IEC 61937 framing -- happens in Python (corrector/biphase.py, corrector/spdif.py), where it is
 * unit-testable against synthetic data and where a wrong answer can be looked at.
 *
 * The cost is bandwidth: 4x oversampling of a 6.144 MHz cell rate is 24.576 Mbit/s = 3.07 MB/s,
 * which is the figure docs/toslink-hardware.md quotes for "raw oversampled edges". That is
 * deliberate too. Whether piolib can sustain it is the load-bearing unknown that file records --
 * "the ~10 us per operation figure often quoted is the firmware mailbox round trip for register
 * operations, not a bound on pio_sm_xfer_data. Run a counter program for an hour before believing
 * either way." Running this IS that experiment, against real data instead of a synthetic loop.
 *
 * NEVER drives the pin. The receiver (via the 74HC14) is the driver; a PIO output on the same pin
 * would be contention. The pin is set to input and stays that way.
 *
 * Build:  gcc -O2 -o spdif-capture spdif-capture.c -lpio
 * Run:    ./spdif-capture --gpio 12 --seconds 0.5 > raw.bin
 */
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>

#include "piolib.h"

/* Cyclic DMA, added to piolib by linux/piolib-setup.sh because upstream has no wrapper for
 * PIO_IOC_SM_CONFIG_XFER_V2 (kernel 2026-09-03). Returns -1/ENOTTY or -1/EINVAL on an older
 * kernel, which is the cue to fall back to the software-rearmed ring. */
extern int pio_sm_config_xfer_cyclic(PIO pio, uint sm, uint dir,
                                     uint32_t buf_size, uint32_t buf_count);

/*
 * in pins, 1
 *
 * Hand-encoded rather than run through pioasm, which is not packaged for this appliance and would
 * be a build dependency for one instruction. IN is 010 in bits 15-13, delay/side-set 0 in 12-8,
 * source PINS is 000 in 7-5, and a bit count of 1 is 00001 in 4-0: 0x4001. The single instruction
 * wraps to itself, so the state machine samples forever and autopush moves a word out every 32.
 */
static const uint16_t sample_program_instructions[] = {
    0x4001,
};

static const struct pio_program sample_program = {
    .instructions = sample_program_instructions,
    .length = 1,
    .origin = -1,
};

/* Transfer size is a PARAMETER, not a constant. The first version hardcoded 64 kB x 4 and the
 * driver refused to queue at all -- the rp1-pio DMA buffers come out of a limited pool, and
 * "queueing failed" with no number attached is exactly the kind of unfalsifiable report this
 * project keeps paying for. --chunk makes the working size something to be MEASURED. */
static int chunk_bytes = 8 * 1024;
/* -1 = do not call sm_config_set_in_shift at all; otherwise the push threshold to pass. Exists
 * because the first version passed 32 into a 5-bit field and every DMA queue returned EINVAL. */
static int shift_thresh = 32;
static int loops = 1;   /* consecutive transfers, to measure the inter-call gap */
/* Hardware-looped DMA ring. The whole point: with no software on the descriptor path, period size
 * stops being coupled to integrity, so latency can drop to milliseconds without losing samples.
 * Without it, each software re-arm costs ~0.3 of an AC-3 frame and the capture is clean only at
 * ~1 s buffers -- a second of latency against a picture is unwatchable. */
static int cyclic = 0;
/* How many buffers the driver cycles internally. The NULL read-ahead idiom is unsupported on RP1
 * (EINVAL at every size), so this is the ONLY slack between the state machine and userspace. */
static int nbufs = 4;

static void usage(void)
{
    fprintf(stderr,
        "usage: spdif-capture [--gpio N] [--rate HZ] [--seconds S] [--bytes N]\n"
        "  --gpio     pin to sample (default 12, the TOSLINK input)\n"
        "  --rate     sample rate in Hz (default 24576000 = 4x the 6.144 MHz cell rate)\n"
        "  --seconds  how long to capture; --bytes overrides\n"
        "Raw bits go to stdout, 32 samples per little-endian word, earliest sample in bit 0.\n");
}

int main(int argc, char **argv)
{
    unsigned gpio = 12;
    double rate = 24576000.0;
    double seconds = 0.5;
    long want_bytes = 0;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--gpio") && i + 1 < argc) gpio = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--rate") && i + 1 < argc) rate = atof(argv[++i]);
        else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) seconds = atof(argv[++i]);
        else if (!strcmp(argv[i], "--bytes") && i + 1 < argc) want_bytes = atol(argv[++i]);
        else if (!strcmp(argv[i], "--chunk") && i + 1 < argc) chunk_bytes = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--shift") && i + 1 < argc) shift_thresh = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--bufs") && i + 1 < argc) nbufs = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--loops") && i + 1 < argc) loops = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--cyclic")) cyclic = 1;
        else { usage(); return 2; }
    }
    /* --seconds 0 means run until killed: the daemon case. Everything downstream is a pipe, so
     * the process simply blocks on write when the consumer is slow and exits when it closes. */
    if (!want_bytes)
        want_bytes = (seconds > 0) ? (long)(rate / 8.0 * seconds) : -1;

    PIO pio = pio0;
    if (!pio) { fprintf(stderr, "no pio0 -- is rp1_pio loaded and /dev/pio0 present?\n"); return 1; }

    int sm = pio_claim_unused_sm(pio, true);
    if (sm < 0) { fprintf(stderr, "no free state machine\n"); return 1; }

    uint32_t sys_hz = clock_get_hz(clk_sys);
    double div = (double)sys_hz / rate;
    if (div < 1.0) {
        fprintf(stderr, "rate %.0f Hz is above the PIO clock %u Hz\n", rate, sys_hz);
        return 2;
    }
    fprintf(stderr, "clk_sys %u Hz, clkdiv %.4f -> %.0f Hz sampling on GPIO%u (%.2f MB/s)\n",
            sys_hz, div, sys_hz / div, gpio, (sys_hz / div) / 8.0 / 1e6);

    int offset = pio_add_program(pio, &sample_program);
    if (offset < 0) { fprintf(stderr, "could not load the program\n"); return 1; }

    pio_gpio_init(pio, gpio);
    /* false = INPUT. The receiver drives this pin; driving it from here would be contention. */
    pio_sm_set_consecutive_pindirs(pio, sm, gpio, 1, false);

    pio_sm_config c = pio_get_default_sm_config();
    sm_config_set_in_pins(&c, gpio);
    /* shift_right: each sample enters at the MSB and walks down, so in the pushed word bit 0 is
     * the EARLIEST sample. Chronological order without the reader having to reverse anything. */
    if (shift_thresh >= 0)
        sm_config_set_in_shift(&c, true, true, (uint)shift_thresh);
    /* Nothing here ever transmits, so give the whole FIFO to RX: 8 entries instead of 4, which
     * doubles the time the state machine can run unattended before it starts dropping. At 100 MS/s
     * one word is 320 ns, so this moves the unattended budget from ~1.3 us to ~2.6 us. */
    sm_config_set_fifo_join(&c, PIO_FIFO_JOIN_RX);
    sm_config_set_wrap(&c, offset, offset);
    sm_config_set_clkdiv(&c, (float)div);

    /* In cyclic mode buf_size is the WHOLE ring and buf_count is how many periods it holds; each
     * read then consumes at most one period. In the legacy mode buf_size is one buffer. */
    int ret;
    if (cyclic) {
        /* buf_size is the PERIOD, buf_count the number of periods in the ring -- the same
         * meaning the non-cyclic call gives them. Passing the whole ring as buf_size instead made
         * each read consume one oversized period while the DMA advanced a full one, which showed
         * up as exactly 1/buf_count of real time (25.0% at four buffers, at every period size --
         * far too clean a number to be anything but the ring depth). */
        ret = pio_sm_config_xfer_cyclic(pio, sm, PIO_DIR_FROM_SM,
                                        (uint32_t)chunk_bytes, (uint32_t)nbufs);
        if (ret) {
            fprintf(stderr, "cyclic DMA unavailable (ret=%d errno=%d %s) -- needs a kernel from "
                            "2026-09-03 or later; falling back\n", ret, errno, strerror(errno));
            cyclic = 0;
        } else {
            fprintf(stderr, "cyclic DMA: ring %d x %d bytes, period %.2f ms\n",
                    nbufs, chunk_bytes, 1000.0 * chunk_bytes * 8.0 / (sys_hz / div));
        }
    }
    if (!cyclic)
        ret = pio_sm_config_xfer(pio, sm, PIO_DIR_FROM_SM, chunk_bytes, nbufs);
    if (ret) {
        fprintf(stderr, "pio_sm_config_xfer(%d x %d) failed: ret=%d errno=%d (%s)\n",
                chunk_bytes, nbufs, ret, errno, strerror(errno));
        return 1;
    }
    /* THE FIX for this kernel's rp1-pio DMA underflow. Must come AFTER config_xfer, which is
     * what writes DMACTRL.
     *
     * The driver sets the RX FIFO DREQ threshold to 1 word while the DMA channel bursts 8 (RP1
     * channels 0 and 1 have snps,axi-max-burst-len = 8), so each request pulls one or two real
     * words and then reads the EMPTY FIFO six or seven more times. Those reads return stale data
     * that is indistinguishable from samples. Measured before the fix: 7.4x more samples than the
     * clock can produce, and 29% of runs the wrong length on a known-perfect square wave. After:
     * 0.002%.
     *
     * Fixed upstream by raspberrypi/linux f31ed0ba33 (2026-06-17); this appliance's kernel was
     * built 2026-06-09 from c8c74941, eight days too early. Remove this line only once the
     * appliance runs a kernel newer than that -- it is harmless either way, since threshold 8 is
     * correct whether the channel bursts 8 or 4.
     *
     * Never call pio_sm_get_dmactrl to verify it: piolib's wrapper pio_panic()s and this kernel
     * has no GET_DMACTRL ioctl. */
    pio_sm_set_dmactrl(pio, sm, false, 0x80000100 | 8);

    pio_sm_init(pio, sm, offset, &c);
    pio_sm_set_enabled(pio, sm, true);

    /* Keep the DMA ring permanently armed. This is the whole trick for gapless capture.
     *
     * A NULL data pointer queues a descriptor without consuming one; a real read consumes exactly
     * one buffer. So arming `nbufs - 1` up front and re-arming immediately after every read means
     * the DMA always has somewhere to write, and the state machine is never left unattended while
     * userspace works. The read blocks until a whole buffer is ready, which paces the loop for us.
     *
     * This idiom returns EINVAL on kernels before 2026-07-24 -- it was added in the same window as
     * piolib's rxsource.c example, which is why that example appeared broken on the older kernel:
     * it targets a driver six weeks newer. On such a kernel this program still works, badly: the
     * pre-arm fails, every read starts a cold ring, and each re-arm costs 0.5-2 ms of samples,
     * which is a click per boundary and a corrupted AC-3 frame every time.
     *
     * Read size must equal buf_size: a data read consumes a whole pre-armed descriptor. */
    int armed = 0;
    for (int i = 0; !cyclic && i < nbufs - 1; i++) {
        if (pio_sm_xfer_data(pio, sm, PIO_DIR_FROM_SM, chunk_bytes, NULL))
            break;
        armed++;
    }
    if (!armed && !cyclic)
        fprintf(stderr, "note: read-ahead unavailable (kernel older than 2026-07-24); "
                        "expect a gap and lost samples at every buffer boundary\n");

    void *buf = malloc(chunk_bytes);
    if (!buf) { fprintf(stderr, "out of memory\n"); return 1; }

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    long done = 0, overruns = 0, last_report = 0;
    int rc = 0;
    while (want_bytes < 0 || done < want_bytes) {
        ret = pio_sm_xfer_data(pio, sm, PIO_DIR_FROM_SM, chunk_bytes, buf);
        if (ret && errno == EOVERFLOW) {
            /* Cyclic mode only: the DMA wrapped onto the period we were about to read, so those
             * samples are gone. That is a report, not a failure -- the ring is still running and
             * the next read is valid. Treating it as fatal is what made the bridge exit two
             * seconds in: the whole downstream chain has to start (ffmpeg probes the stream, aplay
             * opens ALSA) while the capture is already filling the ring, and that startup easily
             * outlasts the ring's few hundred milliseconds.
             *
             * Counted and reported on a slow tick rather than per event: a line per overrun inside
             * an audio path is the instrument becoming the fault (CLAUDE.md). */
            overruns++;
            continue;
        }
        if (ret) {
            fprintf(stderr, "xfer failed after %ld bytes: ret=%d errno=%d (%s)\n",
                    done, ret, errno, strerror(errno));
            rc = 1;
            break;
        }
        /* Re-arm BEFORE doing anything with the data, so the ring is refilled at the earliest
         * possible moment and the gap is a single ioctl rather than an ioctl plus a write. */
        if (armed && !cyclic)
            pio_sm_xfer_data(pio, sm, PIO_DIR_FROM_SM, chunk_bytes, NULL);
        if (fwrite(buf, 1, chunk_bytes, stdout) != (size_t)chunk_bytes) {
            fprintf(stderr, "short write after %ld bytes: %s\n", done, strerror(errno));
            rc = 1;
            break;
        }
        done += chunk_bytes;
        /* One line every ten seconds, naming its own window, so the rate is readable rather than
         * inferred from how often the message appears. */
        if (overruns && done - last_report > (long)(sys_hz / div / 8.0) * 10) {
            fprintf(stderr, "spdif-capture: %ld overrun(s) in the last 10 s\n", overruns);
            overruns = 0;
            last_report = done;
        }
    }
    clock_gettime(CLOCK_MONOTONIC, &t1);
    free(buf);

    double wall = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    double stream = done * 8.0 / (sys_hz / div);
    fflush(stdout);
    fprintf(stderr, "captured %ld bytes = %.4f s of samples in %.4f s wall "
                    "(%.1f%% of real time; %.2f%% of samples LOST)\n",
            done, stream, wall, wall > 0 ? 100.0 * stream / wall : 0.0,
            wall > stream ? 100.0 * (1.0 - stream / wall) : 0.0);

    pio_sm_set_enabled(pio, sm, false);
    pio_sm_unclaim(pio, sm);
    return rc;
}
