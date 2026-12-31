//! What room correction does, for people who have never heard of it. The curves, decay times and room
//! sound are one real living room's, designed by this project's own pipeline (`room_data.py`). The
//! rooms are still views from `studio.py`, with their depth, so what is drawn here goes behind things.
use crate::body::{self, Pose};
use crate::explain_sound::*;
use crate::gfx::*;
use crate::score::{mtof, smooth, SR};
use std::f32::consts::{FRAC_PI_2, TAU};
use std::io::Write;

const FPS: f32 = 60.0;
const fn hex(h: u32) -> Rgba { [((h >> 16) & 255) as f32 / 255.0, ((h >> 8) & 255) as f32 / 255.0, (h & 255) as f32 / 255.0, 1.0] }
const ACCENT: Rgba = hex(0x33C7BC);
const TEXT: Rgba = hex(0xE4E8EA);
const SOFT: Rgba = hex(0xB4BEC4);
const WARN: Rgba = hex(0xE7A94A);
const DANGER: Rgba = hex(0xE5544B);
const DARK: Rgba = hex(0x0E1113);
const SKY: Rgba = hex(0x7DB9F2); // BLUE, light enough to read as text
const BLUE: Rgba = hex(0x4C9BE8);
const GRID: Rgba = hex(0x39424A);
fn al(c: Rgba, a: f32) -> Rgba { [c[0], c[1], c[2], c[3] * a] }
fn hot(c: Rgba, k: f32) -> Rgba { [c[0] * c[0] * k, c[1] * c[1] * k, c[2] * c[2] * k, c[3]] }
fn mix(a: f32, b: f32, u: f32) -> f32 { a + (b - a) * u }
fn mixc(a: Rgba, b: Rgba, u: f32) -> Rgba { std::array::from_fn(|i| mix(a[i], b[i], u)) }
fn win(t: f32, a: f32, b: f32, f: f32) -> f32 { smooth((t - a) / f) * (1.0 - smooth((t - b) / f)) }
/// On from the start of line `a` to the end of line `b`.
fn span(t: f32, a: &str, b: &str) -> f32 { win(t, at(a).0 - 0.5, at(b).1 + 0.1, 0.7) }
fn after(t: f32, id: &str, d: f32, len: f32) -> f32 { smooth((t - at(id).0 - d) / len) }

// ---- the simulated room: the 2-D wave equation on a 4 cm grid, walls that return most of the sound
const RW: f32 = 5.6;
const RD: f32 = 4.6;
const DX: f32 = 0.04;
const NX: usize = 140;
const NZ: usize = 115;
const SPK: [f32; 2] = [1.15, 0.65];
const EAR: [f32; 2] = [2.8, 3.05];
const V: f32 = 1.0; // metres a second on screen; the real thing is 343
fn simulate(skip: usize, frames: usize, c: f32, loss: f32, src: &dyn Fn(f32) -> f32) -> Vec<Vec<f32>> {
    let c2 = c * c;
    let (mut p, mut u) = (vec![0.0f32; NX * NZ], vec![0.0f32; NX * NZ]);
    let s = (SPK[1] / DX) as usize * NX + (SPK[0] / DX) as usize;
    (0..skip + frames).filter_map(|n| {
        let mut w = vec![0.0; NX * NZ];
        for z in 0..NZ { for x in 0..NX {
            let i = z * NX + x;
            let g = |ok: bool, j: usize| if ok { u[j] } else { u[i] };
            let lap = g(x > 0, i.wrapping_sub(1)) + g(x + 1 < NX, i + 1) + g(z > 0, i.wrapping_sub(NX)) + g(z + 1 < NZ, i + NX) - 4.0 * u[i];
            let walls = (x == 0) as u8 + (x + 1 == NX) as u8 + (z == 0) as u8 + (z + 1 == NZ) as u8;
            let k = c * loss * walls as f32;
            w[i] = (2.0 * u[i] - (1.0 - k) * p[i] + c2 * lap) / (1.0 + k);
        } }
        w[s] += src(n as f32 / FPS);
        p = std::mem::replace(&mut u, w);
        (n >= skip).then(|| u.clone())
    }).collect()
}
fn mirror(wall: usize) -> [f32; 2] { match wall { 0 => [-SPK[0], SPK[1]], 1 => [2.0 * RW - SPK[0], SPK[1]], _ => [SPK[0], -SPK[1]] } }
fn dist(a: [f32; 2], b: [f32; 2]) -> f32 { ((a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2)).sqrt() }
/// Speaker, bounce point, ear.
fn path(wall: usize) -> [[f32; 2]; 3] {
    let m = mirror(wall);
    let u = match wall { 0 => -m[0] / (EAR[0] - m[0]), 1 => (RW - m[0]) / (EAR[0] - m[0]), _ => -m[1] / (EAR[1] - m[1]) };
    [SPK, [mix(m[0], EAR[0], u), mix(m[1], EAR[1], u)], EAR]
}

struct Room { f: Vec<f32>, target: Vec<f32>, seats: Vec<Vec<f32>>, seats_after: Vec<Vec<f32>>, mean: Vec<f32>, pred: Vec<f32>, delay: f32 }
fn load(work: &str) -> (Room, Vec<Vec<f32>>) {
    let j: serde_json::Value = serde_json::from_slice(&std::fs::read(format!("{work}/room.json")).expect("run room_data.py first")).unwrap();
    let v = |x: &serde_json::Value| -> Vec<f32> { x.as_array().unwrap().iter().map(|n| n.as_f64().unwrap() as f32).collect() };
    let vv = |x: &serde_json::Value| -> Vec<Vec<f32>> { x.as_array().unwrap().iter().map(v).collect() };
    let c = &j["ch"][0];
    let b = std::fs::read(format!("{work}/ir.f32")).unwrap();
    let a: Vec<f32> = b.chunks(4).map(|c| f32::from_le_bytes(c.try_into().unwrap())).collect();
    (Room { f: v(&j["f"]), target: v(&j["target"]), seats: vv(&c["seats"]), seats_after: vv(&c["seats_after"]), mean: v(&c["mean"]), pred: v(&c["pred"]), delay: j["delays_ms"]["0"].as_f64().unwrap() as f32 },
        a.chunks(a.len() / 4).map(|c| c.to_vec()).collect())
}

/// A still view: its picture, its depth if it has one, and the camera that took it.
struct View { pic: f32, depth: u32, cam: Cam }
struct Film { r: Room, s: Sound, fonts: Fonts, map: Vec<f32>, loud_x: f32, quiet_x: f32, set: std::collections::HashMap<&'static str, View> }
const VIEWS: [&str; 14] = ["title", "voice", "curtain", "claps", "leave", "one", "walk", "dusk", "two", "mic", "pair", "chain", "sur", "sur2"];
fn load_set(work: &str) -> (Plates, std::collections::HashMap<&'static str, View>) {
    let (mut p, mut m) = (Plates::default(), std::collections::HashMap::new());
    for n in VIEWS {
        let f = |e: &str| format!("{work}/{n}.{e}");
        let j: serde_json::Value = serde_json::from_slice(&std::fs::read(f("json")).expect("run studio.py first")).unwrap();
        let v = |k: &str| -> [f32; 3] { std::array::from_fn(|i| j[k][i].as_f64().unwrap() as f32) };
        let (lens, shift) = (j["lens"].as_f64().unwrap() as f32, j["shift"].as_f64().unwrap() as f32);
        let mut cam = Cam::look(v("eye"), v("at"), [0.0, 0.0, 1.0], 2.0 * (10.125 / lens).atan().to_degrees());
        for c in &mut cam.vp { c[1] -= shift * 32.0 / 9.0 * c[3] }
        p.pics.push(std::fs::read(f("rgba")).unwrap());
        let depth = std::fs::read(f("f32")).map_or(0, |b| { p.depths.push(b.chunks(4).map(|c| f32::from_le_bytes(c.try_into().unwrap())).collect()); p.depths.len() as u32 });
        m.insert(n, View { pic: p.pics.len() as f32 - 1.0, depth, cam });
    }
    (p, m)
}
/// Which views are behind the picture now: name, weight, how brightly lit, and what drifts with the
/// camera: 2 the view and all in it, 1 the view alone, 0 nothing.
fn backdrop(t: f32) -> Vec<(&'static str, f32, f32, u8)> {
    let s = |a, b| span(t, a, b);
    let c = curtain(t);
    let low = 1.0 - 0.55 * s("d1", "d3");
    let chart = 0.85;
    vec![
        ("title", win(t, -2.0, T0 - 0.5, 0.7), 0.85, 2), ("voice", s("c1", "c3") * (1.0 - c), low, 0), ("curtain", s("c1", "c3") * c, 1.0, 0),
        ("claps", s("c4", "c4"), 1.0, 0), ("leave", s("a1", "a4"), 0.85, 2), ("one", s("ph1", "b4"), 1.0, 0), ("walk", s("b5", "b7"), 0.60, 2),
        ("dusk", s("n1", "n3").max(s("r2", "r2")).max(s("f1", "f6")).max(s("e1", "e2")), chart, 1), ("two", s("w1", "w3"), 0.75, 0),
        ("mic", s("t1", "t4"), 0.16, 1), ("mic", s("m0", "m6"), mix(1.0, 0.16, smooth((t - at("m1").0 - 1.0) / 0.9)), if t < at("m1").0 + 1.4 { 2 } else { 1 }),
        ("pair", s("f7", "f7"), 0.9, 2), ("chain", s("p1", "p4"), 1.0, 0), ("title", s("b0", "ab"), mix(0.9, 0.22, smooth((t - at("ab").0 + 0.8) / 0.8)), if t < at("ab").0 - 0.4 { 2 } else { 1 }),
        ("sur", s("s0", "s2").max(s("s4", "s4")).max(s("s6", "s8")), mix(1.0, 0.22, s("x2", "s8")), if t < at("x2").0 - 0.2 { 2 } else { 1 }), ("sur2", s("s3", "s3").max(s("s5", "s5")), 1.0, 2),
        ("title", smooth((t - at("z1").0 + 0.5) / 0.7), 0.42, 1), ("dusk", titled(t), 0.30, 1),
    ].into_iter().filter(|v| v.1 > 0.002).collect()
}

const STAND_Z: f32 = 2.1;
/// Where the listener is in the simulated room: on the sofa, then walking the length of it.
fn seat_at(t: f32, loud: f32, quiet: f32) -> [f32; 2] {
    if t < at("b5").0 - 0.6 || t > at("f7").0 - 1.2 { return EAR }
    let go = |id: &str, d: f32, len: f32| ((t - at(id).0 - d) / len).clamp(0.0, 1.0);
    let ease = |u: f32| u * u * (3.0 - 2.0 * u) * 0.35 + u * 0.65; // steady walking, soft ends
    let x = mix(WALK.0, WALK.1, ease(go("b5", 3.4, 9.0)));
    let x = mix(x, loud, ease(go("b6", 1.2, 4.4)));
    [mix(x, quiet, smooth(go("b7", 1.0, 1.4)) - smooth(go("b7", 4.2, 1.4))), STAND_Z]
}
const WALK: (f32, f32) = (0.45, 4.75);

// ---- one speaker, one wall: the echo's extra path decides whether it lands in step
const LAMBDA: f32 = 343.0 / 110.0;
const ECHO: f32 = 0.85;
/// Metres from the listener to the wall: half a wavelength (in step), then a quarter (out of step).
fn to_wall(t: f32) -> f32 { mix(LAMBDA * 0.5, LAMBDA * 0.25, smooth((t - at("b4").0 - 1.2) / 2.8)) }
/// How far behind the straight sound the echo is, in cycles.
fn late(t: f32) -> f32 { 2.0 * to_wall(t) / LAMBDA }
fn pair(t: f32) -> f32 { let a = TAU * late(t); ((1.0 + ECHO * a.cos()).powi(2) + (ECHO * a.sin()).powi(2)).sqrt() }
fn level(t: f32, map: &[f32], loud: f32, quiet: f32) -> f32 {
    if t < at("b2").0 { 1.0 / (1.0 + ECHO) }
    else if t < at("b3").0 { ECHO / (1.0 + ECHO) }
    else if t < at("b5").0 { pair(t) / (1.0 + ECHO) }
    else { map_at(map, seat_at(t, loud, quiet)) }
}

fn map_at(map: &[f32], p: [f32; 2]) -> f32 { map[((p[1] / DX) as usize).min(NZ - 1) * NX + ((p[0] / DX) as usize).min(NX - 1)] }

const CX: f32 = 150.0;
const CW: f32 = 1620.0;
const CY: f32 = 440.0;
const PX_DB: f32 = 19.0;
fn fx(f: f32) -> f32 { CX + CW * (f / 30.0).ln() / (16000.0f32 / 30.0).ln() }
fn fy(db: f32) -> f32 { CY - db.clamp(-17.0, 17.0) * PX_DB }

const PAIR: ([f32; 2], [f32; 2]) = ([1.3, 1.45], [4.45, 0.65]);
/// Left, centre, right, right side, right back, left back, left side.
const SEVEN: [[f32; 3]; 7] = [[-1.65, -0.65, 1.0], [0.0, -0.46, 0.53], [1.65, -0.65, 1.0], [2.3, -3.15, 1.0], [1.45, -4.95, 1.0], [-1.45, -4.95, 1.0], [-2.3, -3.15, 1.0]];
const ROUND: f32 = 4.0; // seconds between one set of arrivals and the next
/// 1 while a part's name has the screen to itself.
fn titled(t: f32) -> f32 { PARTS.iter().map(|p| { let c = card(p.0); win(t, c.0 + 0.2, c.1 - 0.6, 0.5) }).fold(0.0, f32::max) }
fn top_shade(h: &mut Batch, t: f32) {
    h.scrim(0.0, 700.0, 1920.0, 380.0, DARK, 0.0, 0.88);
    h.scrim(0.0, 0.0, 1920.0, 170.0, DARK, 0.80 * smooth((t - T0 + 0.6) / 0.6), 0.0);
}
impl Film {
    fn centre(&self, h: &mut Batch, face: usize, px: u32, x: f32, y: f32, s: &str, c: Rgba) {
        h.text(&self.fonts, face, px, x - self.fonts.width(face, px, 0.0, s) * 0.5, y, 0.0, s, c)
    }
    fn curve(&self, b: &mut Batch, y: &dyn Fn(usize) -> f32, upto: f32, w: f32, c: Rgba, k: f32) {
        let cam = Cam::pixels();
        let n = self.r.f.len();
        let p: Vec<[f32; 3]> = (0..n).take_while(|&i| i as f32 <= upto * (n - 1) as f32).map(|i| [fx(self.r.f[i]), fy(y(i)), 0.0]).collect();
        b.poly3(&cam, &p, w, hot(c, k), 0.6);
    }
    fn fill(&self, b: &mut Batch, lo: &dyn Fn(usize) -> f32, hi: &dyn Fn(usize) -> f32, col: &dyn Fn(usize) -> Rgba) {
        let cam = Cam::pixels();
        for i in 0..self.r.f.len() - 1 {
            let (x0, x1) = (fx(self.r.f[i]), fx(self.r.f[i + 1]));
            b.quad3(&cam, [[x0, fy(lo(i)), 0.0], [x0, fy(hi(i)), 0.0], [x1, fy(lo(i + 1)), 0.0], [x1, fy(hi(i + 1)), 0.0]], [col(i), col(i), col(i + 1), col(i + 1)], 0.0);
        }
    }
    /// A sharp point marker: a solid dot with a dark edge, so it reads on top of any line.
    fn dot(&self, h: &mut Batch, x: f32, y: f32, r: f32, c: Rgba) {
        h.disc(x, y, r + 5.0, al(DARK, c[3]));
        h.disc(x, y, r, c);
    }
    fn axes(&self, h: &mut Batch, v: f32) {
        for db in [-10.0, 0.0, 10.0] { h.rect(CX, fy(db), CW, 1.0, al(GRID, 0.8 * v)) }
        for (f, s) in [(50.0, "50 Hz"), (100.0, "100"), (200.0, "200"), (500.0, "500"), (1000.0, "1000"), (2000.0, "2000"), (5000.0, "5000"), (10000.0, "10 000")] {
            h.rect(fx(f), 118.0, 1.0, 650.0, al(GRID, 0.55 * v));
            self.centre(h, REG, 24, fx(f), 800.0, s, al(SOFT, 0.75 * v));
        }
        for (f, s) in [(87.0, "Bass"), (700.0, "Middle"), (7000.0, "Treble")] { self.centre(h, MED, 26, fx(f), 838.0, s, al(SOFT, v)) }
        h.text(&self.fonts, REG, 24, 40.0, 172.0, 0.0, "Louder", al(SOFT, v));
        h.text(&self.fonts, REG, 24, 40.0, 762.0, 0.0, "Quieter", al(SOFT, v));
    }
    /// One front of sound at height `z`, only where it is inside the living room.
    fn ring(&self, b: &mut Batch, cam: &Cam, c: [f32; 2], z: f32, rad: f32, w: f32, col: Rgba) {
        if rad < 0.05 || col[3] < 0.004 { return }
        let p = |i: usize| { let a = i as f32 / 180.0 * TAU; [c[0] + rad * a.cos(), c[1] + rad * a.sin(), z] };
        let ok = |q: [f32; 3]| q[0].abs() < RW * 0.5 - 0.03 && q[1] < -0.03 && q[1] > -5.4;
        for i in 0..180 { let (a, e) = (p(i), p(i + 1)); if ok(a) && ok(e) { b.line3(cam, a, e, w, col, col, 0.85) } }
    }
    /// A burst of sound from a speaker and what the walls send back, `u` seconds after it left.
    fn burst(&self, b: &mut Batch, cam: &Cam, from: [f32; 2], u: f32, v: f32, echoes: f32) {
        for k in 0..4 {
            let rad = V * u - 0.13 * k as f32;
            let f = |r: f32| v * (1.0 - 0.2 * k as f32) * (1.0 - smooth((r - 3.2) / 2.6)) * smooth(u / 0.15);
            self.ring(b, cam, from, 1.0, rad, 3.4 - 0.5 * k as f32, al(hot(ACCENT, 2.6), f(rad)));
            for m in [[-RW - from[0], from[1]], [RW - from[0], from[1]], [from[0], -from[1]]] { self.ring(b, cam, m, 1.0, rad, 2.6 - 0.4 * k as f32, al(hot(WARN, 2.0), 0.7 * echoes * f(rad))) }
        }
    }

    fn frame(&self, f: usize, gpu: &Gpu) -> Vec<u8> {
        let t = f as f32 / FPS;
        let total = dur();
        // `h` moves with the picture, `top` never does: captions, headings and notes
        let (mut b, mut h, mut top) = (Batch::default(), Batch::default(), Batch::default());
        let fl = &self.fonts;
        let px = Cam::pixels();
        let at3 = |p: [f32; 2], z: f32| [p[0] - RW * 0.5, -p[1], z];
        let (cool, warm) = (hex(0xBFE0FF), WARN);
        let head = |x: f32, y: f32| [x, y, 1.26];

        // ---- the room, before anything is explained
        let ttl = win(t, -2.0, T0 - 0.6, 0.6);
        let wait = win(t, at("b0").0 - 0.3, at("ab").0 - 0.6, 0.6);
        if ttl.max(wait) > 0.002 {
            let c = &self.set["title"];
            b.behind = c.depth;
            body::draw(&mut b, &c.cam, [0.0, -3.07, 0.50], Pose::Sit, 0.0, ttl.max(wait), 0.0, cool, warm);
            if ttl > 0.002 { for k in 0..3 { let u = t - 0.4 - 2.3 * k as f32; if u > 0.0 { self.burst(&mut b, &c.cam, [-1.65, -0.75], u, 0.8 * ttl, 0.0); self.burst(&mut b, &c.cam, [1.65, -0.75], u, 0.8 * ttl, 0.0) } } }
            b.behind = 0;
        }

        // ---- sound leaving the speaker, on its straight way and on three of its longer ones
        let room = span(t, "a1", "a4");
        if room > 0.002 {
            let c = &self.set["leave"];
            b.behind = c.depth;
            let start = ["a4", "a3", "a2", "a1"].iter().map(|i| at(i).0 + 0.8).find(|s| t >= *s);
            let echo = if t > at("a3").0 { 1.0 } else { 0.35 };
            if let Some(s) = start { self.burst(&mut b, &c.cam, [SPK[0] - RW * 0.5, -SPK[1]], t - s, room * if t > at("a2").0 && t < at("a4").0 { 0.45 } else { 1.0 }, echo) }
            let mut heard = 0.0f32;
            let mut ray = |id: &str, pts: &[[f32; 2]], col: Rgba| {
                let v = win(t, at(id).0 + 0.8, at(id).1 - 0.1, 0.4);
                if v < 0.002 { return }
                let mut left = (t - at(id).0 - 0.8) * V;
                let full: f32 = pts.windows(2).map(|s| dist(s[0], s[1])).sum();
                if left > full { heard = heard.max((-(left - full) / 0.5).exp()) }
                let mut tip = pts[0];
                for s in pts.windows(2) {
                    let d = dist(s[0], s[1]);
                    let u = (left / d).clamp(0.0, 1.0);
                    let e = [mix(s[0][0], s[1][0], u), mix(s[0][1], s[1][1], u)];
                    if u > 0.0 { b.line3(&c.cam, at3(s[0], 1.05), at3(e, 1.05), 5.0, al(hot(col, 2.4), 0.35 * v), al(hot(col, 2.8), v), 0.8); tip = e }
                    left -= d;
                }
                if left < 0.0 { b.glow3(&c.cam, at3(tip, 1.05), 0.16, al(hot(col, 6.0), v)); b.glow3(&c.cam, at3(tip, 1.05), 0.05, al(hot(TEXT, 9.0), v)) }
            };
            ray("a2", &[SPK, EAR], ACCENT);
            for w in 0..3 { ray("a3", &path(w), WARN) }
            body::draw(&mut b, &c.cam, [0.0, -3.07, 0.50], Pose::Sit, 0.0, room, heard, cool, warm);
            b.behind = 0;
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Slowed down about 300 times", al(SOFT, 0.9 * room));
        }

        // ---- the walk: the floor lights up as loud as the note is there
        let walk = span(t, "b5", "b7");
        if walk > 0.002 {
            let c = &self.set["walk"];
            b.behind = c.depth;
            let p = seat_at(t, self.loud_x, self.quiet_x);
            let all = after(t, "b6", 0.2, 2.5); // the rest of the floor, once the walk has shown what it means
            let beat = thump(t);
            for z in (3..NZ - 1).step_by(2) { for x in (2..NX - 1).step_by(2) {
                let q = [x as f32 * DX, z as f32 * DX];
                let d = dist([q[0].clamp(WALK.0, p[0].max(WALK.0)), STAND_Z], q);
                let near = 1.0 - smooth((d - 0.32) / 0.16);
                let trail = if t < at("b6").0 { near } else { near.max(all) };
                let here = 1.0 - smooth((dist(p, q) - 0.1) / 0.6);
                let m = self.map[z * NX + x].min(1.0);
                let k = m.powf(1.5) * trail * (1.0 + 1.2 * here * beat);
                if k > 0.03 { b.spot(&c.cam, at3(q, 0.022), 0.006 + 0.026 * k.min(1.0), al(hot(WARN, 2.6), walk * k.min(1.0)), 0.7) }
            } }
            let lv = map_at(&self.map, p).min(1.0);
            // walking: a stride for every 1.3 m, facing the way they go and staying that way when they stop
            let x_at = |t: f32| seat_at(t, self.loud_x, self.quiet_x)[0];
            let speed = |t: f32| (x_at(t + 0.05) - x_at(t - 0.05)) / 0.1;
            let go = speed(t);
            let face = (0..160).map(|k| speed(t - k as f32 * 0.05)).find(|s| s.abs() > 0.05).map_or(1.0, f32::signum);
            let turned = (0..12).map(|k| { let q = t - k as f32 * 0.025; let g = speed(q); if g.abs() > 0.05 { g.signum() } else { face } }).sum::<f32>() / 12.0;
            let pose = Pose::Walk(p[0] * face * TAU / body::STRIDE, smooth(go.abs() / 0.4));
            body::draw(&mut b, &c.cam, at3(p, 0.89), pose, -FRAC_PI_2 * turned, walk, lv * (0.2 + 0.8 * beat), cool, warm);
            b.behind = 0;
            if let Some(q) = c.cam.px(at3(p, 1.78)) {
                let (w, y) = (260.0, 210.0);
                let x = if q[0] < 1400.0 { q[0] + 120.0 } else { q[0] - 120.0 - w };
                h.rect(x - 3.0, y - 3.0, w + 6.0, 20.0, al(DARK, 0.7 * walk));
                h.rect(x, y, w * lv, 14.0, al(WARN, walk * (0.6 + 0.4 * beat)));
                h.text(fl, MED, 30, x, y - 18.0, 0.0, "How loud it is here", al(TEXT, walk));
            }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Simulated room", al(SOFT, 0.9 * walk));
        }

        // ---- a voice, a wall and what comes back
        let say = span(t, "c1", "c2").max(span(t, "c3", "c3"));
        let on = span(t, "c1", "c3");
        let sing = span(t, "d1", "d3");
        if on > 0.002 {
            // someone talking, then holding a note
            let g = words().iter().filter(|w| t >= **w).map(|w| (-(t - w) / 0.25).exp()).fold(0.0f32, f32::max);
            body::draw(&mut b, &self.set["voice"].cam, [-2.3, 0.0, 0.89], Pose::Stand, -FRAC_PI_2, on, 0.0, cool, warm);
            b.glow3(&px, [524.0, 449.0, 0.0], 26.0 + 30.0 * g, al(hot(ACCENT, 3.0), on * (0.8 * g).max(0.6 * sing)));
        }
        if say > 0.002 {
            let (sx, sy, wx, high, foot) = (524.0f32, 449.0f32, 1360.0f32, 150.0f32, 768.0f32);
            let sp = (wx - sx) / REACH;
            let soft = curtain(t);
            h.text(fl, LIGHT, 42, wx + 80.0, 330.0, 0.0, "Hard wall", al(TEXT, say * (1.0 - 2.0 * soft).max(0.0)));
            h.text(fl, LIGHT, 42, wx + 80.0, 330.0, 0.0, "Curtain", al(SKY, say * (2.0 * soft - 1.0).max(0.0)));
            for w in words() {
                let u = t - w;
                if u < 0.0 { continue }
                if u > 2.6 * REACH { continue }
                let back = mix(BACK[0], BACK[1], curtain(w + REACH));
                // circles from the mouth, then the same circles again as if from behind the wall
                for ring in 0..5 {
                    let rr = sp * u - 24.0 * ring as f32;
                    if rr < 30.0 { continue }
                    for (cx, a, col) in [(sx, 1.0, ACCENT), (2.0 * wx - sx, back, WARN)] {
                        let v = say * a * a.sqrt() * (1.0 - 0.18 * ring as f32) * smooth((2.6 * REACH - u) / 0.4) * (260.0 / (260.0 + rr)).powf(0.35);
                        let q: Vec<[f32; 3]> = (0..=240).map(|i| { let a = i as f32 / 240.0 * TAU; [cx + rr * a.cos(), sy + rr * a.sin(), 0.0] }).collect();
                        for s in q.windows(2) { if s.iter().all(|p| p[0] < wx && p[0] > sx + 18.0 && p[1] > high && p[1] < foot) { b.line3(&px, s[0], s[1], 3.6 - 0.4 * ring as f32, al(hot(col, 2.4), v), al(hot(col, 2.4), v), 0.85) } }
                    }
                }
                // one bit of it, followed like a ball: out, off the wall at the same angle, and on
                let hit = [wx, sy - 118.0];
                let g = u / REACH;
                let leg = |a: [f32; 2], b: [f32; 2], u: f32| [mix(a[0], b[0], u), mix(a[1], b[1], u)];
                let (from, end) = ([sx + 14.0, sy], [sx + 14.0, sy - 236.0]);
                let v = say * smooth((2.6 * REACH - u) / 0.4);
                let e = leg(from, hit, g.min(1.0));
                h.line(from, e, 4.0, al(ACCENT, v));
                if g > 1.0 { let e = leg(hit, end, (g - 1.0).min(1.0)); h.line(hit, e, 1.0 + 3.0 * back, al(WARN, v * (0.3 + 0.7 * back))); self.dot(&mut h, e[0], e[1], 5.0 + 8.0 * back, al(WARN, v)) }
                else { self.dot(&mut h, e[0], e[1], 13.0, al(ACCENT, v)) }
            }
        }
        // ---- a steady note and its echo, and what the two add up to
        let still = sing;
        if still > 0.002 {
            let (x0, wx, lam) = (536.0f32, 1360.0f32, 412.0f32);
            let sp = (wx - x0) / FAR;
            let t0 = steady().0;
            let u = (t - t0).max(0.0);
            let e2 = after(t, "d2", 0.0, 0.8);
            h.text(fl, LIGHT, 42, wx + 80.0, 330.0, 0.0, "Hard wall", al(TEXT, still));
            let out = |x: f32| { let s = sp * u - (x - x0); if s > 0.0 { (TAU * s / lam).sin() * smooth(s / 60.0) } else { 0.0 } };
            let ret = |x: f32| { let s = sp * u - (2.0 * wx - x0 - x); if s > 0.0 { 0.92 * (TAU * s / lam).sin() * smooth(s / 60.0) } else { 0.0 } };
            let xs: Vec<f32> = (0..=240).map(|i| x0 + (wx - x0) * i as f32 / 240.0).collect();
            let rows: [(f32, &str, Rgba, f32, &dyn Fn(f32) -> f32); 3] = [(200.0, "Going out", ACCENT, still, &out), (325.0, "Echo", WARN, still * smooth((u - FAR + 0.3) / 0.5), &ret), (585.0, "Both together", TEXT, still * e2, &|x| out(x) + ret(x))];
            // how far the sum ever swings at each place: still, while the wave inside it moves
            let swing = |x: f32| 50.0 * (1.0 + 0.92f32.powi(2) + 1.84 * (2.0 * TAU * (wx - x) / lam).cos()).sqrt();
            for s in xs.windows(2) { let c = al(hot(WARN, 0.20), still * e2); b.quad3(&px, [[s[0], 585.0 - swing(s[0]), 0.0], [s[1], 585.0 - swing(s[1]), 0.0], [s[0], 585.0 + swing(s[0]), 0.0], [s[1], 585.0 + swing(s[1]), 0.0]], [c; 4], 0.0) }
            for (yc, name, col, v, f) in rows {
                if v < 0.002 { continue }
                h.text(fl, MED, 30, 430.0 - fl.width(MED, 30, 0.0, name), yc + 10.0, 0.0, name, al(col, v));
                h.rect(x0, yc, wx - x0, 1.0, al(GRID, v));
                let q: Vec<[f32; 3]> = xs.iter().map(|x| [*x, yc - 50.0 * f(*x), 0.0]).collect();
                b.poly3(&px, &q, 5.0, al(hot(col, 1.8), v), 0.4);
            }
            let m = still * after(t, "d2", 1.6, 0.7);
            for k in 0..4 { let x = wx - lam * (0.25 + 0.5 * k as f32); self.dot(&mut h, x, 585.0, 9.0, al(SKY, m)); self.centre(&mut h, MED, 30, x, 752.0, "Dead", al(SKY, m)); h.line([x, 607.0], [x, 716.0], 3.0, al(SKY, m)) }
            for k in 1..4 { self.centre(&mut h, MED, 30, wx - lam * 0.5 * k as f32, 752.0, "Loud", al(WARN, m)) }
            // how tall: one wave alone, then the two together
            let m = still * after(t, "d3", 0.3, 0.7);
            for (y, a, s, c) in [(200.0f32, 50.0f32, "1\u{00d7}", ACCENT), (585.0, 96.0, "about 2\u{00d7}", WARN)] {
                let x = wx - lam;
                h.line([x, y - a], [x, y + a], 4.0, al(c, m));
                for d in [-1.0, 1.0] { h.line([x - 16.0, y + d * a], [x + 16.0, y + d * a], 4.0, al(c, m)) }
                let w = fl.width(LIGHT, 42, 0.0, s);
                h.rect(x + 18.0, y - 26.0, w + 20.0, 50.0, al(DARK, 0.8 * m));
                h.text(fl, LIGHT, 42, x + 28.0, y + 15.0, 0.0, s, al(c, m));
            }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Slowed down", al(SOFT, 0.9 * still));
        }
        // ---- a clap in an empty room and in a furnished one
        let two = span(t, "c4", "c4");
        if two > 0.002 {
            let (w, hh, y0) = (660.0f32, 430.0f32, 260.0f32);
            for (k, (x0, name, col)) in [(200.0f32, "Empty room", WARN), (1060.0, "Furnished room", SKY)].into_iter().enumerate() {
                h.text(fl, LIGHT, 42, x0, y0 - 62.0, 0.0, name, al(col, two));
                let u = t - clap(k);
                let (cx, cy) = (x0 + 282.0, y0 + 178.0);
                let apart = if u < 0.0 { smooth((-u - 0.02) / 0.25).min(1.0) } else { smooth((u - 0.12) / 0.4) };
                body::draw(&mut b, &self.set["claps"].cam, [[-2.75f32, 1.55][k], 0.0, 0.89], Pose::Clap(apart), -FRAC_PI_2, two, 0.0, cool, warm);
                if u >= 0.0 { b.glow3(&px, [cx, cy, 0.0], 60.0, al(hot(TEXT, 3.5), two * (-u / 0.35).exp())) }
                if u < 0.0 { continue }
                for i in 0..72 {
                    let a = (i as f32 + 0.37) / 72.0 * TAU;
                    // straight on through mirrored rooms, folded back into this one
                    let fold = |p: f32, l: f32| { let c = (p / l).floor(); let f = p - c * l; (if (c as i32).rem_euclid(2) == 0 { f } else { l - f }, c.abs()) };
                    let (m, d) = (12.0, 1500.0 * u);
                    let (x, nx) = fold(282.0 - m + a.cos() * d, w - 2.0 * m);
                    let (y, ny) = fold(178.0 - m + a.sin() * d, hh - 2.0 * m);
                    let left = ROOMS[k].powf(nx + ny);
                    if left > 0.02 { let c = [x0 + m + x, y0 + m + y, 0.0]; b.glow3(&px, c, 4.0 + 6.0 * left.sqrt(), al(hot(col, 3.2), two * left.sqrt() * (0.25 + 0.75 * smooth(u / 0.7)))) }
                }
            }
        }
        if say.max(two) > 0.002 { top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Slowed down", al(SOFT, 0.9 * say.max(two))) }

        // ---- phase: one wave, first moving past somebody, then held still while they walk along it
        let ph = span(t, "ph1", "ph2");
        if ph > 0.002 {
            let (spk, wall, lam, yc) = (372.0f32, 1600.0f32, LAMBDA * 180.0, 640.0f32);
            let stop = at("ph2").0;
            let walk = |t: f32| mix(1040.0, 1320.0, smooth((t - stop - 1.4) / 2.8));
            let me = walk(t);
            let go = (walk(t + 0.05) - walk(t - 0.05)) / 18.0;
            let left = (stop - t).max(0.0);
            let run = (1040.0 - spk) / lam - 0.42 * left * left / (left + 0.6);
            let cyc = |x: f32| (x - spk) / lam - run;
            let push = |x: f32| (TAU * cyc(x)).cos();
            let still = after(t, "ph2", 0.0, 0.5) * ph;
            for y in [262.0, 294.0, 340.0] { b.glow3(&px, [spk + 8.0, y, 0.0], 34.0, al(hot(ACCENT, 1.6), ph * (0.35 + 0.65 * push(spk).max(0.0)))) }
            let q = |i: i32| { let u = i as f32 / 120.0; let x = mix(spk + 12.0, me - 22.0, u); ([x, mix(262.0, 143.0, u), 0.0], 0.3 + 3.2 * (0.5 + 0.5 * push(x)).powi(2)) };
            for i in 0..120 { let (m, n) = (q(i), q(i + 1)); b.line3(&px, m.0, n.0, 4.5, al(hot(ACCENT, m.1), ph), al(hot(ACCENT, n.1), ph), 0.8) }
            let pose = Pose::Walk(me / 180.0 * TAU / body::STRIDE, smooth(go.abs() / 0.4));
            let turned = smooth((t - stop - 0.9) / 0.5) - smooth((t - stop - 4.2) / 0.5);
            body::draw(&mut b, &self.set["one"].cam, [(me - 960.0) / 180.0, 0.0, 0.89], pose, FRAC_PI_2 * (1.0 - 2.0 * turned), ph, push(me).max(0.0) * 0.8, cool, warm);
            // the wave under the room, and the spot on it where the listener is
            h.rect(spk, yc, wall - spk, 1.0, al(GRID, ph));
            let p: Vec<[f32; 3]> = (0..=300).map(|i| { let x = mix(spk, wall, i as f32 / 300.0); [x, yc - 74.0 * push(x), 0.0] }).collect();
            b.poly3(&px, &p, 5.0, al(hot(ACCENT, 2.2), ph), 0.5);
            for (s, y, c) in [("Push", yc - 64.0, WARN), ("Pull", yc + 84.0, SKY)] { h.text(fl, MED, 30, 330.0 - fl.width(MED, 30, 0.0, s), y, 0.0, s, al(c, ph)) }
            let at_me = if push(me) > 0.0 { WARN } else { SKY };
            let mut y = 456.0;
            while y < yc - 74.0 * push(me) - 14.0 { h.rect(me - 1.0, y, 2.0, 8.0, al(TEXT, 0.6 * ph)); y += 14.0 }
            self.dot(&mut h, me, yc - 74.0 * push(me), 12.0, al(at_me, ph));
            // one full cycle, peak to peak
            let (a, e) = (1040.0 - lam, 1040.0);
            for x in [a, e] { h.rect(x - 1.0, yc + 100.0, 2.0, 22.0, al(SOFT, still)) }
            h.rect(a, yc + 110.0, lam, 2.0, al(SOFT, still));
            self.centre(&mut h, MED, 26, (a + e) * 0.5, yc + 150.0, "One full cycle: 3.1 m", al(SOFT, still));
            // the same thing as a dial: once round is one cycle, straight up is a push
            let (cx, cy, rr) = (1730.0f32, yc, 76.0f32);
            let ring: Vec<[f32; 3]> = (0..=80).map(|i| { let a = i as f32 / 80.0 * TAU; [cx + rr * a.cos(), cy + rr * a.sin(), 0.0] }).collect();
            b.poly3(&px, &ring, 3.0, al(hot(SOFT, 0.9), ph), 0.4);
            let a = -TAU * cyc(me);
            let tip = [cx + rr * a.sin(), cy - rr * a.cos()];
            h.line([cx, cy], tip, 5.0, al(at_me, ph));
            self.dot(&mut h, tip[0], tip[1], 11.0, al(at_me, ph));
            self.centre(&mut h, LIGHT, 42, cx, cy + 140.0, "Phase", al(TEXT, ph));
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, if t < stop { "One note, 110 Hz, slowed down" } else { "The same note, frozen in time" }, al(SOFT, 0.9 * ph));
        }

        // ---- one note and one echo: the waves at the listener, and their sum, which is what plays
        let one = span(t, "b1", "b4");
        if one > 0.002 {
            let beat = thump(t);
            let (e2, e3) = (after(t, "b2", 0.0, 0.8), after(t, "b3", 0.0, 0.8));
            let (wall, spk) = (1600.0f32, 372.0f32);
            let me = wall - to_wall(t) * 180.0;
            let heard = level(t, &self.map, self.loud_x, self.quiet_x);
            let c = &self.set["one"].cam;
            for y in [262.0, 294.0, 340.0] { b.glow3(&px, [spk + 8.0, y, 0.0], 34.0, al(hot(ACCENT, 1.6), one * beat)) }
            let go = to_wall(t - 0.05) - to_wall(t + 0.05);
            let away = smooth((t - at("b4").0 - 0.7) / 0.5); // turns from the speaker to the wall, and walks
            let pose = Pose::Walk(me / 180.0 * TAU / body::STRIDE, smooth(go * 10.0 / 0.4));
            body::draw(&mut b, c, [(me - 960.0) / 180.0, 0.0, 0.89], pose, FRAC_PI_2 * (1.0 - 2.0 * away), one, heard * beat, cool, warm);
            for k in 1..=3 {
                // rings round the head: how many, how wide and how bright all say how loud it is
                let a = (heard * 3.0 - k as f32 + 1.0).clamp(0.0, 1.0) * beat * one;
                let rr = 26.0 + (14.0 + 6.0 * heard) * k as f32;
                let q: Vec<[f32; 3]> = (0..=64).map(|i| { let a = i as f32 / 64.0 * TAU; [me + a.cos() * rr, 139.0 + a.sin() * rr, 0.0] }).collect();
                if a > 0.01 { b.poly3(&px, &q, 3.5, al(hot(WARN, 2.6), a), 0.8) }
            }
            // the two ways to the listener; bright dashes run along them
            let mut way = |pts: &[[f32; 2]], col: Rgba, v: f32| {
                let mut run = 0.0;
                for s in pts.windows(2) {
                    let d = dist(s[0], s[1]);
                    let mut a = 0.0;
                    while a < d {
                        let e = (a + 8.0).min(d);
                        let at_ = |z: f32| [mix(s[0][0], s[1][0], z / d), mix(s[0][1], s[1][1], z / d), 0.0];
                        let k = 0.5 + 0.5 * (TAU * ((run + a) / 90.0 - t * 1.6)).cos();
                        b.line3(&px, at_(a), at_(e), 4.0, al(hot(col, 0.5 + 3.4 * k * k), v), al(hot(col, 0.5 + 3.4 * k * k), v), 0.8);
                        a = e;
                    }
                    run += d;
                }
            };
            let only_echo = e2 * (1.0 - e3);
            way(&[[spk + 12.0, 262.0], [me - 22.0, 143.0]], ACCENT, one * (1.0 - 0.75 * only_echo));
            // off the wall at the angle it came in
            let far = 2.0 * wall - me;
            let hit = 262.0 - 123.0 * (wall - spk) / (far - spk);
            way(&[[spk + 12.0, 262.0], [wall, hit], [me + 20.0, 145.0]], WARN, one * e2);
            // the waves, held still so they can be compared
            let (x0, x1, cyc) = (640.0, 1550.0, 3.0);
            let n = 240;
            let rows: [(f32, &str, Rgba, f32); 3] = [(545.0, "From the speaker", ACCENT, one * (1.0 - 0.75 * only_echo)), (645.0, "Echo", WARN, one * e2), (772.0, "What you hear", TEXT, one * e3)];
            let y = |r: usize, u: f32| { let a = TAU * cyc * u; match r { 0 => a.sin(), 1 => ECHO * (a - TAU * late(t)).sin(), _ => a.sin() + ECHO * (a - TAU * late(t)).sin() } };
            for k in 0..3 { let x = x0 + (x1 - x0) * (k as f32 + 0.25) / cyc; for d in 0..26 { h.rect(x, 494.0 + d as f32 * 14.0, 2.0, 8.0, al(SOFT, 0.35 * one * e2)) } }
            for (k, (yc, name, col, v)) in rows.iter().enumerate() {
                if *v < 0.002 { continue }
                h.rect(x0, *yc, x1 - x0, 1.0, al(GRID, *v));
                let q: Vec<[f32; 3]> = (0..=n).map(|i| { let u = i as f32 / n as f32; [x0 + (x1 - x0) * u, yc - 44.0 * y(k, u), 0.0] }).collect();
                if k == 2 { for s in q.windows(2) { let f = al(hot(TEXT, 0.10 + 0.25 * beat), *v); b.quad3(&px, [[s[0][0], *yc, 0.0], s[0], [s[1][0], *yc, 0.0], s[1]], [f; 4], 0.0) } }
                b.poly3(&px, &q, 5.0, al(hot(*col, 1.2 + 1.8 * beat), *v), 0.4);
                h.text(fl, MED, 30, 290.0, yc + 10.0, 0.0, name, al(*col, *v));
            }
            let out = smooth((t - at("b4").0 - 3.5) / 0.8);
            for (s, a, col) in [("In phase", (1.0 - after(t, "b4", 1.1, 0.5)) * after(t, "b3", 0.6, 0.6), ACCENT), ("Out of phase", out, SKY)] { h.text(fl, LIGHT, 42, 1585.0, 660.0, 0.0, s, al(col, one * a)) }
            for (s, a) in [("Loud", (1.0 - after(t, "b4", 1.1, 0.5)) * after(t, "b3", 0.6, 0.6)), ("Quiet", out)] { h.text(fl, LIGHT, 42, 1585.0, 786.0, 0.0, s, al(TEXT, one * a)) }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "One speaker, one wall", al(SOFT, 0.9 * one));
        }

        // ---- eight notes
        let ea = span(t, "n1", "n3");
        let eb = span(t, "e1", "e2");
        if ea.max(eb) > 0.002 {
            let v = ea.max(eb);
            let base = 760.0;
            let hz = |db: f32| ((db + 48.0) * 15.5).max(6.0);
            let dry = self.s.note_db[0].iter().sum::<f32>() / 8.0;
            let turn = |id: &str, k: usize| smooth((t - at(id).0 - LEAD - k as f32 * NOTE) / 0.18);
            for k in 0..8 {
                let x = 390.0 + k as f32 * 163.0;
                let (lvl, col, play) = if eb > ea {
                    let u = turn("e1b", k);
                    (mix(self.s.note_db[1][k], self.s.note_db[2][k], u), mixc(WARN, ACCENT, u), if t < at("e1b").0 { "e1" } else { "e1b" })
                } else {
                    let (u1, u2) = (turn("n1", k), turn("n2", k));
                    (mix(-48.0, mix(dry, self.s.note_db[1][k], u2), u1), mixc(ACCENT, WARN, u2), if t < at("n2").0 { "n1" } else { "n2" })
                };
                let u = t - at(play).0 - LEAD - k as f32 * NOTE;
                let ring = smooth(u / 0.03) * (1.0 - smooth((u - 0.6) / 0.3));
                let top = base - hz(lvl);
                let c0 = al(hot(col, 0.25 + 0.4 * ring), v);
                let c1 = al(hot(col, 0.9 + 2.2 * ring), v);
                b.quad3(&px, [[x - 50.0, base, 0.0], [x + 50.0, base, 0.0], [x - 50.0, top, 0.0], [x + 50.0, top, 0.0]], [c0, c0, c1, c1], 0.2);
                b.line3(&px, [x - 50.0, top, 0.0], [x + 50.0, top, 0.0], 5.0, al(hot(col, 2.0 + 4.0 * ring), v), al(hot(col, 2.0 + 4.0 * ring), v), 0.5);
            }
            h.rect(320.0, base, 1290.0, 2.0, al(GRID, v));
            // where the notes were as played
            let y = base - hz(dry);
            let lv = v * if eb > ea { 1.0 } else { after(t, "n2", 0.0, 0.8) };
            for i in 0..43 { h.rect(320.0 + i as f32 * 30.0, y, 16.0, 2.0, al(SOFT, 0.7 * lv)) }
            h.text(fl, REG, 24, 1626.0, y + 8.0, 0.0, "As played", al(SOFT, lv));
            h.text(fl, REG, 24, 320.0, base + 38.0, 0.0, "Lower notes", al(SOFT, v));
            let s = "Higher notes";
            h.text(fl, REG, 24, 1610.0 - fl.width(REG, 24, 0.0, s), base + 38.0, 0.0, s, al(SOFT, v));
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, if t < at("n2").0 - 0.4 { "Straight from the recording" } else if eb > ea { "One speaker, main seat. Amber: measured room. Teal: corrected (calculated)." } else { "One speaker, main seat" }, al(SOFT, 0.9 * v));
        }

        // ---- the note that will not stop
        // ---- why a note hangs around: what each bounce leaves, then a note that fits between the walls
        let why = span(t, "w1", "w3");
        if why > 0.002 {
            let (x0, x1) = (440.0f32, 1480.0f32);
            let two = after(t, "w3", -0.5, 0.6);
            let one = why * (1.0 - two);
            let two = why * two;
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Two walls, slowed down", al(SOFT, 0.9 * why));
            let u = t - bounce0();
            for (k, (yc, name, col)) in [(320.0, "High note", SKY), (620.0, "Deep bass", WARN)].into_iter().enumerate() {
                if one < 0.002 { break }
                h.text(fl, LIGHT, 42, 100.0, yc + 14.0, 0.0, name, al(col, one));
                let hop = (u / CROSS).max(0.0);
                let left = KEEP[k].powi(hop as i32);
                // the last few crossings, each drawn as strong as the sound was on it, a little lower each time
                let at_ = |s: f32| { let f = s.rem_euclid(2.0); mix(x0 + 14.0, x1 - 14.0, if f < 1.0 { f } else { 2.0 - f }) };
                let y = |n: i32| yc - 88.0 + 22.0 * (n % 9) as f32;
                let now = hop as i32;
                for n in (now - 8).max(now / 9 * 9)..=now {
                    let (a, e) = (at_(n as f32), if n == now { at_(hop) } else { at_(n as f32 + 1.0) });
                    let v = KEEP[k].powi(n);
                    if u > 0.0 { h.line([a, y(n)], [e, y(n)], 2.0 + 8.0 * v, al(col, one * (0.12 + 0.88 * v))) }
                }
                self.dot(&mut h, at_(hop), y(now), 5.0 + 11.0 * left, al(col, one * (0.25 + 0.75 * left)));
                h.text(fl, REG, 24, 1550.0, yc - 34.0, 0.0, "What\u{2019}s left", al(SOFT, one));
                h.rect(1550.0, yc - 14.0, 300.0, 28.0, al(GRID, one));
                h.rect(1550.0, yc - 14.0, 300.0 * left, 28.0, al(col, one));
            }
            // each point adds up every bounce that has reached it; nothing here is drawn by hand
            let u = t - fits0();
            for (yc, name, half, col) in [(320.0, "Fits", 1.0f32, WARN), (620.0, "Doesn\u{2019}t fit", 1.5, SKY)] {
                if two < 0.002 { break }
                h.text(fl, LIGHT, 42, 100.0, yc + 14.0, 0.0, name, al(col, two));
                h.rect(x0, yc, x1 - x0, 1.0, al(GRID, two));
                let play = |s: f32| if s < 0.0 || s > FITS { 0.0 } else { (TAU * 2.0 * half * s).sin() * smooth(s / 0.15) * smooth((FITS - s) / 0.15) };
                let q: Vec<[f32; 3]> = (0..=160).map(|i| {
                    let x = i as f32 / 160.0;
                    let p: f32 = (0..60).map(|m| { let m = m as f32; KEEP[1].powf(2.0 * m) * play(u - (2.0 * m + x) / 4.0) + KEEP[1].powf(2.0 * m + 1.0) * play(u - (2.0 * m + 2.0 - x) / 4.0) }).sum();
                    [x0 + (x1 - x0) * x, yc - 18.0 * p, 0.0]
                }).collect();
                for s in q.windows(2) { let f = al(hot(col, 0.22), two); b.quad3(&px, [[s[0][0], yc, 0.0], s[0], [s[1][0], yc, 0.0], s[1]], [f; 4], 0.0) }
                b.poly3(&px, &q, 5.0, al(hot(col, 1.8), two), 0.3);
            }
            let s = if u < 0.0 { "" } else if u < FITS { "Note playing" } else { "Note stopped" };
            h.text(fl, LIGHT, 42, 1570.0, 484.0, 0.0, s, al(TEXT, two));
        }

        let (ra, rb) = (span(t, "r2", "r2"), span(t, "f5", "f5"));
        if ra.max(rb) > 0.002 {
            let v = ra.max(rb);
            let (x0, x1, y0, y1) = (330.0, 1590.0, 190.0, 720.0);
            let xs = |s: f32| x0 + (x1 - x0) * s / 0.9;
            let ys = |db: f32| y0 + (y1 - y0) * (-db / 60.0).clamp(0.0, 1.0);
            for s in 0..4 {
                let q = s as f32 * 0.25;
                h.rect(xs(q), y0, 1.0, y1 - y0, al(GRID, 0.8 * v));
                self.centre(&mut h, REG, 24, xs(q), y1 + 38.0, &if s == 0 { "Note stops".to_string() } else { format!("{q} s") }, al(SOFT, v));
            }
            h.rect(x0, y1, x1 - x0, 2.0, al(GRID, v));
            h.text(fl, REG, 24, 130.0, y0 + 14.0, 0.0, "Loud", al(SOFT, v));
            h.text(fl, REG, 24, 130.0, y1 + 6.0, 0.0, "Faded away", al(SOFT, v));
            // the measured fall itself, drawn as fast as it happens
            let mut fade = |col: Rgba, u: f32, y: &[f32], lab: &str, at: usize, up: f32| {
                let n = ((u / 0.005) as usize).min(y.len());
                let p: Vec<[f32; 3]> = y[..n].iter().enumerate().map(|(i, d)| [xs(i as f32 * 0.005), ys(d.min(0.0)), 0.0]).collect();
                if p.len() < 2 { return }
                for s in p.windows(2) {
                    let c = al(hot(col, 0.13), v);
                    b.quad3(&px, [[s[0][0], y1, 0.0], [s[1][0], y1, 0.0], s[0], s[1]], [al(c, 0.1), al(c, 0.1), c, c], 0.0);
                }
                b.poly3(&px, &p, 5.0, al(hot(col, 2.4), v), 0.5);
                if n < y.len() { self.dot(&mut h, p[n - 1][0], p[n - 1][1], 11.0, al(col, v)) }
                if at > 0 { h.text(fl, LIGHT, 42, xs(at as f32 * 0.005) + 24.0, ys(y[at].min(0.0)) - up, 0.0, lab, al(col, v * smooth((u - at as f32 * 0.005) / 0.3))) }
            };
            let f = &self.s.fades;
            if ra > rb { fade(WARN, t - stops()[0], &f[0], "Low note, 50 Hz", 70, 26.0); fade(ACCENT, t - stops()[1], &f[1], "Higher note, 294 Hz", 14, 0.0) }
            else {
                fade(WARN, 9.0, &f[2], "", 0, 0.0);
                fade(ACCENT, (t - at("f5").0 - 1.6) * 0.5, &f[3], "", 0, 0.0);
                h.text(fl, LIGHT, 42, 1080.0, 300.0, 0.0, "Before", al(WARN, v));
                h.text(fl, LIGHT, 42, 1080.0, 360.0, 0.0, "After correction", al(ACCENT, v * after(t, "f5", 1.6, 0.4)));
            }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, if rb > ra { "85 Hz, right speaker, main seat. Amber: measured. Teal: calculated." } else { "Measured: left speaker, main seat" }, al(SOFT, 0.9 * v));
        }

        // ---- what the ringing filter is made to do (modal.py): the same note, given a shorter fade
        let cut = span(t, "f5b", "f5b");
        if cut > 0.002 {
            let (x0, x1, y) = (330.0f32, 1590.0f32, 455.0);
            let go = |d: f32| ((t - at("f5b").0 - d) / 2.4).clamp(0.0, 1.0);
            h.rect(x0, y, x1 - x0, 1.0, al(GRID, cut));
            h.rect(x0, y - 265.0, 1.0, 530.0, al(GRID, 0.8 * cut));
            self.centre(&mut h, REG, 24, x0, y + 303.0, "Note stops", al(SOFT, cut));
            for (len, d, col, lab, lx, ly) in [(1.0f32, 0.3, WARN, "Without the filter", 640.0, 270.0), (0.4, 2.2, ACCENT, "With the filter", 640.0, 660.0)] {
                let u = go(d);
                let f = |i: usize| { let q = i as f32 / 600.0; (x0 + (x1 - x0) * q, 250.0 * (-5.0 * q / len).exp(), (q * 14.0 * std::f32::consts::TAU).sin()) };
                let n = (600.0 * u) as usize;
                let k = if col == WARN { 1.0 - 0.55 * smooth(go(2.2) / 0.3) } else { 1.0 };
                let p: Vec<[f32; 3]> = (0..=n).map(|i| { let (x, a, s) = f(i); [x, y - a * s, 0.0] }).collect();
                b.poly3(&px, &p, 4.5, al(hot(col, 2.2), cut * k), 0.5);
                h.text(fl, LIGHT, 42, lx, ly, 0.0, lab, al(col, cut * smooth(u / 0.2)));
            }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "What the filter is made to do. A drawing, not a measurement.", al(SOFT, 0.9 * cut));
        }

        // ---- a microphone, before there is anything to plot
        let mic = win(t, at("m0").0 - 0.5, at("m1").0 + 0.9, 0.7);
        if mic > 0.002 {
            let c = &self.set["mic"].cam;
            for k in 0..5 {
                let u = ((t - at("m0").0) * 0.32 + k as f32 / 5.0).fract();
                let r = 2.9 * u;
                self.ring(&mut b, c, [-1.65, -0.72], 1.15, r, 3.4, al(hot(ACCENT, 2.6), mic * smooth(u / 0.15) * (1.0 - smooth((u - 0.7) / 0.3))));
            }
            let q = c.px([0.0, -3.0, 1.33]).unwrap();
            let u = ((t - at("m0").0) * 1.6).fract();
            b.glow3(&px, [q[0], q[1], 0.0], 60.0, al(hot(ACCENT, 2.2), mic * (1.0 - u)));
        }

        // ---- the chart
        let ch = (span(t, "m1", "f4") * smooth((t - at("m1").0 - 1.0) / 0.8)).max(span(t, "f6", "f6")) * (1.0 - titled(t));
        if ch > 0.002 {
            let r = &self.r;
            self.axes(&mut h, ch);
            let sw = ((t - at("m1").0 - LEAD) / SWEEP).clamp(0.0, 1.0);
            let two = after(t, "m4", 0.8, 1.7);
            let three = after(t, "m4", 2.9, 1.7);
            let one = after(t, "f1", -1.4, 1.0); // the seats become one line
            let cols = [ACCENT, BLUE, hex(0xB78CF0)];
            let dim = (1.0 - one) * ch;
            if dim > 0.002 {
                let spread = |i: usize| { let q: Vec<f32> = r.seats.iter().map(|s| s[i]).collect(); (q.iter().cloned().fold(f32::MAX, f32::min), q.iter().cloned().fold(f32::MIN, f32::max)) };
                let (ag, dis) = (after(t, "m5", 0.0, 1.0), after(t, "m6", 0.0, 1.0));
                if ag > 0.0 {
                    let w = |i: usize| { let s = spread(i); smooth((s.1 - s.0 - 3.0) / 3.5) };
                    self.fill(&mut b, &|i| spread(i).0, &|i| spread(i).1, &|i| { let k = w(i); mixc(al(hot(ACCENT, 0.75), 0.75 * ag * dim * (1.0 - 0.75 * dis)), al(hot(DANGER, 0.95), 0.85 * dis * dim), k) });
                }
                if three > 0.0 { self.curve(&mut b, &|i| r.seats[2][i], three, 3.5, al(cols[2], dim), 1.6) }
                if two > 0.0 { self.curve(&mut b, &|i| r.seats[1][i], two, 3.5, al(cols[1], dim), 1.8) }
                if sw > 0.0 {
                    self.curve(&mut b, &|i| r.seats[0][i], sw, 4.5, al(cols[0], dim), 2.2);
                    if sw < 1.0 { let i = (sw * (r.f.len() - 1) as f32) as usize; self.dot(&mut h, fx(r.f[i]), fy(r.seats[0][i]), 11.0, al(ACCENT, ch)) }
                }
                for (k, u) in [1.0, two, three].iter().enumerate() {
                    let x = 1330.0 + k as f32 * 150.0;
                    h.disc(x, 54.0, 7.0, al(cols[k], u * dim));
                    h.text(fl, REG, 24, x + 16.0, 62.0, 0.0, ["Seat 1", "Seat 2", "Seat 3"][k], al(SOFT, u * dim));
                }
                // bumps and dips, pointed at on the main seat's line
                let pt = win(t, at("m3").0, at("m3").1, 0.6) * dim;
                if pt > 0.002 { for (f, up) in [(92.0, true), (290.0, true), (184.0, false), (3000.0, false)] {
                    let i = r.f.iter().position(|q| *q >= f).unwrap();
                    let (mut j, s) = (i, &r.seats[0]);
                    for q in i.saturating_sub(12)..(i + 12).min(s.len()) { if (s[q] > s[j]) == up && s[q] != s[j] { j = q } }
                    let (x, y, d) = (fx(r.f[j]), fy(s[j]), if up { -1.0 } else { 1.0 });
                    let c = if up { WARN } else { SKY };
                    self.dot(&mut h, x, y, 9.0, al(c, pt));
                    h.line([x, y + d * 20.0], [x, y + d * 52.0], 3.0, al(c, pt));
                    let ty = y + d * if up { 64.0 } else { 86.0 };
                    self.centre(&mut h, MED, 30, x, ty, if up { "Too loud" } else { "Too quiet" }, al(c, pt));
                } }
                top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Left speaker, measured", al(SOFT, 0.9 * dim));
            }
            if one > 0.0 {
                let v = one * ch;
                let (cut, lift) = (after(t, "f2", 0.6, 2.0), after(t, "f3", 0.6, 2.0));
                let d = |i: usize| r.pred[i] - r.mean[i];
                let now = |i: usize| r.mean[i] + d(i).min(0.0) * cut + d(i).max(0.0) * lift;
                let (fc, fl_) = (win(t, at("f2").0, at("f2").1, 0.6), win(t, at("f3").0, at("f3").1, 0.6));
                self.fill(&mut b, &|i| now(i), &|i| r.mean[i], &|i| if d(i) < 0.0 { al(hot(WARN, 0.8), fc * v) } else { al(hot(BLUE, 0.9), fl_ * v) });
                self.curve(&mut b, &|i| r.mean[i], 1.0, 2.5, al(SOFT, v * 0.55 * cut), 0.5);
                let ts = after(t, "f1", 1.2, 2.2);
                let n = r.f.len();
                for i in (0..n - 1).step_by(8) { if (i as f32) < ts * n as f32 { let j = (i + 4).min(n - 1); h.line([fx(r.f[i]), fy(r.target[i])], [fx(r.f[j]), fy(r.target[j])], 3.0, al(TEXT, 0.9 * v)) } }
                self.curve(&mut b, &now, 1.0, 5.0, al(ACCENT, v), 2.2);
                self.centre(&mut h, REG, 24, fx(48.0), fy(r.target[60]) - 26.0, "The aim", al(TEXT, ts * v));
                let hole = win(t, at("f4").0, at("f4").1, 0.6) * v;
                if hole > 0.002 {
                    let lo = r.f.iter().position(|q| *q >= 165.0).unwrap();
                    let hi = r.f.iter().position(|q| *q >= 205.0).unwrap();
                    let j = (lo..hi).min_by(|a, c| r.mean[*a].total_cmp(&r.mean[*c])).unwrap();
                    let (x, ya, yb) = (fx(r.f[j]), fy(now(j)), fy(r.mean[j]));
                    // how far the bottom of the dip moved
                    let (c, bx) = (al(SKY, hole), x + 46.0);
                    for y in [ya, yb] { h.line([x + 14.0, y], [bx, y], 3.0, c); self.dot(&mut h, x, y, 8.0, c) }
                    h.line([bx, yb], [bx, ya + 4.0], 3.0, c);
                    h.poly(&[[bx - 9.0, ya + 16.0], [bx, ya + 4.0], [bx + 9.0, ya + 16.0]], 3.0, c);
                    h.text(fl, MED, 30, bx + 22.0, (ya + yb) * 0.5 + 11.0, 0.0, "Small lift", c);
                }
                let tr = win(t, at("f6").0, at("f6").1, 0.6) * ch;
                if tr > 0.002 { let c = al(hot(ACCENT, 0.014), tr); b.quad3(&px, [[fx(1000.0), 118.0, 0.0], [fx(16000.0), 118.0, 0.0], [fx(1000.0), 768.0, 0.0], [fx(16000.0), 768.0, 0.0]], [c; 4], 0.0) }
                // 343 m/s over the pitch: why a few centimetres matter up there and not down here
                for (f, w, d, c) in [(5000.0, "One 5000 Hz wave: 7 cm", 0.6, ACCENT), (75.0, "One 50 Hz wave: 7 m", 1.4, WARN)] { self.centre(&mut h, MED, 30, fx(f), 160.0, w, al(c, tr * after(t, "f6", d, 0.6))) }
                top.text(fl, REG, 24, 60.0, 106.0, 0.0, if cut > 0.0 { "Left speaker, three seats averaged. Bright line calculated after correction, grey line measured before." } else { "Left speaker, three seats averaged" }, al(SOFT, 0.9 * v));
            }
        }

        // ---- tuning: measure through the correction, correct part of what is left, measure again (tune.py)
        let tu = span(t, "t1", "t4");
        if tu > 0.002 {
            let r = &self.r;
            self.axes(&mut h, tu);
            let n = r.f.len();
            // an example of what a calculation can miss: a few broad differences and some fine ones, in dB
            let miss = |i: usize| { let o = r.f[i].log2(); let g = |c: f32, w: f32| (-((o - c) / w).powi(2)).exp();
                3.4 * g(6.7, 0.40) - 2.8 * g(8.1, 0.45) + 2.6 * g(9.6, 0.50) - 3.2 * g(11.3, 0.60) + 2.4 * g(12.8, 0.45) + 0.35 * (o * 9.0).sin() };
            let [c0, c1] = checks();
            let (s0, s1) = (((t - c0) / SWEEP).clamp(0.0, 1.0), ((t - c1) / SWEEP).clamp(0.0, 1.0));
            let fix = after(t, "t3", 2.8, 2.0);
            let first = |i: usize| r.pred[i] + miss(i);
            // as `refine_from_measured` does it: the smoothed distance to the aim, 3 dB at most, 70 % of it a round
            let adj: Vec<f32> = (0..n).map(|i| {
                let (a, e) = (i.saturating_sub(10), (i + 11).min(n));
                let d = (a..e).map(|j| r.target[j] - first(j)).sum::<f32>() / (e - a) as f32;
                0.7 * d.clamp(-3.0, 3.0) * smooth((r.f[i] - 50.0) / 20.0) * (1.0 - smooth((r.f[i] - 10500.0) / 2500.0))
            }).collect();
            let second = |i: usize| first(i) + adj[i] + 0.25 * (r.f[i].log2() * 14.0).sin();
            for i in (0..n - 1).step_by(8) { let j = (i + 4).min(n - 1); h.line([fx(r.f[i]), fy(r.target[i])], [fx(r.f[j]), fy(r.target[j])], 3.0, al(TEXT, 0.9 * tu)) }
            self.centre(&mut h, REG, 24, fx(48.0), fy(r.target[60]) - 26.0, "The aim", al(TEXT, tu));
            // what is still off, then how much of it goes
            let off = after(t, "t3", 0.3, 0.8) * (1.0 - smooth(s1 / 0.1)) * tu;
            if off > 0.002 { self.fill(&mut b, &|i| first(i) + adj[i] * fix, &|i| r.target[i], &|i| al(hot(WARN, 0.8), if (62.0..11000.0).contains(&r.f[i]) { 0.8 * off } else { 0.0 })) }
            // the calculated line steps back once there is something measured to look at
            let seen = smooth(s0 / 0.15);
            self.curve(&mut b, &|i| r.pred[i], 1.0, mix(5.0, 2.5, seen), al(mixc(ACCENT, SOFT, seen), mix(1.0, 0.65, seen) * tu), mix(2.2, 0.6, seen));
            if s0 > 0.0 {
                self.curve(&mut b, &first, s0, 4.5, al(WARN, tu * (1.0 - 0.80 * smooth(s1 / 0.2))), 2.0);
                if s0 < 1.0 { let i = (s0 * (n - 1) as f32) as usize; self.dot(&mut h, fx(r.f[i]), fy(first(i)), 11.0, al(WARN, tu)) }
            }
            if s1 > 0.0 {
                self.curve(&mut b, &second, s1, 5.0, al(ACCENT, tu), 2.4);
                if s1 < 1.0 { let i = (s1 * (n - 1) as f32) as usize; self.dot(&mut h, fx(r.f[i]), fy(second(i)), 11.0, al(ACCENT, tu)) }
            }
            for (k, (s, a, c)) in [("Calculated", 1.0, mixc(ACCENT, SOFT, seen)), ("Round 1", smooth(s0 / 0.1), WARN), ("Round 2", smooth(s1 / 0.1), ACCENT)].into_iter().enumerate() {
                let x = 1240.0 + 190.0 * k as f32;
                h.disc(x, 54.0, 7.0, al(c, a * tu));
                h.text(fl, REG, 24, x + 16.0, 62.0, 0.0, s, al(TEXT, a * tu));
            }
            self.centre(&mut h, MED, 30, fx(2400.0), 200.0, "Still off", al(WARN, off * (1.0 - fix)));
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "An example, not a measurement", al(SOFT, 0.9 * tu));
        }

        // ---- two speakers, one arrival
        let tm = span(t, "f7", "f7");
        if tm > 0.002 {
            let c = &self.set["pair"];
            b.behind = c.depth;
            let ear = EAR;
            let (l, r) = PAIR;
            let u = t - at("f7").0 - 1.0;
            let period = 3.9;
            let fixed = u >= period;
            let k = u.rem_euclid(period);
            let (dl, dr) = (dist(l, ear), dist(r, ear));
            let wait = if fixed { dr - dl } else { 0.0 };
            let mut got = 0.0f32;
            for (p, d, w, col) in [(l, dl, wait, ACCENT), (r, dr, 0.0, SKY)] {
                let g = k - w;
                if u < 0.0 || g < 0.0 { continue }
                let x = (g / d).clamp(0.0, 1.0);
                let e = [mix(p[0], ear[0], x), mix(p[1], ear[1], x)];
                let fd = tm * (1.0 - smooth((k - period + 0.5) / 0.4));
                self.ring(&mut b, &c.cam, [p[0] - RW * 0.5, -p[1]], 1.1, g, 3.0, al(hot(col, 1.8), 0.5 * fd * (1.0 - x)));
                b.line3(&c.cam, at3(p, 1.0), at3(e, 1.15), 5.0, al(hot(col, 2.0), 0.4 * fd), al(hot(col, 2.8), fd), 0.8);
                let a = if x >= 1.0 { got = got.max((-(g - d) / 0.4).exp()); (-(g - d) / 0.4).exp() } else { 1.0 };
                b.glow3(&c.cam, at3(e, 1.15), 0.2, al(hot(col, 7.0), a * fd));
            }
            body::draw(&mut b, &c.cam, [0.0, -3.07, 0.50], Pose::Sit, 0.0, tm, got, cool, warm);
            b.behind = 0;
            let s = if fixed { format!("Left speaker waits {:.1} ms", self.r.delay) } else { "Left speaker arrives first".into() };
            self.centre(&mut h, LIGHT, 42, 960.0, 126.0, &s, al(if fixed { ACCENT } else { WARN }, tm * smooth(u / 0.5)));
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Drawn larger than life, slowed down", al(SOFT, 0.9 * tm));
        }

        // ---- where the filter sits
        let pp = span(t, "p1", "p4");
        if pp > 0.002 {
            for (x, y, s) in [(360.0, 470.0, "Your music"), (960.0, 542.0, "Antinode"), (1560.0, 336.0, "Your speakers")] { self.centre(&mut h, MED, 30, x, y, s, al(TEXT, pp)) }
            let wave = |x: f32, amp: f32| 590.0 - 34.0 * amp * ((x * 0.031 - t * 3.0).sin() * 0.6 + (x * 0.083 - t * 5.0).sin() * 0.4);
            for (a, c, col) in [(410.0f32, 840.0f32, WARN), (1080.0, 1465.0, ACCENT)] {
                let end = |x: f32| smooth((x - a) / 60.0) * smooth((c - x) / 60.0);
                for i in 0..150 {
                    let q = |i: i32| { let x = a + (c - a) * i as f32 / 150.0; ([x, wave(x, end(x)), 0.0], end(x)) };
                    let (m, n) = (q(i), q(i + 1));
                    b.line3(&px, m.0, n.0, 4.0, al(hot(col, 2.6), pp * m.1), al(hot(col, 2.6), pp * n.1), 0.8);
                }
            }
            // the filter itself: what it does to each pitch
            let (n, y) = (self.r.f.len(), 370.0);
            let p: Vec<[f32; 3]> = (0..n).map(|i| [735.0 + 450.0 * i as f32 / (n - 1) as f32, y - (self.r.pred[i] - self.r.mean[i]) * 11.0, 0.0]).collect();
            h.rect(735.0, y, 450.0, 1.0, al(SOFT, 0.5 * pp));
            b.poly3(&px, &p, 4.0, al(hot(ACCENT, 3.0), pp), 0.8);
            for x in [735.0, 1185.0] { b.line3(&px, [960.0 + (x - 960.0) * 0.4, 505.0, 0.0], [x, y + 90.0, 0.0], 1.5, al(hot(ACCENT, 0.8), 0.0), al(hot(ACCENT, 0.8), 0.5 * pp), 0.8) }
        }

        // ---- how long it all takes, next to one frame of a film (README: 16 ms analog direct, 42 ms optical)
        let quick = span(t, "p3", "p3");
        if quick > 0.002 {
            let ms = |m: f32| m * 15.0;
            for (y, m, s, c, d) in [(746.0, 1000.0 / 24.0, "One frame of film: 42 ms", SOFT, 0.3), (812.0, 16.0, "Antinode: 16 ms", ACCENT, 1.5)] {
                h.rect(600.0, y, ms(m) * after(t, "p3", d, 1.0), 16.0, al(c, quick));
                h.text(fl, MED, 30, 600.0, y + 48.0, 0.0, s, al(TEXT, quick * after(t, "p3", d, 0.6)));
            }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "From input to output, analog input. The optical input takes 42 ms.", al(SOFT, 0.9 * quick));
        }

        // ---- the two settings; both delays come from filters designed on the film's own measurement
        let two = span(t, "p4", "p4");
        if two > 0.002 {
            for (x, s, d, c, w) in [(640.0, "Movies & Music", "Filter delay: almost none", ACCENT, 0.3), (1280.0, "Music", "Filter delay: 22 ms", WARN, 1.8)] {
                let v = two * after(t, "p4", w, 0.6);
                self.centre(&mut h, LIGHT, 42, x, 770.0, s, al(c, v));
                self.centre(&mut h, MED, 30, x, 818.0, d, al(TEXT, v));
            }
        }

        // ---- before and after, with the music as it is being heard
        let ab = win(t, at("ab").0 - 0.8, at("ab").1 + 0.3, 0.7);
        if ab > 0.002 {
            let u = (t - at("ab").0).clamp(0.0, COMPARE - 0.01);
            let mut g = if corrected(u) { 1.0 } else { 0.0 };
            // ease the picture over the switch; the sound itself changes on the beat
            let sw = if u < 2.0 * LOOP { if u >= LOOP { LOOP } else { 0.0 } } else { (u / 5.0).floor() * 5.0 };
            let k = smooth((u - sw) / 0.35);
            g = if sw == 0.0 || (sw - 0.1 > 0.0 && corrected(sw - 0.1) == corrected(sw)) { g } else { mix(1.0 - g, g, k) };
            self.axes(&mut h, ab);
            let col = mixc(WARN, ACCENT, g);
            let i0 = ((t * SR as f32) as usize).saturating_sub(4096);
            let sp = spectrum(&self.s.out, i0);
            for (i, m) in sp.iter().enumerate() {
                let (x0, x1) = (CX + CW * i as f32 / 72.0 + 3.0, CX + CW * (i + 1) as f32 / 72.0 - 3.0);
                let y = 768.0 - 300.0 * m;
                b.quad3(&px, [[x0, 768.0, 0.0], [x1, 768.0, 0.0], [x0, y, 0.0], [x1, y, 0.0]], [al(hot(col, 0.10), ab), al(hot(col, 0.10), ab), al(hot(col, 0.5), ab), al(hot(col, 0.5), ab)], 0.0);
            }
            let n = self.r.f.len();
            for i in (0..n - 1).step_by(8) { let j = (i + 4).min(n - 1); h.line([fx(self.r.f[i]), fy(self.r.target[i])], [fx(self.r.f[j]), fy(self.r.target[j])], 2.0, al(TEXT, 0.55 * ab)) }
            self.curve(&mut b, &|i| mix(self.r.seats[0][i], self.r.seats_after[0][i], g), 1.0, 5.0, al(col, ab), 2.4);
            for (s, a, c) in [("Without correction", 1.0 - g, WARN), ("With correction", g, ACCENT)] {
                self.centre(&mut h, LIGHT, 92, 960.0, 958.0, s, al(c, ab * a));
            }
            self.centre(&mut h, REG, 24, 960.0, 1010.0, "Both versions are equally loud overall", al(SOFT, ab));
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Heard from the main seat, calculated from the measurement. Dashed line: the aim.", al(SOFT, 0.9 * ab));
        }

        // ---- seven speakers and a subwoofer
        let sur = span(t, "s0", "s2").max(span(t, "s4", "s4")).max(span(t, "s6", "x1"));
        let car = span(t, "s3", "s3").max(span(t, "s5", "s5"));
        if sur.max(car) > 0.002 {
            let c = &self.set[if sur > car { "sur" } else { "sur2" }];
            let v = sur.max(car);
            let ear = head(0.0, -3.05);
            let far = |p: [f32; 3]| (0..3).map(|i| (p[i] - ear[i]).powi(2)).sum::<f32>().sqrt();
            let lerp3 = |a: [f32; 3], e: [f32; 3], u: f32| -> [f32; 3] { std::array::from_fn(|i| mix(a[i], e[i], u)) };
            b.behind = c.depth;
            let mut got = 0.0f32;
            // each speaker's own frequency response, what the room adds to it, and both put right
            let kinds = span(t, "s0", "s0");
            if kinds > 0.002 {
                let u = (t - at("s0").0 - 0.6) / 0.85;
                for (k, (name, on, sub)) in SETS.iter().enumerate() {
                    let last = k + 1 == SETS.len();
                    let v = kinds * smooth((u - k as f32) / 0.2) * if last { 1.0 } else { 1.0 - smooth((u - k as f32 - 0.9) / 0.2) };
                    if v < 0.002 { continue }
                    self.centre(&mut h, LIGHT, 136, 960.0, 250.0, name, al(TEXT, v));
                    for i in *on { b.glow3(&c.cam, SEVEN[*i], 0.50, al(hot(ACCENT, 3.2), v)) }
                    if *sub { b.glow3(&c.cam, [-1.21, -0.56, 0.24], 0.45, al(hot(WARN, 3.2), v)) }
                }
            }
            let own = span(t, "s1", "s1c");
            for (k, p) in SEVEN.iter().enumerate() {
                if own < 0.002 { break }
                let on = smooth((t - turn("s1", k)) / 0.25) * own;
                let room = smooth((t - at("s1b").0 - 0.8 - 0.25 * k as f32) / 0.8);
                let fix = smooth((t - turn("s1c", k)) / 0.45);
                let play = ["s1", "s1c"].iter().map(|id| { let u = t - turn(id, k); smooth(u / 0.05) * (1.0 - smooth((u - 0.35) / 0.3)) }).fold(0.0, f32::max);
                let q = c.cam.px([p[0], p[1], if k == 1 { 0.8 } else { 1.28 }]).unwrap();
                let (w, tall) = (216.0, 96.0);
                let (x, y) = (q[0] - w * 0.5, q[1] - tall - 14.0);
                let col = mixc(WARN, ACCENT, fix);
                h.rect(x, y, w, tall, al(DARK, 0.80 * on));
                h.rect(x, y + tall * 0.5, w, 1.0, al(SOFT, 0.45 * on));
                let s = k as f32 * 2.3;
                let line: Vec<[f32; 2]> = (0..=90).map(|i| { let u = i as f32 / 90.0;
                    let r = 0.30 * (u * 26.0 + s).sin() + 0.22 * (u * 41.0 + 1.7 * s).sin();
                    [x + 10.0 + (w - 20.0) * u, y + tall * 0.5 - 40.0 * ((voice(k, u) + r * room * (1.0 - 0.6 * u)) * mix(1.0, 0.10, fix)).clamp(-1.05, 1.05)] }).collect();
                h.poly(&line, 4.0, al(col, on));
                b.glow3(&c.cam, [p[0], p[1], p[2]], 0.35, al(hot(col, 1.2 + 2.5 * play), (0.35 + 0.65 * play) * on));
            }
            if own > 0.002 { top.text(fl, REG, 24, 60.0, 106.0, 0.0, "Each box: low notes left, high notes right. Example curves, simulated sound.", al(SOFT, 0.9 * own)) }
            // arrivals: as they come, then timed to meet
            for (id, even) in [("s2", false), ("s4", true)] {
                let s = span(t, id, id);
                if s < 0.002 { continue }
                let last = SEVEN.iter().map(|p| far(*p)).fold(0.0, f32::max);
                let u = t - at(id).0 - 0.9;
                if u < 0.0 { continue }
                let k = u.rem_euclid(ROUND);
                let fd = s * (1.0 - smooth((k - ROUND + 0.5) / 0.4));
                for p in SEVEN {
                    let d = far(p);
                    let g = k - if even { last - d } else { 0.0 };
                    if g < 0.0 { continue }
                    let x = (g / d).min(1.0);
                    let near = d < 2.5;
                    let col = if even || !near { ACCENT } else { WARN };
                    let big = if even { 0.17 } else if near { 0.25 } else { 0.13 };
                    let e = lerp3(p, ear, x);
                    b.line3(&c.cam, p, e, 4.5, al(hot(col, 1.8), 0.35 * fd), al(hot(col, 2.8), fd), 0.8);
                    let a = if x >= 1.0 { (-(g - d) / 0.35).exp() } else { 1.0 };
                    if x >= 1.0 { got = got.max(a * if even { 1.0 } else { 0.55 }) }
                    b.glow3(&c.cam, e, big, al(hot(col, 7.0), a * fd));
                }
                let (s_, col) = if even { ("Same moment, same loudness", ACCENT) } else { ("Too early, too loud", WARN) };
                let a = smooth((k - if even { last } else { 2.25 }) / 0.25) * fd;
                self.centre(&mut top, LIGHT, 42, 960.0, 126.0, s_, al(col, a));
            }
            // the car
            for (id, even) in [("s3", false), ("s5", true)] {
                let s = span(t, id, id);
                let u = (t - drive(id)) / DRIVE;
                if s < 0.002 || u < 0.0 { continue }
                let road = |x: f32| -> [f32; 3] { let q = |i: i32| { let i = i.clamp(-1, 5); if i < 0 { [-3.0, -0.75, 1.24] } else if i > 4 { [-0.4, -5.6, 1.24] } else { let p = SEVEN[i as usize]; [p[0], p[1], 1.24] } };
                    let (i, f) = (x.min(3.999) as i32, x.min(4.0) - x.min(3.999).floor());
                    std::array::from_fn(|k| { let (a, b, c, d) = (q(i - 1)[k], q(i)[k], q(i + 1)[k], q(i + 2)[k]); 0.5 * (2.0 * b + (c - a) * f + (2.0 * a - 5.0 * b + 4.0 * c - d) * f * f + (3.0 * b - a - 3.0 * c + d) * f * f * f) }) };
                let fade = s * smooth(u / 0.08) * (1.0 - smooth((u - 0.97) / 0.10));
                let place = |u: f32| { let x = (u * 4.0).clamp(0.0, 4.0); if even { x } else { jumpy(x) } };
                let x = place(u);
                let g = if even { 0.8 } else { along(&ODD, x) };
                for k in 0..70 {
                    let (a, e) = (place(u - k as f32 * 0.004), place(u - (k as f32 + 1.0) * 0.004));
                    let f = 1.0 - k as f32 / 70.0;
                    if u - (k as f32 + 1.0) * 0.004 < 0.0 { break }
                    let gg = if even { 0.8 } else { along(&ODD, a) };
                    for j in 0..5 {
                        let o = |x: f32| { let p = road(x); let w = 0.09 * (x * 3.0 * TAU / 2.0).sin() * (j as f32 - 2.0) * 0.5; [p[0], p[1], p[2] + w] };
                        b.line3(&c.cam, o(a), o(e), 3.0, al(hot(WARN, 3.0), fade * f * f * gg.min(1.0)), al(hot(WARN, 3.0), fade * f * f * gg.min(1.0)), 0.85);
                    }
                }
                b.glow3(&c.cam, road(x), 0.34 * g, al(hot(WARN, 7.0), fade));
                b.glow3(&c.cam, road(x), 0.12 * g, al(hot(TEXT, 10.0), fade));
                top.text(fl, REG, 24, 60.0, 106.0, 0.0, if even { "Matched speakers (simulated sound)" } else { "Speakers that don\u{2019}t match (simulated sound)" }, al(SOFT, 0.9 * s));
            }
            // the deep bass, along the floor to the subwoofer
            let deep = span(t, "s6", "s6");
            if deep > 0.002 {
                let sub = [-1.21, -0.56, 0.24];
                let u = t - at("s6").0 - 1.0;
                let hit = if u < 0.0 || t > at("s6").1 - 0.6 { 0.0 } else { (-(u % 0.8) / 0.28).exp() };
                for p in SEVEN {
                    let a = [p[0], p[1], 0.06];
                    let e = [sub[0], sub[1] - 0.06, 0.06];
                    for k in 0..24 { let (m, n) = (k as f32 / 24.0, (k as f32 + 1.0) / 24.0);
                        let w = 0.5 + 0.5 * (TAU * (m * 2.0 - t * 1.25)).cos();
                        b.line3(&c.cam, lerp3(a, e, m), lerp3(a, e, n), 4.0, al(hot(WARN, 0.6 + 2.6 * w), deep), al(hot(WARN, 0.6 + 2.6 * w), deep), 0.8) }
                }
                b.glow3(&c.cam, sub, 0.55, al(hot(WARN, 3.0), deep * (0.35 + hit)));
                for k in 0..3 { self.ring(&mut b, &c.cam, [sub[0], sub[1]], 0.05, (u.max(0.0) % 0.8) * 3.0 + 0.25 * k as f32, 3.0, al(hot(WARN, 2.2), deep * hit * 0.8)) }
                let q = c.cam.px([sub[0], sub[1], 0.52]).unwrap();
                b.behind = 0;
                h.line([q[0] - 60.0, q[1] - 176.0], [q[0] - 4.0, q[1] - 4.0], 2.5, al(TEXT, 0.8 * deep));
                let w = fl.width(MED, 30, 0.0, "Subwoofer");
                h.text(fl, MED, 30, q[0] - 60.0 - w * 0.6, q[1] - 188.0, 0.0, "Subwoofer", al(TEXT, deep));
                got = got.max(0.7 * hit);
                b.behind = c.depth;
            }
            // which way it came from: a high note points at its speaker, a low one points nowhere
            let way = span(t, "x1", "x1");
            if way > 0.002 {
                let u = t - at("x1").0;
                for (d, from) in WAYS {
                    let hit = if u < d { 0.0 } else { smooth((u - d) / 0.04) * (-(u - d) / 0.36).exp() };
                    if hit < 0.01 { continue }
                    let col = if from.is_some() { ACCENT } else { WARN };
                    let toward = from.map(|k| { let p = SEVEN[k]; (p[1] - ear[1]).atan2(p[0]) });
                    for i in 0..96 {
                        let ang = |i: usize| TAU * i as f32 / 96.0;
                        let q = |a: f32| [ear[0] + 0.85 * a.cos(), ear[1] + 0.85 * a.sin(), ear[2]];
                        let w = toward.map_or(0.75, |g| { let e = (ang(i) - g + TAU * 0.5).rem_euclid(TAU) - TAU * 0.5; (-(e / 0.30).powi(2)).exp() });
                        let k = al(hot(col, 3.6 * w), way * hit);
                        b.line3(&c.cam, q(ang(i)), q(ang(i + 1)), 9.0, k, k, 0.8);
                    }
                    match from {
                        Some(k) => { let k2 = al(hot(col, 3.0), way * hit); b.line3(&c.cam, SEVEN[k], ear, 6.0, k2, k2, 0.8); b.glow3(&c.cam, SEVEN[k], 0.45, al(hot(col, 3.5), way * hit)) }
                        None => {
                            b.glow3(&c.cam, [-1.21, -0.56, 0.24], 0.45, al(hot(col, 2.0), way * hit));
                            for k in 0..5 { self.ring(&mut b, &c.cam, [-1.21, -0.56], 0.05, (u - d) * 5.0 + 0.7 * k as f32, 3.0, al(hot(col, 1.8), way * hit * 0.8)) }
                        }
                    }
                    got = got.max(0.6 * hit);
                }
                let low = smooth((u - 3.4) / 0.3);
                for (s, a, col) in [("High notes: easy to place", 1.0 - low, ACCENT), ("Low notes: could be anywhere", low, WARN)] { self.centre(&mut top, LIGHT, 42, 960.0, 176.0, s, al(col, way * a * smooth((u - 0.4) / 0.4))) }
            }
            body::draw(&mut b, &c.cam, [0.0, -3.07, 0.50], Pose::Sit, 0.0, v, got, cool, warm);
            b.behind = 0;
        }
        // a drawn speaker or subwoofer with its name, its right edge at `x`; `push` moves the cone
        let boxed = |h: &mut Batch, x: f32, yc: f32, sub: bool, name: &str, push: f32, v: f32| {
            let (w, tall) = if sub { (104.0, 104.0) } else { (56.0, 116.0) };
            h.rect(x - w, yc - tall * 0.5, w, tall, al(mixc(DARK, SOFT, 0.35), v));
            let mid = x - w * 0.5;
            if sub { h.disc(mid, yc, 38.0 + 7.0 * push, al(DARK, v)) } else { h.disc(mid, yc - 30.0, 10.0, al(DARK, v)); h.disc(mid, yc + 18.0, 20.0 + 5.0 * push, al(DARK, v)) }
            h.text(fl, MED, 30, x - w - 22.0 - fl.width(MED, 30, 0.0, name), yc + 10.0, 0.0, name, al(if sub { WARN } else { ACCENT }, v));
        };
        // ---- the deep bass leaves the speakers: how far each cone has to move
        let load = span(t, "x2", "x2");
        if load > 0.002 {
            let (x0, x1, m) = (640.0f32, 1500.0f32, moved(t));
            let run = 0.55 * (t - at("x2").0);
            let deep = |x: f32| (TAU * ((x - x0) / 430.0 - run)).cos();
            let fine = |x: f32| 0.13 * (TAU * ((x - x0) / 47.0 - 5.0 * run)).cos();
            let rows: [(f32, bool, &str, Rgba, &dyn Fn(f32) -> f32); 2] = [(310.0, false, "Other speakers", ACCENT, &|x| deep(x) * (1.0 - m) + fine(x)), (580.0, true, "Subwoofer", WARN, &|x| deep(x) * m)];
            for (yc, sub, name, col, y) in rows {
                h.rect(x0, yc, x1 - x0, 1.0, al(GRID, load));
                let p: Vec<[f32; 3]> = (0..=430).map(|i| { let x = mix(x0, x1, i as f32 / 430.0); [x, yc - 88.0 * y(x), 0.0] }).collect();
                b.poly3(&px, &p, 5.0, al(hot(col, 2.3), load), 0.6);
                boxed(&mut h, x0 - 12.0, yc, sub, name, y(x0), load);
            }
            for (s, y, a, c) in [("Working hard", 324.0, 1.0 - smooth(m / 0.4), WARN), ("Easy work", 324.0, smooth((m - 0.6) / 0.4), ACCENT), ("Takes the bass", 594.0, smooth((m - 0.6) / 0.4), WARN)] { h.text(fl, LIGHT, 42, 1540.0, y, 0.0, s, al(c, load * a)) }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "How far the cones move. Simplified.", al(SOFT, 0.9 * load));
        }
        // ---- bass from seven places, then from one
        let many = span(t, "x3", "x4");
        if many > 0.002 {
            let (x0, you, g) = (640.0f32, 1470.0f32, gather(t));
            let run = 0.38 * (t - at("x3").0);
            let wave = |x: f32, k: usize| (TAU * ((x - x0) / 520.0 - run + APART[k] * (1.0 - g))).cos();
            for d in 0..42 { h.rect(you - 1.0, 190.0 + d as f32 * 14.0, 2.0, 8.0, al(TEXT, 0.45 * many)) }
            self.centre(&mut h, MED, 30, you, 176.0, "You", al(TEXT, many));
            for k in 0..7 {
                let up = after(t, "x3", 0.3 + 0.15 * k as f32, 0.4) * many * if k == 3 { 1.0 } else { 1.0 - smooth((g - 0.75) / 0.25) };
                let (yc, amp) = (mix(222.0 + 56.0 * k as f32, 390.0, g), mix(20.0, 62.0, g));
                let p: Vec<[f32; 3]> = (0..=260).map(|i| { let x = mix(x0, you, i as f32 / 260.0); [x, yc - amp * wave(x, k), 0.0] }).collect();
                b.poly3(&px, &p, mix(3.5, 5.0, g), al(hot(mixc(ACCENT, WARN, g), 2.0), up), 0.6);
                self.dot(&mut h, you, yc - amp * wave(you, k), mix(8.0, 12.0, g), al(mixc(ACCENT, WARN, g), up));
            }
            let s = "Seven speakers";
            h.text(fl, MED, 30, x0 - 34.0 - fl.width(MED, 30, 0.0, s), 400.0, 0.0, s, al(ACCENT, many * (1.0 - smooth(g / 0.3))));
            boxed(&mut h, x0 - 12.0, 390.0, true, "Subwoofer", wave(x0, 3), many * smooth((g - 0.6) / 0.4));
            let yc = 690.0;
            let sum = |x: f32| (0..7).map(|k| wave(x, k)).sum::<f32>() / 7.0;
            h.rect(x0, yc, you - x0, 1.0, al(GRID, many));
            let p: Vec<[f32; 3]> = (0..=260).map(|i| { let x = mix(x0, you, i as f32 / 260.0); [x, yc - 62.0 * sum(x), 0.0] }).collect();
            for s in p.windows(2) { let c = al(hot(TEXT, 0.16), many); b.quad3(&px, [[s[0][0], yc, 0.0], s[0], [s[1][0], yc, 0.0], s[1]], [c; 4], 0.0) }
            b.poly3(&px, &p, 5.0, al(hot(TEXT, 2.2), many), 0.6);
            h.text(fl, MED, 30, x0 - 34.0 - fl.width(MED, 30, 0.0, "What you hear"), yc + 10.0, 0.0, "What you hear", al(TEXT, many));
            let (bad, ok) = ((1.0 - smooth(g / 0.3)) * after(t, "x3", 1.6, 0.6), smooth((g - 0.8) / 0.2));
            for (s, y, a, c) in [("Out of step", 404.0, bad, SKY), ("Together", 404.0, ok, ACCENT), ("Weaker", 704.0, bad, SKY), ("Full strength", 704.0, ok, ACCENT)] { h.text(fl, LIGHT, 42, 1540.0, y, 0.0, s, al(c, many * a)) }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "One bass note. Differences drawn larger than life.", al(SOFT, 0.9 * many));
        }
        // ---- who plays what: the two halves of the crossover, and where they overlap
        let who = span(t, "s7", "s7");
        if who > 0.002 {
            let (x0, x1, y0, y1) = (420.0f32, 1500.0f32, 270.0f32, 690.0f32);
            let xf = |f: f32| x0 + (x1 - x0) * (f / 20.0).log2() / 4.0;
            let high = |f: f32| { let q = (f / 80.0).powi(4); q / (1.0 + q) };
            let yv = |v: f32| y1 - (y1 - y0) * v;
            let fs: Vec<f32> = (0..=160).map(|i| 20.0 * 16f32.powf(i as f32 / 160.0)).collect();
            for w in fs.windows(2) {
                let o = |f: f32| yv(high(f).min(1.0 - high(f)));
                let c = al(hot(TEXT, 0.30), who);
                b.quad3(&px, [[xf(w[0]), y1, 0.0], [xf(w[1]), y1, 0.0], [xf(w[0]), o(w[0]), 0.0], [xf(w[1]), o(w[1]), 0.0]], [c; 4], 0.0);
            }
            for (col, sub) in [(WARN, true), (ACCENT, false)] {
                let p: Vec<[f32; 3]> = fs.iter().map(|f| [xf(*f), yv(if sub { 1.0 - high(*f) } else { high(*f) }), 0.0]).collect();
                b.poly3(&px, &p, 5.0, al(hot(col, 2.4), who), 0.6);
            }
            h.rect(x0, y1, x1 - x0, 2.0, al(GRID, who));
            self.centre(&mut h, LIGHT, 42, xf(40.0), y0 - 36.0, "Subwoofer", al(WARN, who));
            self.centre(&mut h, LIGHT, 42, xf(160.0), y0 - 36.0, "Speakers", al(ACCENT, who));
            self.centre(&mut h, MED, 30, xf(80.0), yv(0.14), "Both play", al(DARK, who * after(t, "s7", 1.6, 0.6)));
            self.centre(&mut h, REG, 24, xf(80.0), y1 + 38.0, "80 Hz", al(TEXT, who));
            h.text(fl, REG, 24, x0, y1 + 38.0, 0.0, "Lower notes", al(SOFT, who));
            h.text(fl, REG, 24, x1 - fl.width(REG, 24, 0.0, "Higher notes"), y1 + 38.0, 0.0, "Higher notes", al(SOFT, who));
            // the gliding note, on whichever is playing it
            let f = glide(t);
            let on = who * after(t, "s7", 0.5, 0.4);
            h.rect(xf(f) - 1.0, y0, 2.0, y1 - y0, al(TEXT, 0.5 * on));
            for (col, v) in [(WARN, 1.0 - high(f)), (ACCENT, high(f))] { self.dot(&mut h, xf(f), yv(v), 12.0, al(col, on * smooth(v / 0.2))) }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "How much of each note the subwoofer and the other speakers play", al(SOFT, 0.9 * who));
        }
        // ---- the handover: the same note from the speakers and from the subwoofer, meeting at the listener
        let hand = span(t, "s7b", "s7c");
        if hand > 0.002 {
            let (you, lam, amp) = (1470.0f32, 520.0f32, 58.0f32);
            let (sp, su) = (820.0f32, 820.0 - farther(t) * 520.0);
            let (box_a, box_f) = (985.0f32, 985.0f32);
            let run = 0.38 * (t - at("s7b").0);
            let past = |x: f32, b: f32| smooth((x - b + 100.0) / 200.0);
            let f = |x: f32| (TAU * ((x - sp) / lam - run + shifted(t) * past(x, box_a))).cos();
            let g = |x: f32| (TAU * ((x - su) / lam - run + filtered(t) * past(x, box_f))).cos();
            let rows: [(f32, f32, &str, Rgba, &dyn Fn(f32) -> f32); 2] = [(275.0, sp, "Speakers", ACCENT, &f), (475.0, su, "Subwoofer", WARN, &g)];
            for d in 0..42 { h.rect(you - 1.0, 190.0 + d as f32 * 14.0, 2.0, 8.0, al(TEXT, 0.45 * hand)) }
            self.centre(&mut h, MED, 30, you, 176.0, "You", al(TEXT, hand));
            for (k, (yc, x0, name, col, y)) in rows.iter().enumerate() {
                h.rect(*x0, *yc, you - x0, 1.0, al(GRID, hand));
                let p: Vec<[f32; 3]> = (0..=260).map(|i| { let x = mix(*x0, you, i as f32 / 260.0); [x, yc - amp * y(x), 0.0] }).collect();
                b.poly3(&px, &p, 5.0, al(hot(*col, 2.3), hand), 0.6);
                boxed(&mut h, x0 - 12.0, *yc, k == 1, name, y(*x0), hand);
                self.dot(&mut h, you, yc - amp * y(you), 12.0, al(*col, hand));
            }
            // what sits in the way of each: the crossover, and Antinode's own shift
            for (bx, yc, s, a, col) in [(box_f, 475.0f32, "Crossover filter", smooth(filtered(t) / 0.03), WARN), (box_a, 275.0, "Antinode", smooth(shifted(t) / 0.06), ACCENT)] {
                let w = 236.0;
                h.rect(bx - w * 0.5 - 2.0, yc - 70.0, w + 4.0, 140.0, al(col, hand * a));
                h.rect(bx - w * 0.5, yc - 68.0, w, 136.0, al(DARK, hand * a));
                self.centre(&mut h, MED, 26, bx, yc + 9.0, s, al(TEXT, hand * a));
            }
            // and what the two add up to
            let yc = 690.0;
            let both = |x: f32| { let a = TAU * ((x - you) / lam + (you - sp) / lam - run + shifted(t)); a.cos() + 0.8 * (a - 0.0 + TAU * lag(t)).cos() };
            h.rect(sp, yc, you - sp, 1.0, al(GRID, hand));
            let p: Vec<[f32; 3]> = (0..=260).map(|i| { let x = mix(sp, you, i as f32 / 260.0); [x, yc - 44.0 * both(x), 0.0] }).collect();
            for s in p.windows(2) { let c = al(hot(TEXT, 0.16), hand); b.quad3(&px, [[s[0][0], yc, 0.0], s[0], [s[1][0], yc, 0.0], s[1]], [c; 4], 0.0) }
            b.poly3(&px, &p, 5.0, al(hot(TEXT, 2.2), hand), 0.6);
            h.text(fl, MED, 30, sp - 34.0 - fl.width(MED, 30, 0.0, "What you hear"), yc + 10.0, 0.0, "What you hear", al(TEXT, hand));
            let ok = 1.0 - smooth((lag(t) - 0.02) / 0.05);
            let bad = smooth((lag(t) - 0.25) / 0.1);
            for (s, y, a, c) in [("Out of phase", 390.0, bad, SKY), ("In phase", 390.0, ok, ACCENT), ("Weak", 704.0, bad, SKY), ("Full strength", 704.0, ok, ACCENT)] { h.text(fl, LIGHT, 42, 1540.0, y, 0.0, s, al(c, hand * a)) }
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "80 Hz, where the speakers hand over to the subwoofer. Not to scale.", al(SOFT, 0.9 * hand));
        }
        // ---- the most a deep note may be turned up: `boost_ceiling` in parallel.py
        let cap = span(t, "s8", "s8");
        if cap > 0.002 {
            let (x0, x1, y0, y1) = (420.0f32, 1500.0f32, 230.0f32, 700.0f32);
            let xf = |f: f32| x0 + (x1 - x0) * (f / 15.0).log2() / (120.0f32 / 15.0).log2();
            let yd = |d: f32| y1 - (y1 - y0) * d / 7.0;
            let most = |f: f32| 6.0 * (1.0 + (f / 35.0).log2()).clamp(0.0, 1.0);
            let u = smooth((t - at("s8").0 - 0.4) / 2.4);
            for (d, s) in [(0.0, "0 dB"), (3.0, "3"), (6.0, "6")] { h.rect(x0, yd(d), x1 - x0, 1.0, al(GRID, cap)); h.text(fl, REG, 24, x0 - 24.0 - fl.width(REG, 24, 0.0, s), yd(d) + 8.0, 0.0, s, al(SOFT, cap)) }
            for (f, s) in [(17.5, "17 Hz"), (35.0, "35 Hz"), (70.0, "70 Hz")] { h.rect(xf(f), y0, 1.0, y1 - y0, al(GRID, 0.7 * cap)); self.centre(&mut h, REG, 24, xf(f), y1 + 38.0, s, al(SOFT, cap)) }
            let p: Vec<[f32; 3]> = (0..=(200.0 * u) as usize).map(|i| { let f = 120.0 * 0.5f32.powf(3.0 * i as f32 / 200.0); [xf(f), yd(most(f)), 0.0] }).collect();
            for s in p.windows(2) { let (c0, c1) = (al(hot(ACCENT, 0.8), 0.02 * cap), al(hot(ACCENT, 0.8), 0.32 * cap)); b.quad3(&px, [[s[0][0], y1, 0.0], [s[1][0], y1, 0.0], s[0], s[1]], [c0, c0, c1, c1], 0.0) }
            b.poly3(&px, &p, 5.0, al(hot(ACCENT, 2.6), cap), 0.7);
            self.centre(&mut h, MED, 30, xf(20.5), yd(4.6), "Held back", al(WARN, cap * smooth((u - 0.85) / 0.15)));
            top.text(fl, REG, 24, 60.0, 106.0, 0.0, "The most Antinode will turn a note up, at its usual setting", al(SOFT, 0.9 * cap));
        }

        // ---- a little shade behind the words
        top_shade(&mut top, t);
        // ---- captions
        for l in SCRIPT {
            let (a, e) = at(l.id);
            let v = win(t, a, e, 0.45);
            if v < 0.002 || l.text.is_empty() { continue }
            let lines: Vec<&str> = l.text.split('|').collect();
            let y = if lines.len() == 1 { 968.0 } else { 934.0 };
            let (mut col, mut n) = (TEXT, 0);
            let sp = fl.width(MED, 54, 0.0, " ");
            for (i, line) in lines.iter().enumerate() {
                let bare: String = line.chars().filter(|c| !"*_^".contains(*c)).collect();
                let mut x = 960.0 - fl.width(MED, 54, 0.0, &bare) * 0.5;
                for word in line.split(' ') {
                    // a marker before the word turns its colour on, one after it turns it off
                    let m = |c: Option<char>| match c { Some('*') => Some(WARN), Some('_') => Some(SKY), Some('^') => Some(ACCENT), _ => None };
                    if let Some(c) = m(word.chars().next()) { col = c }
                    let w: String = word.chars().filter(|c| !"*_^".contains(*c)).collect();
                    let up = smooth((t - a - 0.045 * n as f32) / 0.35);
                    top.text(fl, MED, 54, x, y + i as f32 * 68.0 + 16.0 * (1.0 - up), 0.0, &w, al(col, v * up));
                    x += fl.width(MED, 54, 0.0, &w) + sp;
                    if word.len() > 1 && m(word.chars().last()).is_some() { col = TEXT }
                    n += 1;
                }
            }
        }

        // ---- which part this is
        for (k, (a, e, name)) in PARTS.iter().enumerate() {
            // its name large and alone first, then off to the corner before the first caption
            let (c0, c1) = card(a);
            let num = (k + 1).to_string();
            if t > c0 && t < c1 - 0.3 {
                let v = smooth((t - c0 - 0.5) / 0.4);
                let u = smooth((t - c1 + 1.15) / 0.80);
                let nw = fl.width(LIGHT, 92, 0.0, &num) + 35.0;
                let from = [960.0 - (nw + fl.width(LIGHT, 92, 0.0, name)) * 0.5, 570.0];
                let mut big = Batch::default();
                big.text(fl, LIGHT, 92, from[0], from[1], 0.0, &num, al(ACCENT, v));
                big.text(fl, LIGHT, 92, from[0] + nw, from[1], 0.0, name, al(TEXT, v));
                top.moved(&big, mix(1.0, 42.0 / 92.0, u), from, [mix(from[0], 60.0, u), mix(from[1], 70.0, u)]);
                continue;
            }
            let v = if t < c1 - 0.3 { 0.0 } else { 1.0 - smooth((t - at(e).1 - 0.1) / 0.5) };
            if v < 0.002 { continue }
            top.text(fl, LIGHT, 42, 60.0, 70.0, 0.0, &num, al(ACCENT, v));
            top.text(fl, LIGHT, 42, 60.0 + fl.width(LIGHT, 42, 0.0, &num) + 16.0, 70.0, 0.0, name, al(TEXT, v));
        }

        // ---- title and close
        let ttl = win(t, 0.7, T0 - 0.9, 0.6);
        if ttl > 0.002 {
            let mut x = 150.0;
            for (i, (row, s, c)) in [(0, "Why ", TEXT), (0, "music ", ACCENT), (0, "sounds", TEXT), (1, "different ", TEXT), (1, "in ", TEXT), (1, "every ", TEXT), (1, "room", WARN)].into_iter().enumerate() {
                if i == 3 { x = 150.0 }
                let up = smooth((t - 0.7 - 0.10 * i as f32) / 0.5);
                top.text(fl, LIGHT, 136, x, 712.0 + 140.0 * row as f32 + 40.0 * (1.0 - up), -3.0, s, al(c, ttl * up));
                x += fl.width(LIGHT, 136, -3.0, s) - 3.0;
            }
            top.text(fl, MED, 54, 158.0, 940.0, 0.0, "and how Antinode corrects for yours", al(SOFT, ttl * smooth((t - 1.9) / 0.6)));
        }
        let z = at("z1");
        let end = smooth((t - z.0 + 0.3) / 1.0);
        if end > 0.002 {
            let draw = smooth((t - z.0) / 2.6);
            let lg = |u: f32| { let g = |c: f32, w: f32| (-((u - c) / w).powi(2)).exp(); g(0.30, 0.085) - 0.50 * g(0.575, 0.115) };
            let p: Vec<[f32; 3]> = (0..=(240.0 * draw) as usize).map(|i| { let u = i as f32 / 240.0; [750.0 + 420.0 * u, 430.0 - lg(u) * 95.0, 0.0] }).collect();
            b.poly3(&px, &p, 6.0, al(hot(ACCENT, 2.0), end), 0.5);
            top.text(fl, LIGHT, 92, 960.0 - fl.width(LIGHT, 92, 10.0, "ANTINODE") * 0.5, 650.0, 10.0, "ANTINODE", al(TEXT, end));
            self.centre(&mut top, MED, 54, 960.0, 745.0, "2.0 to 7.1. Low latency, safe for TV and films.", al(ACCENT, smooth((t - z.0 - 2.0) / 0.8)));
            self.centre(&mut top, MED, 30, 960.0, 805.0, "Runs on Raspberry Pi, Mac and Windows", al(TEXT, smooth((t - z.0 - 3.0) / 0.8)));
            let n = smooth((t - z.1 - 0.6) / 0.8);
            self.centre(&mut top, REG, 24, 960.0, 936.0, "The room is a real living room, measured at three seats.", al(SOFT, n));
            self.centre(&mut top, REG, 24, 960.0, 972.0, "Everything after correction is calculated from that measurement.", al(SOFT, n));
        }
        let k = (1.0 - smooth(t / 0.8)).max(smooth((t - total + 1.2) / 1.0));
        if k > 0.0 { top.rect(0.0, 0.0, 1920.0, 1080.0, [0.0, 0.0, 0.0, k]) }

        // the camera never quite stands still where there is a room to look at
        let mut bd = backdrop(t);
        bd.sort_by(|a, b| b.1.total_cmp(&a.1));
        let z = 0.022 * (1.0 - (t * 0.11).cos());
        let share = |k: u8| { let all: f32 = bd.iter().map(|v| v.1).sum(); bd.iter().filter(|v| v.3 >= k).map(|v| v.1).sum::<f32>() / all.max(0.01) };
        let (zp, zl, pan) = (1.0 + z * share(1), 1.0 + z * share(2), [0.35 * (t * 0.07).sin(), 0.25 * (t * 0.05).cos()]);
        let mut hud = Batch::default();
        hud.drifted(&h, zl, pan);
        hud.drifted(&top, 1.0, pan);
        let two = |k: usize| bd.get(k).map_or([0.0, 0.0], |v| [self.set[v.0].pic, v.1 * v.2]);
        let (p, q) = (two(0), two(1));
        let gl = Globals { a: [t, 0.0, 0.0, 7.0], b: [0.0, 1.0, 2.0, 1.0], plate: [p[0], p[1], q[0], q[1]], drift: [zp, zl, pan[0], pan[1]], ..Default::default() };
        gpu.frame(&gl, &Batch::default(), &b, &hud)
    }
}

/// 72 bands across the chart's own axis, 0..1.
fn spectrum(s: &St, i0: usize) -> [f32; 72] {
    use rustfft::{num_complex::Complex32, FftPlanner};
    const N: usize = 8192;
    let mut a: Vec<Complex32> = (0..N).map(|i| { let w = 0.5 - 0.5 * (TAU * i as f32 / N as f32).cos(); Complex32::new(w * (s[0].get(i0 + i).unwrap_or(&0.0) + s[1].get(i0 + i).unwrap_or(&0.0)) * 0.5, 0.0) }).collect();
    FftPlanner::new().plan_fft_forward(N).process(&mut a);
    std::array::from_fn(|k| {
        let e = |u: f32| 30.0 * (16000.0f32 / 30.0).powf(u / 72.0) * N as f32 / SR as f32;
        let (lo, hi) = (e(k as f32), e(k as f32 + 1.0));
        let (i, j) = (lo.floor() as usize, (hi.ceil() as usize).max(lo.floor() as usize + 1));
        let p = a[i..j].iter().map(|c| c.norm_sqr()).fold(0.0, f32::max).sqrt() / (N as f32 * 0.25);
        ((20.0 * p.max(1e-7).log10() + 72.0 + 3.0 * (k as f32 / 10.0)) / 62.0).clamp(0.0, 1.0)
    })
}

pub fn main(work: &str, a: &[String]) {
    if a[0] == "script" {
        for l in SCRIPT { let (s, e) = at(l.id); println!("{}\t{:.2}\t{:.2}\t{}", l.id, s, e, l.text) }
        println!("end\t{:.2}\t{:.2}\t", dur(), dur());
        return;
    }
    let (r, ir) = load(work);
    let len = (12.0 * FPS) as usize;
    // drive the room on one of its own notes: three loud rows by three, quiet lines between
    let hz = 0.5 * 1.44 * ((2.0 / RW).powi(2) + (2.0 / RD).powi(2)).sqrt();
    let stand = simulate(3600, len, 1.44 / (FPS * DX), 0.008, &|t: f32| (TAU * hz * t).sin() * smooth(t / 0.6));
    // rigid walls let a constant pressure build up that no ear would notice; take it out
    let stand: Vec<Vec<f32>> = stand.into_iter().map(|f| { let m = f.iter().sum::<f32>() / f.len() as f32; f.into_iter().map(|x| x - m).collect() }).collect();
    let per = (2.0 * FPS / hz) as usize;
    let mut map = vec![0.0f32; NX * NZ];
    for f in &stand[len - per..] { for (m, x) in map.iter_mut().zip(f) { *m += x * x } }
    // the driven corner of the grid is a point source; take the room's own loudest spot as full scale
    let mid = (STAND_Z / DX) as usize * NX;
    let row = |a: f32, b: f32, hi: bool| { let r = (a / DX) as usize..(b / DX) as usize; let i = if hi { r.max_by(|x, y| map[mid + x].total_cmp(&map[mid + y])) } else { r.min_by(|x, y| map[mid + x].total_cmp(&map[mid + y])) }; i.unwrap() };
    let (li, qi) = (row(2.0, 3.2, true), row(3.2, 4.8, false));
    let full = map[mid + li].sqrt();
    let map: Vec<f32> = map.iter().map(|m| (m.sqrt() / full).min(1.15)).collect();
    let (loud_x, quiet_x) = (li as f32 * DX, qi as f32 * DX);
    eprintln!("standing note: quiet spot {:.0} dB below the loud one", -20.0 * map[mid + qi].log10());

    let mut ticks = vec![];
    for id in ["a1", "a2", "a3", "a4"] { ticks.push((at(id).0 + 0.8, if id == "a1" || id == "a4" { 0.6 } else { 0.8 }, -0.4)) }
    ticks.push((at("a2").0 + 0.8 + dist(SPK, EAR) / V, 1.0, 0.0));
    for w in 0..3 { let d: f32 = dist(mirror(w), EAR); ticks.push((at("a3").0 + 0.8 + d / V, 0.75 * dist(SPK, EAR) / d + 0.15, [-0.7, 0.7, 0.0][w])) }
    ticks.extend(pair_ticks());
    // seven arrivals, first as they fall and then all at once
    let ds: Vec<f32> = SEVEN.iter().map(|p| ((p[0]).powi(2) + (p[1] + 3.05).powi(2) + (p[2] - 1.26).powi(2)).sqrt()).collect();
    let last = ds.iter().cloned().fold(0.0, f32::max);
    for id in ["s2", "s4"] { for k in 0..2 { for (p, d) in SEVEN.iter().zip(&ds) {
        let t = at(id).0 + 0.9 + k as f32 * ROUND + if id == "s2" { *d } else { last };
        if t < at(id).1 - 0.2 { ticks.push((t, if id == "s4" { 0.22 } else if *d < 2.5 { 0.65 } else { 0.25 }, (p[0] / 2.4).clamp(-0.9, 0.9))) }
    } } }
    let s = compose(&ir, &ticks, &|t| level(t, &map, loud_x, quiet_x));
    for (k, n) in ["as played", "in the room", "corrected"].iter().enumerate() {
        eprintln!("{n}: {}", NOTES.iter().zip(&s.note_db[k]).map(|(m, d)| format!("{:.0} Hz {d:.1}", mtof(*m))).collect::<Vec<_>>().join(", "));
    }
    if a[0] == "audio" { return write_wav(&format!("{work}/explain.wav"), &s.out) }
    let (plates, set) = load_set(&format!("{work}/set"));
    let film = Film { r, s, fonts: Fonts::explainer(), map, loud_x, quiet_x, set };
    let gpu = Gpu::with(&[0.0; 64], &film.fonts, &plates);
    drop(plates);
    let mut o = std::io::stdout().lock();
    if a[0] == "stills" {
        for t in &a[1..] { o.write_all(&film.frame((t.parse::<f32>().unwrap() * FPS) as usize, &gpu)).unwrap() }
        return;
    }
    let g = |i: usize, d: f32| (a.get(i).map_or(d, |v| v.parse().unwrap()) * FPS).round() as usize;
    let t0 = std::time::Instant::now();
    let (x, y) = (g(1, 0.0), g(2, dur()).min((dur() * FPS) as usize));
    for f in x..y { o.write_all(&film.frame(f, &gpu)).unwrap() }
    eprintln!("{} frames, {:.0} fps", y - x, (y - x) as f32 / t0.elapsed().as_secs_f32());
}

/// Ticks for the two-speaker scene: arrivals apart, then together.
fn pair_ticks() -> Vec<(f32, f32, f32)> {
    let (dl, dr) = (dist(PAIR.0, EAR), dist(PAIR.1, EAR));
    let a = at("f7").0 + 1.0;
    vec![(a + dl, 0.8, -0.6), (a + dr, 0.8, 0.6), (a + 3.9 + dr, 0.8, -0.6), (a + 3.9 + dr, 0.8, 0.6)]
}
