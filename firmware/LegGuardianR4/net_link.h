// =============================================================================
//  net_link.h — Wi-Fi 連線、UDP 傳送、自動尋找電腦、接收指令（UNO R4 WiFi／WiFiS3）
//  UNO R4 沒有多工，所有網路動作都在主迴圈同步執行；WiFiS3 每個呼叫都是一次
//  AT 指令（會卡住數毫秒），取樣由計時器中斷負責，所以不受影響。
// =============================================================================
#pragma once
#include <Arduino.h>
#include <WiFiS3.h>
#include "protocol.h"
#include "secure.h"

struct Command { char text[secure::CMD_TEXT_MAX + 1]; };

class NetLink {
 public:
  void begin(const char* ssid, const char* pass, const char* fixedServerIp);
  // hexKey：裝置金鑰（64 個十六進位字元）；空字串＝不簽章。begin() 之後呼叫
  void beginAuth(const char* hexKey, uint32_t deviceId, uint32_t bootCount);
  // 主迴圈每圈呼叫：維持 Wi-Fi、定期檢查電腦送來的訊息
  void service();
  // 替組好的封包簽章、加 CRC 並立即送出；送不出去累計 dropped
  void send(proto::Writer& w);
  // 取出一個電腦送來的指令
  bool popCommand(Command& out);

  bool wifiUp() const { return wifiUp_; }
  bool hasServer() const { return hasServer_; }
  int8_t rssi() const { return rssi_; }
  uint32_t dropped() const { return dropped_; }
  uint32_t rejected() const { return rejected_; }   // 沒通過身分驗證的指令數
  IPAddress serverIp() const { return server_; }
  // 用 Wi-Fi 模組的 MAC 產生裝置編號
  uint32_t deviceId();

 private:
  void ensureWifi();
  void pollIncoming();
  void scanReport();
  void loseServer();

  const char* ssid_ = nullptr; const char* pass_ = nullptr;
  WiFiUDP udp_;
  secure::DeviceLink link_;
  IPAddress server_;
  bool hasServer_ = false, fixedServer_ = false, udpReady_ = false, wifiUp_ = false;
  int8_t rssi_ = -127;
  uint32_t lastServerMsgMs_ = 0, lastWifiTryMs_ = 0, lastPollMs_ = 0, lastWifiCheckMs_ = 0;
  uint32_t dropped_ = 0, rejected_ = 0;
  static constexpr uint8_t CMD_QUEUE = 4;
  Command cmdQ_[CMD_QUEUE];
  uint8_t cmdHead_ = 0, cmdCount_ = 0;
};
