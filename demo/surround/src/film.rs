//! The picture. Every level, wedge, trace and ring comes from `analysis`, i.e. from the soundtrack.
use crate::analysis::*;
use crate::gfx::*;
use crate::score::*;
use std::f32::consts::TAU;

const R: f32 = 5.0; // speaker circle, world units
const fn hex(h: u32) -> Rgba { [((h >> 16) & 255) as f32 / 255.0, ((h >> 8) & 255) as f32 / 255.0, (h & 255) as f32 / 255.0, 1.0] }
// gui_theme / antinode-display.c palette
const ACCENT: Rgba = hex(0x33C7BC);
const TEXT: Rgba = hex(0xE4E8EA);
const MUTED: Rgba = hex(0x7E888F);
const WARN: Rgba = hex(0xE7A94A);
const DANGER: Rgba = hex(0xE5544B);
const BLUE: Rgba = hex(0x4C9BE8);
const SOFT: Rgba = hex(0xB4BEC4); // secondary text: MUTED is too dark over a moving picture
const ZERO: Rgba = hex(0x39424A);
const INK: Rgba = hex(0x0E1012);
const PLOT: Rgba = hex(0x121517);

const NAME: [&str; 8] = ["FL", "FR", "C", "SUB", "RL", "RR", "SL", "SR"];
const FULL: [&str; 8] = ["Front left", "Front right", "Centre", "Subwoofer", "Rear left", "Rear right", "Side left", "Side right"];
const SUB_POS: [f32; 2] = [-1.35, -4.75];

fn al(c: Rgba, a: f32) -> Rgba { [c[0], c[1], c[2], c[3] * a] }
fn hot(c: Rgba, k: f32) -> Rgba { [c[0] * c[0] * k, c[1] * c[1] * k, c[2] * c[2] * k, c[3]] } // sRGB-ish to linear light
fn mix(a: f32, b: f32, u: f32) -> f32 { a + (b - a) * u }
/// 1 inside [a, b], easing over `f` seconds at each end.
fn win(t: f32, a: f32, b: f32, f: f32) -> f32 { smooth((t - a) / f) * (1.0 - smooth((t - b + f) / f)) }

/// The waterfall's ramp, display-constants.h and_wf_stops.
fn wf(t: f32) -> Rgba {
    const S: [[f32; 4]; 4] = [[0.0, 0.07, 0.1, 0.32], [0.45, 0.1, 0.62, 0.75], [0.75, 0.95, 0.8, 0.25], [1.0, 0.93, 0.27, 0.22]];
    let t = t.clamp(0.0, 1.0);
    let i = if t <= 0.45 { 0 } else if t <= 0.75 { 1 } else { 2 };
    let u = (t - S[i][0]) / (S[i + 1][0] - S[i][0]);
    [mix(S[i][1], S[i + 1][1], u), mix(S[i][2], S[i + 1][2], u), mix(S[i][3], S[i + 1][3], u), 1.0]
}
fn hz_frac(db: f32) -> f32 { ((db + 72.0) / 60.0).clamp(0.0, 1.0) }
fn st_frac(db: f32) -> f32 { ((db + 60.0) / 60.0).clamp(0.0, 1.0) }
fn st_col(db: f32) -> Rgba { if db > -6.0 { DANGER } else if db > -12.0 { WARN } else { ACCENT } }

fn spk_col(c: usize) -> Rgba {
    match c { C => hex(0xBFEFE6), FL | FR => ACCENT, SL | SRR => BLUE, RL | RR => WARN, _ => DANGER }
}
fn deg_of(c: usize) -> f32 { RING.iter().find(|r| r.0 == c).map(|r| r.1).unwrap() }
fn floor_at(deg: f32, r: f32, y: f32) -> [f32; 3] { let a = deg.to_radians(); [a.sin() * r, y, -a.cos() * r] }
fn spk_xz(c: usize) -> [f32; 2] { if c == LFE { SUB_POS } else { let p = floor_at(deg_of(c), R, 0.0); [p[0], p[2]] } }
fn obj_world(k: usize, t: f32) -> [f32; 3] { let p = obj_pos(k, t); [p[0] * R * 0.93, 0.35 + p[2] * 3.0, -p[1] * R * 0.93] }
const OBJ_COL: [Rgba; 3] = [hex(0x5FF0E2), hex(0xFFB45A), hex(0x7DB8FF)];

/// time, azimuth, elevation, distance, look-at height, look-at z, fov. The camera always faces the
/// screen side of the room, so left on screen is left in the room for the whole film.
const CAM: [[f32; 7]; 23] = [
    [0.0, -16.0, 6.0, 9.0, 0.9, -1.0, 42.0],
    [6.0, -4.0, 15.0, 12.0, 0.6, -0.5, 42.0],
    [8.5, -3.0, 33.0, 14.0, 0.4, 0.1, 42.0],
    [16.5, 5.0, 36.0, 14.2, 0.4, 0.1, 42.0],
    [19.0, 3.0, 10.0, 10.2, 1.5, -4.0, 44.0],
    [27.0, -7.0, 8.0, 8.6, 1.6, -4.0, 44.0],
    [29.5, -3.0, 17.0, 10.0, 0.9, -3.0, 44.0],
    [35.5, 4.0, 15.0, 10.0, 0.9, -3.0, 44.0],
    [38.0, 2.0, 12.0, 10.0, 0.9, -2.2, 44.0],
    [42.3, 0.0, 40.0, 14.5, 0.3, 0.1, 42.0],
    [43.2, -1.0, 33.0, 12.8, 0.5, 0.0, 42.0],
    [48.0, 9.0, 29.0, 12.6, 0.5, 0.0, 42.0],
    [52.0, 0.0, 70.0, 17.0, 0.0, 0.0, 42.0],
    [57.5, 0.0, 84.0, 17.4, 0.0, 0.0, 42.0],
    [61.5, 0.0, 62.0, 16.4, 0.0, 0.0, 42.0],
    [64.5, 0.0, 86.0, 17.4, 0.0, 0.0, 42.0],
    [73.3, 0.0, 86.0, 17.0, 0.0, 0.0, 42.0],
    [75.2, 0.0, 30.0, 11.8, 0.7, 0.0, 44.0],
    [79.0, -12.0, 17.0, 11.2, 1.0, -0.4, 46.0],
    [84.0, 11.0, 24.0, 12.2, 0.7, 0.0, 44.0],
    [89.6, 0.0, 38.0, 14.0, 0.3, 0.0, 42.0],
    [91.5, 0.0, 32.0, 14.5, 0.6, 0.0, 42.0],
    [96.0, 0.0, 14.0, 18.0, 1.4, 0.0, 42.0],
];
fn camera(t: f32) -> Cam {
    let i = CAM.iter().rposition(|k| k[0] <= t).unwrap_or(0).min(CAM.len() - 2);
    let (a, b) = (&CAM[i], &CAM[i + 1]);
    let h = b[0] - a[0];
    let u = ((t - a[0]) / h).clamp(0.0, 1.0);
    // Hermite with limited tangents: smooth through the keys, never past them
    let tan = |j: usize, c: usize| -> f32 {
        if j == 0 || j == CAM.len() - 1 { return 0.0 }
        let d0 = (CAM[j][c] - CAM[j - 1][c]) / (CAM[j][0] - CAM[j - 1][0]);
        let d1 = (CAM[j + 1][c] - CAM[j][c]) / (CAM[j + 1][0] - CAM[j][0]);
        if d0 * d1 <= 0.0 { 0.0 } else { 2.0 * d0 * d1 / (d0 + d1) }
    };
    let v = |c: usize| {
        let (u2, u3) = (u * u, u * u * u);
        (2.0 * u3 - 3.0 * u2 + 1.0) * a[c] + (u3 - 2.0 * u2 + u) * h * tan(i, c) + (-2.0 * u3 + 3.0 * u2) * b[c] + (u3 - u2) * h * tan(i + 1, c)
    };
    let (az, el, d) = (v(1).to_radians(), v(2).to_radians(), v(3));
    let at = [0.0, v(4), v(5)];
    let eye = [at[0] + az.sin() * el.cos() * d, at[1] + el.sin() * d, at[2] + az.cos() * el.cos() * d];
    // up tilts toward the screen as the camera goes overhead, so the view never spins
    let mut cam = Cam::look(eye, at, [-az.sin() * el.sin(), el.cos(), -az.cos() * el.sin()], v(6));
    // overhead, slide the room right so its left rear clears the caption
    let shift = 300.0 / 1920.0 * win(t, T_THREE - 2.5, T_FULL + 0.4, 2.0);
    for c in &mut cam.vp { c[0] += shift * c[3] }
    cam
}

pub struct Film { an: Analysis, prog: Mix, fonts: Fonts, back: Batch, front: Batch, hud: Batch }

impl Film {
    pub fn new(an: Analysis, prog: Mix, fonts: Fonts) -> Film { Film { an, prog, fonts, back: Batch::default(), front: Batch::default(), hud: Batch::default() } }
    pub fn env(&self) -> &[f32] { &self.an.env }
    pub fn fonts(&self) -> &Fonts { &self.fonts }

    pub fn frame(&mut self, f: usize, gpu: &Gpu) -> Vec<u8> {
        if cfg!(feature = "panel") { return self.panel(f, gpu) }
        let t = f as f32 / FPS as f32;
        let cam = camera(t);
        self.back.clear();
        self.front.clear();
        self.hud.clear();
        // which speakers this chapter drives
        let on = |c: usize| -> f32 {
            let two = win(t, T_TWO - 0.6, T_OPEN + 1.6, 0.8);
            match c {
                FL | FR | LFE => 1.0,
                // the ring wakes front to back as the rise reaches it
                _ => { let back = (1.0 - deg_of(c).to_radians().cos()) * 0.5; if t > T_OPEN { smooth((t - T_OPEN - 0.3 - back * 2.9) / 0.8) } else { 1.0 - two } }
            }
        };
        let intro = smooth((t - 0.6) / 4.5);
        let outro = 1.0 - smooth((t - 92.8) / 2.6);
        let on: [f32; 8] = std::array::from_fn(|c| on(c) * intro * outro);
        let haze = win(t, T_MATRIX + 0.2, T_FULL + 0.3, 0.9);
        let stage = win(t, T_THREE - 1.6, T_MATRIX + 0.5, 1.0).max(0.55 * win(t, T_SEVEN + 0.5, T_THREE, 1.0)).max(0.45 * win(t, T_FULL + 0.5, T_HIT + 0.5, 1.0));
        let ridge = win(t, T_TWO + 0.3, T_OPEN + 1.0, 1.4);

        if ridge > 0.001 { self.ridges(&cam, f, ridge) }
        if haze > 0.001 { self.haze(&cam, f, haze) }
        for c in 0..8 { if on[c] > 0.001 { self.tower(&cam, f, c, on[c], 1.0 - 0.55 * haze) } else if intro * outro > 0.01 { self.ghost(&cam, c, intro * outro) } }
        if stage > 0.001 { self.stage(&cam, f, stage) }
        for k in 0..3 { self.comet(&cam, t, k) }
        let gon = win(t, T_TWO + 0.8, T_SWEEP + 0.4, 1.0).max(win(t, T_BACK + 0.2, T_OPEN + 0.8, 0.8));
        if gon > 0.001 { self.gonio(&cam, f, gon) }
        // the seat
        self.front.glow3(&cam, [0.0, 0.05, 0.0], 0.34, al(hot(TEXT, 0.55), intro * outro));
        self.overlay(&cam, f, t, &on);

        let mut g = Globals { vp: cam.vp, eye: [cam.eye[0], cam.eye[1], cam.eye[2], cam.tan], ..Default::default() };
        let focus = (cam.eye[0].powi(2) + cam.eye[1].powi(2) + (cam.eye[2] + 1.5).powi(2)).sqrt();
        let top = haze.max(win(t, T_THREE, T_MATRIX, 2.5));
        g.a = [t, mix(0.10, 1.0, intro) * outro.max(0.02) * (1.0 - 0.72 * haze), 1.0 - 0.5 * top, focus];
        g.b = [mix(9.0, 1.5, top), ENV_HZ as f32, ENV_N as f32, 1.0];
        for c in 0..8 {
            let p = spk_xz(c);
            let v = hot(spk_col(c), 0.62);
            g.spk[c] = [p[0], p[1], if c == LFE { 1.15 } else { 1.0 }, 0.0];
            g.col[c] = [v[0], v[1], v[2], 0.0];
        }
        gpu.frame(&g, &self.back, &self.front, &self.hud)
    }

    /// Concept for the appliance's own screen. Only what live channel levels can drive: the floor, the
    /// towers and STAGE's shape and dot. No comets: a real programme does not say where its sounds are.
    fn panel(&mut self, f: usize, gpu: &Gpu) -> Vec<u8> {
        let t = f as f32 / FPS as f32;
        self.back.clear();
        self.front.clear();
        self.hud.clear();
        // a slow sway, for depth
        let (az, el, d) = ((t * 0.21).sin() * 0.13, 0.56 + (t * 0.16).sin() * 0.04, 14.6);
        let at = [0.0, 0.35, 0.35];
        let eye = [az.sin() * el.cos() * d, at[1] + el.sin() * d, at[2] + az.cos() * el.cos() * d];
        let mut cam = Cam::look(eye, at, [0.0, 1.0, 0.0], 42.0);
        for c in &mut cam.vp { c[0] -= 0.17 * c[3] } // the meters sit on the right
        for c in 0..8 { self.tower(&cam, f, c, 1.0, 1.0) }
        self.stage(&cam, f, 0.9);
        self.front.glow3(&cam, [0.0, 0.05, 0.0], 0.30, al(hot(TEXT, 0.5), 1.0));

        let (ft, h) = (&self.fonts, &mut self.hud);
        for c in 0..8 {
            let p = spk_xz(c);
            if let Some(s) = cam.px([p[0], if c == LFE { 1.55 } else { 3.15 }, p[1]]) {
                let w = ft.width(MED, 16, 0.0, NAME[c]);
                h.text(ft, MED, 16, s[0] - w * 0.5, s[1] + 5.0, 0.0, NAME[c], TEXT);
            }
        }
        h.text(ft, REG, 13, 24.0, 42.0, 0.0, "PROGRAMME", SOFT);
        h.text(ft, MED, 34, 24.0, 84.0, 0.0, "7.1", TEXT);
        h.text(ft, REG, 16, 24.0, 112.0, 0.0, "HDMI", SOFT);
        let x = 962.0;
        for (i, &c) in [FL, FR, C, LFE, SL, SRR, RL, RR].iter().enumerate() {
            let y = 212.0 + i as f32 * 38.0;
            let lv = self.an.rms[f][c];
            h.text(ft, MED, 16, x, y + 15.0, 0.0, NAME[c], TEXT);
            h.rect(x + 52.0, y, 200.0, 18.0, al(PLOT, 0.9));
            if lv > -60.0 { h.rect(x + 52.0, y, 200.0 * st_frac(lv), 18.0, st_col(lv)) }
            h.rect(x + 51.0 + 200.0 * st_frac(self.an.stage[f].pk[c]), y - 2.0, 2.0, 22.0, TEXT);
            h.text(ft, REG, 13, x + 262.0, y + 14.0, 0.0, &if lv < -60.0 { "--".into() } else { format!("{lv:.0}") }, SOFT);
        }
        let st = &self.an.stage[f];
        let img = if st.x.hypot(st.y) < 0.08 { "image centre".into() } else { let a = st.x.atan2(st.y).to_degrees(); format!("image {} {:.0} deg", if a > 0.0 { "R" } else { "L" }, a.abs()) };
        h.text(ft, REG, 16, x, 550.0, 0.0, &img, SOFT);
        h.text(ft, REG, 13, 24.0, 706.0, 0.0, "ROOM", ACCENT);

        let mut g = Globals { vp: cam.vp, eye: [eye[0], eye[1], eye[2], cam.tan], ..Default::default() };
        g.a = [t, 1.0, 1.0, d];
        g.b = [0.0, ENV_HZ as f32, ENV_N as f32, 1.0]; // aperture 0: no depth of field
        for c in 0..8 {
            let p = spk_xz(c);
            let v = hot(spk_col(c), 0.62);
            g.spk[c] = [p[0], p[1], if c == LFE { 1.15 } else { 1.0 }, 0.0];
            g.col[c] = [v[0], v[1], v[2], 0.0];
        }
        gpu.frame(&g, &self.back, &self.front, &self.hud)
    }

    /// WATERFALL as terrain: the front pair's spectrum, a new ridge twelve times a second.
    fn ridges(&mut self, cam: &Cam, f: usize, o: f32) {
        const NR: usize = 46;
        const STEP: usize = 5;
        let frac = (f % STEP) as f32 / STEP as f32;
        for k in (0..NR).rev() {
            let age = (k as f32 + frac) / NR as f32;
            let Some(fr) = (f - f % STEP).checked_sub(k * STEP) else { continue };
            if (fr as f32) < (T_TWO - 0.2) * FPS as f32 { continue }
            let live = if k == 0 { f } else { fr };
            let z = -6.6 - age * 17.0;
            let a = o * (1.0 - age).powf(1.3) * smooth(age * 14.0 + 0.35);
            let an = &self.an;
            let pt = |g: usize| -> ([f32; 3], f32) {
                let v = ((an.spec[live][g] + 74.0) / 62.0).clamp(0.0, 1.0);
                let w = 9.0 + age * 5.0;
                ([(g as f32 / (GRID - 1) as f32 - 0.5) * 2.0 * w, 0.05 + v * v * 4.4, z], v)
            };
            let mut p0 = pt(0);
            for g in 1..GRID {
                let p1 = pt(g);
                let c0 = al(hot(wf(p0.1), 0.35 + 1.6 * p0.1 * p0.1), a);
                let c1 = al(hot(wf(p1.1), 0.35 + 1.6 * p1.1 * p1.1), a);
                let ink = [0.0, 0.0, 0.0, 0.80 * o];
                self.back.quad3(cam, [[p0.0[0], 0.0, z], p0.0, [p1.0[0], 0.0, z], p1.0], [ink; 4], 0.0);
                self.back.line3(cam, p0.0, p1.0, if k == 0 { 2.6 } else { 1.5 }, c0, c1, 1.0);
                p0 = p1;
            }
        }
    }

    /// HAZE's wedge stood on end: 24 bands, bass at the floor, treble at the top, same ramp.
    fn tower(&mut self, cam: &Cam, f: usize, c: usize, o: f32, dim: f32) {
        let p = spk_xz(c);
        let sub = c == LFE;
        let n = if sub { 8 } else { BANDS }; // the sub's bands stop at 200 Hz
        let (h, hw) = if sub { (0.13, 0.62) } else { (0.112, 0.30) };
        let l = (p[0] * p[0] + p[1] * p[1]).sqrt();
        let (tx, tz) = if sub { (1.0, 0.0) } else { (-p[1] / l, p[0] / l) };
        for b in 0..n {
            let v = hz_frac(self.an.tower[f][c][b]);
            let rise = smooth(o * 1.8 - b as f32 / n as f32 * 0.8);
            for mirror in [false, true] {
                let s = if mirror { -1.0 } else { 1.0 };
                let (y0, y1) = (s * (0.12 + b as f32 * h), s * (0.12 + (b as f32 + 0.74) * h));
                let k = if mirror { 0.13 * (1.0 - b as f32 / n as f32) } else { 1.0 } * rise * dim;
                let c = hot(wf(v), 0.05 + 2.3 * v * v);
                let q = [al(c, k); 4];
                self.front.quad3(cam, [[p[0] - tx * hw, y0, p[1] - tz * hw], [p[0] - tx * hw, y1, p[1] - tz * hw], [p[0] + tx * hw, y0, p[1] + tz * hw], [p[0] + tx * hw, y1, p[1] + tz * hw]], q, if mirror { 1.0 } else { 0.35 });
            }
        }
        // light thrown on the floor, and the rings a transient throws off (STAGE)
        let lv = st_frac(self.an.rms[f][c]);
        let col = spk_col(c);
        self.front.glow3(cam, [p[0], if sub { 0.4 } else { 1.1 }, p[1]], 1.5 + 1.1 * lv, al(hot(col, 0.85 * lv * lv), o * dim));
        for k in 0..32usize {
            let Some(g) = f.checked_sub(k) else { break };
            if g < 3 { break }
            let pk = |i: usize| self.an.peak[i][c];
            if pk(g) > pk(g - 1) + 3.0 && pk(g) > -40.0 && pk(g - 1) <= pk(g - 2) + 3.0 {
                let u = k as f32 / 32.0;
                circle(&mut self.front, cam, p, 0.5 + 1.3 * u, 2.0, al(hot(col, 0.9), st_frac(pk(g)) * (1.0 - u).powi(2) * o * dim));
            }
        }
    }

    /// A speaker this programme is not driving: an outline, as on the panel.
    fn ghost(&mut self, cam: &Cam, c: usize, o: f32) {
        let p = spk_xz(c);
        let col = al(hot(ZERO, 3.0), o);
        for k in 0..12 {
            let a = k as f32 / 12.0 * TAU;
            let q = |a: f32| [p[0] + a.cos() * 0.42, 0.03, p[1] + a.sin() * 0.42];
            self.front.poly3(cam, &[q(a), q(a + 0.15), q(a + 0.30)], 2.0, col, 1.0);
        }
    }

    /// STAGE, laid on the floor: dashed circles, the level polygon, and the image dot with its trail.
    fn stage(&mut self, cam: &Cam, f: usize, o: f32) {
        for r in [0.5, 1.0] {
            for k in 0..24 {
                let a = k as f32 * 15.0;
                let pts: Vec<_> = (0..4).map(|j| floor_at(a + j as f32 * 2.9, R * r, 0.04)).collect();
                self.front.poly3(cam, &pts, 2.0, al(hot(ZERO, 3.0), o), 1.0);
            }
        }
        let mut poly: Vec<[f32; 3]> = RING.iter().map(|&(c, a)| floor_at(a, R * st_frac(self.an.rms[f][c] + 12.0).max(0.04), 0.10)).collect();
        for i in 0..7 {
            let c = al(hot(ACCENT, 0.5), 0.10 * o);
            self.front.quad3(cam, [[0.0, 0.10, 0.0], poly[i], poly[(i + 1) % 7], poly[(i + 1) % 7]], [c; 4], 1.0);
        }
        poly.push(poly[0]);
        self.front.poly3(cam, &poly, 3.0, al(hot(ACCENT, 1.4), 0.75 * o), 1.0);
        let st = &self.an.stage;
        let at = |i: usize| { let s = st[i]; [s.x * R * 0.92, 0.12, -s.y * R * 0.92] };
        for k in 1..150usize {
            if f < k { break }
            let a = (1.0 - k as f32 / 150.0).powi(2);
            let c = al(hot(TEXT, 1.0), a * o * 0.8);
            self.front.line3(cam, at(f - k), at(f - k + 1), 1.0 + 4.0 * a, c, c, 1.0);
        }
        self.front.glow3(cam, at(f), 0.5 + (1.0 - st[f].focus) * 1.2, al(hot(TEXT, 0.35), o));
        self.front.glow3(cam, at(f), 0.26, al(hot(TEXT, 2.2), o));
    }

    /// HAZE, laid on the floor: a wedge per channel, bass at the centre, treble at the edge.
    fn haze(&mut self, cam: &Cam, f: usize, o: f32) {
        let (r0, r1) = (0.85, R - 0.35);
        let bw = (r1 - r0) / BANDS as f32;
        for i in 0..7 {
            let (c, a) = RING[i];
            let prev = RING[(i + 6) % 7].1 - if i == 0 { 360.0 } else { 0.0 };
            let next = RING[(i + 1) % 7].1 + if i == 6 { 360.0 } else { 0.0 };
            let (lo, hi) = ((a + prev) * 0.5 + 1.3, (a + next) * 0.5 - 1.3);
            for b in 0..BANDS {
                // averaged over a third of a second: a tune's every note would otherwise strobe a whole wedge
                let i0 = f.saturating_sub(20);
                let v = (i0..=f).map(|i| hz_frac(self.an.haze[i][c][b])).sum::<f32>() / (f - i0 + 1) as f32;
                let col = if v < 0.02 { al(hot(ZERO, 0.35), 0.35 * o) } else { al(hot(wf(v), 0.12 + 1.5 * v * v), o) };
                let (ra, rb) = (r0 + b as f32 * bw, r0 + (b as f32 + 0.88) * bw);
                let n = ((hi - lo) / 4.0).ceil() as usize;
                for k in 0..n {
                    let (d0, d1) = (mix(lo, hi, k as f32 / n as f32), mix(lo, hi, (k + 1) as f32 / n as f32));
                    self.front.quad3(cam, [floor_at(d0, ra, 0.02), floor_at(d0, rb, 0.02), floor_at(d1, ra, 0.02), floor_at(d1, rb, 0.02)], [col; 4], 0.3);
                }
            }
        }
    }

    fn comet(&mut self, cam: &Cam, t: f32, k: usize) {
        let col = OBJ_COL[k];
        let on = obj_on(k, t);
        // trail: where it has been
        let mut prev = obj_world(k, t);
        for j in 1..96 {
            let tj = t - j as f32 / 60.0;
            let p = obj_world(k, tj);
            let u = 1.0 - j as f32 / 96.0;
            let a = obj_on(k, tj) * u * u;
            if a > 0.004 { let c = al(hot(col, 1.5), a); self.front.line3(cam, prev, p, 1.0 + 7.0 * u * u, c, c, 1.0) }
            prev = p;
        }
        // sparks shed along the path, falling to the floor
        const RATE: f32 = 190.0;
        const LIFE: f32 = 1.5;
        let n0 = ((t - LIFE) * RATE).ceil().max(0.0) as u32;
        for n in n0..(t * RATE) as u32 {
            let te = n as f32 / RATE;
            let a = obj_on(k, te);
            if a < 0.02 { continue }
            let mut r = Rng::new(n * 3 + k as u32 + 1);
            r.f();
            let u = t - te;
            let q = obj_world(k, te);
            let (th, sp) = (r.f() * TAU, 0.12 + 0.75 * r.f());
            let y = q[1] + (r.f() - 0.35) * 0.9 * u - 0.75 * u * u;
            if y < 0.0 { continue }
            let life = 1.0 - u / (LIFE * (0.4 + 0.6 * r.f()));
            if life <= 0.0 { continue }
            self.front.glow3(cam, [q[0] + th.cos() * sp * u, y, q[2] + th.sin() * sp * u], 0.030 + 0.035 * r.f(), al(hot(col, 3.4), a * life));
        }
        if on > 0.004 {
            let p = obj_world(k, t);
            self.front.glow3(cam, p, 0.95, al(hot(col, 0.55), on));
            self.front.glow3(cam, p, 0.24, al([2.6, 2.6, 2.6, 1.0], on));
            // a plumb line and its foot, so height and place on the floor both read
            let c = al(hot(col, 0.5), on);
            self.front.line3(cam, p, [p[0], 0.0, p[2]], 1.5, c, al(c, 0.2), 1.0);
            circle(&mut self.front, cam, [p[0], p[2]], 0.20, 2.0, al(hot(col, 1.3), on * 0.8));
        }
    }

    /// GONIOMETER, given depth: side across, mid up, and the last few milliseconds receding.
    fn gonio(&mut self, cam: &Cam, f: usize, o: f32) {
        const NS: usize = 1100;
        let i1 = (f * SR / FPS + NS / 2).min(N);
        let i0 = i1.saturating_sub(NS);
        let pk = (f.saturating_sub(30)..=f).map(|g| self.an.peak[g][FL].max(self.an.peak[g][FR])).fold(-60.0f32, f32::max);
        let k = 1.25 / 10f32.powf(pk.max(-34.0) / 20.0);
        let prog = &self.prog;
        let p = |i: usize| {
            let (l, r) = (prog[FL][i], prog[FR][i]);
            [(r - l) * 0.707 * k * 1.5, 2.0 + (l + r) * 0.707 * k * 0.62, -1.2 + (i - i0) as f32 / NS as f32 * 1.6]
        };
        for i in i0 + 1..i1 {
            let u = (i - i0) as f32 / NS as f32;
            let c = al(hot(BLUE, 1.5), o * (0.08 + 0.42 * u * u));
            self.front.line3(cam, p(i - 1), p(i), 1.6, c, c, 1.0);
        }
    }

    // ------------------------------------------------------------------ overlay

    fn overlay(&mut self, cam: &Cam, f: usize, t: f32, on: &[f32; 8]) {
        let ft = &self.fonts;
        let h = &mut self.hud;

        // the lower third darkens a little so the words always read
        let sc = win(t, T_ROLL - 0.6, T_HIT + 2.2, 0.8);
        h.scrim(0.0, 620.0, 1920.0, 460.0, INK, 0.0, 0.78 * sc);

        // speaker names, at the speakers: above the towers from the side, outside the circle from overhead
        let names = win(t, T_ROLL - 1.0, T_HIT + 1.0, 0.8);
        let top = smooth((cam.eye[1] - 8.6) / 3.5);
        for c in 0..8 {
            if cam.eye[1] < 4.2 && !matches!(c, FL | FR | LFE) { continue } // low camera: names beside you are clutter
            let p = spk_xz(c);
            let k = if c == LFE { 1.0 + 0.10 * top } else { 1.0 + 0.20 * top };
            let q = [p[0] * k, if c == LFE { 1.75 } else { 3.1 } * (1.0 - top), p[1] * k];
            if let Some(s) = cam.px(q) {
                let a = names * mix(0.45, 1.0, on[c]);
                let w = ft.width(MED, 22, 0.5, NAME[c]);
                h.text(ft, MED, 22, s[0] - w * 0.5, s[1] + 8.0, 0.5, NAME[c], al(if on[c] > 0.5 { TEXT } else { SOFT }, a));
            }
        }

        // channel meters: the panel's bars, what each speaker is being sent
        let m = win(t, T_ROLL - 0.6, T_HIT + 2.2, 0.8);
        if m > 0.001 {
            let (x, y0) = (1560.0, 772.0);
            h.text(ft, REG, 18, x, y0 - 26.0, 0.3, "Speaker outputs, dB", al(SOFT, m));
            for (i, &c) in [FL, C, FR, SL, SRR, RL, RR, LFE].iter().enumerate() {
                let y = y0 + i as f32 * 28.0;
                let lv = self.an.rms[f][c];
                let live = on[c] > 0.5;
                h.text(ft, MED, 18, x, y + 13.0, 0.3, NAME[c], al(if live { TEXT } else { SOFT }, m));
                h.rect(x + 52.0, y, 158.0, 14.0, al(PLOT, 0.85 * m));
                if live && lv > -60.0 {
                    h.rect(x + 52.0, y, 158.0 * st_frac(lv), 14.0, al(st_col(lv), m));
                    let pk = st_frac(self.an.stage[f].pk[c]);
                    h.rect(x + 51.0 + 158.0 * pk, y - 2.0, 2.0, 18.0, al(TEXT, m));
                }
                let s = if !live { "off".to_string() } else if lv < -60.0 { "\u{2013}".into() } else { format!("\u{2212}{:.0}", -lv) };
                h.text(ft, REG, 18, x + 222.0, y + 13.0, 0.0, &s, al(SOFT, m));
            }
        }

        // chapter heading, lower left
        let arrow = if ft.has(LIGHT, 150, '\u{2192}') { "5.1 \u{2192} 7.1" } else { "5.1 to 7.1" };
        let mut head = |a: f32, b: f32, big: &str, l1: &str, l2: &str| {
            let v = win(t, a, b, 0.45);
            if v <= 0.001 { return }
            let y1 = if l2.is_empty() { 968.0 } else { 928.0 };
            h.text(ft, LIGHT, 150, 88.0, y1 - 62.0, -3.0, big, al(TEXT, v));
            h.text(ft, REG, 30, 96.0, y1, 0.0, l1, al(TEXT, v));
            if !l2.is_empty() { h.text(ft, REG, 30, 96.0, y1 + 40.0, 0.0, l2, al(SOFT, v)) }
        };
        head(T_TWO + 0.2, T_SWEEP - 0.1, "2.1", "Two channels in, three speakers out.", "The sub is made from both, below 80 Hz.");
        head(T_SWEEP + 0.1, T_BACK - 0.05, "2.1", "One falling bass note, 320 Hz to 32 Hz.", "At 80 Hz it moves from the fronts to the sub.");
        head(T_SEVEN + 0.1, T_THREE - 0.1, "7.1", "One sound circling you,", "a lap every five seconds.");
        head(T_THREE + 0.1, T_MATRIX - 0.1, "7.1", "Three sounds on three paths.", "The white dot is where the energy points.");
        head(T_MATRIX + 0.2, T_RAIN - 0.05, arrow, "The same tune in both surrounds.", "It cancels in the rears.");
        head(T_RAIN + 0.15, T_FULL - 1.4, arrow, "Different rain in each surround.", "Now the rears join in.");
        head(T_FULL + 0.4, T_HIT - 0.2, "7.1", "All of it.", "");

        // roll call
        for (k, &c) in ROLL.iter().enumerate() {
            let a = T_ROLL + k as f32 * ROLL_STEP;
            let v = win(t, a, a + ROLL_STEP, 0.14);
            if v > 0.001 { h.text(ft, LIGHT, 150, 88.0, 968.0, -3.0, FULL[c], al(TEXT, v)) }
        }

        // the crossover, with the tone moving along it
        let x = win(t, T_SWEEP + 0.1, T_BACK - 0.05, 0.6);
        if x > 0.001 {
            let (px, py, pw, ph) = (820.0, 676.0, 620.0, 308.0);
            h.rect(px, py, pw, ph, al(INK, 0.82 * x));
            let fx = |hz: f32| px + 24.0 + (hz / 25.0).ln() / (400.0f32 / 25.0).ln() * (pw - 48.0);
            let fy = |db: f32| py + 62.0 + (-db / 42.0).clamp(0.0, 1.0) * (ph - 110.0);
            // LR4 magnitude: 1 / (1 + r^4)
            let lp = |hz: f32| -20.0 * (1.0 + (hz / 80.0).powi(4)).log10();
            let hp = |hz: f32| -20.0 * (1.0 + (80.0 / hz).powi(4)).log10();
            for (hz, s) in [(40.0, "40"), (80.0, "80 Hz"), (160.0, "160"), (320.0, "320")] {
                h.rect(fx(hz), py + 56.0, 1.0, ph - 104.0, al(ZERO, 0.8 * x));
                let w = ft.width(REG, 18, 0.0, s);
                h.text(ft, REG, 18, fx(hz) - w * 0.5, py + ph - 18.0, 0.0, s, al(if hz == 80.0 { TEXT } else { SOFT }, x));
            }
            for (cur, col, nm, right) in [(&lp as &dyn Fn(f32) -> f32, DANGER, "Sub", false), (&hp, ACCENT, "Fronts", true)] {
                let pts: Vec<[f32; 2]> = (0..=140).map(|i| 25.0 * 16f32.powf(i as f32 / 140.0)).filter(|&z| cur(z) > -42.0).map(|z| [fx(z), fy(cur(z))]).collect();
                h.poly(&pts, 3.0, al(col, x));
                let w = ft.width(MED, 22, 0.0, nm);
                h.text(ft, MED, 22, if right { px + pw - 24.0 - w } else { px + 24.0 }, py + 38.0, 0.0, nm, al(col, x));
            }
            if let Some(hz) = sweep_hz(t) {
                for (d, col) in [(lp(hz), DANGER), (hp(hz), ACCENT)] {
                    if d > -42.0 { h.disc(fx(hz), fy(d), 9.0, al(col, x)); h.disc(fx(hz), fy(d), 4.0, al(TEXT, x)) }
                }
                let s = format!("{hz:.0} Hz");
                let w = ft.width(MED, 26, 0.0, &s);
                h.text(ft, MED, 26, px + pw * 0.5 - w * 0.5, py + 38.0, 0.0, &s, al(TEXT, x));
            }
        }

        // title and close: the project's logo trace, drawing itself
        let ttl = win(t, 1.6, T_ROLL - 0.2, 1.0).max(smooth((t - 91.6) / 1.2) * (1.0 - smooth((t - 95.2) / 0.7)));
        if ttl > 0.001 {
            let start = if t < 20.0 { 1.4 } else { 91.4 };
            let draw = smooth((t - start) / 2.2);
            let (cx, cy) = (960.0, 470.0);
            let pts: Vec<[f32; 2]> = (0..=(240.0 * draw) as usize).map(|i| {
                let u = i as f32 / 240.0;
                [cx - 210.0 + 420.0 * u, cy - logo(u) * 95.0]
            }).collect();
            h.line([cx - 210.0, cy], [cx + 210.0, cy], 2.0, al(MUTED, 0.4 * ttl));
            h.poly(&pts, 6.0, al(ACCENT, ttl));
            if let Some(p) = pts.last() { h.disc(p[0], p[1], 8.0, al(ACCENT, ttl)) }
            let w = ft.width(MED, 64, 18.0, "ANTINODE");
            h.text(ft, MED, 64, cx - w * 0.5, cy + 190.0, 18.0, "ANTINODE", al(TEXT, ttl));
            let s = "Surround demo in 2.1 and 7.1";
            let w = ft.width(REG, 30, 0.4, s);
            h.text(ft, REG, 30, cx - w * 0.5, cy + 246.0, 0.4, s, al(SOFT, ttl));
        }
        // open from and close to black
        let k = (1.0 - smooth(t / 0.9)).max(smooth((t - 95.0) / 0.9));
        if k > 0.0 { h.rect(0.0, 0.0, 1920.0, 1080.0, [0.0, 0.0, 0.0, k]) }
    }
}

/// The logo's trace, docs/antinode-logo.svg: two unequal swings settling to the line.
fn logo(u: f32) -> f32 {
    let g = |c: f32, w: f32| (-((u - c) / w).powi(2)).exp();
    g(0.30, 0.085) - 0.50 * g(0.575, 0.115)
}

fn circle(b: &mut Batch, cam: &Cam, c: [f32; 2], r: f32, w: f32, col: Rgba) {
    let p: Vec<[f32; 3]> = (0..=48).map(|i| { let a = i as f32 / 48.0 * TAU; [c[0] + a.cos() * r, 0.05, c[1] + a.sin() * r] }).collect();
    b.poly3(cam, &p, w, col, 1.0);
}
