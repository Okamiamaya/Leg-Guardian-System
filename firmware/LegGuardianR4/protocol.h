// =============================================================================
//  protocol.h — 裝置 → 電腦 UDP 二進位封包格式（little-endian）
//  ※ 電腦端解碼在 server/lg/protocol.py，兩邊欄位必須一致。
//
//  [Header 20 B][Payload N B][CRC16-CCITT 2 B]
//  Header: magic 'L''G' | ver u8 | type u8 | device_id u32 | seq u32 | t_us u64
// =============================================================================
#pragma once
#include <stdint.h>
#include <string.h>

namespace proto {

constexpr uint8_t  MAGIC0 = 'L', MAGIC1 = 'G';
constexpr uint8_t  VERSION = 1;
constexpr uint16_t MAX_PACKET = 512;

enum PacketType : uint8_t {
  PT_EMG = 1,     // 肌電區塊
  PT_IMU = 2,     // 動作感測區塊
  PT_EVENT = 3,   // 起立坐下事件
  PT_STATUS = 4,  // 心跳／尋找電腦用
  PT_CAL = 5,     // 校正（電極檢查）結果
};

enum EventCode : uint8_t { EV_MOTION_START = 1, EV_STOOD = 2, EV_SAT = 3, EV_CAL_START = 10 };
enum DevState : uint8_t { ST_IDLE = 0, ST_STREAMING = 1, ST_CALIBRATING = 2 };

#pragma pack(push, 1)
struct Header {
  uint8_t magic0, magic1, version, type;
  uint32_t deviceId;
  uint32_t seq;
  uint64_t tUs;          // 第一個樣本的時間（裝置開機後微秒）
};
struct EmgHead { uint16_t fs; uint8_t n; uint8_t ch; uint8_t satFlags; uint8_t reserved; };
// 之後接 int16 µV × n × ch（交錯：s0c0 s0c1 s1c0 ...）
struct ImuSample {
  int16_t ax, ay, az;    // mg
  int16_t gx, gy, gz;    // 0.1 °/s
  int16_t angle;         // 0.01 °（相對靜坐）
  int16_t rate;          // 0.1 °/s
};
struct ImuHead { uint16_t fs; uint8_t n; uint8_t reserved; };
struct EventBody { uint8_t code; uint8_t stands; uint8_t reps; uint8_t reserved; float v1; float v2; };
struct StatusBody {
  uint8_t fwMajor, fwMinor, state; int8_t rssi;
  uint16_t batteryMv, emgFs, imuFs; uint8_t emgCh, imuOk;
  uint32_t dropped, uptimeS;
  uint32_t emgOverruns;  // 取樣任務來不及處理的次數（>0 代表 CPU 太忙）
  uint16_t reps;         // 韌體端計次
};
struct CalBody {
  uint8_t ok, still, nCh, reserved;
  float restRmsUv[2];    // 靜息 RMS（µV）：越低代表接觸越好
  float mainsRatio[2];   // 60 Hz 能量 / 總能量
  float midMv[2];        // 原始訊號中線（mV），正常約供電的一半（UNO R4 接 5V 約 2500）
  float gyroBias[3];     // °/s
  float upRef[3];        // 靜坐時向上向量
};
#pragma pack(pop)

// CRC16-CCITT（init 0xFFFF, poly 0x1021）
inline uint16_t crc16(const uint8_t* d, size_t n) {
  uint16_t c = 0xFFFF;
  for (size_t i = 0; i < n; ++i) {
    c ^= (uint16_t)d[i] << 8;
    for (int b = 0; b < 8; ++b) c = (c & 0x8000) ? (uint16_t)((c << 1) ^ 0x1021) : (uint16_t)(c << 1);
  }
  return c;
}

// 封包組裝器：固定大小緩衝、無動態配置
struct Writer {
  uint8_t buf[MAX_PACKET];
  uint16_t len = 0;
  bool overflow = false;

  void begin(PacketType type, uint32_t deviceId, uint32_t seq, uint64_t tUs) {
    len = 0; overflow = false;
    Header h{MAGIC0, MAGIC1, VERSION, (uint8_t)type, deviceId, seq, tUs};
    put(&h, sizeof h);
  }
  void put(const void* p, uint16_t n) {
    if (len + n + 2 > MAX_PACKET) { overflow = true; return; }
    memcpy(buf + len, p, n); len += n;
  }
  template <typename T> void putT(const T& v) { put(&v, sizeof(T)); }
  // 加上 CRC，回傳總長度（溢位回傳 0）
  uint16_t finish() {
    if (overflow) return 0;
    const uint16_t c = crc16(buf, len);
    buf[len++] = (uint8_t)(c & 0xFF);
    buf[len++] = (uint8_t)(c >> 8);
    return len;
  }
};

}  // namespace proto
