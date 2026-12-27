/*
 * spdif-ac3 -- deframe IEC 61937 and decode the bitstream in-process, without waiting for padding.
 *
 * Reads the S/PDIF subframe payload on stdin as S16_LE stereo (what `spdif-decode --stream`
 * emits), writes interleaved S16_LE PCM on stdout. Drop-in for the `ffmpeg -f spdif` stage.
 *
 * WHY THIS EXISTS. `ffmpeg -f spdif -i -` costs about 19 ms that has nothing to do with decoding.
 * Its demuxer finds Pa/Pb, reads `Pd` bytes of payload, and then does
 *
 *     avio_skip(pb, offset - pkt->size - BURST_HEADER_SIZE);
 *
 * before returning the packet -- it skips the padding out to the NEXT burst boundary first, and on
 * a pipe that skip blocks until those bytes arrive. At 640 kbps an AC-3 burst is about 2560 bytes
 * of a 6144-byte period, so the frame is handed to the decoder roughly 32 ms after its first byte
 * instead of the ~13 ms at which it was complete. The decoder itself has no lookahead: one packet
 * in, 1536 samples out.
 *
 * There is no ffmpeg option for it -- the skip is unconditional -- and feeding raw AC-3 to
 * `ffmpeg -f ac3` does not help either, because the raw demuxer reads fixed 1024-byte chunks and
 * the last chunk of every frame waits on bytes of the next one. So the deframing has to be ours.
 *
 * WHAT IS STILL FFMPEG'S. The DECODE. libavcodec does the AC-3, which is the whole point of
 * AGENTS.md's tight-glue rule: dialnorm, DRC, channel order and the rest are exactly what a
 * hand-rolled decoder gets wrong for months. We only take over the framing, which is the part that
 * was costing time it did not need to.
 *
 * THE PAYLOAD IS BYTE-SWAPPED. IEC 61937 carries the bitstream big-endian within each 16-bit
 * subframe word, so AC-3's 0x0B77 syncword appears on the wire as 0x770B. Every payload word is
 * swapped on the way into the packet; getting this wrong yields a decoder that finds no syncword
 * and says nothing useful about why.
 *
 * OUTPUT WIDTH IS FIXED, not whatever the stream decodes to. The cable downstream is opened once
 * at `--channels`, and a stream that changes width underneath a reader breaks it rather than
 * gapping it. A narrower decode is placed in the low channels and the rest silenced; a wider one
 * is truncated and said so, once.
 *
 * Build: gcc -O2 -o spdif-ac3 spdif-ac3.c -lavcodec -lavutil
 */
#include <libavcodec/avcodec.h>
#include <libavutil/channel_layout.h>
#include <libavutil/samplefmt.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/stat.h>

#define PA 0xF872u
#define PB 0x4E1Fu
#define MAX_BURST (24576 * 2)      /* well over the largest period we carry */
#define MAX_CH 8

static unsigned OUT_CH = 6;
static int use_a52 = 0;         /* decode with liba52, a block at a time */
static int framed = 0;          /* the front end already stripped IEC 61937 (the Pico's 'd' mode) */
static int warned_sync = 0;
static int verbose = 0;

/* Data types we accept from Pc's low five bits. Anything else is a bitstream we do not decode, and
 * saying which is far more useful than a silent stall. */
static const char *type_name(unsigned t)
{
    switch (t) {
    case 1:  return "AC-3";
    case 4:  return "MPEG-1 layer 1";
    case 8:  return "MPEG-2 layer 3";
    case 11: return "DTS-1";
    case 12: return "DTS-2";
    case 13: return "DTS-3";
    case 21: return "E-AC-3";
    default: return "unknown";
    }
}


/* ---- getting the next burst, however the front end delivered it ----------------------------
 *
 * Two ways in, ONE decode path behind them. The decode tail below is the part that has been
 * listened to, and it is left byte-for-byte as it was: a second copy of it for the framed input
 * would be the copy that drifts, and the drift would be inaudible until a TV changed format.
 *
 * Returns 1 with `*dtype` and `*bytes` set and the payload in `burst`, or 0 at end of stream.
 */
static uint8_t burst[MAX_BURST];
#ifdef HAVE_A52
static int inc_enabled;                    /* --incremental */
/* Set once in main. The deframer is the only place that knows bytes are ARRIVING, so it has to be
 * what drives the early emission -- and it is one function call deep in a loop that already runs
 * per word, so a context here beats threading four parameters through it. */
static int16_t *inc_outbuf; static int *inc_last_nch;
static long *inc_decoded; static long *inc_tick_frames;
static void a52_inc_begin(unsigned size);
static int a52_inc_feed(const uint8_t *buf, unsigned got, int16_t *outbuf, int *last_nch,
                        long *decoded, long *tick_frames);
static int a52_inc_finish(const uint8_t *buf, unsigned bytes, int16_t *outbuf, int *last_nch,
                          long *decoded, long *tick_frames);
#endif

/* OFFLINE ONLY: write each deframed burst to a file, length-prefixed, for analysis.
 *
 * It exists so the block-offset study reuses THIS deframer rather than a second one written for
 * the occasion. Two scanners over the same words eventually disagree about what a burst is --
 * the same argument the header already makes for having one state machine -- and a study that
 * disagrees with the shipping deframer measures the study.
 *
 * Absent the flag this is a null pointer and one branch per burst, off the sample path: bursts
 * arrive at 31 Hz, not per frame. Never enabled on the appliance; the tool runs on a capture.
 */
static const char *dump_path = NULL;
static FILE *dump_fp = NULL;

static void dump_burst(const uint8_t *b, unsigned n)
{
    if (!dump_path) return;
    if (!dump_fp && !(dump_fp = fopen(dump_path, "wb"))) { dump_path = NULL; return; }
    uint32_t len = n;
    fwrite(&len, sizeof len, 1, dump_fp);
    fwrite(b, 1, n, dump_fp);
}
static uint16_t prev_word = 0;

static int next_burst_framed(unsigned *dtype, unsigned *bytes)
{
    for (;;) {
        uint8_t hdr[5];
        if (fread(hdr, 1, 5, stdin) != 5) return 0;
        if (hdr[0] != 0xA5u || hdr[1] != 0x5Au) {
            /* Joining mid-burst is the NORMAL case -- a reader attaches whenever it starts, not on
             * a burst boundary -- so this resynchronises quietly rather than treating it as a
             * fault. Said once, because saying it per burst would be the fault. */
            if (!warned_sync) {
                fprintf(stderr, "spdif-ac3: framed stream joined mid-burst, resynchronising\n");
                warned_sync = 1;
            }
            int c;
            while ((c = getchar()) != EOF && c != 0xA5) { }
            if (c == EOF) return 0;
            if (ungetc(c, stdin) == EOF) return 0;
            continue;
        }
        *dtype = hdr[2];
        *bytes = (unsigned)hdr[3] | ((unsigned)hdr[4] << 8);
        if (*bytes == 0 || *bytes > MAX_BURST) continue;      /* a desync, not a burst */
        if (fread(burst, 1, *bytes, stdin) != *bytes) return 0;
        return 1;
    }
}

static int next_burst_iec61937(unsigned *dtype, unsigned *bytes)
{
    int16_t w;
    while (fread(&w, 2, 1, stdin) == 1) {
        uint16_t cur = (uint16_t)w;
        if (!(prev_word == PA && cur == PB)) { prev_word = cur; continue; }

        int16_t pc, pd;
        if (fread(&pc, 2, 1, stdin) != 1 || fread(&pd, 2, 1, stdin) != 1) return 0;
        *dtype = (unsigned)pc & 0x1Fu;
        /* Pd is a BIT count for everything except E-AC-3, where it is bytes. Treating it as bytes
         * throughout reads eight times too much and resynchronises for the rest of the film. */
        *bytes = (*dtype == 21) ? (unsigned)(uint16_t)pd : ((unsigned)(uint16_t)pd + 7) / 8;
        if (*bytes == 0 || *bytes > MAX_BURST) { prev_word = 0; continue; }

        unsigned words = (*bytes + 1) / 2, got = 0;
#ifdef HAVE_A52
        if (inc_enabled) a52_inc_begin(*bytes);
#endif
        for (unsigned i = 0; i < words; i++) {
            int16_t pw;
            if (fread(&pw, 2, 1, stdin) != 1) break;
            /* Big-endian within the word: 0x770B on the wire is AC-3's 0x0B77. */
            burst[got++] = (uint8_t)(((uint16_t)pw >> 8) & 0xFF);
            if (got < *bytes) burst[got++] = (uint8_t)((uint16_t)pw & 0xFF);
#ifdef HAVE_A52
            /* THE POINT OF THE WHOLE CHANGE: a block leaves as soon as its bytes are in, rather
             * than when the frame's last byte is. Measured 9.8 ms earlier for block 0. */
            if (inc_enabled)
                a52_inc_feed(burst, got, inc_outbuf, inc_last_nch, inc_decoded, inc_tick_frames);
#endif
        }
        prev_word = 0;
        if (got < *bytes) return 0;                 /* input ended mid-burst */
        return 1;
    }
    return 0;
}

static int next_burst(unsigned *dtype, unsigned *bytes)
{
    return framed ? next_burst_framed(dtype, bytes) : next_burst_iec61937(dtype, bytes);
}


#ifdef HAVE_A52
#include <a52dec/a52.h>

/* ---- the block-at-a-time arm -------------------------------------------------------------
 *
 * WHY. An AC-3 frame is 1536 samples -- 32 ms -- made of six 256-sample blocks, and libavcodec
 * hands the whole frame back as one AVFrame. `spdif-out` therefore receives 1536 frames at once
 * and drains continuously, so its ring fill sawtooths +-768 frames and its mean has to sit high
 * enough that the trough never reaches zero. That is what the 52 ms target buys, and it is half
 * the optical path's remaining latency. liba52's API is built for the other shape: `a52_frame`
 * then `a52_block` six times, 256 samples each.
 *
 * WHETHER IT ACTUALLY HELPS IS A MEASUREMENT, not a claim. If all six blocks become available the
 * instant the frame decodes, writing them separately changes the write size and not the arrival
 * pattern, and the ring sees the same lump. `spdif-out`'s own fill min/max is the gate; if the
 * sawtooth does not collapse, this arm should be deleted rather than tuned around.
 *
 * THE CHANNEL ORDER IS THE HAZARD. liba52 emits PLANAR blocks in acmod order with LFE FIRST when
 * present, so 3/2+LFE arrives as LFE, L, C, R, Ls, Rs -- while this appliance's inputs are
 * FL FR C LFE RL RR. Nothing downstream can tell one from another: it presents as "the audio is in
 * the wrong speakers", days later, with every counter clean. That fault cost an afternoon on
 * 2026-09-19 from a different cause, and the map below is checked against the other decoder on the
 * same capture rather than trusted.
 */

/* liba52 plane index for each of our output channels, by whether the stream carries LFE.
 * Our order:            FL  FR  C  LFE RL  RR
 * liba52 3/2 no LFE:    L=0 C=1 R=2         Ls=3 Rs=4
 * liba52 3/2 with LFE:  LFE=0 L=1 C=2 R=3 Ls=4 Rs=5 */
static const int A52_MAP_LFE[6] = { 1, 3, 2, 0, 4, 5 };
static const int A52_MAP_NOLFE[6] = { 0, 2, 1, -1, 3, 4 };

static a52_state_t *a52;
static int a52_flags_last = -1;
static void a52_emit_block(const int *map, int16_t *outbuf, long *decoded,
                           long *tick_frames);

/* ---- incremental (block-at-a-time) decode -------------------------------------------------
 *
 * MEASURED FIRST, and the measurement is the only reason this exists. `ac3-block-offsets` on 100
 * frames of this television's 640 kbps stream:
 *
 *     block 0 needs  675 bytes (583..711) -> decodable  9.82 ms before the frame completes
 *     block 1       1047                                7.88 ms
 *     block 5       2557                                0.01 ms
 *
 * Block 0 is the binding constraint: later blocks arrive AHEAD of their own presentation times,
 * so the frame's contribution to latency falls from 13.3 ms to about 3.5 ms. The arm above writes
 * 256 frames at a time already and buys nothing, because it waits for the whole burst first --
 * its own docstring says to delete it if the sawtooth does not collapse. This is the missing half.
 *
 * WHY IT LEARNS RATHER THAN GUESSES. There is no table of block boundaries in the bitstream; the
 * only way to know where a block ends is to decode it. So the first frames are decoded WHOLE, and
 * liba52's own read pointer -- `state->buffer_start`, public in a52_state_t -- records how far
 * each block actually read. Validated against the truncation search: the pointer reads +2 bytes
 * (the reader's 32-bit lookahead) and is therefore always CONSERVATIVE, which is the direction
 * safety needs.
 *
 * WHY IT DOES NOT SPECULATE. An a52_block that reads past the data corrupts the decoder -- the
 * exponent and coupling state it reuses, and the IMDCT overlap, which lives inside the `samples`
 * allocation whose size is not public, so it cannot be saved and restored. A failed attempt
 * therefore cannot be retried; it can only be thrown away along with the frame. So this never
 * attempts a block until the learned threshold says it will succeed.
 *
 * FAIL-SILENT, ANSWERED. If a block ever does read past what had arrived, the audio for that
 * block is wrong and no downstream counter would show it -- it is 5 ms of subtly wrong samples in
 * one channel group. `violations` is that counter, it is reported on the tick, and the threshold
 * is raised permanently so the same block cannot do it twice. */
#define A52_BLOCKS 6
static unsigned inc_need[A52_BLOCKS];      /* learned byte threshold per block; 0 = not yet known */
static unsigned inc_need_frame;            /* ditto for a52_frame's own header parse */
static int inc_next;                       /* next block to emit in the current frame */
static int inc_started;                    /* a52_frame has been called for this frame */
static unsigned inc_size;                  /* this frame's full size, from syncinfo */
static long inc_early, inc_violations, inc_learned;

/* How far into the frame liba52 has read. `buffer_start` is the next 32-bit word it will fetch. */
static unsigned a52_read_pos(const uint8_t *base)
{
    return (unsigned)((const uint8_t *)a52->buffer_start - base);
}

/* A threshold with margin. The spread over 100 frames was 583..711 for block 0 -- about +/-10%
 * -- so a quarter of the mean is comfortably outside it without giving back much of the 9.8 ms. */
static unsigned inc_margin(unsigned pos) { return pos + pos / 4u; }


static int a52_decode_burst(const uint8_t *buf, unsigned bytes, int16_t *outbuf,
                            int *last_nch, long *decoded, long *tick_frames)
{
    int flags = 0, srate = 0, brate = 0;
    if (bytes < 7) return -1;
    if (a52_syncinfo((uint8_t *)buf, &flags, &srate, &brate) == 0) return -1;

    sample_t level = 1.0, bias = 0.0;
    /* A52_ADJUST_LEVEL is deliberately NOT set: it scales the output to avoid clipping on a
     * downmix, and we do not downmix -- the appliance's own mixer and limiter own headroom. */
    int want = flags | A52_LFE;
    if (a52_frame(a52, (uint8_t *)buf, &want, &level, bias) != 0) return -1;

    const int has_lfe = (want & A52_LFE) != 0;
    const int *map = has_lfe ? A52_MAP_LFE : A52_MAP_NOLFE;
    const int nch = has_lfe ? 6 : 5;
    if (want != a52_flags_last) {
        fprintf(stderr, "spdif-ac3: liba52 stream flags 0x%x, %d channel(s)%s at %d Hz\n",
                want, nch, has_lfe ? " + LFE" : "", srate);
        a52_flags_last = want;
        *last_nch = nch;
    }

    for (int blk = 0; blk < 6; blk++) {
        if (a52_block(a52) != 0) return -1;
        a52_emit_block(map, outbuf, decoded, tick_frames);
    }
    return 0;
}

/* Everything the incremental path needs that the whole-frame path also does: write one decoded
 * block out, 256 frames, in this appliance's channel order. Shared so the two arms cannot drift
 * apart on the channel map -- which is the hazard the map's own comment warns about. */
static void a52_emit_block(const int *map, int16_t *outbuf, long *decoded, long *tick_frames)
{
    const sample_t *s = a52_samples(a52);          /* 256 samples per channel, planar */
    for (int i = 0; i < 256; i++) {
        for (unsigned c = 0; c < OUT_CH; c++) {
            float v = 0.0f;
            int plane = (c < 6) ? map[c] : -1;
            if (plane >= 0) v = (float)s[plane * 256 + i];
            if (v > 1.0f) v = 1.0f;
            if (v < -1.0f) v = -1.0f;
            outbuf[c] = (int16_t)lrintf(v * 32767.0f);
        }
        fwrite(outbuf, sizeof(int16_t), OUT_CH, stdout);
    }
    /* THE POINT: the block leaves here, 256 frames at a time, rather than 1536 in one write. */
    (*decoded)++;
    (*tick_frames)++;
}

/* Start a frame. Called when the deframer has parsed Pa/Pb/Pc/Pd and knows how big it will be. */
static void a52_inc_begin(unsigned size)
{
    inc_next = 0;
    inc_started = 0;
    inc_size = size;
}

/* Called as payload bytes accumulate. Emits every block whose learned threshold `got` has passed.
 *
 * Returns the number of blocks emitted, so the caller can tell a frame that was fully delivered
 * early from one that still needs finishing. */
static int a52_inc_feed(const uint8_t *buf, unsigned got, int16_t *outbuf,
                        int *last_nch, long *decoded, long *tick_frames)
{
    if (!inc_enabled || inc_next >= A52_BLOCKS) return 0;
    /* Nothing is attempted until the thresholds have been learned from whole frames. A decoder
     * that reads past the data cannot be rolled back, so there is no such thing as a cheap guess
     * here -- see the header above. */
    if (!inc_need_frame || !inc_need[inc_next]) return 0;

    int emitted = 0;
    if (!inc_started) {
        if (got < inc_need_frame) return 0;
        int flags = 0, srate = 0, brate = 0;
        if (inc_size < 7 || a52_syncinfo((uint8_t *)buf, &flags, &srate, &brate) == 0) return 0;
        sample_t level = 1.0, bias = 0.0;
        int want = flags | A52_LFE;
        if (a52_frame(a52, (uint8_t *)buf, &want, &level, bias) != 0) return 0;
        if (a52_read_pos(buf) > got) { inc_violations++; inc_need_frame = inc_margin(a52_read_pos(buf)); }
        inc_started = 1;
        *last_nch = (want & A52_LFE) ? 6 : 5;
    }

    const int has_lfe = (a52_flags_last >= 0) && (a52_flags_last & A52_LFE);
    const int *map = has_lfe ? A52_MAP_LFE : A52_MAP_NOLFE;

    while (inc_next < A52_BLOCKS && inc_need[inc_next] && got >= inc_need[inc_next]) {
        if (a52_block(a52) != 0) { inc_next = A52_BLOCKS; break; }
        unsigned pos = a52_read_pos(buf);
        if (pos > got) {
            /* It read past what had arrived, so this block's samples are partly padding. The
             * decode cannot be undone, so the damage is emitted and COUNTED rather than hidden,
             * and the threshold is raised so this block cannot do it again. */
            inc_violations++;
            inc_need[inc_next] = inc_margin(pos);
        }
        a52_emit_block(map, outbuf, decoded, tick_frames);
        inc_next++;
        inc_early++;
        emitted++;
    }
    return emitted;
}

/* Called when the burst is complete. Finishes any blocks that were not emitted early, and LEARNS
 * -- reading liba52's own position after each block is the only way the thresholds are ever set. */
static int a52_inc_finish(const uint8_t *buf, unsigned bytes, int16_t *outbuf,
                          int *last_nch, long *decoded, long *tick_frames)
{
    if (inc_next >= A52_BLOCKS) { inc_next = 0; inc_started = 0; return 0; }

    if (!inc_started) {
        int flags = 0, srate = 0, brate = 0;
        if (bytes < 7 || a52_syncinfo((uint8_t *)buf, &flags, &srate, &brate) == 0) return -1;
        sample_t level = 1.0, bias = 0.0;
        int want = flags | A52_LFE;
        if (a52_frame(a52, (uint8_t *)buf, &want, &level, bias) != 0) return -1;
        unsigned hp = a52_read_pos(buf);
        if (!inc_need_frame || hp + hp / 4u > inc_need_frame) inc_need_frame = inc_margin(hp);
        inc_started = 1;
        if (want != a52_flags_last) { a52_flags_last = want; *last_nch = (want & A52_LFE) ? 6 : 5; }
    }
    const int has_lfe = (a52_flags_last & A52_LFE) != 0;
    const int *map = has_lfe ? A52_MAP_LFE : A52_MAP_NOLFE;

    for (; inc_next < A52_BLOCKS; inc_next++) {
        if (a52_block(a52) != 0) break;
        unsigned pos = a52_read_pos(buf);
        /* Learn upward only. A frame whose block happened to be compact must not lower a
         * threshold another frame has already proved too small -- that would make the fault
         * intermittent, which is the worst shape for something whose symptom is subtle. */
        unsigned want_t = inc_margin(pos);
        if (want_t > inc_need[inc_next]) { inc_need[inc_next] = want_t; inc_learned++; }
        a52_emit_block(map, outbuf, decoded, tick_frames);
    }
    inc_next = 0;
    inc_started = 0;
    return 0;
}

#endif /* HAVE_A52 */

/* ---- the declared layout, published for the supervisor ------------------------------------
 *
 * An AC-3 stream DECLARES its layout in acmod/lfeon, and this program is the only thing in the
 * appliance that reads it. Everything downstream was INFERRING the layout from channel levels,
 * which is a guess that is wrong in exactly the cases that matter: a 5.1 mix whose surrounds are
 * quiet reads as 2.0, and a routing gets rebuilt underneath the listener. docs/agent-todo.md F14.
 *
 * Measured 2026-09-19: the appliance decided "programme is 5.0" three seconds after an engine
 * start, while the servo was stuck at 2026 against a target of 512 -- i.e. from levels taken off a
 * stream that was not running. It then swapped to 5.1 and swapped again on the watchdog's restart.
 * Three audible reconfigurations, none of which needed to happen, because the decoder knew the
 * answer before the first one.
 *
 * RT DELTA: one open/write/rename to /dev/shm, which is tmpfs and therefore RAM -- `findmnt -no
 * SOURCE,FSTYPE /dev/shm` says so, and the SD card is never touched. It runs ONCE PER LAYOUT
 * CHANGE, not per frame: the caller is already inside `nch != last_nch`. A layout change is a
 * once-per-programme event that is itself far more disruptive than this write, so it is off the
 * deadline in the only sense that matters. The rename makes a reader see the old value or the new
 * one, never a half-written file. Failures are ignored on purpose -- a supervisor that cannot read
 * the hint falls back to inferring from levels, which is where it was before. */
#define LAYOUT_PATH "/dev/shm/antinode-toslink-layout"

static void publish_layout(int nch)
{
    char tmp[] = LAYOUT_PATH ".XXXXXX";
    int fd = mkstemp(tmp);
    if (fd < 0) return;
    char buf[16];
    int n = snprintf(buf, sizeof buf, "%d\n", nch);
    if (n > 0 && write(fd, buf, (size_t)n) == n) {
        fchmod(fd, 0644);
        close(fd);
        if (rename(tmp, LAYOUT_PATH) != 0) unlink(tmp);
    } else {
        close(fd);
        unlink(tmp);
    }
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--channels") && i + 1 < argc) OUT_CH = (unsigned)atoi(argv[++i]);
        else if (!strcmp(argv[i], "--framed")) framed = 1;
        else if (!strcmp(argv[i], "--dump-bursts") && i + 1 < argc) dump_path = argv[++i];
        else if (!strcmp(argv[i], "--incremental")) { inc_enabled = 1; use_a52 = 1; }
        else if (!strcmp(argv[i], "--decoder") && i + 1 < argc) use_a52 = !strcmp(argv[++i], "a52");
        else if (!strcmp(argv[i], "--verbose")) verbose = 1;
        else {
            fprintf(stderr,
                "usage: spdif-ac3 [--channels N] [--framed] [--verbose]\n\n"
                "  stdin     IEC 61937 subframe words; with --framed, the front end's burst stream\n"
                "  --decoder a52   decode with liba52, which emits 256-frame blocks instead of\n"
                "                  one 1536-frame lump, so spdif-out's ring stops being sized for\n"
                "                  the lump. Compare fill min/max before believing it helped.\n"
                "  --framed  the framing was stripped upstream (the Pico's 'd' mode): read\n"
                "            'A5 5A <type> <len16>' headers and the payload behind them\n");
            return 2;
        }
    }
    if (OUT_CH < 1 || OUT_CH > MAX_CH) { fprintf(stderr, "channels must be 1..%d\n", MAX_CH); return 2; }

    const AVCodec *codec = avcodec_find_decoder(AV_CODEC_ID_AC3);
    if (!codec) { fprintf(stderr, "no AC-3 decoder in this libavcodec\n"); return 1; }
    AVCodecContext *ctx = avcodec_alloc_context3(codec);
    AVPacket *pkt = av_packet_alloc();
    AVFrame *frame = av_frame_alloc();
    if (!ctx || !pkt || !frame || avcodec_open2(ctx, codec, NULL) < 0) {
        fprintf(stderr, "could not open the AC-3 decoder\n"); return 1;
    }

    int16_t outbuf[MAX_CH];
    /* The hunt is a two-word window: a burst begins Pa then Pb in consecutive subframe words. */
    long bursts = 0, decoded = 0, skipped = 0;
    unsigned warned_type = 0, warned_width = 0;
    /* WHAT THE STREAM SAYS IT IS. Reported on a tick and, separately, the moment it changes.
     *
     * This decoder knew the answer all along -- `frame->ch_layout.nb_channels` -- and only ever
     * mentioned it while truncating. So "is this film encoded differently?" could not be answered
     * from the appliance at all: you had to notice that bus channels 2..5 were silent and reason
     * backwards. A Dolby Digital 2.0 track and a Dolby Digital 5.1 track look identical from every
     * other angle, both being AC-3 over the same optical cable at the same rate, and the routing
     * narrowing to stereo on one of them is correct behaviour that reads exactly like a fault.
     *
     * The CHANGE line is the one that matters: a track switch mid-session is the event, and a
     * counter that only reports totals every ten seconds would bury it. */
    int last_nch = -1, last_rate = -1;
    time_t last_tick = time(NULL);
    long tick_bursts = 0, tick_frames = 0, tick_skipped = 0;
    /* The burst PAYLOAD size, which is the one number that says how long a frame takes to arrive.
     *
     * IEC 61937 carries the payload in the 16-bit subframes of a stereo stream -- 4 bytes per
     * frame at 48 kHz -- and an AC-3 frame cannot be decoded until its last byte is in. So the
     * audio's unavoidable wait is payload/4/48 ms, and NOTHING downstream can give it back. At
     * 448 kbps that is 1792 bytes and 9.3 ms; at 640 kbps, 2560 bytes and 13.3.
     *
     * It is reported because the latency budget carried 13.0 ms here as a HARDCODED CONSTANT,
     * picked once and never checked against the television actually in the room. It was the
     * largest single row in that budget. A guess in the biggest row is where effort gets aimed
     * wrongly, and this is four counters on a ten-second tick to replace it with a fact. */
    unsigned tick_bytes_min = 0, tick_bytes_max = 0;
    double tick_bytes_sum = 0.0;
    /* Pace the output, for the reason spdif-decode documents: without this glibc buffers stdout at
     * the pipe's block size and this stage delivers 682-frame lumps (8192 bytes of 6-channel S16),
     * which is what `spdif-out`'s ring then has to be sized for. A REAL buffer -- passing NULL
     * leaves glibc free to pick 8192 again, which is exactly how the bug downstream survived a fix.
     * 1536 bytes is 128 six-channel frames, 2.7 ms. */
    static char ac3_outbuf[1536];
    setvbuf(stdout, ac3_outbuf, _IOFBF, sizeof ac3_outbuf);

    unsigned dtype = 0, bytes = 0;

#ifdef HAVE_A52
    if (use_a52) {
        /* mm_accel 0: let liba52 pick what the CPU has. There is no SIMD path that matters on
         * aarch64 here and asking for one it cannot do returns a null state. */
        a52 = a52_init(0);
        if (!a52) { fprintf(stderr, "spdif-ac3: a52_init failed\n"); return 1; }
        fprintf(stderr, "spdif-ac3: decoding with liba52, 256-frame blocks%s\n",
                inc_enabled ? ", incrementally (blocks leave as their bytes arrive)" : "");
        inc_outbuf = outbuf; inc_last_nch = &last_nch;
        inc_decoded = &decoded; inc_tick_frames = &tick_frames;
    }
#else
    if (use_a52) {
        fprintf(stderr, "spdif-ac3: built without liba52 -- rebuild with -DHAVE_A52 "
                        "and -la52; falling back to libavcodec\n");
        use_a52 = 0;
    }
#endif

    while (next_burst(&dtype, &bytes)) {
        bursts++;

        if (dtype != 1) {
            if (!warned_type) {
                fprintf(stderr, "spdif-ac3: payload is %s (Pc type %u), which this stage does not "
                                "decode -- the caller should route it to ffmpeg\n",
                        type_name(dtype), dtype);
                warned_type = 1;
            }
            skipped++;
            tick_skipped++;
            continue;
        }

#ifdef HAVE_A52
        if (use_a52) {
            int bad = inc_enabled
                ? a52_inc_finish(burst, bytes, outbuf, &last_nch, &decoded, &tick_frames)
                : a52_decode_burst(burst, bytes, outbuf, &last_nch, &decoded, &tick_frames);
            if (bad < 0) { skipped++; tick_skipped++; }
            tick_bursts++;
            goto tick;
        }
#endif

        /* THE POINT OF THE WHOLE FILE: the packet goes to the decoder here, the moment its last
         * byte has arrived, rather than after the padding out to the next burst boundary. */
        if (tick_bytes_min == 0 || bytes < tick_bytes_min) tick_bytes_min = bytes;
        if (bytes > tick_bytes_max) tick_bytes_max = bytes;
        tick_bytes_sum += (double)bytes;
        dump_burst(burst, bytes);
        pkt->data = burst;
        pkt->size = (int)bytes;
        if (avcodec_send_packet(ctx, pkt) < 0) { skipped++; tick_skipped++; continue; }

        while (avcodec_receive_frame(ctx, frame) == 0) {
            int nch = frame->ch_layout.nb_channels;
            if (nch != last_nch || frame->sample_rate != last_rate) {
                /* Named the way a listener thinks about it, because "2 channels" and "5.1" are
                 * the same fact and only one of them answers the question being asked. */
                const char *what = nch >= 6 ? "5.1" : nch == 3 ? "3.0"
                                 : nch == 2 ? "2.0 (stereo)" : nch == 1 ? "1.0 (mono)" : "?";
                fprintf(stderr, "spdif-ac3: stream is AC-3 %s -- %d channel(s) at %d Hz%s\n",
                        what, nch, frame->sample_rate,
                        last_nch < 0 ? "" : " (CHANGED)");
                /* Publish only a layout this program can NAME. Measured 2026-09-20 across a
                 * real format change: "AC-3 ? -- 5 channel(s)" for 32 ms, between two 5.1
                 * readings. Five channels is not a layout the appliance has, and `what` already
                 * says so -- so handing it downstream would assert a shape nothing declared and
                 * could cost a routing rebuild on a transient. An unpublished change simply
                 * leaves the last good declaration standing, which is the honest answer. */
                if (what[0] != '?') publish_layout(nch);
                last_nch = nch;
                last_rate = frame->sample_rate;
            }
            if ((unsigned)nch > OUT_CH && !warned_width) {
                fprintf(stderr, "spdif-ac3: stream has %d channels, cable is %u -- truncating\n",
                        nch, OUT_CH);
                warned_width = 1;
            }
            int use = nch < (int)OUT_CH ? nch : (int)OUT_CH;
            for (int s = 0; s < frame->nb_samples; s++) {
                for (int c = 0; c < (int)OUT_CH; c++) {
                    float v = 0.0f;
                    if (c < use) {
                        /* AC-3 decodes to planar float; a plane per channel. */
                        if (frame->format == AV_SAMPLE_FMT_FLTP)
                            v = ((const float *)frame->extended_data[c])[s];
                        else if (frame->format == AV_SAMPLE_FMT_FLT)
                            v = ((const float *)frame->extended_data[0])[s * nch + c];
                    }
                    if (v > 1.0f) v = 1.0f;
                    if (v < -1.0f) v = -1.0f;
                    outbuf[c] = (int16_t)lrintf(v * 32767.0f);
                }
                fwrite(outbuf, sizeof(int16_t), OUT_CH, stdout);
            }
            decoded++;
            tick_frames++;
        }
        tick_bursts++;
#ifdef HAVE_A52
    tick:                      /* only the a52 arm jumps here; a label with no goto is a warning */
#endif
        {
            time_t now = time(NULL);
            if (now - last_tick >= 10) {
                const char *what = last_nch >= 6 ? "5.1" : last_nch == 3 ? "3.0"
                                 : last_nch == 2 ? "2.0" : last_nch == 1 ? "1.0" : "?";
                double mean_b = tick_bursts ? tick_bytes_sum / (double)tick_bursts : 0.0;
                fprintf(stderr, "spdif-ac3: AC-3 %s, %ld burst(s), %ld frame(s), "
                                "%ld skipped in %llds; payload %.0f B (%u..%u) "
                                "= %.1f ms to arrive\n",
                        what, tick_bursts, tick_frames, tick_skipped,
                        (long long)(now - last_tick),
                        mean_b, tick_bytes_min, tick_bytes_max,
                        mean_b / 4.0 / 48.0);
#ifdef HAVE_A52
                /* The incremental arm's own line, and `violations` is the reason it exists. A
                 * block that read past the bytes that had arrived is partly padding -- about 5 ms
                 * of subtly wrong samples -- and NOTHING downstream can see that. Every other
                 * counter in this appliance would read clean while it happened. */
                if (inc_enabled)
                    fprintf(stderr, "spdif-ac3:   incremental: %ld block(s) early, "
                                    "%ld violation(s), thresholds %u/%u/%u/%u/%u/%u after %ld "
                                    "learn(s)\n",
                            inc_early, inc_violations,
                            inc_need[0], inc_need[1], inc_need[2],
                            inc_need[3], inc_need[4], inc_need[5], inc_learned);
#endif
                last_tick = now;
                tick_bursts = tick_frames = tick_skipped = 0;
                tick_bytes_min = tick_bytes_max = 0;
                tick_bytes_sum = 0.0;
            }
        }
    }

    fflush(stdout);
    if (verbose)
        fprintf(stderr, "spdif-ac3: %ld burst(s), %ld frame(s) decoded, %ld skipped\n",
                bursts, decoded, skipped);
#ifdef HAVE_A52
    /* Also at exit, not only on the ten-second tick: an OFFLINE run over a capture finishes in
     * under a second and never reaches a tick, and the offline run is where this arm is verified
     * against the whole-frame decode. A counter that only appears in production is not a counter
     * you can test with. */
    if (inc_enabled)
        fprintf(stderr, "spdif-ac3: incremental: %ld block(s) early, %ld violation(s), "
                        "thresholds %u/%u/%u/%u/%u/%u after %ld learn(s)\n",
                inc_early, inc_violations, inc_need[0], inc_need[1], inc_need[2],
                inc_need[3], inc_need[4], inc_need[5], inc_learned);
#endif
    av_frame_free(&frame);
    av_packet_free(&pkt);
    avcodec_free_context(&ctx);
    return 0;
}
