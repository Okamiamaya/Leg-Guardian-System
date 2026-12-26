#include "net_link.h"
#include "config.h"

void NetLink::begin(const char* ssid, const char* pass, const char* fixedServerIp) {
  ssid_ = ssid; pass_ = pass;
  if (fixedServerIp && fixedServerIp[0] && server_.fromString(fixedServerIp)) {
    fixedServer_ = true; hasServer_ = true;
  }
  if (WiFi.status() == WL_NO_MODULE) {
    Serial.println("[wifi] 找不到 Wi-Fi 模組（請確認開發板選 Arduino UNO R4 WiFi）");
    return;
  }
  Serial.print("[wifi] 模組韌體 "); Serial.println(WiFi.firmwareVersion());
  Serial.print("[wifi] 連線到 "); Serial.println(ssid_);
  const int r = WiFi.begin(ssid_, pass_);   // WiFiS3 會等到連上或逾時（約數秒）
  lastWifiTryMs_ = millis();
  if (r != WL_CONNECTED) {
    Serial.print("[wifi] 第一次連線失敗，狀態碼="); Serial.println(WiFi.status());
    scanReport();
  }
}

void NetLink::beginAuth(const char* hexKey, uint32_t deviceId, uint32_t bootCount) {
  // micros() 含連線耗時的抖動：萬一 EEPROM 被清空、開機次數重算，連線編號仍不會重複
  Serial.println(link_.begin(hexKey, deviceId, bootCount, micros()) ? "[auth] 封包簽章已啟用" :
                 "[auth] 沒有裝置金鑰，封包未簽章：請先啟動一次伺服器產生 device_key.h，再重新上傳");
}

// 連不上時列出看得到的 Wi-Fi，確認熱點名稱與頻段（看不到＝不是 2.4 GHz 或距離太遠）
void NetLink::scanReport() {
  const int n = WiFi.scanNetworks();
  Serial.print("[wifi] 掃描到 "); Serial.print(n); Serial.println(" 個網路：");
  bool found = false;
  for (int i = 0; i < n; ++i) {
    const char* s = WiFi.SSID(i);
    const bool match = strcmp(s, ssid_) == 0;
    found |= match;
    Serial.print(match ? "  ★ " : "    "); Serial.print(s);
    Serial.print("  RSSI="); Serial.print(WiFi.RSSI(i));
    Serial.print("  ch="); Serial.println(WiFi.channel(i));
  }
  Serial.println(found ? "[wifi] 有看到設定的熱點 → 多半是密碼錯誤" :
                         "[wifi] 沒看到設定的熱點 → 檢查名稱是否完全相同、熱點是否開「最大化相容性」(2.4 GHz)");
}

uint32_t NetLink::deviceId() {
  uint8_t mac[6] = {0};
  WiFi.macAddress(mac);
  return ((uint32_t)mac[2] << 24) | ((uint32_t)mac[3] << 16) | ((uint32_t)mac[4] << 8) | mac[5];
}

void NetLink::ensureWifi() {
  // WiFi.status() 本身也是一次 AT 指令，每 500 ms 檢查一次就好
  const uint32_t now = millis();
  if (now - lastWifiCheckMs_ < 500) return;
  lastWifiCheckMs_ = now;

  wifiUp_ = (WiFi.status() == WL_CONNECTED);
  if (wifiUp_) {
    rssi_ = (int8_t)WiFi.RSSI();
    if (!udpReady_) {
      udpReady_ = udp_.begin(UDP_CMD_PORT);
      Serial.print("[wifi] 已連線 IP="); Serial.println(WiFi.localIP());
    }
    return;
  }
  rssi_ = -127;
  if (udpReady_) { udp_.stop(); udpReady_ = false; }
  if (hasServer_) loseServer();
  if (now - lastWifiTryMs_ > WIFI_RETRY_MS) {
    WiFi.disconnect();
    WiFi.begin(ssid_, pass_);
    lastWifiTryMs_ = millis();
  }
}

// 失去電腦：換新的連線編號，之前錄到的指令全部失效
void NetLink::loseServer() {
  if (!fixedServer_) hasServer_ = false;
  link_.restart();
  lastServerMsgMs_ = millis();
}

void NetLink::pollIncoming() {
  int n;
  while ((n = udp_.parsePacket()) > 0) {
    uint8_t raw[secure::CMD_MAX + 1];
    Command c;
    const int r = udp_.read(raw, sizeof raw);
    if (r <= 0) continue;
    if (link_.enabled()) {
      if (!link_.open(raw, (size_t)r, c.text)) { ++rejected_; continue; }   // 偽造、竄改或重放
    } else {
      const int k = r < (int)sizeof c.text ? r : (int)sizeof c.text - 1;
      memcpy(c.text, raw, k); c.text[k] = 0;
    }
    lastServerMsgMs_ = millis();
    if (strcmp(c.text, "LGSRV") == 0) {      // 電腦宣告自己的位置
      if (!fixedServer_) { server_ = udp_.remoteIP(); hasServer_ = true; }
      continue;
    }
    if (cmdCount_ < CMD_QUEUE) cmdQ_[(cmdHead_ + cmdCount_++) % CMD_QUEUE] = c;
  }
  if (hasServer_ && millis() - lastServerMsgMs_ > SERVER_TIMEOUT_MS) loseServer();   // 電腦消失了，回到廣播尋找
}

void NetLink::service() {
  ensureWifi();
  if (udpReady_ && millis() - lastPollMs_ >= CMD_POLL_MS) {
    lastPollMs_ = millis();
    pollIncoming();
  }
}

bool NetLink::popCommand(Command& out) {
  if (!cmdCount_) return false;
  out = cmdQ_[cmdHead_];
  cmdHead_ = (cmdHead_ + 1) % CMD_QUEUE;
  --cmdCount_;
  return true;
}

void NetLink::send(proto::Writer& w) {
  // 還沒找到電腦時，只廣播狀態封包（用來被電腦發現）
  bool ok = udpReady_ && (hasServer_ || w.buf[3] == proto::PT_STATUS);
  if (ok) {
    if (link_.enabled()) link_.seal(w);
    ok = w.finish() && udp_.beginPacket(hasServer_ ? server_ : IPAddress(255, 255, 255, 255), UDP_DATA_PORT);
  }
  if (ok) {
    udp_.write(w.buf, w.len);
    ok = udp_.endPacket();
  }
  if (!ok) ++dropped_;
}
