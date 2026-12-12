# AsthmaGuard

A wristband that spots the start of an asthma attack, coaches the child to breathe with a vibration pattern, and alerts the parent only if that doesn't help.
Built for asthmatic children and elderly people. Hackathon tracks: **Biomedical · Audio · IoT**.

> Early-warning prototype, **not a medical device**. SpO₂ uses a generic calibration. Always follow the asthma action plan.

## How it works

| Part | What it does |
|---|---|
| **Wristband** (ESP32-S3 + MAX30102 + MPU6050 + coin motor) | Pulse, SpO₂ and motion at 25 Hz over USB serial; plays vibration patterns |
| **Phone / earphone mic** (browser page) | Detects wheeze, coughs, heavy breathing and talking with an in-browser FFT; sends results only, no raw audio |
| **Fusion engine** (`dashboard/server.py`) | Compares everything with the child's own baseline and runs a 4-level alert state machine |
| **Dashboard + parent phone** (`dashboard/index.html`) | Live charts and event log; alarm, vibration and an "I'm on it" button on the parent's phone |

### Alert levels

| Level | Trigger | Band | Parent |
|---|---|---|---|
| 0 Normal | readings normal, or high only while playing | off | green |
| 1 Watch | wheeze (4 s), coughing fit (4 in 30 s), heavy breathing at rest (6 s), HR 25+ above resting (10 s), SpO₂ 4+ below baseline (10 s) | breathing guide | shown |
| 2 Alert | no improvement after the guide (90 s, 30 s with `--demo`), or SpO₂ 7+ below baseline for 15 s | guide continues | **alarm** |
| 3 Emergency | fall + 10 s no movement (possible faint), or SpO₂ 10+ below baseline for 20 s | alarm buzz | **urgent alarm** until acknowledged |

## Algorithms

- **Heart rate:** DC removal, inverted IR peak detection, adaptive refractory period `max(300 ms, 0.6 × median IBI)`, beats more than 30 % off the median rejected, BPM from the **median of the last 8 beat intervals**.
- **SpO₂:** ratio of ratios `R = (AC_red/DC_red)/(AC_ir/DC_ir)`, `SpO₂ ≈ 110 − 25R`, smoothed. Alerts use the **drop from the child's baseline**; readings whose 10 s spread exceeds 6 points are treated as artefacts.
- **Fall / faint:** free-fall (< 0.45 g for 60 ms) then impact (> 2.5 g within 1 s), or a hard impact > 3.5 g, then 10 s stillness check.
- **Activity gate:** EMA of `| |a| − 1 g |` > 0.15 g = playing; high HR and heavy breathing ignored during play and for 60 s after.
- **Audio** (2048-point FFT, 20 frames/s, after 3 s noise + 10 s breathing calibration):
  - *Wheeze:* narrow peak 100–1600 Hz, 11 dB above its neighbourhood, stable for 350 ms–4 s, with airflow.
  - *Cough:* +10 dB onset within 3 frames, loud core 50–700 ms, spectral flatness > 0.12 (noise-like).
  - *Heavy breathing:* loudness 6 dB above the child's baseline for 3 s.
  - *Voice gate:* 3+ harmonic peaks below 3 kHz = talking, so wheeze/heavy/cough detection pauses.
- **Haptic breathing guide:** 4 s rising buzz (breathe in), two 60 ms taps (breathe out), 6 breaths per minute.

## Schematic

![AsthmaGuard schematic](docs/schematic.svg)

## Hardware

| Signal | Pin / address |
|---|---|
| I²C SDA / SCL | GPIO 8 / 9 (400 kHz) |
| MAX30102 | 0x57, 3V3 |
| MPU6050 | 0x68 (AD0 low), 3V3 |
| Motor | GPIO 5 → 1 kΩ → PN2222A (low side), 1N4148 flyback, own LD1117 3.3 V rail, common GND |

## Run it

1. Arduino IDE: open `firmware/asthma_guard/asthma_guard.ino`, board **ESP32S3 Dev Module**, **USB CDC On Boot: Disabled** (board on its UART/COM USB port), upload. Close the Serial Monitor.
2. Windows: double-click `dashboard/start_dashboard.bat` (installs `pyserial` and `cryptography`, finds the band, opens http://localhost:8000).
   No hardware? Use `dashboard/start_simulation.bat`.
3. Laptop and phones on the same Wi-Fi. The console prints two links:
   - `https://<laptop-ip>:8443/?view=mic` on the phone with earphones (accept the certificate warning, start mic, 3 s quiet, 10 s normal breathing)
   - `https://<laptop-ip>:8443/?view=parent` on the parent's phone (tap "enable alert sound")
4. Sit still with the sensor snug and press **Calibrate resting HR** (25 s).

### Demo scenarios
The monitor page has scenario buttons: Resting, Playing football, Asthma attack, Severe attack, Recovers, Faints.
With the real band connected they switch to scripted readings while the **real band still vibrates**; "Back to live band" returns to sensor data.

Optional Telegram alerts: set `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID` before starting.

## Repository layout

```
firmware/asthma_guard/   main ESP32-S3 firmware
firmware/tests/          MPU6050, MAX30102 and motor test sketches
dashboard/               fusion engine, web dashboard, launchers
tools/                   laptop breath recording / analysis scripts
cad/                     parametric band enclosure (CadQuery)
docs/                    schematic, pitch deck and engineering review deck
```

## Limitations and next steps

- SpO₂ calibration is generic → calibrate against a medical oximeter.
- Audio detectors tested on synthetic clips → validate on recorded patient sounds (e.g. ICBHI dataset).
- Mic is on a phone and the engine runs on a laptop → I²S mic and the alert logic on the band, Bluetooth phone app.
- In-app alerts only → SMS / call fallback.
