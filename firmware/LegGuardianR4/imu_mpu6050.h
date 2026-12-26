// =============================================================================
//  imu_mpu6050.h — GY-521 / MPU-6050 精簡驅動（只用 Wire，不需額外函式庫）
//  設定：±4 g、±500 °/s、內建 DLPF 44 Hz、輸出 100 Hz
//  UNO R4 送 Wi-Fi 封包時主迴圈會卡住數十毫秒，所以用感測器內建 FIFO（1024 B，
//  約 0.85 秒）存樣本，主迴圈有空再一次讀完，100 Hz 取樣時間就不會被打亂。
// =============================================================================
#pragma once
#include <Arduino.h>
#include <Wire.h>
#include "attitude.h"

class Mpu6050 {
 public:
  // 回傳 true 表示找到感測器並完成設定（同時啟動 FIFO）
  bool begin(TwoWire& wire, uint8_t addr = 0x68);
  // FIFO：清空重來（溢位時用）
  bool resetFifo();
  // FIFO 目前有幾筆樣本；溢位或讀取失敗回傳 -1（呼叫端應 resetFifo）
  int fifoSamples();
  // 從 FIFO 讀一筆並換算成 g、°/s（已扣除陀螺儀偏移）
  bool readFifo(att::Vec3& accelG, att::Vec3& gyroDps);

  void setGyroBias(const att::Vec3& b) { gyroBias_ = b; }
  att::Vec3 gyroBias() const { return gyroBias_; }
  bool ok() const { return ok_; }

  static constexpr float ACC_LSB_PER_G = 8192.0f;   // ±4 g
  static constexpr float GYR_LSB_PER_DPS = 65.5f;   // ±500 °/s
  static constexpr int FIFO_SAMPLE_BYTES = 12;      // accel 6 B ＋ gyro 6 B

 private:
  bool writeReg(uint8_t reg, uint8_t val);
  bool readRegs(uint8_t reg, uint8_t* dst, uint8_t n);
  void convert(const uint8_t* accel, const uint8_t* gyro, att::Vec3& accelG, att::Vec3& gyroDps) const;
  TwoWire* wire_ = nullptr;
  uint8_t addr_ = 0x68;
  bool ok_ = false;
  att::Vec3 gyroBias_;
};
