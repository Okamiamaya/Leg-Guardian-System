// =============================================================================
//  MyoWare 2.0 單獨測試程式 — Arduino UNO R4 WiFi（不需 Wi-Fi、不需 MPU-6050）
//
//  接線（與主程式相同）：MyoWare #1 RAW→A0、#2 RAW→A1、＋→5V、－→GND
//  Arduino IDE：開發板 Arduino UNO R4 WiFi
//
//  每通道 1 kHz 取樣，每 200 ms 輸出一行：
//    CH1 mean=中線(mV) rms=交流有效值(mV) min/max  |  CH2 ...
//  判讀：RAW 中線應約 2500 mV（5V 的一半）；放鬆時 rms 小、用力時 rms 明顯變大。
//  送出 'p' 切換成 Serial Plotter 格式（只輸出兩個通道的原始值）。
// =============================================================================
#include <Arduino.h>

static const uint8_t PINS[2] = {A0, A1};
static const uint32_t FS_HZ = 1000;
static const uint32_t REPORT_SAMPLES = 200;
static const int ADC_BITS = 14;
static const float MV_PER_COUNT = 5000.0f / (1 << ADC_BITS);   // 參考電壓 = 板子 5V

static bool plotMode = false;

struct Stats {
  double sum = 0, sumSq = 0;
  int minV = 99999, maxV = -1;
  uint32_t n = 0;
  void add(int mv) {
    sum += mv; sumSq += (double)mv * mv; n++;
    if (mv < minV) minV = mv;
    if (mv > maxV) maxV = mv;
  }
};

void setup() {
  Serial.begin(115200);
  analogReadResolution(ADC_BITS);
  delay(1500);
  Serial.println("\n[MyoWareTest] start  (send 'p' to toggle plotter mode)");
}

void loop() {
  static Stats st[2];
  static uint32_t next = micros();

  while (Serial.available()) {
    if (Serial.read() == 'p') plotMode = !plotMode;
  }

  if ((int32_t)(micros() - next) < 0) return;
  next += 1000000 / FS_HZ;

  int mv[2];
  for (int c = 0; c < 2; c++) { mv[c] = (int)(analogRead(PINS[c]) * MV_PER_COUNT); st[c].add(mv[c]); }

  if (plotMode) {
    static uint8_t dec = 0;
    if (++dec >= 4) {   // 250 Hz 給 Plotter
      dec = 0;
      Serial.print("CH1:"); Serial.print(mv[0]); Serial.print(",CH2:"); Serial.println(mv[1]);
    }
    st[0] = Stats(); st[1] = Stats();
    return;
  }

  if (st[0].n >= REPORT_SAMPLES) {
    Serial.print("[emg]");
    for (int c = 0; c < 2; c++) {
      const double mean = st[c].sum / st[c].n;
      const double var = st[c].sumSq / st[c].n - mean * mean;
      Serial.print(" CH"); Serial.print(c + 1);
      Serial.print(" mean="); Serial.print(mean, 0);
      Serial.print(" rms="); Serial.print(var > 0 ? sqrt(var) : 0.0, 1);
      Serial.print(" min="); Serial.print(st[c].minV);
      Serial.print(" max="); Serial.print(st[c].maxV);
      if (c == 0) Serial.print(" |");
      st[c] = Stats();
    }
    Serial.println();
    next = micros();   // 印字花的時間不補取樣，避免連續追趕
  }
}
