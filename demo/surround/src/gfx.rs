//! A small headless wgpu renderer: the point field, a quad batch, bloom, and a crisp overlay.
use bytemuck::{Pod, Zeroable};
use std::collections::HashMap;

const PANEL: bool = cfg!(feature = "panel");
pub const W: u32 = if PANEL { 1280 } else { 1920 };
pub const H: u32 = if PANEL { 720 } else { 1080 };
pub const POINTS: u32 = if PANEL { 45_000 } else { 370_000 };
type V3 = [f32; 3];
pub type Rgba = [f32; 4];

#[repr(C)] #[derive(Clone, Copy, Pod, Zeroable, Default)]
pub struct Globals { pub vp: [[f32; 4]; 4], pub eye: [f32; 4], pub a: [f32; 4], pub b: [f32; 4], pub spk: [[f32; 4]; 8], pub col: [[f32; 4]; 8], pub plate: [f32; 4], pub drift: [f32; 4] }
#[repr(C)] #[derive(Clone, Copy, Pod, Zeroable)]
struct Vert { p: [f32; 4], uv: [f32; 2], c: [f32; 4], k: [f32; 2] }

pub fn sub(a: V3, b: V3) -> V3 { [a[0] - b[0], a[1] - b[1], a[2] - b[2]] }
pub fn dot(a: V3, b: V3) -> f32 { a[0] * b[0] + a[1] * b[1] + a[2] * b[2] }
fn cross(a: V3, b: V3) -> V3 { [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]] }
fn norm(a: V3) -> V3 { let l = dot(a, a).sqrt(); [a[0] / l, a[1] / l, a[2] / l] }

#[derive(Clone, Copy, Default)]
pub struct Cam { pub vp: [[f32; 4]; 4], pub tan: f32, pub eye: V3 }
impl Cam {
    /// Screen pixels as world units, so flat drawings get the same light and glow as the room.
    pub fn pixels() -> Cam {
        let (w, h) = (W as f32 * 0.5, H as f32 * 0.5);
        Cam { vp: [[1.0 / w, 0.0, 0.0, 0.0], [0.0, -1.0 / h, 0.0, 0.0], [0.0; 4], [-1.0, 1.0, 0.0, 1.0]], tan: h, eye: [0.0; 3] }
    }
    pub fn look(eye: V3, at: V3, up: V3, fov_deg: f32) -> Cam {
        let f = norm(sub(at, eye));
        let r = norm(cross(f, up));
        let u = cross(r, f);
        let tan = (fov_deg.to_radians() * 0.5).tan();
        let (sx, sy) = (1.0 / (tan * W as f32 / H as f32), 1.0 / tan);
        let (n, fa) = (0.05, 200.0);
        let (a, b) = (fa / (fa - n), -n * fa / (fa - n));
        let mut m = [[0.0; 4]; 4];
        for i in 0..3 { m[i] = [r[i] * sx, u[i] * sy, f[i] * a, f[i]] }
        m[3] = [-dot(r, eye) * sx, -dot(u, eye) * sy, -dot(f, eye) * a + b, -dot(f, eye)];
        Cam { vp: m, tan, eye }
    }
    pub fn clip(&self, p: V3) -> [f32; 4] {
        std::array::from_fn(|i| self.vp[0][i] * p[0] + self.vp[1][i] * p[1] + self.vp[2][i] * p[2] + self.vp[3][i])
    }
    /// Pixel position, or None behind the camera.
    pub fn px(&self, p: V3) -> Option<[f32; 2]> {
        let c = self.clip(p);
        (c[3] > 0.1).then(|| [(c[0] / c[3] * 0.5 + 0.5) * W as f32, (0.5 - c[1] / c[3] * 0.5) * H as f32])
    }
}

/// Premultiplied colour; `add` 0 is ordinary alpha, 1 is pure light.
fn pre(c: Rgba, add: f32) -> Rgba { [c[0] * c[3], c[1] * c[3], c[2] * c[3], c[3] * (1.0 - add)] }

#[derive(Default)]
pub struct Batch { v: Vec<Vert>, /** 1 + the depth layer that may hide what is drawn from here on; 0 for none. */ pub behind: u32 }
impl Batch {
    pub fn clear(&mut self) { self.v.clear() }
    /// Everything in `o`, moved with the picture's slow drift.
    pub fn drifted(&mut self, o: &Batch, z: f32, pan: [f32; 2]) {
        self.v.extend(o.v.iter().map(|v| { let mut v = *v;
            v.p[0] = (v.p[0] - 2.0 * pan[0] * (z - 1.0) * v.p[3]) * z;
            v.p[1] = (v.p[1] + 2.0 * pan[1] * (z - 1.0) * v.p[3]) * z;
            v }));
    }
    /// Everything in `o`, made `k` times as large and moved so that pixel `a` lands on pixel `b`.
    pub fn moved(&mut self, o: &Batch, k: f32, a: [f32; 2], b: [f32; 2]) {
        self.v.extend(o.v.iter().map(|v| { let mut v = *v;
            v.p[0] = (b[0] + ((v.p[0] + 1.0) * W as f32 * 0.5 - a[0]) * k) / W as f32 * 2.0 - 1.0;
            v.p[1] = 1.0 - (b[1] + ((1.0 - v.p[1]) * H as f32 * 0.5 - a[1]) * k) / H as f32 * 2.0;
            v }));
    }
    /// A round spot lying on the floor, z up.
    pub fn spot(&mut self, cam: &Cam, p: V3, r: f32, c: Rgba, add: f32) {
        let q = [[-1.0, -1.0], [1.0, -1.0], [-1.0, 1.0], [1.0, 1.0f32]];
        let v = q.map(|s| cam.clip([p[0] + s[0] * r, p[1] + s[1] * r, p[2]]));
        if v.iter().any(|x| x[3] < 0.1) { return }
        self.quad(v, q, [pre(c, add); 4], [4.0, (r / cam.tan * H as f32 * 0.5 / v[0][3]).max(1.0)]);
    }
    fn quad(&mut self, p: [[f32; 4]; 4], uv: [[f32; 2]; 4], c: [Rgba; 4], k: [f32; 2]) {
        let k = [k[0] + 8.0 * self.behind as f32, k[1]];
        for i in [0, 1, 2, 2, 1, 3] { self.v.push(Vert { p: p[i], uv: uv[i], c: c[i], k }) }
    }
    fn seg(&mut self, a: [f32; 4], b: [f32; 4], w: f32, ca: Rgba, cb: Rgba) {
        let sc = |q: [f32; 4]| [q[0] / q[3] * W as f32 * 0.5, q[1] / q[3] * H as f32 * 0.5];
        let (pa, pb) = (sc(a), sc(b));
        let (dx, dy) = (pb[0] - pa[0], pb[1] - pa[1]);
        let l = (dx * dx + dy * dy).sqrt().max(1e-4);
        let (nx, ny) = (-dy / l, dx / l);
        let hw = w * 0.5 + 0.75;
        let off = |q: [f32; 4], s: f32| [q[0] + nx * s * 2.0 / W as f32 * q[3], q[1] + ny * s * 2.0 / H as f32 * q[3], q[2], q[3]];
        self.quad([off(a, -hw), off(a, hw), off(b, -hw), off(b, hw)], [[0.0, -1.0], [0.0, 1.0], [1.0, -1.0], [1.0, 1.0]], [ca, ca, cb, cb], [0.0, hw / 1.5]);
    }
    /// A line in the room. Width in pixels; clipped at the near plane.
    pub fn line3(&mut self, cam: &Cam, a: V3, b: V3, w: f32, ca: Rgba, cb: Rgba, add: f32) {
        let (mut a, mut b) = (cam.clip(a), cam.clip(b));
        let n = 0.1;
        if a[3] < n && b[3] < n { return }
        if a[3] < n || b[3] < n {
            let u = (n - a[3]) / (b[3] - a[3]);
            let m: [f32; 4] = std::array::from_fn(|i| a[i] + (b[i] - a[i]) * u);
            if a[3] < n { a = m } else { b = m }
        }
        self.seg(a, b, w, pre(ca, add), pre(cb, add));
    }
    /// One unbroken line through the room: its pieces share their corners, so they neither overlap nor gap.
    pub fn strip3(&mut self, cam: &Cam, p: &[(V3, Rgba)], w: f32, add: f32) {
        let q: Vec<[f32; 4]> = p.iter().map(|x| cam.clip(x.0)).collect();
        if q.len() < 2 || q.iter().any(|x| x[3] < 0.1) { return }
        let sc: Vec<[f32; 2]> = q.iter().map(|q| [q[0] / q[3] * W as f32 * 0.5, q[1] / q[3] * H as f32 * 0.5]).collect();
        let hw = w * 0.5 + 0.75;
        let side: Vec<[[f32; 4]; 2]> = (0..q.len()).map(|i| {
            let (a, b) = (sc[i.saturating_sub(1)], sc[(i + 1).min(q.len() - 1)]);
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let l = (dx * dx + dy * dy).sqrt().max(1e-4);
            [-hw, hw].map(|s| [q[i][0] - dy / l * s * 2.0 / W as f32 * q[i][3], q[i][1] + dx / l * s * 2.0 / H as f32 * q[i][3], q[i][2], q[i][3]])
        }).collect();
        for i in 0..q.len() - 1 {
            let (ca, cb) = (pre(p[i].1, add), pre(p[i + 1].1, add));
            self.quad([side[i][0], side[i][1], side[i + 1][0], side[i + 1][1]], [[0.0, -1.0], [0.0, 1.0], [1.0, -1.0], [1.0, 1.0]], [ca, ca, cb, cb], [0.0, hw / 1.5]);
        }
    }
    pub fn poly3(&mut self, cam: &Cam, p: &[V3], w: f32, c: Rgba, add: f32) {
        // a line that passes close by the eye has to be clipped piece by piece
        if p.iter().any(|x| cam.clip(*x)[3] < 0.1) { for s in p.windows(2) { self.line3(cam, s[0], s[1], w, c, c, add) } }
        else { self.strip3(cam, &p.iter().map(|x| (*x, c)).collect::<Vec<_>>(), w, add) }
    }
    pub fn quad3(&mut self, cam: &Cam, p: [V3; 4], c: [Rgba; 4], add: f32) {
        let q = p.map(|x| cam.clip(x));
        if q.iter().any(|x| x[3] < 0.1) { return }
        self.quad(q, [[0.0; 2]; 4], c.map(|x| pre(x, add)), [3.0, 1.0]);
    }
    /// A soft light in the room; radius in world units.
    pub fn glow3(&mut self, cam: &Cam, p: V3, r: f32, c: Rgba) {
        let q = cam.clip(p);
        if q[3] < 0.15 { return }
        let (sx, sy) = (r / cam.tan * H as f32 / W as f32, r / cam.tan);
        let o = |x: f32, y: f32| [q[0] + x * sx, q[1] + y * sy, q[2], q[3]];
        let c = pre(c, 1.0);
        self.quad([o(-1., -1.), o(-1., 1.), o(1., -1.), o(1., 1.)], [[-1., -1.], [-1., 1.], [1., -1.], [1., 1.]], [c; 4], [1.0, 1.0]);
    }
    fn at(x: f32, y: f32) -> [f32; 4] { [x / W as f32 * 2.0 - 1.0, 1.0 - y / H as f32 * 2.0, 0.0, 1.0] }
    pub fn rect(&mut self, x: f32, y: f32, w: f32, h: f32, c: Rgba) {
        self.quad([Self::at(x, y), Self::at(x + w, y), Self::at(x, y + h), Self::at(x + w, y + h)], [[0.0; 2]; 4], [pre(c, 0.0); 4], [3.0, 1.0]);
    }
    /// A rectangle whose alpha runs from `a0` at the top to `a1` at the bottom.
    pub fn scrim(&mut self, x: f32, y: f32, w: f32, h: f32, c: Rgba, a0: f32, a1: f32) {
        let k = |a: f32| pre([c[0], c[1], c[2], a], 0.0);
        self.quad([Self::at(x, y), Self::at(x + w, y), Self::at(x, y + h), Self::at(x + w, y + h)], [[0.0; 2]; 4], [k(a0), k(a0), k(a1), k(a1)], [3.0, 1.0]);
    }
    pub fn line(&mut self, a: [f32; 2], b: [f32; 2], w: f32, c: Rgba) {
        let c = pre(c, 0.0);
        self.seg(Self::at(a[0], a[1]), Self::at(b[0], b[1]), w, c, c);
    }
    pub fn poly(&mut self, p: &[[f32; 2]], w: f32, c: Rgba) { for s in p.windows(2) { self.line(s[0], s[1], w, c) } }
    pub fn disc(&mut self, x: f32, y: f32, r: f32, c: Rgba) {
        let r = r + 0.75;
        self.quad([Self::at(x - r, y - r), Self::at(x + r, y - r), Self::at(x - r, y + r), Self::at(x + r, y + r)], [[-1., -1.], [1., -1.], [-1., 1.], [1., 1.]], [pre(c, 0.0); 4], [4.0, r / 1.5]);
    }
    /// Text on its left baseline. `track` is letter spacing in px.
    pub fn text(&mut self, f: &Fonts, face: usize, px: u32, x: f32, y: f32, track: f32, s: &str, c: Rgba) {
        let mut cx = x;
        let c = pre(c, 0.0);
        let mut last = ' ';
        for ch in s.chars() {
            cx += f.kern.get(&(face, px, last, ch)).unwrap_or(&0.0);
            last = ch;
            let Some(g) = f.g.get(&(face, px, ch)) else { panic!("glyph {ch:?} at {px}px is not in the atlas") };
            if g.w > 0.0 {
                let (x0, y0) = ((cx + g.dx).round(), (y - g.dy - g.h).round());
                let a = AT as f32;
                self.quad([Self::at(x0, y0), Self::at(x0 + g.w, y0), Self::at(x0, y0 + g.h), Self::at(x0 + g.w, y0 + g.h)],
                    [[g.x / a, g.y / a], [(g.x + g.w) / a, g.y / a], [g.x / a, (g.y + g.h) / a], [(g.x + g.w) / a, (g.y + g.h) / a]], [c; 4], [2.0, 1.0]);
            }
            cx += g.adv + track;
        }
    }
}

struct Glyph { x: f32, y: f32, w: f32, h: f32, dx: f32, dy: f32, adv: f32 }
pub struct Fonts { g: HashMap<(usize, u32, char), Glyph>, bits: Vec<u8>, kern: HashMap<(usize, u32, char, char), f32> }
const AT: u32 = 2048;
pub const REG: usize = 0;
pub const MED: usize = 1;
pub const LIGHT: usize = 2;
impl Fonts {
    pub fn load() -> Fonts {
        if PANEL {
            let dir = std::env::var("DEJAVU_DIR").expect("set DEJAVU_DIR to the folder holding DejaVuSans.ttf, the panel's font");
            let f = |n: &str| fontdue::Font::from_bytes(std::fs::read(format!("{dir}/{n}")).unwrap(), Default::default()).unwrap();
            return Self::bake(&[&f("DejaVuSans.ttf"), &f("DejaVuSans-Bold.ttf")], &[(REG, 13), (REG, 16), (MED, 16), (MED, 20), (MED, 34)]);
        }
        let raw = std::fs::read("/System/Library/Fonts/HelveticaNeue.ttc").unwrap();
        let faces: Vec<fontdue::Font> = (0..16).map_while(|i| fontdue::Font::from_bytes(raw.as_slice(), fontdue::FontSettings { collection_index: i, scale: 100.0, ..Default::default() }).ok()).collect();
        let use_ = [&faces[0], &faces[10], &faces[7]]; // Regular, Medium, Light: the file's own order
        Self::bake(&use_, &[(REG, 18), (REG, 30), (MED, 18), (MED, 22), (MED, 26), (MED, 64), (LIGHT, 150), (REG, 24), (REG, 44), (MED, 30)])
    }
    /// The explainer's type: Avenir Next, Medium for notes, Demi Bold for sentences, Heavy (LIGHT's slot) for display.
    pub fn explainer() -> Fonts {
        let raw = std::fs::read("/System/Library/Fonts/Avenir Next.ttc").unwrap();
        let face = |i| fontdue::Font::from_bytes(raw.as_slice(), fontdue::FontSettings { collection_index: i, scale: 150.0, ..Default::default() }).unwrap();
        let use_ = [&face(5), &face(2), &face(8)]; // the file's own order
        let sizes = [(REG, 24), (MED, 26), (MED, 30), (MED, 54), (LIGHT, 42), (LIGHT, 92), (LIGHT, 136)];
        let mut f = Self::bake(&use_, &sizes);
        for (fi, px) in sizes {
            for a in (33u8..127).map(char::from) { for b in (33u8..127).map(char::from).chain(['\u{2019}']) {
                if let Some(k) = use_[fi].horizontal_kern(a, b, px as f32) { if k != 0.0 { f.kern.insert((fi, px, a, b), k); } }
            } }
        }
        eprintln!("{} kerning pairs", f.kern.len());
        f
    }
    fn bake(use_: &[&fontdue::Font], sizes: &[(usize, u32)]) -> Fonts {
        let mut f = Fonts { g: HashMap::new(), bits: vec![0; (AT * AT) as usize], kern: HashMap::new() };
        let (mut x, mut y, mut row) = (1usize, 1usize, 0usize);
        for &(fi, px) in sizes {
            for ch in (32u8..127).map(|c| c as char).chain(['\u{2013}', '\u{2192}', '\u{2019}', '\u{2212}', '\u{00d7}']) {
                if use_[fi].lookup_glyph_index(ch) == 0 { continue }
                let (m, b) = use_[fi].rasterize(ch, px as f32);
                if x + m.width + 2 > AT as usize { x = 1; y += row + 2; row = 0 }
                assert!(y + m.height + 2 < AT as usize, "font atlas full");
                for r in 0..m.height { f.bits[(y + r) * AT as usize + x..][..m.width].copy_from_slice(&b[r * m.width..][..m.width]) }
                f.g.insert((fi, px, ch), Glyph { x: x as f32, y: y as f32, w: m.width as f32, h: m.height as f32, dx: m.xmin as f32, dy: m.ymin as f32, adv: m.advance_width });
                x += m.width + 2;
                row = row.max(m.height);
            }
        }
        f
    }
    pub fn has(&self, face: usize, px: u32, c: char) -> bool { self.g.contains_key(&(face, px, c)) }
    pub fn width(&self, face: usize, px: u32, track: f32, s: &str) -> f32 {
        s.chars().map(|c| self.g[&(face, px, c)].adv + track).sum::<f32>() - track
            + s.chars().zip(s.chars().skip(1)).map(|(a, b)| self.kern.get(&(face, px, a, b)).unwrap_or(&0.0)).sum::<f32>()
    }
}

/// The film's shader, or the same one cut to what a Pi 5 might afford: fewer, larger points on a
/// smaller floor, no lens effects.
fn shader() -> String {
    let mut s = include_str!("shader.wgsl").to_string();
    if PANEL {
        for (a, b) in [("0.0225 * sqrt", "0.0475 * sqrt"), ("1080.0 * 0.5", "360.0"), ("1.0 / 960.0, 1.0 / 540.0", "1.0 / 640.0, 1.0 / 360.0"), ("0.0105 * px", "0.0190 * px"),
            ("smoothstep(9.0, 13.6, r)", "smoothstep(6.4, 10.0, r)"), ("* 0.0035", "* 0.0"), ("rgb * 0.16", "rgb * 0.24")] {
            assert!(s.contains(a), "shader changed: {a}");
            s = s.replace(a, b);
        }
    }
    s
}

pub struct Gpu {
    dev: wgpu::Device, q: wgpu::Queue, ubuf: wgpu::Buffer, bg: wgpu::BindGroup,
    field: wgpu::RenderPipeline, quad_hdr: wgpu::RenderPipeline, quad_hud: wgpu::RenderPipeline,
    down: wgpu::RenderPipeline, up: wgpu::RenderPipeline, comp: wgpu::RenderPipeline,
    hdr: wgpu::TextureView, mips: Vec<wgpu::TextureView>, src_bg: Vec<wgpu::BindGroup>, comp_bg: wgpu::BindGroup,
    out: wgpu::Texture, vb: wgpu::Buffer, read: wgpu::Buffer,
}
const VB_MAX: u64 = 96 << 20;
const MIPS: usize = if PANEL { 3 } else { 7 };
/// Still views, 1920x1080: 8-bit sRGB pictures, and metres from the camera.
#[derive(Default)]
pub struct Plates { pub pics: Vec<Vec<u8>>, pub depths: Vec<Vec<f32>> }
impl Gpu {
    pub fn new(env: &[f32], fonts: &Fonts) -> Gpu { Self::with(env, fonts, &Plates::default()) }
    pub fn with(env: &[f32], fonts: &Fonts, set: &Plates) -> Gpu {
        let inst = wgpu::Instance::new(&wgpu::InstanceDescriptor::default());
        let ad = pollster::block_on(inst.request_adapter(&wgpu::RequestAdapterOptions { power_preference: wgpu::PowerPreference::HighPerformance, ..Default::default() })).expect("no GPU");
        let (dev, q) = pollster::block_on(ad.request_device(&wgpu::DeviceDescriptor { required_limits: ad.limits(), ..Default::default() }, None)).unwrap();
        let sh = dev.create_shader_module(wgpu::ShaderModuleDescriptor { label: None, source: wgpu::ShaderSource::Wgsl(shader().into()) });
        let hf = wgpu::TextureFormat::Rgba16Float;
        let of = wgpu::TextureFormat::Rgba8Unorm;
        let mk = |w: u32, h: u32, format, extra| dev.create_texture(&wgpu::TextureDescriptor { label: None, size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 }, mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2, format, usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING | extra, view_formats: &[] });
        let none = wgpu::TextureUsages::empty();
        let buf = |size, usage| dev.create_buffer(&wgpu::BufferDescriptor { label: None, size, usage, mapped_at_creation: false });
        let ubuf = buf(std::mem::size_of::<Globals>() as u64, wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST);
        let ebuf = buf(env.len() as u64 * 4, wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST);
        q.write_buffer(&ebuf, 0, bytemuck::cast_slice(env));
        let atlas = mk(AT, AT, wgpu::TextureFormat::R8Unorm, wgpu::TextureUsages::COPY_DST);
        q.write_texture(atlas.as_image_copy(), &fonts.bits, wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(AT), rows_per_image: None }, atlas.size());
        let array = |n: usize, format, bytes: &dyn Fn(usize) -> Vec<u8>| {
            let (w, h) = if n == 0 { (1, 1) } else { (W, H) };
            let t = dev.create_texture(&wgpu::TextureDescriptor { label: None, size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: n.max(1) as u32 }, mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2, format, usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST, view_formats: &[] });
            for i in 0..n {
                let to = wgpu::TexelCopyTextureInfo { texture: &t, mip_level: 0, origin: wgpu::Origin3d { x: 0, y: 0, z: i as u32 }, aspect: wgpu::TextureAspect::All };
                q.write_texture(to, &bytes(i), wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(W * 4), rows_per_image: Some(H) }, wgpu::Extent3d { width: W, height: H, depth_or_array_layers: 1 });
            }
            t.create_view(&wgpu::TextureViewDescriptor { dimension: Some(wgpu::TextureViewDimension::D2Array), ..Default::default() })
        };
        let pics = array(set.pics.len(), wgpu::TextureFormat::Rgba8UnormSrgb, &|i| set.pics[i].clone());
        let depths = array(set.depths.len(), wgpu::TextureFormat::R32Float, &|i| bytemuck::cast_slice(&set.depths[i]).to_vec());
        let smp = dev.create_sampler(&wgpu::SamplerDescriptor { mag_filter: wgpu::FilterMode::Linear, min_filter: wgpu::FilterMode::Linear, ..Default::default() });
        let vis = wgpu::ShaderStages::VERTEX_FRAGMENT;
        let te = |b| wgpu::BindGroupLayoutEntry { binding: b, visibility: vis, ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable: true }, view_dimension: wgpu::TextureViewDimension::D2, multisampled: false }, count: None };
        let ta = |b, filterable| wgpu::BindGroupLayoutEntry { binding: b, visibility: vis, ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable }, view_dimension: wgpu::TextureViewDimension::D2Array, multisampled: false }, count: None };
        let be = |b, ty| wgpu::BindGroupLayoutEntry { binding: b, visibility: vis, ty: wgpu::BindingType::Buffer { ty, has_dynamic_offset: false, min_binding_size: None }, count: None };
        let l0 = dev.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor { label: None, entries: &[be(0, wgpu::BufferBindingType::Uniform), be(1, wgpu::BufferBindingType::Storage { read_only: true }), te(2), wgpu::BindGroupLayoutEntry { binding: 3, visibility: vis, ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None }, ta(4, true), ta(5, false)] });
        let l1 = dev.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor { label: None, entries: &[te(0), te(1)] });
        let view = |t: &wgpu::Texture| t.create_view(&Default::default());
        let bg = dev.create_bind_group(&wgpu::BindGroupDescriptor { label: None, layout: &l0, entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: ubuf.as_entire_binding() }, wgpu::BindGroupEntry { binding: 1, resource: ebuf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&view(&atlas)) }, wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::Sampler(&smp) },
            wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&pics) }, wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::TextureView(&depths) }] });
        let hdr = view(&mk(W, H, hf, none));
        let mips: Vec<_> = (1..=MIPS).map(|i| view(&mk(W >> i, H >> i, hf, none))).collect();
        let pair = |a: &wgpu::TextureView, b: &wgpu::TextureView| dev.create_bind_group(&wgpu::BindGroupDescriptor { label: None, layout: &l1, entries: &[wgpu::BindGroupEntry { binding: 0, resource: wgpu::BindingResource::TextureView(a) }, wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(b) }] });
        let dummy = view(&mk(1, 1, hf, none));
        let src_bg = std::iter::once(&hdr).chain(&mips).map(|v| pair(v, &dummy)).collect();
        let comp_bg = pair(&hdr, &mips[0]);
        let layout = dev.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor { label: None, bind_group_layouts: &[&l0, &l1], push_constant_ranges: &[] });
        let prem = wgpu::BlendState::PREMULTIPLIED_ALPHA_BLENDING;
        let one = wgpu::BlendComponent { src_factor: wgpu::BlendFactor::One, dst_factor: wgpu::BlendFactor::One, operation: wgpu::BlendOperation::Add };
        let addb = wgpu::BlendState { color: one, alpha: one };
        let vbl = wgpu::VertexBufferLayout { array_stride: 48, step_mode: wgpu::VertexStepMode::Vertex, attributes: &wgpu::vertex_attr_array![0 => Float32x4, 1 => Float32x2, 2 => Float32x4, 3 => Float32x2] };
        let pipe = |vs: &str, fs: &str, fmt, blend, bufs: &[wgpu::VertexBufferLayout], strip| dev.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some(fs), layout: Some(&layout), multiview: None, cache: None, depth_stencil: None, multisample: Default::default(),
            vertex: wgpu::VertexState { module: &sh, entry_point: Some(vs), compilation_options: Default::default(), buffers: bufs },
            fragment: Some(wgpu::FragmentState { module: &sh, entry_point: Some(fs), compilation_options: Default::default(), targets: &[Some(wgpu::ColorTargetState { format: fmt, blend, write_mask: wgpu::ColorWrites::ALL })] }),
            primitive: wgpu::PrimitiveState { topology: if strip { wgpu::PrimitiveTopology::TriangleStrip } else { wgpu::PrimitiveTopology::TriangleList }, ..Default::default() },
        });
        let qb = std::slice::from_ref(&vbl);
        Gpu {
            field: pipe("vs_field", "fs_field", hf, Some(addb), &[], true),
            quad_hdr: pipe("vs_quad", "fs_quad", hf, Some(prem), qb, false),
            quad_hud: pipe("vs_quad", "fs_quad", of, Some(prem), qb, false),
            down: pipe("vs_full", "fs_down", hf, None, &[], false),
            up: pipe("vs_full", "fs_up", hf, Some(addb), &[], false),
            comp: pipe("vs_full", "fs_comp", of, None, &[], false),
            out: mk(W, H, of, wgpu::TextureUsages::COPY_SRC),
            vb: buf(VB_MAX, wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST),
            read: buf((W * H * 4) as u64, wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST),
            dev, q, ubuf, bg, hdr, mips, src_bg, comp_bg,
        }
    }

    /// `back` is drawn behind the field, `front` over it, `hud` after the grade.
    pub fn frame(&self, gl: &Globals, back: &Batch, front: &Batch, hud: &Batch) -> Vec<u8> {
        self.q.write_buffer(&self.ubuf, 0, bytemuck::bytes_of(gl));
        let (nb, nf, nh) = (back.v.len() as u32, front.v.len() as u32, hud.v.len() as u32);
        assert!((nb + nf + nh) as u64 * 48 < VB_MAX);
        for (o, b) in [(0, back), (nb, front), (nb + nf, hud)] { if !b.v.is_empty() { self.q.write_buffer(&self.vb, o as u64 * 48, bytemuck::cast_slice(&b.v)) } }
        let mut e = self.dev.create_command_encoder(&Default::default());
        let ov = self.out.create_view(&Default::default());
        let mut pass = |view: &wgpu::TextureView, clear: bool, f: &mut dyn FnMut(&mut wgpu::RenderPass)| {
            let mut p = e.begin_render_pass(&wgpu::RenderPassDescriptor { color_attachments: &[Some(wgpu::RenderPassColorAttachment { view, resolve_target: None, ops: wgpu::Operations { load: if clear { wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT) } else { wgpu::LoadOp::Load }, store: wgpu::StoreOp::Store } })], ..Default::default() });
            p.set_bind_group(0, &self.bg, &[]);
            f(&mut p);
        };
        pass(&self.hdr, true, &mut |p| {
            p.set_bind_group(1, &self.src_bg[2], &[]);
            p.set_vertex_buffer(0, self.vb.slice(..));
            p.set_pipeline(&self.quad_hdr);
            p.draw(0..nb, 0..1);
            p.set_pipeline(&self.field);
            p.draw(0..4, 0..POINTS);
            p.set_pipeline(&self.quad_hdr);
            p.draw(nb..nb + nf, 0..1);
        });
        for i in 0..MIPS { pass(&self.mips[i], true, &mut |p| { p.set_pipeline(&self.down); p.set_bind_group(1, &self.src_bg[i], &[]); p.draw(0..3, 0..1) }) }
        for i in (0..MIPS - 1).rev() { pass(&self.mips[i], false, &mut |p| { p.set_pipeline(&self.up); p.set_bind_group(1, &self.src_bg[i + 2], &[]); p.draw(0..3, 0..1) }) }
        pass(&ov, true, &mut |p| {
            p.set_pipeline(&self.comp);
            p.set_bind_group(1, &self.comp_bg, &[]);
            p.draw(0..3, 0..1);
            p.set_pipeline(&self.quad_hud);
            p.set_vertex_buffer(0, self.vb.slice(..));
            p.draw(nb + nf..nb + nf + nh, 0..1);
        });
        e.copy_texture_to_buffer(self.out.as_image_copy(), wgpu::TexelCopyBufferInfo { buffer: &self.read, layout: wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(W * 4), rows_per_image: None } }, self.out.size());
        self.q.submit([e.finish()]);
        let s = self.read.slice(..);
        s.map_async(wgpu::MapMode::Read, |r| r.unwrap());
        self.dev.poll(wgpu::Maintain::Wait);
        let v = s.get_mapped_range().to_vec();
        self.read.unmap();
        v
    }
}
