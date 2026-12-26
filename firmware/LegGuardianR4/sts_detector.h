// =============================================================================
//  sts_detector.h — 起立坐下（Sit-to-Stand）狀態機（純 C++，可單元測試）
//
//   SEATED ──角速度>門檻──▶ (記下動作起點) ──傾角>STAND──▶ STANDING
//   STANDING ──傾角<SIT──▶ SEATED（完成 1 次）
//  使用遲滯（STAND 60° / SIT 10°）避免在門檻附近抖動重複計次。
// =============================================================================
#pragma once
#include <stdint.h>

namespace sts {

enum class State : uint8_t { Seated = 0, Standing = 1 };
enum class Event : uint8_t { None = 0, MotionStart = 1, Stood = 2, Sat = 3 };

struct Config {
  float standDeg = 60.0f, sitDeg = 10.0f, motionDps = 15.0f;
  uint32_t minRepMs = 600;
};

struct Detector {
  Config cfg;
  State state = State::Seated;
  uint16_t reps = 0;            // 已完成（站起又坐下）的次數
  uint16_t stands = 0;          // 已站起的次數
  uint32_t motionStartMs = 0, firstMotionMs = 0;
  bool motionArmed = false;
  uint32_t lastRiseMs = 0, lastCycleMs = 0;

  void reset() { const Config c = cfg; *this = Detector(); cfg = c; }

  // 每筆傾角呼叫一次，回傳本次觸發的事件
  Event update(float angleDeg, float rateDps, uint32_t nowMs) {
    switch (state) {
      case State::Seated:
        if (!motionArmed && rateDps > cfg.motionDps && angleDeg < cfg.standDeg) {
          motionArmed = true; motionStartMs = nowMs;
          if (stands == 0) firstMotionMs = nowMs;
          return Event::MotionStart;
        }
        if (motionArmed && angleDeg < cfg.sitDeg && rateDps < 0.3f * cfg.motionDps &&
            nowMs - motionStartMs > 1500) {
          motionArmed = false;  // 假警報：動了但沒站起來
        }
        if (angleDeg > cfg.standDeg) {
          if (!motionArmed) { motionStartMs = nowMs; if (stands == 0) firstMotionMs = nowMs; }
          state = State::Standing; ++stands;
          lastRiseMs = nowMs - motionStartMs;
          motionArmed = false;
          return Event::Stood;
        }
        break;
      case State::Standing:
        if (angleDeg < cfg.sitDeg) {
          if (nowMs - motionStartMs < cfg.minRepMs) { state = State::Seated; --stands; return Event::None; }
          state = State::Seated;
          lastCycleMs = nowMs - motionStartMs;
          ++reps;
          return Event::Sat;
        }
        break;
    }
    return Event::None;
  }
};

}  // namespace sts
