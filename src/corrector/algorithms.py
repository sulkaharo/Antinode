"""Algorithm registry: run competing algorithms side by side without risking the
shipping path.

The problem this solves: we want to try new correction ideas (mode-selective
differential drive, an auditory-domain optimiser, …) on real measurements and
compare them honestly — while the correction people actually listen to stays
exactly as it is, provably.

Three rules make that safe:

1. **Variants are addressed, never implicit.** A stage variant is identified by
   `(kind, variant, version)`. Behaviour never changes under an existing id — you
   register a new version instead. So a saved profile's recipe means the same thing
   in a year as it does today.
2. **The default is a pinned recipe, not "the latest".** `RECIPE_STABLE` names an
   exact set of ids. Resolution never falls through to a newer variant, and
   `test_algorithms.py` asserts the pin, so a new algorithm cannot become the
   default by accident — only by editing the pin in a reviewed commit.
3. **Experimental variants are marked.** Anything registered `experimental=True`
   can be selected for a comparison run but is refused as a device default.

The seam is per *stage*, not per whole design: almost every experiment swaps one
stage, and a whole-pipeline plugin would mean copy-pasting the other 90% and
letting the copies drift.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

# ---- registry ---------------------------------------------------------------

#: kind -> the stage's role in the pipeline. Kinds are fixed; variants are open.
KINDS = {
    "inversion": "magnitude inversion toward the target",
    "excess_phase": "excess-phase (all-pass) correction",
    "modal": "modal decay control",
    "lf_multisource": "multi-source low-frequency control",
    "pair_match": "inter-channel (L/R) matching",
    "refine": "measured-residual refinement",
    "realization": "filter structure the correction is realised in",
    # Which measured magnitude the inversion is asked to flatten. Orthogonal to
    # `realization`: conflating the two made an early direct-field comparison
    # uninterpretable, because it pitted a new objective fitted by the old method
    # against the old objective fitted by the better one.
    "source_domain": "which measured magnitude the inversion targets",
}


@dataclass(frozen=True)
class Variant:
    kind: str
    variant: str
    version: str
    fn: Callable
    doc: str = ""
    experimental: bool = False
    #: cite the paper/patent basis, or say it's ours - keeps provenance auditable
    basis: str = ""

    @property
    def id(self) -> str:
        return f"{self.kind}/{self.variant}@{self.version}"


_REGISTRY: dict[tuple[str, str, str], Variant] = {}


def register(kind: str, variant: str, version: str, *, doc: str = "",
             experimental: bool = False, basis: str = ""):
    """Decorator registering a stage implementation under an immutable id."""
    if kind not in KINDS:
        raise ValueError(f"unknown stage kind {kind!r}; expected one of {sorted(KINDS)}")

    def deco(fn):
        key = (kind, variant, version)
        if key in _REGISTRY:
            raise ValueError(f"{kind}/{variant}@{version} already registered -- bump the "
                             "version rather than redefining an existing id")
        _REGISTRY[key] = Variant(kind, variant, version, fn, doc or (fn.__doc__ or ""),
                                 experimental, basis)
        return fn
    return deco


def get(kind: str, variant: str, version: str) -> Variant:
    try:
        return _REGISTRY[(kind, variant, version)]
    except KeyError:
        raise KeyError(f"no such algorithm: {kind}/{variant}@{version}. "
                       f"available: {[v.id for v in variants(kind)]}") from None


def variants(kind: str | None = None) -> list[Variant]:
    return sorted((v for v in _REGISTRY.values() if kind is None or v.kind == kind),
                  key=lambda v: v.id)


# ---- recipes ----------------------------------------------------------------

@dataclass(frozen=True)
class StageSpec:
    kind: str
    variant: str
    version: str
    params: tuple = ()          # tuple of (name, value) pairs — hashable on purpose

    def resolved(self) -> Variant:
        return get(self.kind, self.variant, self.version)

    @property
    def id(self) -> str:
        return f"{self.kind}/{self.variant}@{self.version}"


@dataclass(frozen=True)
class Recipe:
    """A complete, reproducible description of how a correction was designed."""
    name: str
    stages: tuple[StageSpec, ...] = field(default_factory=tuple)

    def stage(self, kind: str) -> StageSpec | None:
        return next((s for s in self.stages if s.kind == kind), None)

    @property
    def ids(self) -> list[str]:
        return [s.id for s in self.stages]

    def experimental(self) -> bool:
        return any(s.resolved().experimental for s in self.stages)

    def fingerprint(self) -> str:
        """Short stable hash of the whole recipe — stored with a profile so a result
        can be traced back to the exact algorithms that produced it."""
        import hashlib
        import json
        blob = json.dumps([[s.kind, s.variant, s.version, list(s.params)]
                           for s in self.stages], sort_keys=True)
        return hashlib.blake2s(blob.encode(), digest_size=6).hexdigest()


#: The shipping pipeline. Editing this is what makes a variant the default — there
#: is deliberately no "use the newest" path. Keep in sync with test_algorithms.py.
RECIPE_STABLE = Recipe(
    name="stable",
    stages=(
        StageSpec("inversion", "kirkeby-unity", "1"),
        StageSpec("pair_match", "erb-symmetric", "1"),
        StageSpec("refine", "erb-bounded", "1"),
    ),
)


def default_recipe() -> Recipe:
    return RECIPE_STABLE


def for_device(recipe: Recipe) -> Recipe:
    """Guard used on the path that writes a device/playback default: experimental
    algorithms may be auditioned but never silently shipped."""
    if recipe.experimental():
        raise ValueError(f"recipe {recipe.name!r} contains experimental stages "
                         f"({[s.id for s in recipe.stages if s.resolved().experimental]}) "
                         "and cannot be used as a device default")
    return recipe


# ---- the shipping implementations ------------------------------------------
# Registered here so the registry is populated by importing this module. Each one
# delegates to the existing, tested code — this is a seam, not a rewrite.

@register("inversion", "kirkeby-unity", "1",
          basis="Kirkeby et al. 1998 regularised inversion; unity-biased form ours",
          doc="Regularised inversion biased toward UNITY: G=(T·M+beta)/(M²+beta). Where beta is "
              "large (band edge, low SNR, excursion-protected sub-bass, below the "
              "speaker's rolloff) the filter approaches 0 dB and leaves the response "
              "alone instead of pulling it toward silence.")
def _inv_kirkeby_unity(T, M, beta):
    return (T * M + beta) / (M ** 2 + beta)


@register("inversion", "kirkeby-zero", "1",
          basis="Kirkeby, Nelson, Hamada & Orduña-Bustamante, JAES 46(11), 1998",
          doc="Textbook Tikhonov/Kirkeby form G=T·M/(M²+beta), which regularises toward "
              "SILENCE. Kept as an honest A/B baseline: it is what the literature "
              "specifies, and it is what cut open-baffle sub-bass 15 dB below its "
              "natural rolloff.")
def _inv_kirkeby_zero(T, M, beta):
    return T * M / (M ** 2 + beta)


@register("pair_match", "erb-symmetric", "1",
          basis="ours; inter-channel similarity objective cf. Bahne & Ahlén, "
                "IEEE/ACM TASLP 24, 2015",
          doc="Match L/R to each other in the auditory domain: ERB-smoothed L-R "
              "difference, bounded, applied symmetrically, boost-budget aware.")
def _pair_erb_symmetric(corrections, **kw):
    from .design import match_channel_pair
    return match_channel_pair(corrections, **kw)


@register("pair_match", "off", "1", doc="No inter-channel matching (baseline).")
def _pair_off(corrections, **kw):
    return corrections


@register("refine", "erb-bounded", "1",
          basis="ours; closed-loop verification is standard practice",
          doc="Fold the verification sweep's remaining error back into the filters, "
              "ERB-smoothed and bounded, inside the boost budget.")
def _refine_erb_bounded(corrections, achieved, target_fn, **kw):
    from .design import refine_from_measured
    return refine_from_measured(corrections, achieved, target_fn, **kw)


@register("refine", "off", "1", doc="No measured-residual refinement (baseline).")
def _refine_off(corrections, achieved=None, target_fn=None, **kw):
    return corrections


@register("lf_multisource", "mode-null", "1", experimental=True,
          basis="ours; modal expansion is classical (Morse & Ingard), the "
                "position-independent residue-ratio classifier and the "
                "mode-selective differential allowance are our contribution",
          doc="Classify each room mode by how the two sources couple into it, using "
              "the seat-independent residue ratio, and permit asymmetric L/R drive "
              "only where a mode can actually be left unexcited. Triage in front of "
              "the modal stage, not a replacement for it.")
def _lf_mode_null(irs_by_channel, modes, fs, freqs=None, **kw):
    from .modenull import classify_modes, differential_allowance, report
    cps = classify_modes(irs_by_channel, modes, fs, **kw)
    w = differential_allowance(freqs, cps) if freqs is not None else None
    return {"couplings": cps, "allowance": w, "report": report(cps)}


@register("lf_multisource", "mode-null-lf", "1", experimental=True,
          basis="ours; modal expansion classical, ANC identification lineage "
                "(Nelson & Elliott, late 1980s). No sampled-pressure error term.",
          doc="Playable form of mode-classified nulling: per-source LF drive filters "
              "that leave classified modes unexcited while preserving the seat's "
              "existing response, so it can be auditioned against the LS solve.")
def _lf_mode_null_design(position_irs, modes, fs, **kw):
    from .modenull import design_mode_null_lf
    return design_mode_null_lf(position_irs, modes, fs, **kw)


@register("excess_phase", "fdw-cycles", "1",
          basis="frequency-dependent windowing is standard (DRC, Audiolense, "
                "Acourate); the coherence weighting is ours",
          doc="Window the excess-phase correction to ~cycles(f) periods per band, "
                "ramped 3 cycles at 20 Hz to 1 cycle at the reach frequency. The "
                "shipping default. Latency budget follows from the longest window: "
                "3/20 Hz = 150 ms, capped by the tap count to 85 ms.")
def _exc_fdw_cycles(irs, fs, taps, **kw):
    from .design import _excess_correction
    return _excess_correction(list(irs), fs, taps, fdw_rule="cycles", **kw)


@register("excess_phase", "fdw-erb", "1", experimental=True,
          basis="DRC v2.2.0's frequency-dependent pre-echo sensitivity; the "
                "ERB-matched duration tau(f)=1/(2·ERB(f)) and its Gaussian derivation "
                "are ours (Glasberg & Moore 1990 for ERB itself)",
          doc="Window each band to the auditory filter's own equivalent rectangular "
              "duration, capped by the cycles rule so it can only tighten. Measured "
              "on two captures: latency 85.3 -> 22.3 ms, auditory pre-echo "
              "(pre_ring_erb_db) 17.9 -> 9.1 dB, magnitude deviation unchanged inside "
              "the noise band. On the stage's OWN objective -- coherent excess phase "
              "remaining in the corrected responses -- it is better at 20-80 Hz "
              "(45 -> 33 deg and 51 -> 37 deg) and worse at 80-640 Hz (48 -> 60 deg). "
              "The deep-bass gain is not paradoxical: a 150 ms window reaches past "
              "where the room's decay is coherent across seats, so the extra reach "
              "fits position-specific detail. Experimental until it is heard.")
def _exc_fdw_erb(irs, fs, taps, **kw):
    from .design import _excess_correction
    return _excess_correction(list(irs), fs, taps, fdw_rule="erb", **kw)


@register("realization", "fir-minphase", "1",
          basis="standard practice; partitioned convolution",
          doc="Minimum-phase FIR, convolved. Latency is the partition size; frequency "
              "resolution is bounded by the tap count.")
def _real_fir(design_fn, *a, **kw):
    return design_fn(*a, **kw)


@register("realization", "parallel-fixed-pole", "1", experimental=True,
          basis="Bank, ICMC 2007; IEEE SPL 18(2), 2011; JAES 61(1/2), 2013. "
                "Kautz relatives: Paatero & Karjalainen, JAES 51(1), 2003",
          doc="Bank of second-order sections with poles placed analytically and never "
              "fitted, summed in parallel. Design is one convex least-squares solve, "
              "stability is structural, and ~1 s of memory costs a few hundred "
              "MAC/sample with ZERO latency - which no FIR can do at any tap count.")
def _real_parallel(target_db, freqs, fs, **kw):
    from .parallel import design_parallel
    return design_parallel(target_db, freqs, fs, **kw)


@register("source_domain", "direct-field", "1", experimental=True,
          basis="Toole, Sound Reproduction 3rd ed. ch. 4 and 12, and Olive et al. "
                "JAES 1994, on the first arrival governing timbre judgement while the "
                "reflected field's spectrum should follow from directivity; the "
                "windowing/crossfade construction and its physical limits are ours",
          doc="Correct the DIRECT SOUND above the room's transition frequency instead "
              "of the steady-state sum, crossfading to steady-state below it where the "
              "separation is impossible in principle. Changes what the inversion is "
              "asked to flatten; every other stage is untouched. Measured on two real "
              "captures: direct-sound deviation improves 0.380 +- 0.046 dB (paired "
              "leave-one-out, n=8, all same sign), bought by letting steady-state "
              "deviation worsen. Statistically solid, perceptually small, unheard.")
def _source_direct_field(irs, fs, *, target_fn, **kw):
    from .directfield import design_channel_directfield
    return design_channel_directfield(list(irs), fs, target_fn=target_fn, **kw)


@register("source_domain", "steady-state", "1",
          basis="the conventional approach: invert the full-length in-room response",
          doc="Correct the steady-state response, direct and reflected summed. The "
              "default, and the right choice below the transition frequency in any case.")
def _source_steady_state(irs, fs, *, target_fn, **kw):
    from .design import design_channel
    return design_channel(list(irs), fs, target_fn=target_fn, **kw)
