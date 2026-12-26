// =============================================================================
//  attitude.h — 姿態估計數學函式（純 C++，可在電腦上單元測試）
//
//  GravityComplementary  以「向上向量」為狀態的互補濾波：
//        陀螺儀積分（短期準）＋ 加速度計（長期準），與感測器穿戴方向無關。
//        u̇ = u × ω   （u：感測器座標中的向上單位向量；ω：角速度 rad/s）
//        u ← normalize( (1-α)·(u + u×ω·dt) + α·â )，α 依 | |a|-1g | 自動降低
//  TiltTracker           以靜坐時的向上向量為 0°，輸出大腿傾角與角速度
// =============================================================================
#pragma once
#include <math.h>
#include "dsp_filters.h"

namespace att {

constexpr float RAD2DEG = 57.2957795f;
constexpr float DEG2RAD = 0.0174532925f;

struct Vec3 {
  float x = 0, y = 0, z = 0;
  Vec3() {}
  Vec3(float X, float Y, float Z) : x(X), y(Y), z(Z) {}
  Vec3 operator+(const Vec3& o) const { return {x + o.x, y + o.y, z + o.z}; }
  Vec3 operator-(const Vec3& o) const { return {x - o.x, y - o.y, z - o.z}; }
  Vec3 operator*(float s) const { return {x * s, y * s, z * s}; }
  float dot(const Vec3& o) const { return x * o.x + y * o.y + z * o.z; }
  Vec3 cross(const Vec3& o) const { return {y * o.z - z * o.y, z * o.x - x * o.z, x * o.y - y * o.x}; }
  float norm() const { return sqrtf(x * x + y * y + z * z); }
  Vec3 normalized() const { const float n = norm(); return n > 1e-9f ? (*this) * (1.0f / n) : Vec3(0, 0, 1); }
};

// 兩個單位向量的夾角（度）
inline float angleBetweenDeg(const Vec3& a, const Vec3& b) {
  return acosf(dsp::clampf(a.dot(b), -1.0f, 1.0f)) * RAD2DEG;
}

// ---------------------------------------------------------------------------
// 重力向量互補濾波
// ---------------------------------------------------------------------------
struct GravityComplementary {
  Vec3 up{0, 0, 1};
  float alpha = 0.02f;     // 靜止時加速度權重
  float gTol = 0.15f;      // |a|-1 超過 gTol 時權重降為 0
  bool initialized = false;

  // accel 單位 g、gyro 單位 rad/s、dt 秒
  void update(const Vec3& accel_g, const Vec3& gyro_rad, float dt) {
    const float an = accel_g.norm();
    if (!initialized) { up = accel_g.normalized(); initialized = true; return; }
    // 1) 陀螺儀預測
    Vec3 pred = (up + up.cross(gyro_rad) * dt).normalized();
    // 2) 依動態加速度大小調整信任度：越接近 1 g 越相信加速度計
    const float dev = fabsf(an - 1.0f);
    const float w = dev >= gTol ? 0.0f : alpha * (1.0f - dev / gTol);
    up = (pred * (1.0f - w) + accel_g.normalized() * w).normalized();
  }
};

// ---------------------------------------------------------------------------
// 大腿傾角追蹤：以校正（靜坐）時的姿態為 0°
// ---------------------------------------------------------------------------
struct TiltTracker {
  GravityComplementary comp;
  Vec3 refUp{0, 0, 1};
  dsp::Biquad angleLP;          // 傾角低通
  dsp::OnePoleLP rateLP;        // 角速度平滑
  float lastAngle = 0, angleDeg = 0, rateDps = 0;
  bool hasRef = false, primed = false;

  void begin(float fs, float angleLpHz) {
    angleLP = dsp::Biquad::lowpass(fs, angleLpHz);
    rateLP.design(fs, angleLpHz);
  }

  // 校正：把目前姿態設為 0°
  void setReference() {
    refUp = comp.up;
    hasRef = true; primed = false;
  }

  // 每筆 IMU 樣本呼叫一次；回傳低通後的傾角（度）
  float update(const Vec3& accel_g, const Vec3& gyro_dps, float dt) {
    comp.update(accel_g, gyro_dps * DEG2RAD, dt);
    const float raw = hasRef ? angleBetweenDeg(comp.up, refUp) : 0.0f;

    if (!primed) { angleLP.primeSteadyState(raw); lastAngle = raw; primed = true; }
    angleDeg = angleLP.process(raw);
    rateDps = rateLP.process((angleDeg - lastAngle) / dt);
    lastAngle = angleDeg;
    return angleDeg;
  }
};

}  // namespace att
