"""Write routing.json: the film's mixing gains, taken from the project's own routing code."""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))
from corrector import layouts, hardware
from corrector.display_constants import SPEAKER_ANGLES

def sends(cfg):
    return {s.name: {"hp": s.highpass.freq if s.highpass else None,
                     "lp": s.lowpass.freq if s.lowpass else None,
                     "sends": [[x.input, x.gain_db, bool(x.invert)] for x in s.sends]}
            for s in cfg.strips}

ROLES = list(layouts.INPUT_FORMATS["7.1"])


def bass_managed_71():
    cfg = layouts.to_hardware("7.1")
    cfg.input_roles = {str(i): r for i, r in enumerate(ROLES)}
    for s in cfg.strips:
        if s.role == "sub":
            s.lowpass = hardware.Crossover(freq=80.0)
        else:
            s.highpass = hardware.Crossover(freq=80.0)
    return cfg, cfg.bass_manage_sub()


seven, note_bass = bass_managed_71()
# What the appliance does when a stereo programme arrives on that room: narrows to 2.1.
two = seven.for_active_inputs([0, 1])
# A 5.1 programme on inputs 0-5: the surrounds feed the SIDE pair, as on the appliance.
m, _ = bass_managed_71()
for s in m.strips:
    if s.name in ("SL", "SR"):
        s.sends = [hardware.Send(input=4 if s.name == "SL" else 5)]
note_mat = m.matrix_surrounds(direct=("SL", "SR"), derived=("RL", "RR"))
m = m.for_active_inputs(range(6))
json.dump({"two": sends(two), "seven": sends(seven), "matrix": sends(m),
           "angles": SPEAKER_ANGLES}, open(os.path.join(os.path.dirname(__file__), "routing.json"), "w"), indent=1)
print(note_bass, "|", note_mat)
