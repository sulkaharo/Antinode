#!/usr/bin/env python3
"""Which analog input carries which channel? Measured against a copy whose order is known.

    ~/corrector/.venv/bin/python scripts/channel-map.py [--seconds 40]      # ON the Pi

**Why this exists.** In analog direct mode the engine captures the ADC8x, fed by an HDMI audio
extractor whose three stereo jacks are labelled FL/FR, surround and centre/sub. The routing expects
AC-3 order -- 0 FL, 1 FR, 2 C, 3 LFE, 4 RL, 5 RR -- and nothing in the signal says which jack is
which, or which side of the centre/sub pair is the centre. A wrong answer is the fault this room has
already had twice: the right audio from the wrong speakers, with every counter clean.

The TV's optical output carries the SAME programme, decoded to channels whose order was verified to
0.0 dB against libavcodec, and the feeder copies it onto the bus. So each ADC input's loudness
envelope is correlated against each bus channel's, over a lag range that covers the TV's delay. The
right pairing is the one whose envelopes move together.

**Why envelopes and not samples.** The engine holds the ADC exclusively, so its samples are not
available -- only CamillaDSP's per-chunk RMS over the websocket. Loudness envelopes are enough: film
channels differ in WHEN they are loud (dialogue, effects, the score), and that is what identifies
them. It needs 5.1 content with those differences; stereo leaves four channels silent in both, which
identifies nothing.

**Needs the routing wide.** CamillaDSP measures only the channels its mixer consumes, so a routing
narrowed to 2.0 reports -1000 for the other inputs. Run it while the programme is 5.1.

Read-only: it opens a FREE fan-out subdevice and touches nothing the listener hears.
"""
import argparse, base64, json, os, re, socket, subprocess, threading, time
import numpy as np

FS = 48000
ROLES = ["FL", "FR", "C", "LFE", "RL", "RR"]


class Camilla:
    def __init__(self, port=1234):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        k = base64.b64encode(os.urandom(16)).decode()
        self.s.send((f"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     f"Sec-WebSocket-Key: {k}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.s.recv(4096)

    def ask(self, cmd):
        p = json.dumps(cmd).encode()
        h = bytes([0x81, 0x80 | len(p)]) + os.urandom(4)
        self.s.send(h + bytes(b ^ h[2 + i % 4] for i, b in enumerate(p)))
        d = self.s.recv(65536)
        n = d[1] & 0x7F
        off = 4 if n == 126 else (10 if n == 127 else 2)
        return json.loads(d[off:].decode(errors="replace"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=40.0)
    ap.add_argument("--reference", default="hw:Loopback,1,1",
                    help="a FREE fan-out subdevice carrying the optical copy (default: the engine's "
                         "old one, idle in analog direct)")
    a = ap.parse_args()

    cam = Camilla()
    eng_t, eng_v = [], []
    ref_log, ref_chunks = [], []

    p = subprocess.Popen(["arecord", "-q", "-D", a.reference, "-c", "6", "-f", "S32_LE",
                          "-r", str(FS), "--period-size=480", "--buffer-size=7680", "-t", "raw",
                          "-d", str(int(a.seconds) + 2)],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)

    def reader():
        total = 0
        while True:
            b = os.read(p.stdout.fileno(), 65536)
            if not b:
                break
            total += len(b)
            ref_log.append((total, time.clock_gettime(time.CLOCK_MONOTONIC)))
            ref_chunks.append(b)
    th = threading.Thread(target=reader); th.start()

    t_end = time.monotonic() + a.seconds
    while time.monotonic() < t_end:
        r = cam.ask("GetCaptureSignalRms")
        v = (r.get("GetCaptureSignalRms") or {}).get("value")
        if v:
            eng_t.append(time.clock_gettime(time.CLOCK_MONOTONIC))
            eng_v.append(v[:6])
        time.sleep(0.01)
    p.wait(timeout=10); th.join(timeout=10)

    # reference: 20 ms RMS windows on a lower-envelope timeline (see tv-delay.py for why)
    raw = np.frombuffer(b"".join(ref_chunks), dtype="<i4").astype(np.float64)
    raw = raw[: len(raw) // 6 * 6].reshape(-1, 6) / 2147483648.0
    lg = np.array(ref_log, dtype=float)
    f = lg[:, 0] / 24.0
    keep = f > f.max() * 0.05
    slope = np.polyfit(f[keep], lg[keep, 1], 1)[0]
    t0 = np.min(lg[keep, 1] - slope * f[keep])
    W = int(0.02 * FS)
    nwin = len(raw) // W
    ref_db = 20 * np.log10(np.sqrt((raw[: nwin * W].reshape(nwin, W, 6) ** 2).mean(axis=1)) + 1e-9)
    ref_t = t0 + slope * (np.arange(nwin) * W + W / 2)

    eng_t = np.array(eng_t); eng_db = np.clip(np.array(eng_v, dtype=float), -120, 0)
    print(f"engine RMS: {len(eng_t)} polls; reference: {nwin} windows of 20 ms from {a.reference}")
    for c in range(6):
        print(f"  ADC input {c}: median {np.median(eng_db[:, c]):6.1f} dBFS    "
              f"optical {ROLES[c]:3s}: median {np.median(ref_db[:, c]):6.1f} dBFS")

    # correlate on a uniform 20 ms grid; the ADC LEADS the optical copy, so search positive lags
    grid = np.arange(max(eng_t[0], ref_t[0]) + 1.0, min(eng_t[-1], ref_t[-1]) - 1.0, 0.02)
    lags = np.arange(0.0, 0.62, 0.02)
    M = np.zeros((6, 6)); L = np.zeros((6, 6))
    for ai in range(6):
        e = np.interp(grid, eng_t, eng_db[:, ai]); e = e - e.mean()
        for oi in range(6):
            best, bl = -2, 0
            for lag in lags:
                r = np.interp(grid + lag, ref_t, ref_db[:, oi]); r = r - r.mean()
                den = np.sqrt((e * e).sum() * (r * r).sum())
                c = float((e * r).sum() / den) if den > 0 else 0.0
                if c > best:
                    best, bl = c, lag
            M[ai, oi], L[ai, oi] = best, bl

    print("\nenvelope correlation, ADC input (rows) against optical channel (columns):")
    print("           " + "".join(f"{r:>7s}" for r in ROLES))
    for ai in range(6):
        print(f"  input {ai}  " + "".join(f"{M[ai, oi]:7.2f}" for oi in range(6)))

    # ONE lag for every pair. The delay between the two copies is physical -- the TV plus the bus --
    # and identical for all six channels, so it is estimated jointly: the lag at which the SUM of the
    # diagonal correlations peaks. Letting each pair choose its own lag is what let an explosion
    # scene, where every channel is loud at once, align six channels at 0 ms and call a correct map
    # a mismatch.
    diag = np.zeros(len(lags))
    for ai in range(6):
        e = np.interp(grid, eng_t, eng_db[:, ai]); e = e - e.mean()
        for li, lag in enumerate(lags):
            r = np.interp(grid + lag, ref_t, ref_db[:, ai]); r = r - r.mean()
            den = np.sqrt((e * e).sum() * (r * r).sum())
            diag[li] += float((e * r).sum() / den) if den > 0 else 0.0
    LAG = float(lags[int(np.argmax(diag))])
    C = np.zeros((6, 6))
    for ai in range(6):
        e = np.interp(grid, eng_t, eng_db[:, ai]); e = e - e.mean()
        for oi in range(6):
            r = np.interp(grid + LAG, ref_t, ref_db[:, oi]); r = r - r.mean()
            den = np.sqrt((e * e).sum() * (r * r).sum())
            C[ai, oi] = float((e * r).sum() / den) if den > 0 else 0.0
    L[:, :] = LAG

    print(f"\ncommon lag {LAG * 1000:.0f} ms (the TV copy being later); best match per ADC input:")
    ok, inconclusive = True, False
    for ai in range(6):
        oi = int(np.argmax(C[ai])); second = np.sort(C[ai])[-2]
        # A match that barely beats the runner-up says nothing: content where every channel moves
        # together (an explosion, a score swelling) correlates all of them with all of them.
        margin = C[ai, oi] - second
        if margin < 0.05:
            verdict = "INCONCLUSIVE -- this content does not tell the channels apart"
            inconclusive = True
        elif oi == ai:
            verdict = "OK"
        else:
            verdict = f"MISMATCH -- routing expects {ROLES[ai]}"
            ok = False
        print(f"  input {ai} -> {ROLES[oi]:3s}  r={C[ai, oi]:.2f} (next {second:.2f})   {verdict}")
    if not ok:
        print("\nCHANNEL MAP DOES NOT MATCH -- do not trust surround placement")
    elif inconclusive:
        print("\nINCONCLUSIVE -- rerun on content with dialogue and discrete effects")
    else:
        print("\nCHANNEL MAP MATCHES THE ROUTING'S AC-3 ORDER")

    # ---- relative LEVEL, per channel, analog path against the optical copy.
    #
    # The question this answers is whether the extractor's analog outputs carry the channels at the
    # same RELATIVE levels as the decoded bitstream -- above all the LFE, which Dolby reproduces
    # +10 dB in-band. If the extractor applies that gain on its sub output, the routing's own +10 dB
    # stacks on it and the subwoofer runs 10 dB hot. The absolute offset between the paths is
    # uninteresting (extractor voltage against ADC full scale); the SPREAD between channels is not.
    #
    # Only windows where the optical channel is ACTIVE (within 20 dB of its own loudest) are used,
    # each pair aligned at its measured lag. A median over all windows is dragged by silence, which
    # is how the first pass could say nothing about LFE at all.
    print("\nrelative level, analog minus optical, over each channel's ACTIVE windows:")
    diffs = {}
    for c in range(6):
        e = np.interp(grid, eng_t, eng_db[:, c])
        r = np.interp(grid + L[c, c], ref_t, ref_db[:, c])
        act = r > (r.max() - 20.0)
        if act.sum() < 25:
            print(f"  {ROLES[c]:3s}  too few active windows ({int(act.sum())}) to compare")
            continue
        d = e[act] - r[act]
        diffs[c] = float(np.median(d))
        print(f"  {ROLES[c]:3s}  {diffs[c]:+6.1f} dB   (IQR {np.percentile(d, 25):+.1f}..{np.percentile(d, 75):+.1f},"
              f" {int(act.sum())} windows, optical peak {r.max():.1f} dBFS)")
    mains = [diffs[c] for c in (0, 1, 2, 4, 5) if c in diffs]
    if 3 in diffs and mains:
        rel = diffs[3] - float(np.median(mains))
        print(f"\n  LFE relative to the other five: {rel:+.1f} dB")
        if rel > 6.0:
            print("  -> the extractor's sub output appears to CARRY the +10 dB LFE gain; with the routing's own"
                  " +10 the subwoofer is running hot")
        elif rel < -6.0:
            print("  -> the analog LFE is well BELOW the other channels; the subwoofer is running light")
        else:
            print("  -> LFE sits at the same relative level as on the optical path; the routing's +10 dB is right")


if __name__ == "__main__":
    main()
