import {
  Activity,
  AudioWaveform,
  BookOpen,
  Cpu,
  Layers,
  Radio,
  ShieldCheck,
  Sliders,
  Sparkles,
  Waves,
} from 'lucide-react'

const STAGES = [
  {
    id: 'stage-1',
    num: '01',
    title: 'Measurement & Analysis',
    module: 'analyze.py',
    summary: 'FDW, cross-seat coherence, SNR, and T60/ERB smoothing',
  },
  {
    id: 'stage-2',
    num: '02',
    title: 'Modal Decay Control',
    module: 'modal.py',
    summary: 'Pooled AR poles & minimum-phase CAP biquad damping',
  },
  {
    id: 'stage-3',
    num: '03',
    title: 'Spatial LF Mode Control',
    module: 'modenull.py',
    summary: 'Orthogonal multi-source driving to avoid exciting modes',
  },
  {
    id: 'stage-4',
    num: '04',
    title: 'Perceptual Inversion',
    module: 'parallel.py · design.py',
    summary: '0 ms fixed-pole parallel or FIR with Kirkeby & roex regularisation',
  },
  {
    id: 'stage-5',
    num: '05',
    title: 'Multichannel Coherence',
    module: 'design.py · loudness.py',
    summary: 'L/R & L-C-R matching, ITD & XO all-pass, Terhardt loudness',
  },
]

const REGULARISATION_ITEMS = [
  {
    num: '01',
    title: 'Exact Uniform-Grid Minimum Phase',
    fn: '_min_phase_spectrum',
    body: 'Target and measured magnitudes are interpolated onto a dense uniform linear rfft grid [0, fs/2] before cepstral folding, eliminating log-grid warping error in the causal phase target.',
  },
  {
    num: '02',
    title: 'Unity-Biased Kirkeby Regularisation',
    fn: 'regularised inversion',
    body: 'Pulls the filter smoothly toward unity gain (0 dB) wherever inter-seat variance (std_db) is high, complex cross-seat coherence is low, or measurement SNR is poor — refusing to waste headroom on un-fillable spatial nulls.',
  },
  {
    num: '03',
    title: 'Normalised Asymmetric Roex Boost Cap',
    fn: '_roex_boost_cap',
    body: 'Applies a Patterson / Moore-Glasberg rounded-exponential auditory filter to positive boost demand only (normalised to prevent target tilt bias), ensuring narrow dips inside one auditory filter are never over-boosted.',
  },
  {
    num: '04',
    title: 'Asymmetric Peak-vs-Dip IRLS',
    fn: 'peak_weight = 1.6',
    body: 'Following Bucklein (1981) — resonant peaks are far more audible than narrow dips of equal depth — iteratively reweighted least squares weights positive deviations harder than dips while strictly respecting max_boost_db.',
  },
  {
    num: '05',
    title: 'Broadband 1-Octave Tilt Anchor',
    fn: '_tilt_matrix · tilt_weight = 0.35',
    body: 'A 16-band 1-octave energy anchor preserves overall perceived tonal balance across the full spectrum even when narrowband regularisation backs off around localized room cancellations.',
  },
  {
    num: '06',
    title: 'Convex 1/f^2 LF Excursion Penalty',
    fn: 'lf_effort = 0.25',
    body: 'Penalises low-frequency boost quadratically with 1/f^2 (proportional to cone displacement) and enforces excursion_ceiling_db so small woofers and amplifiers are never over-driven.',
  },
  {
    num: '07',
    title: 'Direct-Sound Preservation (>1 kHz)',
    fn: 'directfield.py · ~6 ms gate',
    body: 'Reuses the gated direct-arrival magnitude (~6 ms) above 800-2000 Hz while keeping the 1-octave steady-state tilt anchored to the target. Speaker resonances are corrected without inverting narrowband room comb reflections into the first arrival.',
  },
  {
    num: '08',
    title: 'Bounded Excess-Phase Correction',
    fn: 'par_phase · audibility-gated',
    body: 'Applies a controlled fraction of invertible excess-phase correction to tighten group delay without introducing audible pre-ringing.',
  },
]

export function AlgorithmView() {
  const scrollTo = (id: string) => {
    const el = document.getElementById(id)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return (
    <div className="max-w-5xl mx-auto px-6 py-8 space-y-8">
      {/* Hero Header */}
      <section className="rounded-lg studio-panel p-6 md:p-8 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded bg-[#D4A359]/10 border border-[#D4A359]/30 text-[10px] font-mono-tech uppercase tracking-[0.18em] text-[#E6BC78]">
            <BookOpen className="w-3 h-3" />
            DSP Technical Reference
          </div>
          <span className="font-mono-tech text-[11px] text-[#7C8089]">
            CamillaDSP Runtime · 0 ms Filter Latency Default
          </span>
        </div>

        <div className="space-y-2.5">
          <h1 className="text-2xl md:text-3xl font-semibold tracking-tight text-[#ECEAE4]">
            The Antinode Room-Correction Algorithm
          </h1>
          <p className="text-sm text-[#A1A5AE] leading-relaxed max-w-3xl">
            Antinode is a <span className="text-[#ECEAE4] font-medium">mixed-phase, perceptually regularised room-correction pipeline</span>{' '}
            designed to run continuously at ultra-low latency (down to{' '}
            <span className="font-mono-tech text-[#E6BC78]">0 ms</span> filter latency in fixed-pole
            parallel mode) inside CamillaDSP. Instead of treating room acoustics as a single static
            EQ curve, it separates four distinct physical problems and solves each with the right
            mathematical tool.
          </p>
        </div>

        {/* 4 Core Problems Strip */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-2">
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-3.5 space-y-1">
            <div className="flex items-center gap-1.5 text-[10px] font-mono-tech uppercase tracking-wider text-[#D4A359]">
              <Waves className="w-3.5 h-3.5" /> 1. Modal Ringing
            </div>
            <p className="text-xs text-[#A1A5AE] leading-relaxed">
              Shortens slow time-domain decay at room resonances via common-pole CAP biquads, not
              just steady-state peak flattening.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-3.5 space-y-1">
            <div className="flex items-center gap-1.5 text-[10px] font-mono-tech uppercase tracking-wider text-[#D4A359]">
              <Radio className="w-3.5 h-3.5" /> 2. Spatial Modes
            </div>
            <p className="text-xs text-[#A1A5AE] leading-relaxed">
              Drives multiple LF sources orthogonally to room-mode coupling vectors so modes are
              never excited anywhere in the room.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-3.5 space-y-1">
            <div className="flex items-center gap-1.5 text-[10px] font-mono-tech uppercase tracking-wider text-[#D4A359]">
              <Sliders className="w-3.5 h-3.5" /> 3. Perceptual Response
            </div>
            <p className="text-xs text-[#A1A5AE] leading-relaxed">
              Kirkeby regularisation, roex boost caps, peak-vs-dip IRLS, 1/f² excursion protection,
              and direct-sound preservation.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-3.5 space-y-1">
            <div className="flex items-center gap-1.5 text-[10px] font-mono-tech uppercase tracking-wider text-[#D4A359]">
              <Sparkles className="w-3.5 h-3.5" /> 4. Coherence & Imaging
            </div>
            <p className="text-xs text-[#A1A5AE] leading-relaxed">
              L/R pair matching, ERB L-C-R timbre matching, unit-magnitude ITD & crossover all-pass
              phase alignment, and Terhardt loudness.
            </p>
          </div>
        </div>
      </section>

      {/* Interactive 5-Stage Pipeline Navigator */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-[#7C8089]">
            Signal Pipeline Overview
          </h2>
          <span className="font-mono-tech text-[10px] text-[#666A73]">
            Click any stage to jump
          </span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-5 gap-2.5">
          {STAGES.map((st) => (
            <button
              key={st.id}
              onClick={() => scrollTo(st.id)}
              className="rounded-lg studio-panel p-3.5 text-left hover:border-[#D4A359]/50 transition cursor-pointer group flex flex-col justify-between gap-2"
            >
              <div className="flex items-center justify-between">
                <span className="font-mono-tech text-[11px] font-semibold text-[#D4A359]">
                  {st.num}
                </span>
                <span className="font-mono-tech text-[9px] text-[#666A73] group-hover:text-[#A1A5AE] truncate ml-2">
                  {st.module}
                </span>
              </div>
              <div>
                <div className="text-xs font-semibold text-[#ECEAE4] group-hover:text-[#E6BC78] transition">
                  {st.title}
                </div>
                <div className="text-[11px] text-[#7C8089] leading-snug mt-1">{st.summary}</div>
              </div>
            </button>
          ))}
        </div>
      </section>

      {/* Stage 1 */}
      <section id="stage-1" className="rounded-lg studio-panel p-6 space-y-4 scroll-mt-20">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#22252A] pb-3">
          <div className="flex items-center gap-2.5">
            <span className="font-mono-tech text-xs px-2 py-0.5 rounded bg-[#D4A359]/12 text-[#E6BC78] border border-[#D4A359]/30">
              STAGE 01
            </span>
            <h2 className="text-base font-semibold text-[#ECEAE4]">
              Measurement Analysis & Physics-Derived Smoothing
            </h2>
          </div>
          <code className="font-mono-tech text-[11px] text-[#7AA2D4]">src/corrector/analyze.py</code>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs text-[#A1A5AE] leading-relaxed">
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Frequency-Dependent Windowing (FDW)</div>
            <p>
              Long analysis windows at low frequencies preserve sharp modal resolution, while
              progressively shorter windows at high frequencies reject late room reflections and
              measurement noise.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Multi-Seat Spatial Statistics</div>
            <p>
              Across multiple mic positions, Antinode computes power-averaged magnitude, inter-seat
              standard deviation <code className="font-mono-tech text-[#E6BC78]">std_db(f)</code>,
              and complex cross-seat coherence{' '}
              <code className="font-mono-tech text-[#E6BC78]">γ²(f)</code>. Cancellations that
              shift between seats show high variance and low coherence.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Schroeder T60 → ERB Smoothing</div>
            <p>
              Below the room&apos;s Schroeder frequency, smoothing tracks the analytical modal
              bandwidth <code className="font-mono-tech text-[#E6BC78]">Δf = 2.2 / T60</code>{' '}
              (Schroeder 1954), preserving true modes without heuristics. Above Schroeder it
              transitions smoothly to auditory ERB (Equivalent Rectangular Bandwidth) smoothing.
            </p>
          </div>
        </div>
      </section>

      {/* Stage 2 */}
      <section id="stage-2" className="rounded-lg studio-panel p-6 space-y-4 scroll-mt-20">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#22252A] pb-3">
          <div className="flex items-center gap-2.5">
            <span className="font-mono-tech text-xs px-2 py-0.5 rounded bg-[#D4A359]/12 text-[#E6BC78] border border-[#D4A359]/30">
              STAGE 02
            </span>
            <h2 className="text-base font-semibold text-[#ECEAE4]">
              Common-Pole Modal Decay Control (CAP)
            </h2>
          </div>
          <code className="font-mono-tech text-[11px] text-[#7AA2D4]">src/corrector/modal.py</code>
        </div>

        <p className="text-xs text-[#A1A5AE] leading-relaxed">
          Flattening a bass peak in steady-state magnitude does not by itself guarantee tight bass
          if the room&apos;s resonant pole remains close to the unit circle — the note keeps ringing
          after the signal stops.
        </p>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs text-[#A1A5AE] leading-relaxed">
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Pooled AR Pole Estimation</div>
            <p>
              Impulse responses across channels and seats are downsampled and analysed with pooled
              autoregressive (AR) estimation over{' '}
              <code className="font-mono-tech text-[#E6BC78]">20–220 Hz</code> to isolate poles
              shared by the room geometry rather than a single driver.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Fazenda (2015) Decay Threshold</div>
            <p>
              Each mode&apos;s measured <code className="font-mono-tech text-[#E6BC78]">T20</code>{' '}
              decay is checked against a frequency-dependent audibility threshold (Fazenda,
              Stephenson &amp; Goldberg, <em>JASA</em> 2015) — stricter in upper bass (100–220 Hz)
              where ringing is most audible.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Pole-Radius Reduction Biquads</div>
            <p>
              Ringing modes above threshold receive a minimum-phase second-order section whose zeros
              cancel the room&apos;s high-Q pole and whose replacement poles sit further inside the
              unit circle. Handled frequencies are masked (<code className="font-mono-tech text-[#E6BC78]">no_boost_mask</code>) so downstream EQ never fights the damping.
            </p>
          </div>
        </div>
      </section>

      {/* Stage 3 */}
      <section id="stage-3" className="rounded-lg studio-panel p-6 space-y-4 scroll-mt-20">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#22252A] pb-3">
          <div className="flex items-center gap-2.5">
            <span className="font-mono-tech text-xs px-2 py-0.5 rounded bg-[#D4A359]/12 text-[#E6BC78] border border-[#D4A359]/30">
              STAGE 03
            </span>
            <h2 className="text-base font-semibold text-[#ECEAE4]">
              Mode-Classified Low-Frequency Control
            </h2>
          </div>
          <code className="font-mono-tech text-[11px] text-[#7AA2D4]">src/corrector/modenull.py</code>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs text-[#A1A5AE] leading-relaxed">
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Orthogonal Source Driving (≥2 LF sources, ≥3 seats)</div>
            <p>
              A room mode&apos;s relative coupling across loudspeakers is a property of speaker
              placement, independent of where the microphone sits.{' '}
              <code className="font-mono-tech text-[#7AA2D4]">modenull.py</code> identifies that
              coupling vector and drives the sources orthogonally to it below the crossover —
              preventing the mode from being excited <span className="text-[#ECEAE4]">everywhere in the room</span>{' '}
              rather than merely fitting the measured seats.
            </p>
          </div>
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold">Honest Placement Diagnostics</div>
            <p>
              Modes that a given speaker geometry physically cannot cancel are surfaced in the{' '}
              <span className="text-[#ECEAE4]">Room Diagnosis</span> panel as actionable speaker or
              subwoofer placement advice instead of being chased with destructive boost.
            </p>
          </div>
        </div>
      </section>

      {/* Stage 4 */}
      <section id="stage-4" className="rounded-lg studio-panel p-6 space-y-5 scroll-mt-20">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#22252A] pb-3">
          <div className="flex items-center gap-2.5">
            <span className="font-mono-tech text-xs px-2 py-0.5 rounded bg-[#D4A359]/12 text-[#E6BC78] border border-[#D4A359]/30">
              STAGE 04
            </span>
            <h2 className="text-base font-semibold text-[#ECEAE4]">
              Per-Channel Inversion & Perceptual Regularisation
            </h2>
          </div>
          <code className="font-mono-tech text-[11px] text-[#7AA2D4]">
            parallel.py · design.py
          </code>
        </div>

        {/* Two realizations comparison */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div className="rounded-md bg-[#0F1114] border border-[#D4A359]/40 p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-[#E6BC78] inline-flex items-center gap-1.5">
                <Cpu className="w-3.5 h-3.5" /> Fixed-Pole Parallel (Default)
              </span>
              <span className="font-mono-tech text-[10px] px-2 py-0.5 rounded bg-[#4ADE80]/10 text-[#4ADE80] border border-[#4ADE80]/30">
                0 ms filter latency
              </span>
            </div>
            <p className="text-xs text-[#A1A5AE] leading-relaxed">
              Built on the Bank / Kautz fixed-pole parallel bank lineage: places logarithmically
              spaced complex poles on the auditory ERB scale and solves for optimal numerator
              weights via convex least squares. Ideal for movies, TV lip-sync, and live listening
              with zero pre-ringing.
            </p>
          </div>

          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-[#ECEAE4] inline-flex items-center gap-1.5">
                <AudioWaveform className="w-3.5 h-3.5 text-[#7AA2D4]" /> Minimum / Mixed-Phase FIR
              </span>
              <span className="font-mono-tech text-[10px] px-2 py-0.5 rounded bg-[#1D2026] text-[#A1A5AE] border border-[#2E323B]">
                16,384 taps · ~22 ms
              </span>
            </div>
            <p className="text-xs text-[#A1A5AE] leading-relaxed">
              Partitioned-convolution FIR filter at 48 kHz using the exact same regularised Kirkeby
              inversion, excursion ceiling, and audibility-gated FDW excess-phase stage. Great for
              dedicated music profiles when lip-sync latency is unconstrained.
            </p>
          </div>
        </div>

        {/* 8 regularisation mechanisms */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {REGULARISATION_ITEMS.map((item) => (
            <div
              key={item.num}
              className="rounded-md bg-[#0F1114] border border-[#22252A] p-3.5 space-y-1.5"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="text-xs font-semibold text-[#ECEAE4]">
                  <span className="font-mono-tech text-[#D4A359] mr-1.5">{item.num}</span>
                  {item.title}
                </div>
                <code className="font-mono-tech text-[10px] text-[#7AA2D4] shrink-0">
                  {item.fn}
                </code>
              </div>
              <p className="text-xs text-[#A1A5AE] leading-relaxed">{item.body}</p>
            </div>
          ))}
        </div>
      </section>

      {/* Stage 5 */}
      <section id="stage-5" className="rounded-lg studio-panel p-6 space-y-4 scroll-mt-20">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#22252A] pb-3">
          <div className="flex items-center gap-2.5">
            <span className="font-mono-tech text-xs px-2 py-0.5 rounded bg-[#D4A359]/12 text-[#E6BC78] border border-[#D4A359]/30">
              STAGE 05
            </span>
            <h2 className="text-base font-semibold text-[#ECEAE4]">
              Multichannel Coherence, Imaging & Dynamic Loudness
            </h2>
          </div>
          <code className="font-mono-tech text-[11px] text-[#7AA2D4]">
            design.py · export.py · loudness.py
          </code>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3.5 text-xs text-[#A1A5AE] leading-relaxed">
          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-[#D4A359]" /> Symmetric Pair Matching
            </div>
            <p>
              Corrects inter-channel level differences between{' '}
              <code className="font-mono-tech text-[#ECEAE4]">FL/FR</code> (and surround pairs{' '}
              <code className="font-mono-tech text-[#ECEAE4]">RL/RR</code>,{' '}
              <code className="font-mono-tech text-[#ECEAE4]">SL/SR</code>) more tightly than
              absolute flatness, since interaural level differences are audible from ~0.5–1 dB.
            </p>
          </div>

          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-[#D4A359]" /> L-C-R Front-Stage Matching
            </div>
            <p>
              Matches the Center channel to the front L/R mean above{' '}
              <code className="font-mono-tech text-[#E6BC78]">80 Hz</code> in the ERB domain (0 ms
              latency) so panned dialogue and effects stay timbrally seamless. Subwoofers are
              strictly excluded.
            </p>
          </div>

          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold flex items-center gap-1.5">
              <Activity className="w-3.5 h-3.5 text-[#7AA2D4]" /> ITD-Band Phase Alignment
            </div>
            <p>
              Fits a strictly unit-magnitude 2-biquad causal all-pass filter across{' '}
              <code className="font-mono-tech text-[#E6BC78]">100–800 Hz</code> (capped at ≤ 2 ms
              group delay) to reduce interaural phase error between FL and FR without touching
              magnitude.
            </p>
          </div>

          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5">
            <div className="text-[#ECEAE4] font-semibold flex items-center gap-1.5">
              <Activity className="w-3.5 h-3.5 text-[#7AA2D4]" /> Crossover Phase Alignment
            </div>
            <p>
              Fits a unit-magnitude 2-biquad causal all-pass filter on the subwoofer across{' '}
              <code className="font-mono-tech text-[#E6BC78]">[0.5·fc, 2·fc]</code> (≤ 2 ms) to
              maximise energy-weighted coherent summation{' '}
              <code className="font-mono-tech text-[#ECEAE4]">|H_mains + H_sub·A(f)|</code>{' '}
              through the 4th-order Linkwitz-Riley crossover.
            </p>
          </div>

          <div className="rounded-md bg-[#0F1114] border border-[#22252A] p-4 space-y-1.5 md:col-span-2">
            <div className="text-[#ECEAE4] font-semibold flex items-center gap-1.5">
              <Waves className="w-3.5 h-3.5 text-[#D4A359]" /> Dynamic Loudness (Terhardt 1979)
            </div>
            <p>
              Uses Terhardt&apos;s (1979) closed-form hearing threshold approximation plus a smooth
              parametric loudness-growth exponent to apply playback-level-dependent loudness
              compensation as you lower the master fader for late-night listening.
            </p>
          </div>
        </div>
      </section>

      {/* Open Literature & Freedom to Operate */}
      <section className="rounded-lg studio-panel p-6 space-y-3">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.16em] text-[#4ADE80]">
          <ShieldCheck className="w-4 h-4" />
          Open Literature & Freedom to Operate
        </div>
        <p className="text-xs text-[#A1A5AE] leading-relaxed">
          Every stage in Antinode is built strictly from published academic acoustics and
          signal-processing literature — avoiding patented commercial formulations and proprietary
          standard tables. Automated regression tests (
          <code className="font-mono-tech text-[#ECEAE4]">tests/test_patent_constraints.py</code>)
          continuously verify these boundaries on every change.
        </p>
        <div className="flex flex-wrap gap-2 pt-1 font-mono-tech text-[10px] text-[#8C8F96]">
          <span className="px-2 py-1 rounded bg-[#0F1114] border border-[#22252A]">
            Schroeder (1954) — Modal Bandwidth
          </span>
          <span className="px-2 py-1 rounded bg-[#0F1114] border border-[#22252A]">
            Terhardt (1979) — Hearing Threshold
          </span>
          <span className="px-2 py-1 rounded bg-[#0F1114] border border-[#22252A]">
            Bucklein (1981) — Peak vs Dip Audibility
          </span>
          <span className="px-2 py-1 rounded bg-[#0F1114] border border-[#22252A]">
            Patterson / Moore-Glasberg — Roex ERB
          </span>
          <span className="px-2 py-1 rounded bg-[#0F1114] border border-[#22252A]">
            Bank / Kautz — Fixed-Pole Parallel
          </span>
          <span className="px-2 py-1 rounded bg-[#0F1114] border border-[#22252A]">
            Fazenda et al. (JASA 2015) — Modal Decay
          </span>
        </div>
      </section>
    </div>
  )
}
