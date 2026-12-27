//! What the picture is drawn from: the finished soundtrack, routed the way the appliance routes it.
use crate::score::*;
use rayon::prelude::*;
use rustfft::{num_complex::Complex, FftPlanner};

pub const FPS: usize = 60;
pub const FRAMES: usize = DUR as usize * FPS;
pub const BANDS: usize = 24;
pub const GRID: usize = 200;
pub const ENV_HZ: usize = 240;
pub const ENV_N: usize = DUR as usize * ENV_HZ;

pub struct Analysis {
    pub out: Mix,                       // what each speaker plays, after bass management
    pub rms: Vec<[f32; NCH]>,           // dBFS per frame, per speaker
    pub peak: Vec<[f32; NCH]>,
    pub haze: Vec<[[f32; BANDS]; NCH]>, // dBFS band power of the PROGRAMME, instant rise, 0.25 s fall
    pub tower: Vec<[[f32; BANDS]; NCH]>,// the same for the speaker outputs
    pub spec: Vec<[f32; GRID]>,         // front pair spectrum, dB, 20 Hz - 20 kHz
    pub env: Vec<f32>,                  // [ch][band][n] fast envelopes for the wave field
    pub stage: Vec<Stage>,
}

#[derive(Clone, Copy, Default)]
pub struct Stage { pub x: f32, pub y: f32, pub focus: f32, pub pk: [f32; NCH] }

/// LR4: two cascaded Butterworth biquads.
fn lr4(x: &mut [f32], fc: f32, high: bool) {
    let w = std::f64::consts::TAU * fc as f64 / SR as f64;
    let (s, c) = w.sin_cos();
    let al = s / (2.0 * std::f64::consts::FRAC_1_SQRT_2);
    let a0 = 1.0 + al;
    let (b0, b1) = if high { ((1.0 + c) / 2.0 / a0, -(1.0 + c) / a0) } else { ((1.0 - c) / 2.0 / a0, (1.0 - c) / a0) };
    let (a1, a2) = (-2.0 * c / a0, (1.0 - al) / a0);
    for _ in 0..2 {
        let (mut z1, mut z2) = (0.0f64, 0.0f64);
        for v in x.iter_mut() {
            let i = *v as f64;
            let o = b0 * i + z1;
            z1 = b1 * i - a1 * o + z2;
            z2 = b0 * i - a2 * o;
            *v = o as f32;
        }
    }
}

pub fn route(prog: &Mix) -> Mix {
    let r = routing();
    let mut out: Mix = (0..NCH).into_par_iter().map(|c| {
        (0..N).map(|i| {
            let t = i as f32 / SR as f32;
            // the appliance narrows to 2.1 while only the front pair carries anything
            let m = if (T_TWO..T_OPEN).contains(&t) { &r.two } else { &r.seven };
            m[c].iter().map(|&(from, g)| prog[from][i] * g).sum()
        }).collect()
    }).collect();
    out.par_iter_mut().enumerate().for_each(|(c, x)| lr4(x, r.xo, c != LFE));
    out
}

fn db(p: f32) -> f32 { 10.0 * (p + 1e-12).log10() }

pub fn analyse(prog: &Mix) -> Analysis {
    let out = route(prog);
    const NF: usize = 4096;
    let fft = FftPlanner::<f32>::new().plan_fft_forward(NF);
    let win: Vec<f32> = (0..NF).map(|i| 0.5 - 0.5 * (std::f32::consts::TAU * i as f32 / NF as f32).cos()).collect();
    let w2: f32 = win.iter().map(|w| w * w).sum();
    let power = |sig: &dyn Fn(usize) -> f32, frame: usize| -> Vec<f32> {
        let mid = frame * SR / FPS;
        let mut b: Vec<Complex<f32>> = (0..NF).map(|k| {
            let i = mid as isize + k as isize - NF as isize / 2;
            Complex::new(if i >= 0 && (i as usize) < N { sig(i as usize) * win[k] } else { 0.0 }, 0.0)
        }).collect();
        fft.process(&mut b);
        (0..NF / 2).map(|k| 2.0 * b[k].norm_sqr() / (NF as f32 * w2)).collect()
    };
    let bin = SR as f32 / NF as f32;
    // power between two frequencies, with fractional bins: the lowest bands are narrower than one
    let between = |p: &[f32], lo: f32, hi: f32| -> f32 {
        let (a, b) = (lo / bin + 0.5, hi / bin + 0.5);
        let mut s = 0.0;
        for k in a as usize..=(b as usize).min(p.len() - 1) {
            s += p[k] * ((b.min(k as f32 + 1.0) - a.max(k as f32)).max(0.0));
        }
        s
    };
    let bands = |x: &Vec<f32>, f: usize| -> [f32; BANDS] {
        let i0 = f * SR / FPS;
        if x[i0.saturating_sub(NF / 2)..(i0 + NF / 2).min(N)].iter().all(|v| v.abs() < 1e-7) { return [-120.0; BANDS] }
        let p = power(&|i| x[i], f);
        std::array::from_fn(|b| {
            let e = |k: usize| 20.0 * 1000f32.powf(k as f32 / BANDS as f32);
            db(between(&p, e(b), e(b + 1)))
        })
    };
    let raw = |m: &Mix| -> Vec<[[f32; BANDS]; NCH]> {
        let mut v: Vec<[[f32; BANDS]; NCH]> = (0..FRAMES).into_par_iter().map(|f| std::array::from_fn(|c| bands(&m[c], f))).collect();
        let fall = 1.0 - (-1.0 / FPS as f32 / 0.25).exp();
        for f in 1..FRAMES {
            for c in 0..NCH { for b in 0..BANDS {
                let prev = v[f - 1][c][b];
                if v[f][c][b] < prev { v[f][c][b] = prev + (v[f][c][b] - prev) * fall }
            } }
        }
        v
    };
    let haze = raw(prog);
    let tower = raw(&out);
    let spec: Vec<[f32; GRID]> = {
        let raw: Vec<[f32; GRID]> = (0..FRAMES).into_par_iter().map(|f| {
            let p = power(&|i| prog[0][i] * 0.707 + prog[1][i] * 0.707, f);
            std::array::from_fn(|g| {
                let fc = 20.0 * 1000f32.powf(g as f32 / (GRID - 1) as f32);
                db(between(&p, fc * 0.966, fc * 1.035))
            })
        }).collect();
        let mut s = raw.clone();
        for f in 1..FRAMES { for g in 0..GRID { s[f][g] = raw[f][g].max(s[f - 1][g] - 1.1) } }
        s
    };
    let win_r = SR / 30;
    let lv: Vec<([f32; NCH], [f32; NCH])> = (0..FRAMES).into_par_iter().map(|f| {
        let m = f * SR / FPS;
        let (a, b) = (m.saturating_sub(win_r), (m + win_r / 2).min(N));
        let r = std::array::from_fn(|c| db(out[c][a..b].iter().map(|v| v * v).sum::<f32>() / (b - a) as f32));
        let p = std::array::from_fn(|c| 2.0 * db(out[c][a..b].iter().fold(0.0f32, |q, v| q.max(v.abs()))));
        (r, p)
    }).collect();
    let rms: Vec<_> = lv.iter().map(|x| x.0).collect();
    let peak: Vec<_> = lv.iter().map(|x| x.1).collect();

    // STAGE's image dot: antinode-display.c stage_update, same constants (tau 0.3 s, BS.1770 weights)
    let mut stage = Vec::with_capacity(FRAMES);
    let dt = 1.0 / FPS as f32;
    let (mut en, mut pk, mut x, mut y, mut vx, mut vy) = ([0.0f32; NCH], [-120.0f32; NCH], 0.0f32, 0.0f32, 0.0f32, 0.0f32);
    for f in 0..FRAMES {
        let k = 1.0 - (-dt / 0.3f32).exp();
        let (mut ex, mut ey, mut es) = (0.0, 0.0, 0.0);
        for (c, a) in RING {
            let wt = if a > 60.0 && a < 300.0 { 1.41 } else { 1.0 };
            en[c] += (wt * 10f32.powf(rms[f][c] / 10.0) - en[c]) * k;
            ex += en[c] * a.to_radians().sin();
            ey += en[c] * a.to_radians().cos();
            es += en[c];
        }
        for c in 0..NCH { pk[c] = peak[f][c].max(pk[c] - 20.0 * dt) }
        let (tx, ty) = if es > 1e-9 { (ex / es, ey / es) } else { (0.0, 0.0) };
        let w = 2.2 / 0.3;
        vx += (w * w * (tx - x) - 2.0 * w * vx) * dt;
        vy += (w * w * (ty - y) - 2.0 * w * vy) * dt;
        x += vx * dt;
        y += vy * dt;
        stage.push(Stage { x, y, focus: (tx * tx + ty * ty).sqrt(), pk });
    }

    // envelopes for the wave field: low / mid / high, per speaker
    let env: Vec<Vec<f32>> = (0..NCH * 3).into_par_iter().map(|j| {
        let (c, b) = (j / 3, j % 3);
        let lp = |f: f32| 1.0 - (-std::f32::consts::TAU * f / SR as f32).exp();
        let (k1, k2) = (lp(160.0), lp(2500.0));
        let (mut a, mut d, mut e) = (0.0f32, 0.0f32, 0.0f32);
        let rel = (-1.0 / (SR as f32 * [0.10, 0.07, 0.05][b])).exp();
        let hop = SR / ENV_HZ;
        let mut v = Vec::with_capacity(ENV_N);
        for i in 0..N {
            let s = out[c][i];
            a += (s - a) * k1;
            d += (s - d) * k2;
            let q = match b { 0 => a, 1 => d - a, _ => s - d }.abs();
            e = q.max(e * rel);
            if i % hop == hop - 1 { v.push((e * [1.6, 2.0, 3.0][b]).powf(0.65).min(1.4)) }
        }
        v
    }).collect();
    Analysis { rms, peak, haze, tower, spec, env: env.concat(), stage, out }
}
