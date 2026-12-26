// =============================================================================
//  emg_channel.h — 單一肌電通道的訊號鏈（純 C++，可單元測試）
//
//   ADC 電壓 (mV) ─▶ 去直流（中線 ≈ Vs/2） ─▶ ÷增益 → 皮膚表面 µV
//                 ─▶ 60 Hz 陷波 ─▶ 20 Hz 高通（動作假影） ─▶ 輸出 µV
//                 └▶ 全波整流 ─▶ 6 Hz 低通 ─▶ 包絡線（即時顯示用）
//  另外提供：飽和偵測、靜息品質統計（RMS、60 Hz 比例）
// =============================================================================
#pragma once
#include "dsp_filters.h"

struct EmgChannelConfig {
  float fs = 1000, gain = 200, dcHz = 0.5f, hpHz = 20, mainsHz = 60, notchQ = 8, envHz = 6;
  float satLowMv = 60, satHighMv = 3200;
};

class EmgChannel {
 public:
  void begin(const EmgChannelConfig& c) {
    cfg_ = c;
    dc_.design(c.fs, c.dcHz);
    notch_ = dsp::Biquad::notch(c.fs, c.mainsHz, c.notchQ);
    notch2_ = (2 * c.mainsHz < 0.45f * c.fs) ? dsp::Biquad::notch(c.fs, 2 * c.mainsHz, c.notchQ)
                                             : dsp::Biquad();  // 120 Hz 諧波（取樣率夠才加）
    hp_ = dsp::Biquad::highpass(c.fs, c.hpHz);
    env_.design(c.fs, c.envHz);
    goertzel_.design(c.fs, c.mainsHz);
    reset();
  }

  void reset() {
    dc_.reset(); notch_.reset(); notch2_.reset(); hp_.reset(); env_.reset();
    saturated_ = false; firstSample_ = true;
  }

  // 輸入 ADC 電壓（mV），回傳濾波後的皮膚表面肌電（µV）
  inline float process(float mv) {
    saturated_ = (mv < cfg_.satLowMv || mv > cfg_.satHighMv);
    if (firstSample_) { dc_.lp.y = mv; dc_.lp.primed = true; firstSample_ = false; }
    const float centeredMv = dc_.process(mv);
    const float uv = centeredMv / cfg_.gain * 1000.0f;
    float y = notch_.process(uv);
    y = notch2_.process(y);
    y = hp_.process(y);
    envelope_ = env_.process(y < 0 ? -y : y);
    if (calibrating_) { calStats_.push(y); rawStats_.push(uv); goertzel_.push(uv); midStats_.push(mv); }
    return y;
  }

  // ---- 校正（靜坐、肌肉放鬆）----
  void beginCalibration() { calStats_.reset(); rawStats_.reset(); midStats_.reset(); goertzel_.reset(); calibrating_ = true; }
  void endCalibration() { calibrating_ = false; }
  float restRmsUv() const { return calStats_.rms(); }
  float midlineMv() const { return (float)midStats_.mean; }
  // 60 Hz 正弦能量 ÷ 未陷波訊號總能量（0~1，越小越好）
  float mainsRatio() const {
    const float total = rawStats_.variance();
    if (total <= 1e-6f) return 0;
    const float sinePower = 2.0f * goertzel_.power();  // A²/4 ×2 = A²/2 = 正弦平均功率
    return dsp::clampf(sinePower / total, 0, 1);
  }

  float envelope() const { return envelope_; }
  bool saturated() const { return saturated_; }

 private:
  EmgChannelConfig cfg_;
  dsp::OnePoleHP dc_;
  dsp::Biquad notch_, notch2_, hp_;
  dsp::OnePoleLP env_;
  dsp::Goertzel goertzel_;
  dsp::RunningStats calStats_, rawStats_, midStats_;
  float envelope_ = 0;
  bool saturated_ = false, calibrating_ = false, firstSample_ = true;
};
