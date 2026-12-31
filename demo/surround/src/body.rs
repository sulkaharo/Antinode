//! People, as clear glass figures on a real body's surface (`body.py` made skin.bin), posed bone by bone.
//! Brightest where the surface turns away from the eye, so it reads as a body and not as a portrait.
//! z up, facing +y before `turn`.
use crate::gfx::*;
use crate::score::smooth;
use std::f32::consts::{PI, TAU};
use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

type V3 = [f32; 3];
type M3 = [V3; 3]; // rows
#[derive(Clone, Copy, PartialEq)]
pub enum Pose { Sit, Stand, Clap(f32), Walk(f32, f32) }
/// Metres in two steps. `Walk` is how far through them, in radians, and how much of a walk it is: 0 stands still.
pub const STRIDE: f32 = 1.05;
fn mixf(a: f32, b: f32, u: f32) -> f32 { a + (b - a) * u }
/// How far the hips sink: a little for the bent knees, least when one leg passes the other.
fn dip(p: f32, k: f32) -> f32 { k * (0.043 - 0.010 * (2.0 * (p - 0.3 * TAU)).cos()) }

/// Parent, start and end of every bone, in body.py's order: the trunk, then arm and leg of each side.
/// `R` is the side with x > 0 here, as the figure faces the other way in the bundle.
const TRUNK: [(usize, V3, V3); 5] = [(0, [0.0, 0.0, 0.90], [0.0, 0.0, 1.03]), (0, [0.0, 0.0, 1.03], [0.0, 0.0, 1.19]), (1, [0.0, 0.0, 1.19], [0.0, -0.03, 1.39]), (2, [0.0, -0.03, 1.39], [0.0, 0.015, 1.49]), (3, [0.0, 0.015, 1.49], [0.0, 0.03, 1.68])];
const SIDE: [(usize, V3, V3); 6] = [(2, [0.175, -0.02, 1.345], [0.30, -0.02, 1.09]), (0, [0.30, -0.02, 1.09], [0.3825, 0.068, 0.861]), (1, [0.3825, 0.068, 0.861], [0.43, 0.13, 0.74]),
    (0, [0.095, 0.0, 0.90], [0.14, -0.005, 0.475]), (3, [0.14, -0.005, 0.475], [0.165, -0.055, 0.085]), (4, [0.165, -0.055, 0.085], [0.225, 0.07, 0.02])];
/// How far the soles are below the hips when standing.
const SOLE: f32 = 0.9552;
const TALL: f32 = 1.045; // the body is 1.69 m

struct Point { p: V3, n: V3, bone: [u8; 4], w: [f32; 4] }
fn add(a: V3, b: V3) -> V3 { std::array::from_fn(|i| a[i] + b[i]) }
fn mul(m: &M3, v: V3) -> V3 { std::array::from_fn(|i| dot(m[i], v)) }
fn unit(a: V3) -> V3 { let l = dot(a, a).sqrt(); a.map(|x| x / l) }
fn len(a: V3) -> f32 { dot(a, a).sqrt() }
/// The shortest turn that takes direction `a` to `b`.
fn swing(a: V3, b: V3) -> M3 {
    let (a, b) = (unit(a), unit(b));
    let v = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    let (c, k) = (dot(a, b), 1.0 / (1.0 + dot(a, b)).max(1e-4));
    [[c + k * v[0] * v[0], k * v[0] * v[1] - v[2], k * v[0] * v[2] + v[1]], [k * v[0] * v[1] + v[2], c + k * v[1] * v[1], k * v[1] * v[2] - v[0]], [k * v[0] * v[2] - v[1], k * v[1] * v[2] + v[0], c + k * v[2] * v[2]]]
}
/// Which way the upper of two limbs points so that the lower one ends at `to`, bending towards `pole`.
fn reach(from: V3, to: V3, a: f32, b: f32, pole: V3) -> V3 {
    let d = sub(to, from);
    let l = len(d).min((a + b) * 0.999);
    let u = unit(d);
    let k = dot(pole, u);
    let side = unit(std::array::from_fn(|i| pole[i] - u[i] * k));
    let x = (l * l + a * a - b * b) / (2.0 * l);
    let y = (a * a - x * x).max(0.0).sqrt();
    std::array::from_fn(|i| u[i] * x + side[i] * y)
}

/// Where each bone starts and how it is turned. The hips are at the origin.
fn rig(pose: Pose) -> [(V3, M3); 17] {
    let mut o = [([0.0; 3], [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]); 17];
    let hips = TRUNK[0].1;
    let lean = match pose { Pose::Sit => -0.10, Pose::Walk(_, k) => 0.05 * k, Pose::Clap(_) => 0.03, _ => 0.0f32 };
    let tilt = |a: f32| swing([0.0, 0.0, 1.0], [0.0, a.sin(), a.cos()]);
    for (i, (up, a, _)) in TRUNK.iter().enumerate() {
        if i > 0 { o[i].0 = add(o[*up].0, mul(&o[*up].1, sub(*a, TRUNK[*up].1))) }
        o[i].1 = tilt([0.0, 0.5, 1.0, 0.7, 0.0][i] * lean);
    }
    for (first, s) in [(5usize, -1.0f32), (11, 1.0)] {
        let m = |v: V3| [v[0] * s, v[1], v[2]];
        let rest = |k: usize| m(sub(SIDE[k].2, SIDE[k].1));
        let long = |k: usize| len(rest(k));
        let sh = add(o[2].0, mul(&o[2].1, sub(m(SIDE[0].1), TRUNK[2].1)));
        let hip = sub(m(SIDE[3].1), hips);
        let mut d = [[s * 0.20, -0.02, -1.0], [s * 0.05, 0.20, -1.0], [s * 0.02, 0.22, -1.0], [s * 0.035, 0.03, -1.0], [s * 0.01, -0.05, -1.0], [s * 0.035, 0.125, -0.065]];
        let hand = |to: V3, pole: V3, d: &mut [V3; 6]| { d[0] = reach(sh, to, long(0), long(1), pole); d[1] = sub(to, add(sh, unit(d[0]).map(|x| x * long(0)))) };
        match pose {
            Pose::Stand => {}
            Pose::Sit => {
                hand([s * 0.135, 0.29, 0.125], [s * 0.7, -0.6, -0.4], &mut d);
                d[2] = [-s * 0.05, 1.0, -0.25];
                d[3] = [s * 0.12, 1.0, 0.02];
                d[4] = [s * 0.02, 0.10, -1.0];
            }
            Pose::Clap(open) => {
                hand([s * (0.045 + 0.13 * open), 0.36, 0.26], [s * 0.8, -0.2, -0.8], &mut d);
                d[2] = [-s * 0.12 * (1.0 - open), 1.0, 0.45];
            }
            Pose::Walk(p, k) => {
                // one leg's cycle: heel down in front at 0, off the ground from 0.6 on. The feet are placed on the
                // floor and the legs reach for them, so the hips can glide.
                let c = ((p + if s > 0.0 { 0.0 } else { PI }) / TAU).rem_euclid(1.0);
                let h = 0.3 * STRIDE / TALL;
                let u = ((c - 0.6) / 0.4).max(0.0);
                let y = if c < 0.6 { mixf(h, -h, c / 0.6) } else {
                    let m = -2.0 * h / 0.6 * 0.4; // leaves and lands at the floor's own speed
                    let (u2, u3) = (u * u, u * u * u);
                    -h * (2.0 * u3 - 3.0 * u2 + 1.0) + m * (u3 - 2.0 * u2 + u) + h * (3.0 * u2 - 2.0 * u3) + m * (u3 - u2)
                };
                let heel = 0.26 * (1.0 - smooth(c / 0.12)) + 0.26 * smooth((c - 0.80) / 0.20);
                let ft = k * (heel - 0.55 * smooth((c - 0.34) / 0.26) * (1.0 - smooth((c - 0.60) / 0.24)));
                // the foot rolls over its heel, then over its toes
                let (py, pz) = if ft > 0.0 { (0.05, 0.085) } else { (-0.165, 0.080) };
                let (dy, dz) = (py * ft.cos() - pz * ft.sin() - py, py * ft.sin() + pz * ft.cos() - pz);
                let leg = |d: V3, l: f32| unit(d).map(|x| x * l);
                let rest_at = add(leg(d[3], long(3)), leg(d[4], long(4)));
                let drop = dip(p, k);
                let to = add(rest_at, [-s * 0.025 * k, k * y + dy, dz + drop + 0.045 * k * (PI * u).sin()]);
                d[3] = reach([0.0; 3], to, long(3), long(4), [0.0, 1.0, 0.0]);
                d[4] = sub(to, leg(d[3], long(3)));
                d[5] = [s * 0.035, 0.125 * ft.cos() + 0.065 * ft.sin(), 0.125 * ft.sin() - 0.065 * ft.cos()];
                let (d0, d1) = (d[0], d[1]);
                let a = -0.38 * (TAU * c).cos() - 0.02;
                let f = a + 0.32 + 0.22 * smooth(a / 0.4);
                d[0] = [s * 0.18, a.sin(), -a.cos()];
                d[1] = [-s * 0.02, f.sin(), -f.cos()];
                for i in 0..3 { d[0][i] = mixf(d0[i], d[0][i], k); d[1][i] = mixf(d1[i], d[1][i], k) }
                d[2] = d[1];
            }
        }
        for k in 0..6 {
            let up = SIDE[k].0;
            o[first + k].0 = match k { 0 => sh, 3 => hip, _ => add(o[first + up].0, mul(&o[first + up].1, sub(m(SIDE[k].1), m(SIDE[up].1)))) };
            o[first + k].1 = swing(rest(k), d[k]);
        }
    }
    o
}

/// Every point of the surface and which way it faces, posed, turned and standing on the floor.
fn skin(pose: Pose, at: V3, turn: f32) -> Vec<(V3, V3)> {
    let o = rig(pose);
    let start: [V3; 17] = std::array::from_fn(|i| if i < 5 { TRUNK[i].1 } else { let q = SIDE[(i - 5) % 6].1; [if i < 11 { -q[0] } else { q[0] }, q[1], q[2]] });
    let (sn, cs) = turn.sin_cos();
    let spin = |p: V3| [p[0] * cs - p[1] * sn, p[0] * sn + p[1] * cs, p[2]];
    let mut skin: Vec<(V3, V3)> = surface().p.iter().map(|q| {
        let (mut p, mut n) = ([0.0; 3], [0.0; 3]);
        for (k, w) in q.bone.iter().zip(q.w) {
            if w == 0.0 { continue }
            let (h, m) = &o[*k as usize];
            let (a, e) = (add(*h, mul(m, sub(q.p, start[*k as usize]))), mul(m, q.n));
            for i in 0..3 { p[i] += a[i] * w; n[i] += e[i] * w }
        }
        (spin(p.map(|x| x * TALL)), spin(unit(n)))
    }).collect();
    let up = match pose {
        Pose::Sit => 0.0,
        // the floor is where it is when standing still, whichever foot is down
        Pose::Walk(p, k) => -0.89 + SOLE - dip(p, k) * TALL,
        _ => -0.89 - skin.iter().map(|p| p.0[2]).fold(0.0, f32::min),
    };
    for p in &mut skin { p.0[2] += up; p.0 = add(p.0, at) }
    skin
}

struct Skin { p: Vec<Point>, t: Vec<[usize; 3]>, /** `worn` in body.py: metres inside the T-shirt, metres above the trousers' cuff. */ worn: Vec<[f32; 2]> }
fn surface() -> &'static Skin {
    static S: OnceLock<Skin> = OnceLock::new();
    S.get_or_init(|| {
        let d = include_bytes!("skin.bin");
        let u = |i: usize| u32::from_le_bytes(d[i..i + 4].try_into().unwrap()) as usize;
        let (n, m) = (u(0), u(4));
        let p = d[8..8 + n * 32].chunks_exact(32).map(|c| { let f = |i: usize| f32::from_le_bytes(c[i * 4..i * 4 + 4].try_into().unwrap());
            Point { p: [f(0), f(1), f(2)], n: [f(3), f(4), f(5)], bone: c[24..28].try_into().unwrap(), w: std::array::from_fn(|i| c[28 + i] as f32 / 255.0) } }).collect();
        let t: Vec<[usize; 3]> = (0..m).map(|i| std::array::from_fn(|k| u(8 + n * 32 + i * 12 + k * 4))).collect();
        let e = 8 + n * 32 + m * 12;
        let worn = d[e..].chunks_exact(8).map(|c| [f32::from_le_bytes(c[0..4].try_into().unwrap()), f32::from_le_bytes(c[4..8].try_into().unwrap())]).collect();
        Skin { p, t, worn }
    })
}
/// `at`: the hips; standing or walking, the feet are put on the floor 0.89 m below. `lit` 0..1 warms the
/// figure from the head down as sound reaches it.
pub fn draw(b: &mut Batch, cam: &Cam, at: V3, pose: Pose, turn: f32, v: f32, lit: f32, cool: Rgba, warm: Rgba) {
    if v < 0.002 { return }
    let s = surface();
    let q = skin(pose, at, turn);
    let mixc = |a: Rgba, b: Rgba, u: f32| -> Rgba { std::array::from_fn(|i| a[i] + (b[i] - a[i]) * u) };
    let hot = |c: Rgba, k: f32, a: f32| [c[0] * k, c[1] * k, c[2] * k, a];
    // how much each point faces the eye, and its colour
    let face: Vec<f32> = q.iter().map(|(p, n)| { let to = sub(cam.eye, *p); dot(*n, to) / len(to) }).collect();
    let warmth = |p: V3| (lit * 1.6 - (0.72 - (p[2] - at[2])).max(0.0) * 0.8).clamp(0.0, 1.0);
    let col: Vec<Rgba> = q.iter().zip(&face).enumerate().map(|(i, ((p, n), f))| {
        let f = f.max(0.0);
        let c = mixc(cool, warm, warmth(*p));
        let up = 0.5 + 0.5 * n[2];
        let rim = (1.0 - f).powf(2.6);
        // clothes are a little more solid than skin, the shirt lighter than the trousers
        let [shirt, cuff] = s.worn[i];
        let (fill, solid) = if shirt > 0.0 { (0.13, 0.80) } else if cuff > 0.0 && cuff < 1.5 && s.p[i].p[2] < 1.0 { (0.05, 0.84) } else { (0.05, 0.62) };
        // the fill thins out just before the outline, so its own hard edge never shows
        hot(c, 0.035 + fill * up + 0.95 * rim + 0.10 * warmth(*p), v * (solid + (0.98 - solid) * rim) * smooth(f / 0.22))
    }).collect();
    let front: Vec<bool> = s.t.iter().map(|t| { let [a, e, c] = t.map(|i| q[i].0); let (u, w) = (sub(e, a), sub(c, a));
        dot([u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]], sub(cam.eye, a)) > 0.0 }).collect();
    let away = |p: V3| len(sub(p, cam.eye));
    // what the eye meets first, on a grid of 2 pixels, so nothing shows through the body from behind
    let px: Vec<[f32; 2]> = q.iter().map(|x| cam.px(x.0).map_or([-9.0; 2], |a| [a[0] * 0.5, a[1] * 0.5])).collect();
    let (gw, gh) = (W as usize / 2, H as usize / 2);
    let mut first = vec![f32::MAX; gw * gh];
    for (i, t) in s.t.iter().enumerate() {
        if !front[i] { continue }
        let [a, e, c] = t.map(|k| px[k]);
        let d = t.map(|k| away(q[k].0));
        let area = (e[0] - a[0]) * (c[1] - a[1]) - (e[1] - a[1]) * (c[0] - a[0]);
        if area.abs() < 1e-6 { continue }
        let r = |k: usize, n: usize| { let (lo, hi) = (a[k].min(e[k]).min(c[k]), a[k].max(e[k]).max(c[k])); ((lo - 0.5).ceil().max(0.0) as usize)..(((hi - 0.5).floor() + 1.0).clamp(0.0, n as f32) as usize) };
        for y in r(1, gh) { for x in r(0, gw) {
            let (fx, fy) = (x as f32 + 0.5, y as f32 + 0.5);
            let u = ((fx - a[0]) * (c[1] - a[1]) - (fy - a[1]) * (c[0] - a[0])) / area;
            let w = ((e[0] - a[0]) * (fy - a[1]) - (e[1] - a[1]) * (fx - a[0])) / area;
            if u >= -0.01 && w >= -0.01 && u + w <= 1.01 { let z = d[0] + (d[1] - d[0]) * u + (d[2] - d[0]) * w; let m = &mut first[y * gw + x]; *m = m.min(z) }
        } }
    }
    let seen = |p: V3, slack: f32| cam.px(p).map_or(true, |a| { let (x, y) = ((a[0] * 0.5) as i32, (a[1] * 0.5) as i32);
        if x < 1 || y < 1 || x >= gw as i32 - 1 || y >= gh as i32 - 1 { return true }
        let m = (-1..=1).flat_map(|j| (-1..=1).map(move |i| (i, j))).map(|(i, j)| first[(y + j) as usize * gw + (x + i) as usize]).fold(0.0, |a: f32, z| if z < 1e9 { a.max(z) } else { 1e9 });
        away(p) < m + slack });
    let mut tris: Vec<(f32, usize)> = s.t.iter().enumerate().filter(|(i, t)| front[*i] && t.iter().any(|k| seen(q[*k].0, 0.03)))
        .map(|(i, t)| (t.iter().map(|k| away(q[*k].0)).sum::<f32>(), i)).collect();
    tris.sort_by(|a, b| b.0.total_cmp(&a.0));
    for (_, i) in tris { let t = s.t[i]; b.quad3(cam, [q[t[0]].0, q[t[1]].0, q[t[2]].0, q[t[2]].0], [col[t[0]], col[t[1]], col[t[2]], col[t[2]]], 0.0) }
    // the outline runs where the smooth surface turns away from the eye; the hems are collar, sleeves, bottom edge and cuffs
    let pos: Vec<V3> = q.iter().map(|x| x.0).collect();
    let toward: Vec<[usize; 3]> = s.t.iter().filter(|t| t.iter().all(|k| face[*k] > 0.06)).copied().collect();
    for (t, g, w, k) in [(&s.t, face, 1.8, 1.1), (&toward, s.worn.iter().map(|x| x[0]).collect(), 1.5, 0.7), (&toward, s.worn.iter().map(|x| x[1]).collect(), 1.5, 0.7)] {
        for line in contours(t, &pos, &g) {
            let (p, long) = even(cam, &line);
            if p.len() < 3 { continue }
            let see: Vec<f32> = p.iter().map(|x| if seen(*x, 0.025) { 1.0 } else { 0.0 }).collect();
            let n = p.len();
            let pts: Vec<(V3, Rgba)> = (0..n).map(|i| {
                let (a, c) = (i.saturating_sub(3), (i + 4).min(n));
                let s = smooth((see[a..c].iter().sum::<f32>() / (c - a) as f32 - 0.55) / 0.45) * smooth((long - 5.0) / 12.0);
                (p[i], hot(mixc(cool, warm, warmth(p[i])), k, v * s))
            }).collect();
            for run in pts.split(|x| x.1[3] < 0.004) { b.strip3(cam, run, w, 0.5) }
        }
    }
}
/// The lines along which `g` is zero on the surface, each as one unbroken run of points.
fn contours(t: &[[usize; 3]], p: &[V3], g: &[f32]) -> Vec<Vec<V3>> {
    let mut link: HashMap<(usize, usize), Vec<(usize, usize)>> = HashMap::new();
    for t in t {
        let e: Vec<(usize, usize)> = (0..3).map(|k| (t[k].min(t[(k + 1) % 3]), t[k].max(t[(k + 1) % 3]))).filter(|e| (g[e.0] < 0.0) != (g[e.1] < 0.0)).collect();
        if let [a, b] = e[..] { link.entry(a).or_default().push(b); link.entry(b).or_default().push(a) }
    }
    let mut keys: Vec<_> = link.keys().copied().collect();
    // open runs first, from an end, then the closed ones; sorted, so a frame always comes out the same
    keys.sort_by_key(|k| (link[k].len() != 1, *k));
    let mut done: HashSet<(usize, usize)> = HashSet::new();
    let mut out = vec![];
    for k in keys {
        if done.contains(&k) { continue }
        let (mut run, mut at) = (vec![], Some(k));
        while let Some(e) = at {
            done.insert(e);
            let u = g[e.0] / (g[e.0] - g[e.1]);
            run.push(std::array::from_fn(|i| p[e.0][i] + (p[e.1][i] - p[e.0][i]) * u));
            at = link[&e].iter().find(|n| !done.contains(n)).copied();
            if at.is_none() && run.len() > 3 && link[&e].contains(&k) { run.push(run[0]) }
        }
        out.push(run);
    }
    out
}
/// The same line with a point every 1.5 pixels and the mesh's small corners eased out, and its length in pixels.
fn even(cam: &Cam, l: &[V3]) -> (Vec<V3>, f32) {
    let px: Vec<[f32; 2]> = match l.iter().map(|x| cam.px(*x)).collect::<Option<_>>() { Some(v) => v, None => return (vec![], 0.0) };
    let mut at = vec![0.0f32];
    for s in px.windows(2) { at.push(at[at.len() - 1] + ((s[1][0] - s[0][0]).powi(2) + (s[1][1] - s[0][1]).powi(2)).sqrt()) }
    let long = at[at.len() - 1];
    if long < 5.0 { return (vec![], long) }
    let n = (long / 1.5).ceil() as usize;
    let mut j = 0;
    let mut p: Vec<V3> = (0..=n).map(|i| {
        let d = long * i as f32 / n as f32;
        while j + 2 < at.len() && at[j + 1] < d { j += 1 }
        let u = ((d - at[j]) / (at[j + 1] - at[j]).max(1e-6)).clamp(0.0, 1.0);
        std::array::from_fn(|k| l[j][k] + (l[j + 1][k] - l[j][k]) * u)
    }).collect();
    let ring = l[0] == l[l.len() - 1];
    for _ in 0..6 {
        let o = p.clone();
        for i in 0..=n {
            let (a, c) = if i > 0 && i < n { (i - 1, i + 1) } else if ring { (n - 1, 1) } else { continue };
            p[i] = std::array::from_fn(|k| 0.25 * o[a][k] + 0.5 * o[i][k] + 0.25 * o[c][k]);
        }
    }
    (p, long)
}

#[cfg(test)]
mod tests {
    use super::*;
    /// A head that jumps is what a walk gets wrong first. 120 steps of one stride: how far it rises in all, and at most between two.
    #[test]
    fn walks_without_jumping() {
        let top = |c: f32| skin(walking(c), [0.0, 0.0, 0.89], 0.0).iter().map(|p| p.0[2]).fold(f32::MIN, f32::max);
        let h: Vec<f32> = (0..=120).map(|i| top(i as f32 / 120.0)).collect();
        let range = h.iter().fold(f32::MIN, |a, b| a.max(*b)) - h.iter().fold(f32::MAX, |a, b| a.min(*b));
        let jolt = h.windows(3).map(|w| (w[2] - 2.0 * w[1] + w[0]).abs()).fold(0.0, f32::max);
        println!("head: {:.1} cm up and down, jolt {:.2} mm", range * 100.0, jolt * 1000.0);
        // a foot on the floor stays where it is while the body passes over it, and neither goes through the floor
        let low = (0..120).map(|i| skin(walking(i as f32 / 120.0), [0.0, 0.0, 0.89], 0.0).iter().map(|p| p.0[2]).fold(f32::MAX, f32::min)).fold((f32::MAX, f32::MIN), |a, z| (a.0.min(z), a.1.max(z)));
        let still = skin(Pose::Stand, [0.0, 0.0, 0.89], 0.0).iter().zip(skin(Pose::Walk(1.0, 0.0), [0.0, 0.0, 0.89], 0.0)).map(|(a, b)| len(sub(a.0, b.0))).fold(0.0, f32::max);
        println!("lowest point {:.1} to {:.1} cm, standing differs by {:.2} cm", low.0 * 100.0, low.1 * 100.0, still * 100.0);
        assert!(low.0 > -0.02 && low.1 < 0.02 && still < 0.008);
        assert!(range < 0.045 && jolt < 0.6e-3);
    }
    fn walking(c: f32) -> Pose { Pose::Walk(c * TAU, 1.0) }
}
