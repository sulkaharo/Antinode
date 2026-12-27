/* How early in an AC-3 frame is each audio block decodable? An OFFLINE study, not a component.
 *
 *     spdif-ac3 --dump-bursts /dev/shm/bursts.bin < capture.raw > /dev/null
 *     ac3-block-offsets /dev/shm/bursts.bin
 *
 * WHY. The TOSLINK path charges 13.3 ms for "AC-3 frame", measured from the payload size: an AC-3
 * frame cannot be decoded until its last byte is in, and IEC 61937 carries the payload at 4 bytes
 * per 48 kHz frame. It is the largest single row in the latency budget.
 *
 * But the frame's SIX BLOCKS are laid out in order -- syncinfo, bsi, audblk[0..5], aux, crc2 --
 * and every intra-frame dependency runs forwards: A/52 requires block 0 to carry its own exponent
 * strategy, coupling strategy, bit-allocation parameters and rematrix flags, and later blocks may
 * only REUSE what an earlier one set. So block 0 should be decodable from a fraction of the frame,
 * and its audio could reach the ring proportionally earlier.
 *
 * "Should be" is the reason this program exists. The saving is the difference between when block 0
 * is decodable and when the frame completes, and that is a property of this television's encoder
 * and bit rate, not of the standard. Guessing it would size a decoder rewrite off arithmetic.
 *
 * HOW, and why not by parsing. Block boundaries are not tabulated anywhere in the bitstream; the
 * only way to know where a block ends is to decode it. Writing a parser to find out would be
 * writing most of the decoder before knowing whether the rewrite is worth it -- and a parser that
 * disagreed with liba52 would be measuring itself.
 *
 * So this truncates instead. For block k it binary-searches the fewest leading bytes N such that
 * decoding from a frame-sized buffer holding those N bytes and zeros after them yields samples
 * BIT-IDENTICAL to the full-frame decode. Zero padding rather than a short buffer so that reads
 * past N are defined; what is being detected is whether the OUTPUT changed, not whether the
 * decoder wandered.
 *
 * Bit-identical rather than close: a block that merely sounds similar has read padding as data.
 *
 * The deframing is deliberately NOT done here -- `spdif-ac3 --dump-bursts` writes the bursts using
 * the shipping deframer, because two scanners over the same words eventually disagree about what a
 * burst is.
 */
#include <stdint.h>          /* BEFORE a52.h: its structs use uint8_t and it does not include this */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <a52dec/a52.h>

#define BLOCKS 6
#define BLOCK_SAMPLES 256
#define MAXCH 6

static uint8_t frame[65536];
static uint8_t trial[65536];
static sample_t ref[BLOCKS][BLOCK_SAMPLES * MAXCH];

/* Decode `nbytes` of `buf` (zero-padded to `size`) and copy block `upto`'s samples out.
 * Returns the channel count, or 0 if the frame would not decode at all. */
/* A FRESH decoder for every trial, and this is not caution -- it is the difference between
 * measuring the bitstream and measuring the decoder's memory.
 *
 * liba52 carries IMDCT overlap-add state across blocks AND across frames: block k's output is the
 * transform of block k windowed against block k-1's tail. Reusing one `a52_state_t` for every
 * truncation meant each trial inherited whatever the previous trial had left behind, so block 0's
 * samples changed when a byte was removed from the END of the frame -- which is impossible from
 * the bitstream and was the tell. It reported "every block needs the whole frame", twice.
 */
static int decode_upto(a52_state_t *unused, uint8_t *buf, int size, int nbytes, int upto,
                       sample_t *out)
{
    (void)unused;
    a52_state_t *st = a52_init(0);
    if (!st) return 0;
#define RET(v) do { a52_free(st); return (v); } while (0)
    /* Zero the OUTPUT too, not just the input.
     *
     * `a52_samples` writes 256 samples per channel and this compares 256 x MAXCH, so on a stream
     * with fewer channels the tail is whatever the buffer held before. The reference and the trial
     * are filled at different times, so those tails differ and every comparison fails -- which
     * reported "every block needs the whole frame", a result that contradicts the forward-only
     * dependency structure it was written to measure. The instrument, not the finding. */
    memset(out, 0, sizeof(sample_t) * BLOCK_SAMPLES * MAXCH);
    memset(trial, 0, (size_t)size);
    memcpy(trial, buf, (size_t)(nbytes < size ? nbytes : size));
    int flags = 0, srate = 0, brate = 0;
    if (a52_syncinfo(trial, &flags, &srate, &brate) != size) RET(0);
    sample_t level = 1.0, bias = 0.0;
    flags = A52_CHANNEL | A52_ADJUST_LEVEL;
    if (a52_frame(st, trial, &flags, &level, bias) != 0) RET(0);
    int nch = 0;
    for (int b = 0; b <= upto; b++) {
        if (a52_block(st) != 0) RET(0);
        if (b == upto) {
            sample_t *s = a52_samples(st);
            /* a52 emits PLANAR 256-sample blocks; the channel count is implied by flags, and for
             * this study only the count of non-identical samples matters, so copy the lot. */
            nch = MAXCH;
            memcpy(out, s, sizeof(sample_t) * BLOCK_SAMPLES * MAXCH);
        }
    }
    RET(nch ? nch : 1);
#undef RET
}

int main(int argc, char **argv)
{
    if (argc < 2) { fprintf(stderr, "usage: %s bursts.bin [max-frames]\n", argv[0]); return 2; }
    FILE *f = fopen(argv[1], "rb");
    if (!f) { perror(argv[1]); return 1; }
    long limit = argc > 2 ? atol(argv[2]) : 200;

    a52_state_t *st = a52_init(0);
    if (!st) { fprintf(stderr, "a52_init failed\n"); return 1; }

    long frames = 0, sum_sz = 0;
    long sum_need[BLOCKS] = {0}, min_need[BLOCKS], max_need[BLOCKS];
    long refused[BLOCKS] = {0}, differed[BLOCKS] = {0};
    long sum_pos[BLOCKS] = {0}, pos_n[BLOCKS] = {0};
    for (int b = 0; b < BLOCKS; b++) { min_need[b] = 1 << 30; max_need[b] = 0; }

    uint32_t len;
    while (frames < limit && fread(&len, sizeof len, 1, f) == 1) {
        if (len == 0 || len > sizeof frame) break;
        if (fread(frame, 1, len, f) != len) break;

        int flags = 0, srate = 0, brate = 0;
        int size = a52_syncinfo(frame, &flags, &srate, &brate);
        if (size <= 0 || (uint32_t)size > len) continue;

        /* Reference: the whole frame. */
        int ok = 1;
        for (int b = 0; b < BLOCKS; b++)
            if (!decode_upto(st, frame, size, size, b, ref[b])) { ok = 0; break; }
        if (!ok) continue;

        /* THE PRODUCTION TEST, validated here against the truncation search.
         *
         * `a52_state_t` is a fully public struct, so the bitstream reader's position is readable
         * without forking liba52: `buffer_start` is the next 32-bit word it will fetch, so
         * (buffer_start - base) * 4 is how far into the frame it has read. An incremental decoder
         * can therefore decode a block speculatively from what has arrived, ask afterwards
         * whether it read past that, and discard the attempt if it did.
         *
         * That is only sound if the pointer agrees with what truncation proves. Measuring both
         * and printing the disagreement is the whole reason this loop exists -- a production
         * mechanism justified by a different measurement than the one it will rely on is a guess
         * with a number next to it. */
        {
            a52_state_t *ps = a52_init(0);
            if (ps) {
                int pf = A52_CHANNEL | A52_ADJUST_LEVEL;
                sample_t plevel = 1.0;
                if (a52_frame(ps, frame, &pf, &plevel, 0.0) == 0) {
                    for (int b = 0; b < BLOCKS; b++) {
                        if (a52_block(ps) != 0) break;
                        long pos = (long)((uint8_t *)ps->buffer_start - (uint8_t *)frame);
                        sum_pos[b] += pos;
                        pos_n[b]++;
                    }
                }
                a52_free(ps);
            }
        }

        for (int b = 0; b < BLOCKS; b++) {
            /* Binary search the fewest leading bytes that still reproduce block b exactly. */
            int lo = 7, hi = size, best = size;
            static sample_t got[BLOCK_SAMPLES * MAXCH];
            while (lo <= hi) {
                int mid = (lo + hi) / 2;
                int good = decode_upto(st, frame, size, mid, b, got)
                           && memcmp(got, ref[b], sizeof got) == 0;
                if (good) { best = mid; hi = mid - 1; } else { lo = mid + 1; }
            }
            /* Which of the two happened at the last byte count that failed, because they mean
             * opposite things: a decoder that REFUSES a short frame is a CRC or a length check and
             * might be relaxable; samples that DIFFER mean the block genuinely reads those bytes. */
            if (best > 7) {
                if (!decode_upto(st, frame, size, best - 1, b, got)) refused[b]++;
                else differed[b]++;
            }
            sum_need[b] += best;
            if (best < min_need[b]) min_need[b] = best;
            if (best > max_need[b]) max_need[b] = best;
        }
        sum_sz += size;
        frames++;
    }
    fclose(f);

    if (!frames) { fprintf(stderr, "no decodable frames in %s\n", argv[1]); return 1; }

    double mean_sz = (double)sum_sz / frames;
    /* IEC 61937 carries the payload at 4 bytes per 48 kHz frame, so bytes/4/48 is milliseconds. */
    printf("%ld frames, mean frame %.0f bytes = %.2f ms to arrive\n\n",
           frames, mean_sz, mean_sz / 4.0 / 48.0);
    printf("  block   bytes needed (mean)   arrives at   earlier than frame end\n");
    for (int b = 0; b < BLOCKS; b++) {
        double mean = (double)sum_need[b] / frames;
        printf("    %d     %6.0f  (%5ld..%5ld)      %5.2f ms      %5.2f ms   "
               "(one byte less: %ld refused, %ld differed)\n",
               b, mean, min_need[b], max_need[b], mean / 4.0 / 48.0,
               (mean_sz - mean) / 4.0 / 48.0, refused[b], differed[b]);
    }
    printf("\nThe saving available to a block-at-a-time decoder is block 0's last column: the\n"
           "audio of the frame's first 256 samples could leave that much earlier than it does.\n");
    printf("\nliba52's own read pointer vs what truncation proves -- the production test must\n"
           "never claim a block is done EARLIER than truncation says, or it emits padding:\n");
    for (int b = 0; b < BLOCKS; b++) {
        if (!pos_n[b]) continue;
        double pos = (double)sum_pos[b] / pos_n[b], need = (double)sum_need[b] / frames;
        printf("    block %d   pointer %6.0f   truncation %6.0f   pointer is %+.0f bytes %s\n",
               b, pos, need, pos - need, pos >= need ? "SAFE (>= need)" : "UNSAFE (< need)");
    }
    a52_free(st);
    return 0;
}
