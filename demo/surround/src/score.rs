//! The soundtrack: an original score, synthesised straight into eight discrete channels.
//!
//! Channel order is SMPTE/WAV, the same as `layouts.py`: FL FR C LFE RL RR SL SR.
//! Moving sounds use `obj_*` below, and the film draws them from the SAME functions, so picture and
//! sound cannot disagree about where something is.
use std::f32::consts::{PI, TAU};

pub const SR: usize = 48000;
pub const DUR: f32 = 96.0;
pub const BEAT: f32 = 0.625; // 96 BPM
pub const BAR: f32 = 2.5;
pub const N: usize = SR * DUR as usize;
pub const NCH: usize = 8;
pub const FL: usize = 0;
pub const FR: usize = 1;
pub const C: usize = 2;
pub const LFE: usize = 3;
pub const RL: usize = 4;
pub const RR: usize = 5;
pub const SL: usize = 6;
pub const SRR: usize = 7;

// Chapter starts, seconds.
pub const T_ROLL: f32 = 7.5;
pub const T_TWO: f32 = 17.5;
pub const T_SWEEP: f32 = 27.5;
pub const T_BACK: f32 = 35.0;
pub const T_OPEN: f32 = 37.5;
pub const T_SEVEN: f32 = 42.5;
pub const T_THREE: f32 = 52.5;
pub const T_MATRIX: f32 = 62.5;
pub const T_RAIN: f32 = 67.5;
pub const T_FULL: f32 = 75.0;
pub const T_HIT: f32 = 90.0;

/// Clockwise from the centre. (channel, degrees)
pub const RING: [(usize, f32); 7] =
    [(C, 0.0), (FR, 30.0), (SRR, 90.0), (RR, 150.0), (RL, 210.0), (SL, 270.0), (FL, 330.0)];
/// The roll call's order: a clean lap of the room, then the sub.
pub const ROLL: [usize; 8] = [FL, C, FR, SRR, RR, RL, SL, LFE];
pub const ROLL_STEP: f32 = 1.25;

pub type Mix = Vec<Vec<f32>>;

/// Constant-power pan between the two speakers either side of `deg`.
pub fn vbap(deg: f32) -> [f32; NCH] {
    let d = deg.rem_euclid(360.0);
    let mut g = [0.0; NCH];
    for i in 0..7 {
        let (c0, a0) = RING[i];
        let (c1, a1) = if i == 6 { (RING[0].0, 360.0) } else { RING[i + 1] };
        if d >= a0 && d <= a1 {
            let u = (d - a0) / (a1 - a0);
            g[c0] = (u * PI * 0.5).cos();
            g[c1] = (u * PI * 0.5).sin();
            break;
        }
    }
    g
}

/// Position of moving sound `k` at `t`: x right, y front, in units of the speaker circle; z height.
pub fn obj_pos(k: usize, t: f32) -> [f32; 3] {
    match k {
        0 => {
            // clockwise from the front, one lap in five seconds
            let a = TAU * (t - T_SEVEN) / 5.0;
            [a.sin(), a.cos(), 0.42 + 0.10 * (a * 1.5).sin()]
        }
        1 => {
            let a = -TAU * (t - T_THREE) / 7.5 + PI;
            [a.sin() * 0.95, a.cos() * 0.95, 0.60 + 0.16 * (a * 2.0).cos()]
        }
        _ => {
            // straight over the listener's head, front to back and round again
            let a = TAU * (t - T_THREE) / 5.0;
            [0.62 * (a * 0.5).sin(), a.cos() * 0.98, 0.34 + 0.40 * a.sin().abs()]
        }
    }
}

/// How present moving sound `k` is, 0..1.
pub fn obj_on(k: usize, t: f32) -> f32 {
    let w = |a: f32, b: f32, fi: f32, fo: f32| smooth((t - a) / fi) * (1.0 - smooth((t - b + fo) / fo));
    match k {
        0 => w(T_SEVEN, T_MATRIX, 0.25, 0.7) + w(T_FULL, T_HIT + 0.2, 0.3, 0.5),
        _ => w(T_THREE, T_MATRIX, 0.4, 0.7) + w(T_FULL, T_HIT + 0.2, 0.3, 0.5),
    }
}

fn pos_gains(p: [f32; 3]) -> [f32; NCH] {
    let r = (p[0] * p[0] + p[1] * p[1]).sqrt();
    let v = vbap(p[0].atan2(p[1]).to_degrees());
    // Near the middle of the room the sound is above you: every speaker carries some of it.
    let s = smooth(r / 0.8);
    let mut g = [0.0; NCH];
    for (c, _) in RING {
        g[c] = (v[c] * v[c] * s + (1.0 - s) / 7.0).sqrt();
    }
    g
}

pub fn smooth(x: f32) -> f32 {
    let x = x.clamp(0.0, 1.0);
    x * x * (3.0 - 2.0 * x)
}
pub fn mtof(m: f32) -> f32 { 440.0 * 2f32.powf((m - 69.0) / 12.0) }

pub struct Rng(u32);
impl Rng {
    pub fn new(s: u32) -> Self { Rng(s.wrapping_mul(2654435761) | 1) }
    pub fn f(&mut self) -> f32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        self.0 as f32 / u32::MAX as f32
    }
    pub fn n(&mut self) -> f32 { self.f() * 2.0 - 1.0 }
}

/// Trapezoidal state-variable filter; returns (low, band, high).
#[derive(Default, Clone, Copy)]
pub struct Svf { a: f32, b: f32 }
impl Svf {
    pub fn run(&mut self, x: f32, fc: f32, q: f32) -> (f32, f32, f32) {
        let g = (PI * (fc / SR as f32).min(0.45)).tan();
        let k = 1.0 / q;
        let a1 = 1.0 / (1.0 + g * (g + k));
        let v3 = x - self.b;
        let v1 = a1 * self.a + a1 * g * v3;
        let v2 = self.b + g * v1;
        self.a = 2.0 * v1 - self.a;
        self.b = 2.0 * v2 - self.b;
        (v2, v1 * k, x - k * v1 - v2)
    }
}

pub fn saw(ph: f32, dt: f32) -> f32 {
    // PolyBLEP: the plain ramp aliases audibly on the pads.
    let mut v = 2.0 * ph - 1.0;
    if ph < dt { let x = ph / dt; v -= x + x - x * x - 1.0 }
    else if ph > 1.0 - dt { let x = (ph - 1.0) / dt; v -= x * x + x + x + 1.0 }
    v
}

struct Studio { dry: Mix, send: Mix, st_send: Mix }

#[derive(Clone, Copy, PartialEq)]
enum Verb { None, Room(f32), Stereo(f32) }

impl Studio {
    fn put(&mut self, i: usize, g: &[f32; NCH], v: f32, verb: Verb) {
        if i >= N { return }
        for c in 0..NCH {
            if g[c] != 0.0 { self.dry[c][i] += g[c] * v }
        }
        match verb {
            Verb::Room(a) => for c in 0..NCH { if c != LFE { self.send[c][i] += g[c] * v * a } },
            Verb::Stereo(a) => for c in 0..2 { self.st_send[c][i] += g[c] * v * a },
            Verb::None => {}
        }
    }

    /// A glassy struck note: two-operator FM with a noise tick, so there is an edge to localise.
    fn pluck(&mut self, t: f32, midi: f32, amp: f32, decay: f32, g: [f32; NCH], verb: Verb, gate: f32) {
        let f = mtof(midi);
        let s0 = (t * SR as f32) as usize;
        let len = ((decay * 6.0).min(gate) * SR as f32) as usize;
        let mut r = Rng::new((t * 1000.0) as u32 + midi as u32 * 77 + 5);
        let mut hp = Svf::default();
        for n in 0..len {
            let u = n as f32 / SR as f32;
            let e = (-u / decay).exp() * (u / 0.0015).min(1.0);
            let m = (TAU * f * 3.01 * u).sin() * 1.9 * (-u / (decay * 0.35)).exp();
            let b = (TAU * f * u + m).sin() + 0.28 * (TAU * f * 2.0 * u + m * 0.5).sin();
            let tick = hp.run(r.n(), 3500.0, 0.8).2 * (-u / 0.006).exp() * 0.5;
            let out = ((gate - u) / 0.05).clamp(0.0, 1.0);
            self.put(s0 + n, &g, (b * e + tick) * amp * out, verb);
        }
    }

    fn kick(&mut self, t: f32, amp: f32, g: [f32; NCH], lfe: f32) {
        let s0 = (t * SR as f32) as usize;
        let mut ph = 0.0f32;
        for n in 0..(SR * 45 / 100) {
            let u = n as f32 / SR as f32;
            ph += (46.0 + 150.0 * (-u / 0.022).exp()) / SR as f32;
            let e = (-u / 0.13).exp() * ((0.45 - u) / 0.05).min(1.0);
            let click = (-u / 0.0025).exp() * (TAU * 2400.0 * u).sin() * 0.25;
            let v = ((TAU * ph).sin() * 1.5).tanh() * e + click;
            self.put(s0 + n, &g, v * amp, Verb::None);
            if lfe > 0.0 && s0 + n < N { self.dry[LFE][s0 + n] += (TAU * ph).sin() * e * lfe }
        }
    }

    fn noise_hit(&mut self, t: f32, amp: f32, fc: f32, q: f32, decay: f32, high: bool, g: [f32; NCH], verb: Verb) {
        let s0 = (t * SR as f32) as usize;
        let mut r = Rng::new((t * 4801.0) as u32 + fc as u32);
        let mut f = Svf::default();
        for n in 0..((decay * 7.0 * SR as f32) as usize) {
            let u = n as f32 / SR as f32;
            let (_, b, h) = f.run(r.n(), fc, q);
            let v = if high { h } else { b * 1.6 };
            self.put(s0 + n, &g, v * amp * (-u / decay).exp() * (u / 0.001).min(1.0), verb);
        }
    }

    /// Bass: a filtered saw an octave above a clean sine. The sine is what the subwoofer gets.
    fn bass(&mut self, t: f32, midi: f32, len: f32, amp: f32, g: [f32; NCH]) {
        let f = mtof(midi);
        let s0 = (t * SR as f32) as usize;
        let (mut p1, mut flt) = (0.0f32, Svf::default());
        for n in 0..((len * SR as f32) as usize) {
            let u = n as f32 / SR as f32;
            let e = (u / 0.006).min(1.0) * ((len - u) / 0.04).clamp(0.0, 1.0) * (0.55 + 0.45 * (-u / 0.25).exp());
            let dt = f * 2.0 / SR as f32;
            p1 = (p1 + dt).fract();
            let gr = flt.run(saw(p1, dt), 260.0 + 1500.0 * (-u / 0.08).exp(), 1.3).0;
            let v = (TAU * f * u).sin() * 0.85 + (gr * 1.4).tanh() * 0.42;
            self.put(s0 + n, &g, v * e * amp, Verb::None);
        }
    }

    /// One pad note: several detuned saws, each at its own place, so width is real and not a trick.
    fn pad(&mut self, t: f32, len: f32, midi: f32, amp: f32, places: &[[f32; NCH]], bright: f32, verb: Verb) {
        let s0 = (t * SR as f32) as usize;
        for (k, g) in places.iter().enumerate() {
            let det = (k as f32 - (places.len() as f32 - 1.0) * 0.5) * 0.055;
            let f = mtof(midi + det);
            let mut ph = (k as f32 * 0.377 + midi * 0.137).fract();
            let mut flt = Svf::default();
            let dt = f / SR as f32;
            for n in 0..((len * SR as f32) as usize) {
                let i = s0 + n;
                let u = n as f32 / SR as f32;
                let e = smooth(u / 0.6) * smooth((len - u) / 0.7);
                ph = (ph + dt).fract();
                let lfo = 1.0 + 0.35 * (TAU * 0.13 * (t + u) + k as f32 * 1.7).sin();
                let v = flt.run(saw(ph, dt), bright * lfo, 0.75).0;
                self.put(i, g, v * e * amp, verb);
            }
        }
    }

    fn boom(&mut self, t: f32, amp_lfe: f32, amp_main: f32, f1: f32) {
        let s0 = (t * SR as f32) as usize;
        let mut ph = 0.0f32;
        for n in 0..(SR * 3) {
            if s0 + n >= N { break }
            let u = n as f32 / SR as f32;
            ph += (f1 + 45.0 * (-u / 0.09).exp()) / SR as f32;
            let v = (TAU * ph).sin() * (-u / 0.75).exp() * (u / 0.004).min(1.0) * smooth((3.0 - u) / 0.4);
            self.dry[LFE][s0 + n] += v * amp_lfe;
            for c in [FL, FR] { self.dry[c][s0 + n] += v * amp_main }
        }
    }
}

/// A 16-line feedback delay network. Each output reads the lines with its own sign pattern, so the
/// tail is a different signal in every speaker and never collapses to a phantom between two of them.
fn reverb(send: &Mix, outs: &[usize], rt: f32, damp: f32) -> Mix {
    let lens: [usize; 16] = [1553, 1693, 1871, 2027, 2203, 2377, 2551, 2749, 2953, 3163, 3389, 3607, 3847, 4093, 4363, 4649];
    let mut d: Vec<Vec<f32>> = lens.iter().map(|&l| vec![0.0; l]).collect();
    let mut lp = [0.0f32; 16];
    let fb: Vec<f32> = lens.iter().map(|&l| 10f32.powf(-3.0 * l as f32 / SR as f32 / rt)).collect();
    let had = |a: usize, b: usize| if (a & b).count_ones() % 2 == 0 { 1.0f32 } else { -1.0 };
    let mut out: Mix = vec![vec![0.0; N]; NCH];
    let mut hp = vec![0.0f32; NCH];
    for i in 0..N {
        let mut v = [0.0f32; 16];
        for k in 0..16 {
            let x = d[k][i % lens[k]];
            lp[k] += (x - lp[k]) * damp;
            v[k] = lp[k] * fb[k];
        }
        for (oi, &c) in outs.iter().enumerate() {
            let mut s = 0.0;
            for k in 0..16 { s += v[k] * had(k, oi * 2 + 1) }
            hp[c] += (s - hp[c]) * 0.020; // keep the tail out of the bass
            out[c][i] = (s - hp[c]) * 0.35;
        }
        // Fast Walsh-Hadamard: an orthogonal, lossless mix of the lines
        let mut h = 1;
        while h < 16 {
            for a in (0..16).step_by(h * 2) {
                for b in a..a + h {
                    let (x, y) = (v[b], v[b + h]);
                    v[b] = x + y;
                    v[b + h] = x - y;
                }
            }
            h *= 2;
        }
        for k in 0..16 {
            let mut x = v[k] * 0.25;
            for (oi, &c) in outs.iter().enumerate() { x += send[c][i] * had(k, oi * 2 + 1) * 0.30 }
            d[k][i % lens[k]] = x;
        }
    }
    out
}

const CHORDS: [[f32; 5]; 4] = [
    [50.0, 57.0, 60.0, 64.0, 65.0], // Dm9
    [46.0, 53.0, 57.0, 60.0, 62.0], // Bbmaj9
    [41.0, 57.0, 60.0, 64.0, 67.0], // Fmaj9
    [48.0, 55.0, 62.0, 64.0, 69.0], // C6/9
];
const ROOTS: [f32; 4] = [26.0, 34.0, 29.0, 24.0];

fn solo(c: usize) -> [f32; NCH] { let mut g = [0.0; NCH]; g[c] = 1.0; g }
fn both(a: f32) -> [f32; NCH] { let mut g = [0.0; NCH]; g[FL] = a; g[FR] = a; g }
fn stereo(p: f32) -> [f32; NCH] {
    let mut g = [0.0; NCH];
    let u = (p + 1.0) * 0.25 * PI;
    g[FL] = u.cos();
    g[FR] = u.sin();
    g
}

/// Frequency of the falling bass tone, Hz, or None outside it. The crossover graphic follows this.
pub fn sweep_hz(t: f32) -> Option<f32> {
    let u = (t - T_SWEEP - 0.3) / 6.7;
    if !(0.0..=1.0).contains(&u) { return None }
    Some(320.0 * (32.0f32 / 320.0).powf(u))
}

pub struct Routing { pub two: Vec<Vec<(usize, f32)>>, pub seven: Vec<Vec<(usize, f32)>>, pub matrix: Vec<Vec<(usize, f32)>>, pub xo: f32 }

pub fn routing() -> Routing {
    let j: serde_json::Value = serde_json::from_str(include_str!("../routing.json")).unwrap();
    let names = ["FL", "FR", "C", "LFE", "RL", "RR", "SL", "SR"];
    let get = |k: &str| names.iter().map(|n| {
        j[k][n]["sends"].as_array().unwrap().iter().map(|s| {
            let g = 10f32.powf(s[1].as_f64().unwrap() as f32 / 20.0);
            (s[0].as_u64().unwrap() as usize, if s[2].as_bool().unwrap() { -g } else { g })
        }).collect()
    }).collect();
    for (c, a) in RING {
        let want = j["angles"][names[c]].as_f64().unwrap() as f32;
        assert!((want.rem_euclid(360.0) - a).abs() < 0.1, "speaker angle drifted from the project");
    }
    Routing { two: get("two"), seven: get("seven"), matrix: get("matrix"), xo: j["seven"]["FL"]["hp"].as_f64().unwrap() as f32 }
}

pub fn compose() -> Mix {
    let z = || vec![vec![0.0f32; N]; NCH];
    let mut s = Studio { dry: z(), send: z(), st_send: z() };
    let ring_at = |i: i32| solo(RING[i.rem_euclid(7) as usize].0);
    let ring_all: Vec<[f32; NCH]> = RING.iter().map(|r| solo(r.0)).collect();
    let mut r = Rng::new(99);

    // ---- opening: a low swell and scattered glass, far away
    let wide = [stereo(-0.9), stereo(-0.3), stereo(0.3), stereo(0.9), solo(SL), solo(SRR), solo(RL), solo(RR)];
    for &m in &[38.0, 45.0, 57.0, 64.0] { s.pad(0.2, 7.2, m, 0.045, &wide, 520.0, Verb::Room(0.35)) }
    for k in 0..22 {
        let t = 0.8 + k as f32 * 0.29 + r.f() * 0.12;
        let m = [74.0, 76.0, 81.0, 84.0, 88.0, 91.0][(r.f() * 5.99) as usize];
        s.pluck(t, m, 0.045 + 0.03 * k as f32 / 22.0, 0.22, vbap(r.f() * 360.0), Verb::Room(0.9), (T_ROLL - 0.05 - t).min(1.6));
    }

    // ---- roll call: each channel alone, dry, gated so nothing overlaps the next speaker
    for (k, &c) in ROLL.iter().enumerate() {
        let t0 = T_ROLL + k as f32 * ROLL_STEP;
        if c == LFE {
            for (j, dt) in [0.0f32, 0.47].iter().enumerate() {
                let s0 = ((t0 + dt) * SR as f32) as usize;
                let len = if j == 0 { 0.42 } else { 0.72 };
                for n in 0..((len * SR as f32) as usize) {
                    let u = n as f32 / SR as f32;
                    let e = smooth(u / 0.02) * smooth((len - u) / 0.18);
                    s.dry[LFE][s0 + n] += (TAU * 41.2 * u).sin() * e * 0.20;
                }
            }
            continue;
        }
        let ch = [[62.0, 65.0, 69.0, 76.0], [58.0, 65.0, 69.0, 74.0], [60.0, 65.0, 69.0, 77.0], [60.0, 64.0, 67.0, 74.0]][k % 4];
        for (j, m) in ch.iter().enumerate() {
            let dt = j as f32 * BEAT / 4.0;
            s.pluck(t0 + dt, *m, 0.30, 0.20, solo(c), Verb::None, 1.20 - dt);
        }
    }

    // ---- the groove, in two arrangements: strict stereo, then the whole ring
    let groove = |s: &mut Studio, b0: f32, bars: usize, surround: bool, lite: bool, arp: bool| {
        for b in 0..bars {
            let t = b0 + b as f32 * BAR;
            let ci = b % 4;
            let st = BEAT / 4.0;
            let front = if surround { let mut g = both(0.62); g[C] = 0.45; g } else { both(0.72) };
            for (k, a) in [(0, 1.0), (6, 0.55), (10, 0.9)] {
                if lite && k != 0 { continue }
                s.kick(t + k as f32 * st, 0.50 * a, front, if surround { 0.10 * a } else { 0.0 });
            }
            if !lite {
                let sn = if surround { let mut g = both(0.5); g[SL] = 0.22; g[SRR] = 0.22; g } else { both(0.62) };
                s.noise_hit(t + 8.0 * st, 0.34, 1750.0, 0.9, 0.055, false, sn, if surround { Verb::Room(0.9) } else { Verb::Stereo(0.8) });
            }
            for k in 0..16i32 {
                if lite && k % 4 != 2 { continue }
                let a = if k % 4 == 2 { 0.13 } else if k % 2 == 0 { 0.07 } else { 0.045 };
                let g = if surround { ring_at(b as i32 * 16 + k * 3) } else { stereo(if k % 2 == 0 { -0.55 } else { 0.55 }) };
                s.noise_hit(t + k as f32 * st, a, 8200.0, 0.8, if k % 8 == 6 { 0.06 } else { 0.018 }, true, g, Verb::None);
            }
            let br = ROOTS[ci];
            for (k, len, oct) in [(0, 0.42, 0.0), (3, 0.25, 0.0), (6, 0.42, 0.0), (10, 0.30, 12.0), (13, 0.42, 0.0)] {
                if lite && k > 3 { continue }
                s.bass(t + k as f32 * st, br + oct, len, 0.40, front);
            }
            let places: Vec<[f32; NCH]> = if surround { ring_all.clone() } else { vec![stereo(-1.0), stereo(-0.4), stereo(0.4), stereo(1.0)] };
            for m in CHORDS[ci] {
                s.pad(t - if b == 0 { 0.0 } else { 0.15 }, BAR + 0.4, m, if surround { 0.030 } else { 0.040 }, &places, 950.0, if surround { Verb::Room(0.25) } else { Verb::Stereo(0.25) });
            }
            if arp {
                let order = [1, 3, 2, 4, 3, 1, 4, 2];
                for k in 0..16usize {
                    let m = CHORDS[ci][order[k % 8]] + if k % 8 > 4 { 24.0 } else { 12.0 };
                    let g = if surround { ring_at((b * 16 + k) as i32) } else { stereo(if k % 2 == 0 { -0.95 } else { 0.95 }) };
                    s.pluck(t + k as f32 * st, m, 0.105, 0.13, g, if surround { Verb::Room(0.45) } else { Verb::Stereo(0.45) }, 1.0);
                }
            }
        }
    };

    groove(&mut s, T_TWO, 4, false, false, true);

    // ---- the crossover: one bass tone falling through 80 Hz. FL and FR only.
    {
        let mut ph = 0.0f32;
        let i0 = ((T_SWEEP + 0.3) * SR as f32) as usize;
        for i in i0..i0 + (6.7 * SR as f32) as usize {
            let t = i as f32 / SR as f32;
            let f = sweep_hz(t).unwrap_or(32.0);
            ph = (ph + f / SR as f32).fract();
            let u = t - T_SWEEP - 0.3;
            let e = smooth(u / 0.15) * smooth((6.7 - u) / 0.35) * (0.24 + 0.14 * smooth((320.0 - f) / 260.0));
            let v = (TAU * ph).sin() * e;
            s.dry[FL][i] += v;
            s.dry[FR][i] += v;
        }
    }
    groove(&mut s, T_BACK, 1, false, false, true);

    // ---- opening up: a rise that starts in front and pours to the back
    {
        let dur = T_SEVEN - T_OPEN;
        for v in 0..7usize {
            let (c, a) = RING[v];
            let back = (1.0 - a.to_radians().cos()) * 0.5; // 0 front .. 1 back
            let mut rn = Rng::new(700 + v as u32);
            let mut f = Svf::default();
            let mut ph = [0.0f32; 3];
            let i0 = (T_OPEN * SR as f32) as usize;
            for n in 0..(dur * SR as f32) as usize {
                let u = n as f32 / SR as f32 / dur;
                let open = smooth((u - back * 0.55) / 0.30);
                let e = open * (0.25 + 0.75 * u * u) * smooth((1.0 - u) / 0.02);
                let nz = f.run(rn.n(), 300.0 * (24.0f32).powf(u), 2.2).1;
                let mut tone = 0.0;
                for (j, m) in [50.0f32, 57.0, 62.0].iter().enumerate() {
                    let fr = mtof(m + 12.0 * u + (v as f32 - 3.0) * 0.07);
                    ph[j] = (ph[j] + fr / SR as f32).fract();
                    tone += saw(ph[j], fr / SR as f32);
                }
                let trem = 0.65 + 0.35 * (TAU * (3.0 + 9.0 * u) * u * dur * 0.5 + v as f32 * TAU / 7.0).sin();
                let x = (nz * 0.60 + tone * 0.060) * e * trem;
                s.dry[c][i0 + n] += x;
                s.send[c][i0 + n] += x * 0.2;
            }
        }
    }
    s.boom(T_SEVEN, 0.26, 0.22, 34.0);
    for (c, _) in RING { s.noise_hit(T_SEVEN, 0.22, 3000.0, 0.5, 0.35, true, solo(c), Verb::Room(0.5)) }

    groove(&mut s, T_SEVEN, 4, true, true, false);
    groove(&mut s, T_THREE, 4, true, false, true);

    // ---- the travelling sounds. Bright and grainy on purpose: that is what an ear can place.
    for k in 0..3usize {
        let i0 = ((if k == 0 { T_SEVEN } else { T_THREE }) * SR as f32) as usize;
        let i1 = ((T_HIT + 0.4) * SR as f32) as usize;
        let mut rn = Rng::new(41 + k as u32);
        let (mut f1, mut f2) = (Svf::default(), Svf::default());
        let mut ph = [0.0f32; 4];
        let mut g0 = [0.0; NCH];
        let mut g1 = pos_gains(obj_pos(k, i0 as f32 / SR as f32));
        let mut grain = 0.0f32;
        let mut gf = 2000.0;
        let mut gp = 0.0f32;
        for i in i0..i1 {
            let t = i as f32 / SR as f32;
            let on = obj_on(k, t);
            let n = i - i0;
            if n % 64 == 0 {
                g0 = g1;
                g1 = pos_gains(obj_pos(k, t + 64.0 / SR as f32));
            }
            if on <= 0.0 { continue }
            let u = (n % 64) as f32 / 64.0;
            let chord = CHORDS[((t - T_SEVEN) / BAR).floor().rem_euclid(4.0) as usize];
            let v = match k {
                0 => {
                    // a swarm of small bells, 32nd notes, in the chord
                    let step = (SR as f32 * BEAT / 8.0) as usize;
                    if n % step == 0 {
                        grain = 1.0;
                        gf = mtof(chord[1 + (rn.f() * 3.99) as usize] + 36.0);
                    }
                    grain *= 0.99935;
                    gp = (gp + gf / SR as f32).fract();
                    let air = f1.run(rn.n(), 5200.0, 1.4).1;
                    (TAU * gp + 1.2 * grain * (TAU * gp * 2.0).sin()).sin() * grain * 0.26 + air * (0.08 + 0.20 * grain)
                }
                1 => {
                    // a warm reed
                    let mut x = 0.0;
                    for j in 0..3 {
                        let fr = mtof(chord[2] + 12.0 + [0.0, 0.08, 7.0][j]);
                        ph[j] = (ph[j] + fr / SR as f32).fract();
                        x += saw(ph[j], fr / SR as f32);
                    }
                    let tr = 0.6 + 0.4 * (TAU * t / (BEAT / 4.0)).sin();
                    f1.run(x, 1700.0 + 900.0 * (TAU * 0.4 * t).sin(), 1.6).0 * 0.10 * tr
                }
                _ => {
                    // wind: the pitch of the band tracks how close it is
                    let p = obj_pos(2, t);
                    let near = 1.0 - (p[0] * p[0] + p[1] * p[1]).sqrt().min(1.0);
                    let w = f2.run(rn.n(), 700.0 + 2600.0 * near, 3.0).1;
                    w * (0.16 + 0.22 * near)
                }
            } * on;
            for c in 0..NCH {
                let g = g0[c] + (g1[c] - g0[c]) * u;
                s.dry[c][i] += g * v;
                if c != LFE { s.send[c][i] += g * v * 0.12 }
            }
        }
    }

    // ---- finale: everything, and a tune in the centre
    groove(&mut s, T_FULL, 6, true, false, true);
    s.boom(T_FULL, 0.28, 0.22, 34.0);
    let tune = [(0.0, 69.0), (1.5, 72.0), (2.5, 74.0), (4.0, 77.0), (6.0, 76.0), (7.0, 74.0), (8.0, 72.0), (10.0, 69.0), (11.0, 67.0), (12.0, 64.0), (14.0, 67.0),
                (16.0, 69.0), (17.5, 72.0), (18.5, 74.0), (20.0, 81.0), (22.0, 79.0), (23.0, 77.0)];
    for (b, m) in tune {
        let mut g = solo(C);
        g[FL] = 0.35;
        g[FR] = 0.35;
        s.pluck(T_FULL + b * BEAT, m, 0.26, 0.55, g, Verb::Room(0.7), 3.0);
        s.pluck(T_FULL + b * BEAT, m + 12.0, 0.08, 0.4, g, Verb::Room(0.7), 3.0);
    }
    s.boom(T_HIT, 0.32, 0.26, 36.7);
    for (i, (c, _)) in RING.iter().enumerate() {
        s.noise_hit(T_HIT, 0.24, 2600.0, 0.5, 0.45, true, solo(*c), Verb::Room(0.7));
        s.pluck(T_HIT, [50.0, 57.0, 62.0, 64.0, 65.0, 69.0, 74.0][i] + 12.0, 0.24, 1.0, solo(*c), Verb::Room(0.8), 4.5);
    }
    for m in [38.0, 50.0, 57.0, 64.0, 65.0] { s.pad(T_HIT - 0.1, 5.2, m, 0.038, &ring_all, 700.0, Verb::Room(0.4)) }

    // ---- reverbs. The stereo chapter has its own: its tail must not leak into other speakers.
    let room = reverb(&s.send, &[C, FR, SRR, RR, RL, SL, FL], 1.9, 0.55);
    let st = reverb(&s.st_send, &[FL, FR], 1.4, 0.5);
    let mut mix = s.dry;
    for i in 0..N {
        let t = i as f32 / SR as f32;
        // Exact silence where a chapter depends on it: the roll call, 2.1, and the matrix comparison.
        let gate = (1.0 - smooth((t - T_ROLL + 0.5) / 0.45)) + smooth((t - T_OPEN) / 0.2) * (1.0 - smooth((t - T_MATRIX) / 0.5)) + smooth((t - T_FULL) / 0.05);
        for c in 0..NCH {
            mix[c][i] += room[c][i] * gate + st[c][i];
        }
        let two = t >= T_ROLL && t < T_OPEN;
        if two && t >= T_TWO { for c in 2..NCH { mix[c][i] = 0.0 } }
        // the front pads before the roll call end with the opening
        if t < T_ROLL { let k = smooth((T_ROLL - t) / 0.4); for c in 0..NCH { mix[c][i] *= k } }
        if t >= T_MATRIX { // the sevens' ring tail is gone before the comparison starts
            let k = if t < T_FULL { 1.0 - smooth((t - T_MATRIX) / 0.5) } else { 1.0 };
            for c in 0..NCH { mix[c][i] *= k }
        }
    }

    // ---- the matrix: a 5.1 programme, turned into 7.1 by the project's own sends
    {
        let mut src: Mix = vec![vec![0.0; N]; 6];
        let mut q = Studio { dry: vec![vec![0.0; N]; NCH], send: vec![vec![0.0; N]; NCH], st_send: vec![vec![0.0; N]; NCH] };
        // One tune, identical in Ls and Rs.
        let mut lr = [0.0; NCH];
        lr[RL] = 0.8;
        lr[RR] = 0.8;
        for (k, m) in [74.0, 77.0, 81.0, 76.0, 84.0, 81.0, 77.0, 72.0, 74.0, 81.0, 86.0, 84.0, 81.0, 77.0].iter().enumerate() {
            s_pluck(&mut q, T_MATRIX + 0.625 + k as f32 * BEAT * 0.5, *m, 0.26, lr);
        }
        // Rain: independent drops in each.
        for c in [RL, RR] {
            let mut rn = Rng::new(3000 + c as u32);
            let mut t = T_RAIN;
            while t < T_FULL - 0.35 {
                let dens = 14.0 + 46.0 * smooth((t - T_RAIN) / 4.0);
                t += -(1.0 - rn.f()).max(1e-4).ln() / dens;
                let (f, a, d) = (1400.0 + 5200.0 * rn.f() * rn.f(), 0.05 + 0.17 * rn.f() * rn.f(), 0.008 + 0.03 * rn.f());
                let s0 = (t * SR as f32) as usize;
                for n in 0..((d * 7.0 * SR as f32) as usize) {
                    if s0 + n >= N { break }
                    let u = n as f32 / SR as f32;
                    q.dry[c][s0 + n] += (TAU * f * (1.0 + 0.5 * (-u / 0.004).exp()) * u).sin() * (-u / d).exp() * a * (u / 0.0008).min(1.0);
                }
            }
            let mut fl = Svf::default();
            for i in (T_RAIN * SR as f32) as usize..(T_FULL * SR as f32) as usize {
                let t = i as f32 / SR as f32;
                let e = smooth((t - T_RAIN) / 1.5) * smooth((T_FULL - 0.02 - t) / 0.12) * (0.5 + 0.8 * smooth((t - 72.5) / 2.5));
                q.dry[c][i] += fl.run(rn.n(), 2600.0 + 2500.0 * smooth((t - 72.5) / 2.5), 0.7).1 * 0.055 * e;
            }
        }
        // A quiet bed in front, so the fronts are not dead air.
        for (b, ci) in [(0.0, 0usize), (1.0, 1), (2.0, 2), (3.0, 3), (4.0, 3)] {
            for m in &CHORDS[ci][1..] {
                q.pad(T_MATRIX + b * BAR + 0.1, BAR + 0.3, *m, 0.028, &[stereo(-0.9), stereo(0.0), stereo(0.9)], 700.0, Verb::None);
            }
        }
        for c in 0..6 { std::mem::swap(&mut src[c], &mut q.dry[c]) }
        let m = routing().matrix;
        for i in (T_MATRIX * SR as f32) as usize..(T_FULL * SR as f32) as usize {
            let fade = smooth((T_FULL - i as f32 / SR as f32) / 0.03);
            for c in 0..NCH {
                if c == LFE { continue }
                for &(from, g) in &m[c] { mix[c][i] += src[from][i] * g * fade }
            }
        }
    }

    // ---- master: linked look-ahead limiter, so no channel moves relative to another
    for i in 0..N {
        let k = smooth((DUR - i as f32 / SR as f32) / 1.6);
        for c in 0..NCH { mix[c][i] *= k * 0.82 }
    }
    let ceil = 10f32.powf(-1.5 / 20.0);
    let look = 240;
    let want: Vec<f32> = (0..N).map(|i| {
        let p = (0..NCH).map(|c| mix[c][i].abs()).fold(0.0, f32::max);
        if p > ceil { ceil / p } else { 1.0 }
    }).collect();
    let mut dq = std::collections::VecDeque::new();
    let mut env = 1.0f32;
    let mut box_: std::collections::VecDeque<f32> = std::iter::repeat(1.0).take(look).collect();
    let mut sum = look as f64;
    let mut gmin = 1.0f32;
    for i in 0..N {
        // minimum over the next `look` samples, then a box average of the same length
        let j = i + look;
        let from = if i == 0 { 0 } else { j };
        for q in from..=j {
            let w = if q < N { want[q] } else { 1.0 };
            while dq.back().map_or(false, |&(_, v)| v >= w) { dq.pop_back(); }
            dq.push_back((q, w));
        }
        while dq.front().unwrap().0 < i { dq.pop_front(); }
        let m = dq.front().unwrap().1;
        env = m.min(env + (1.0 - env) * 0.00012);
        sum += env as f64 - box_.pop_front().unwrap() as f64;
        box_.push_back(env);
        let g = (sum / look as f64) as f32;
        gmin = gmin.min(g);
        for c in 0..NCH { mix[c][i] = (mix[c][i] * g).clamp(-ceil, ceil) }
    }
    eprintln!("limiter: deepest gain reduction {:.1} dB", 20.0 * gmin.log10());
    mix
}

fn s_pluck(q: &mut Studio, t: f32, m: f32, a: f32, g: [f32; NCH]) { q.pluck(t, m, a, 0.22, g, Verb::None, 0.9) }

pub fn write_wav(path: &str, mix: &Mix) {
    // WAVE_FORMAT_EXTENSIBLE, 24-bit, mask 0x63F = FL FR FC LFE BL BR SL SR
    let ch = mix.len() as u32;
    let data = (N as u32) * ch * 3;
    let mut b: Vec<u8> = Vec::with_capacity(data as usize + 68);
    b.extend(b"RIFF");
    b.extend((60 + data).to_le_bytes());
    b.extend(b"WAVEfmt ");
    b.extend(40u32.to_le_bytes());
    b.extend(0xFFFEu16.to_le_bytes());
    b.extend((ch as u16).to_le_bytes());
    b.extend((SR as u32).to_le_bytes());
    b.extend((SR as u32 * ch * 3).to_le_bytes());
    b.extend((ch as u16 * 3).to_le_bytes());
    b.extend(24u16.to_le_bytes());
    b.extend(22u16.to_le_bytes());
    b.extend(24u16.to_le_bytes());
    b.extend(0x63Fu32.to_le_bytes());
    b.extend([1, 0, 0, 0, 0, 0, 0x10, 0, 0x80, 0, 0, 0xAA, 0, 0x38, 0x9B, 0x71]);
    b.extend(b"data");
    b.extend(data.to_le_bytes());
    let mut r = Rng::new(5);
    for i in 0..N {
        for c in 0..ch as usize {
            let x = mix[c][i];
            // dither only where there is signal: a silent channel stays digitally silent
            let d = if x == 0.0 { 0.0 } else { (r.n() + r.n()) * 0.5 };
            let v = (x * 8388607.0 + d).round().clamp(-8388608.0, 8388607.0) as i32;
            b.extend(&v.to_le_bytes()[..3]);
        }
    }
    std::fs::write(path, b).unwrap();
}
