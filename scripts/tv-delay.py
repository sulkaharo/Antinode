#!/usr/bin/env python3
"""How late does the television make the audio? Two copies of one programme, one clock.

    sudo -v && ~/corrector/.venv/bin/python scripts/tv-delay.py [--seconds 12]      # ON the Pi

**Why this exists.** `scripts/avsync.py` measured the room with a phone: 335 ms from picture to
sound, of which the appliance was 42. Everything else was the television, but a phone cannot say
where inside the television, and it carries its own recorder offset that needed a clap to cancel.

With an HDMI audio extractor between the Apple TV and the TV, the appliance receives the SAME
programme twice:

* the extractor's ANALOG output on the ADC8x, inputs 1-2 -- the Apple TV's audio, the TV bypassed;
* the TV's OPTICAL output on the Pico -- the same audio after the TV has done whatever it does.

Both arrive on this machine, so both can be timestamped on CLOCK_MONOTONIC by the same process in
the same way, and the difference is the television's audio delay with no camera and no acoustic
path in it.

**How the two are put on one timeline.** Each input is read in small chunks and every read is
timestamped. For each read, (time - position/rate) is how late that read was; the MINIMUM over all
reads is the lower envelope -- the read that happened closest to when its data existed -- and the
rate is the regression slope. So T(frame) = t0 + slope * frame for each input. Buffering jitter
only ever makes a read LATER, which is why the lower envelope rather than the mean is the estimate.
Both inputs go through identical timestamping, so what remains is only each front end's fixed floor:
the Pico's 4 ms DMA block at most on one side, the extractor's DAC and the ADC's filter on the other.

**AC-3.** If the optical stream is a bitstream, decoded sample k of burst N is placed at raw frame
slot_start[N] + k -- i.e. the audio is timed to the START OF THE IEC 61937 SLOT that carries it.
A decoder then waits for its bytes (the "AC-3 frame" row of chain-latency.sh, ours, not the TV's),
so the number reported here is the TV's contribution alone: the time from the Apple TV emitting a
sound to the TV beginning to transmit it.

**Cost.** Stops `antinode-spdif` for the capture (the Pico is exclusive) and restarts it in a
`finally`, so a crash cannot leave the room silent. About `seconds + 5` of no optical audio.
"""
import argparse, os, re, subprocess, sys, threading, time
import numpy as np

SHM = "/dev/shm/tvdelay"
FS = 48000


def reader(proc, path, log):
    fd = proc.stdout.fileno()
    total = 0
    with open(path, "wb") as out:
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            total += len(b)
            log.append((total, time.clock_gettime(time.CLOCK_MONOTONIC)))
            out.write(b)


def timeline(log, bytes_per_frame):
    """Lower-envelope arrival model: T(frame) = t0 + slope*frame."""
    a = np.array(log, dtype=float)
    f = a[:, 0] / bytes_per_frame
    t = a[:, 1]
    keep = f > f.max() * 0.05                 # drop the start-up transient
    slope = np.polyfit(f[keep], t[keep], 1)[0]
    t0 = np.min(t[keep] - slope * f[keep])
    return t0, slope


def preambles(raw16):
    """Word indices of Pa (0xF872) immediately followed by Pb (0x4E1F), as spdif-ac3 scans."""
    w = raw16.view(np.uint16)
    return np.nonzero((w[:-1] == 0xF872) & (w[1:] == 0x4E1F))[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--skip-capture", action="store_true", help="re-analyse the last capture")
    a = ap.parse_args()
    os.makedirs(SHM, exist_ok=True)
    opt_raw, adc_raw = f"{SHM}/optical.raw", f"{SHM}/adc.raw"

    if not a.skip_capture:
        opt_log, adc_log = [], []
        subprocess.run(["sudo", "systemctl", "stop", "antinode-spdif"], check=True)
        time.sleep(1.0)
        try:
            # Same front end the service uses, minus --expect so a format change cannot end it.
            p_opt = subprocess.Popen(
                "exec taskset -c 0,1 sh -c 'spdif-usb-src --device /dev/ttyACM0 --quiet "
                "| spdif-decode --from-s16'", shell=True,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            # A small period so reads are frequent; the DAC8x's shared DAI requires the
            # playback's geometry, 8 ch S32_LE 48 kHz, or the open is refused.
            p_adc = subprocess.Popen(
                ["taskset", "-c", "0,1", "arecord", "-q", "-D", "hw:sndrpihifiberry", "-c", "8",
                 "-f", "S32_LE", "-r", str(FS), "--period-size=240", "--buffer-size=3840",
                 "-t", "raw", "-d", str(int(a.seconds) + 1)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            th = [threading.Thread(target=reader, args=(p_opt, opt_raw, opt_log)),
                  threading.Thread(target=reader, args=(p_adc, adc_raw, adc_log))]
            for x in th: x.start()
            time.sleep(a.seconds)
            p_opt.terminate()
            p_adc.wait(timeout=10)
            for x in th: x.join(timeout=10)
        finally:
            subprocess.run("pkill -f 'spdif-usb-src --device /dev/ttyACM0' ; true", shell=True)
            subprocess.run(["sudo", "systemctl", "start", "antinode-spdif"])
        np.save(f"{SHM}/opt_log.npy", np.array(opt_log))
        np.save(f"{SHM}/adc_log.npy", np.array(adc_log))
        print(f"captured {os.path.getsize(opt_raw)} optical bytes ({len(opt_log)} reads), "
              f"{os.path.getsize(adc_raw)} ADC bytes ({len(adc_log)} reads); service restarted")

    opt_log = np.load(f"{SHM}/opt_log.npy"); adc_log = np.load(f"{SHM}/adc_log.npy")
    ot0, oslope = timeline(opt_log, 4)
    at0, aslope = timeline(adc_log, 32)
    print(f"optical clock {1/oslope:.1f} Hz, ADC clock {1/aslope:.1f} Hz (vs CLOCK_MONOTONIC)")

    # ---- the ADC: extractor's analog output, inputs 1-2
    adc = np.fromfile(adc_raw, dtype="<i4").astype(np.float64)
    adc = adc[: len(adc) // 8 * 8].reshape(-1, 8)
    a_mono = adc[:, 0] + adc[:, 1]
    a_time = at0 + aslope * np.arange(len(a_mono))

    # ---- the optical: PCM, or an AC-3 bitstream to decode
    raw = np.fromfile(opt_raw, dtype="<i2")
    raw = raw[: len(raw) // 2 * 2]
    pre = preambles(raw)
    if len(pre) > 5:
        kind = "AC-3 bitstream"
        dec = subprocess.run(["/usr/local/bin/spdif-ac3", "--channels", "6"],
                             input=raw.tobytes(), capture_output=True)
        pcm = np.frombuffer(dec.stdout, dtype="<i2").astype(np.float64)
        pcm = pcm[: len(pcm) // 6 * 6].reshape(-1, 6)
        nburst = len(pcm) // 1536
        if nburst > len(pre):
            nburst = len(pre)
        skipped = re.findall(r"(\d+) skipped", dec.stderr.decode(errors="replace"))
        if skipped and int(skipped[-1]) != 0:
            print(f"WARNING: spdif-ac3 skipped {skipped[-1]} burst(s); burst-to-slot mapping may slip")
        slot = pre[:nburst] // 2                       # word index -> frame index (L,R pairs)
        o_mono = pcm[: nburst * 1536, 0] + pcm[: nburst * 1536, 1] + 0.707 * pcm[: nburst * 1536, 2]
        pos = (slot[:, None] + np.arange(1536)[None, :]).ravel()
        spacing = np.diff(slot)
        print(f"optical: {kind}, {nburst} bursts, slot spacing {np.median(spacing):.0f} frames "
              f"({spacing.min()}..{spacing.max()})")
    else:
        kind = "PCM"
        st = raw.reshape(-1, 2).astype(np.float64)
        o_mono = st[:, 0] + st[:, 1]
        pos = np.arange(len(o_mono))
        print(f"optical: {kind} stereo")
    o_time = ot0 + oslope * pos

    # ---- cross-correlate on the common monotonic clock
    # Resample the optical onto the ADC's time grid, shifted by candidate delays, via one FFT
    # correlation of both signals put on a uniform grid anchored at their own timelines.
    t_lo = max(o_time[0], a_time[0]) + 1.0
    t_hi = min(o_time[-1], a_time[-1]) - 1.0
    grid = np.arange(t_lo, t_hi, 1.0 / FS)
    og = np.interp(grid, o_time, o_mono)
    ag = np.interp(grid, a_time, a_mono)
    og -= og.mean(); ag -= ag.mean()
    n = 1 << int(np.ceil(np.log2(2 * len(grid))))
    xc = np.fft.irfft(np.fft.rfft(og, n) * np.conj(np.fft.rfft(ag, n)), n)
    maxlag = int(0.8 * FS)
    lags = np.concatenate([np.arange(0, maxlag), np.arange(-maxlag, 0)])
    vals = np.concatenate([xc[:maxlag], xc[-maxlag:]])
    k = int(np.argmax(np.abs(vals)))
    L = lags[k]
    # parabolic refinement
    i = k
    y0, y1, y2 = vals[i - 1], vals[i], vals[(i + 1) % len(vals)]
    frac = 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2) if (y0 - 2 * y1 + y2) != 0 else 0.0
    peak = abs(y1) / (np.sqrt(np.sum(og ** 2) * np.sum(ag ** 2)) + 1e-12)
    # r[L] = sum_t og[t+L] ag[t] peaks where og[t] ~ ag[t-L]: the optical copy is LATER by +L.
    # (Written the other way round first. With a ~200 ms answer expected either sign would have
    # looked plausible, which is exactly when a convention has to be derived rather than assumed.)
    D = (L + frac) / FS
    # second peak, to show the answer is not ambiguous
    mask = np.abs(lags - L) > int(0.02 * FS)
    second = np.max(np.abs(vals[mask])) / (abs(y1) + 1e-12)
    print(f"\ncorrelation peak {peak:.3f} (normalised), next-best peak {second:.2f} of it")
    sign = "LATER" if D > 0 else "EARLIER"
    print(f"\n  THE TV's OPTICAL OUTPUT IS {abs(D) * 1000:.1f} ms {sign} than the extractor's analog output")
    print(f"  (front-end floors not removed: Pico DMA block <= 4 ms on the optical side;")
    print(f"   extractor DAC + ADC8x filter, unmeasured and typically ~1 ms, on the analog side)")


if __name__ == "__main__":
    sys.exit(main())
