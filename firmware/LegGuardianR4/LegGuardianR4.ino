// =============================================================================
//  腿力守護者 Leg Guardian — Arduino UNO R4 WiFi 主程式
//
//  硬體：Arduino UNO R4 WiFi ＋ MyoWare 2.0 ×2（RAW）＋ GY-521 MPU-6050
//  功能：雙通道肌電 1 kHz、IMU 100 Hz、韌體端濾波與姿態估計、起立坐下計次、
//        Wi-Fi UDP 串流到電腦（自動尋找電腦）、接收 START/STOP/CAL 指令
//
//  Arduino IDE 設定：
//    開發板管理員安裝「Arduino UNO R4 Boards」→ 開發板選 Arduino UNO R4 WiFi
//    使用前先改 secrets.h 的 Wi-Fi 帳密（只支援 2.4 GHz）
// =============================================================================
#include <Arduino.h>
#include <EEPROM.h>
#include "config.h"
// 真正的 Wi-Fi 帳密放在 secrets.h（不上傳 GitHub）；沒有這個檔時先用範本，可編譯但連不上 Wi-Fi
#if __has_include("secrets.h")
#include "secrets.h"
#else
#warning "找不到 secrets.h：請複製 secrets.example.h 為 secrets.h 並填入 Wi-Fi 帳密"
#include "secrets.example.h"
#endif
// 裝置金鑰：伺服器啟動時自動產生這個檔（不上傳 GitHub）；沒有它也能編譯，但封包不簽章，伺服器預設不接受
#if __has_include("device_key.h")
#include "device_key.h"
#else
#warning "找不到 device_key.h：請先啟動一次伺服器（run.py）產生金鑰，再上傳韌體"
#define DEVICE_KEY ""
#endif
#include "protocol.h"
#include "net_link.h"
#include "acquisition.h"
#if USE_LED_MATRIX
#include <Arduino_LED_Matrix.h>
#endif

static NetLink g_net;
static Acquisition g_acq;
static uint32_t g_deviceId = 0;

// -----------------------------------------------------------------------------
// 狀態燈：讓長者／家屬不用看螢幕也知道狀態
//   L 燈：快閃＝連不上 Wi-Fi｜慢閃＝找電腦中｜每 2 秒短亮＝待命｜恆亮＝量測中｜雙閃＝校正中
//   LED 點陣：✕＝連不上 Wi-Fi｜？＝找電腦中｜✓＝待命｜實心方塊＝量測中｜沙漏＝校正中
// -----------------------------------------------------------------------------
enum class Look : uint8_t { NoWifi, Searching, Idle, Streaming, Calibrating };

static Look currentLook() {
  if (g_acq.state() == proto::ST_STREAMING)   return Look::Streaming;
  if (g_acq.state() == proto::ST_CALIBRATING) return Look::Calibrating;
  if (!g_net.wifiUp())                        return Look::NoWifi;
  if (!g_net.hasServer())                     return Look::Searching;
  return Look::Idle;
}

#if USE_LED_MATRIX
static ArduinoLEDMatrix g_matrix;
static uint8_t g_frame[8][12];

static void drawRows(const char* const rows[8]) {
  for (int r = 0; r < 8; ++r)
    for (int c = 0; c < 12; ++c) g_frame[r][c] = rows[r][c] == '#';
  g_matrix.renderBitmap(g_frame, 8, 12);
}

static void matrixShow(Look look) {
  static const char* const NO_WIFI[8]   = {"............", "...#....#...", "....#..#....", ".....##.....",
                                           ".....##.....", "....#..#....", "...#....#...", "............"};
  static const char* const SEARCHING[8] = {".....##.....", "....#..#....", ".......#....", "......#.....",
                                           ".....#......", ".....#......", "............", ".....#......"};
  static const char* const IDLE[8]      = {"............", "..........#.", ".........#..", "........#...",
                                           ".#.....#....", "..#...#.....", "...#.#......", "....#......."};
  static const char* const STREAM[8]    = {"............", "..########..", "..########..", "..########..",
                                           "..########..", "..########..", "..########..", "............"};
  static const char* const CAL[8]       = {"...######...", "...#....#...", "....#..#....", ".....##.....",
                                           ".....##.....", "....#..#....", "...#....#...", "...######..."};
  switch (look) {
    case Look::NoWifi:      drawRows(NO_WIFI); break;
    case Look::Searching:   drawRows(SEARCHING); break;
    case Look::Idle:        drawRows(IDLE); break;
    case Look::Streaming:   drawRows(STREAM); break;
    case Look::Calibrating: drawRows(CAL); break;
  }
}
#endif

static void ledWrite(bool on) { digitalWrite(PIN_STATUS_LED, (on ^ LED_ACTIVE_LOW) ? HIGH : LOW); }

static void ledUpdate(uint32_t now) {
  const Look look = currentLook();
  bool on;
  switch (look) {
    case Look::Streaming:   on = true; break;
    case Look::Calibrating: { uint32_t p = now % 1000; on = p < 100 || (p > 200 && p < 300); } break;
    case Look::NoWifi:      on = (now / 100) % 2; break;
    case Look::Searching:   on = (now / 500) % 2; break;
    default:                on = (now % 2000) < 80; break;
  }
  ledWrite(on);
#if USE_LED_MATRIX
  static int8_t shown = -1;
  if ((int8_t)look != shown) { shown = (int8_t)look; matrixShow(look); }
#endif
}

// -----------------------------------------------------------------------------
// 指令處理（文字指令，由電腦送到 UDP_CMD_PORT）
// -----------------------------------------------------------------------------
static void handleCommand(const char* cmd) {
  if (strcmp(cmd, "START") == 0)      g_acq.startStreaming();
  else if (strcmp(cmd, "STOP") == 0)  g_acq.stopStreaming();
  else if (strcmp(cmd, "CAL") == 0)   g_acq.startCalibration();
  else if (strcmp(cmd, "PING") == 0)  { /* 只回狀態 */ }
  else { Serial.print("[cmd] 未知指令："); Serial.println(cmd); return; }
  Serial.print("[cmd] "); Serial.println(cmd);
  g_acq.sendStatus();
}

// 開機次數存在 EEPROM：每次開機的連線編號都不同，舊指令不能重放
static uint32_t nextBootCount() {
  uint32_t n = 0;
  EEPROM.get(0, n);
  if (n == 0xFFFFFFFFUL) n = 0;   // 從沒寫過
  EEPROM.put(0, ++n);
  return n;
}

// -----------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  pinMode(PIN_STATUS_LED, OUTPUT);
  ledWrite(false);
#if USE_LED_MATRIX
  g_matrix.begin();
  matrixShow(Look::NoWifi);
#endif
  delay(1500);   // 給序列埠監控視窗一點時間連上

  g_net.begin(WIFI_SSID, WIFI_PASSWORD, SERVER_IP);
  g_deviceId = g_net.deviceId();
  g_net.beginAuth(DEVICE_KEY, g_deviceId, nextBootCount());
  Serial.print("\n腿力守護者 FW "); Serial.print(FW_VERSION_MAJOR); Serial.print('.');
  Serial.print(FW_VERSION_MINOR); Serial.print("  device="); Serial.println(g_deviceId, HEX);

  if (!g_acq.begin(&g_net, g_deviceId)) Serial.println("[imu] 找不到 MPU-6050，請檢查 SDA/SCL 接線");
  else Serial.println("[imu] MPU-6050 OK");
}

void loop() {
  static uint32_t lastStatus = 0, lastPrint = 0;
  const uint32_t now = millis();

  g_net.service();
  Command c;
  while (g_net.popCommand(c)) handleCommand(c.text);

  g_acq.service();

  // 心跳：沒找到電腦時以廣播送出，同時當作「我在這裡」的尋找訊號
  const uint32_t period = g_net.hasServer() ? STATUS_PERIOD_MS : DISCOVERY_PERIOD_MS;
  if (now - lastStatus >= period) { lastStatus = now; g_acq.sendStatus(); }

  if (now - lastPrint >= 5000) {
    lastPrint = now;
    Serial.print("[stat] wifi="); Serial.print(g_net.wifiUp());
    Serial.print(" server=");
    if (g_net.hasServer()) Serial.print(g_net.serverIp()); else Serial.print('-');
    Serial.print(" state="); Serial.print(g_acq.state());
    Serial.print(" angle="); Serial.print(g_acq.angleDeg(), 1);
    Serial.print(" env1="); Serial.print(g_acq.envelopeUv(0), 0);
    Serial.print(" env2="); Serial.print(g_acq.envelopeUv(1), 0);
    Serial.print(" reps="); Serial.print(g_acq.reps());
    Serial.print(" drop="); Serial.print(g_net.dropped());
    Serial.print(" reject="); Serial.print(g_net.rejected());
    Serial.print(" overrun="); Serial.println(g_acq.overruns());
  }
  ledUpdate(now);
}
