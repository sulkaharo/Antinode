struct G {
  vp: mat4x4<f32>,
  eye: vec4<f32>,      // xyz, w = tan(fov/2)
  a: vec4<f32>,        // t, field brightness, wave height, focus distance
  b: vec4<f32>,        // aperture px, env rate, env count, exposure
  spk: array<vec4<f32>, 8>,   // x, z, wave gain, -
  col: array<vec4<f32>, 8>,
  plate: vec4<f32>,    // two still views behind it all: layer, weight, layer, weight
  drift: vec4<f32>,    // zoom of the views, zoom of the light, pan
};
@group(0) @binding(0) var<uniform> g: G;
@group(0) @binding(1) var<storage, read> env: array<f32>;
@group(0) @binding(2) var tex: texture_2d<f32>;
@group(0) @binding(3) var smp: sampler;
@group(0) @binding(4) var plates: texture_2d_array<f32>;
@group(0) @binding(5) var depths: texture_2d_array<f32>;

// What to put into the grade so that it comes out looking like c.
fn ungrade(c: vec3<f32>) -> vec3<f32> {
  let m = clamp(max(c.r, max(c.g, c.b)), 1e-5, 0.985);
  return c * (-log(1.0 - m) / m);
}

const SPEED: f32 = 4.2;   // how fast sound crosses the floor, units per second: slow enough to see

fn hash(n: f32) -> f32 { return fract(sin(n * 12.9898) * 43758.5453); }

fn env_at(ch: u32, band: u32, t: f32) -> f32 {
  let x = t * g.b.y;
  if (x < 0.0) { return 0.0; }
  let n = u32(g.b.z);
  let i = min(u32(x), n - 2u);
  let o = (ch * 3u + band) * n;
  return mix(env[o + i], env[o + i + 1u], fract(x));
}

struct FO { @builtin(position) p: vec4<f32>, @location(0) uv: vec2<f32>, @location(1) c: vec3<f32> };

// The floor: a sunflower spiral of points, lifted by what the speakers ACTUALLY played, delayed by
// distance. Where two speakers' rings cross in step, the peaks add: those are the antinodes.
@vertex fn vs_field(@builtin(vertex_index) vi: u32, @builtin(instance_index) ii: u32) -> FO {
  let fi = f32(ii);
  let r = 0.0225 * sqrt(fi);
  let th = fi * 2.39996323;
  let p = vec2<f32>(r * cos(th), r * sin(th));
  var h = 0.0;
  var c = vec3<f32>(0.0);
  for (var s = 0u; s < 8u; s++) {
    let w = g.spk[s].z;
    if (w <= 0.0) { continue; }
    let d = distance(p, g.spk[s].xy);
    let tau = g.a.x - d / SPEED;
    let at = w / (1.0 + 0.42 * d);
    let lo = env_at(s, 0u, tau);
    let mi = env_at(s, 1u, tau);
    let hi = env_at(s, 2u, tau);
    let wl = sin(-tau * SPEED * 3.6);
    let wm = sin(-tau * SPEED * 11.0);
    h += at * (lo * wl * 0.62 + mi * wm * 0.26);
    let crest = 0.30 + 0.70 * smoothstep(-0.2, 1.0, wl * lo + wm * mi);
    let spark = hi * hi * step(0.93, hash(fi + floor(tau * 24.0) * 7.13)) * 3.5;
    c += g.col[s].rgb * at * ((lo * 0.7 + mi * 1.1) * crest + spark);
  }
  let edge = 1.0 - smoothstep(9.0, 13.6, r);
  let P = vec3<f32>(p.x, h * g.a.z, p.y);
  var clip = g.vp * vec4<f32>(P, 1.0);
  let lum = 0.5 + hash(fi) * 0.8;
  let amb = vec3<f32>(0.020, 0.034, 0.042) * lum;
  let bright = (amb + c * lum * (1.0 + 2.2 * max(h, 0.0))) * edge * g.a.y;
  // size in pixels: perspective plus a circle of confusion
  let px = 1080.0 * 0.5 / g.eye.w / max(clip.w, 0.05);
  let base = max(0.0105 * px, 0.75);
  let coc = g.b.x * abs(clip.w - g.a.w) / max(clip.w, 0.3);
  let size = min(base + coc, 34.0);
  let q = vec2<f32>(f32((vi & 1u)) * 2.0 - 1.0, f32((vi >> 1u) & 1u) * 2.0 - 1.0);
  var o: FO;
  clip = vec4<f32>(clip.xy + q * size * vec2<f32>(1.0 / 960.0, 1.0 / 540.0) * clip.w, clip.z, clip.w);
  if (clip.w < 0.12) { clip = vec4<f32>(3.0, 3.0, 0.0, 1.0); }
  o.p = clip;
  o.uv = q;
  o.c = bright * min(1.0, (0.0105 * px) / 0.75) * (base * base) / (size * size) * 1.35;
  return o;
}
@fragment fn fs_field(i: FO) -> @location(0) vec4<f32> {
  let d = dot(i.uv, i.uv);
  return vec4<f32>(i.c * exp(-d * 2.6) * step(d, 1.0) * 1.6, 0.0);
}

// Everything else: premultiplied quads. kind 0 line, 1 glow, 2 glyph, 3 solid, 4 disc.
// Plus 8 for each depth layer: hidden where something in that view stands nearer.
struct QI { @location(0) p: vec4<f32>, @location(1) uv: vec2<f32>, @location(2) c: vec4<f32>, @location(3) k: vec2<f32> };
struct QO { @builtin(position) p: vec4<f32>, @location(0) uv: vec2<f32>, @location(1) c: vec4<f32>, @location(2) k: vec2<f32> };
@vertex fn vs_quad(i: QI) -> QO { return QO(i.p, i.uv, i.c, i.k); }
@fragment fn fs_quad(i: QO) -> @location(0) vec4<f32> {
  let dl = floor(i.k.x / 8.0);
  let k = i.k.x - 8.0 * dl;
  var seen = 1.0;
  if (dl > 0.5) { seen = smoothstep(-0.03, 0.03, textureLoad(depths, vec2<i32>(i.p.xy), i32(dl) - 1, 0).r + 0.02 - 1.0 / i.p.w); }
  let gl = textureSampleLevel(tex, smp, i.uv, 0.0).r;
  let d = length(i.uv);
  var a = 1.0;
  if (k < 0.5) { a = clamp((1.0 - abs(i.uv.y)) * i.k.y, 0.0, 1.0); }
  else if (k < 1.5) { a = max(exp(-d * d * 5.0) - 0.0067, 0.0); }
  else if (k < 2.5) { a = gl; }
  else if (k < 3.5) { a = 1.0; }
  else { a = clamp((1.0 - d) * i.k.y, 0.0, 1.0); }
  return i.c * a * seen;
}

struct PO { @builtin(position) p: vec4<f32>, @location(0) uv: vec2<f32> };
@vertex fn vs_full(@builtin(vertex_index) vi: u32) -> PO {
  let q = vec2<f32>(f32((vi << 1u) & 2u), f32(vi & 2u));
  return PO(vec4<f32>(q * 2.0 - 1.0, 0.0, 1.0), vec2<f32>(q.x, 1.0 - q.y));
}
@group(1) @binding(0) var src: texture_2d<f32>;
@group(1) @binding(1) var bloom: texture_2d<f32>;
@fragment fn fs_down(i: PO) -> @location(0) vec4<f32> {
  let e = 1.0 / vec2<f32>(textureDimensions(src));
  var s = textureSampleLevel(src, smp, i.uv, 0.0) * 4.0;
  s += textureSampleLevel(src, smp, i.uv + e * vec2<f32>(-1.0, -1.0), 0.0);
  s += textureSampleLevel(src, smp, i.uv + e * vec2<f32>(1.0, -1.0), 0.0);
  s += textureSampleLevel(src, smp, i.uv + e * vec2<f32>(-1.0, 1.0), 0.0);
  s += textureSampleLevel(src, smp, i.uv + e * vec2<f32>(1.0, 1.0), 0.0);
  return min(s / 8.0, vec4<f32>(40.0));
}
@fragment fn fs_up(i: PO) -> @location(0) vec4<f32> {
  let e = 1.0 / vec2<f32>(textureDimensions(src));
  var s = vec4<f32>(0.0);
  for (var y = -1; y <= 1; y++) { for (var x = -1; x <= 1; x++) {
    let w = f32((2 - abs(x)) * (2 - abs(y)));
    s += textureSampleLevel(src, smp, i.uv + e * vec2<f32>(f32(x), f32(y)), 0.0) * w;
  } }
  return s / 16.0;
}
@fragment fn fs_comp(i: PO) -> @location(0) vec4<f32> {
  let v = i.uv - 0.5;
  // a trace of lens dispersion toward the corners
  let ca = v * dot(v, v) * 0.0035;
  let zl = max(g.drift.y, 1.0);
  let zp = max(g.drift.x, 1.0);
  let luv = v / zl + 0.5 + g.drift.zw * (zl - 1.0);
  let puv = v / zp + 0.5 + g.drift.zw * (zp - 1.0);
  var c = vec3<f32>(textureSampleLevel(src, smp, luv + ca, 0.0).r, textureSampleLevel(src, smp, luv, 0.0).g, textureSampleLevel(src, smp, luv - ca, 0.0).b);
  let shade = 1.0 - clamp(textureSampleLevel(src, smp, luv, 0.0).a, 0.0, 1.0);
  for (var k = 0; k < 2; k++) {
    let q = select(g.plate.xy, g.plate.zw, k == 1);
    if (q.y > 0.0) { c += ungrade(textureSampleLevel(plates, smp, puv, i32(q.x + 0.5), 0.0).rgb) * q.y * shade; }
  }
  c += textureSampleLevel(bloom, smp, luv, 0.0).rgb * 0.16;
  c *= g.b.w * (1.0 - 0.85 * dot(v, v));
  c += vec3<f32>(0.0043, 0.0052, 0.0061);             // the panel's ink, #0E1012, as the black level
  let m = max(c.r, max(c.g, c.b));                    // roll off by the brightest channel: hue survives
  let t = 1.0 - exp(-m);
  c = mix(c * t / max(m, 1e-5), vec3<f32>(t), smoothstep(1.5, 9.0, m) * 0.7);
  var s = select(1.055 * pow(c, vec3<f32>(1.0 / 2.4)) - 0.055, c * 12.92, c <= vec3<f32>(0.0031308));
  let n = hash(dot(i.p.xy, vec2<f32>(1.0, 1.731)) + fract(g.a.x * 7.77) * 91.0) + hash(dot(i.p.xy, vec2<f32>(2.113, 1.0)) + 17.0 + fract(g.a.x * 5.31) * 53.0) - 1.0;
  s += n * 1.3 / 255.0;                               // dither, or the dark gradients band in H.264
  return vec4<f32>(s, 1.0);
}
