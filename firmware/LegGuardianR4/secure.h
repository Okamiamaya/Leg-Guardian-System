// =============================================================================
//  secure.h — 封包身分驗證（HMAC-SHA256）與防重放。純 C++，可在電腦上測試。
//  ※ 電腦端對應程式在 server/lg/devauth.py，兩邊格式必須一致。
//
//  裝置 → 電腦：[Header(version=2)][Payload][boot u64][sess u64][tag 16 B][CRC16 2 B]
//  電腦 → 裝置：'L''C' | ver u8 | 0 | device_id u32 | boot u64 | sess u64 | ctr u32 | 文字指令 | tag 16 B
//    tag  = HMAC-SHA256(裝置金鑰, tag 之前的全部內容) 的前 16 byte
//    boot = 裝置每次開機（或重新尋找電腦）都不同的編號：舊的電腦指令不能拿來重放
//    sess = 電腦發給裝置的連線編號，只會變大：舊的裝置資料不能拿來重放
// =============================================================================
#pragma once
#include <stdint.h>
#include <string.h>
#include "protocol.h"

namespace secure {

constexpr uint8_t  SIGNED_VERSION = 2;
constexpr uint16_t KEY_LEN = 32, TAG_LEN = 16;
constexpr uint16_t CMD_HEAD_LEN = 28, CMD_TEXT_MAX = 31, CMD_MAX = CMD_HEAD_LEN + CMD_TEXT_MAX + TAG_LEN;

// FIPS 180-4 SHA-256
class Sha256 {
 public:
  Sha256() { reset(); }
  void reset() {
    static const uint32_t H0[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                                   0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(h_, H0, sizeof h_); total_ = 0; n_ = 0;
  }
  void update(const void* p, size_t len) {
    const uint8_t* d = (const uint8_t*)p;
    total_ += len;
    while (len) {
      size_t k = 64 - n_; if (k > len) k = len;
      memcpy(buf_ + n_, d, k);
      n_ += k; d += k; len -= k;
      if (n_ == 64) { block(buf_); n_ = 0; }
    }
  }
  void finish(uint8_t out[32]) {
    const uint64_t bits = total_ * 8;
    buf_[n_++] = 0x80;
    if (n_ > 56) { memset(buf_ + n_, 0, 64 - n_); block(buf_); n_ = 0; }
    memset(buf_ + n_, 0, 56 - n_);
    for (int i = 0; i < 8; ++i) buf_[56 + i] = (uint8_t)(bits >> (56 - 8 * i));
    block(buf_);
    for (int i = 0; i < 32; ++i) out[i] = (uint8_t)(h_[i / 4] >> (24 - 8 * (i % 4)));
  }

 private:
  static uint32_t rotr(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
  void block(const uint8_t* p) {
    static const uint32_t K[64] = {
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
    uint32_t w[16];   // 只保留最近 16 個字（循環使用），比展開成 64 個省 192 B 堆疊
    for (int i = 0; i < 16; ++i)
      w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) | ((uint32_t)p[4 * i + 2] << 8) | p[4 * i + 3];
    uint32_t a = h_[0], b = h_[1], c = h_[2], d = h_[3], e = h_[4], f = h_[5], g = h_[6], h = h_[7];
    for (int i = 0; i < 64; ++i) {
      if (i >= 16) {
        const uint32_t x = w[(i + 1) & 15], y = w[(i + 14) & 15];
        w[i & 15] += (rotr(x, 7) ^ rotr(x, 18) ^ (x >> 3)) + w[(i + 9) & 15] + (rotr(y, 17) ^ rotr(y, 19) ^ (y >> 10));
      }
      const uint32_t t1 = h + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i & 15];
      const uint32_t t2 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
      h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    h_[0] += a; h_[1] += b; h_[2] += c; h_[3] += d; h_[4] += e; h_[5] += f; h_[6] += g; h_[7] += h;
  }
  uint32_t h_[8];
  uint64_t total_;
  uint8_t buf_[64];
  size_t n_;
};

// RFC 2104 HMAC；先把內外層金鑰區塊算好，每個封包少算兩個區塊
class Hmac {
 public:
  void setKey(const uint8_t* key, size_t len) {
    uint8_t k[64] = {0}, pad[64];
    if (len > 64) { Sha256 s; s.update(key, len); s.finish(k); } else memcpy(k, key, len);
    for (int i = 0; i < 64; ++i) pad[i] = k[i] ^ 0x36;
    inner_.reset(); inner_.update(pad, 64);
    for (int i = 0; i < 64; ++i) pad[i] = k[i] ^ 0x5c;
    outer_.reset(); outer_.update(pad, 64);
  }
  void sign(const uint8_t* msg, size_t len, uint8_t out[32]) const {
    Sha256 s = inner_; s.update(msg, len); s.finish(out);
    s = outer_; s.update(out, 32); s.finish(out);
  }

 private:
  Sha256 inner_, outer_;
};

// 比較時間與內容無關，避免從回應時間猜出 tag
inline bool sameTag(const uint8_t* a, const uint8_t* b) {
  uint8_t d = 0;
  for (int i = 0; i < TAG_LEN; ++i) d |= a[i] ^ b[i];
  return d == 0;
}

// 防重放：序號只能用一次；容許 Wi-Fi 造成 32 個以內的亂序
class ReplayWindow {
 public:
  void reset() { any_ = false; top_ = 0; seen_ = 0; }
  bool accept(uint32_t n) {
    if (!any_) { any_ = true; top_ = n; seen_ = 1; return true; }
    if (n > top_) {
      const uint32_t k = n - top_;
      seen_ = k < 32 ? (seen_ << k) | 1 : 1;
      top_ = n;
      return true;
    }
    const uint32_t k = top_ - n;
    if (k >= 32 || (seen_ >> k) & 1) return false;
    seen_ |= 1UL << k;
    return true;
  }

 private:
  bool any_ = false;
  uint32_t top_ = 0, seen_ = 0;
};

// 裝置這一端的連線狀態
class DeviceLink {
 public:
  // hexKey：64 個十六進位字元。空白或格式不對時回傳 false，維持未簽章的舊格式
  bool begin(const char* hexKey, uint32_t deviceId, uint32_t bootCount, uint32_t epoch) {
    deviceId_ = deviceId; bootCount_ = bootCount; epoch_ = epoch; sess_ = 0;
    uint8_t key[KEY_LEN];
    if (!hexKey || strlen(hexKey) != 2 * KEY_LEN) return enabled_ = false;
    for (int i = 0; i < KEY_LEN; ++i) {
      const int hi = nibble(hexKey[2 * i]), lo = nibble(hexKey[2 * i + 1]);
      if (hi < 0 || lo < 0) return enabled_ = false;
      key[i] = (uint8_t)(hi << 4 | lo);
    }
    mac_.setKey(key, KEY_LEN);
    return enabled_ = true;
  }
  bool enabled() const { return enabled_; }
  // 找不到電腦、準備重新尋找時呼叫：換新的 boot 編號，舊的電腦指令全部失效
  void restart() { ++epoch_; sess_ = 0; }

  // 替組好、還沒加 CRC 的封包簽章；放不下時由 Writer 標記溢位
  void seal(proto::Writer& w) const {
    w.buf[2] = SIGNED_VERSION;
    w.putT(boot()); w.putT(sess_);
    uint8_t tag[32];
    mac_.sign(w.buf, w.len, tag);
    w.put(tag, TAG_LEN);
  }

  // 驗證電腦送來的指令；通過才把文字放進 text（至少 CMD_TEXT_MAX + 1 byte）
  bool open(const uint8_t* d, size_t n, char* text) {
    if (!enabled_ || n <= CMD_HEAD_LEN + TAG_LEN || n > CMD_MAX) return false;
    if (d[0] != 'L' || d[1] != 'C' || d[2] != SIGNED_VERSION) return false;
    uint32_t dev, ctr; uint64_t bootId, sess;
    memcpy(&dev, d + 4, 4); memcpy(&bootId, d + 8, 8); memcpy(&sess, d + 16, 8); memcpy(&ctr, d + 24, 4);
    if (dev != deviceId_ || bootId != boot() || sess == 0) return false;
    uint8_t tag[32];
    mac_.sign(d, n - TAG_LEN, tag);
    if (!sameTag(tag, d + n - TAG_LEN)) return false;
    const size_t len = n - CMD_HEAD_LEN - TAG_LEN;
    memcpy(text, d + CMD_HEAD_LEN, len); text[len] = 0;
    if (sess != sess_) {                       // 只有電腦的宣告可以開新連線，而且編號必須更大
      if (sess < sess_ || strcmp(text, "LGSRV") != 0) return false;
      sess_ = sess; window_.reset();
    }
    return window_.accept(ctr);
  }

 private:
  static int nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
  }
  uint64_t boot() const { return ((uint64_t)bootCount_ << 32) | epoch_; }

  Hmac mac_;
  ReplayWindow window_;
  bool enabled_ = false;
  uint32_t deviceId_ = 0, bootCount_ = 0, epoch_ = 0;
  uint64_t sess_ = 0;
};

}  // namespace secure
