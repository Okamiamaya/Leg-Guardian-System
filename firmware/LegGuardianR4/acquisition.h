// =============================================================================
//  acquisition.h — 取樣引擎（Arduino UNO R4 WiFi，無多工）
//   ・FspTimer 計時器中斷（EMG_FS_HZ）→ 讀兩通道 ADC → 放進環形緩衝（附取樣序號）
//   ・主迴圈 service()：取出緩衝 → 濾波 → 打包送出；
//     讀 MPU-6050 FIFO（100 Hz）→ 互補濾波 → 傾角 → 起立偵測 → 打包
//   ・校正（靜坐 3 秒）：陀螺儀偏移、坐姿參考向量、電極靜息 RMS、60 Hz 比例
//  送 Wi-Fi 封包會讓主迴圈卡住數十毫秒，但 EMG 在中斷、IMU 在感測器 FIFO，都不會漏。
// =============================================================================
#pragma once
#include <Arduino.h>
#include <FspTimer.h>
#include "config.h"
#include "emg_channel.h"
#include "imu_mpu6050.h"
#include "attitude.h"
#include "sts_detector.h"
#include "net_link.h"

class Acquisition {
 public:
  bool begin(NetLink* net, uint32_t deviceId);
  void startStreaming();
  void stopStreaming();
  void startCalibration();
  void service();                       // 主迴圈呼叫：處理緩衝中的樣本與校正
  void sendStatus();                    // 送心跳封包

  proto::DevState state() const { return state_; }
  uint16_t reps() const { return det_.reps; }
  float angleDeg() const { return tilt_.angleDeg; }
  float envelopeUv(int ch) const { return ch_[ch].envelope(); }
  uint32_t overruns() const { return overruns_; }

 private:
  static void onTimerISR(timer_callback_args_t*);
  void sampleISR();
  void serviceEmg();
  void serviceImu();
  void processImuSample(const att::Vec3& a, const att::Vec3& g, uint64_t tUs);
  void flushEmgFrame();
  void flushImuFrame();
  void sendEvent(proto::EventCode code, float v1, float v2);
  void finishCalibration();
  uint64_t tickToUs(uint32_t tick) const { return t0Us_ + (uint64_t)tick * (1000000UL / EMG_FS_HZ); }

  static Acquisition* self_;
  FspTimer timer_;
  NetLink* net_ = nullptr;
  uint32_t deviceId_ = 0;
  uint32_t seq_ = 0;
  volatile proto::DevState state_ = proto::ST_IDLE;
  volatile uint32_t overruns_ = 0;
  volatile uint16_t batteryMv_ = 0;
  uint16_t batteryTick_ = 0;
  proto::Writer tx_;                    // 唯一的封包緩衝：主迴圈單執行緒，每個封包都是組好立刻送出

  // EMG：中斷寫、主迴圈讀
  struct RawSample { uint32_t tick; uint16_t adc[EMG_CHANNELS]; };
  RawSample ring_[EMG_RING_LEN];
  volatile uint32_t ringW_ = 0;         // 只由中斷修改
  uint32_t ringR_ = 0;                  // 只由主迴圈修改
  volatile uint32_t tick_ = 0;          // 取樣序號（每次中斷 +1，緩衝滿也照加）
  uint64_t t0Us_ = 0;                   // tick 0 的時間（micros）

  const uint8_t emgPins_[EMG_CHANNELS] = {PIN_EMG_CH1, PIN_EMG_CH2};
  EmgChannel ch_[EMG_CHANNELS];
  int16_t emgFrame_[EMG_FRAME_LEN * EMG_CHANNELS];
  uint8_t emgIdx_ = 0, satFlags_ = 0;
  uint32_t emgTick0_ = 0, emgNextTick_ = 0;

  // IMU
  Mpu6050 imu_;
  att::TiltTracker tilt_;
  sts::Detector det_;
  proto::ImuSample imuFrame_[IMU_FRAME_LEN];
  uint8_t imuIdx_ = 0;
  uint64_t imuT0_ = 0, imuNextUs_ = 0;

  // 校正
  bool calibrating_ = false;
  uint32_t calStartMs_ = 0;
  dsp::RunningStats gyroStats_[3], gyroMag_;
};
