//! surround-film audio PROG.wav SPEAKERS.wav   the soundtrack, and what the speakers get
//! surround-film stills T...                   single frames (seconds), raw RGBA on stdout
//! surround-film video [FROM TO]              every frame (or a range, seconds), raw RGBA on stdout
//! surround-film explain WORK audio|script|stills T...|video [FROM TO]   the room correction explainer
mod analysis;
mod film;
mod body;
mod explain;
mod explain_sound;
mod gfx;
mod score;
use std::io::Write;
fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a[1] == "explain" { return explain::main(&a[2], &a[3..]) }
    let mix = score::compose();
    if a[1] == "audio" {
        score::write_wav(&a[2], &mix);
        score::write_wav(&a[3], &analysis::route(&mix));
        return;
    }
    let an = analysis::analyse(&mix);
    let mut film = film::Film::new(an, mix, gfx::Fonts::load());
    let gpu = gfx::Gpu::new(film.env(), film.fonts());
    let mut o = std::io::stdout().lock();
    if a[1] == "stills" {
        for t in &a[2..] { o.write_all(&film.frame((t.parse::<f32>().unwrap() * analysis::FPS as f32) as usize, &gpu)).unwrap() }
        return;
    }
    let t0 = std::time::Instant::now();
    let s = |i: usize, d: usize| a.get(i).map_or(d, |v| (v.parse::<f32>().unwrap() * analysis::FPS as f32) as usize);
    for f in s(2, 0)..s(3, analysis::FRAMES) {
        o.write_all(&film.frame(f, &gpu)).unwrap();
        if f % 600 == 599 { eprintln!("{} / {}  {:.1} fps", f + 1, analysis::FRAMES, (f + 1) as f32 / t0.elapsed().as_secs_f32()) }
    }
}
