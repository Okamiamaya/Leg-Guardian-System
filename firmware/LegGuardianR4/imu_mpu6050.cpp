#include "imu_mpu6050.h"

namespace {
constexpr uint8_t REG_SMPLRT_DIV = 0x19, REG_CONFIG = 0x1A, REG_GYRO_CFG = 0x1B,
                  REG_ACCEL_CFG = 0x1C, REG_FIFO_EN = 0x23, REG_INT_STATUS = 0x3A,
                  REG_USER_CTRL = 0x6A, REG_PWR_MGMT_1 = 0x6B,
                  REG_FIFO_COUNT_H = 0x72, REG_FIFO_R_W = 0x74, REG_WHO_AM_I = 0x75;
constexpr uint8_t FIFO_EN_ACCEL_GYRO = 0x78;   // XG YG ZG ACCEL
constexpr uint8_t USER_CTRL_FIFO_EN = 0x40, USER_CTRL_FIFO_RESET = 0x04;
constexpr uint8_t INT_FIFO_OFLOW = 0x10;
inline int16_t be16(const uint8_t* b) { return (int16_t)((b[0] << 8) | b[1]); }
}

bool Mpu6050::writeReg(uint8_t reg, uint8_t val) {
  wire_->beginTransmission(addr_);
  wire_->write(reg);
  wire_->write(val);
  return wire_->endTransmission() == 0;
}

bool Mpu6050::readRegs(uint8_t reg, uint8_t* dst, uint8_t n) {
  wire_->beginTransmission(addr_);
  wire_->write(reg);
  if (wire_->endTransmission(false) != 0) return false;
  if (wire_->requestFrom(addr_, (size_t)n) != n) return false;
  for (uint8_t i = 0; i < n; ++i) dst[i] = wire_->read();
  return true;
}

bool Mpu6050::begin(TwoWire& wire, uint8_t addr) {
  wire_ = &wire; addr_ = addr; ok_ = false;
  uint8_t who;
  if (!readRegs(REG_WHO_AM_I, &who, 1)) return false;
  // 原廠回 0x68；部分相容晶片回 0x70/0x72/0x98，仍可用
  writeReg(REG_PWR_MGMT_1, 0x80);                 // 重置
  delay(100);
  ok_ = writeReg(REG_PWR_MGMT_1, 0x01)            // 喚醒，時脈用 X 軸陀螺儀 PLL
     && writeReg(REG_CONFIG, 0x03)                // DLPF 44 Hz
     && writeReg(REG_SMPLRT_DIV, 9)               // 1 kHz / (1+9) = 100 Hz
     && writeReg(REG_GYRO_CFG, 0x08)              // ±500 °/s
     && writeReg(REG_ACCEL_CFG, 0x08);            // ±4 g
  delay(50);
  ok_ = ok_ && writeReg(REG_FIFO_EN, FIFO_EN_ACCEL_GYRO) && resetFifo();
  return ok_;
}

bool Mpu6050::resetFifo() {
  uint8_t st;
  return writeReg(REG_USER_CTRL, USER_CTRL_FIFO_RESET)
      && writeReg(REG_USER_CTRL, USER_CTRL_FIFO_EN)
      && readRegs(REG_INT_STATUS, &st, 1);        // 讀一次清除溢位旗標
}

int Mpu6050::fifoSamples() {
  uint8_t st, c[2];
  if (!readRegs(REG_INT_STATUS, &st, 1) || (st & INT_FIFO_OFLOW)) return -1;
  if (!readRegs(REG_FIFO_COUNT_H, c, 2)) return -1;
  return ((c[0] << 8) | c[1]) / FIFO_SAMPLE_BYTES;
}

bool Mpu6050::readFifo(att::Vec3& accelG, att::Vec3& gyroDps) {
  uint8_t b[FIFO_SAMPLE_BYTES];
  if (!readRegs(REG_FIFO_R_W, b, FIFO_SAMPLE_BYTES)) return false;
  convert(b, b + 6, accelG, gyroDps);
  return true;
}

void Mpu6050::convert(const uint8_t* a, const uint8_t* g, att::Vec3& accelG, att::Vec3& gyroDps) const {
  accelG = att::Vec3(be16(a) / ACC_LSB_PER_G, be16(a + 2) / ACC_LSB_PER_G, be16(a + 4) / ACC_LSB_PER_G);
  gyroDps = att::Vec3(be16(g) / GYR_LSB_PER_DPS, be16(g + 2) / GYR_LSB_PER_DPS, be16(g + 4) / GYR_LSB_PER_DPS) - gyroBias_;
}
