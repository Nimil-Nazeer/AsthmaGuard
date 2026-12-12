/*
  asthma_guard.ino - wearable asthma early-warning band (ESP32-S3)

    MAX30102 (HW-605) -> heart rate, beat-to-beat intervals (HRV), approx. SpO2
    MPU6050 (GY-521)  -> activity level (playing vs resting), breathing movement,
                         fall + no-movement detection (possible faint)
    vibration motor   -> breathing guide / alert / alarm patterns

  The dashboard (server.py) decides the alert level and sends motor commands.
  NOTE: SpO2 from a bare MAX30102 is an uncalibrated estimate. Early-warning aid, not a medical device.

  Wiring:
    MAX30102 + MPU6050: VIN/VCC -> 3V3, GND -> GND, SDA -> GPIO 8, SCL -> GPIO 9 (MPU AD0 open)
    Motor driver input -> GPIO 5 (driver on its own 3.3 V regulator, all GNDs joined)

  Arduino IDE: Board "ESP32S3 Dev Module", Tools -> USB CDC On Boot: Disabled (board on its UART/COM USB port), 115200 baud.
  Close the Serial Monitor before starting server.py (only one program can use the port).

  Output lines:
    D,<ms>,<ir>,<bpm>,<finger>,<spo2>,<breath_mg>,<motion_dps>,<activity_g>,<motor_mode>   (25 per second)
    B,<ms>,<ibi_ms>          every heartbeat
    F,<ms>,<peak_g>          fall detected (free-fall + impact, or hard impact)
    X,<ms>                   no movement for 10 s after a fall -> possible faint
    M,<ms>                   moved again after a fall -> OK
    #...                     info
  Commands (Serial Monitor + Enter, or from server.py):
    0 = motor off   1 = breathing guide   2 = alert pattern   3 = emergency alarm
    t = 3 taps      v = one buzz          f = simulate a fall (test)   h = human-readable output
*/

#include <Wire.h>

const int SDA_PIN = 8, SCL_PIN = 9, MOTOR_PIN = 5;
const uint8_t MAX_ADDR = 0x57;
uint8_t MPU_ADDR = 0x68;

// ------------------------------------------------------------------ I2C helpers
bool writeReg(uint8_t dev, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(dev);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}
bool readRegs(uint8_t dev, uint8_t reg, uint8_t *buf, uint8_t len) {
  Wire.beginTransmission(dev);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(dev, len) != len) return false;
  for (uint8_t i = 0; i < len; i++) buf[i] = Wire.read();
  return true;
}
uint8_t readReg(uint8_t dev, uint8_t reg) {
  uint8_t v = 0;
  readRegs(dev, reg, &v, 1);
  return v;
}
bool present(uint8_t dev) {
  Wire.beginTransmission(dev);
  return Wire.endTransmission() == 0;
}

// ------------------------------------------------------------------ MAX30102
const uint8_t LED_CURRENT = 0x24;          // ~7 mA; raise to 0x3F if IR stays low on skin
const uint32_t FINGER_IR = 50000;
bool maxOk = false;

bool maxInit() {
  if (!present(MAX_ADDR) || readReg(MAX_ADDR, 0xFF) != 0x15) return false;
  writeReg(MAX_ADDR, 0x09, 0x40);          // reset
  delay(100);
  readReg(MAX_ADDR, 0x00); readReg(MAX_ADDR, 0x01);
  writeReg(MAX_ADDR, 0x04, 0); writeReg(MAX_ADDR, 0x05, 0); writeReg(MAX_ADDR, 0x06, 0);
  writeReg(MAX_ADDR, 0x08, 0x50);          // average 4, FIFO rollover
  writeReg(MAX_ADDR, 0x0A, 0x2F);          // 4096 nA, 400 sps, 411 us -> 100 Hz
  writeReg(MAX_ADDR, 0x0C, LED_CURRENT);   // red
  writeReg(MAX_ADDR, 0x0D, LED_CURRENT);   // IR
  writeReg(MAX_ADDR, 0x09, 0x03);          // SpO2 mode (red + IR)
  return true;
}

// heart rate (tuned on simulated PPG: 60-120 BPM within ~1 BPM)
float dc = 0, ac = 0, acPrev = 0, peakLevel = 0;
bool rising = false;
uint32_t lastBeatMs = 0;
float ibis[8] = {0};
int ibiCount = 0, rejects = 0;
float bpm = 0;
uint32_t lastIr = 0;
bool finger = false;

// SpO2 (ratio of ratios, uncalibrated textbook formula)
float dcR = 0, dcI = 0, acR2 = 0, acI2 = 0, spo2 = 0;
uint32_t lastSpo2Ms = 0;

float medianIbi() {                         // median of the last (up to) 8 beat intervals
  int n = min(ibiCount, 8);
  if (n == 0) return 0;
  float v[8];
  for (int i = 0; i < n; i++) v[i] = ibis[i];
  for (int i = 1; i < n; i++) {                // insertion sort, n <= 8
    float x = v[i]; int j = i - 1;
    while (j >= 0 && v[j] > x) { v[j + 1] = v[j]; j--; }
    v[j + 1] = x;
  }
  return (n % 2) ? v[n / 2] : 0.5f * (v[n / 2 - 1] + v[n / 2]);
}

void processPpg(uint32_t red, uint32_t ir, uint32_t tMs) {
  lastIr = ir;
  finger = ir > FINGER_IR;

  // --- SpO2 ---
  if (dcR == 0) { dcR = red; dcI = ir; }
  dcR += 0.02f * (red - dcR);
  dcI += 0.02f * (ir - dcI);
  float dr = red - dcR, di = ir - dcI;
  acR2 += 0.02f * (dr * dr - acR2);
  acI2 += 0.02f * (di * di - acI2);
  if (tMs - lastSpo2Ms > 1000) {
    lastSpo2Ms = tMs;
    if (finger && acI2 > 1 && dcR > 1 && dcI > 1) {
      float R = (sqrtf(acR2) / dcR) / (sqrtf(acI2) / dcI);
      float s = constrain(110.0f - 25.0f * R, 70.0f, 100.0f);
      spo2 = (spo2 < 1) ? s : spo2 + 0.3f * (s - spo2);
    } else {
      spo2 = 0;
    }
  }

  // --- heart rate ---
  if (dc == 0) dc = ir;
  dc += 0.06f * (ir - dc);
  float x = -(ir - dc);
  ac += 0.12f * (x - ac);
  peakLevel = max(peakLevel * 0.995f, fabsf(ac));
  if (!finger) { ibiCount = 0; bpm = 0; lastBeatMs = 0; rejects = 0; }

  float medIbi = medianIbi();
  float refractory = max(300.0f, 0.6f * medIbi);

  if (finger && ac < acPrev && rising && acPrev > 0.3f * peakLevel && tMs - lastBeatMs > refractory) {
    if (lastBeatMs) {
      float ibi = tMs - lastBeatMs;
      // reject missed / double beats: once 4 beats are known, a beat must be within 30% of the median.
      // 4 rejections in a row = the rhythm really changed, start over.
      bool plausible = ibi > 300 && ibi < 1500;          // 40-200 BPM (kids run fast)
      if (plausible && ibiCount >= 4 && fabsf(ibi - medIbi) > 0.30f * medIbi) {
        plausible = false;
        if (++rejects >= 4) { ibiCount = 0; rejects = 0; }
      }
      if (plausible) {
        rejects = 0;
        ibis[ibiCount % 8] = ibi;
        ibiCount++;
        bpm = 60000.0f / medianIbi();
        Serial.printf("B,%lu,%.0f\n", (unsigned long)tMs, ibi);
      }
    }
    lastBeatMs = tMs;
  }
  rising = ac > acPrev;
  acPrev = ac;
}

void maxPoll() {
  if (!maxOk) return;
  uint8_t wr = readReg(MAX_ADDR, 0x04), rd = readReg(MAX_ADDR, 0x06);
  int n = (wr - rd) & 0x1F;
  while (n > 0) {
    int chunk = min(n, 20);
    uint8_t buf[120];
    if (!readRegs(MAX_ADDR, 0x07, buf, chunk * 6)) return;
    uint32_t now = millis();
    for (int i = 0; i < chunk; i++) {
      uint8_t *p = buf + i * 6;
      uint32_t red = (((uint32_t)p[0] << 16) | ((uint32_t)p[1] << 8) | p[2]) & 0x3FFFF;
      uint32_t ir  = (((uint32_t)p[3] << 16) | ((uint32_t)p[4] << 8) | p[5]) & 0x3FFFF;
      processPpg(red, ir, now - (chunk - 1 - i) * 10);
    }
    n -= chunk;
  }
}

// ------------------------------------------------------------------ MPU6050
bool mpuOk = false;
float gyroBias[3] = {0, 0, 0};
float breathBase = 0, breathSmooth = 0, breathMg = 0, motionDps = 0;
float accX = 0, accY = 0, accZ = 0, accMag = 1, activityG = 0;

// fall / faint detection
const float FREEFALL_G = 0.45f;   // below this = falling
const float IMPACT_G = 2.5f;      // impact after a free-fall
const float HARD_IMPACT_G = 3.5f; // impact alone (fast falls can skip the free-fall at 50 Hz)
const uint32_t STILL_CHECK_MS = 10000;
int ffCount = 0;
uint32_t ffTime = 0, fallTime = 0;
bool fallWatch = false;

bool mpuRead(float a[3], float g[3]) {
  uint8_t b[14];
  if (!readRegs(MPU_ADDR, 0x3B, b, 14)) return false;
  for (int i = 0; i < 3; i++) a[i] = (int16_t)((b[2 * i] << 8) | b[2 * i + 1]) / 8192.0f;   // +-4 g
  for (int i = 0; i < 3; i++) g[i] = (int16_t)((b[8 + 2 * i] << 8) | b[9 + 2 * i]) / 65.5f;  // +-500 dps
  return true;
}

bool mpuInit() {
  if (!present(0x68)) {
    if (present(0x69)) MPU_ADDR = 0x69; else return false;
  }
  writeReg(MPU_ADDR, 0x6B, 0x01); delay(100);
  writeReg(MPU_ADDR, 0x19, 19);            // 50 Hz
  writeReg(MPU_ADDR, 0x1A, 0x03);          // ~44 Hz low-pass (keeps impact spikes)
  writeReg(MPU_ADDR, 0x1B, 0x08);          // +-500 dps
  writeReg(MPU_ADDR, 0x1C, 0x08);          // +-4 g (falls exceed 2 g)
  Serial.println("#Keep the band still for 2 s (gyro calibration)...");
  float sum[3] = {0, 0, 0}; int n = 0;
  for (int i = 0; i < 100; i++) {
    float a[3], g[3];
    if (mpuRead(a, g)) { for (int k = 0; k < 3; k++) sum[k] += g[k]; n++; }
    delay(20);
  }
  if (n) for (int k = 0; k < 3; k++) gyroBias[k] = sum[k] / n;
  return true;
}

void reportFall(uint32_t now, float peak) {
  fallTime = now;
  fallWatch = true;
  Serial.printf("F,%lu,%.2f\n", (unsigned long)now, peak);
}

void mpuPoll(uint32_t now) {
  if (!mpuOk) return;
  float a[3], g[3];
  if (!mpuRead(a, g)) return;
  accX = a[0]; accY = a[1]; accZ = a[2];
  accMag = sqrtf(a[0] * a[0] + a[1] * a[1] + a[2] * a[2]);
  motionDps = fabsf(g[0] - gyroBias[0]) + fabsf(g[1] - gyroBias[1]) + fabsf(g[2] - gyroBias[2]);
  activityG += 0.05f * (fabsf(accMag - 1.0f) - activityG);    // ~0.4 s average of movement

  breathBase += 0.01f * (a[2] - breathBase);
  breathSmooth += 0.15f * ((a[2] - breathBase) - breathSmooth);
  breathMg = breathSmooth * 1000.0f;

  // free-fall -> impact -> stillness
  if (accMag < FREEFALL_G) { if (++ffCount >= 3) ffTime = now; } else ffCount = 0;
  if (!fallWatch) {
    if ((accMag > IMPACT_G && ffTime && now - ffTime < 1000) || accMag > HARD_IMPACT_G) {
      reportFall(now, accMag);
      ffTime = 0;
    }
  } else if (now - fallTime > 1500) {                          // let the bounce settle
    bool moving = motionDps > 60 || fabsf(accMag - 1.0f) > 0.35f;
    if (moving) {
      fallWatch = false;
      Serial.printf("M,%lu\n", (unsigned long)now);
    } else if (now - fallTime > STILL_CHECK_MS) {
      fallWatch = false;
      Serial.printf("X,%lu\n", (unsigned long)now);
    }
  }
}

// ------------------------------------------------------------------ motor patterns (non-blocking)
int motorMode = 0;                 // 0 off, 1 guide, 2 alert, 3 alarm
uint32_t modeStart = 0, buzzUntil = 0, tapNext = 0;
int tapsLeft = 0;

void motorPercent(int p) {
  p = constrain(p, 0, 100);
  analogWrite(MOTOR_PIN, map(p, 0, 100, 0, 255));
}

void motorUpdate(uint32_t now) {
  int duty = 0;
  uint32_t t = now - modeStart;
  if (motorMode == 1) {                                  // breathing guide, 6 breaths/min
    uint32_t c = t % 10000;
    if (c < 4000) duty = 35 + (int)(40 * c / 4000);      // breathe IN: rising buzz
    else if ((c >= 4000 && c < 4060) || (c >= 4180 && c < 4240)) duty = 100;   // breathe OUT: 2 taps
  } else if (motorMode == 2) {                           // alert: 3 strong pulses, pause
    uint32_t c = t % 3500;
    if (c < 1050 && (c % 350) < 200) duty = 100;
  } else if (motorMode == 3) {                           // emergency alarm
    if ((t % 600) < 400) duty = 100;
  }
  if (tapsLeft > 0 && now >= tapNext) { buzzUntil = now + 80; tapNext = now + 200; tapsLeft--; }
  if (now < buzzUntil) duty = 100;
  motorPercent(duty);
}

// ------------------------------------------------------------------ main
bool human = false;

void setup() {
  pinMode(MOTOR_PIN, OUTPUT);
  digitalWrite(MOTOR_PIN, LOW);
  Serial.begin(115200);
  delay(1500);
  Serial.println("#asthma_guard starting");
  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(400000);
  maxOk = maxInit();
  Serial.println(maxOk ? "#MAX30102 OK" : "#MAX30102 NOT FOUND (check wiring / HW-605 3.3V jumper)");
  mpuOk = mpuInit();
  Serial.println(mpuOk ? "#MPU6050 OK" : "#MPU6050 NOT FOUND (check wiring)");
  buzzUntil = millis() + 200;
  Serial.println("#READY  commands: 0 1 2 3 t v f h");
}

void loop() {
  uint32_t now = millis();
  while (Serial.available()) {
    char c = Serial.read();
    if (c >= '0' && c <= '3') {
      int m = c - '0';
      if (m != motorMode) { motorMode = m; modeStart = now; }
      Serial.printf("#motor mode %d\n", motorMode);
    }
    else if (c == 't') { tapsLeft = 3; tapNext = now; }
    else if (c == 'v') { buzzUntil = now + 300; }
    else if (c == 'f') { reportFall(now, 0); }            // test the faint check without dropping it
    else if (c == 'h') { human = !human; }
  }

  maxPoll();
  static uint32_t lastMpu = 0;
  if (now - lastMpu >= 20) { lastMpu = now; mpuPoll(now); }
  motorUpdate(now);

  static uint32_t lastOut = 0;
  if (now - lastOut >= 40) {
    lastOut = now;
    if (human) {
      static int k = 0;
      if (++k % 12 == 0)
        Serial.printf("#HR %5.1f  SpO2 %4.1f  finger %s | acc %+5.2f %+5.2f %+5.2f g  activity %.2f g %s | "
                      "breath %+5.1f mg | motor %d%s\n",
                      bpm, spo2, finger ? "on " : "off", accX, accY, accZ, activityG,
                      activityG > 0.15f ? "ACTIVE" : "rest  ", breathMg, motorMode,
                      fallWatch ? " | FALL CHECK" : "");
    } else {
      Serial.printf("D,%lu,%lu,%.1f,%d,%.1f,%.2f,%.1f,%.3f,%d\n", (unsigned long)now, (unsigned long)lastIr,
                    bpm, finger ? 1 : 0, spo2, breathMg, motionDps, activityG, motorMode);
    }
  }
  delay(2);
}
