#include "acquisition.h"

Acquisition* Acquisition::self_ = nullptr;

namespace {
constexpr float ADC_MV_PER_COUNT = ADC_VREF_MV / (float)(1 << ADC_BITS);
constexpr uint32_t IMU_PERIOD_US = 1000000UL / IMU_FS_HZ;

// micros() 每 71 分鐘歸零一次；延伸成 64 位元（只在主迴圈呼叫）
uint64_t micros64() {
  static uint32_t last = 0, high = 0;
  const uint32_t now = micros();
  if (now < last) ++high;
  last = now;
  return ((uint64_t)high << 32) | now;
}
}

// ---------------------------------------------------------------------------
bool Acquisition::begin(NetLink* net, uint32_t deviceId) {
  net_ = net; deviceId_ = deviceId; self_ = this;

  // EMG 通道設定
  EmgChannelConfig ec;
  ec.fs = EMG_FS_HZ; ec.gain = MYOWARE_RAW_GAIN; ec.dcHz = EMG_DC_HP_HZ; ec.hpHz = EMG_HP_HZ;
  ec.mainsHz = MAINS_HZ; ec.notchQ = MAINS_NOTCH_Q; ec.envHz = EMG_ENV_LP_HZ;
  ec.satLowMv = ADC_SAT_LOW_MV; ec.satHighMv = ADC_SAT_HIGH_MV;
  for (int c = 0; c < EMG_CHANNELS; ++c) ch_[c].begin(ec);
  analogReference(AR_DEFAULT);          // 參考電壓 = 板子 5V（與 MyoWare 供電同源）
  analogReadResolution(ADC_BITS);
  for (int c = 0; c < EMG_CHANNELS; ++c) analogRead(emgPins_[c]);  // 先各讀一次，完成腳位設定

  // IMU
  Wire.begin();
  Wire.setClock(400000);
  const bool imuFound = imu_.begin(Wire);
  imuNextUs_ = micros64();
  tilt_.begin(IMU_FS_HZ, ANGLE_LP_HZ);
  tilt_.comp.alpha = COMP_ALPHA; tilt_.comp.gTol = COMP_DYNAMIC_G_TOL;
  det_.cfg.standDeg = STS_STAND_DEG; det_.cfg.sitDeg = STS_SIT_DEG;
  det_.cfg.motionDps = STS_MOTION_DPS; det_.cfg.minRepMs = STS_MIN_REP_MS;

  // 硬體計時器：優先權 14（數字越大越不急），讓 Wi-Fi 模組的序列埠中斷可以插隊，避免掉字元
  uint8_t type = 0;
  int8_t chn = FspTimer::get_available_timer(type);
  if (chn < 0) { FspTimer::force_use_of_pwm_reserved_timer(); chn = FspTimer::get_available_timer(type, true); }
  t0Us_ = micros64();
  if (chn < 0 || !timer_.begin(TIMER_MODE_PERIODIC, type, chn, (float)EMG_FS_HZ, 0.0f, &Acquisition::onTimerISR, this) ||
      !timer_.setup_overflow_irq(14) || !timer_.open() || !timer_.start()) {
    Serial.println("[emg] 無法啟動取樣計時器");
  }
  return imuFound;
}

void Acquisition::onTimerISR(timer_callback_args_t*) {
  if (self_) self_->sampleISR();
}

// 中斷內只讀 ADC、放緩衝，濾波留給主迴圈
void Acquisition::sampleISR() {
  const uint32_t t = tick_++;
  const uint32_t w = ringW_;
  if (w - ringR_ >= EMG_RING_LEN) {     // 主迴圈來不及處理：丟掉這一點（只在量測中才算漏點）
    if (state_ == proto::ST_STREAMING) ++overruns_;
    return;
  }
  RawSample& s = ring_[w % EMG_RING_LEN];
  s.tick = t;
  for (int c = 0; c < EMG_CHANNELS; ++c) s.adc[c] = (uint16_t)analogRead(emgPins_[c]);
  ringW_ = w + 1;

#if HAS_BATTERY_SENSE
  if (++batteryTick_ >= EMG_FS_HZ) {      // 每秒一次
    batteryTick_ = 0;
    batteryMv_ = (uint16_t)(analogRead(PIN_BATTERY) * ADC_MV_PER_COUNT * BATTERY_DIVIDER);
  }
#endif
}

// ---------------------------------------------------------------------------
void Acquisition::service() {
  serviceEmg();
  serviceImu();
  if (calibrating_ && millis() - calStartMs_ >= CAL_DURATION_MS) {
    calibrating_ = false;
    for (auto& c : ch_) c.endCalibration();
    finishCalibration();
    if (state_ == proto::ST_CALIBRATING) state_ = proto::ST_IDLE;   // 校正中收到 START 時，不能把量測停掉
  }
}

// ---------------------------------------------------------------------------
//  EMG：處理緩衝中所有樣本
// ---------------------------------------------------------------------------
void Acquisition::serviceEmg() {
  const uint32_t w = ringW_;
  while (ringR_ != w) {
    const RawSample s = ring_[ringR_ % EMG_RING_LEN];
    ++ringR_;
    const bool streaming = (state_ == proto::ST_STREAMING);
    // 中斷丟過點（序號不連續）：先把手上的區塊送出，下一個區塊從新的時間開始
    if (streaming && emgIdx_ > 0 && s.tick != emgNextTick_) flushEmgFrame();
    if (streaming && emgIdx_ == 0) { emgTick0_ = s.tick; satFlags_ = 0; }
    emgNextTick_ = s.tick + 1;

    for (int c = 0; c < EMG_CHANNELS; ++c) {
      const float uv = ch_[c].process(s.adc[c] * ADC_MV_PER_COUNT);
      if (streaming) {
        emgFrame_[emgIdx_ * EMG_CHANNELS + c] = dsp::toInt16Sat(uv);
        if (ch_[c].saturated()) satFlags_ |= (1 << c);
      }
    }
    if (streaming && ++emgIdx_ >= EMG_FRAME_LEN) flushEmgFrame();
    if (!streaming) emgIdx_ = 0;
  }
}

void Acquisition::flushEmgFrame() {
  tx_.begin(proto::PT_EMG, deviceId_, seq_++, tickToUs(emgTick0_));
  proto::EmgHead h{(uint16_t)EMG_FS_HZ, emgIdx_, (uint8_t)EMG_CHANNELS, satFlags_, 0};
  tx_.putT(h);
  tx_.put(emgFrame_, (uint16_t)(emgIdx_ * EMG_CHANNELS * sizeof(int16_t)));
  net_->send(tx_);
  emgIdx_ = 0;
}

// ---------------------------------------------------------------------------
//  IMU：讀完 MPU-6050 FIFO 裡累積的樣本（100 Hz）
// ---------------------------------------------------------------------------
void Acquisition::serviceImu() {
  if (!imu_.ok()) return;
  const int n = imu_.fifoSamples();
  const uint64_t nowUs = micros64();
  if (n < 0) {                            // FIFO 溢位（主迴圈卡太久）：清空重來
    imu_.resetFifo();
    if (imuIdx_ > 0) flushImuFrame();
    imuNextUs_ = nowUs;
    return;
  }
  if (n == 0) return;
  // 時間戳：連續累加 10 ms；與「現在往回推」差太多時重新對齊（感測器時脈與 MCU 不同源）
  const uint64_t firstEst = nowUs - (uint64_t)(n - 1) * IMU_PERIOD_US;
  const int64_t diff = (int64_t)(firstEst - imuNextUs_);
  if (diff > 3 * (int64_t)IMU_PERIOD_US || diff < -3 * (int64_t)IMU_PERIOD_US) {
    if (imuIdx_ > 0) flushImuFrame();
    imuNextUs_ = firstEst;
  }
  for (int i = 0; i < n; ++i) {
    att::Vec3 a, g;
    if (!imu_.readFifo(a, g)) { imu_.resetFifo(); imuNextUs_ = micros64(); return; }
    processImuSample(a, g, imuNextUs_);
    imuNextUs_ += IMU_PERIOD_US;
  }
}

void Acquisition::processImuSample(const att::Vec3& a, const att::Vec3& g, uint64_t tUs) {
  const float dt = 1.0f / IMU_FS_HZ;
  if (calibrating_) {
    gyroStats_[0].push(g.x); gyroStats_[1].push(g.y); gyroStats_[2].push(g.z);
    gyroMag_.push(g.norm());
  }
  tilt_.update(a, g, dt);

  if (state_ != proto::ST_STREAMING) { imuIdx_ = 0; return; }

  const uint32_t nowMs = (uint32_t)(tUs / 1000);
  switch (det_.update(tilt_.angleDeg, tilt_.rateDps, nowMs)) {
    case sts::Event::MotionStart: sendEvent(proto::EV_MOTION_START, tilt_.angleDeg, 0); break;
    case sts::Event::Stood:       sendEvent(proto::EV_STOOD, det_.lastRiseMs / 1000.0f, 0); break;
    case sts::Event::Sat:         sendEvent(proto::EV_SAT, det_.lastCycleMs / 1000.0f,
                                            (nowMs - det_.firstMotionMs) / 1000.0f); break;
    default: break;
  }

  if (imuIdx_ == 0) imuT0_ = tUs;
  proto::ImuSample& s = imuFrame_[imuIdx_];
  s.ax = dsp::toInt16Sat(a.x * 1000); s.ay = dsp::toInt16Sat(a.y * 1000); s.az = dsp::toInt16Sat(a.z * 1000);
  s.gx = dsp::toInt16Sat(g.x * 10);   s.gy = dsp::toInt16Sat(g.y * 10);   s.gz = dsp::toInt16Sat(g.z * 10);
  s.angle = dsp::toInt16Sat(tilt_.angleDeg * 100);
  s.rate = dsp::toInt16Sat(tilt_.rateDps * 10);
  if (++imuIdx_ >= IMU_FRAME_LEN) flushImuFrame();
}

void Acquisition::flushImuFrame() {
  tx_.begin(proto::PT_IMU, deviceId_, seq_++, imuT0_);
  proto::ImuHead h{(uint16_t)IMU_FS_HZ, imuIdx_, 0};
  tx_.putT(h);
  tx_.put(imuFrame_, (uint16_t)(imuIdx_ * sizeof(proto::ImuSample)));
  net_->send(tx_);
  imuIdx_ = 0;
}

void Acquisition::sendEvent(proto::EventCode code, float v1, float v2) {
  tx_.begin(proto::PT_EVENT, deviceId_, seq_++, micros64());
  proto::EventBody e{(uint8_t)code, (uint8_t)det_.stands, (uint8_t)det_.reps, 0, v1, v2};
  tx_.putT(e);
  net_->send(tx_);
}

// ---------------------------------------------------------------------------
//  狀態控制
// ---------------------------------------------------------------------------
void Acquisition::startStreaming() {
  if (!tilt_.hasRef) tilt_.setReference();   // 沒校正過：把目前姿勢（應為坐姿）當 0°
  det_.reset();
  emgIdx_ = 0; imuIdx_ = 0;
  state_ = proto::ST_STREAMING;
}

void Acquisition::stopStreaming() {
  if (state_ == proto::ST_STREAMING) state_ = proto::ST_IDLE;
}

void Acquisition::startCalibration() {
  if (calibrating_) return;
  state_ = proto::ST_CALIBRATING;
  calStartMs_ = millis();
  for (auto& c : ch_) c.beginCalibration();
  for (auto& s : gyroStats_) s.reset();
  gyroMag_.reset();
  calibrating_ = true;
  sendEvent(proto::EV_CAL_START, CAL_DURATION_MS / 1000.0f, 0);
}

void Acquisition::finishCalibration() {
  proto::CalBody cb{};
  const bool still = imu_.ok() && gyroMag_.n > 10 && gyroMag_.mean < CAL_STILL_DPS;
  cb.still = still; cb.nCh = EMG_CHANNELS;
  for (int c = 0; c < EMG_CHANNELS && c < 2; ++c) {
    cb.restRmsUv[c] = ch_[c].restRmsUv();
    cb.mainsRatio[c] = ch_[c].mainsRatio();
    cb.midMv[c] = ch_[c].midlineMv();
  }
  if (still) {
    // 陀螺儀偏移：靜止時的平均讀值就是殘餘偏移
    imu_.setGyroBias(imu_.gyroBias() + att::Vec3((float)gyroStats_[0].mean, (float)gyroStats_[1].mean,
                                                 (float)gyroStats_[2].mean));
    tilt_.setReference();   // 坐姿參考向量
  }
  const att::Vec3 b = imu_.gyroBias();
  cb.gyroBias[0] = b.x; cb.gyroBias[1] = b.y; cb.gyroBias[2] = b.z;
  cb.upRef[0] = tilt_.comp.up.x; cb.upRef[1] = tilt_.comp.up.y; cb.upRef[2] = tilt_.comp.up.z;
  cb.ok = still;

  tx_.begin(proto::PT_CAL, deviceId_, seq_++, micros64());
  tx_.putT(cb);
  net_->send(tx_);
}

void Acquisition::sendStatus() {
  proto::StatusBody s{};
  s.fwMajor = FW_VERSION_MAJOR; s.fwMinor = FW_VERSION_MINOR; s.state = state_;
  s.rssi = net_->rssi();
  s.batteryMv = batteryMv_;
  s.emgFs = EMG_FS_HZ; s.imuFs = IMU_FS_HZ; s.emgCh = EMG_CHANNELS; s.imuOk = imu_.ok();
  s.dropped = net_->dropped(); s.uptimeS = millis() / 1000; s.emgOverruns = overruns_;
  s.reps = det_.reps;
  tx_.begin(proto::PT_STATUS, deviceId_, seq_++, micros64());
  tx_.putT(s);
  net_->send(tx_);
}
