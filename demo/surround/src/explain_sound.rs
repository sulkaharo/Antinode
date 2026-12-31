//! The explainer's script and sound. Every caption's time on screen follows from its word count, and
//! every room sound is a dry signal played through the REAL measured response of one seat.
use crate::score::{mtof, saw, smooth, Rng, Svf, SR};
use rustfft::{num_complex::Complex32, FftPlanner};
use std::f32::consts::{PI, TAU};

pub struct Line { pub id: &'static str, pub text: &'static str, pub extra: f32 }
const fn l(id: &'static str, text: &'static str, extra: f32) -> Line { Line { id, text, extra } }
/// `|` breaks the line; `extra` is time on top of reading time, for something to watch or hear.
/// `*loud*`, `_quiet_` and `^speaker or fix^` take the colour the pictures use for the same thing.
pub const SCRIPT: &[Line] = &[
    l("c1", "Any sound travels through the air until it hits something.|Take your voice, for example.", 0.6),
    l("c2", "A hard wall sends it back, like a ball bouncing off.|That\u{2019}s an *echo.*", 1.0),
    l("d1", "Now hold one steady note. The echo runs back|through the sound that\u{2019}s still going out.", 0.6),
    l("d2", "Added together they make a wave that stands still,|with *loud* spots and _dead_ spots that never move.", 2.0),
    l("d3", "Where the two line up, the wave is *about twice as tall,*|and that sounds clearly louder.", 1.2),
    l("c3", "Curtains and sofas soak up some of the sound,|so _less comes back._", 1.0),
    l("c4", "That\u{2019}s why a clap *rings* in an empty room,|and stops short in a furnished one.", 1.0),
    l("a1", "^Speakers^ do this too. The sound spreads out|all over the room.", 0.6),
    l("a2", "Some of it comes ^straight to you.^", 1.4),
    l("a3", "The rest *bounces* off the walls, floor and ceiling first,|and gets to you a moment later.", 0.7),
    l("a4", "So you never hear the speaker alone.|You hear ^the speaker^ and *the room* together.", 0.4),
    l("ph1", "A note pushes and pulls on the air, over and over.|^Phase^ is how far through that cycle it is.", 1.6),
    l("ph2", "Phase depends on distance. Take a few steps, and the|same wave reaches you on a _pull_ instead of a *push.*", 1.6),
    l("b1", "Take one bass note. This is it coming|^straight from the speaker.^", 1.0),
    l("b2", "And this is its *echo,* coming back off the wall.", 0.8),
    l("b3", "Where this person is, the two arrive ^in phase.^|They push together, and the note gets *louder.*", 1.0),
    l("b4", "Closer to the wall, they arrive _out of phase._ One pulls|while the other pushes, and you can _barely hear it._", 1.8),
    l("b5", "In a real room, echoes come off every wall.|Listen as someone walks across it.", 8.1),
    l("b6", "The floor is bright where the note is *loud*|and dark where it\u{2019}s _quiet._", 1.0),
    l("b7", "That\u{2019}s why the bass can change|when you move to another seat.", 1.5),
    l("n1", "Here are eight notes, all played ^equally loud.^", 5.0),
    l("n2", "And here they are from one speaker|in a real living room.", 4.0),
    l("n3", "The room has made some *too loud*|and others _too quiet._", 0.4),
    l("w1", "Some notes also *hang around* after they stop.|Their echoes keep bouncing between the walls.", 0.4),
    l("w2", "High notes lose a lot at every bounce.|Deep bass loses *only a little.*", 1.2),
    l("w3", "A note that fits the room\u{2019}s size *builds up* the most,|so it takes the longest to die away.", 2.6),
    l("r2", "In this room, a very low note *hangs on* for half a second|after it stops. A higher one is ^gone almost at once.^", 0.6),
    l("m0", "First, Antinode has to measure the room.", 0.3),
    l("m1", "You put a microphone where you sit,|and each speaker plays a rising tone.", 1.8),
    l("m2", "The line shows how loud each note was at your seat.", 0.3),
    l("m3", "Bumps are notes that came out *too loud.*|Dips came out _too quiet._", 0.8),
    l("m4", "Then you move the microphone along the sofa|and measure again.", 0.8),
    l("m5", "If every seat has the same problem,|^Antinode corrects it.^", 0.8),
    l("m6", "If only one seat has it, Antinode does less,|so the other seats don\u{2019}t get worse.", 0.4),
    l("f1", "Next it needs something to aim for: a smooth line|with a bit more bass and a softer top end.", 0.0),
    l("f2", "Notes that *boom* get turned down.", 1.0),
    l("f3", "_Weak_ notes get turned up, within limits.", 1.0),
    l("f4", "This dip only gets a small lift. Raising it more|would also raise the echo that _cancels_ it.", 0.3),
    l("f5", "Turning down a *booming* note also makes|the ringing it leaves behind ^quieter.^", 0.8),
    l("f5b", "Antinode also looks for the notes that *ring the longest*|and adds a filter made to ^cut that ringing short.^", 1.6),
    l("f6", "High notes have very ^short waves,^ so they change when you|move your head. Antinode mostly makes broad changes there.", 0.4),
    l("f7", "If one speaker is closer to you, it waits a fraction|of a millisecond so both ^arrive together.^", 2.8),
    l("p1", "The result is a ^filter^ that your music passes through|on its way to the speakers.", 0.3),
    l("p2", "The filter itself adds almost no delay.", 0.0),
    l("p3", "The whole system can take as little as ^16 milliseconds,^|less than half a frame of film.", 1.6),
    l("p4", "That\u{2019}s the setting for ^films and music.^ If you only play|music, another one corrects more but adds *22 milliseconds.*", 1.6),
    l("t1", "So far that\u{2019}s all calculated. In a real room,|the result is always a little different.", 1.0),
    l("t2", "So Antinode can check its own work. It plays the|rising tone again, this time ^through the correction.^", 2.0),
    l("t3", "It compares that with the aim, and corrects|part of what\u{2019}s ^still off.^", 2.0),
    l("t4", "Then it measures again, and stops when another round|makes no real difference. ^The best round is kept.^", 1.8),
    l("e1", "Here are the eight notes again, *as the room plays them.*", 4.0),
    l("e1b", "And here they are ^after correction.^", 5.2),
    l("e2", "Now they\u{2019}re ^close to even.^", 0.8),
    l("b0", "Now some music, first *without* correction and then ^with^ it.|Headphones help.", 0.0),
    l("ab", "", COMPARE),
    l("s0", "Antinode works with sets from ^2.0^ stereo|to ^7.1^ surround, with ^low latency.^ It\u{2019}s safe for TV and films.", 2.4),
    l("s1", "Every speaker in a surround set has its own|^frequency response:^ some notes strong, others weak.", 0.6),
    l("s1b", "Then the room changes it again, depending on|where each speaker stands.", 0.8),
    l("s1c", "So Antinode measures every one of them|and ^corrects each one separately.^", 1.6),
    l("s2", "But they also have to work together. The ones beside you|are often closer, so they sound *too early* and *too loud.*", 1.4),
    l("s3", "When a car drives past in a film, one speaker hands|the sound to the next. If they don\u{2019}t match, it *jumps.*", 3.2),
    l("s4", "So on top of fixing each speaker, Antinode matches them|to each other in ^timing,^ ^loudness^ and ^tone.^", 1.4),
    l("s5", "Now the car goes past in ^one smooth movement.^", 4.6),
    l("s6", "If you have a subwoofer, Antinode can send it|the *deep bass* from all the other speakers.", 1.6),
    l("x1", "You won\u{2019}t lose any direction. Below about 80 Hz,|it\u{2019}s _very hard to hear_ where a sound comes from.", 1.6),
    l("x2", "It takes a load off the other speakers. Deep bass is their|hardest work, so without it they can play ^louder and cleaner.^", 0.4),
    l("x3", "It helps with phase too. Bass from seven places arrives|at seven different times, and _some of it cancels._", 0.8),
    l("x4", "From one subwoofer, it ^arrives together.^", 1.8),
    l("s7", "That leaves one place to get right: around 80 Hz,|where the ^speakers^ and the *subwoofer* both play.", 1.4),
    l("s7b", "If the subwoofer is further away, or the crossover filter|delays it, the two are _out of phase_ and those notes go _weak._", 1.4),
    l("s7c", "Antinode measures that, shifts the timing until|they ^line up,^ then sets the subwoofer\u{2019}s level.", 2.0),
    l("s8", "Very deep notes are hard work for a subwoofer,|so Antinode ^limits^ how far it turns them up.", 1.6),
    l("z1", "You can\u{2019}t do much about the walls,|but you can ^tune the speakers^ to them.", 0.6),
];
/// The film's parts: first and last line, and the name in the corner.
pub const PARTS: [(&str, &str, &str); 7] = [("c1", "b7", "Sound bounces"), ("n1", "r2", "Some notes boom, some vanish"), ("m0", "m6", "Measuring your room"), ("f1", "p4", "Working out the correction"), ("t1", "t4", "Tuning"), ("e1", "ab", "Before and after"), ("s0", "s8", "Surround sound and subwoofers")];
/// Seconds of before and after: two long turns, then two short ones.
pub const COMPARE: f32 = 30.0;
pub const T0: f32 = 6.5;
const GAP: f32 = 0.5;
/// The pause before each part, for its number and name alone on the screen.
pub const CARD: f32 = 3.0;
/// When the pause before a part starts, and when the part itself does.
pub fn card(id: &str) -> (f32, f32) { let a = at(id).0; (a - CARD - GAP, a) }
pub const NOTE: f32 = 0.7; // seconds a note
pub const NOTES: [f32; 8] = [49.0, 52.0, 56.0, 57.0, 59.0, 61.0, 62.0, 66.0]; // C#3 E3 G#3 A3 B3 C#4 D4 F#4: where this room does a lot
pub const LEAD: f32 = 2.2; // reading time before a demonstration starts
pub const SWEEP: f32 = 4.0;
pub const LOOP: f32 = 10.0;

pub fn hold(l: &Line) -> f32 {
    if l.text.is_empty() { return l.extra }
    let w = l.text.split(|c: char| c == ' ' || c == '|').filter(|w| !w.is_empty()).count() as f32;
    (1.0 + 0.27 * w).max(3.0) + l.extra
}
/// (start, end) of a line.
pub fn at(id: &str) -> (f32, f32) {
    // worked out once: the sound asks for these at every sample
    static WHEN: std::sync::OnceLock<Vec<(&str, (f32, f32))>> = std::sync::OnceLock::new();
    let w = WHEN.get_or_init(|| {
        let mut t = T0;
        SCRIPT.iter().map(|l| {
            if PARTS.iter().any(|p| p.0 == l.id) { t += CARD }
            let a = t;
            t = a + hold(l) + GAP;
            (l.id, (a, a + hold(l)))
        }).collect()
    });
    w.iter().find(|x| x.0 == id).unwrap_or_else(|| panic!("no line {id}")).1
}
pub fn dur() -> f32 { at("z1").1 + 7.5 }
/// Which version plays `u` seconds into the comparison: long turns first, then short ones.
pub fn corrected(u: f32) -> bool { if u < 2.0 * LOOP { u >= LOOP } else { ((u / 5.0) as i32) % 2 == 1 } }

pub const BEAT: f32 = 0.6;
/// Start of the k-th bass note: through the one-wall part, a rest, then through the walk.
pub fn beat(k: usize) -> Option<f32> {
    let (a, b) = (at("b1").0 + 1.5, at("b4").1 - 0.8);
    let n = ((b - a) / BEAT) as usize;
    if k < n { return Some(a + k as f32 * BEAT) }
    let t = at("b5").0 + 2.6 + (k - n) as f32 * BEAT;
    (t < at("b7").1 - 0.8).then_some(t)
}
/// 1 as a bass note starts, dying away with it.
pub fn thump(t: f32) -> f32 { (0..).map_while(beat).take_while(|b| *b <= t).last().map_or(0.0, |b| smooth((t - b) / 0.03) * (-(t - b) / 0.30).exp()) }

/// The voice at the wall: seconds between words, from mouth to wall, and how much a hard and a soft wall return.
pub const WORD: f32 = 2.3;
pub const REACH: f32 = 0.8;
pub const BACK: [f32; 2] = [0.85, 0.28];
/// Every word that has time to come back before its scene ends.
pub fn words() -> Vec<f32> {
    let run = |a: f32, e: f32| (0..).map(move |k| a + 0.6 + k as f32 * WORD).take_while(move |t| t + 2.0 * REACH <= e + 0.3);
    run(at("c1").0, at("c2").1).chain(run(at("c3").0, at("c3").1)).collect()
}
/// The steady note: when it starts, when it ends, and how long it takes to reach the wall.
pub fn steady() -> (f32, f32) { (at("d1").0 + 0.8, at("d3").1 - 0.5) }
pub const FAR: f32 = 1.9;
/// 0 while the wall is bare, 1 once the curtain hangs there.
pub fn curtain(t: f32) -> f32 { smooth((t - at("c3").0) / 0.7) }
/// The claps: when, and what the empty and the furnished room return at each bounce.
pub fn clap(k: usize) -> f32 { at("c4").0 + 0.6 + 2.7 * k as f32 }
pub const ROOMS: [f32; 2] = [0.86, 0.38];

/// Why a note hangs around: seconds between bounces, and what a bounce leaves of a high and of a low note.
pub const CROSS: f32 = 0.75;
pub const KEEP: [f32; 2] = [0.58, 0.90];
pub fn bounce0() -> f32 { at("w1").0 + 0.9 }
/// The note that fits: when it starts, how long it is played, and its loudness 0..1. Four crossings a second.
pub fn fits0() -> f32 { at("w3").0 + 0.8 }
pub const FITS: f32 = 2.6;
pub fn fits(t: f32) -> f32 {
    let u = t - fits0();
    if u < 0.0 { return 0.0 }
    let full = 1.0 - KEEP[1].powf(4.0 * FITS);
    if u < FITS { (1.0 - KEEP[1].powf(4.0 * u)) / full } else { KEEP[1].powf(4.0 * (u - FITS)) }
}

/// The car: when it sets off, how long it takes, and where it is, 0..4 along left, centre, right, side, back.
pub const DRIVE: f32 = 6.4;
pub fn drive(id: &str) -> f32 { at(id).1 - DRIVE - 0.3 }
/// Unmatched speakers: each has its own loudness and its own tone, and the sound jumps from one to the next.
pub const ODD: [f32; 5] = [0.70, 0.26, 0.85, 1.35, 0.50];
const DULL: [f32; 5] = [900.0, 3600.0, 1100.0, 3200.0, 600.0];
const PAN: [f32; 5] = [-0.85, 0.0, 0.85, 1.0, 0.6];
pub fn along(k: &[f32; 5], x: f32) -> f32 { let i = (x as usize).min(3); mixf(k[i], k[i + 1], x - i as f32) }
pub fn jumpy(x: f32) -> f32 { x.floor() + smooth((x.fract() - 0.44) / 0.12) }
/// The subwoofer against the speakers at the handover, in cycles: late from distance, later still from
/// the crossover filter, then both held together by Antinode.
pub const FARTHER: f32 = 0.38;
pub fn farther(t: f32) -> f32 { FARTHER * smooth((t - at("s7b").0 - 1.0) / 1.6) }
pub fn filtered(t: f32) -> f32 { 0.12 * smooth((t - at("s7b").0 - 3.4) / 1.2) }
pub fn shifted(t: f32) -> f32 { 0.50 * smooth((t - at("s7c").0 - 1.4) / 2.4) }
pub fn lag(t: f32) -> f32 { farther(t) + filtered(t) - shifted(t) }
/// Which way a note comes from: high ones from a speaker, then low ones from the subwoofer (None).
pub const WAYS: [(f32, Option<usize>); 6] = [(1.0, Some(3)), (1.8, Some(0)), (2.6, Some(4)), (3.8, None), (4.7, None), (5.6, None)];
const PAN7: [f32; 7] = [-0.7, 0.0, 0.7, 0.95, 0.6, -0.6, -0.95];
/// How much of the deep bass has moved from the speakers to the subwoofer.
pub fn moved(t: f32) -> f32 { smooth((t - at("x2").0 - 2.4) / 2.4) }
/// The same bass from seven places, in cycles behind the first (larger than life), and 1 once it comes from one.
pub const APART: [f32; 7] = [0.0, 0.14, 0.27, 0.36, 0.45, 0.55, 0.20];
pub fn gather(t: f32) -> f32 { smooth((t - at("x4").0 - 0.2) / 1.8) }
/// When the two rising tones of the tuning part start.
pub fn checks() -> [f32; 2] { [at("t2").0 + LEAD, at("t4").0 + 0.8] }
/// The sets of speakers Antinode knows (`layouts.py`): name, which of the seven play, and whether there is a subwoofer.
pub const SETS: [(&str, &[usize], bool); 7] = [("2.0", &[0, 2], false), ("2.1", &[0, 2], true), ("3.1", &[0, 1, 2], true), ("4.0", &[0, 2, 4, 5], false), ("4.1", &[0, 2, 4, 5], true), ("5.1", &[0, 1, 2, 4, 5], true), ("7.1", &[0, 1, 2, 3, 4, 5, 6], true)];
/// The note that glides through the handover: Hz.
pub fn glide(t: f32) -> f32 { 28.0 * 8.0f32.powf(((t - at("s7").0 - 0.9) / 5.2).clamp(0.0, 1.0)) }
/// Each surround speaker in turn plays the same chord: in its own voice, then corrected.
pub fn turn(id: &str, k: usize) -> f32 { at(id).0 + 0.7 + 0.6 * k as f32 }
/// What the seven speakers do to a note, -1..1, `u` from low to high: small ones run out of bass first.
pub fn voice(k: usize, u: f32) -> f32 {
    let (low, s) = ([0.06, 0.20, 0.06, 0.32, 0.40, 0.40, 0.32][k], k as f32 * 1.7);
    let bumps = 0.34 * (u * 7.0 + s).sin() + 0.22 * (u * 13.0 + 2.1 * s).sin();
    (bumps + 0.25) * smooth((u - low + 0.10) / 0.22) - 0.95 * (1.0 - smooth((u - low + 0.10) / 0.22))
}

fn mixf(a: f32, b: f32, u: f32) -> f32 { a + (b - a) * u }
pub type St = [Vec<f32>; 2];
/// `fades`: how a stopped note dies away, dB from its own level, every 5 ms: a low and a higher one in the room, then a
/// booming one before and after correction (both from the level before).
pub struct Sound { pub out: St, pub note_db: [[f32; 8]; 3], pub fades: [Vec<f32>; 4] }
/// The notes of `fades`: the low one and the higher one, and the one that booms. Hz.
pub const FADES: [f32; 3] = [50.0, 294.0, 85.0];
/// When the low and the higher note stop, in r2.
pub fn stops() -> [f32; 2] { [at("r2").0 + 1.5, at("r2").0 + 4.0] }

/// A steady note through `h`, stopped after `on` seconds.
fn stopped(h: &[f32], f: f32, on: f32) -> Vec<f32> {
    let x: Vec<f32> = (0..secs(on)).map(|i| { let u = i as f32 / SR as f32; (TAU * f * u).sin() * smooth(u / 0.05) * smooth((on - u) / 0.02) }).collect();
    conv(&x, h)
}
/// The level of `f` in it from the moment it stops, dB, averaged over three cycles or 40 ms. Where it dips and comes
/// back, the line stays at what is still to come, so it only ever falls.
fn fade(y: &[f32], f: f32, on: f32) -> Vec<f32> {
    let n = secs((3.0 / f).max(0.04));
    let mut v: Vec<f32> = (0..180).map(|k| {
        let i = secs(on + k as f32 * 0.005) - n / 2;
        let (a, b) = (i..i + n).fold((0.0f64, 0.0f64), |(a, b), j| { let p = std::f64::consts::TAU * f as f64 * j as f64 / SR as f64; (a + y[j] as f64 * p.cos(), b + y[j] as f64 * p.sin()) });
        20.0 * ((a * a + b * b).sqrt() as f32 * 2.0 / n as f32).max(1e-9).log10()
    }).collect();
    for k in (0..179).rev() { v[k] = v[k].max(v[k + 1]) }
    v
}

fn conv(x: &[f32], h: &[f32]) -> Vec<f32> {
    let n = (x.len() + h.len()).next_power_of_two();
    let mut p = FftPlanner::new();
    let (f, b) = (p.plan_fft_forward(n), p.plan_fft_inverse(n));
    let pad = |v: &[f32]| { let mut c: Vec<Complex32> = v.iter().map(|&x| Complex32::new(x, 0.0)).collect(); c.resize(n, Complex32::default()); c };
    let (mut a, mut k) = (pad(x), pad(h));
    f.process(&mut a);
    f.process(&mut k);
    for (a, k) in a.iter_mut().zip(&k) { *a *= k / n as f32 }
    b.process(&mut a);
    a[..x.len() + h.len()].iter().map(|c| c.re).collect()
}
/// Loudness as BS.1770 weighs it, without gating, dB.
pub fn loud(s: &St) -> f32 {
    let bi = |x: &[f32], b: [f64; 3], a: [f64; 2]| -> Vec<f32> {
        let (mut z1, mut z2) = (0.0f64, 0.0f64);
        x.iter().map(|&x| { let x = x as f64; let y = b[0] * x + z1; z1 = b[1] * x - a[0] * y + z2; z2 = b[2] * x - a[1] * y; y as f32 }).collect()
    };
    let e: f64 = s.iter().map(|c| {
        let y = bi(c, [1.53512485958697, -2.69169618940638, 1.19839281085285], [-1.69065929318241, 0.73248077421585]);
        let y = bi(&y, [1.0, -2.0, 1.0], [-1.99004745483398, 0.99007225036621]);
        y.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / y.len() as f64
    }).sum();
    -0.691 + 10.0 * e.max(1e-20).log10() as f32
}
fn to_loud(mut s: St, db: f32) -> St {
    let g = 10f32.powf((db - loud(&s)) / 20.0);
    for c in &mut s { for v in c.iter_mut() { *v *= g } }
    s
}
fn add(out: &mut St, t: f32, s: &St, g: f32) {
    let o = (t * SR as f32) as usize;
    for c in 0..2 { for (i, v) in s[c].iter().enumerate() { if o + i < out[c].len() { out[c][o + i] += v * g } } }
}
fn st(n: usize) -> St { [vec![0.0; n], vec![0.0; n]] }
fn secs(t: f32) -> usize { (t * SR as f32) as usize }

fn eight() -> Vec<f32> {
    let mut v = vec![0.0; secs(8.0 * NOTE)];
    for (k, m) in NOTES.iter().enumerate() {
        let f = mtof(*m);
        for i in 0..secs(NOTE) {
            let u = i as f32 / SR as f32;
            let e = smooth(u / 0.02) * smooth((NOTE - 0.12 - u) / 0.06);
            // nearly pure: overtones would paper over exactly the holes this is here to show
            v[secs(k as f32 * NOTE) + i] += e * ((TAU * f * u).sin() + 0.06 * (TAU * 2.0 * f * u).sin());
        }
    }
    v
}

struct Tune { s: St, r: Rng }
impl Tune {
    fn put(&mut self, i: usize, v: f32, pan: f32) {
        if i < self.s[0].len() { let a = (pan + 1.0) * PI / 4.0; self.s[0][i] += v * a.cos(); self.s[1][i] += v * a.sin() }
    }
    fn bass(&mut self, t: f32, m: f32, len: f32, a: f32) {
        let f = mtof(m);
        let (mut ph, mut flt) = (0.0, Svf::default());
        for n in 0..secs(len) {
            let u = n as f32 / SR as f32;
            let e = smooth(u / 0.008) * smooth((len - u) / 0.05) * (0.6 + 0.4 * (-u / 0.3).exp());
            ph = (ph + f / SR as f32).fract();
            let v = (TAU * f * u).sin() * 0.8 + flt.run(saw(ph, f / SR as f32), 500.0 + 900.0 * (-u / 0.1).exp(), 0.9).0 * 0.35;
            self.put(secs(t) + n, v * e * a, 0.0);
        }
    }
    fn pluck(&mut self, t: f32, m: f32, a: f32, d: f32, pan: f32) {
        let f = mtof(m);
        for n in 0..secs(d * 6.0) {
            let u = n as f32 / SR as f32;
            let md = (TAU * f * 2.0 * u).sin() * 1.1 * (-u / (d * 0.4)).exp();
            self.put(secs(t) + n, (TAU * f * u + md).sin() * (-u / d).exp() * smooth(u / 0.003) * a, pan);
        }
    }
    fn pad(&mut self, t: f32, len: f32, m: f32, a: f32, cut: f32) {
        for k in 0..4 {
            let f = mtof(m + (k as f32 - 1.5) * 0.06);
            let (mut ph, mut flt) = ((k as f32 * 0.37 + m * 0.13).fract(), Svf::default());
            for n in 0..secs(len) {
                let u = n as f32 / SR as f32;
                ph = (ph + f / SR as f32).fract();
                let v = flt.run(saw(ph, f / SR as f32), cut, 0.7).0 * smooth(u / 0.9) * smooth((len - u) / 0.9);
                self.put(secs(t) + n, v * a, (k as f32 - 1.5) * 0.5);
            }
        }
    }
    fn hit(&mut self, t: f32, a: f32, fc: f32, d: f32, high: bool, pan: f32) {
        let mut f = Svf::default();
        for n in 0..secs(d * 7.0) {
            let u = n as f32 / SR as f32;
            let (_, b, h) = f.run(self.r.n(), fc, 0.9);
            self.put(secs(t) + n, if high { h } else { b * 1.5 } * a * (-u / d).exp() * (u / 0.001).min(1.0), pan);
        }
    }
    fn kick(&mut self, t: f32, a: f32) {
        let mut ph = 0.0;
        for n in 0..secs(0.4) {
            let u = n as f32 / SR as f32;
            ph += (50.0 + 140.0 * (-u / 0.022).exp()) / SR as f32;
            self.put(secs(t) + n, (TAU * ph).sin() * (-u / 0.12).exp() * smooth((0.4 - u) / 0.05) * a, 0.0);
        }
    }
}

/// Four bars in D: a walking bass and a tune, over chords and light drums.
fn music(loops: usize) -> St {
    let mut q = Tune { s: st(secs(LOOP * loops as f32)), r: Rng::new(77) };
    let b = LOOP / 16.0;
    const CH: [[f32; 3]; 4] = [[62.0, 66.0, 69.0], [59.0, 62.0, 66.0], [59.0, 62.0, 67.0], [61.0, 64.0, 69.0]];
    const BASS: [[f32; 4]; 4] = [[50.0, 45.0, 50.0, 54.0], [47.0, 54.0, 59.0, 54.0], [43.0, 50.0, 55.0, 50.0], [45.0, 52.0, 57.0, 52.0]];
    const LEADN: [f32; 32] = [66., 0., 62., 64., 66., 0., 69., 0., 66., 62., 59., 0., 61., 62., 0., 0., 59., 62., 67., 0., 66., 62., 0., 64., 61., 0., 64., 69., 67., 64., 61., 0.];
    for lp in 0..loops {
        let t0 = lp as f32 * LOOP;
        for bar in 0..4 {
            let t = t0 + bar as f32 * 4.0 * b;
            for m in CH[bar] { q.pad(t, 4.0 * b + 0.5, m, 0.045, 1500.0) }
            for (k, m) in BASS[bar].iter().enumerate() { q.bass(t + k as f32 * b, *m, b * 0.86, 0.34) }
            for k in 0..4 {
                if k % 2 == 0 { q.kick(t + k as f32 * b, 0.5) } else { q.hit(t + k as f32 * b, 0.22, 1700.0, 0.06, false, 0.05) }
                q.hit(t + (k as f32 + 0.5) * b, 0.10, 7500.0, 0.03, true, 0.3);
                q.hit(t + k as f32 * b, 0.05, 8500.0, 0.02, true, 0.3);
            }
        }
        for (k, m) in LEADN.iter().enumerate() { if *m > 0.0 { q.pluck(t0 + k as f32 * b * 0.5, *m, 0.24, 0.24, if k % 2 == 0 { -0.35 } else { 0.35 }) } }
    }
    q.s
}

/// Quiet chords under the talking, silent wherever there is something to listen to.
fn bed(total: f32) -> St {
    let mut q = Tune { s: st(secs(total)), r: Rng::new(5) };
    const CH: [[f32; 4]; 4] = [[50.0, 57.0, 62.0, 66.0], [47.0, 54.0, 62.0, 66.0], [55.0, 59.0, 62.0, 69.0], [45.0, 57.0, 61.0, 64.0]];
    let mut t = 0.3;
    let mut k = 0;
    while t < total - 3.0 {
        for m in CH[k % 4] { q.pad(t, 7.2f32.min(total - 0.2 - t), m, 0.05, 750.0) }
        q.pluck(t + 1.5, CH[k % 4][3] + 12.0, 0.05, 0.5, -0.4);
        q.pluck(t + 3.75, CH[k % 4][2] + 12.0, 0.04, 0.5, 0.4);
        t += 6.0;
        k += 1;
    }
    let quiet: Vec<(f32, f32)> = [("c1", "c4"), ("w1", "w3"), ("b1", "b7"), ("n1", "n2"), ("m1", "m1"), ("t2", "t2"), ("t4", "t4"), ("e1", "e1b"), ("r2", "r2"), ("ab", "ab"), ("s1", "s1c"), ("s3", "s3"), ("s5", "s7c")].iter().map(|(a, b)| (at(a).0, at(b).1 + 0.2)).collect();
    for i in 0..q.s[0].len() {
        let t = i as f32 / SR as f32;
        let g = quiet.iter().map(|&(a, b)| 1.0 - smooth((t - a + 1.4) / 1.4) * (1.0 - smooth((t - b) / 1.6))).fold(1.0, f32::min) * smooth((total - 0.4 - t) / 3.0);
        for c in 0..2 { q.s[c][i] *= g }
    }
    q.s
}

fn tick(out: &mut St, t: f32, a: f32, f: f32, pan: f32) {
    let mut q = Tune { s: st(secs(0.6)), r: Rng::new(9) };
    q.pluck(0.0, 69.0 + 12.0 * (f / 440.0).log2(), a, 0.07, pan);
    add(out, t, &q.s, 1.0);
}

/// `ir`: before L, before R, after L, after R. `ticks`: (time, level, pan) of the pulse's departures and
/// arrivals; `level`: how loud the bass note is where the listener is, over time.
pub fn compose(ir: &[Vec<f32>], ticks: &[(f32, f32, f32)], level: &dyn Fn(f32) -> f32) -> Sound {
    let total = dur();
    let mut out = st(secs(total));
    let b = bed(total);
    add(&mut out, 0.0, &to_loud(b, -29.0), 1.0);
    for &(t, a, p) in ticks { tick(&mut out, t, if t > at("s1").0 { 0.19 } else { 0.30 } * a, 880.0, p) }

    // one bass note, over and over, as loud as the picture says it is at that moment
    let mut k = 0;
    while let Some(t0) = beat(k) {
        k += 1;
        for i in 0..secs(BEAT * 1.6) {
            let u = i as f32 / SR as f32;
            let e = smooth(u / 0.012) * (-u / 0.30).exp() * smooth((BEAT * 1.6 - u) / 0.15) * level(t0 + u) * 0.17;
            let v = (TAU * 110.0 * u).sin() + 0.30 * (TAU * 220.0 * u).sin() + 0.10 * (TAU * 330.0 * u).sin();
            for c in 0..2 { out[c][secs(t0) + i] += v * e }
        }
    }

    // a word and its echo
    for t0 in words() {
        for (t, a) in [(t0, 1.0), (t0 + 2.0 * REACH, mixf(BACK[0], BACK[1], curtain(t0 + REACH)))] { tick(&mut out, t, 0.34 * a, 440.0, 0.0) }
    }
    // the steady note
    let (a, e) = steady();
    for i in secs(a)..secs(e) {
        let t = i as f32 / SR as f32;
        let v = ((TAU * 110.0 * (t - a)).sin() + 0.3 * (TAU * 220.0 * (t - a)).sin()) * 0.075 * smooth((t - a) / 0.15) * smooth((e - t) / 0.4);
        for c in 0..2 { out[c][i] += v }
    }
    // the same clap twice; an ordinary bare room rings for 1.5 s, a well furnished one for 0.25 s
    let mut n = Rng::new(5);
    let burst: Vec<f32> = (0..secs(0.05)).map(|i| { let u = i as f32 / SR as f32; n.n() * smooth(u / 0.001) * (-u / 0.009).exp() }).collect();
    for (k, t60) in [1.5f32, 0.25].into_iter().enumerate() {
        let t0 = secs(clap(k));
        for c in 0..2 {
            let mut lp = 0.0;
            for i in 0..secs(2.5) {
                let u = i as f32 / SR as f32;
                lp += 0.35 * (n.n() - lp);
                let tail = lp * 0.62 * smooth(u / 0.02) * (-6.9 * u / t60).exp() * smooth((2.5 - u) / 0.3);
                out[c][t0 + i] += 0.62 * (burst.get(i).unwrap_or(&0.0) + tail);
            }
        }
    }

    // the bounces: a high tick and a low thump, each as strong as what is left of it
    for k in 1.. {
        let t0 = bounce0() + k as f32 * CROSS;
        if t0 > at("w2").1 - 0.3 { break }
        tick(&mut out, t0, 0.22 * KEEP[0].powi(k), 1760.0, 0.0);
        for i in 0..secs(0.5) {
            let u = i as f32 / SR as f32;
            let v = ((TAU * 110.0 * u).sin() + 0.3 * (TAU * 220.0 * u).sin()) * smooth(u / 0.01) * (-u / 0.12).exp() * smooth((0.5 - u) / 0.1) * 0.20 * KEEP[1].powi(k);
            for c in 0..2 { out[c][secs(t0) + i] += v }
        }
    }
    // the note that fits, building up and dying away
    for i in secs(fits0())..secs(at("w3").1) {
        let (t, u) = (i as f32 / SR as f32, i as f32 / SR as f32 - fits0());
        let v = ((TAU * 110.0 * u).sin() + 0.3 * (TAU * 220.0 * u).sin()) * fits(t) * smooth((at("w3").1 - t) / 0.4) * 0.12;
        for c in 0..2 { out[c][i] += v }
    }

    // two soft notes as each part's name comes up, for anyone looking elsewhere
    for (id, ..) in PARTS {
        for (d, f) in [(0.5, 440.0f32), (0.72, 587.3)] {
            for i in 0..secs(1.8) {
                let u = i as f32 / SR as f32;
                let v = ((TAU * f * u).sin() + 0.25 * (TAU * 2.0 * f * u).sin()) * smooth(u / 0.01) * (-u / 0.45).exp() * smooth((1.8 - u) / 0.3) * 0.055;
                for c in 0..2 { out[c][secs(card(id).0 + d) + i] += v }
            }
        }
    }
    // a car going round: a simulation, first through speakers that do not match, then through ones that do
    for (id, even) in [("s3", false), ("s5", true)] {
        let mut f = [Svf::default(), Svf::default()];
        for i in 0..secs(DRIVE) {
            let u = i as f32 / SR as f32;
            let x = (u / DRIVE * 4.0).min(4.0);
            let x = if even { x } else { jumpy(x) };
            let (g, fc, pan) = if even { (1.0, 1700.0, along(&PAN, x)) } else { (along(&ODD, x), along(&DULL, x), along(&PAN, x)) };
            let hum: f32 = (1..6).map(|h| (TAU * 82.0 * h as f32 * u + 0.6 * (TAU * 5.1 * u).sin()).sin() / h as f32).sum();
            let v = (f[0].run(n.n(), fc, 0.8).0 * 0.62 + f[1].run(hum, fc, 0.7).0 * 0.20) * g * smooth(u / 0.7) * smooth((DRIVE - u) / 0.8) * if even { 0.27 } else { 0.19 };
            let a = (pan + 1.0) * PI / 4.0;
            for (c, w) in [a.cos(), a.sin()].into_iter().enumerate() { out[c][secs(drive(id)) + i] += v * w * 1.3 }
        }
    }
    // the seven speakers one after another
    for (id, even) in [("s1", false), ("s1c", true)] {
        for (k, pan) in PAN7.into_iter().enumerate() {
            let (mut f, mut saws) = ([Svf::default(); 6], [0.0f32; 4]);
            const CHORD: [f32; 4] = [110.0, 220.0, 329.6, 554.4];
            let a = (pan + 1.0) * PI / 4.0;
            for i in 0..secs(0.5) {
                let u = i as f32 / SR as f32;
                // a soft strummed chord: rich enough to carry a tone colour, and easy on the ears
                let lp = CHORD.iter().zip(&mut saws).enumerate().map(|(j, (f, p))| { let w = u - 0.018 * j as f32; if w < 0.0 { return 0.0 } *p = (*p + f / SR as f32).fract(); saw(*p, f / SR as f32) * smooth(w / 0.006) * (-w / 0.20).exp() }).sum::<f32>() * 0.25;
                // six bands an octave and a bit apart, each as strong as the drawn curve says
                let v: f32 = f.iter_mut().enumerate().map(|(j, f)| {
                    let x = (j as f32 + 0.5) / 6.0;
                    f.run(lp, 110.0 * 2.2f32.powi(j as i32), 0.9).1 * 10f32.powf(if even { 0.0 } else { voice(k, x) * 14.0 } / 20.0) * [0.8, 0.8, 0.9, 1.1, 1.4, 1.8][j]
                }).sum();
                let v = v * smooth(u / 0.02) * smooth((0.5 - u) / 0.15) * if even { 0.27 } else { 0.16 };
                for (c, w) in [a.cos(), a.sin()].into_iter().enumerate() { out[c][secs(turn(id, k)) + i] += v * w }
            }
        }
    }
    // deep notes going to the subwoofer, then one note at the handover as its two halves come into step
    for k in 0..8 {
        let t0 = at("s6").0 + 1.0 + 0.8 * k as f32;
        if t0 > at("s6").1 - 0.6 { break }
        for i in 0..secs(0.7) {
            let u = i as f32 / SR as f32;
            let v = ((TAU * 55.0 * u).sin() + 0.35 * (TAU * 110.0 * u).sin()) * smooth(u / 0.015) * (-u / 0.25).exp() * smooth((0.7 - u) / 0.1) * 0.22;
            for c in 0..2 { out[c][secs(t0) + i] += v }
        }
    }
    // high notes from one side or the other, then low ones that could be anywhere
    for (d, from) in WAYS {
        for i in 0..secs(0.7) {
            let u = i as f32 / SR as f32;
            let end = smooth(u / 0.006) * smooth((0.7 - u) / 0.1);
            let (v, pan) = match from {
                Some(k) => (((TAU * 1318.5 * u).sin() + 0.4 * (TAU * 2637.0 * u).sin()) * (-u / 0.16).exp() * 0.13, PAN7[k]),
                None => ((TAU * 60.0 * u).sin() * smooth(u / 0.02) * (-u / 0.28).exp() * 0.30, 0.0),
            };
            let a = (pan + 1.0) * PI / 4.0;
            for (c, w) in [a.cos(), a.sin()].into_iter().enumerate() { out[c][secs(at("x1").0 + d) + i] += v * w * end * 1.3 }
        }
    }
    // deep bass under a chord: moving it to the subwoofer does not change the sum
    let (a, e) = (at("x2").0 + 0.4, at("x2").1);
    for i in secs(a)..secs(e) {
        let u = i as f32 / SR as f32 - a;
        let hi: f32 = [440.0f32, 554.4, 659.3].iter().map(|f| (TAU * f * u).sin()).sum();
        let v = ((TAU * 55.0 * u).sin() * 0.085 + hi * 0.010) * smooth(u / 0.4) * smooth((e - a - u) / 0.5);
        for c in 0..2 { out[c][i] += v }
    }
    // one bass note from seven places, then from one
    let (a, e) = (at("x3").0 + 0.6, at("x4").1);
    for i in secs(a)..secs(e) {
        let t = i as f32 / SR as f32;
        let g = 1.0 - gather(t);
        let v = APART.iter().map(|p| (TAU * (80.0 * (t - a) - p * g)).sin()).sum::<f32>() / 7.0 * 0.12 * smooth((t - a) / 0.3) * smooth((e - t) / 0.5);
        for c in 0..2 { out[c][i] += v }
    }
    // a note gliding from the subwoofer's range into the speakers'
    let (a, e, mut ph) = (at("s7").0 + 0.5, at("s7").1, 0.0f32);
    for i in secs(a)..secs(e) {
        let t = i as f32 / SR as f32;
        ph = (ph + glide(t) / SR as f32).fract();
        let v = ((TAU * ph).sin() + 0.2 * (TAU * 2.0 * ph).sin()) * 0.10 * smooth((t - a) / 0.4) * smooth((e - t) / 0.5);
        for c in 0..2 { out[c][i] += v }
    }
    let (a, e) = (at("s7b").0 + 0.3, at("s7c").1);
    for i in secs(a)..secs(e) {
        let t = i as f32 / SR as f32;
        let w = |f: f32| (TAU * f * (t - a)).sin() + 0.8 * (TAU * (f * (t - a) - lag(t) * f / 80.0)).sin();
        let v = (w(80.0) + 0.25 * w(160.0)) * 0.055 * smooth((t - a) / 0.2) * smooth((e - t) / 0.5);
        for c in 0..2 { out[c][i] += v }
    }

    // eight notes: dry, in the room, corrected
    let dry = eight();
    let left = |k: usize| { let y = conv(&dry, &ir[k]); [y.clone(), y] };
    let sets = [[dry.clone(), dry.clone()], left(0), left(2)];
    let mut note_db = [[0.0; 8]; 3];
    for (v, (id, s)) in ["n1", "n2", "e1b"].iter().zip(sets).enumerate() {
        let s = to_loud(s, -23.0);
        for k in 0..8 {
            let w = &s[0][secs(k as f32 * NOTE + 0.2)..secs(k as f32 * NOTE + 0.54)];
            note_db[v][k] = 10.0 * (w.iter().map(|x| x * x).sum::<f32>() / w.len() as f32).log10();
        }
        add(&mut out, at(id).0 + LEAD, &s, 1.0);
        // the uncorrected ones once more, right before the corrected ones: nobody remembers them from part two
        if v == 1 { add(&mut out, at("e1").0 + LEAD, &s, 1.0) }
    }
    // a low note and a higher one, stopped, in the room
    for (k, (t0, a)) in stops().into_iter().zip([0.24, 0.09]).enumerate() {
        let y = stopped(&ir[0], FADES[k], 0.9);
        let pk = y.iter().fold(0.0f32, |a, v| a.max(v.abs()));
        add(&mut out, t0 - 0.9, &[y.clone(), y], a / pk);
    }
    let of = |o: usize, f: f32| fade(&stopped(&ir[o], f, 2.0), f, 2.0);
    let level = |o: usize, f: f32| fade(&stopped(&ir[o], f, 2.0), f, 1.7)[0];
    let less = |v: Vec<f32>, l: f32| v.into_iter().map(|x| x - l).collect::<Vec<f32>>();
    let fades = [less(of(0, FADES[0]), level(0, FADES[0])), less(of(0, FADES[1]), level(0, FADES[1])), less(of(1, FADES[2]), level(1, FADES[2])), less(of(3, FADES[2]), level(1, FADES[2]))];

    // the rising tone, as the microphone hears it
    let (f0, f1) = (30.0f32, 16000.0f32);
    let k = (f1 / f0).ln();
    let sw: Vec<f32> = (0..secs(SWEEP)).map(|i| { let u = i as f64 / SR as f64; let ph = std::f64::consts::TAU * f0 as f64 * SWEEP as f64 / k as f64 * ((u * k as f64 / SWEEP as f64).exp() - 1.0); (ph.sin() as f32) * smooth(u as f32 / 0.1) * smooth((SWEEP - u as f32) / 0.08) }).collect();
    let y = conv(&sw, &ir[0]);
    add(&mut out, at("m1").0 + LEAD, &to_loud([y.clone(), y], -25.0), 1.0);
    // and twice more through the correction, while tuning
    let y = conv(&sw, &ir[2]);
    for a in checks() { add(&mut out, a, &to_loud([y.clone(), y.clone()], -25.0), 1.0) }

    // the comparison: one performance through both, matched in loudness, switched on the beat
    let m = music(4);
    let ver = |o: usize| to_loud([conv(&m[0], &ir[o]), conv(&m[1], &ir[o + 1])], -20.0);
    let (x, y) = (ver(0), ver(2));
    eprintln!("comparison loudness: before {:.2}, after {:.2}", loud(&x), loud(&y));
    let o = secs(at("ab").0);
    let (mut g, step) = (0.0f32, 1.0 / (0.02 * SR as f32));
    for i in 0..secs(COMPARE) + secs(0.6) {
        let u = i as f32 / SR as f32;
        let want = if corrected(u.min(COMPARE - 0.01)) { 1.0 } else { 0.0 };
        g += (want - g).clamp(-step, step);
        let f = smooth((COMPARE + 0.6 - u) / 0.6);
        for c in 0..2 { if o + i < out[c].len() { out[c][o + i] += (x[c][i] * (1.0 - g) + y[c][i] * g) * f } }
    }
    let pk = out.iter().flatten().fold(0.0f32, |a, v| a.max(v.abs()));
    eprintln!("peak {:.1} dBFS, {:.0} s", 20.0 * pk.log10(), total);
    if pk > 0.84 { for c in &mut out { for v in c.iter_mut() { *v *= 0.84 / pk } } }
    Sound { out, note_db, fades }
}

pub fn write_wav(path: &str, s: &St) {
    let data = s[0].len() as u32 * 6;
    let mut b: Vec<u8> = Vec::with_capacity(data as usize + 44);
    b.extend(b"RIFF"); b.extend((36 + data).to_le_bytes()); b.extend(b"WAVEfmt "); b.extend(16u32.to_le_bytes());
    b.extend(1u16.to_le_bytes()); b.extend(2u16.to_le_bytes()); b.extend((SR as u32).to_le_bytes()); b.extend((SR as u32 * 6).to_le_bytes());
    b.extend(6u16.to_le_bytes()); b.extend(24u16.to_le_bytes()); b.extend(b"data"); b.extend(data.to_le_bytes());
    for i in 0..s[0].len() { for c in s { b.extend(&((c[i] * 8388607.0) as i32).to_le_bytes()[..3]) } }
    std::fs::write(path, b).unwrap();
}
