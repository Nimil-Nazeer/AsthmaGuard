"""
record_breath.py - record breathing clips from a laptop/earphone mic and analyse them.

Put this file in the same folder as analyze_breath.py, then:

    pip install sounddevice numpy scipy matplotlib soundfile librosa

    python record_breath.py --list                 # 1. find your earphone mic's number
    python record_breath.py --device 3 --test      # 2. 5 s level check
    python record_breath.py --device 3 --name ravi # 3. guided recording session
    python record_breath.py --device 3 --live      # 4. live view: breathing pattern, wheeze, cough
    python record_breath.py --device 3 --live --sensitivity high
    python record_breath.py --list-ports                    # find the ESP32-S3 band's COM port
    python record_breath.py --device 3 --live --band COM5   # audio + band (HR, HRV, motion, vibration coach)

Recordings are saved as 16 kHz mono WAV in recordings/ and analysed right away.
"""

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf
from scipy.signal import resample_poly

import analyze_breath as ab

OUT_SR = 16000
OUT_DIR = Path("recordings")
QUIET_S = 3.0           # calibration step 1: silence, to learn the room background
BASELINE_S = 15.0       # calibration step 2: normal breathing, to learn YOUR normal
HEAVY_DB = 6.0          # breaths this many dB louder than your normal = heavy breathing
FAST_BPM = 22           # faster than this (and FAST_FACTOR x your normal) = fast breathing
FAST_FACTOR = 1.4
SLOW_BPM = 8            # slower than this = slow breathing (e.g. guided 6/min)
HR_UP_BPM = 10          # band: heart rate this much above your normal counts towards stress
HRV_DROP = 0.7          # band: HRV (RMSSD) below 70% of your normal counts towards stress
COACH_TRIGGER_S = 6     # auto coach: start the vibration guide after this long stressed
COACH_RELEASE_S = 30    # auto coach: stop it after this long calm

# label, seconds, instruction
PROTOCOL = [
    ("silence",        15, "Stay completely still and quiet."),
    ("normal",         45, "Breathe calmly through your NOSE."),
    ("normal_mouth",   45, "Breathe calmly through your MOUTH."),
    ("slow_6bpm",      60, "Slow breathing: 4 s in, 6 s out."),
    ("forced_exhale",  45, "Deep breath in, then blow out HARD and fast. Repeat ~5 times."),
    ("wheeze_sim",     45, "Imitate a wheeze: tight, whistling exhale through pursed lips."),
    ("cough",          45, "Breathe normally, cough 3-4 times spread out."),
    ("speech",         30, "Talk normally (count, read something aloud)."),
]


def list_devices():
    print("\nInput devices (pick your earphone/headset mic):\n")
    default_in = sd.default.device[0]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            api = sd.query_hostapis(d["hostapi"])["name"]
            mark = "  <- default" if i == default_in else ""
            print(f"  [{i:>2}] {d['name']}  ({api}, {int(d['default_samplerate'])} Hz){mark}")
    print("\nLook for names like 'Headset', 'Headphone', 'External Microphone' or your earphone's name.")
    print("On Windows, prefer the WASAPI or MME entry of that mic.\n")


def device_rate(device):
    return int(sd.query_devices(device, "input")["default_samplerate"])


def record(device, seconds, show_meter=True):
    """Record at the device's native rate, return 16 kHz mono float32."""
    sr = device_rate(device)
    chunks = []
    peak = [0.0]

    def cb(indata, frames, t, status):
        mono = indata.mean(axis=1) if indata.ndim > 1 else indata[:, 0]
        chunks.append(mono.copy())
        peak[0] = max(peak[0] * 0.9, float(np.abs(mono).max()))

    with sd.InputStream(device=device, channels=1, samplerate=sr, dtype="float32", callback=cb):
        t0 = time.time()
        while (left := seconds - (time.time() - t0)) > 0:
            if show_meter:
                db = 20 * np.log10(peak[0] + 1e-9)
                bars = int(np.clip((db + 60) / 60 * 30, 0, 30))
                print(f"\r  {left:4.1f}s  [{'#' * bars}{'.' * (30 - bars)}] {db:6.1f} dBFS ",
                      end="", flush=True)
            time.sleep(0.1)
    print()
    y = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    if sr != OUT_SR:
        g = np.gcd(sr, OUT_SR)
        y = resample_poly(y, OUT_SR // g, sr // g).astype(np.float32)
    return y


def level_report(y):
    peak = float(np.abs(y).max()) if len(y) else 0.0
    rms_db = 20 * np.log10(np.sqrt(np.mean(y ** 2)) + 1e-9) if len(y) else -120
    msg = f"  peak {20*np.log10(peak+1e-9):.1f} dBFS, average {rms_db:.1f} dBFS"
    if peak > 0.98:
        msg += "  !! CLIPPING - move the mic further away or lower input volume"
    elif peak < 0.01:
        msg += "  !! VERY QUIET - wrong mic selected, or raise input volume / move mic closer"
    return msg


def save(y, name):
    OUT_DIR.mkdir(exist_ok=True)
    path = OUT_DIR / f"{name}.wav"
    k = 2
    while path.exists():
        path = OUT_DIR / f"{name}_{k}.wav"
        k += 1
    sf.write(path, y, OUT_SR, subtype="PCM_16")
    return path


def session(device, person, only=None):
    import matplotlib.pyplot as plt
    plt.switch_backend("Agg")   # save analysis images without popping up windows

    steps = [p for p in PROTOCOL if only is None or p[0] in only]
    print(f"\nRecording session for '{person}' - {len(steps)} clips.")
    print("Clip the earphone mic to your collar, 5-10 cm from nose/mouth. Keep the cable still.\n")
    rows = []
    for label, secs, instr in steps:
        while True:
            print(f"--- {label} ({secs} s) ---\n  {instr}")
            cmd = input("  Enter = start, s = skip, q = quit: ").strip().lower()
            if cmd == "q":
                return rows
            if cmd == "s":
                break
            for c in (3, 2, 1):
                print(f"  starting in {c}...", end="\r", flush=True)
                time.sleep(1)
            y = record(device, secs)
            print(level_report(y))
            path = save(y, f"{label}_{person}")
            s = ab.analyze(path)
            rows.append(s)
            print(f"  saved {path}  ->  {s['verdict']}, breaths/min={s['breath_rate_per_min']}, "
                  f"wheeze={s['wheeze_pct_of_sound']}%, coughs={s['coughs']}")
            print(f"  plot: {path.with_name(path.stem + '_analysis.png')}")
            if input("  Keep it? Enter = yes, r = redo: ").strip().lower() == "r":
                continue
            break
        print()
    return rows


def live(device, view_s=6.0, rate_s=20.0, band=None):
    """Rolling spectrogram with live breathing pattern / wheeze / cough readout.

    Calibration (automatic at start, press C to redo):
      1. QUIET_S seconds of silence  -> room background
      2. BASELINE_S seconds of normal calm breathing -> your normal loudness and rate
    Then each moment is labelled: calm / HEAVY / FAST / SLOW breathing, WHEEZE, COUGH.
    Keys: C = recalibrate, 1/2/3 = wheeze sensitivity low/normal/high.
    With a band (--band PORT): heart rate, HRV, IMU breathing in a third panel, a stress level,
    and keys G = breathing guide on/off, A = auto coach on/off (starts the vibration guide
    by itself when breathing stays heavy/fast or stress stays high).
    """
    import matplotlib.pyplot as plt
    from collections import deque

    for backend in ("TkAgg", "QtAgg"):
        try:
            plt.switch_backend(backend)
            break
        except Exception:
            continue
    if plt.get_backend().lower() == "agg":
        print("Could not open a plot window. Try: pip install pyqt5   and run again.")
        return

    for k in list(plt.rcParams):                 # free the keyboard (matplotlib uses s, g, c, ... itself)
        if k.startswith("keymap."):
            plt.rcParams[k] = []

    sr = device_rate(device)
    buf = deque(maxlen=int(rate_s * sr))
    buf.extend(np.zeros(int(rate_s * sr), dtype=np.float32))

    def cb(indata, frames, t, status):
        buf.extend(indata[:, 0])

    plt.ion()
    if band is not None:
        fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(11, 8.5), gridspec_kw={"height_ratios": [3, 1.2, 1.4]})
        band_line, = ax3.plot([], [], color="#2e9e4f")
        ax3.set_xlim(-30, 0)
        ax3.set_ylabel("band breath (mg)")
        ax3.set_xlabel("seconds   |   C = recalibrate   |   1/2/3 = wheeze sensitivity   |   "
                       "G = vibration guide on/off   |   A = auto coach on/off")
    else:
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 6.5), gridspec_kw={"height_ratios": [3, 1.2]})
    img = ax1.imshow(np.zeros((10, 10)), origin="lower", aspect="auto", cmap="magma",
                     extent=[-view_s, 0, 0, 4000])
    ax1.set_ylabel("Hz")
    line, = ax2.plot([], [], color="#1f77b4")
    ax2.set_xlim(-rate_s, 0)
    ax2.set_ylim(0, 1.05)
    ax2.set_ylabel("breathing")
    if band is None:
        ax2.set_xlabel("seconds   |   C = recalibrate   |   1/2/3 = wheeze sensitivity   |   close window to stop")
    fig.subplots_adjust(hspace=0.55 if band is not None else 0.4, top=0.93, bottom=0.08)
    marks = []
    g = np.gcd(sr, OUT_SR)
    st = {"phase": None, "until": 0.0, "bg": None, "bg_level": None,
          "base_int": None, "base_rate": None, "since": 0.0,
          "pattern_prev": None, "pattern_shown": "calm breathing",
          "base_hr": float("nan"), "base_rmssd": float("nan"),
          "auto": True, "coach_started": False, "stress_since": None, "calm_since": None}

    def start_calibration():
        st["phase"], st["until"] = "quiet", time.time() + QUIET_S
        print(f"Step 1: stay QUIET, hold your breath for {QUIET_S:.0f} s...")

    def on_key(event):
        k = (event.key or "").lower()
        if k == "c":
            start_calibration()
        elif k in ("1", "2", "3"):
            ab.set_sensitivity(ab.SENS_ORDER[int(k) - 1])
            print(f"Wheeze sensitivity: {ab.SENS_LEVEL}")
        elif k == "g" and band is not None:
            band.guide(not band.guide_on)
            st["coach_started"] = False
            print("Vibration guide", "ON" if band.guide_on else "OFF")
        elif k == "a" and band is not None:
            st["auto"] = not st["auto"]
            print("Auto coach", "ON" if st["auto"] else "OFF")
    fig.canvas.mpl_connect("key_press_event", on_key)

    def audio(seconds):
        y = np.array(buf, dtype=np.float32)[-int(seconds * sr):]
        if sr != OUT_SR:
            y = resample_poly(y, OUT_SR // g, sr // g)
        return ab.bandpass(y, *ab.BAND)

    def intensity(db):
        """How loud the breaths are: 90th percentile level above the room background."""
        return float(np.percentile(db, 90) - st["bg_level"])

    with sd.InputStream(device=device, channels=1, samplerate=sr, dtype="float32", callback=cb):
        start_calibration()
        while plt.fignum_exists(fig.number):
            now = time.time()
            if st["phase"] == "quiet":
                if now < st["until"]:
                    ax1.set_title(f"CALIBRATING 1/2 - stay quiet, hold your breath ({st['until'] - now:.0f} s)",
                                  color="darkorange")
                    plt.pause(0.3)
                    continue
                y_q = audio(QUIET_S)
                st["bg"] = ab.background_profile(y_q)
                st["bg_level"] = float(np.median(ab.frame_db(y_q)))
                st["phase"], st["until"] = "baseline", now + BASELINE_S
                print(f"Step 2: breathe NORMALLY and calmly for {BASELINE_S:.0f} s...")
            if st["phase"] == "baseline":
                if now < st["until"]:
                    ax1.set_title(f"CALIBRATING 2/2 - breathe normally and calmly ({st['until'] - now:.0f} s)",
                                  color="darkorange")
                    plt.pause(0.3)
                    continue
                y_b = audio(BASELINE_S)
                db_b = ab.frame_db(y_b)
                st["base_int"] = intensity(db_b)
                _, _, _, r = ab.breath_metrics(y_b)
                st["base_rate"] = r if np.isfinite(r) else 14.0
                st["phase"] = None
                st["since"] = now
                if band is not None:
                    st["base_hr"], st["base_rmssd"] = band.hr(), band.rmssd(BASELINE_S + 5)
                print(f"Baseline: loudness {st['base_int']:.0f} dB above room, "
                      f"rate {st['base_rate']:.0f}/min. Go!")

            # ---- analysis ----
            # breathing rate needs a long window, but never include the silent calibration part
            y_long = audio(min(rate_s, BASELINE_S + (now - st["since"])))
            y_bp = y_long[-int(view_s * OUT_SR):]    # spectrogram / wheeze / cough window
            db = ab.frame_db(y_bp)
            nf = np.percentile(db, 10)
            S, freqs, flat, _, wsegs = ab.wheeze_frames(y_bp, db, nf, st["bg"])
            coughs = ab.cough_events(db, nf, flat)
            db_long = ab.frame_db(y_long)
            nf_long = np.percentile(db_long, 10)
            coughs_long = ab.cough_events(db_long, nf_long)
            env, env_sr, _, rate = ab.breath_metrics(y_long, [(a * ab.HOP, b * ab.HOP) for a, b in coughs_long])
            inten = intensity(db[-int(4.0 * OUT_SR / ab.HOP):])   # last ~4 s

            # ---- breathing pattern vs YOUR baseline ----
            heavy = inten > st["base_int"] + HEAVY_DB
            fast = np.isfinite(rate) and rate > max(FAST_BPM, st["base_rate"] * FAST_FACTOR)
            slow = np.isfinite(rate) and rate < SLOW_BPM
            quiet = inten < st["base_int"] - 10        # no breath sound at all
            if quiet:
                pattern = "no breath sound"
            elif heavy and fast:
                pattern = "HEAVY + FAST breathing"
            elif heavy:
                pattern = "HEAVY breathing"
            elif fast:
                pattern = "FAST breathing"
            elif slow:
                pattern = "slow breathing"
            else:
                pattern = "calm breathing"
            # only change the shown label once it has held for two updates (no flicker)
            if pattern == st["pattern_prev"]:
                st["pattern_shown"] = pattern
            st["pattern_prev"] = pattern
            pattern = st["pattern_shown"]

            tf = ab.HOP / ab.SR
            n = S.shape[1]
            recent = [w for w in wsegs if (w[1] - n) * tf > -2.5]
            if recent and len(wsegs) >= 2:
                status, color = "WHEEZE", "crimson"
            elif recent:
                status, color = "possible wheeze", "darkorange"
            elif coughs:
                status, color = "COUGH", "crimson"
            else:
                status = pattern
                color = "crimson" if ("HEAVY" in pattern or "FAST" in pattern) else "black"

            # ---- band: heart rate, HRV, stress, auto coach ----
            stress_pts = int("HEAVY" in pattern) + int("FAST" in pattern) + int(status in ("WHEEZE", "COUGH"))
            band_txt = ""
            if band is not None:
                hr, rmssd = band.hr(), band.rmssd(30)
                if not np.isfinite(st["base_hr"]) and np.isfinite(hr):
                    st["base_hr"] = hr                 # finger/wrist went on after calibration
                if not np.isfinite(st["base_rmssd"]) and np.isfinite(rmssd):
                    st["base_rmssd"] = rmssd
                if np.isfinite(hr) and np.isfinite(st["base_hr"]) and hr > st["base_hr"] + HR_UP_BPM:
                    stress_pts += 1
                if np.isfinite(rmssd) and np.isfinite(st["base_rmssd"]) and rmssd < HRV_DROP * st["base_rmssd"]:
                    stress_pts += 1

                stressed = stress_pts >= 2 or "HEAVY" in pattern or "FAST" in pattern
                st["stress_since"] = (st["stress_since"] or now) if stressed else None
                st["calm_since"] = (st["calm_since"] or now) if stress_pts == 0 else None
                if (st["auto"] and not band.guide_on and st["stress_since"]
                        and now - st["stress_since"] >= COACH_TRIGGER_S):
                    band.guide(True)
                    st["coach_started"] = True
                    print("Coach: breathing looks stressed -> starting the vibration guide")
                if (band.guide_on and st["coach_started"] and st["calm_since"]
                        and now - st["calm_since"] >= COACH_RELEASE_S):
                    band.guide(False)
                    st["coach_started"] = False
                    print("Coach: calm again -> guide off")

                tb, bb = band.breath_series(30)
                band_line.set_data(tb, bb)
                if len(bb):
                    lim = max(2.0, float(np.max(np.abs(bb))) * 1.2)
                    ax3.set_ylim(-lim, lim)
                last = band.latest()
                phase = {1: "breathe IN", 2: "breathe OUT"}.get(last[6] if last else 0, "")
                fmt = lambda v, f: (f % v) if np.isfinite(v) else "--"
                imu_rate = band.imu_breath_rate(30)
                mot = band.motion()
                band_txt = (f"HR {fmt(hr, '%.0f')} bpm (normal {fmt(st['base_hr'], '%.0f')})   "
                            f"HRV {fmt(rmssd, '%.0f')} ms (normal {fmt(st['base_rmssd'], '%.0f')})   "
                            f"band breath {fmt(imu_rate, '%.0f')}/min   "
                            f"{'MOVING' if np.isfinite(mot) and mot > 30 else 'still'}   "
                            f"guide {'ON ' + phase if band.guide_on else 'off'}   auto {'on' if st['auto'] else 'off'}")
                if not band.connected:
                    band_txt = "band: NO DATA (check the USB cable / COM port, close Serial Monitor)"
                elif not band.finger():
                    band_txt = "band: sensor not on skin   " + band_txt
                ax3.set_title(band_txt, fontsize=9, loc="left")
            stress_lvl = ["relaxed", "mild stress", "HIGH stress"][min(stress_pts, 2)]

            # ---- draw ----
            keep = freqs <= 4000
            Sdb = 10 * np.log10(S[keep] + 1e-12)
            img.set_data(Sdb)
            img.set_clim(np.percentile(Sdb, 5), np.percentile(Sdb, 99.5))
            for m in marks:
                m.remove()
            marks.clear()
            for a, b, hz in wsegs:
                marks.append(ax1.plot([(a - n) * tf, (b - n) * tf], [hz, hz], color="cyan", lw=3)[0])
            for a, b in coughs:
                marks.append(ax1.axvspan((a - n) * tf, (b - n) * tf, color="red", alpha=0.25))
            ax1.set_xlim(-view_s, 0)
            te = np.arange(len(env)) / env_sr - len(env) / env_sr
            line.set_data(te, env)
            rate_txt = f"{rate:.0f}/min" if np.isfinite(rate) else "--"
            ax1.set_title(f"{status}      [{stress_lvl}]" if band is not None else status,
                          color=color, fontsize=15, fontweight="bold")
            ax2.set_title(f"rate {rate_txt} (your normal {st['base_rate']:.0f})     "
                          f"loudness {inten:.0f} dB (your normal {st['base_int']:.0f})     "
                          f"wheeze sensitivity: {ab.SENS_LEVEL}", fontsize=9, loc="left")
            fig.canvas.draw_idle()
            plt.pause(0.4)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="list input devices")
    p.add_argument("--device", type=int, help="input device number from --list")
    p.add_argument("--test", action="store_true", help="5 s level check")
    p.add_argument("--name", default="me", help="person's name, used in file names")
    p.add_argument("--only", nargs="+", help="record only these clip labels, e.g. --only normal cough")
    p.add_argument("--live", action="store_true", help="live spectrogram + detector")
    p.add_argument("--sensitivity", choices=["low", "normal", "high"], default="normal",
                   help="wheeze sensitivity (live mode: press 1/2/3 to change)")
    p.add_argument("--band", metavar="PORT", help="ESP32-S3 band serial port, e.g. COM5 (live mode)")
    p.add_argument("--list-ports", action="store_true", help="list serial ports (to find the band)")
    a = p.parse_args()
    ab.set_sensitivity(a.sensitivity)

    if a.list_ports:
        import band_link
        band_link.list_ports()
        return

    if a.list or a.device is None:
        list_devices()
        if a.device is None:
            print("Then run again with --device <number>.")
        return

    if a.test:
        print("Breathe normally near the mic for 5 s...")
        y = record(a.device, 5)
        print(level_report(y))
        return

    if a.live:
        band = None
        if a.band:
            import band_link
            band = band_link.Band(a.band)
            print(f"Band on {a.band}: waiting for data...")
        try:
            live(a.device, band=band)
        finally:
            if band is not None:
                band.guide(False)
                band.close()
        return

    rows = session(a.device, a.name, a.only)
    if rows:
        print("Summary:")
        for s in rows:
            print(f"  {s['file']:<32} {s['verdict']:<16} wheeze={s['wheeze_pct_of_sound']}% coughs={s['coughs']}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
        sys.exit(0)
