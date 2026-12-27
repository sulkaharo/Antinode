/* See display-feed.h. */
#define _GNU_SOURCE
#include "display-feed.h"

#include <errno.h>
#include <math.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

static struct {
    char host[128];
    int port;
    pthread_mutex_t lock;
    feed_snapshot snap;
    feed_counters ctr;
    volatile bool run, want_live, want_haze, conn_haze;
    volatile double status_hz;
    pthread_t th_live, th_status;
    double last_frame_t;
} F = { .lock = PTHREAD_MUTEX_INITIALIZER };

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

/* ------------------------------------------------------------------ sockets */

static int dial(void)
{
    char port[16];
    snprintf(port, sizeof port, "%d", F.port);
    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof hints);
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    if (getaddrinfo(F.host, port, &hints, &res) != 0) return -1;
    int fd = -1;
    for (struct addrinfo *a = res; a; a = a->ai_next) {
        fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        if (fd < 0) continue;
        if (connect(fd, a->ai_addr, a->ai_addrlen) == 0) break;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    if (fd >= 0) {
        int one = 1;
        /* The server disables Nagle on its side for the same reason: the frames are small and
         * frequent, and coalescing them into delayed bursts makes the graphs update two or three
         * times a second while the producer is managing fifteen. */
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    }
    return fd;
}

static bool send_get(int fd, const char *path)
{
    char req[512];
    int n = snprintf(req, sizeof req,
                     "GET %s HTTP/1.0\r\nHost: %s\r\nConnection: close\r\n"
                     "User-Agent: antinode-display\r\n\r\n", path, F.host);
    return write(fd, req, (size_t)n) == n;
}

/* ------------------------------------------------------- a very small JSON reader
 *
 * The producer is our own service and the payloads are flat, so this finds `"key":` at the top
 * level and reads the scalar after it. It is NOT a JSON parser and does not pretend to be: it
 * understands strings, numbers, booleans and null, skips nested objects and arrays when looking
 * for the next key, and returns a miss rather than guessing. A miss leaves the field alone, so a
 * payload that grows a key breaks nothing. */

static const char *find_key(const char *s, const char *key)
{
    size_t kl = strlen(key);
    for (const char *p = s; (p = strchr(p, '"')) != NULL; p++) {
        if (strncmp(p + 1, key, kl) == 0 && p[1 + kl] == '"') {
            const char *c = p + 2 + kl;
            while (*c == ' ') c++;
            if (*c == ':') { c++; while (*c == ' ') c++; return c; }
        }
    }
    return NULL;
}

static bool json_str(const char *s, const char *key, char *out, size_t cap)
{
    const char *v = find_key(s, key);
    if (!v || *v != '"') return false;
    v++;
    size_t i = 0;
    while (*v && *v != '"' && i + 1 < cap) {
        if (*v == '\\' && v[1]) {
            v++;
            char c = *v++;
            out[i++] = (c == 'n') ? ' ' : (c == 't') ? ' ' : c;    /* ASCII only, one line only */
            continue;
        }
        out[i++] = *v++;
    }
    out[i] = 0;
    return true;
}

static bool json_num(const char *s, const char *key, double *out)
{
    const char *v = find_key(s, key);
    if (!v) return false;
    if (*v == 'n') return false;                                   /* null: leave the field alone */
    char *end = NULL;
    double d = strtod(v, &end);
    if (end == v) return false;
    *out = d;
    return true;
}

static bool json_bool(const char *s, const char *key, bool *out)
{
    const char *v = find_key(s, key);
    if (!v) return false;
    if (!strncmp(v, "true", 4)) { *out = true; return true; }
    if (!strncmp(v, "false", 5)) { *out = false; return true; }
    return false;
}

/* The biggest number in a flat JSON array of numbers, e.g. `"playback_peak": [-14.2, -13.8]`.
 * Empty array or nothing found leaves `*out` alone, which is what keeps a meter from slamming to
 * -100 dB the moment a key is missing rather than zero. */
static bool json_arr_max(const char *s, const char *key, double *out)
{
    const char *v = find_key(s, key);
    if (!v || *v != '[') return false;
    v++;
    bool any = false;
    double best = -1e9;
    while (*v && *v != ']') {
        while (*v == ' ' || *v == ',') v++;
        if (*v == ']' || !*v) break;
        char *end = NULL;
        double d = strtod(v, &end);
        if (end == v) break;
        if (d > best) best = d;
        any = true;
        v = end;
    }
    if (any) *out = best;
    return any;
}

/* The first string of a flat array of strings, for `path_problems`. One line, never a list: the
 * panel reports that something is wrong and where to look, and the full picture lives in
 * /agent/engine and prove-chain (docs/display-plan.md, the playback-focused scope). */
static bool json_arr_first_str(const char *s, const char *key, char *out, size_t cap)
{
    const char *v = find_key(s, key);
    if (!v || *v != '[') return false;
    v++;
    while (*v == ' ') v++;
    if (*v != '"') { out[0] = 0; return true; }
    v++;
    size_t i = 0;
    while (*v && *v != '"' && i + 1 < cap) out[i++] = *v++;
    out[i] = 0;
    return true;
}

/* A flat JSON array at `v` (pointing at '[') of numbers, null, true or false, into `out`. null is
 * NAN -- "no reading", which the STAGE view must be able to tell apart from silence. Returns the
 * count read, or -1 when `v` is not an array. */
static int json_arr_f(const char *v, float *out, int max)
{
    if (!v || *v != '[') return -1;
    v++;
    int n = 0;
    while (*v && *v != ']' && n < max) {
        while (*v == ' ' || *v == ',') v++;
        if (*v == ']' || !*v) break;
        if (!strncmp(v, "null", 4)) { out[n++] = NAN; v += 4; continue; }
        if (!strncmp(v, "true", 4)) { out[n++] = 1.0f; v += 4; continue; }
        if (!strncmp(v, "false", 5)) { out[n++] = 0.0f; v += 5; continue; }
        char *end = NULL;
        double d = strtod(v, &end);
        if (end == v) break;
        out[n++] = (float)d;
        v = end;
    }
    return n;
}

/* A flat JSON array of short strings at `v`, each truncated to the slot. Returns the count. */
static int json_arr_s(const char *v, char (*out)[12], int max)
{
    if (!v || *v != '[') return -1;
    v++;
    int n = 0;
    while (*v && *v != ']' && n < max) {
        while (*v == ' ' || *v == ',') v++;
        if (*v != '"') break;
        v++;
        size_t i = 0;
        while (*v && *v != '"') { if (i + 1 < sizeof out[0]) out[n][i++] = *v; v++; }
        out[n][i] = 0;
        if (*v == '"') v++;
        n++;
    }
    return n;
}

/* ------------------------------------------------------------------- base64 */

static int b64v(char c)
{
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

static size_t b64_decode(const char *in, size_t inlen, unsigned char *out, size_t cap)
{
    size_t o = 0;
    int acc = 0, bits = 0;
    for (size_t i = 0; i < inlen; i++) {
        int v = b64v(in[i]);
        if (v < 0) continue;
        acc = (acc << 6) | v;
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            if (o < cap) out[o++] = (unsigned char)((acc >> bits) & 0xFF);
        }
    }
    return o;
}

/* The value of `key` as a base64 string, decoded. Returns bytes written, 0 for null or missing. */
static size_t json_b64(const char *s, const char *key, unsigned char *out, size_t cap)
{
    const char *v = find_key(s, key);
    if (!v || *v != '"') return 0;
    v++;
    const char *e = strchr(v, '"');
    if (!e) return 0;
    return b64_decode(v, (size_t)(e - v), out, cap);
}

/* ------------------------------------------------------------- the live stream */

static void note_gap(double dt_ms)
{
    if (dt_ms < 50) F.ctr.gap_lt50++;
    else if (dt_ms < 100) F.ctr.gap_lt100++;
    else if (dt_ms < 200) F.ctr.gap_lt200++;
    else if (dt_ms < 500) F.ctr.gap_lt500++;
    else F.ctr.gap_ge500++;
    if (dt_ms > F.ctr.gap_max_ms) F.ctr.gap_max_ms = dt_ms;
}

static void handle_frame(const char *line)
{
    static unsigned char raw[FEED_BANDS * 4 > FEED_GON * 4 ? FEED_BANDS * 4 : FEED_GON * 4];
    double t = now_s();

    pthread_mutex_lock(&F.lock);
    if (F.last_frame_t > 0) note_gap((t - F.last_frame_t) * 1000.0);
    F.last_frame_t = t;
    F.ctr.frames++;

    /* The grid arrives once, on the first frame of a connection, and never again -- so it must be
     * kept across frames and re-read on every reconnect. */
    size_t n = json_b64(line, "f", raw, sizeof raw);
    if (n == FEED_BANDS * 4) memcpy(F.snap.grid, raw, n);

    n = json_b64(line, "db", raw, sizeof raw);
    if (n == FEED_BANDS * 4) {
        memcpy(F.snap.db, raw, n);
        F.snap.have_spectrum = true;
    } else {
        F.snap.have_spectrum = false;     /* explicit silence, not a dropout */
    }

    n = json_b64(line, "st", raw, sizeof raw);
    if (n >= FEED_GON * 4) {
        const short *q = (const short *)(const void *)raw;
        for (int i = 0; i < FEED_GON; i++) {
            F.snap.l[i] = (float)q[2 * i] / 32768.0f;
            F.snap.r[i] = (float)q[2 * i + 1] / 32768.0f;
        }
        F.snap.have_stereo = true;
    } else {
        F.snap.have_stereo = false;
    }

    /* The STAGE descriptor, when this frame carries one. All four arrays must agree on the count,
     * or none of it is taken: half a layout would put one speaker's name on another's level. */
    const char *o = find_key(line, "o");
    if (o && *o == '{') {
        char names[FEED_OUTS][12];
        float ang[FEED_OUTS], sub[FEED_OUTS], on[FEED_OUTS], w[FEED_OUTS];
        int nn = json_arr_s(find_key(o, "n"), names, FEED_OUTS);
        int nw = json_arr_f(find_key(o, "w"), w, FEED_OUTS);
        if (nn > 0 && json_arr_f(find_key(o, "a"), ang, FEED_OUTS) == nn &&
            json_arr_f(find_key(o, "sub"), sub, FEED_OUTS) == nn &&
            json_arr_f(find_key(o, "on"), on, FEED_OUTS) == nn) {
            F.snap.n_out = nn;
            for (int i = 0; i < nn; i++) {
                memcpy(F.snap.out_name[i], names[i], sizeof names[i]);
                F.snap.out_ang[i] = ang[i];
                F.snap.out_sub[i] = sub[i] > 0.5f;
                F.snap.out_on[i] = on[i] > 0.5f;
                F.snap.out_w[i] = (nw == nn && w[i] == w[i]) ? w[i] : 1.0f;
            }
        } else {
            F.ctr.parse_errors++;
        }
    }
    /* The programme descriptor. It is searched from "p": { onward so its "n" and "on" are not
     * confused with the speaker descriptor's, which may be in the same frame. */
    const char *pd = find_key(line, "p");
    if (pd && *pd == '{') {
        char names[FEED_PROG][12];
        float ang[FEED_PROG], kind[FEED_PROG], on[FEED_PROG];
        int nn = json_arr_s(find_key(pd, "n"), names, FEED_PROG);
        if (nn > 0 && json_arr_f(find_key(pd, "a"), ang, FEED_PROG) == nn &&
            json_arr_f(find_key(pd, "k"), kind, FEED_PROG) == nn &&
            json_arr_f(find_key(pd, "on"), on, FEED_PROG) == nn) {
            F.snap.n_prog = nn;
            for (int i = 0; i < nn; i++) {
                memcpy(F.snap.prog_name[i], names[i], sizeof names[i]);
                F.snap.prog_ang[i] = ang[i];
                F.snap.prog_kind[i] = (int)kind[i];
                F.snap.prog_on[i] = on[i] > 0.5f;
            }
        } else {
            F.ctr.parse_errors++;
        }
    }
    double dv;
    F.snap.dlg_c = json_num(line, "dc", &dv) ? (float)dv : NAN;
    F.snap.dlg_s = json_num(line, "ds", &dv) ? (float)dv : NAN;
    static unsigned char hz[FEED_PROG * AND_HAZE_BANDS];
    size_t nh = json_b64(line, "hz", hz, sizeof hz);
    if (F.snap.n_prog > 0 && nh == (size_t)F.snap.n_prog * AND_HAZE_BANDS) {
        for (int i = 0; i < F.snap.n_prog; i++)
            for (int b = 0; b < AND_HAZE_BANDS; b++)
                F.snap.haze[i][b] = (float)hz[i * AND_HAZE_BANDS + b] - 120.0f;
        F.snap.have_haze = true;
    } else {
        F.snap.have_haze = false;
    }

    float rms[FEED_OUTS], pk[FEED_OUTS];
    int nr = json_arr_f(find_key(line, "or"), rms, FEED_OUTS);
    int np = json_arr_f(find_key(line, "op"), pk, FEED_OUTS);
    if (nr > 0 && nr == np && nr == F.snap.n_out) {
        memcpy(F.snap.out_rms, rms, sizeof(float) * (size_t)nr);
        memcpy(F.snap.out_peak, pk, sizeof(float) * (size_t)nr);
        F.snap.have_outs = true;
    } else {
        F.snap.have_outs = false;
        F.ctr.no_levels++;
    }
    pthread_mutex_unlock(&F.lock);
}

static void *live_thread(void *arg)
{
    (void)arg;
    char *buf = malloc(1 << 16);
    size_t used = 0;
    while (F.run) {
        if (!F.want_live) { usleep(200000); continue; }
        int fd = dial();
        F.conn_haze = F.want_haze;
        if (fd < 0 || !send_get(fd, F.conn_haze ? "/agent/live?haze=1" : "/agent/live")) {
            if (fd >= 0) close(fd);
            pthread_mutex_lock(&F.lock);
            F.ctr.reconnects++;
            pthread_mutex_unlock(&F.lock);
            /* A second between attempts. The service restarts on every deploy, so a reconnect is
             * NORMAL here and must be silent -- but it is counted, because a silent recovery
             * nobody counts is how every other counter reads zero while the thing is broken. */
            sleep(1);
            continue;
        }
        used = 0;
        bool headers = true;
        while (F.run && F.want_live && F.conn_haze == F.want_haze) {
            ssize_t got = read(fd, buf + used, (1 << 16) - used - 1);
            if (got <= 0) break;
            used += (size_t)got;
            buf[used] = 0;
            for (;;) {
                char *nl = memchr(buf, '\n', used);
                if (!nl) break;
                *nl = 0;
                if (headers) {
                    if (nl == buf || (nl == buf + 1 && buf[0] == '\r')) headers = false;
                } else if (nl > buf) {
                    handle_frame(buf);
                }
                size_t rest = used - (size_t)(nl - buf) - 1;
                memmove(buf, nl + 1, rest);
                used = rest;
            }
            if (used >= (1 << 16) - 2) used = 0;      /* a line longer than the buffer: resync */
        }
        close(fd);
        pthread_mutex_lock(&F.lock);
        F.ctr.reconnects++;
        F.last_frame_t = 0;
        pthread_mutex_unlock(&F.lock);
    }
    free(buf);
    return NULL;
}

/* ------------------------------------------------------------ the status poll */

static char *fetch(const char *path)
{
    int fd = dial();
    if (fd < 0) return NULL;
    if (!send_get(fd, path)) { close(fd); return NULL; }
    size_t cap = 1 << 16, used = 0;
    char *b = malloc(cap);
    for (;;) {
        if (used + 4096 > cap) {
            cap *= 2;
            if (cap > (1u << 22)) break;
            b = realloc(b, cap);
        }
        ssize_t got = read(fd, b + used, cap - used - 1);
        if (got <= 0) break;
        used += (size_t)got;
    }
    close(fd);
    b[used] = 0;
    char *body = strstr(b, "\r\n\r\n");
    if (body) memmove(b, body + 4, strlen(body + 4) + 1);
    return b;
}

static void poll_state(void)
{
    char *b = fetch("/api/state");
    pthread_mutex_lock(&F.lock);
    F.ctr.status_polls++;
    pthread_mutex_unlock(&F.lock);
    if (!b) {
        pthread_mutex_lock(&F.lock);
        F.ctr.status_errors++;
        pthread_mutex_unlock(&F.lock);
        return;
    }
    feed_snapshot s;
    pthread_mutex_lock(&F.lock);
    s = F.snap;
    pthread_mutex_unlock(&F.lock);

    if (json_str(b, "running", s.run_mode, sizeof s.run_mode))
        s.running = s.run_mode[0] != 0 && strcmp(s.run_mode, "null") != 0;
    json_str(b, "profile", s.profile, sizeof s.profile);
    json_num(b, "volume", &s.volume_db);
    json_num(b, "capture", &s.in_peak_db);
    json_arr_max(b, "playback_peak", &s.out_peak_db);
    double cl = (double)s.clipped;
    if (json_num(b, "clipped", &cl)) s.clipped = (long)cl;
    if (!json_arr_first_str(b, "path_problems", s.problem, sizeof s.problem)) s.problem[0] = 0;
    /* The programme block: what is being DRIVEN against what the routing has. Two different
     * questions, and a silent rear reads as a broken speaker when they disagree. */
    const char *pg = find_key(b, "programme");
    if (pg) {
        json_str(pg, "playing", s.playing_layout, sizeof s.playing_layout);
        json_str(pg, "full", s.full_layout, sizeof s.full_layout);
        json_bool(pg, "narrowed", &s.narrowed);
    }
    free(b);

    pthread_mutex_lock(&F.lock);
    /* Copy back only the fields this poll owns: the live thread owns the spectrum and the stereo
     * block, and clobbering them here would race it. */
    F.snap.running = s.running;
    memcpy(F.snap.run_mode, s.run_mode, sizeof s.run_mode);
    memcpy(F.snap.profile, s.profile, sizeof s.profile);
    F.snap.volume_db = s.volume_db;
    F.snap.in_peak_db = s.in_peak_db;
    F.snap.out_peak_db = s.out_peak_db;
    F.snap.clipped = s.clipped;
    memcpy(F.snap.problem, s.problem, sizeof s.problem);
    memcpy(F.snap.playing_layout, s.playing_layout, sizeof s.playing_layout);
    memcpy(F.snap.full_layout, s.full_layout, sizeof s.full_layout);
    F.snap.narrowed = s.narrowed;
    pthread_mutex_unlock(&F.lock);
}

static void poll_sources(void)
{
    char *b = fetch("/agent/sources");
    if (!b) return;
    char name[64] = "", why[200] = "";
    json_str(b, "playing", name, sizeof name);
    json_str(b, "why", why, sizeof why);
    /* "active" is the arbiter's own answer about the WRITER. `playing` names the source that won
     * the bus; an empty name means nothing did, which is the honest "not playing". */
    bool active = name[0] != 0 && strcmp(name, "none") != 0;
    free(b);
    pthread_mutex_lock(&F.lock);
    memcpy(F.snap.source, name, sizeof name);
    memcpy(F.snap.why, why, sizeof why);
    F.snap.source_active = active;
    pthread_mutex_unlock(&F.lock);
}

static void *status_thread(void *arg)
{
    (void)arg;
    double next_src = 0;
    while (F.run) {
        poll_state();
        double t = now_s();
        if (t >= next_src) { poll_sources(); next_src = t + 2.0; }
        double hz = F.status_hz > 0.01 ? F.status_hz : 0.2;
        usleep((useconds_t)(1e6 / hz));
    }
    return NULL;
}

/* --------------------------------------------------------------------- api */

bool feed_start(const char *host, int port)
{
    snprintf(F.host, sizeof F.host, "%s", host);
    F.port = port;
    F.run = true;
    F.want_live = true;
    F.status_hz = 2.0;
    F.snap.volume_db = -60.0;
    F.snap.in_peak_db = -100.0;
    F.snap.out_peak_db = -100.0;
    if (pthread_create(&F.th_live, NULL, live_thread, NULL) != 0) return false;
    if (pthread_create(&F.th_status, NULL, status_thread, NULL) != 0) return false;
    return true;
}

void feed_stop(void)
{
    F.run = false;
    F.want_live = false;
    pthread_join(F.th_live, NULL);
    pthread_join(F.th_status, NULL);
}

void feed_live(bool want) { F.want_live = want; }
void feed_live_haze(bool want) { F.want_haze = want; }
void feed_status_rate(double hz) { F.status_hz = hz; }

void feed_snapshot_get(feed_snapshot *out)
{
    pthread_mutex_lock(&F.lock);
    *out = F.snap;
    out->live_age_s = F.last_frame_t > 0 ? now_s() - F.last_frame_t : 1e9;
    pthread_mutex_unlock(&F.lock);
}

void feed_counters_take(feed_counters *out)
{
    pthread_mutex_lock(&F.lock);
    *out = F.ctr;
    memset(&F.ctr, 0, sizeof F.ctr);
    pthread_mutex_unlock(&F.lock);
}
