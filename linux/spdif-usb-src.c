/*
 * spdif-usb-src -- read the S/PDIF payload from a USB front end (the Pico board) onto stdout.
 *
 * The Pico reports status as text on its CDC port until it is asked to stream. Sending 's' switches
 * it to raw interleaved S16_LE stereo -- the S/PDIF subframe payload, untouched -- preceded once by
 * a 16-byte marker. This finds that marker and copies everything after it.
 *
 * Drop-in for `spdif-capture | spdif-decode` on the GPIO12 path: from here on the two front ends are
 * indistinguishable, which is what makes them comparable on one set of counters.
 *
 * ## WHY IT SYNCS ON A MARKER RATHER THAN JUST READING
 *
 * The payload is 16-bit. A half-sample offset does not degrade the audio, it destroys it -- every
 * sample becomes the high byte of one and the low byte of the next, which is full-scale hash that
 * still looks like a valid stream to everything downstream. The text in flight when 's' arrives is
 * an arbitrary number of bytes, so the offset is arbitrary too.
 *
 * The marker is an even 16 bytes, so the payload after it is aligned to where it started. If it
 * never arrives this EXITS rather than guessing: a front end that is not streaming is a fault to
 * report, not a stream to resynchronise.
 *
 * ## LATENCY
 *
 * Nothing is batched. The Pico already buffers 128 bytes (0.67 ms) before it writes, and USB CDC is
 * polled every millisecond regardless, so reading in larger blocks buys no throughput and costs
 * delay. `--block` exists to measure that claim rather than to assert it.
 *
 * Build: gcc -O2 -o spdif-usb-src spdif-usb-src.c
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#define MAGIC_BYTE 0xA5
static int deframed = 0;        /* ask the firmware for bursts, not raw payload words */
#define MAGIC_LEN  16

static void die(const char *what) { fprintf(stderr, "spdif-usb-src: %s: %s\n", what, strerror(errno)); exit(1); }

int main(int argc, char **argv)
{
    const char *dev = "/dev/ttyACM0";
    int block = 64, timeout_s = 10, quiet = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--device") && i + 1 < argc) dev = argv[++i];
        else if (!strcmp(argv[i], "--block") && i + 1 < argc) block = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--timeout") && i + 1 < argc) timeout_s = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--quiet")) quiet = 1;
        else if (!strcmp(argv[i], "--deframed")) deframed = 1;
        else {
            fprintf(stderr, "usage: spdif-usb-src [--device /dev/ttyACM0] [--block N]"
                            " [--timeout S] [--quiet]\n");
            return 2;
        }
    }
    if (block < 2 || block > 65536) { fprintf(stderr, "--block must be 2..65536\n"); return 2; }

    int fd = open(dev, O_RDWR | O_NOCTTY);
    if (fd < 0) die(dev);

    /* Raw, or the line discipline eats bytes and translates others -- 0x0A and 0x0D occur
     * constantly in audio and would be mangled into something plausible-looking. */
    struct termios t;
    if (tcgetattr(fd, &t) < 0) die("tcgetattr");
    cfmakeraw(&t);
    t.c_cc[VMIN] = 1;      /* return as soon as anything is there: this is a latency path */
    t.c_cc[VTIME] = 0;
    if (tcsetattr(fd, TCSANOW, &t) < 0) die("tcsetattr");
    tcflush(fd, TCIFLUSH);

    /* 's' is raw S/PDIF payload words; 'd' asks the firmware to strip the IEC 61937 framing and
     * send only the compressed bursts -- about 58% fewer bytes, and it deletes `spdif-decode` from
     * the pipeline. Only valid for a BITSTREAM: on linear PCM there are no preambles, so the
     * firmware's deframer emits nothing at all and this path would go silent. The caller routes. */
    const char *start = deframed ? "d" : "s";
    if (write(fd, start, 1) != 1) die("write start key");

    /* Hunt the marker. Bytes before it are the status text still in flight.
     *
     * The marker is 16 x 0xA5 and a framed burst header BEGINS with 0xA5, which looks like a
     * collision and is not one: this stops the moment the run reaches 16, so the header's own 0xA5
     * is the next byte read rather than a seventeenth marker byte. */
    int run = 0;
    long skipped = 0;
    time_t deadline = time(NULL) + timeout_s;
    while (run < MAGIC_LEN) {
        uint8_t b;
        ssize_t n = read(fd, &b, 1);
        if (n < 0) { if (errno == EINTR) continue; die("read"); }
        if (n == 0) { fprintf(stderr, "spdif-usb-src: %s closed while syncing\n", dev); return 3; }
        run = (b == MAGIC_BYTE) ? run + 1 : 0;
        skipped++;
        if (time(NULL) > deadline) {
            fprintf(stderr, "spdif-usb-src: no stream marker from %s in %ds (%ld bytes seen). "
                            "Is the firmware the streaming build, and is anything else holding "
                            "the port?\n", dev, timeout_s, skipped);
            return 4;
        }
    }
    if (!quiet) fprintf(stderr, "spdif-usb-src: streaming from %s (%ld bytes of banner skipped)\n",
                        dev, skipped - MAGIC_LEN);

    uint8_t *buf = malloc((size_t)block);
    if (!buf) die("malloc");
    for (;;) {
        ssize_t n = read(fd, buf, (size_t)block);
        if (n < 0) { if (errno == EINTR) continue; die("read"); }
        if (n == 0) { fprintf(stderr, "spdif-usb-src: %s closed\n", dev); return 3; }
        /* Write the whole read before returning for more: a short write here would split a
         * 16-bit sample across two stdout flushes, which is the alignment hazard again. */
        ssize_t off = 0;
        while (off < n) {
            ssize_t w = write(STDOUT_FILENO, buf + off, (size_t)(n - off));
            if (w < 0) { if (errno == EINTR) continue; die("write"); }
            if (w == 0) return 0;
            off += w;
        }
    }
}
