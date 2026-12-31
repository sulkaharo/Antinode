"""room_data.py WORK CAPTURE.npz [CAPTURE.npz ...]   one capture per seat, first is the main seat

Runs the project's own design pipeline on real captures and writes what the explainer film needs:
WORK/room.json (curves, decay times, delays) and WORK/ir.f32 (main seat: before L, before R, after L,
after R). The measurements describe somebody's home, so the output stays out of the repository.
"""
import json, os, sys
from pathlib import Path
import numpy as np
from scipy.signal import fftconvolve, sosfilt
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from corrector import targets
from corrector.analyze import smooth_variable_octave
from corrector.calibration import load_umik
from corrector.design import _analyze_positions
from corrector.modal import _t20_at, cap_sos
from corrector.pipeline import design_profile

FS, NIR = 48000, 48000
TARGET = "Vocal clarity"          # design_profile's default


def main():
    work, caps = Path(sys.argv[1]), sys.argv[2:]
    zs = [np.load(c) for c in caps]
    cal_path = os.path.expanduser(os.environ.get("MIC_CAL", ""))
    pos = [{0: z["ir_g0"], 1: z["ir_g1"]} for z in zs]
    arr = {c: int(zs[0][f"arrival_c{c}"]) for c in (0, 1)}
    d = design_profile(pos, [[0], [1]], arr, FS, cal_path=cal_path, target_name=TARGET)
    grid = np.geomspace(30, 16000, 480)
    cal = load_umik(cal_path) if cal_path else None
    out = {"f": grid, "target": targets.build(TARGET, grid), "delays_ms": d["delays"], "gains_db": d["gains"], "ch": []}
    out["target"] = out["target"] - np.median(out["target"][(grid >= 200) & (grid <= 2000)])
    irs = []

    def curves(ir_list):
        fr, _, mags = _analyze_positions(ir_list, FS, 1 << 16)
        m = fr > 0
        r = []
        for x in mags:
            x = x - (cal.response_db(fr) if cal else 0)
            r.append(np.interp(grid, fr[m], smooth_variable_octave(fr[m], x[m], frac_lo=12.0, frac_hi=3.0, f_hi=2000.0, domain="power")))
        ref = np.median(np.mean(r, axis=0)[(grid >= 200) & (grid <= 2000)])
        return [x - ref for x in r]

    for c in (0, 1):
        k = d["corrs"][c]
        sos = cap_sos(d["cap_by_ch"].get(c, []))
        fix = lambda x: fftconvolve(sosfilt(sos, x) if len(sos) else x, k.fir)[:NIR]
        before = [np.asarray(p[c], float)[:NIR] for p in pos]
        after = [fix(x) for x in before]
        imp = np.zeros(1 << 16); imp[0] = 1
        H = 20 * np.log10(np.abs(np.fft.rfft(fftconvolve(sosfilt(sos, imp) if len(sos) else imp, k.fir)[:1 << 16])) + 1e-12)
        ff = np.fft.rfftfreq(1 << 16, 1 / FS)
        out["ch"].append({
            "seats": curves(before), "seats_after": curves(after),
            "mean": np.interp(grid, k.freqs, k.measured_db), "pred": np.interp(grid, k.freqs, k.predicted_db),
            "filter": np.interp(grid, ff, H), "std": np.interp(grid, k.freqs, k.std_db),
            "modes": [{"f": s["f_hz"], "before": [_t20_at(x, FS, s["f_hz"], 13.2) for x in before], "after": [_t20_at(x, FS, s["f_hz"], 13.2) for x in after]} for s in d["cap_by_ch"].get(c, [])]})
        g = 10 ** (d["gains"].get(c, 0.0) / 20)
        n = int(round(d["delays"].get(c, 0.0) * 1e-3 * FS))
        irs.append((before[0], np.concatenate([np.zeros(n), after[0] * g])[:NIR]))
    # the longest-ringing note, left speaker, main seat
    m = out["ch"][0]["modes"][0]
    out["fade"] = {"f": m["f"], "t": [m["before"][0], m["after"][0]]}
    a = np.concatenate([irs[0][0], irs[1][0], irs[0][1], irs[1][1]])
    (a / np.abs(a).max()).astype("<f4").tofile(work / "ir.f32")
    conv = lambda o: o.tolist() if hasattr(o, "tolist") else float(o)
    (work / "room.json").write_text(json.dumps(out, default=conv))


if __name__ == "__main__":
    main()
