/* antinode-steer.c -- Real-time 5.1 -> 7.1 subband active surround steerer.
 *
 * Reads 8-channel S32_LE PCM on stdin, writes 8-channel S32_LE PCM on stdout.
 * Drops directly between `antinode-tee` and CamillaDSP with zero ALSA loopback
 * hops and only 5.33 ms latency (N=512, hop=256 @ 48 kHz).
 *
 * Channel layout (8-ch S32_LE):
 *   0: FL   (passed through, latency-matched by 1 hop = 256 samples)
 *   1: FR   (passed through, latency-matched)
 *   2: C    (passed through, latency-matched)
 *   3: LFE  (passed through, latency-matched)
 *   4: SL   (input SL -> steered SL_out)
 *   5: SR   (input SR -> steered SR_out)
 *   6: RL   (synthesized rear-left  from SL/SR subband coherence & ambience)
 *   7: RR   (synthesized rear-right from SL/SR subband coherence & ambience)
 *
 * Algorithm (perceptual 16-band STFT active steering, constant-power):
 *   For each band b:
 *     P_L   = smooth(|SL|^2),  P_R = smooth(|SR|^2),  C_LR = smooth(SL * conj(SR))
 *     rho+  = max(0, Re(C_LR)) / (sqrt(P_L * P_R) + eps)   [rear-center coherence]
 *     alpha = |P_L - P_R| / (P_L + P_R + eps)              [side dominance]
 *     delta = (1 - rho+) * (1 - alpha)                     [diffuse ambience]
 *
 *     w_rear = rho+^2 * (1 - alpha)                        [correlated rear-center]
 *     w_amb  = amb_share * delta                           [uncorrelated ambience]
 *     r      = clamp(strength * (w_rear + w_amb), 0, 0.88)
 *     g_side = sqrt(1 - r),  g_rear = sqrt(r)              [exact power conservation]
 *
 *   - Hard-panned SL (or SR): alpha -> 1, r -> 0 => 100% SL (or SR), 0% rear bleed.
 *   - In-phase SL+SR (rear-center): rho+ -> 1, alpha -> 0 => 88% RL+RR, 12% SL+SR.
 *   - Diffuse ambience (rain/reverb): delta -> 1 => 65% sides + 35% decorrelated rears.
 *
 * Build:
 *   gcc -O2 -Wall -Wextra -std=gnu11 -o antinode-steer linux/antinode-steer.c -lm
 */
#include <errno.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define CHANNELS     8
#define FFT_N        512
#define HOP          256
#define NBINS        (FFT_N / 2 + 1)
#define NBANDS       16
#define FULL_SCALE   2147483648.0f
#define PI_F         3.14159265358979323846f
#define EPS          1e-12f

typedef struct {
    float re;
    float im;
} cpx;

/* In-place iterative radix-2 Cooley-Tukey FFT (inv=0 forward, inv=1 inverse). */
static void fft512(cpx *x, int inv)
{
    /* Bit-reversal permutation */
    for (int i = 1, j = 0; i < FFT_N; i++) {
        int bit = FFT_N >> 1;
        for (; j & bit; bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) {
            cpx t = x[i];
            x[i] = x[j];
            x[j] = t;
        }
    }
    for (int len = 2; len <= FFT_N; len <<= 1) {
        float ang = (inv ? 2.0f : -2.0f) * PI_F / (float)len;
        float wlen_re = cosf(ang);
        float wlen_im = sinf(ang);
        int half = len >> 1;
        for (int i = 0; i < FFT_N; i += len) {
            float w_re = 1.0f, w_im = 0.0f;
            for (int j = 0; j < half; j++) {
                cpx u = x[i + j];
                cpx v = {
                    x[i + j + half].re * w_re - x[i + j + half].im * w_im,
                    x[i + j + half].re * w_im + x[i + j + half].im * w_re
                };
                x[i + j].re = u.re + v.re;
                x[i + j].im = u.im + v.im;
                x[i + j + half].re = u.re - v.re;
                x[i + j + half].im = u.im - v.im;
                float n_re = w_re * wlen_re - w_im * wlen_im;
                float n_im = w_re * wlen_im + w_im * wlen_re;
                w_re = n_re;
                w_im = n_im;
            }
        }
    }
    if (inv) {
        float s = 1.0f / (float)FFT_N;
        for (int i = 0; i < FFT_N; i++) {
            x[i].re *= s;
            x[i].im *= s;
        }
    }
}

static ssize_t read_full(int fd, void *buf, size_t n)
{
    uint8_t *p = (uint8_t *)buf;
    size_t got = 0;
    while (got < n) {
        ssize_t r = read(fd, p + got, n - got);
        if (r == 0) return (ssize_t)got;
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        got += (size_t)r;
    }
    return (ssize_t)got;
}

static int write_full(int fd, const void *buf, size_t n)
{
    const uint8_t *p = (const uint8_t *)buf;
    size_t sent = 0;
    while (sent < n) {
        ssize_t w = write(fd, p + sent, n - sent);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            return -1;
        }
        sent += (size_t)w;
    }
    return 0;
}

static inline int32_t f32_to_s32(float v)
{
    if (v >= 0.999999f) return INT32_MAX;
    if (v <= -0.999999f) return -INT32_MAX;
    return (int32_t)lrintf(v * (float)INT32_MAX);
}

int main(int argc, char **argv)
{
    float strength = 1.0f;
    float amb_share = 0.45f;
    float max_rear = 0.88f;
    int fs = 48000;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--strength") == 0 && i + 1 < argc) {
            strength = strtof(argv[++i], NULL);
            if (strength < 0.0f) strength = 0.0f;
            if (strength > 1.0f) strength = 1.0f;
        } else if (strcmp(argv[i], "--ambience") == 0 && i + 1 < argc) {
            amb_share = strtof(argv[++i], NULL);
            if (amb_share < 0.0f) amb_share = 0.0f;
            if (amb_share > 0.6f) amb_share = 0.6f;
        } else if (strcmp(argv[i], "--rate") == 0 && i + 1 < argc) {
            fs = atoi(argv[++i]);
            if (fs < 8000) fs = 48000;
        } else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
            fprintf(stderr,
                    "Usage: antinode-steer [--strength 0..1] [--ambience 0..0.6] [--rate 48000]\n"
                    "Reads 8-ch S32_LE on stdin, writes 8-ch S32_LE on stdout.\n");
            return 0;
        }
    }

    /* Square-root Hann window for perfect-reconstruction 50% overlap-add */
    float win[FFT_N];
    for (int i = 0; i < FFT_N; i++) {
        win[i] = sqrtf(0.5f * (1.0f - cosf(2.0f * PI_F * (float)i / (float)FFT_N)));
    }

    /* Map 257 FFT bins into 16 log-spaced perceptual bands */
    int bin_band[NBINS];
    float f_min = 90.0f, f_max = (float)fs * 0.48f;
    float log_lo = logf(f_min), log_hi = logf(f_max);
    for (int k = 0; k < NBINS; k++) {
        float fk = (float)k * (float)fs / (float)FFT_N;
        if (fk <= f_min) {
            bin_band[k] = 0;
        } else if (fk >= f_max) {
            bin_band[k] = NBANDS - 1;
        } else {
            int b = (int)((logf(fk) - log_lo) / (log_hi - log_lo) * (float)NBANDS);
            if (b < 0) b = 0;
            if (b >= NBANDS) b = NBANDS - 1;
            bin_band[k] = b;
        }
    }

    /* Deterministic pseudo-random all-pass phase angles for diffuse rear ambience */
    float dec_ph_l[NBINS], dec_ph_r[NBINS];
    uint32_t rng = 0x13579BDFu;
    for (int k = 0; k < NBINS; k++) {
        rng = rng * 1664525u + 1013904223u;
        float ph_l = ((float)(rng >> 8) / 16777216.0f - 0.5f) * (PI_F * 0.65f);
        rng = rng * 1664525u + 1013904223u;
        float ph_r = ((float)(rng >> 8) / 16777216.0f - 0.5f) * (PI_F * 0.65f);
        /* Keep low frequencies (<250 Hz) phase-coherent to avoid bass cancellation */
        float fk = (float)k * (float)fs / (float)FFT_N;
        float amt = (fk < 250.0f) ? 0.0f : (fk < 500.0f ? (fk - 250.0f) / 250.0f : 1.0f);
        dec_ph_l[k] = ph_l * amt;
        dec_ph_r[k] = ph_r * amt;
    }

    /* Per-band smoothed covariance state (attack ~16 ms, release ~55 ms) */
    float hop_s = (float)HOP / (float)fs;
    float atk = 1.0f - expf(-hop_s / 0.016f);
    float rel = 1.0f - expf(-hop_s / 0.055f);
    float sm_pl[NBANDS], sm_pr[NBANDS], sm_cre[NBANDS];
    float sm_r[NBANDS], sm_gs[NBANDS], sm_gr[NBANDS], sm_diff[NBANDS];
    for (int b = 0; b < NBANDS; b++) {
        sm_pl[b] = sm_pr[b] = sm_cre[b] = 0.0f;
        sm_r[b] = 0.0f;
        sm_gs[b] = 1.0f;
        sm_gr[b] = 0.0f;
        sm_diff[b] = 0.0f;
    }

    /* Overlap buffers */
    int32_t in_hop[HOP * CHANNELS];
    int32_t out_hop[HOP * CHANNELS];
    int32_t pass_delay[HOP * 4];       /* 1-hop delay for ch 0..3 (FL, FR, C, LFE) */
    memset(pass_delay, 0, sizeof(pass_delay));

    float in_sl[FFT_N], in_sr[FFT_N];
    float ola_sl[FFT_N], ola_sr[FFT_N], ola_rl[FFT_N], ola_rr[FFT_N];
    memset(in_sl, 0, sizeof(in_sl));
    memset(in_sr, 0, sizeof(in_sr));
    memset(ola_sl, 0, sizeof(ola_sl));
    memset(ola_sr, 0, sizeof(ola_sr));
    memset(ola_rl, 0, sizeof(ola_rl));
    memset(ola_rr, 0, sizeof(ola_rr));

    cpx X_sl[FFT_N], X_sr[FFT_N];
    cpx Y_sl[FFT_N], Y_sr[FFT_N], Y_rl[FFT_N], Y_rr[FFT_N];

    const size_t hop_bytes = sizeof(in_hop);
    for (;;) {
        ssize_t got = read_full(STDIN_FILENO, in_hop, hop_bytes);
        if (got <= 0) break;
        if ((size_t)got < hop_bytes) {
            memset(((uint8_t *)in_hop) + got, 0, hop_bytes - (size_t)got);
        }

        /* Shift SL/SR analysis buffers by HOP */
        memmove(in_sl, in_sl + HOP, HOP * sizeof(float));
        memmove(in_sr, in_sr + HOP, HOP * sizeof(float));
        for (int i = 0; i < HOP; i++) {
            in_sl[HOP + i] = (float)in_hop[i * CHANNELS + 4] / FULL_SCALE;
            in_sr[HOP + i] = (float)in_hop[i * CHANNELS + 5] / FULL_SCALE;
        }

        /* Windowed forward FFT of SL and SR */
        for (int i = 0; i < FFT_N; i++) {
            X_sl[i].re = in_sl[i] * win[i];
            X_sl[i].im = 0.0f;
            X_sr[i].re = in_sr[i] * win[i];
            X_sr[i].im = 0.0f;
        }
        fft512(X_sl, 0);
        fft512(X_sr, 0);

        /* Accumulate per-band energies & real cross-spectrum */
        float b_pl[NBANDS], b_pr[NBANDS], b_cre[NBANDS];
        memset(b_pl, 0, sizeof(b_pl));
        memset(b_pr, 0, sizeof(b_pr));
        memset(b_cre, 0, sizeof(b_cre));
        for (int k = 0; k < NBINS; k++) {
            int b = bin_band[k];
            float lr = X_sl[k].re, li = X_sl[k].im;
            float rr = X_sr[k].re, ri = X_sr[k].im;
            b_pl[b] += lr * lr + li * li;
            b_pr[b] += rr * rr + ri * ri;
            b_cre[b] += lr * rr + li * ri;
        }

        /* Update smoothed steering gains per band */
        for (int b = 0; b < NBANDS; b++) {
            float kl = (b_pl[b] > sm_pl[b]) ? atk : rel;
            float kr = (b_pr[b] > sm_pr[b]) ? atk : rel;
            float kc = (fabsf(b_cre[b]) > fabsf(sm_cre[b])) ? atk : rel;
            sm_pl[b] += kl * (b_pl[b] - sm_pl[b]);
            sm_pr[b] += kr * (b_pr[b] - sm_pr[b]);
            sm_cre[b] += kc * (b_cre[b] - sm_cre[b]);

            float psum = sm_pl[b] + sm_pr[b];
            float denom = sqrtf(sm_pl[b] * sm_pr[b]) + EPS;
            float rho_pos = sm_cre[b] > 0.0f ? (sm_cre[b] / denom) : 0.0f;
            if (rho_pos > 1.0f) rho_pos = 1.0f;
            float alpha = fabsf(sm_pl[b] - sm_pr[b]) / (psum + EPS);
            float delta = (1.0f - rho_pos) * (1.0f - alpha);

            /* Rear-center cue (correlated in-phase SL+SR) + diffuse ambience */
            float w_rear = rho_pos * rho_pos * (1.0f - alpha);
            float w_amb = amb_share * delta;
            float r = strength * (w_rear + w_amb);
            if (r > max_rear) r = max_rear;
            if (r < 0.0f) r = 0.0f;

            /* Smooth rear power share r, then derive gs/gr so gs^2 + gr^2 == 1 identically */
            sm_r[b] += 0.30f * (r - sm_r[b]);
            sm_gs[b] = sqrtf(1.0f - sm_r[b]);
            sm_gr[b] = sqrtf(sm_r[b]);
            float diff_frac = (w_rear + w_amb > EPS) ? (w_amb / (w_rear + w_amb)) : 0.0f;
            sm_diff[b] += 0.25f * (diff_frac - sm_diff[b]);
        }

        /* Synthesize 4 surround spectra (with Hermitian symmetry for real IFFT) */
        for (int k = 0; k < NBINS; k++) {
            int b = bin_band[k];
            float gs = sm_gs[b];
            float gr = sm_gr[b];
            float df = sm_diff[b];

            cpx sl = X_sl[k];
            cpx sr = X_sr[k];

            Y_sl[k].re = sl.re * gs;
            Y_sl[k].im = sl.im * gs;
            Y_sr[k].re = sr.re * gs;
            Y_sr[k].im = sr.im * gs;

            /* Unit-magnitude phase rotation: 0 rad for coherent rear-center, full decorrelation for ambience */
            float cl = cosf(df * dec_ph_l[k]), sil = sinf(df * dec_ph_l[k]);
            float cr = cosf(df * dec_ph_r[k]), sir = sinf(df * dec_ph_r[k]);
            Y_rl[k].re = gr * (sl.re * cl - sl.im * sil);
            Y_rl[k].im = gr * (sl.re * sil + sl.im * cl);
            Y_rr[k].re = gr * (sr.re * cr - sr.im * sir);
            Y_rr[k].im = gr * (sr.re * sir + sr.im * cr);

            if (k > 0 && k < FFT_N / 2) {
                int nk = FFT_N - k;
                Y_sl[nk].re = Y_sl[k].re; Y_sl[nk].im = -Y_sl[k].im;
                Y_sr[nk].re = Y_sr[k].re; Y_sr[nk].im = -Y_sr[k].im;
                Y_rl[nk].re = Y_rl[k].re; Y_rl[nk].im = -Y_rl[k].im;
                Y_rr[nk].re = Y_rr[k].re; Y_rr[nk].im = -Y_rr[k].im;
            }
        }

        fft512(Y_sl, 1);
        fft512(Y_sr, 1);
        fft512(Y_rl, 1);
        fft512(Y_rr, 1);

        /* Overlap-add */
        for (int i = 0; i < FFT_N; i++) {
            ola_sl[i] += Y_sl[i].re * win[i];
            ola_sr[i] += Y_sr[i].re * win[i];
            ola_rl[i] += Y_rl[i].re * win[i];
            ola_rr[i] += Y_rr[i].re * win[i];
        }

        /* Pack output hop: ch 0..3 from 1-hop latency-matched delay, ch 4..7 from OLA */
        for (int i = 0; i < HOP; i++) {
            int32_t *o = &out_hop[i * CHANNELS];
            int32_t *d = &pass_delay[i * 4];
            const int32_t *in = &in_hop[i * CHANNELS];
            o[0] = d[0];
            o[1] = d[1];
            o[2] = d[2];
            o[3] = d[3];
            d[0] = in[0];
            d[1] = in[1];
            d[2] = in[2];
            d[3] = in[3];

            o[4] = f32_to_s32(ola_sl[i]);
            o[5] = f32_to_s32(ola_sr[i]);
            o[6] = f32_to_s32(ola_rl[i]);
            o[7] = f32_to_s32(ola_rr[i]);
        }

        /* Advance OLA buffers by HOP */
        memmove(ola_sl, ola_sl + HOP, HOP * sizeof(float));
        memmove(ola_sr, ola_sr + HOP, HOP * sizeof(float));
        memmove(ola_rl, ola_rl + HOP, HOP * sizeof(float));
        memmove(ola_rr, ola_rr + HOP, HOP * sizeof(float));
        memset(ola_sl + HOP, 0, HOP * sizeof(float));
        memset(ola_sr + HOP, 0, HOP * sizeof(float));
        memset(ola_rl + HOP, 0, HOP * sizeof(float));
        memset(ola_rr + HOP, 0, HOP * sizeof(float));

        if (write_full(STDOUT_FILENO, out_hop, hop_bytes) != 0) break;
    }

    return 0;
}
