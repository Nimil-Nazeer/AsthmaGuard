"""
server.py - AsthmaGuard dashboard: reads the band, runs the alert levels, serves the web app.

    pip install pyserial cryptography
    python server.py --list-ports                 # find the band (e.g. COM5)
    python server.py --port COM5                  # real band
    python server.py --simulate                   # no hardware: simulated child (for testing / backup demo)
    python server.py --port COM5 --demo           # short timers for a live demo (escalates in 30 s)

Open:
    Monitor (laptop):      http://localhost:8000
    Phone mic (earphones): https://<laptop-ip>:8443/?view=mic     (accept the certificate warning once)
    Parent phone:          https://<laptop-ip>:8443/?view=parent
The laptop and phones must be on the same Wi-Fi / hotspot.

Optional Telegram alerts to a parent: set environment variables TELEGRAM_TOKEN and TELEGRAM_CHAT_ID.

Early-warning aid only, NOT a medical device. Always follow the child's asthma action plan.
"""
import argparse
import json
import math
import os
import random
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent

# ============================ SETTINGS ============================
PATIENT = {"name": "Aarav", "age": 9}
HR_UP_BPM = 25            # heart rate this far above the resting baseline (at rest, for 10 s) = symptom
SPO2_DROP_WATCH = 4       # SpO2 this many points below the child's baseline (10 s) = symptom
SPO2_DROP_ALERT = 7       # ... held 15 s = straight to parent alert
SPO2_DROP_EMERGENCY = 10  # ... held 20 s = emergency
SPO2_MAX_SPREAD = 6       # 10 s of SpO2 readings spread wider than this = sensor artefact, ignored
COUGH_FIT = 4             # coughs within 30 s that count as a coughing fit
SYMPTOM_HOLD_S = 6        # a symptom must last this long before it counts (wheeze 4 s, HR/SpO2 10 s)
CALIBRATE_S = 25          # resting calibration length
ACTIVE_G = 0.15           # band activity above this = playing / moving
RECOVERY_S = 60           # after activity stops, ignore high HR / heavy breathing this long
ESCALATE_AFTER_S = 90     # level 1 without improvement this long -> level 2 (parent alert)
CLEAR_AFTER_S = 30        # no symptoms this long -> back to normal
AUDIO_FRESH_S = 4         # phone mic report older than this is ignored
# ==================================================================

LEVELS = {
    0: ("Normal", "All readings look normal."),
    1: ("Watch", "Early signs. Breathing guide running on the band. Use the inhaler if the asthma plan says so."),
    2: ("Alert", "Symptoms are not improving. Parent alerted. Check on the child and follow the asthma action plan."),
    3: ("EMERGENCY", "Possible faint or very low oxygen. Go to the child now. Call emergency services if needed."),
}


# ------------------------------------------------------------------ band (serial)
class Band:
    def __init__(self, port, baud=115200):
        import serial
        self.ser = serial.Serial(port, baud, timeout=0.2)
        time.sleep(0.3)
        self._init_state()
        threading.Thread(target=self._reader, daemon=True).start()

    def _init_state(self):
        self.lock = threading.Lock()
        self.d = None                     # latest D record dict
        self.hist = deque(maxlen=25 * 90)  # (t, hr, spo2, breath, activity)
        self.ibis = deque(maxlen=200)
        self.events = deque(maxlen=50)    # ('F'|'X'|'M', t, value)
        self.info = deque(maxlen=20)
        self.last_rx = 0.0

    def _reader(self):
        while True:
            try:
                raw = self.ser.readline()
            except Exception as e:
                self.info.append(f"serial error: {e}")
                time.sleep(1)
                continue
            if raw:
                self.parse(raw.decode(errors="ignore").strip())

    def parse(self, line):
        now = time.time()
        p = line.split(",")
        try:
            if p[0] == "D" and len(p) >= 10:
                d = dict(t=now, ir=int(p[2]), hr=float(p[3]), finger=p[4] == "1", spo2=float(p[5]),
                         breath=float(p[6]), motion=float(p[7]), activity=float(p[8]), motor=int(p[9]))
                with self.lock:
                    self.d = d
                    self.hist.append((now, d["hr"] if d["finger"] and d["hr"] > 0 else None,
                                      d["spo2"] if d["finger"] and d["spo2"] > 0 else None,
                                      d["breath"], d["activity"]))
                self.last_rx = now
            elif p[0] == "B":
                with self.lock:
                    self.ibis.append((now, float(p[2])))
            elif p[0] in ("F", "X", "M"):
                self.events.append((p[0], now, p[2] if len(p) > 2 else ""))
            elif line.startswith("#"):
                self.info.append(line[1:])
        except (ValueError, IndexError):
            pass

    def send(self, c):
        try:
            self.ser.write((c + "\n").encode())
        except Exception as e:
            self.info.append(f"send failed: {e}")

    @property
    def connected(self):
        return time.time() - self.last_rx < 2.5

    def rmssd(self, seconds=60):
        cut = time.time() - seconds
        with self.lock:
            x = [i for t, i in self.ibis if t >= cut and 300 < i < 1500]
        if len(x) < 6:
            return None
        med = sorted(x)[len(x) // 2]
        x = [i for i in x if abs(i - med) < 0.25 * med]
        if len(x) < 6:
            return None
        d = [x[k + 1] - x[k] for k in range(len(x) - 1)]
        return math.sqrt(sum(v * v for v in d) / len(d))


def signal_ok(band, seconds=10, max_sd=12.0):
    """pulse reading is trustworthy only if the heart rate has been steady and plausible for a while.
    A loose / badly placed sensor gives jumpy numbers -> no SpO2 / HR alarms from it."""
    now = time.time()
    with band.lock:
        hrs = [h[1] for h in band.hist if now - h[0] < seconds]
    vals = [v for v in hrs if v]
    if len(hrs) < 25 * seconds * 0.6 or len(vals) < 0.9 * len(hrs):
        return False
    m = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / len(vals))
    return 40 <= m <= 200 and sd <= max_sd


class SimBand(Band):
    """Scripted demo child: rest, play, attack, severe, recover, fall.
    Runs alone (--simulate) or on top of the real band (demo buttons). On the real band the
    motor commands are still sent to it, so the band really vibrates during the demo.
    During attack / severe / recover it also plays the phone-mic part (wheeze, heavy breathing,
    coughs) so the whole alert chain can be shown without anyone faking an asthma attack."""
    REST_HR, REST_SPO2 = 88.0, 97.0

    def __init__(self, real=None, rest_hr=None, rest_spo2=None):
        self._init_state()
        self.real = real
        self.rest_hr = float(rest_hr or self.REST_HR)
        self.rest_spo2 = float(rest_spo2 or self.REST_SPO2)
        self.scenario, self.scenario_t = "rest", time.time()
        self.motor = 0
        self.hr, self.spo2 = self.rest_hr, self.rest_spo2
        self.start_hr, self.start_spo2 = self.hr, self.spo2
        self.pending_fall = None
        self.audio = None          # simulated phone-mic report (None = use the real phone)
        self.new_coughs = 0
        self.next_cough = 0.0
        now = time.time()
        for i in range(25 * 20):   # 20 s of steady resting history, so readings show at once
            self.hist.append((now - 20 + i / 25, self.rest_hr + random.gauss(0, 1),
                              self.rest_spo2 + random.gauss(0, 0.3), 0.0, 0.03))
        self.last_rx = now
        threading.Thread(target=self._run, daemon=True).start()
        self.info.append("DEMO: simulated readings" + (" (real band still vibrates)" if real else ""))

    def set_scenario(self, s):
        self.scenario, self.scenario_t = s, time.time()
        self.start_hr, self.start_spo2 = self.hr, self.spo2     # scenarios continue from where we are
        self.next_cough = time.time() + 3
        if s == "fall":
            self.parse("F,0,3.1")
            self.pending_fall = time.time() + 10

    def send(self, c):
        if c in "0123":
            self.motor = int(c)
        if self.real:
            self.real.send(c)

    def _targets(self, s, el):
        """(hr, spo2, activity, breath amplitude, breath rate) for the scenario at el seconds"""
        hr0, sp0 = self.rest_hr, self.rest_spo2
        if s == "play":
            return hr0 + 45, sp0, 0.6, 6, 32
        if s == "attack":            # HR climbs ~+40, oxygen falls 1 point / 5 s down to -8
            hr = hr0 + min(40, 8 + el * 1.5)
            if self.motor == 1 and el > 40:
                hr -= 5              # breathing guide helps a little, not enough
            return hr, sp0 - min(8, el / 5), 0.03, 4, 34
        if s == "severe":            # oxygen keeps falling to -14 -> emergency
            hr = min(hr0 + 55, max(self.start_hr, hr0 + 10) + el * 1.5)
            sp = max(sp0 - 14, min(self.start_spo2, sp0 - 2) - el / 2.5)
            return hr, sp, 0.03, 5, 40
        if s == "recover":           # eases back over ~25 s
            return max(hr0 + 4, self.start_hr - el * 2), min(sp0, self.start_spo2 + el / 2), 0.03, 2.5, 20
        if s == "fall":
            return hr0 - 15, sp0 - 1, (0.0 if el > 1.5 else 1.0), 0.5, 10
        return hr0, sp0, 0.03, 2, 18

    def _mic(self, s, el, now):
        if s in ("attack", "severe"):
            gap = (3.5, 6.0) if s == "attack" else (2.0, 3.5)
            if el > 3 and now >= self.next_cough:
                self.new_coughs += 1
                self.next_cough = now + random.uniform(*gap)
            wheeze = el > (8 if s == "attack" else 3)
            return {"wheeze": wheeze, "heavy": el > 2, "talking": False, "simulated": True,
                    "loudness_db": 14.0 + min(10, el / 4), "base_db": 10.0}
        if s == "recover":
            return {"wheeze": False, "heavy": False, "talking": False, "simulated": True,
                    "loudness_db": 10.5, "base_db": 10.0}
        return None

    def _run(self):
        t0 = time.time()
        next_beat = time.time()
        while True:
            now = time.time()
            t = now - t0
            s, el = self.scenario, now - self.scenario_t
            target_hr, target_spo2, act, br_amp, br_rate = self._targets(s, el)
            self.audio = self._mic(s, el, now)
            self.hr += 0.015 * (target_hr - self.hr)          # ~3 s lag: real HR / SpO2 change gradually
            self.spo2 += 0.015 * (target_spo2 - self.spo2)
            breath = br_amp * math.sin(2 * math.pi * br_rate / 60 * t) + random.gauss(0, 0.2)
            self.parse(f"D,{int(t*1000)},120000,{self.hr + random.gauss(0, 1):.1f},1,"
                       f"{self.spo2 + random.gauss(0, 0.3):.1f},{breath:.2f},{act * 200:.1f},{act + random.random() * 0.02:.3f},{self.motor}")
            if now >= next_beat:
                ibi = 60000 / self.hr + random.gauss(0, 35 if s in ("rest", "recover") else 8)
                self.parse(f"B,{int(t*1000)},{ibi:.0f}")
                next_beat = now + ibi / 1000
            if self.pending_fall and now >= self.pending_fall:
                self.parse("X,0")
                self.pending_fall = None
            time.sleep(0.04)


# ------------------------------------------------------------------ alert engine
def _median(v):
    v = sorted(v)
    return v[len(v) // 2] if v else None


class Engine:
    """Turns noisy band + phone-mic readings into alert levels.

    False-alarm protection:
      * pulse readings count only with a steady signal (signal_ok)
      * heart rate = median of the last 8 s; SpO2 = median of the last 10 s
      * SpO2 is an uncalibrated estimate, so it is judged as a DROP from this child's own
        calibrated baseline, and readings that jump faster than real oxygen can change are
        treated as sensor artefacts (pressure / movement) and ignored
      * every symptom must be present for SYMPTOM_HOLD_S before it counts
    """
    def __init__(self, band, demo=False):
        self.band = band
        self.live_band = None if isinstance(band, SimBand) else band
        self.esc_after = 30 if demo else ESCALATE_AFTER_S
        self.lock = threading.Lock()
        self.level = 0
        self.level_since = time.time()
        self.clear_since = None
        self.last_active = 0.0
        self.fall = None                 # None | 'checking' | 'faint'
        self.acked = True
        self.base_hr = None
        self.base_spo2 = None
        self.calibrating_until = None
        self.calib_hr, self.calib_spo2 = [], []
        self.audio = {}
        self.audio_t = 0.0
        self.coughs = deque(maxlen=50)
        self.log = deque(maxlen=60)
        self.hr_at_watch = None
        self.seen = {}                   # symptom key -> [first_seen, last_seen, text]
        self.symptoms = []
        self.pending = []
        self.signal = False
        self.hr_now = None
        self.spo2_now = None
        self.spo2_note = ""
        self.spo2_drop_since = {}        # threshold -> since
        self.add_log(0, "Monitoring started")
        threading.Thread(target=self._loop, daemon=True).start()

    def add_log(self, lvl, msg):
        self.log.appendleft({"t": time.strftime("%H:%M:%S"), "level": lvl, "msg": msg})

    def calibrate(self):
        self.calibrating_until = time.time() + CALIBRATE_S
        self.calib_hr, self.calib_spo2 = [], []
        self.add_log(0, f"Calibrating resting heart rate and oxygen baseline ({CALIBRATE_S} s) - sit calmly, sensor snug")

    def ack(self):
        self.acked = True
        self.add_log(self.level, "Parent acknowledged the alert")
        if self.fall == "faint":
            self.fall = None

    def set_scenario(self, s):
        """demo buttons. Pure simulation: change the scenario. Real band connected: scripted
        readings replace the live ones until 'live' is pressed (the motor still runs on the band)."""
        live = self.live_band
        if s == "live":
            if live and self.band is not live:
                self._reset_demo(live, "Demo ended - back to live band readings")
            return
        if live and not isinstance(self.band, SimBand):
            sim = SimBand(real=live, rest_hr=self.base_hr or self.hr_now, rest_spo2=self.base_spo2 or self.spo2_now)
            self._reset_demo(sim, f"Demo started (simulated readings, resting {sim.rest_hr:.0f} bpm / {sim.rest_spo2:.0f}%)")
        if self.base_hr is None:
            self.base_hr, self.base_spo2 = self.band.rest_hr, self.band.rest_spo2
        self.band.set_scenario(s)
        self.add_log(self.level, f"[demo] scenario: {s}")

    def _reset_demo(self, band, msg):
        with self.lock:
            if self.level:
                self._set_level(0, "demo switch")
            self.band = band
            self.seen, self.spo2_drop_since, self.fall = {}, {}, None
            self.coughs.clear()
            self.audio, self.audio_t = {}, 0.0
            self.acked, self.clear_since, self.last_active = True, None, 0.0
            if isinstance(band, SimBand):
                self.base_hr, self.base_spo2 = band.rest_hr, band.rest_spo2
            band.send("0")
        self.add_log(0, msg)

    def audio_report(self, data):
        if isinstance(self.band, SimBand) and self.band.audio is not None:
            return                                   # scripted demo is playing the mic part
        with self.lock:
            self.audio = data
            self.audio_t = time.time()
            for _ in range(int(data.get("new_coughs", 0))):
                self.coughs.append(time.time())

    def _set_level(self, lvl, why):
        if lvl == self.level:
            return
        old = self.level
        self.level, self.level_since = lvl, time.time()
        self.band.send({0: "0", 1: "1", 2: "1", 3: "3"}[lvl])   # level 2 keeps the guide going for the child
        if lvl >= 2:
            self.acked = False
        if lvl == 1:
            self.hr_at_watch = self.hr_now
        self.add_log(lvl, f"Level {old} -> {lvl} ({LEVELS[lvl][0]}): {why}")
        if lvl >= 2:
            notify_parent(f"AsthmaGuard {LEVELS[lvl][0].upper()} - {PATIENT['name']}: {why}. {LEVELS[lvl][1]}")

    def _loop(self):
        while True:
            try:
                self.tick()
            except Exception as e:                       # never let the engine die during a demo
                self.add_log(self.level, f"engine error: {e}")
            time.sleep(0.5)

    def _window(self, idx, seconds):
        now = time.time()
        with self.band.lock:
            return [h[idx] for h in self.band.hist if now - h[0] < seconds and h[idx] is not None]

    def _spo2(self):
        """median SpO2 over 10 s, or None if the sensor reading is not believable"""
        v = self._window(2, 10)
        if len(v) < 25 * 6:
            self.spo2_note = "waiting for a steady reading"
            return None
        v_sorted = sorted(v)
        lo, hi = v_sorted[len(v) // 10], v_sorted[-len(v) // 10 - 1]     # 10th-90th percentile range
        if hi - lo > SPO2_MAX_SPREAD:
            self.spo2_note = "sensor reading unstable (pressure / movement) - ignored"
            return None
        self.spo2_note = ""
        return _median(v)

    def _hold(self, key, present, text, now, hold=None):
        """symptom debounce: True once `present` has held for SYMPTOM_HOLD_S (gaps < 3 s allowed)"""
        hold = SYMPTOM_HOLD_S if hold is None else hold
        if present:
            if key in self.seen and now - self.seen[key][1] <= 3:
                self.seen[key][1], self.seen[key][2] = now, text
            else:
                self.seen[key] = [now, now, text]
        elif key in self.seen and now - self.seen[key][1] > 3:
            del self.seen[key]
        e = self.seen.get(key)
        return bool(e and e[1] == now and now - e[0] >= hold)

    def _held_for(self, key, cond, now):
        if cond:
            self.spo2_drop_since.setdefault(key, now)
            return now - self.spo2_drop_since[key]
        self.spo2_drop_since.pop(key, None)
        return 0

    def tick(self):
        now = time.time()
        b = self.band
        d = b.d if b.connected else None
        if isinstance(b, SimBand):
            if self.base_hr is None:                     # simulation knows its resting values
                self.base_hr, self.base_spo2 = b.rest_hr, b.rest_spo2
                self.add_log(0, f"Simulation baseline: {b.rest_hr:.0f} bpm, oxygen {b.rest_spo2:.0f}%")
            if b.audio is not None:
                with self.lock:
                    self.audio, self.audio_t = dict(b.audio), now
                    for _ in range(b.new_coughs):
                        self.coughs.append(now)
                    b.new_coughs = 0
                    self.audio["coughs_30s"] = sum(1 for t in self.coughs if now - t < 30)

        while b.events:                                  # band fall events
            kind, t, val = b.events.popleft()
            if kind == "F":
                self.fall = "checking"
                self.add_log(self.level, f"Fall detected (impact {val} g) - checking for movement for 10 s")
            elif kind == "M":
                if self.fall == "checking":
                    self.add_log(self.level, "Moved after the fall - OK")
                self.fall = None
            elif kind == "X":
                self.fall = "faint"
                self.add_log(3, "No movement after the fall - possible faint")

        good = bool(d and d["finger"]) and signal_ok(b)
        self.signal = good
        self.hr_now = _median(self._window(1, 8)) if good else None
        self.spo2_now = self._spo2() if good else None
        hr, spo2 = self.hr_now, self.spo2_now
        activity = d["activity"] if d else 0.0
        active = activity > ACTIVE_G
        if active:
            self.last_active = now
        recovering = now - self.last_active < RECOVERY_S

        if self.calibrating_until:
            if hr:
                self.calib_hr.append(hr)
            if spo2:
                self.calib_spo2.append(spo2)
            if now >= self.calibrating_until:
                self.calibrating_until = None
                if len(self.calib_hr) > 10:
                    self.base_hr = _median(self.calib_hr)
                    msg = f"Resting heart rate set to {self.base_hr:.0f} bpm"
                    if len(self.calib_spo2) > 10:
                        self.base_spo2 = _median(self.calib_spo2)
                        msg += f", oxygen baseline {self.base_spo2:.0f}% (sensor estimate; alerts use drops from this)"
                    else:
                        msg += "; oxygen baseline not set (reading unstable) - oxygen alerts off until recalibrated"
                    self.add_log(0, msg)
                else:
                    self.add_log(0, "Calibration failed: no steady pulse (sensor snug on skin, keep still) - try again")
        if self.base_hr is None and not self.calibrating_until and hr and not active and len(b.hist) > 25 * 20:
            self.calibrate()                             # auto-calibrate once readings are stable

        a = self.audio if now - self.audio_t < AUDIO_FRESH_S else {}
        recent_coughs = sum(1 for t in self.coughs if now - t < 30)
        drop = (self.base_spo2 - spo2) if (spo2 and self.base_spo2) else None
        at_rest = not active and not recovering

        checks = [
            ("wheeze", bool(a.get("wheeze")), "wheezing", 4),
            ("cough", recent_coughs >= COUGH_FIT, f"coughing fit ({recent_coughs} coughs / 30 s)", 0),
            ("heavy", bool(a.get("heavy")) and at_rest, "heavy breathing at rest", None),
            ("hr", bool(hr and self.base_hr and at_rest and hr > self.base_hr + HR_UP_BPM),
             f"high heart rate at rest ({hr or 0:.0f} bpm, normal {self.base_hr or 0:.0f})", 10),
            ("spo2", bool(drop is not None and drop >= SPO2_DROP_WATCH),
             f"oxygen dropping ({spo2 or 0:.0f}%, {drop or 0:.0f} below baseline)", 10),
        ]
        sym, pending = [], []
        for key, present, text, hold in checks:
            if self._hold(key, present, text, now, hold):
                sym.append(text)
            elif present:
                pending.append(text)
        self.symptoms, self.pending = sym, pending

        alert_drop = self._held_for("alert", drop is not None and drop >= SPO2_DROP_ALERT, now)
        emerg_drop = self._held_for("emerg", drop is not None and drop >= SPO2_DROP_EMERGENCY, now)

        # ---- level logic ----
        if self.fall == "faint":
            self._set_level(3, "no movement after a fall")
        elif emerg_drop >= 20:
            self._set_level(3, f"oxygen far below baseline ({spo2:.0f}%, -{drop:.0f})")
        elif self.level == 3:
            if self.acked:                               # parent has responded and danger has passed
                self._set_level(1 if sym else 0, "parent responded, condition no longer critical")
        elif sym:
            self.clear_since = None
            if alert_drop >= 15 and self.level < 2:
                self._set_level(2, f"oxygen staying {drop:.0f} below baseline ({spo2:.0f}%)")
            elif self.level == 0:
                self._set_level(1, ", ".join(sym))
            elif self.level == 1 and now - self.level_since >= self.esc_after:
                self._set_level(2, f"no improvement after {self.esc_after} s of breathing exercise: " + ", ".join(sym))
        else:
            self.clear_since = self.clear_since or now
            if self.level in (1, 2) and now - self.clear_since >= CLEAR_AFTER_S:
                self._set_level(0, f"no symptoms for {CLEAR_AFTER_S} s - recovered")

    def state(self):
        b = self.band
        d = b.d if b.connected else None
        now = time.time()
        with b.lock:
            hist = [h for h in b.hist if now - h[0] < 90][::5]
        a = self.audio if now - self.audio_t < AUDIO_FRESH_S else {}
        ok = self.signal
        hr = self.hr_now
        return {
            "patient": PATIENT,
            "level": self.level, "level_name": LEVELS[self.level][0], "level_text": LEVELS[self.level][1],
            "level_for_s": round(now - self.level_since),
            "escalate_after": self.esc_after,
            "acked": self.acked,
            "symptoms": self.symptoms,
            "pending": self.pending,
            "band": {"connected": b.connected, "finger": bool(d and d["finger"]), "signal": ok,
                     "hr": hr, "spo2": self.spo2_now, "spo2_note": self.spo2_note,
                     "activity": d["activity"] if d else None, "motor": d["motor"] if d else None,
                     "rmssd": b.rmssd() if ok else None, "info": list(b.info)[-3:]},
            "active": bool(d and d["activity"] > ACTIVE_G),
            "recovering": now - self.last_active < RECOVERY_S,
            "base_hr": self.base_hr, "base_spo2": self.base_spo2, "calibrating": bool(self.calibrating_until),
            "hr_change": (hr - self.hr_at_watch) if (hr and self.hr_at_watch and self.level in (1, 2)) else None,
            "fall": self.fall,
            "audio": {"connected": bool(a), **a},
            "history": [{"t": round(h[0] - now, 1), "hr": h[1] if ok else None, "spo2": h[2] if ok else None,
                         "breath": h[3]} for h in hist],
            "log": list(self.log)[:25],
            "simulated": isinstance(b, SimBand),
            "demo_on_band": isinstance(b, SimBand) and self.live_band is not None,
            "can_demo": True,
            "scenario": getattr(b, "scenario", None),
            "links": LINKS,
        }


def notify_parent(text):
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    def go():
        try:
            data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=10)
        except Exception as e:
            print("Telegram failed:", e)
    threading.Thread(target=go, daemon=True).start()


# ------------------------------------------------------------------ web server
ENGINE = None
LINKS = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/state":
            self._send(200, json.dumps(ENGINE.state()))
        else:
            self._send(404, "{}")

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            body = {}
        if path == "/api/audio":
            ENGINE.audio_report(body)
        elif path == "/api/cmd":
            c = body.get("cmd", "")
            if c == "ack":
                ENGINE.ack()
            elif c == "calibrate":
                ENGINE.calibrate()
            elif c == "guide":
                ENGINE.band.send("1")
            elif c == "stop":
                ENGINE.band.send("0")
            elif c == "restart":
                self._send(200, json.dumps({"ok": True}))
                threading.Thread(target=_restart, daemon=True).start()
                return
            elif c == "test_fall":
                ENGINE.band.send("f")
            elif c.startswith("sim:"):
                ENGINE.set_scenario(c[4:])
        self._send(200, json.dumps({"ok": True}))


def _restart():
    """reload server.py after an update (used by the dashboard's Restart button)"""
    import sys
    time.sleep(0.5)
    try:
        ENGINE.band.ser.close()
    except Exception:
        pass
    os.execv(sys.executable, [sys.executable] + sys.argv)


def make_cert():
    cert, key = HERE / "cert.pem", HERE / "key.pem"
    if cert.exists() and key.exists():
        return cert, key
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    import datetime
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "asthmaguard.local")])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
         .not_valid_after(now + datetime.timedelta(days=365)).sign(k, hashes.SHA256()))
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                    serialization.NoEncryption()))
    cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return cert, key


def find_band_port():
    """ESP32-S3 native USB (Espressif VID 0x303A) first, then common USB-serial chips"""
    from serial.tools import list_ports
    ports = list(list_ports.comports())
    for p in ports:
        if p.vid == 0x303A:
            return p.device
    for p in ports:
        d = (p.description or "").lower()
        if any(k in d for k in ("usb serial", "usb jtag", "ch340", "cp210", "ch910", "esp32")):
            return p.device
    return None


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    global ENGINE, LINKS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="band serial port, e.g. COM5, or 'auto'")
    ap.add_argument("--simulate", action="store_true", help="run without hardware")
    ap.add_argument("--demo", action="store_true", help="short timers: escalate after 30 s")
    ap.add_argument("--list-ports", action="store_true")
    ap.add_argument("--http", type=int, default=8000)
    ap.add_argument("--https", type=int, default=8443)
    a = ap.parse_args()

    if a.list_ports:
        from serial.tools import list_ports
        for p in list_ports.comports():
            print(f"  {p.device:10s} {p.description}")
        return
    if not a.port and not a.simulate:
        ap.error("give --port COMx (see --list-ports) or --simulate")

    if a.port and a.port.lower() == "auto":
        a.port = find_band_port()
        if not a.port:
            print("Could not find the ESP32-S3. Plug it in (data cable) and close the Arduino Serial Monitor.")
            print("Or run with --simulate for a demo without hardware.")
            return
        print(f"Band found on {a.port}")
    band = SimBand() if a.simulate else Band(a.port)
    ENGINE = Engine(band, demo=a.demo)

    http_srv = ThreadingHTTPServer(("0.0.0.0", a.http), Handler)
    threading.Thread(target=http_srv.serve_forever, daemon=True).start()
    ip = local_ip()
    LINKS = {"mic": f"https://{ip}:{a.https}/?view=mic", "parent": f"https://{ip}:{a.https}/?view=parent"}
    print(f"\nMonitor (this laptop):  http://localhost:{a.http}")
    try:
        cert, key = make_cert()
        https_srv = ThreadingHTTPServer(("0.0.0.0", a.https), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        https_srv.socket = ctx.wrap_socket(https_srv.socket, server_side=True)
        threading.Thread(target=https_srv.serve_forever, daemon=True).start()
        print(f"Phone mic:              https://{ip}:{a.https}/?view=mic     (tap 'Advanced' -> proceed, once)")
        print(f"Parent phone:           https://{ip}:{a.https}/?view=parent")
    except Exception as e:
        print(f"(HTTPS for phones not available: {e}. pip install cryptography)")
    print("\nCtrl+C to stop.\n")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        band.send("0")
        print("stopped")


if __name__ == "__main__":
    main()
