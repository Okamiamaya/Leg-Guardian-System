// I2CScan.ino — MPU-6050 接線診斷（UNO R4 WiFi）
// 1. 檢查 SDA/SCL 空閒電位（GY-521 有上拉電阻，有供電時兩條線都應該是 HIGH）
// 2. 掃描 Wire（SDA/SCL 排針）與 Wire1（Qwiic）上的所有 I2C 位址
// 3. 若在 0x68/0x69 找到裝置，讀 WHO_AM_I
// 用完請重新燒錄 LegGuardianR4。
#include <Wire.h>

static void scan(TwoWire& w, const char* name) {
  Serial.print("["); Serial.print(name); Serial.println("] 掃描中…");
  int found = 0;
  for (uint8_t a = 1; a < 127; ++a) {
    w.beginTransmission(a);
    if (w.endTransmission() == 0) {
      Serial.print("  找到裝置 0x"); Serial.println(a, HEX);
      ++found;
      if (a == 0x68 || a == 0x69) {
        w.beginTransmission(a); w.write(0x75); w.endTransmission(false);
        if (w.requestFrom(a, (uint8_t)1) == 1) { Serial.print("  WHO_AM_I = 0x"); Serial.println(w.read(), HEX); }
      }
    }
  }
  if (!found) Serial.println("  沒有任何裝置回應");
}

void setup() {
  Serial.begin(115200);
  for (int i = 8; i > 0; --i) { Serial.print("start in "); Serial.println(i); delay(1000); }
}

void loop() {
  {
    pinMode(SDA, INPUT); pinMode(SCL, INPUT);
    delay(5);
    Serial.println();
    Serial.println("===== I2C 診斷 =====");
    Serial.print("SDA 空閒電位: "); Serial.println(digitalRead(SDA) ? "HIGH（正常）" : "LOW（沒上拉＝GY-521 沒供電或沒接上）");
    Serial.print("SCL 空閒電位: "); Serial.println(digitalRead(SCL) ? "HIGH（正常）" : "LOW（沒上拉＝GY-521 沒供電或沒接上）");
    Serial.println("Wire.begin…");
    Wire.begin(); Wire.setClock(100000);
    scan(Wire, "Wire  SDA/SCL 排針");
    Wire.end();
    Serial.println("Wire1.begin…");
    Wire1.begin(); Wire1.setClock(100000);
    scan(Wire1, "Wire1 Qwiic");
    Wire1.end();
    Serial.println("===== 完成 =====");
    delay(3000);
  }
}
