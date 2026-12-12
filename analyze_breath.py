"""
analyze_breath.py - check phone/IEM breathing recordings for breaths, wheezes and coughs.

Usage:
    pip install numpy scipy matplotlib soundfile librosa
    python analyze_breath.py recordings/                # every audio file in a folder
    python analyze_breath.py normal_01.wav wheeze_01.m4a
    python analyze_breath.py recordings/ --sensitivity high   # low / normal / high

For each file it prints a summary, saves <name>_analysis.png next to it,
and writes summary.csv in the current folder.

No training needed: this is rule-based, to prove the recordings contain
the signal before you build an ML model.
"""

import sys
import csv
from pathlib import Path

import numpy as np
import librosa
import matplotlib
import matplotlib.pyplot as plt
from scipy.signal import butter, sosfiltfilt, find_peaks

# ---------------- settings you can tune ----------------
SR = 16000              # everything is resampled to 16 kHz mono
BAND = (100, 2500)      # breath + wheeze frequency range (Hz)
N_FFT = 1024            # 64 ms FFT window
HOP = 256               # 16 ms hop
TONAL_DB = 7.5          # a tone must stick out this many dB above neighbouring frequencies (averaged)
PERSIST_FRAMES = 13     # ~0.2 s: how long a tone is averaged over before it counts
MIN_WHEEZE_S = 0.35     # a wheeze must last at least this long (speech syllables are ~0.1-0.3 s)
MAX_WHEEZE_S = 4.0      # longer than this is a constant background tone, not a wheeze
BG_MARGIN_DB = 8.0      # tone must be this much louder than the background at its pitch
AIRFLOW_DB = 4.0        # breath hiss must be this much above background at the same time
AIRFLOW_BAND = (150, 1000)
WHEEZE_MAX_HZ = 1600    # ignore tones above this (most wheezes are 100-1000 Hz)
BEEP_STEADY_DB = 1.0    # beep = loudness varies less than this (dB std) ...
BEEP_PITCH_SD_HZ = 2.0  # ... AND pitch varies less than this (Hz std)
COUGH_MIN_FLAT = 0.15   # coughs are noisy bursts; voiced speech is tonal (low flatness)
COUGH_DB = 12.0         # cough: this many dB louder than the surrounding 2 s ...
COUGH_MAX_S = 0.6       # ... for at most this long, with a fast onset
# sensitivity presets: (TONAL_DB, BG_MARGIN_DB, AIRFLOW_DB)
SENSITIVITY = {
    "low":    (9.0, 10.0, 6.0),   # fewest false alarms, needs a clear wheeze
    "normal": (7.5,  8.0, 4.0),
    "high":   (6.3,  6.0, 3.0),   # catches faint / distant wheezes, more false alarms
}
SENS_ORDER = ["low", "normal", "high"]
SENS_LEVEL = "normal"


def set_sensitivity(level):
    global TONAL_DB, BG_MARGIN_DB, AIRFLOW_DB, SENS_LEVEL
    TONAL_DB, BG_MARGIN_DB, AIRFLOW_DB = SENSITIVITY[level]
    SENS_LEVEL = level


RATE_PEAK_FRAC = 0.85   # breathing rate: shortest lag scoring >= this fraction of the best
AUDIO_EXT = {".wav", ".m4a", ".mp3", ".aac", ".ogg", ".flac", ".3gp", ".amr"}
# -------------------------------------------------------


def load(path):
    y, _ = librosa.load(path, sr=SR, mono=True)
    y = y - np.mean(y)
    return y


def bandpass(y, lo, hi, order=4):
    sos = butter(order, [lo, hi], btype="band", fs=SR, output="sos")
    return sosfiltfilt(sos, y)


def frame_db(y):
    rms = librosa.feature.rms(y=y, frame_length=N_FFT, hop_length=HOP, center=True)[0]
    return 20 * np.log10(rms + 1e-10)


def breath_metrics(y_bp, mask_spans=()):
    """Loudness envelope -> breath peaks -> breathing rate."""
    env = np.abs(y_bp)
    # blank out coughs (in samples) so they don't distort the breathing rhythm
    if mask_spans:
        fill = np.median(env)
        for a, b in mask_spans:
            env[max(a - SR // 20, 0): b + SR // 20] = fill
    # smooth to ~1 Hz so each breath phase is one bump
    sos = butter(2, 1.0, btype="low", fs=SR, output="sos")
    env = sosfiltfilt(sos, env)
    step = SR // 50                      # 50 Hz envelope
    env = env[::step]
    env_sr = SR / step
    env = np.clip(env, 0, None)
    if env.max() <= 0:
        return env, env_sr, np.array([]), np.nan
    env = env / env.max()
    # bumps = individual inhale/exhale sounds (for the plot)
    peaks, _ = find_peaks(env, distance=int(0.6 * env_sr), prominence=0.15)
    # breathing period from autocorrelation: inhale and exhale sound different,
    # so the full-breath lag (inhale->next inhale) scores higher than the half lag
    e = env - env.mean()
    ac = np.correlate(e, e, mode="full")[len(e) - 1:]
    if ac[0] <= 0:
        return env, env_sr, peaks, np.nan
    # unbiased: divide by the number of overlapping samples, so long lags
    # (slow breathing, short windows) are not penalised
    ac = ac / (len(e) - np.arange(len(ac)))
    ac = ac / ac[0]
    lo, hi = int(1.5 * env_sr), min(int(20 * env_sr), int(len(ac) * 0.6))
    rate = np.nan
    if hi > lo:
        cand, props = find_peaks(ac[lo:hi], height=0.1)
        if len(cand):
            h = props["peak_heights"]
            # a periodic signal scores equally at 1x, 2x, 3x the period: take the
            # SHORTEST lag that is nearly as strong as the best one
            best = cand[np.argmax(h >= RATE_PEAK_FRAC * h.max())] + lo
            rate = 60.0 / (best / env_sr)
    return env, env_sr, peaks, rate


def background_profile(y_bp):
    """Per-frequency background level (dB) from the quietest frames.
    Steady background tones (fan hum, AC, electrical whine) show up here."""
    S = np.abs(librosa.stft(y_bp, n_fft=N_FFT, hop_length=HOP)) ** 2 + 1e-12
    e = S.sum(axis=0)
    quiet = e <= np.percentile(e, 20)
    return 10 * np.log10(np.median(S[:, quiet], axis=1))


def _is_beep(S, freqs, over_bg, bins, i, j):
    """Electronic beeps have a perfectly fixed pitch AND constant loudness.
    Real wheezes wobble in pitch and swell/fade with airflow."""
    b = int(np.median(bins[i:j]))
    L = j - i
    c0, c1 = i + int(0.2 * L), j - int(0.2 * L)
    if c1 - c0 < 3 or b < 4 or b > S.shape[0] - 5:
        return False
    # sub-bin pitch per frame (parabolic interpolation around the strongest bin near b)
    pitch = []
    for k in range(c0, c1):
        seg = np.log(S[b - 3:b + 4, k])
        m = int(np.argmax(seg))
        if 0 < m < len(seg) - 1:
            a_, b_, c_ = seg[m - 1], seg[m], seg[m + 1]
            off = 0.5 * (a_ - c_) / (a_ - 2 * b_ + c_ + 1e-12)
        else:
            off = 0.0
        pitch.append(freqs[b - 3 + m] + off * (freqs[1] - freqs[0]))
    level = over_bg[max(b - 1, 0):b + 2].max(axis=0)[c0:c1]
    return float(np.std(pitch)) < BEEP_PITCH_SD_HZ and float(np.std(level)) < BEEP_STEADY_DB


def wheeze_frames(y_bp, db, noise_floor, bg_db=None):
    """Per frame: is there a lasting tone riding on breath noise, that is not background?

    How it works:
      * the spectrum is averaged over ~50 ms, then each frequency's "peakiness"
        (how far it sticks out above its neighbours) is averaged over ~0.2 s.
        Random breath noise averages out to ~4-5 dB; a real tone stays high.
        Each tone is tracked at its own frequency, so 2-3 simultaneous tones
        (polyphonic wheeze) are fine.
    A frame counts as wheeze only if:
      1. some frequency has peakiness > TONAL_DB                  (a lasting tone)
      2. that tone is BG_MARGIN_DB above the room background       (not fan hum / AC)
      3. breath hiss in 150-1000 Hz is AIRFLOW_DB above background (needs airflow)
      4. fewer than 4 separate tones at once                      (speech = many harmonics)
    and the run lasts MIN_WHEEZE_S..MAX_WHEEZE_S and is not a constant-loudness beep.
    """
    from scipy.ndimage import uniform_filter1d, median_filter
    S = np.abs(librosa.stft(y_bp, n_fft=N_FFT, hop_length=HOP)) ** 2 + 1e-12
    freqs = librosa.fft_frequencies(sr=SR, n_fft=N_FFT)
    if bg_db is None:
        bg_db = background_profile(y_bp)
    n = min(len(db), S.shape[1])

    band = (freqs >= BAND[0]) & (freqs <= BAND[1])
    Sb = S[band]
    flat = np.exp(np.mean(np.log(Sb), axis=0)) / np.mean(Sb, axis=0)   # for plots/coughs

    D = 10 * np.log10(uniform_filter1d(S, 3, axis=1))                  # ~50 ms smoothing
    over_bg = D - bg_db[:, None]
    peaky = D - median_filter(D, size=(21, 1), mode="nearest")          # vs neighbours (~330 Hz)
    peaky = uniform_filter1d(peaky, PERSIST_FRAMES, axis=1)             # persistence (~0.2 s)

    tone_band = (freqs >= 100) & (freqs <= WHEEZE_MAX_HZ)
    cand = (peaky > TONAL_DB) & (over_bg > BG_MARGIN_DB) & tone_band[:, None]

    air_band = (freqs >= AIRFLOW_BAND[0]) & (freqs <= AIRFLOW_BAND[1])
    airflow = np.median(over_bg[air_band], axis=0)

    score = np.where(cand, peaky, -np.inf)
    bins = score.argmax(axis=0)
    has_tone = cand.any(axis=0)
    # count separate tones (runs of candidate bins) per frame
    edges = np.diff(cand.astype(np.int8), axis=0)
    n_tones = (edges == 1).sum(axis=0) + cand[0]

    tonal = (has_tone & (airflow > AIRFLOW_DB) & (n_tones < 4))[:n]
    peak_hz = freqs[bins]
    prominence = np.where(has_tone, peaky[bins, np.arange(S.shape[1])], 0.0)

    min_frames = int(np.ceil(MIN_WHEEZE_S * SR / HOP))
    max_frames = int(MAX_WHEEZE_S * SR / HOP)
    segs = []
    i = 0
    while i < n:
        if tonal[i]:
            j = i
            while j < n and tonal[j]:
                j += 1
            if min_frames <= j - i <= max_frames and not _is_beep(S, freqs, over_bg, bins, i, j):
                segs.append((i, j, float(np.median(peak_hz[i:j]))))
            i = j
        else:
            i += 1
    return S, freqs, flat[:n], prominence[:n], segs


def cough_events(db, noise_floor, flat=None):
    """Short, loud bursts with a fast onset, compared with the surrounding breathing."""
    from scipy.ndimage import median_filter
    local = median_filter(db, size=int(2.0 * SR / HOP), mode="nearest")
    hot = (db > local + COUGH_DB) & (db > noise_floor + COUGH_DB)
    max_frames = int(COUGH_MAX_S * SR / HOP)
    events = []
    i = 0
    while i < len(hot):
        if hot[i]:
            j = i
            while j < len(hot) and hot[j]:
                j += 1
            onset_ok = i >= 3 and (db[i] - db[i - 3]) > 8   # rose >8 dB in ~50 ms
            noisy = flat is None or np.median(flat[i:min(j, len(flat))]) > COUGH_MIN_FLAT
            if (j - i) <= max_frames and onset_ok and noisy:
                events.append((i, j))
            i = j
        else:
            i += 1
    return events


def analyze(path):
    y = load(path)
    dur = len(y) / SR
    y_bp = bandpass(y, *BAND)
    db = frame_db(y_bp)
    noise_floor = np.percentile(db, 10)

    S, freqs, flat, prom, wsegs = wheeze_frames(y_bp, db, noise_floor)
    coughs = cough_events(db, noise_floor, flat)
    env, env_sr, peaks, rate = breath_metrics(y_bp, [(a * HOP, b * HOP) for a, b in coughs])

    t_frame = HOP / SR
    loud_frames = np.sum(db > noise_floor + 6)
    wheeze_time = sum((b - a) * t_frame for a, b, _ in wsegs)
    wheeze_pct = 100 * wheeze_time / max(loud_frames * t_frame, 1e-9)
    loud = db[: len(flat)] > noise_floor + 6
    mean_flat = float(np.mean(flat[loud])) if loud.any() else np.nan

    loudness = float(np.percentile(db, 90) - noise_floor)
    if wsegs and wheeze_pct > 5:
        verdict = "WHEEZE-LIKE"
    elif coughs:
        verdict = "BREATH + COUGH"
    else:
        verdict = "NORMAL BREATH"
    if np.isfinite(rate) and rate > 20:
        verdict += " (FAST)"
    elif np.isfinite(rate) and rate < 8:
        verdict += " (SLOW)"

    summary = {
        "file": Path(path).name,
        "duration_s": round(dur, 1),
        "breath_rate_per_min": round(rate, 1) if np.isfinite(rate) else "",
        "wheeze_segments": len(wsegs),
        "wheeze_pct_of_sound": round(wheeze_pct, 1),
        "wheeze_pitch_hz": round(float(np.median([s[2] for s in wsegs])), 0) if wsegs else "",
        "coughs": len(coughs),
        "mean_flatness": round(mean_flat, 3) if np.isfinite(mean_flat) else "",
        "breath_loudness_db": round(loudness, 1),   # compare between files from the same mic setup
        "noise_floor_db": round(float(noise_floor), 1),
        "verdict": verdict,
    }

    plot(path, y, env, env_sr, peaks, S, freqs, flat, db, noise_floor, wsegs, coughs, summary)
    return summary


def plot(path, y, env, env_sr, peaks, S, freqs, flat, db, noise_floor, wsegs, coughs, s):
    t_frame = HOP / SR
    fig, ax = plt.subplots(4, 1, figsize=(12, 10), sharex=True,
                           gridspec_kw={"height_ratios": [1, 2.2, 1, 1]})
    t = np.arange(len(y)) / SR
    ax[0].plot(t, y, lw=0.4, color="#555")
    ax[0].set_ylabel("waveform")
    ax[0].set_title(f"{s['file']}  ->  {s['verdict']}   "
                    f"(breaths/min: {s['breath_rate_per_min']}, wheeze: {s['wheeze_pct_of_sound']}%, "
                    f"coughs: {s['coughs']})")

    keep = freqs <= 4000
    Sdb = 10 * np.log10(S[keep] + 1e-12)
    ax[1].imshow(Sdb, origin="lower", aspect="auto", cmap="magma",
                 extent=[0, S.shape[1] * t_frame, 0, freqs[keep][-1]],
                 vmin=np.percentile(Sdb, 5), vmax=np.percentile(Sdb, 99.5))
    for a, b, hz in wsegs:
        ax[1].plot([a * t_frame, b * t_frame], [hz, hz], color="cyan", lw=3)
    ax[1].set_ylabel("Hz (spectrogram)\ncyan = wheeze")

    te = np.arange(len(env)) / env_sr
    ax[2].plot(te, env, color="#1f77b4")
    ax[2].plot(te[peaks], env[peaks], "o", color="orange", ms=5)
    ax[2].set_ylabel("breath\nenvelope")

    tf = np.arange(len(flat)) * t_frame
    ax[3].plot(tf, flat, color="#2ca02c", lw=0.8, label="flatness (low = tonal)")
    ax3b = ax[3].twinx()
    ax3b.plot(np.arange(len(db)) * t_frame, db, color="#999", lw=0.6)
    for a, b in coughs:
        ax[3].axvspan(a * t_frame, b * t_frame, color="red", alpha=0.3)
    ax[3].set_ylabel("flatness")
    ax3b.set_ylabel("level dB (grey)")
    ax[3].set_xlabel("time (s)   red = cough")

    plt.tight_layout()
    out = Path(path).with_name(Path(path).stem + "_analysis.png")
    plt.savefig(out, dpi=110)
    plt.close(fig)


def collect(args):
    files = []
    for a in args:
        p = Path(a)
        if p.is_dir():
            files += sorted(f for f in p.iterdir() if f.suffix.lower() in AUDIO_EXT)
        elif p.suffix.lower() in AUDIO_EXT:
            files.append(p)
    return files


def main():
    plt.switch_backend("Agg")   # files only, no windows
    args = sys.argv[1:]
    if "--sensitivity" in args:
        k = args.index("--sensitivity")
        set_sensitivity(args[k + 1])
        del args[k:k + 2]
    files = collect(args)
    if not files:
        print(__doc__)
        sys.exit(1)
    rows = []
    for f in files:
        try:
            s = analyze(f)
        except Exception as e:
            print(f"{f.name}: could not analyse ({e})")
            continue
        rows.append(s)
        print(f"{s['file']:<28} {s['verdict']:<16} breaths/min={s['breath_rate_per_min']!s:<6} "
              f"wheeze={s['wheeze_pct_of_sound']}% pitch={s['wheeze_pitch_hz']!s:<6} "
              f"coughs={s['coughs']} loudness={s['breath_loudness_db']}dB")
    if rows:
        with open("summary.csv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print("\nSaved summary.csv and one *_analysis.png per file.")


if __name__ == "__main__":
    main()
