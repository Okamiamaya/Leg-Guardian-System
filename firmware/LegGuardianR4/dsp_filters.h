// =============================================================================
//  dsp_filters.h — 純 C++ 數位濾波工具（不依賴 Arduino，可在電腦上單元測試）
//
//  內容
//    Biquad          二階 IIR（Direct Form II Transposed），RBJ cookbook 設計式
//    OnePoleLP/HP    一階低通／高通（去直流、平滑）
//    Goertzel        單頻能量（檢查 60 Hz 市電干擾）
//    RunningStats    Welford 線上平均／變異數（O(1) 記憶體）
// =============================================================================
#pragma once
#include <math.h>
#include <stdint.h>

#ifndef DSP_PI
#define DSP_PI 3.14159265358979323846f
#endif

namespace dsp {

// ---------------------------------------------------------------------------
// 二階 IIR 濾波器
// ---------------------------------------------------------------------------
struct Biquad {
  float b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0;  // 已除以 a0
  float z1 = 0, z2 = 0;

  inline float process(float x) {
    const float y = b0 * x + z1;
    z1 = b1 * x - a1 * y + z2;
    z2 = b2 * x - a2 * y;
    return y;
  }
  inline void reset() { z1 = z2 = 0; }

  // 以輸入 x0 的穩態預熱，避免開機瞬間的大暫態
  void primeSteadyState(float x0) {
    // 穩態：y = H(1)·x0
    const float g = (b0 + b1 + b2) / (1.0f + a1 + a2);
    const float y = g * x0;
    z2 = b2 * x0 - a2 * y;
    z1 = b1 * x0 - a1 * y + z2;
  }

  static Biquad fromRaw(float b0, float b1, float b2, float a0, float a1, float a2) {
    Biquad f;
    f.b0 = b0 / a0; f.b1 = b1 / a0; f.b2 = b2 / a0;
    f.a1 = a1 / a0; f.a2 = a2 / a0;
    return f;
  }
  static Biquad lowpass(float fs, float fc, float q = 0.70710678f) {
    const float w0 = 2 * DSP_PI * fc / fs, c = cosf(w0), al = sinf(w0) / (2 * q);
    return fromRaw((1 - c) / 2, 1 - c, (1 - c) / 2, 1 + al, -2 * c, 1 - al);
  }
  static Biquad highpass(float fs, float fc, float q = 0.70710678f) {
    const float w0 = 2 * DSP_PI * fc / fs, c = cosf(w0), al = sinf(w0) / (2 * q);
    return fromRaw((1 + c) / 2, -(1 + c), (1 + c) / 2, 1 + al, -2 * c, 1 - al);
  }
  static Biquad notch(float fs, float f0, float q) {
    const float w0 = 2 * DSP_PI * f0 / fs, c = cosf(w0), al = sinf(w0) / (2 * q);
    return fromRaw(1, -2 * c, 1, 1 + al, -2 * c, 1 - al);
  }
};

// ---------------------------------------------------------------------------
// 一階濾波器
// ---------------------------------------------------------------------------
struct OnePoleLP {
  float a = 1, y = 0; bool primed = false;
  void design(float fs, float fc) { a = 1.0f - expf(-2 * DSP_PI * fc / fs); }
  inline float process(float x) {
    if (!primed) { y = x; primed = true; }
    y += a * (x - y);
    return y;
  }
  void reset() { primed = false; y = 0; }
};

// 去直流：y = x - LP(x)，比 Biquad 高通在極低截止頻率時數值更穩
struct OnePoleHP {
  OnePoleLP lp;
  void design(float fs, float fc) { lp.design(fs, fc); }
  inline float process(float x) { return x - lp.process(x); }
  void reset() { lp.reset(); }
};

// ---------------------------------------------------------------------------
// Goertzel：計算單一頻率的功率（比 FFT 省很多）
// ---------------------------------------------------------------------------
struct Goertzel {
  float coeff = 0, s1 = 0, s2 = 0; uint32_t n = 0;
  void design(float fs, float f) { coeff = 2.0f * cosf(2 * DSP_PI * f / fs); }
  inline void push(float x) { const float s = x + coeff * s1 - s2; s2 = s1; s1 = s; ++n; }
  // 回傳該頻率的振幅平方（已依點數正規化，正弦振幅 A → 約 A²/4）
  float power() const {
    if (n == 0) return 0;
    const float p = s1 * s1 + s2 * s2 - coeff * s1 * s2;
    return p / ((float)n * (float)n);
  }
  void reset() { s1 = s2 = 0; n = 0; }
};

// ---------------------------------------------------------------------------
// Welford 線上統計
// ---------------------------------------------------------------------------
struct RunningStats {
  uint32_t n = 0; double mean = 0, m2 = 0;
  inline void push(float x) {
    ++n; const double d = x - mean; mean += d / n; m2 += d * (x - mean);
  }
  float variance() const { return n > 1 ? (float)(m2 / (n - 1)) : 0.0f; }
  float rms() const { return sqrtf((float)(mean * mean) + (n > 1 ? (float)(m2 / n) : 0.0f)); }
  void reset() { *this = RunningStats(); }
};

// 小工具
inline float clampf(float x, float lo, float hi) { return x < lo ? lo : (x > hi ? hi : x); }
inline int16_t toInt16Sat(float x) {
  if (x > 32767.f) return 32767;
  if (x < -32768.f) return -32768;
  return (int16_t)lrintf(x);
}

}  // namespace dsp
