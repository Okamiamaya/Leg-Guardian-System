// =============================================================================
//  腿力守護者 Leg Guardian — Arduino UNO R4 WiFi 韌體設定
//  所有「需要依實機調整」的數字都集中在這裡。標示【估計】者為初始假設，須實測校準。
//
//  門檻分三層（步驟 20，與 server/lg/config.py 一致）：
//    第一層 濾波（固定）：去直流、20 Hz 高通、60 Hz 陷波、包絡線低通 —— 改了要通知電腦端把 filter_version 加 1
//    第二層 品質閘門：飽和門檻（ADC_SAT_*）；其餘閘門在電腦端
//    第三層 判讀：韌體只做即時計次（STS_*），正式判讀全部在電腦端
//  校準順序：閘門 → Onset 的 h（T6）→ z 門檻；前一層定案後才調下一層。
// =============================================================================
#pragma once
#include <stdint.h>

// ---------- 韌體資訊 ----------
#define FW_VERSION_MAJOR 2
#define FW_VERSION_MINOR 2

// ---------- 腳位（Arduino UNO R4 WiFi） ----------
// 類比腳 A0~A5 都可用（R4 的 Wi-Fi 由另一顆 ESP32-S3 負責，不會占用 ADC）。
// MPU-6050 接板上的 SDA/SCL（與 A4/A5 相通，所以 A4/A5 不能再當類比輸入）。
#define PIN_EMG_CH1   A0  // MyoWare #1 RAW → 預設貼股外側肌（股四頭肌）
#define PIN_EMG_CH2   A1  // MyoWare #2 RAW → 預設貼股二頭肌（膕旁肌）
#define PIN_BATTERY   A2  // 電池分壓（UNO R4 通常用行動電源供電，預設不接）
#define PIN_STATUS_LED       LED_BUILTIN  // 板載黃色 L 燈（D13，高電位亮）
#define LED_ACTIVE_LOW 0
#define USE_LED_MATRIX 1  // 1 = 用板上 12×8 LED 點陣顯示狀態圖示
#define HAS_BATTERY_SENSE 0
#define BATTERY_DIVIDER   2.0f

// ---------- 類比轉換 ----------
// UNO R4 ADC 最高 14 bit，參考電壓 = 板子 5V。MyoWare 也接 5V，所以 RAW 中線約 2500 mV；
// 參考電壓與感測器同源（比例式），USB 電壓些微變動不影響中線判讀。
#define ADC_BITS           14
#define ADC_VREF_MV        5000.0f

// ---------- 取樣率 ----------
// UNO R4 的 Wi-Fi 模組透過 115200 baud 序列埠下 AT 指令，頻寬約 11 KB/s，
// 所以封包盡量裝滿（減少每包的指令開銷）。若狀態顯示 dropped / emgOverruns 持續增加，
// 可把 EMG_FS_HZ 改成 500（電腦端會自動把濾波上限降到 0.45·fs）。
#define EMG_FS_HZ        1000   // 每通道取樣率
#define EMG_CHANNELS     2
#define EMG_FRAME_LEN    112    // 每個 UDP 封包帶 112 點（= 112 ms，含簽章 508 B）
#define IMU_FS_HZ        100
#define IMU_FRAME_LEN    20     // 每個 UDP 封包帶 20 點（= 200 ms）
#define EMG_RING_LEN     512    // 取樣中斷 → 主迴圈的緩衝（樣本數，約 0.5 秒）

// ---------- 肌電換算 ----------
// MyoWare 2.0 RAW：中心在 Vs/2，增益 200（請以官方 datasheet 再次確認）
#define MYOWARE_RAW_GAIN   200.0f   // 【估計：待 datasheet 確認】
#define ADC_SAT_LOW_MV     60     // 【第二層・估計】低於此值視為飽和（貼到地）
#define ADC_SAT_HIGH_MV    4900   // 【第二層・估計】高於此值視為飽和（貼到電源）

// ---------- 韌體端濾波 ----------
#define EMG_DC_HP_HZ       0.5f   // 【第一層・估計】去除直流中線（一階高通）
#define EMG_HP_HZ          20.0f  // 【第一層・已校準：文獻 SENIAM】動作假影高通（二階 Butterworth）
#define MAINS_HZ           60.0f  // 【第一層・已校準：台灣市電】60 Hz 陷波
#define MAINS_NOTCH_Q      8.0f   // 【第一層・估計】陷波品質因數
#define EMG_ENV_LP_HZ      6.0f   // 【第一層・估計】包絡線低通（僅韌體端即時計次／LED 用）

// ---------- 姿態濾波（重力向量互補濾波，與穿戴方向無關） ----------
#define COMP_ALPHA           0.02f   // 加速度修正權重（每步）【估計】
#define COMP_DYNAMIC_G_TOL   0.15f   // |a|-1g 超過此值時降低加速度權重
#define ANGLE_LP_HZ          5.0f    // 傾角再低通 5 Hz（與 v3 設計一致）

// ---------- 起立坐下偵測（大腿相對坐姿的傾角） ----------
#define STS_STAND_DEG        60.0f   // 超過視為站起【估計】
#define STS_SIT_DEG          10.0f   // 低於視為坐回（遲滯）【估計】
#define STS_MOTION_DPS       15.0f   // 角速度超過視為動作開始【估計】
#define STS_MIN_REP_MS       600     // 少於此時間的起立視為抖動【估計】

// ---------- 校正（靜坐） ----------
#define CAL_DURATION_MS      3000
#define CAL_STILL_DPS        3.0f    // 校正期間陀螺儀需低於此值【估計】

// ---------- 網路 ----------
#define UDP_DATA_PORT        45454   // 電腦端接收埠
#define UDP_CMD_PORT         45455   // 裝置端接收指令埠
#define DISCOVERY_PERIOD_MS  2000
#define STATUS_PERIOD_MS     1000
#define CMD_POLL_MS          100     // 多久問一次 Wi-Fi 模組有沒有收到指令（每次約 1 ms）
#define WIFI_RETRY_MS        5000
#define SERVER_TIMEOUT_MS    15000   // 這麼久沒收到電腦訊息就重新尋找
